"""Local passage retrieval with shared citation and evidence rules for both search modes."""

import heapq
import math
import re
import sqlite3
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing
from pathlib import Path

if __package__:
    from . import editions
else:
    import editions

INDEX = "SEARCH.sqlite3"
EXCLUDED = {"failed", "binary", "metadata_only", "duplicate", "unsupported"}
REVIEW = {"failed", "unsupported", "needs_ocr", "needs_review", "partial"}
CHARS = 900
OVERLAP = 100
K1, B = 1.2, 0.75
RERANK_DEPTH = 32
PROXIMITY_WEIGHT = 2.0
WORDS = re.compile(r"[가-힣]+|[^\W_가-힣]+")
LOCATION = re.compile(r"<!-- (page|slide) (\d+)\b")


def tokens(text):
    """Use adjacent Hangul syllable pairs and case-insensitive non-Hangul words."""
    for word in WORDS.findall(unicodedata.normalize("NFKC", text).casefold()):
        if "가" <= word[0] <= "힣" and len(word) > 1:
            for i in range(len(word) - 1):
                yield word[i : i + 2]
        else:
            yield word


def segments(root, row):
    """Yield contiguous body segments. Never bridge a page or evidence boundary."""
    if row["status"] in EXCLUDED:
        return
    restricted = row["status"] in REVIEW or row["category"] in {"third_party", "build_or_binary"}
    body = (root / row["corpus_md"]).read_text(encoding="utf-8").split("\n---\n", 1)[1]
    location, evidence = None, "extracted"
    start, lines = 4, []
    for number, line in enumerate(body.splitlines()[3:], 4):
        marker = LOCATION.match(line) if row["category"] == "document" else None
        if not marker and not line.startswith(
            ("<!-- ocr:", "<!-- transcript:", "<!-- /ocr", "<!-- /transcript")
        ):
            lines.append(line)
            continue
        if lines:
            yield location, evidence, start, lines, restricted or evidence == "uncertain_ocr"
        start, lines = number + 1, []
        if marker:
            location = " ".join(marker.groups())
            evidence = "extracted"
        elif line.startswith("<!-- ocr:"):
            uncertain = line.endswith(("transcribed -->", "needs-review -->"))
            evidence = "uncertain_ocr" if uncertain else "ocr"
        elif line.startswith("<!-- transcript:"):
            evidence = "transcript"
        else:
            evidence = "extracted"
    if lines:
        yield location, evidence, start, lines, restricted or evidence == "uncertain_ocr"


def literal(root, rows, query, include_all, limit):
    needle = query.casefold()
    for row in rows:
        for location, evidence, start, lines, hidden in segments(root, row):
            if hidden and not include_all:
                continue
            for number, line in enumerate(lines, start):
                i = line.casefold().find(needle)
                if i >= 0:
                    yield {
                        "source": row["source"],
                        "location": location,
                        "body_line": number,
                        "status": row["status"],
                        "evidence": evidence,
                        "corpus_md": row["corpus_md"],
                        "snippet": line[max(0, i - 90) : i + len(query) + 120],
                    }
                    limit -= 1
                    if not limit:
                        return


def windows(lines, first):
    """Bound even a single long line. Count original body lines before trimming."""
    text = "\n".join(lines)
    offset = 0
    while offset < len(text):
        end = min(len(text), offset + CHARS)
        if end < len(text):
            floor = offset + CHARS // 2
            boundary = text.rfind("\n", floor, end)
            if boundary < 0:
                boundary = text.rfind(" ", floor, end)
            if boundary >= 0:
                end = boundary + 1
        piece = text[offset:end]
        trimmed = piece.strip()
        if trimmed:
            start = first + piece[: len(piece) - len(piece.lstrip())].count("\n")
            yield start, start + trimmed.count("\n"), trimmed
        if end == len(text):
            break
        new_offset = end - OVERLAP
        first += text.count("\n", offset, new_offset)
        offset = new_offset


def populate(db, root, rows):
    db.executescript("""
        CREATE TABLE passages(
            id INTEGER PRIMARY KEY, source TEXT, status TEXT, location TEXT, evidence TEXT,
            body_line INTEGER, end_line INTEGER, snippet TEXT, size INTEGER, hidden INTEGER
        );
        CREATE TABLE postings(
            term TEXT, passage INTEGER, tf INTEGER, PRIMARY KEY(term,passage)
        ) WITHOUT ROWID;
        CREATE TABLE sketches(
            source TEXT, scope INTEGER, size INTEGER, digest BLOB, sample BLOB,
            PRIMARY KEY(source,scope)
        ) WITHOUT ROWID;
    """)
    count = 0
    for row in rows:
        parts = []
        for location, evidence, start, lines, hidden in segments(root, row):
            # The verbatim extractor surrounds plain text with a Markdown code fence.
            # Do not rank its generated language label or include it in the citation.
            if (
                row["parser"].startswith("verbatim")
                and len(lines) >= 2
                and lines[0].startswith("```")
                and lines[-1].startswith("```")
            ):
                lines = lines[1:-1]
                start += 1
            for first, last, snippet in windows(lines, start):
                tf = Counter(tokens(snippet))
                if not tf:
                    continue
                count += 1
                parts.append((snippet, hidden))
                db.execute(
                    "INSERT INTO passages VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        count,
                        row["source"],
                        row["status"],
                        location,
                        evidence,
                        first,
                        last,
                        snippet,
                        sum(tf.values()),
                        hidden,
                    ),
                )
                db.executemany(
                    "INSERT INTO postings VALUES(?,?,?)",
                    ((term, count, freq) for term, freq in tf.items()),
                )
        editions.store(db, row["source"], parts)
    # Cover the length statistics query without scanning large passage bodies.
    db.execute("CREATE INDEX passage_lengths ON passages(hidden, size)")
    db.commit()
    return count


