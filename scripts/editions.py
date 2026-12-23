"""Conservative, query-time grouping of documents using local content sketches."""

import hashlib
import heapq
import re
import struct
import unicodedata
from datetime import date
from pathlib import PurePosixPath
from typing import NamedTuple

SAMPLE_SIZE = 256
MIN_FEATURES = 40
MIN_SIMILARITY = 0.80

# Keep edition hints separate from evidence. A filename is not publication metadata.
LABELS = re.compile(
    r"(?P<date>(?<!\d)(?:20\d\d|\d\d)[._-]?[01]\d[._-]?[0-3]\d(?!\d))"
    r"|(?P<version>(?<![a-z])(?:version|ver|v|rev(?:ision)?|버전|수정(?![ ._-]*\d{6}))[ ._-]*\d+(?:\.\d+)*)"
    r"|(?P<stage>(?<![a-z])(?:draft|final|revised|accepted|published)(?![a-z])"
    r"|최종|초안|수정|개정|발간|게재)"
)


def labels(source):
    stem = unicodedata.normalize("NFKC", PurePosixPath(source).stem).casefold()
    result = []
    for m in LABELS.finditer(stem):
        value = m.group()
        if m.lastgroup == "date":
            digits = re.sub(r"\D", "", value)
            if len(digits) == 6:
                digits = "20" + digits
            try:
                value = date(int(digits[:4]), int(digits[4:6]), int(digits[6:])).isoformat()
            except ValueError:
                continue
        if value not in result:
            result.append(value)
    return result


def matches(source, requested):
    return requested == source or unicodedata.normalize("NFKC", requested).casefold() in labels(
        source
    )


def fingerprint(parts):
    """Sample distinct five-word sequences without crossing passage boundaries."""
    digest = hashlib.sha256()
    features = set()
    length = 0
    for text in parts:
        digest.update(" ".join(text.split()).encode("utf-8") + b"\0")
        words = re.findall(r"\w+", unicodedata.normalize("NFKC", text).casefold())
        length += len(words)
        for i in range(len(words) - 4):
            data = " ".join(words[i : i + 5]).encode("utf-8")
            features.add(hashlib.blake2b(data, digest_size=8).digest())
    return length, digest.digest(), b"".join(heapq.nsmallest(SAMPLE_SIZE, features))


def store(db, source, passages):
    if not passages:
        return
    # Do not let restricted text influence even the grouping of public results.
    scopes = (0, 1) if any(hidden for _, hidden in passages) else (-1,)
    for scope in scopes:
        parts = [text for text, hidden in passages if scope != 0 or not hidden]
        if parts:
            db.execute(
                "INSERT INTO sketches VALUES(?,?,?,?,?)", (source, scope, *fingerprint(parts))
            )


class Sketch(NamedTuple):
    size: int
    digest: bytes
    hashes: set[int]
    cutoff: int


def read(db, source, include_all):
    length, digest, sample = db.execute(
        "SELECT size,digest,sample FROM sketches WHERE source=? AND scope IN (-1,?)",
        (source, include_all),
    ).fetchone()
    values = {n for (n,) in struct.iter_unpack(">Q", sample)}
    cutoff = max(values) if len(values) == SAMPLE_SIZE else 2**64
    return Sketch(length, digest, values, cutoff)


def similarity(a, b):
    if a.digest == b.digest:
        return 1.0
    if min(a.size, b.size) < MIN_SIMILARITY * max(a.size, b.size):
        return 0.0
    # Compare only hashes below the shared sampling cutoff. Short or repetitive
    # documents must have identical whitespace-normalized content to be grouped.
    cutoff = min(a.cutoff, b.cutoff)
    left = a.hashes if a.cutoff == cutoff else {n for n in a.hashes if n <= cutoff}
    right = b.hashes if b.cutoff == cutoff else {n for n in b.hashes if n <= cutoff}
    if min(len(left), len(right)) < MIN_FEATURES:
        return 0.0
    return len(left & right) / len(left | right)


def group(db, best, hit, include_all, limit):
    """Keep the top hit per source, then compare directly to ranked representatives."""
    groups = []
    for source, passage in best.items():
        sketch = read(db, source, include_all)
        for leader, result in groups:
            score = similarity(leader, sketch)
            if score >= MIN_SIMILARITY:
                candidate = hit(passage)
                candidate["similarity"] = round(score, 4)
                result["alternates"].append(candidate)
                break
        else:
            if len(groups) < limit:
                candidate = hit(passage)
                candidate["alternates"] = []
                groups.append((sketch, candidate))
    return [result for _, result in groups]
