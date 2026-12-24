"""Local passage retrieval with shared citation and evidence rules for both search modes."""

import hashlib
import heapq
import math
import re
import sqlite3
import stat
import unicodedata
from collections import Counter, defaultdict
from contextlib import closing
from functools import lru_cache, partial
from pathlib import Path
from typing import NamedTuple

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


def md_name(source):
    return "files/" + hashlib.sha256(source.encode()).hexdigest()[:32] + ".md"


def linked(path):
    return path.is_symlink() or bool(
        getattr(path.lstat(), "st_file_attributes", 0)
        & getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    )


def body_lines(raw):
    text = raw.decode().replace("\r\n", "\n").replace("\r", "\n")
    return text.split("\n---\n", 1)[1].splitlines()


def segments(root, row, body=None):
    """Yield contiguous body segments. Never bridge a page or evidence boundary."""
    if row["status"] in EXCLUDED:
        return
    restricted = row["status"] in REVIEW or row["category"] in {"third_party", "build_or_binary"}
    if body is None:
        body = body_lines((root / row["corpus_md"]).read_bytes())
    location, evidence = None, "extracted"
    start, lines = 4, []
    for number, line in enumerate(body[3:], 4):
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


def windows(lines, first, *, offsets=False):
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
            leading = len(piece) - len(piece.lstrip())
            start = first + piece.count("\n", 0, leading)
            window = (start, start + trimmed.count("\n"), trimmed)
            yield (*window, offset + leading) if offsets else window
        if end == len(text):
            break
        new_offset = end - OVERLAP
        first += text.count("\n", offset, new_offset)
        offset = new_offset


def reuse_documents(db, previous):
    """Map each verified document to its old contiguous passage range."""
    db.execute("ATTACH ? AS prior", (previous.resolve().as_uri() + "?mode=ro&immutable=1",))
    db.execute("CREATE TEMP TABLE moved(old_doc INTEGER PRIMARY KEY, doc INTEGER, delta INTEGER)")
    return {
        source: (doc, digest, first, size)
        for source, doc, digest, first, size in db.execute("""
            SELECT d.source,d.id,d.digest,coalesce(r.first,1),coalesce(r.size,0)
            FROM prior.documents d LEFT JOIN
                (SELECT doc,min(id) first,count(*) size FROM prior.spans GROUP BY doc) r
            ON d.id=r.doc
        """)
    }


def copy_terms(db):
    """Retain fresh-build IDs even when edits shift every subsequent passage."""
    db.execute("""
        INSERT INTO spans
        SELECT s.id+m.delta,m.doc,s.location,s.evidence,s.body_line,s.end_line,
               s.pos,s.chars,s.size,s.hidden
        FROM prior.spans s JOIN moved m ON m.old_doc=s.doc
    """)
    db.execute("""
        INSERT INTO sketches SELECT s.* FROM prior.sketches s
        JOIN documents d ON d.source=s.source JOIN moved m ON d.id=m.doc
    """)
    db.execute("CREATE TEMP TABLE remap(old_id INTEGER PRIMARY KEY, id INTEGER)")
    db.execute("""
        INSERT INTO remap SELECT s.id,s.id+m.delta
        FROM prior.spans s JOIN moved m ON m.old_doc=s.doc
    """)
    # Stream the old primary key in term order. Only the passage IDs change.
    db.execute("""
        INSERT INTO postings SELECT p.term,r.id,p.tf
        FROM prior.postings p CROSS JOIN remap r ON r.old_id=p.passage
    """)


