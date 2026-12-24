"""Offline multilingual E5 encoding. Only fetch_model performs network I/O."""

import hashlib
import os
import sqlite3
import tempfile
from contextlib import closing
from pathlib import Path

if __package__:
    from . import retrieval
else:
    import retrieval

REVISION = "614241f622f53c4eeff9890bdc4f31cfecc418b3"
FILES = {
    "tokenizer.json": "0b44a9d7b51c3c62626640cda0e2c2f70fdacdc25bbbd68038369d14ebdf4c39",
    "model.onnx": "ca456c06b3a9505ddfd9131408916dd79290368331e7d76bb621f1cba6bc8665",
}
MODEL_ID = f"intfloat/multilingual-e5-small@{REVISION}:mean-v1"
DEFAULT_FORMAT = "int16"
FORMATS = {"float32": "VECTORS.f32", "int16": "VECTORS.i16", "int8": "VECTORS.i8"}
VECTORS = FORMATS[DEFAULT_FORMAT]
DIM = 384


def stored_format(meta):
    # Pre-0.3.2 corpora have only the original file name.
    fmt = meta.get("vector_format", "float32")
    if fmt not in FORMATS:
        raise ValueError("Unknown vector format")
    return fmt if FORMATS[fmt] in meta.get("outputs", {}) else None


def dtype_for(path):
    for fmt, name in FORMATS.items():
        if path.name == name:
            return numpy().dtype(fmt).newbyteorder("<")
    raise ValueError("Unknown vector file")


def quantize(vectors, dtype):
    """Symmetric per-row quantization. Positive row scales cancel in cosine."""
    np = numpy()
    if dtype.kind == "f":
        return vectors.astype(dtype, copy=False)
    peak = np.max(np.abs(vectors), axis=-1, keepdims=True)
    if (peak == 0).any() or not np.isfinite(peak).all():
        raise ValueError("Invalid embedding for quantization")
    return np.rint((vectors / peak) * np.iinfo(dtype).max).astype(dtype)


def similarities(matrix, queries):
    np = numpy()
    q = np.atleast_2d(queries).T
    if matrix.dtype.kind == "f":
        return matrix @ q
    scores = np.empty((len(matrix), q.shape[1]), dtype=np.float32)
    # Bound temporary memory independently of the corpus size.
    for start in range(0, len(matrix), 2048):
        block = matrix[start : start + 2048].astype(np.float32)
        norms = np.sqrt(np.einsum("ij,ij->i", block, block))
        if (norms == 0).any():
            raise ValueError("Invalid vector. Repeat build with --model")
        scores[start : start + len(block)] = (block @ q) / norms[:, None]
    return scores


def digest(path):
    h = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            h.update(block)
    return h.hexdigest()


def check_model(root):
    for name, expected in FILES.items():
        path = root / name
        if not path.is_file() or digest(path) != expected:
            raise ValueError(f"Missing or incorrect {name}. Run fetch-model in a clean directory")


def fetch_model(root):
    import shutil
    import urllib.request

    root.mkdir(parents=True, exist_ok=True)
    for name, expected in FILES.items():
        path = root / name
        if path.exists() or path.is_symlink():
            if path.is_symlink() or not path.is_file() or digest(path) != expected:
                raise ValueError(f"Refusing to replace {path}. Use a clean directory")
            continue
        url = (
            f"https://huggingface.co/intfloat/multilingual-e5-small/resolve/{REVISION}/onnx/{name}"
        )
        with tempfile.TemporaryDirectory(dir=root) as tmp:
            part = Path(tmp) / name
            with urllib.request.urlopen(url, timeout=120) as response, part.open("wb") as out:
                shutil.copyfileobj(response, out)
            if digest(part) != expected:
                raise ValueError(f"Unexpected download hash for {name}")
            part.replace(path)


def numpy():
    try:
        import numpy as np
    except ImportError as exc:
        raise ValueError("Install the optional semantic dependencies") from exc
    return np


