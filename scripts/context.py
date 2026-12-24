"""Pack verbatim evidence and citations into a bounded UTF-8 JSON Lines stream."""

import hashlib
import json
import os
import re
import tempfile
from pathlib import Path

if __package__:
    from . import retrieval
else:
    import retrieval

VOCABS = {
    "o200k_base": "446a9538cb6c348e3516120d7c08b09f57c36495e2acfffe59a5bf8b0cfb1a2d",
    "cl100k_base": "223921b76ee99bde995b7ff738513eef100fb51d18c93597a113bcffe865b2a7",
}


def cached(name):
    """Check the tiktoken cache before calling its lazy encoding loader."""
    default = os.path.join(tempfile.gettempdir(), "data-gym-cache")
    folder = os.getenv("TIKTOKEN_CACHE_DIR", os.getenv("DATA_GYM_CACHE_DIR", default))
    url = f"https://openaipublic.blob.core.windows.net/encodings/{name}.tiktoken"
    key = hashlib.sha1(url.encode(), usedforsecurity=False).hexdigest()
    path = Path(folder) / key
    return (
        bool(folder)
        and path.is_file()
        and hashlib.sha256(path.read_bytes()).hexdigest() == VOCABS[name]
    )


def counter(name, *, fetch=False):
    """Return the resolved counting mode and a function over complete output strings."""
    if name == "bytes":
        return name, lambda text: len(text.encode("utf-8"))
    chosen = "o200k_base" if name == "auto" else name
    if fetch or cached(chosen):
        try:
            import tiktoken
        except ImportError:
            if name != "auto":
                raise ValueError("Install the optional tokens extra first") from None
        else:
            codec = tiktoken.get_encoding(chosen)
            if fetch and not cached(chosen):
                raise ValueError("Tokenizer cache unavailable. Check TIKTOKEN_CACHE_DIR")
            return chosen, lambda text: len(codec.encode_ordinary(text))
    if name == "auto":
        return counter("bytes")
    raise ValueError(f"Run corpus fetch-tokenizer --encoding {chosen} before offline use")


def focus(text, terms, width):
    """Prefer the shortest span covering the most query terms within the clip."""
    latest = {}
    best = (0, len(text))
    coverage = 0
    for match in retrieval.WORDS.finditer(text):
        for term in retrieval.tokens(match.group()):
            if term not in terms:
                continue
            latest[term] = match.start()
            latest = {
                k: v for k, v in latest.items() if match.end() - v <= width or v == match.start()
            }
            span = (min(latest.values()), match.end())
            if len(latest) > coverage or span[1] - span[0] < best[1] - best[0]:
                best, coverage = span, len(latest)
    return best