def populate(db, root, rows, *, previous=None, reuse=(), fallback=None):
    db.executescript("""
        CREATE TABLE documents(id INTEGER PRIMARY KEY, source TEXT, status TEXT, digest BLOB);
        CREATE TABLE spans(
            id INTEGER PRIMARY KEY, doc INTEGER, location TEXT, evidence TEXT,
            body_line INTEGER, end_line INTEGER, pos INTEGER, chars INTEGER,
            size INTEGER, hidden INTEGER
        );
        CREATE VIEW passages AS SELECT s.*,
            (SELECT source FROM documents WHERE id=s.doc) AS source,
            (SELECT status FROM documents WHERE id=s.doc) AS status
            FROM spans s;
        CREATE TABLE postings(
            term TEXT, passage INTEGER, tf INTEGER, PRIMARY KEY(term,passage)
        ) WITHOUT ROWID;
        CREATE TABLE sketches(
            source TEXT, scope INTEGER, size INTEGER, digest BLOB, sample BLOB,
            PRIMARY KEY(source,scope)
        ) WITHOUT ROWID;
    """)
    prior = reuse_documents(db, previous) if previous else {}
    count = 0
    for row in rows:
        if row["status"] in EXCLUDED:
            continue
        source = row["source"]
        if source in reuse:
            old_doc, digest, first, length = prior[source]
            doc = db.execute(
                "INSERT INTO documents(source,status,digest) VALUES(?,?,?)",
                (source, row["status"], digest),
            ).lastrowid
            db.execute("INSERT INTO moved VALUES(?,?,?)", (old_doc, doc, count + 1 - first))
            count += length
            continue
        path = root / row["corpus_md"]
        if fallback is not None and not path.exists():
            path = fallback / row["corpus_md"]
        raw = path.read_bytes()
        body = body_lines(raw)
        doc = db.execute(
            "INSERT INTO documents(source,status,digest) VALUES(?,?,?)",
            (row["source"], row["status"], hashlib.sha256(raw).digest()),
        ).lastrowid
        # Positions refer to Unicode characters after normalizing line endings.
        positions = [0]
        for line in body:
            positions.append(positions[-1] + len(line) + 1)
        parts = []
        for location, evidence, start, lines, hidden in segments(root, row, body):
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
            for first, last, snippet, offset in windows(lines, start, offsets=True):
                tf = Counter(tokens(snippet))
                if not tf:
                    continue
                count += 1
                parts.append((snippet, hidden))
                db.execute(
                    "INSERT INTO spans VALUES(?,?,?,?,?,?,?,?,?,?)",
                    (
                        count,
                        doc,
                        location,
                        evidence,
                        first,
                        last,
                        positions[start - 1] + offset,
                        len(snippet),
                        sum(tf.values()),
                        hidden,
                    ),
                )
                db.executemany(
                    "INSERT INTO postings VALUES(?,?,?)",
                    ((term, count, freq) for term, freq in tf.items()),
                )
        editions.store(db, row["source"], parts)
    if previous:
        copy_terms(db)
    # Cover the length statistics query without scanning large passage bodies.
    db.execute("CREATE INDEX passage_lengths ON spans(hidden, size)")
    db.commit()
    return count


def build_index(root, rows, *, fallback=None):
    with closing(sqlite3.connect(root / INDEX)) as db:
        db.execute("PRAGMA cache_size=-32768")
        return populate(db, root, rows, fallback=fallback)


def refresh_index(root, rows, previous, reuse):
    with closing(sqlite3.connect(root / INDEX, uri=True)) as db:
        db.execute("PRAGMA cache_size=-32768")
        count = populate(db, root, rows, previous=previous, reuse=reuse)
        # Zero-based vector slices, in new document order. Never persist this map.
        ranges = {
            doc: (start - delta, start, length)
            for doc, delta, start, length in db.execute("""
                SELECT s.doc,m.delta,min(s.id)-1,count(*) FROM spans s
                JOIN moved m ON m.doc=s.doc GROUP BY s.doc,m.delta ORDER BY s.doc
            """)
        }
        return count, ranges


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