class Encoder:
    def __init__(self, model):
        try:
            import onnxruntime as ort
            from tokenizers import Tokenizer
        except ImportError as exc:
            raise ValueError("Install the optional semantic dependencies") from exc
        check_model(model)
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = min(6, os.cpu_count() or 1)
        opts.log_severity_level = 3
        provider = os.getenv("CORPUS_PROVIDER", "CPUExecutionProvider")
        if (
            provider
            not in {"CPUExecutionProvider", "DmlExecutionProvider", "CUDAExecutionProvider"}
            or provider not in ort.get_available_providers()
        ):
            raise ValueError("Unavailable local CORPUS_PROVIDER")
        if provider == "DmlExecutionProvider":
            opts.enable_mem_pattern = False
        self.session = ort.InferenceSession(str(model / "model.onnx"), opts, providers=[provider])
        self.tokenizer = Tokenizer.from_file(str(model / "tokenizer.json"))
        if not hasattr(self.tokenizer, "encode_batch"):
            raise ValueError("Install tokenizers>=0.21,<1")
        self.tokenizer.no_padding()
        self.tokenizer.enable_truncation(max_length=512)

    def encode(self, texts, *, query=False):
        np = numpy()
        prefix = "query: " if query else "passage: "
        encodings = self.tokenizer.encode_batch([prefix + t for t in texts])
        length = max(len(e.ids) for e in encodings)
        if not query:
            length = ((length + 31) // 32) * 32
        ids = np.full((len(texts), length), 1, dtype=np.int64)
        mask = np.zeros_like(ids)
        for row, encoding in enumerate(encodings):
            ids[row, : len(encoding.ids)] = encoding.ids
            mask[row, : len(encoding.ids)] = 1
        hidden = self.session.run(
            ["last_hidden_state"],
            {"input_ids": ids, "attention_mask": mask, "token_type_ids": np.zeros_like(ids)},
        )[0]
        pooled = np.einsum("btd,bt->bd", hidden, mask.astype(np.float32))
        norms = np.linalg.norm(pooled, axis=1, keepdims=True)
        if not np.isfinite(norms).all() or (norms == 0).any():
            raise ValueError("Invalid embedding from local model")
        return (pooled / norms).astype("<f4")


def connect(index):
    return sqlite3.connect(index.resolve().as_uri() + "?mode=ro&immutable=1", uri=True)


def passages(index, *, fallback=None, skip_docs=()):
    with closing(connect(index)) as db:
        for row, snippet in retrieval.Reader(db, fallback=fallback).all_texts(skip_docs):
            yield row - 1, snippet


def build(index, target, model, previous=None, *, progress=None, fallback=None, ranges=None):
    """Reuse identical encodings or quantize pristine float32 rows once."""
    np = numpy()
    dtype = dtype_for(target)
    width = DIM * dtype.itemsize
    cache = {}
    old = None
    blocks = {}
    if previous:
        old_index, old_file = previous
        old_dtype = dtype_for(old_file)
        if old_dtype == dtype or old_dtype.kind == "f":
            if old_dtype == dtype and ranges:
                blocks = ranges
            if blocks or old_file.stat().st_size:
                old = np.memmap(old_file, mode="r", dtype=old_dtype).reshape(-1, DIM)
            # Deletion-only refreshes need no passage text at all. For edits
            # keep the content cache so new copies still reuse old vectors.
            with closing(connect(index)) as db:
                total = db.execute("SELECT count(*) FROM passages").fetchone()[0]
            if total > sum(n for _, _, n in blocks.values()):
                for row, snippet in passages(old_index):
                    cache[hashlib.sha256(snippet.encode()).digest()] = row
    pending = {}
    count = 0
    with target.open("wb") as stream:
        for start, dest, length in blocks.values():
            if start < 0 or start + length > len(old):
                raise ValueError("Vector index size mismatch")
            stream.seek(dest * width)
            stream.write(old[start : start + length].tobytes())
            count += length
        for row, snippet in passages(index, fallback=fallback, skip_docs=blocks):
            if blocks:
                stream.seek(row * width)
            elif row != count:
                raise ValueError("Non-contiguous passage IDs")
            count += 1
            key = hashlib.sha256(snippet.encode()).digest()
            if key in cache:
                vec = old[cache[key]]
                if old.dtype != dtype:
                    vec = quantize(vec, dtype)
                stream.write(vec.tobytes())
            else:
                pending.setdefault(snippet, []).append(row)
                stream.write(bytes(width))
    if blocks and (count != total or target.stat().st_size != count * width):
        raise ValueError("Non-contiguous passage IDs")
    if pending:
        encoder = Encoder(model)
        ordered = sorted(pending, key=len)
        batch = 32
        with target.open("r+b") as stream:
            for start in range(0, len(ordered), batch):
                texts = ordered[start : start + batch]
                vectors = encoder.encode(texts)
                if vectors.shape != (len(texts), DIM):
                    raise ValueError("Unexpected embedding dimensions")
                for text, vector in zip(texts, quantize(vectors, dtype)):
                    for row in pending[text]:
                        stream.seek(row * width)
                        stream.write(vector.tobytes())
                if progress:
                    progress(start + len(texts), len(ordered))
    return {
        "vectors": count,
        "encoded": len(pending),
        "reused_vectors": count - sum(map(len, pending.values())),
    }


FUSION_DEPTH = 64


def fuse(lexical, dense, complete):
    """Weighted reciprocal rank fusion. Only count votes in the fixed candidate pools."""
    # Protect a precise lexical lead. With k=4 a sixfold weight keeps
    # lexical rank 1 ahead of rank 2 even if only the latter wins cosine.
    weight = 6.0 if complete else 0.6
    k = 4
    left = {p: i for i, p in enumerate(lexical[:FUSION_DEPTH], 1)}
    right = {p: i for i, p in enumerate(dense[:FUSION_DEPTH], 1)}
    ranks = {p: (left.get(p), right.get(p)) for p in left.keys() | right.keys()}
    scores = {
        p: (weight / (k + a) if a else 0) + (1 / (k + b) if b else 0) for p, (a, b) in ranks.items()
    }
    ordered = sorted(scores, key=lambda p: (-scores[p], left.get(p, FUSION_DEPTH + 1), p))
    # A large limit or dedupe may exhaust the pool. Continue in semantic order
    # without allowing deeper matches to perturb earlier pages.
    for i, p in enumerate(dense[FUSION_DEPTH:], FUSION_DEPTH + 1):
        if p not in scores:
            ordered.append(p)
            scores[p] = min(weight, 1.0) / (k + i)
            ranks[p] = (None, i)
    return ordered, scores, ranks


def rank(
    db,
    matrix,
    query_vector,
    include_all,
    limit,
    *,
    dedupe=False,
    edition=None,
    hybrid_query=None,
    evidence=False,
):
    """Rank by cosine, optionally fusing by passage ID before resolving citations."""
    np = numpy()
    values = similarities(matrix, query_vector)
    sources = {}
    if edition or dedupe:
        sources = dict(db.execute("SELECT id,source FROM passages WHERE hidden<=?", (include_all,)))
        if edition:
            allowed = {s for s in set(sources.values()) if retrieval.editions.matches(s, edition)}
            sources = {i: s for i, s in sources.items() if s in allowed}
        ids = np.fromiter(sources, dtype=np.int64)
    else:
        ids = np.fromiter(
            (i for (i,) in db.execute("SELECT id FROM passages WHERE hidden<=?", (include_all,))),
            dtype=np.int64,
        )
    ids.sort()
    # Interleave the independently ranked phrasings. Cosines across languages
    # can have different baselines, so a global maximum can bury one language.
    order = np.argsort(-values[ids - 1], axis=0, kind="stable")
    # Compare with a fixed depth before truncation so --limit 1 works too.
    baseline = None
    if evidence and len(ids):
        offsets = order[min(4, len(ids) - 1)]
        baseline = values[ids[offsets] - 1, np.arange(values.shape[1])]
    depth = limit if hybrid_query is None else max(limit, FUSION_DEPTH)
    if not dedupe:
        order = order[:depth]
    scores = {}
    matched = {}
    for pos, offset in enumerate(order.flat):
        i = int(ids[offset])
        if i not in scores:
            column = pos % values.shape[1]
            scores[i] = values[i - 1, column]
            matched[i] = column
            if not dedupe and len(scores) == depth:
                break
    candidates = list(scores)
    ranks = reader = None
    if hybrid_query is not None:
        lexical, complete = [], False
        if any(retrieval.tokens(hybrid_query)):
            pool = retrieval.lexical_candidates(
                db, hybrid_query, include_all, FUSION_DEPTH, edition=edition
            )
            lexical, reader, complete = pool.ids, pool.reader, pool.complete
        candidates, scores, ranks = fuse(lexical, candidates, complete)
        matched = {i: q for i, q in matched.items() if ranks[i][1] is not None}
    return list(
        retrieval.results(
            db,
            candidates,
            scores,
            sources,
            include_all,
            limit,
            dedupe,
            edition,
            query_indices=matched if values.shape[1] > 1 else None,
            ranks=ranks,
            reader=reader,
            similarity=(values, baseline) if baseline is not None else None,
        )
    )


def search(
    root,
    query,
    model,
    include_all,
    limit,
    *,
    dedupe=False,
    edition=None,
    expand=(),
    fmt=DEFAULT_FORMAT,
    hybrid=False,
    encoder=None,
    evidence=False,
):
    np = numpy()
    path = root / FORMATS[fmt]
    dtype = dtype_for(path)
    try:
        with closing(connect(root / retrieval.INDEX)) as db:
            db.row_factory = sqlite3.Row
            count, last = db.execute("SELECT count(*), max(id) FROM passages").fetchone()
            if count != (last or 0) or path.stat().st_size != count * DIM * dtype.itemsize:
                raise ValueError("Vector index size mismatch. Repeat build with --model")
            if not count:
                return []
            matrix = np.memmap(path, dtype=dtype, mode="r", shape=(count, DIM))
            if encoder is None:
                encoder = Encoder(model)
            vector = encoder.encode([query, *expand], query=True)
            return rank(
                db,
                matrix,
                vector,
                include_all,
                limit,
                dedupe=dedupe,
                edition=edition,
                hybrid_query=" ".join([query, *expand]) if hybrid else None,
                evidence=evidence,
            )
    except sqlite3.DatabaseError as exc:
        raise ValueError("Invalid semantic index. Repeat build with --model") from exc