def excerpt(hit, span, width):
    text = hit["snippet"]
    start = max(0, min((sum(span) - width) // 2, len(text) - width))
    end = min(len(text), start + width)
    # Avoid trimming through a word if a nearby boundary is available.
    if start and not text[start - 1].isspace():
        m = re.search(r"\s", text[start : min(start + 24, span[0])])
        if m:
            start += m.end()
    if end < len(text) and not text[end].isspace():
        m = re.search(r"\s", text[max(end - 24, span[1]) : end][::-1])
        if m:
            end -= m.end()
    piece = text[start:end]
    start += len(piece) - len(piece.lstrip())
    piece = piece.strip()
    first = hit["body_line"] + text.count("\n", 0, start)
    item = {
        "source": hit["source"],
        "lines": [first, first + piece.count("\n")],
        "evidence": hit["evidence"],
        "text": piece,
    }
    if hit["location"]:
        item["location"] = hit["location"]
    if hit["status"] != "ok":
        item["status"] = hit["status"]
    if piece != text:
        item["clipped"] = True
    return item


HYBRID_WIDTH = 220
QUESTION_WORDS = set(
    "a an the is are was were do does did to of at for by in on and or what which how why when where who".split()
)


def content_terms(query):
    tokens = set(retrieval.tokens(query))
    return tokens - QUESTION_WORDS or tokens


def supported(hit, choices, text, *, complete=False):
    """Estimate topical support, not entailment. Expansions are alternatives."""
    words = set(retrieval.tokens(text))
    for terms in choices:
        if terms and terms <= words:
            return True
        overlap = len(terms & words)
        if not complete and overlap >= 2 and 2 * overlap >= len(terms):
            return True
    # After a direct citation, keep the best independent semantic lead,
    # but don't spend the remaining budget on weaker topical neighbours.
    if complete and hit.get("semantic_rank") != 1:
        return False
    # Only the pinned E5 model produces these private signals. Fused ranks
    # alone cannot distinguish an unrelated nearest neighbour from a good one.
    for terms, (cosine, gap) in zip(choices, hit.get("_signals", ())):
        if cosine >= 0.83 or (cosine >= 0.78 and gap >= 0.04):
            return True
        # Cross-script questions can have lower absolute scores. Only relax
        # the floor when the lead stands out within that same phrasing.
        if cosine >= 0.69 and gap >= 0.05:
            korean = any("가" <= w[0] <= "힣" for w in terms)
            if korean != any("가" <= w[0] <= "힣" for w in words):
                return True
    return False


def pack(hits, query, mode, budget, count, *, evidence="off", expand=()):
    """Preserve rank order. Recount serialized output including paths, escapes and LF."""
    auto = evidence == "auto" and mode != "literal"
    choices = [content_terms(q) for q in (query, *expand)] if auto else []
    query = " ".join([query, *expand])
    terms = set(retrieval.tokens(query)) if mode in {"bm25", "hybrid"} else set()
    output = ""
    used = 0
    seen = set()
    emitted = 0
    direct = False
    candidates = filtered = 0
    for hit in hits:
        text = hit["snippet"]
        key = " ".join(text.split())
        if not key or key in seen:
            continue
        candidates += 1
        if auto and not supported(hit, choices, text, complete=direct):
            filtered += 1
            continue
        if not auto and direct and hit.get("semantic_rank") != 1:
            coverage = terms.intersection(retrieval.tokens(text))
            # Once a complete match has actually been emitted, avoid spending
            # the remaining budget on weak partials. Preserve the best semantic lead.
            if len(coverage) * 2 < len(terms):
                continue
        if mode == "literal":
            match = re.search(re.escape(query), text, re.IGNORECASE)
            if not match:
                continue
            span = match.span()
        elif terms:
            span = focus(text, terms, len(text))
        else:
            span = (0, len(text))
        # Semantic similarity need not align with any one word. Keep its whole
        # passage when possible. Literal clips must contain the complete match.
        high = min(len(text), max(520, span[1] - span[0])) if terms else len(text)
        full = bool(terms) and terms.issubset(retrieval.tokens(text))
        if auto and full and not direct and (mode == "bm25" or budget >= 512):
            # A repeated match can be a heading followed by the actual evidence.
            # Tighten only an isolated cluster, never a broad or repeated one.
            start, end = span
            if (
                end - start <= 128
                and not terms.issubset(retrieval.tokens(text[:start]))
                and not terms.issubset(retrieval.tokens(text[end:]))
            ):
                high = min(high, 280)
        elif (auto and full) or (mode == "hybrid" and (direct or (budget < 512 and full))):
            # Keep context around specific matches. A semantic-only result
            # may have no lexical anchor, so retain its entire passage if it fits.
            high = min(len(text), max(HYBRID_WIDTH, span[1] - span[0] + 96))
        low = min(len(text), 48)
        if mode == "literal":
            low = max(low, len(query))
        selected = None
        width = high
        while low <= high:
            local = focus(text, terms, width) if terms and span[1] - span[0] > width else span
            item = excerpt(hit, local, width)
            line = json.dumps(item, ensure_ascii=False, separators=(",", ":")) + "\n"
            size = count(output + line)
            if size <= budget:
                if item["text"]:
                    selected = (line, size, item["text"])
                low = width + 1
            else:
                high = width - 1
            width = (low + high) // 2
        if selected:
            line, size, piece = selected
            normalized = " ".join(piece.split())
            if normalized in seen or (
                mode == "literal" and query.casefold() not in piece.casefold()
            ):
                continue
            if auto and not supported(hit, choices, piece, complete=direct):
                continue
            seen.update((key, normalized))
            if (mode == "hybrid" or auto) and terms and not direct:
                direct = terms.issubset(retrieval.tokens(piece))
            emitted += 1
            output += line
            used = size
            if used == budget:
                break
    stats = {"used": used, "budget": budget, "passages": emitted}
    if auto:
        if emitted:
            state = "supported"
        elif not candidates:
            state = "no_matches"
        elif filtered == candidates:
            state = "insufficient"
        else:
            state = "budget_too_small"
        stats.update(evidence=state, filtered=filtered)
    return output, stats
