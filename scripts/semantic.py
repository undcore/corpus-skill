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
VECTORS = "VECTORS.f32"
DIM = 384
WIDTH = DIM * 4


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


def passages(index):
    with closing(connect(index)) as db:
        for row, snippet in db.execute("SELECT id,snippet FROM passages ORDER BY id"):
            yield row - 1, snippet


def build(index, target, model, previous=None, *, progress=None):
    """Write a dense float32 row per passage. Only use verified previous outputs."""
    np = numpy()
    cache = {}
    old = None
    if previous:
        old_index, old_file = previous
        for row, snippet in passages(old_index):
            cache[hashlib.sha256(snippet.encode()).digest()] = row
        if cache:
            old = np.memmap(old_file, mode="r", dtype="<f4").reshape(-1, DIM)
    pending = {}
    count = 0
    with target.open("wb") as stream:
        for row, snippet in passages(index):
            if row != count:
                raise ValueError("Non-contiguous passage IDs")
            count += 1
            key = hashlib.sha256(snippet.encode()).digest()
            if key in cache:
                stream.write(old[cache[key]].tobytes())
            else:
                pending.setdefault(snippet, []).append(row)
                stream.write(bytes(WIDTH))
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
                for text, vector in zip(texts, vectors):
                    for row in pending[text]:
                        stream.seek(row * WIDTH)
                        stream.write(vector.tobytes())
                if progress:
                    progress(start + len(texts), len(ordered))
    return {
        "vectors": count,
        "encoded": len(pending),
        "reused_vectors": count - sum(map(len, pending.values())),
    }


def rank(db, matrix, query_vector, include_all, limit, *, dedupe=False, edition=None):
    """Exact cosine ranking of normalized vectors in passage ID order."""
    np = numpy()
    values = matrix @ np.atleast_2d(query_vector).T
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
    if not dedupe:
        order = order[:limit]
    scores = {}
    matched = {}
    for pos, offset in enumerate(order.flat):
        i = int(ids[offset])
        if i not in scores:
            column = pos % values.shape[1]
            scores[i] = values[i - 1, column]
            matched[i] = column
            if not dedupe and len(scores) == limit:
                break
    candidates = list(scores)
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
        )
    )


def search(root, query, model, include_all, limit, *, dedupe=False, edition=None, expand=()):
    np = numpy()
    path = root / VECTORS
    try:
        with closing(connect(root / retrieval.INDEX)) as db:
            db.row_factory = sqlite3.Row
            count, last = db.execute("SELECT count(*), max(id) FROM passages").fetchone()
            if count != (last or 0) or path.stat().st_size != count * WIDTH:
                raise ValueError("Vector index size mismatch. Repeat build with --model")
            if not count:
                return []
            matrix = np.memmap(path, dtype="<f4", mode="r", shape=(count, DIM))
            vector = Encoder(model).encode([query, *expand], query=True)
            return rank(db, matrix, vector, include_all, limit, dedupe=dedupe, edition=edition)
    except sqlite3.DatabaseError as exc:
        raise ValueError("Invalid semantic index. Repeat build with --model") from exc