def build_index(root, rows):
    with closing(sqlite3.connect(root / INDEX)) as db:
        return populate(db, root, rows)


def proximity(snippet, terms):
    """Density of the shortest token span covering all distinct query terms."""
    last = {}
    shortest = math.inf
    for position, word in enumerate(tokens(snippet)):
        if word in terms:
            last[word] = position
            if len(last) == len(terms):
                width = position - min(last.values()) + 1
                if width == len(terms):
                    return 1.0
                shortest = min(shortest, width)
    return len(terms) / shortest


def ranked(db, query, include_all, limit, *, dedupe=False, edition=None):
    """BM25 followed by an order-independent proximity boost for complete matches."""
    terms = sorted(set(tokens(query)))
    if not terms:
        raise ValueError("BM25 requires a word or number. Use literal mode for punctuation")
    if len(terms) > 256:
        raise ValueError("Use at most 256 distinct BM25 terms")
    if (
        dedupe
        and not db.execute(
            "SELECT 1 FROM sqlite_master WHERE type='table' AND name='sketches'"
        ).fetchone()
    ):
        raise ValueError("Repeat build with your original options to enable --dedupe")
    count, average = db.execute(
        "SELECT count(*), avg(size) FROM passages WHERE hidden <= ?", (include_all,)
    ).fetchone()
    scores = defaultdict(float)
    sources = {}
    extra = ", p.source" if dedupe or edition else ""
    for term in terms:
        matches = db.execute(
            f"""SELECT p.id, f.tf, p.size{extra} FROM postings f JOIN passages p ON p.id=f.passage
               WHERE f.term=? AND p.hidden <= ?""",
            (term, include_all),
        ).fetchall()
        df = len(matches)
        idf = math.log1p((count - df + 0.5) / (df + 0.5))
        for match in matches:
            passage, tf, size = match[:3]
            if extra:
                sources[passage] = match[3]
            length_norm = 1 - B + B * size / average
            scores[passage] += idf * tf * (K1 + 1) / (tf + K1 * length_norm)

    if edition:
        allowed = {s for s in set(sources.values()) if editions.matches(s, edition)}
        scores = {i: score for i, score in scores.items() if sources[i] in allowed}

    def order(i):
        return -scores[i], i

    # A fixed candidate pool keeps the top results stable across different limits.
    # Boosts are nonnegative, so the untouched tail cannot overtake the pool.
    depth = RERANK_DEPTH if len(terms) > 1 else 0
    candidates = (
        sorted(scores, key=order)
        if dedupe
        else heapq.nsmallest(max(limit, depth), scores, key=order)
    )
    if depth:
        query_terms = set(terms)
        for passage in candidates[:depth]:
            row = db.execute("SELECT snippet FROM passages WHERE id=?", (passage,)).fetchone()
            snippet = row[0]
            scores[passage] *= 1 + PROXIMITY_WEIGHT * proximity(snippet, query_terms)
        candidates[:depth] = sorted(candidates[:depth], key=order)

    yield from results(db, candidates, scores, sources, include_all, limit, dedupe, edition)


def results(
    db, candidates, scores, sources, include_all, limit, dedupe, edition, *, query_indices=None
):
    """Resolve the same citation fields and document groups in either ranked mode."""

    def hit(passage):
        row = db.execute(
            """SELECT source,status,location,evidence,body_line,end_line,snippet
               FROM passages WHERE id=?""",
            (passage,),
        ).fetchone()
        result = {**dict(row), "score": round(float(scores[passage]), 8)}
        if query_indices is not None:
            result["query_index"] = query_indices[passage]
        if dedupe or edition:
            result["edition_labels"] = editions.labels(result["source"])
        return result

    if dedupe:
        best = {}
        for passage in candidates:
            best.setdefault(sources[passage], passage)
        yield from editions.group(db, best, hit, include_all, limit)
    else:
        for passage in candidates[:limit]:
            yield hit(passage)


def bm25(root, query, include_all, limit, legacy_rows=None, *, dedupe=False, edition=None):
    # Read old corpora without rewriting their state. The next build persists the index.
    uri = (
        ":memory:"
        if legacy_rows is not None
        else ((Path(root) / INDEX).as_uri() + "?mode=ro&immutable=1")
    )
    try:
        with closing(sqlite3.connect(uri, uri=True)) as db:
            db.row_factory = sqlite3.Row
            if legacy_rows is not None:
                populate(db, root, legacy_rows)
            yield from ranked(db, query, include_all, limit, dedupe=dedupe, edition=edition)
    except sqlite3.DatabaseError as exc:
        raise ValueError("Invalid search index. Rebuild the corpus") from exc