class Reader:
    """Resolve a small working set of verified Markdown bodies per search or build."""

    def __init__(self, db, root=None, *, fallback=None):
        self.db = db
        self.legacy = any(col[1] == "snippet" for col in db.execute("PRAGMA table_info(passages)"))
        root = root or Path(db.execute("PRAGMA database_list").fetchone()[2]).parent
        self.body = lru_cache(maxsize=8)(partial(self._body, db, root, fallback))

    @staticmethod
    def _body(db, root, fallback, doc):
        source, digest = db.execute(
            "SELECT source,digest FROM documents WHERE id=?", (doc,)
        ).fetchone()
        path = root / md_name(source)
        if fallback is not None and not path.exists():
            path = fallback / md_name(source)
        if not path.is_file() or linked(path.parent) or linked(path):
            raise ValueError(f"Output changed: {path.name}")
        raw = path.read_bytes()
        if hashlib.sha256(raw).digest() != digest:
            raise ValueError(f"Output changed: {path.name}")
        return "\n".join(body_lines(raw))

    def all_texts(self, skip_docs=()):
        if self.legacy:
            yield from map(tuple, self.db.execute("SELECT id,snippet FROM passages ORDER BY id"))
        else:
            for i, doc, pos, chars in self.db.execute(
                "SELECT id,doc,pos,chars FROM spans ORDER BY id"
            ):
                if doc not in skip_docs:
                    yield i, self.body(doc)[pos : pos + chars]

    def hit(self, passage):
        fields = "snippet" if self.legacy else "doc,pos,chars"
        hit = dict(
            self.db.execute(
                f"""SELECT source,status,location,evidence,body_line,end_line,{fields}
                FROM passages WHERE id=?""",
                (passage,),
            ).fetchone()
        )
        if not self.legacy:
            pos = hit.pop("pos")
            hit["snippet"] = self.body(hit.pop("doc"))[pos : pos + hit.pop("chars")]
        return hit


class LexicalCandidates(NamedTuple):
    ids: list
    scores: dict
    sources: dict
    reader: Reader
    complete: bool


def lexical_candidates(db, query, include_all, limit, *, dedupe=False, edition=None, root=None):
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
    complete = None
    extra = ", p.source" if dedupe or edition else ""
    for term in terms:
        matches = db.execute(
            f"""SELECT p.id, f.tf, p.size{extra} FROM postings f JOIN passages p ON p.id=f.passage
               WHERE f.term=? AND p.hidden <= ?""",
            (term, include_all),
        ).fetchall()
        df = len(matches)
        # A partial match cannot earn a proximity boost. Skip opening its
        # Markdown unless it survives into the final results.
        if len(terms) > 1:
            if complete is None:
                complete = {m[0] for m in matches}
            elif complete:
                complete.intersection_update(m[0] for m in matches)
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
    reader = Reader(db, root)
    if depth and complete:
        query_terms = set(terms)
        for passage in candidates[:depth]:
            if passage not in complete:
                continue
            snippet = reader.hit(passage)["snippet"]
            scores[passage] *= 1 + PROXIMITY_WEIGHT * proximity(snippet, query_terms)
        candidates[:depth] = sorted(candidates[:depth], key=order)

    strong = bool(complete and any(p in complete for p in candidates[:depth]))
    return LexicalCandidates(
        candidates if dedupe else candidates[:limit], scores, sources, reader, strong
    )


def ranked(db, query, include_all, limit, *, dedupe=False, edition=None, root=None):
    pool = lexical_candidates(
        db, query, include_all, limit, dedupe=dedupe, edition=edition, root=root
    )
    yield from results(
        db,
        pool.ids,
        pool.scores,
        pool.sources,
        include_all,
        limit,
        dedupe,
        edition,
        reader=pool.reader,
    )


def results(
    db,
    candidates,
    scores,
    sources,
    include_all,
    limit,
    dedupe,
    edition,
    *,
    query_indices=None,
    ranks=None,
    reader=None,
    similarity=None,
):
    """Resolve the same citation fields and document groups in either ranked mode."""

    reader = reader or Reader(db)

    def hit(passage):
        result = reader.hit(passage)
        result["score"] = round(float(scores[passage]), 8)
        if similarity is not None:
            values, baseline = similarity
            result["_signals"] = [
                (float(value), float(value - reference))
                for value, reference in zip(values[passage - 1], baseline)
            ]
        if ranks is not None:
            result["bm25_rank"], result["semantic_rank"] = ranks[passage]
        if query_indices is not None and passage in query_indices:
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
            yield from ranked(
                db, query, include_all, limit, dedupe=dedupe, edition=edition, root=root
            )
    except sqlite3.DatabaseError as exc:
        raise ValueError("Invalid search index. Rebuild the corpus") from exc
