"""Build, verify and search a local, source-linked Markdown corpus."""

import argparse
import fnmatch
import hashlib
import json
import os
import re
import signal
import stat
import sys
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import contextmanager
from importlib.util import find_spec
from pathlib import Path
from types import SimpleNamespace

if __package__:
    from . import context, retrieval, semantic, service
    from . import parsers as p
else:
    import context
    import parsers as p
    import retrieval
    import semantic
    import service

DEFAULTS = """
.* __pycache__ node_modules venv *.pem *.key *.p12 *.pfx *.kdbx *.jks *.keystore
id_rsa* id_ed25519* id_ecdsa* *credential* *secret* *password* *private_key*
*api_key* *access_token* token.* tokens.* *.env *.env.* *.auth *.cookie cookies.*
*개인정보* *비밀번호* *주민등록* *-wal *-shm *-journal *.kdb *.ppk *.p8
*api-key* *access-token* *private-key* *.ovpn *.gpg *.asc *.p7b
""".split()
DATABASES = ["*.db", "*.sqlite", "*.sqlite3"]
STATE = ".corpus-state.json"
MANIFEST = "MANIFEST.jsonl"
BAD = retrieval.REVIEW
UTF = "utf-8"

# Released v0.3.5–7 hashes (LF release or CRLF checkout). v0.4.0 changes
# tool discovery and missing-dependency diagnostics, not successful extracts.
# Invalidate this allowlist when extraction semantics change.
PRIOR_BUILDER = {
    "845dd4344cec01154bd61d22abd17fffaecf76812233aa01dceaedf439c4d3c2",
    "adaaa48c2918a4d0b2da8320e102322a76e52c175bbeaadf195905447eb73b66",
    "cf1abb9cbb1c9a3d2c95e3bc09111991cb8240edce0d29e6bc322e85935916b6",
    "d56ed6296a506f289d570a63638e118df0dd58d93ea7be21556f20ef319ca01c",
    "4f4ea9766a9aebca80dc47e0995f1e045a1c82687f094e690c5976025095579f",
    "c55f3c9400be65eafea6fb6cbc53d7592935e72c814327f0509a8d1e40a1751a",
}
PRIOR_PARSERS = {
    "8112c8ed6bca686e3f8b43d321c13e3943e21f4f6a6645e48f3c3bff39f3f795",
    "e2f45f29ac91302538dc885372b6482f7ce1a5a3822f3d0ca66cb017d0cb313a",
}
PRIOR_RETRIEVAL = {
    "35ab1aee0ff968aada75aff0c92ee379b2d3027e4c08f70b23c8506f6a25f19f",
    "c129b6ad27fa8acdf3a8180267b542e50b775ff70328646d5b1419b84f1947e0",
}


def compatible(old, current, prior, prior_helpers=()):
    return old == current or (
        isinstance(old, list)
        and len(old) == 2
        and old[0] in prior
        and (old[1] == current[1] or old[1] in prior_helpers)
    )


def dump(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def digest(value):
    return hashlib.sha256(value.encode(UTF)).hexdigest()


linked = retrieval.linked
md_name = retrieval.md_name


def scan(src, extra, include_sqlite=False, *, stamps=None):
    rules = DEFAULTS + extra + ([] if include_sqlite else DATABASES)
    ignore = src / ".corpusignore"
    if ignore.is_file() and not linked(ignore):
        rules += [
            s
            for line in ignore.read_text(encoding="utf-8-sig").splitlines()
            if (s := line.strip()) and not s.startswith("#")
        ]
    rules = [rule.casefold().replace("\\", "/").removeprefix("./").strip("/") for rule in rules]
    files = {}
    skipped = 0

    patterns = [
        re.compile("|".join(fnmatch.translate(rule) for rule in rules if ("/" in rule) == slash))
        if any(("/" in rule) == slash for rule in rules)
        else None
        for slash in (False, True)
    ]

    def walk(folder, prefix=""):
        nonlocal skipped
        with os.scandir(folder) as entries:
            ordered = sorted(entries, key=lambda e: e.name)
        for entry in ordered:
            rel = prefix + entry.name
            if any(
                pat and pat.match(value.casefold())
                for pat, value in zip(patterns, (entry.name, rel))
            ):
                skipped += 1
                continue
            info = entry.stat(follow_symlinks=False)
            if (
                stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
            ):
                skipped += 1
            elif stat.S_ISDIR(info.st_mode):
                walk(entry.path, rel + "/")
            elif stat.S_ISREG(info.st_mode):
                files[rel] = Path(entry.path)
                if stamps is not None:
                    stamps[rel] = (info.st_size, info.st_mtime_ns, info.st_ctime_ns, info.st_ino)
            else:
                skipped += 1

    walk(src)
    return files, skipped


def tools():
    langs = []
    if p.TESSERACT:
        try:
            code, out, _ = p.run([p.TESSERACT, *p.TESS_ARGS, "--list-langs"], timeout=10)
            if not code:
                langs = sorted(
                    s.strip()
                    for s in out.decode(UTF, "replace").splitlines()
                    if re.fullmatch(r"[\w/-]+", s.strip())
                )
        except (OSError, p.subprocess.TimeoutExpired):
            pass
    return {
        "python": sys.version.split()[0],
        "pandoc": bool(p.pandoc_path()),
        "pdftotext": bool(p.PDFTOTEXT),
        "pdftoppm": bool(p.PDFTOPPM),
        "soffice": bool(p.SOFFICE),
        "tesseract": bool(p.TESSERACT),
        "languages": langs,
        **{k: bool(find_spec(k)) for k in ("olefile", "pypdf", "PIL")},
    }


def write(path, text):
    path.write_text(text, encoding=UTF, newline="\n")


def inventory(root):
    result = {}
    for file in root.rglob("*"):
        if linked(file):
            raise ValueError("Links in output are not supported")
        if file.is_file() and file != root / STATE:
            result[file.relative_to(root).as_posix()] = p.sha256_of(file)
    return result


def read_state(out, src=None):
    state = out / STATE
    if not state.is_file() or linked(state):
        raise ValueError("Choose an empty output folder or a corpus created by this tool")
    meta = json.loads(state.read_text(encoding=UTF))
    if meta.get("format") != 1 or (src and meta["root_id"] != digest(str(src))):
        raise ValueError("Source root or format mismatch. Choose a new output folder")
    return meta


def load(out, src=None, create=False):
    if create and (not out.exists() or not any(out.iterdir())):
        return {}, {}
    meta = read_state(out, src)
    actual = inventory(out)
    if actual != meta["outputs"]:
        delta = sorted(
            k
            for k in actual.keys() | meta["outputs"].keys()
            if actual.get(k) != meta["outputs"].get(k)
        )
        raise ValueError(
            "Output changed. Preserve edits and rebuild into an empty folder: " + dump(delta[:5])
        )
    rows = {}
    for line in (out / MANIFEST).read_text(encoding=UTF).splitlines():
        row = json.loads(line)
        key = row["source"]
        if key in rows or row["corpus_md"] != md_name(key) or row["corpus_md"] not in actual:
            raise ValueError("Invalid manifest entry")
        rows[key] = row
    return meta, rows


def extract(path, key, sha, duplicate, args, stage):
    ext = path.suffix.lower()
    row = dict(
        source=key,
        sha256=sha,
        bytes=path.stat().st_size,
        category=p.category_of(Path(key), ext),
        corpus_md=md_name(key),
    )

    def save_image(image_id, data):
        target = stage / "review" / (image_id + ".img")
        try:
            with target.open("xb") as f:
                f.write(data)
        except FileExistsError:
            pass

    opt = SimpleNamespace(
        ocr=args.ocr,
        langs=args.langs,
        legacy_doc=args.legacy_doc,
        transcripts=args.transcripts,
        review=[],
        errors=[],
        transcribed=0,
        save_image=save_image,
    )
    result = p.Result()
    if duplicate:
        row["duplicate_of"] = duplicate
        result.parser, result.status = "sha256", "duplicate"
        result.body = f"[Identical source]({Path(md_name(duplicate)).name}) · {dump(duplicate)}"
    else:
        try:
            result = p.parse_file(path, Path(key), ext, row["bytes"], opt)
        except ImportError as exc:
            result.status, result.parser = "unsupported", "dependency"
            result.warnings = [f"Missing {exc}"]
        except Exception as exc:
            result.status, result.parser = "failed", "extractor"
            result.warnings = [type(exc).__name__]
        if p.sha256_of(path) != sha:
            raise ValueError("Source changed during extraction. Retry the build")
    if opt.errors and result.status != "failed":
        result.status = "partial"
    elif opt.review and result.status.startswith("ok"):
        result.status = "needs_review"
    row.update(
        parser=result.parser,
        status=result.status,
        warnings=result.warnings + opt.errors,
        **result.meta,
    )
    if opt.transcribed:
        row["transcripts"] = opt.transcribed
    front = "\n".join(f"{k}: {dump(v)}" for k, v in row.items())
    write(
        stage / row["corpus_md"],
        f"---\n{front}\n---\n\n# {dump(key)}\n\n{result.body}\n",
    )
    if opt.review:
        row["review"] = opt.review
    return row


def reports(stage, rows, skipped):
    write(stage / MANIFEST, "".join(dump(r) + "\n" for r in rows))
    counts = Counter(r["status"] for r in rows)
    lines = [
        "# Coverage",
        "",
        f"Included files: {len(rows)}",
        f"Skipped files or directory roots: {skipped}",
        "",
        "Counts measure processing status. Check the source for extraction accuracy.",
        "",
    ]
    lines += [f"- {k}: {v}" for k, v in sorted(counts.items())]
    lines += ["", "## Inspect", ""]
    index = ["# Sources", ""]
    queue = {}
    for row in rows:
        item = f"- [{row['status']}]({row['corpus_md']}) {dump(row['source'])}"
        index.append(item)
        if row["status"] in BAD or row["warnings"] or row.get("review"):
            lines.append(item + " " + dump(row["warnings"]))
        for entry in row.get("review", []):
            sha = entry["img_sha"]
            record = queue.setdefault(
                sha,
                dict(
                    img_sha=sha,
                    image="review/" + sha + ".img",
                    confidence=entry["confidence"],
                    ocr=entry["ocr"],
                    occurrences=[],
                ),
            )
            record["occurrences"].append(dict(source=row["source"], label=entry["label"]))
    write(stage / "INDEX.md", "\n".join(index) + "\n")
    write(stage / "COVERAGE.md", "\n".join(lines) + "\n")
    write(stage / "review_queue.jsonl", "".join(dump(v) + "\n" for v in queue.values()))
    write(stage / ".gitignore", "*\n")
    return dict(
        files=len(rows),
        skipped=skipped,
        statuses=dict(counts),
        review_images=len(queue),
    )


def embedding_progress(done, total):
    if total >= 1024 and (done % 1024 == 0 or done == total):
        print(f"Embedded {done}/{total} distinct passages", file=sys.stderr, flush=True)


def unchanged_summary(rows, skipped, chunks, fmt):
    summary = dict(
        files=len(rows),
        skipped=skipped,
        chunks=chunks,
        reused=len(rows),
        removed=0,
        statuses=dict(Counter(r["status"] for r in rows)),
        review_images=len({item["img_sha"] for r in rows for item in r.get("review", [])}),
        index_mode="unchanged",
        reused_chunks=chunks,
    )
    if fmt:
        summary.update(vector_format=fmt, vectors=chunks, encoded=0, reused_vectors=chunks)
    return summary


@contextmanager
def finish_publication():
    """Defer Ctrl+C during the short multi-file replacement step."""
    if threading.current_thread() is not threading.main_thread():
        yield
        return
    interrupted = []
    previous = signal.signal(signal.SIGINT, lambda *args: interrupted.append(True))
    try:
        yield
    finally:
        signal.signal(signal.SIGINT, previous)
    if interrupted:
        raise KeyboardInterrupt


class NeedsFull(ValueError):
    """A global setting or duplicate dependency crosses a requested scope."""


def ignore_hash(src):
    path = src / ".corpusignore"
    return p.sha256_of(path) if path.is_file() and not linked(path) else None


def selection(paths, keys):
    wanted = set()
    for value in paths:
        path = Path(value)
        if path.anchor or ".." in path.parts or not path.parts:
            raise ValueError("Use a source-relative file or directory for --only")
        key = path.as_posix()
        hits = {name for name in keys if name == key or name.startswith(key + "/")}
        if not hits:
            raise ValueError(f"Unknown or excluded --only path: {key}")
        wanted.update(hits)
    return wanted


def build(args, src, out, meta, old, *, detected=None):
    existing = semantic.stored_format(meta)
    fmt = args.vector_format or meta.get("vector_format", semantic.DEFAULT_FORMAT)
    filename = semantic.FORMATS[fmt]
    model = args.model
    if existing and not args.drop_vectors and not model:
        if not os.getenv("CORPUS_MODEL"):
            raise ValueError(
                "This corpus uses vectors. Supply --model, CORPUS_MODEL or --drop-vectors"
            )
        model = Path(os.environ["CORPUS_MODEL"])
    if args.vector_format and not model:
        raise ValueError("--vector-format requires a vector build with --model")
    if model:
        model = model.resolve()
        if model.is_relative_to(src) or model.is_relative_to(out):
            raise ValueError("Keep the model outside the source and corpus")
        semantic.check_model(model)
    env = tools()
    args.langs = args.langs or ("kor+eng" if {"kor", "eng"} <= set(env["languages"]) else "eng")
    if args.ocr and not set(args.langs.split("+")) <= set(env["languages"]):
        raise ValueError("OCR language unavailable. Check doctor and --langs")
    trans = {}
    if args.transcripts:
        if not args.ocr or not args.transcripts.is_dir():
            raise ValueError("--transcripts requires --ocr and an existing directory")
        trans = {
            f.name: p.sha256_of(f)
            for f in args.transcripts.glob("*.md")
            if not linked(f) and re.fullmatch(r"[a-f0-9]{64}\.md", f.name)
        }
    config = dict(
        ocr=args.ocr,
        langs=args.langs,
        legacy_doc=args.legacy_doc,
        env=env,
        transcripts=trans,
        code=[p.sha256_of(Path(f)) for f in (__file__, p.__file__)],
    )
    ignore = ignore_hash(src)
    files, skipped = scan(src, args.exclude, args.include_sqlite)
    if ignore != ignore_hash(src):
        raise ValueError("Ignore rules changed during scan. Retry the build")
    only = getattr(args, "only", None)
    scope = detected
    if only:
        scope = selection(only, files.keys() | old.keys())
    saved = meta.get("config", {})
    same_config = compatible(saved.get("code"), config["code"], PRIOR_BUILDER, PRIOR_PARSERS) and (
        dict(saved, code=config["code"]) == config
    )
    if scope is not None:
        if (
            not same_config
            or args.exclude != meta.get("exclude")
            or args.include_sqlite != meta.get("include_sqlite")
            or ignore != meta.get("ignore_hash")
            or bool(existing) != bool(model)
            or (existing and (existing != fmt or meta.get("embedding") != semantic.MODEL_ID))
        ):
            raise NeedsFull("Run a full build with matching settings before selective refresh")
        files = {k: v for k, v in files.items() if k in scope}
        files.update({k: None for k in old if k not in scope})

    # Prefer searchable first-party content as the canonical copy.
    def priority(key):
        rel = Path(key)
        category = p.category_of(rel, rel.suffix.lower())
        return (category in {"third_party", "build_or_binary"}, key)

    files = {k: files[k] for k in sorted(files, key=priority)}
    first = {}
    jobs = []
    with ThreadPoolExecutor(max_workers=args.workers) as pool:
        hashes = pool.map(p.sha256_of, (path for path in files.values() if path is not None))
        for key, path in files.items():
            sha = next(hashes) if path is not None else old[key]["sha256"]
            if path is None and old[key].get("duplicate_of") != first.get(sha):
                raise NeedsFull("Duplicate ownership changed outside --only. Run a full build")
            jobs.append((key, sha, first.get(sha)))
            first.setdefault(sha, key)
    previous = meta.get("outputs", {})
    metrics = dict(
        checked_sources=sum(v is not None for v in files.values()),
        scope="selected" if scope is not None else "all",
    )
    index = retrieval.INDEX
    index_code = [p.sha256_of(Path(m.__file__)) for m in (retrieval, retrieval.editions)]
    can_reuse = index in previous and compatible(
        meta.get("index_code"), index_code, PRIOR_RETRIEVAL
    )
    reused = {
        key
        for key, sha, dup in jobs
        if not args.force
        and same_config
        and (prev := old.get(key))
        and prev["sha256"] == sha
        and prev.get("duplicate_of") == dup
        and (files[key] is None or prev["status"] not in {"failed", "unsupported"})
    }
    unchanged = can_reuse and len(reused) == len(files) and list(old) == list(files)
    reusable = existing and meta.get("embedding") == semantic.MODEL_ID
    keep_vectors = unchanged and model and reusable and existing == fmt
    if (
        unchanged
        and (keep_vectors or (not model and not existing))
        and args.exclude == meta.get("exclude")
        and args.include_sqlite == meta.get("include_sqlite")
        and skipped == meta.get("skipped")
        and ignore == meta.get("ignore_hash")
    ):
        # load() already checked every output. No staging or writes on a no-op.
        print(
            dump(unchanged_summary(old.values(), skipped, meta["chunks"], existing) | metrics),
            flush=True,
        )
        return 0
    out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=out.parent, prefix=".corpus-") as temp:
        stage = Path(temp)
        for subdir in ("files", "review"):
            (stage / subdir).mkdir()

        def process(job):
            key, sha, dup = job
            return extract(files[key], key, sha, dup, args, stage)

        with ThreadPoolExecutor(max_workers=args.workers) as pool:
            pending = [job for job in jobs if job[0] not in reused]
            changed = {r["source"]: r for r in pool.map(process, pending)}
        rows = [old[k] if k in reused else changed[k] for k in files]
        kept = {old[k]["corpus_md"] for k in reused}
        for row in rows:
            for item in row.get("review", []):
                rel = "review/" + item["img_sha"] + ".img"
                if (stage / rel).exists():
                    sha = p.sha256_of(stage / rel)
                else:
                    kept.add(rel)
                    sha = previous.get(rel)
                if sha != item["img_sha"]:
                    raise ValueError("Review image mismatch")
        summary = reports(stage, rows, skipped)
        ranges = {}
        if unchanged:
            kept.add(index)
            chunks = meta["chunks"]
            summary.update(index_mode="unchanged", reused_chunks=chunks)
        elif can_reuse and reused:
            chunks, ranges = retrieval.refresh_index(stage, rows, out / index, reused)
            copied = sum(length for _, _, length in ranges.values())
            summary.update(index_mode="incremental", reused_chunks=copied)
        else:
            chunks = retrieval.build_index(stage, rows, fallback=out if reused else None)
            summary.update(index_mode="full", reused_chunks=0)
        summary["chunks"] = chunks
        if model:
            summary["vector_format"] = fmt
            if keep_vectors:
                kept.add(filename)
                summary.update(vectors=chunks, encoded=0, reused_vectors=chunks)
            else:
                previous_vectors = (
                    (out / index, out / semantic.FORMATS[existing]) if reusable else None
                )
                summary.update(
                    semantic.build(
                        (out if unchanged else stage) / index,
                        stage / filename,
                        model,
                        previous_vectors,
                        progress=embedding_progress,
                        fallback=out if reused and not unchanged else None,
                        ranges=ranges,
                    )
                )
        outputs = {name: previous[name] for name in kept}
        outputs.update(inventory(stage))
        state = dict(
            format=1,
            chunks=chunks,
            index_code=index_code,
            root_id=digest(str(src)),
            include_sqlite=args.include_sqlite,
            config=config,
            exclude=args.exclude,
            skipped=skipped,
            ignore_hash=ignore,
            outputs=outputs,
        )
        if model:
            state["embedding"] = semantic.MODEL_ID
            state["vector_format"] = fmt
        write(stage / STATE, dump(state) + "\n")
        if out.exists() and inventory(out) != previous:
            raise ValueError("Output changed during build")
        with finish_publication():
            out.mkdir(exist_ok=True)
            # A Windows reader may still hold the old SQLite file. Try this
            # replacement before publishing any manifest or Markdown changes.
            for name in sorted(outputs, key=lambda name: name != index):
                if previous.get(name) != outputs[name]:
                    (out / name).parent.mkdir(exist_ok=True)
                    for attempt in range(5):
                        try:
                            (stage / name).replace(out / name)
                            break
                        except PermissionError:
                            if name != index or attempt == 4:
                                raise
                            time.sleep(0.1)
            for name in previous.keys() - outputs.keys():
                (out / name).unlink()
            (stage / STATE).replace(out / STATE)
        summary.update(
            reused=len(reused),
            removed=len(old.keys() - files.keys()),
        )
        print(dump(summary | metrics), flush=True)
        return int(any(row["status"] in {"failed", "unsupported"} for row in rows))


def snapshot(args, src):
    if linked(src) or not src.is_dir():
        raise ValueError("Watch source missing or replaced by link")
    stamps = {}
    _, skipped = scan(src, args.exclude, args.include_sqlite, stamps=stamps)
    trans = {}
    if args.transcripts:
        trans = {
            f.name: p.sha256_of(f)
            for f in args.transcripts.glob("*.md")
            if not linked(f) and re.fullmatch(r"[a-f0-9]{64}\.md", f.name)
        }
    return stamps, (ignore_hash(src), trans, skipped)


def watch(args, src, out, meta, rows):
    """Keep only pre-build snapshots. Periodic hashing catches silent edits."""
    baseline = snapshot(args, src)
    code = build(args, src, out, meta, rows)
    if code:
        return code
    deadline = time.monotonic() + args.audit_seconds
    last = baseline
    print("Watching. Press Ctrl+C to stop.", file=sys.stderr, flush=True)
    while True:
        time.sleep(args.interval)
        try:
            current = snapshot(args, src)
        except FileNotFoundError:
            if not src.is_dir():
                raise
            continue
        stamps, settings = current
        prior, previous = baseline
        audit = time.monotonic() >= deadline
        changed = {k for k in stamps.keys() | prior.keys() if stamps.get(k) != prior.get(k)}
        stable = {k for k in changed if stamps.get(k) == last[0].get(k)}
        settled = settings == last[1]
        last = current
        if not audit and not (stable or (settings != previous and settled)):
            continue
        full = audit or settings != previous
        meta, rows = load(out, src)
        if linked(src) or not src.is_dir():
            raise ValueError("Watch source unavailable")
        try:
            code = build(args, src, out, meta, rows, detected=None if full else stable)
        except NeedsFull:
            code = build(args, src, out, meta, rows)
            full = True
        if code:
            return code
        if full:
            baseline = current
            deadline = time.monotonic() + args.audit_seconds
        else:
            prior = prior.copy()
            for key in stable:
                if key in stamps:
                    prior[key] = stamps[key]
                else:
                    prior.pop(key, None)
            baseline = prior, previous


def verify(src, meta, rows):
    files, skipped = scan(src, meta["exclude"], meta["include_sqlite"])
    changed = [k for k in files.keys() & rows.keys() if p.sha256_of(files[k]) != rows[k]["sha256"]]
    added, removed = files.keys() - rows.keys(), rows.keys() - files.keys()
    print(
        dump(
            dict(
                files=len(files),
                skipped=skipped,
                added=sorted(added),
                removed=sorted(removed),
                changed=sorted(changed),
                outputs="intact",
            )
        )
    )
    return int(bool(added or removed or changed))


def check_output(root, name, expected):
    path = root / name
    if (
        not path.is_file()
        or linked(path)
        or linked(path.parent)
        or p.sha256_of(path) != expected.get(name)
    ):
        raise ValueError(f"Output changed: {name}. Preserve edits and rebuild in an empty folder")


def vector_format(meta):
    fmt = semantic.stored_format(meta)
    if (
        retrieval.INDEX not in meta["outputs"]
        or meta.get("embedding") != semantic.MODEL_ID
        or not fmt
    ):
        raise ValueError("Run build with --model before semantic or hybrid search")
    return fmt


def retrieve(args, out, encoder=None):
    if args.mode == "literal":
        rows = load(out)[1].values()
        hits = retrieval.literal(out, rows, args.query, args.all, args.limit)
    else:
        meta = read_state(out)
        expected = meta["outputs"]
        legacy_rows = None
        if retrieval.INDEX in expected:
            check_output(out, retrieval.INDEX, expected)
        else:
            legacy_rows = load(out)[1].values()
        query = " ".join([args.query, *args.expand])
        if args.mode in {"semantic", "hybrid"}:
            fmt = vector_format(meta)
            check_output(out, semantic.FORMATS[fmt], expected)
            hits = semantic.search(
                out,
                args.query,
                args.model,
                args.all,
                args.limit,
                dedupe=args.dedupe,
                edition=args.edition,
                expand=args.expand,
                fmt=fmt,
                hybrid=args.mode == "hybrid",
                encoder=encoder,
                evidence=args.command == "context" and args.evidence == "auto",
            )
        else:
            hits = list(
                retrieval.bm25(
                    out,
                    query,
                    args.all,
                    args.limit,
                    legacy_rows,
                    dedupe=args.dedupe,
                    edition=args.edition,
                )
            )
        checked = set()
        for hit in (item for leader in hits for item in (leader, *leader.get("alternates", []))):
            name = md_name(hit["source"])
            if name not in checked:
                check_output(out, name, expected)
                checked.add(name)
            hit["corpus_md"] = name
    return hits


def query_output(args, out, encoder=None):
    """Share evidence serialization and token counting with the persistent worker."""
    if args.command == "context":
        encoding, count = context.counter(args.encoding)
        hits = retrieve(args, out, encoder)
        output, stats = context.pack(
            hits,
            args.query,
            args.mode,
            args.budget,
            count,
            evidence=args.evidence,
            expand=args.expand,
        )
        return (output,), dict(stats, encoding=encoding)
    return (dump(hit) + "\n" for hit in retrieve(args, out, encoder)), None


def search(args, out):
    lines, stats = query_output(args, out)
    sys.stdout.writelines(lines)
    if stats is not None:
        if args.stats:
            print(dump(stats), file=sys.stderr)
        elif stats["encoding"] == "bytes" and args.encoding == "auto":
            print(
                "Using UTF-8 byte bound. Install the tokens extra and run corpus fetch-tokenizer for exact counts.",
                file=sys.stderr,
            )
    return 0


def serve(args, out):
    meta = read_state(out)
    fmt = vector_format(meta)
    for name in (retrieval.INDEX, semantic.FORMATS[fmt]):
        check_output(out, name, meta["outputs"])
    encoder = semantic.Encoder(args.model.resolve())
    return service.run(args, lambda request: query_output(request, out, encoder))


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    cli = argparse.ArgumentParser(
        prog="corpus",
        description=__doc__,
        epilog="Try: %(prog)s add ./docs   (keep the output outside ./docs)",
    )
    cli.add_argument("--help-all", action="help", help="Show all commands and optional tools")
    sub = cli.add_subparsers(dest="command", required=True, metavar="COMMAND")
    output = argparse.ArgumentParser(add_help=False)
    output.add_argument(
        "--out",
        type=Path,
        default=Path(os.getenv("CORPUS_OUT") or "./corpus"),
        help="Corpus directory (CORPUS_OUT or ./corpus)",
    )
    make = argparse.ArgumentParser(add_help=False)
    find = argparse.ArgumentParser(add_help=False)
    vectors = make.add_mutually_exclusive_group()
    vectors.add_argument(
        "--model", type=Path, help="Build local multilingual E5 vectors with this model directory"
    )
    vectors.add_argument(
        "--drop-vectors", action="store_true", help="Remove the optional vector index on refresh"
    )
    make.add_argument(
        "--vector-format",
        choices=tuple(semantic.FORMATS),
        help="Vector storage (default int16, preserves explicit format on refresh)",
    )
    find.add_argument(
        "--model", type=Path, help="Local E5 model directory for semantic or hybrid search"
    )
    make.add_argument(
        "--exclude",
        action="append",
        help="Additional glob, repeatable. Appended to saved exclusions",
    )
    make.add_argument("--reset-excludes", action="store_true", help="Forget saved CLI exclusions")
    make.add_argument(
        "--preview", action="store_true", help="List included paths without extracting or writing"
    )
    make.add_argument("--ocr", action="store_true", help="Run local Tesseract where supported")
    make.add_argument(
        "--include-sqlite", action="store_true", help="Include offline SQLite schema and counts"
    )
    make.add_argument("--langs", help="Tesseract languages, e.g. kor+eng")
    make.add_argument(
        "--transcripts",
        type=Path,
        help="Reviewed Markdown files named by image SHA-256",
    )
    make.add_argument("--legacy-doc", action="store_true", help="Allow local LibreOffice for .doc")
    make.add_argument("--workers", type=int, default=4, help="Extraction threads (default 4)")
    make.add_argument("--force", action="store_true", help="Reparse all included sources")
    scope = make.add_mutually_exclusive_group()
    scope.add_argument(
        "--only",
        action="append",
        metavar="PATH",
        help="Refresh a relative file or directory in an existing corpus (repeatable)",
    )
    scope.add_argument(
        "--watch", action="store_true", help="Build once, then refresh stable changes until Ctrl+C"
    )
    make.add_argument("--interval", type=float, help="Seconds between watch polls (default 5)")
    make.add_argument(
        "--audit-seconds", type=float, help="Seconds between full watch checks (default 900)"
    )
    find.add_argument(
        "--mode",
        choices=service.MODES,
        help="Exact substring by line, BM25, semantic or hybrid ranking",
    )
    find.add_argument(
        "--expand",
        action="append",
        default=[],
        metavar="TEXT",
        help="Add BM25 terms, a semantic query, or both in hybrid mode (repeatable)",
    )
    find.add_argument(
        "--all",
        action="store_true",
        help="Include review, partial and third-party text",
    )
    find.add_argument("--limit", type=int, help="Maximum number of retrieval candidates")
    find.add_argument(
        "--dedupe",
        action="store_true",
        help="Group similar ranked documents and retain alternate citations",
    )
    find.add_argument(
        "--edition", help="Filter ranked results by a filename label or exact relative source path"
    )
    add = sub.add_parser("add", parents=[output, make], help="Index or refresh one source folder")
    add.add_argument("src", type=Path, metavar="FOLDER")
    raw = sub.add_parser("search", parents=[output, find], help="Find matching lines (JSON Lines)")
    raw.add_argument("query")
    compact = argparse.ArgumentParser(add_help=False, parents=[output, find])
    compact.add_argument(
        "--evidence",
        choices=["auto", "off"],
        default="auto",
        help="Filter weak ranked context locally (default auto), or use legacy packing (off)",
    )
    compact.add_argument(
        "--budget",
        type=int,
        default=2000,
        help="Maximum output tokens including citations (default 2000)",
    )
    compact.add_argument(
        "--encoding",
        choices=["auto", *context.VOCABS, "bytes"],
        default="auto",
        help="auto uses cached o200k_base or a UTF-8 byte upper bound",
    )
    one = sub.add_parser(
        "context",
        parents=[compact],
        help="Pack cited passages into a token budget (BM25 by default)",
    )
    one.add_argument("query")
    one.add_argument(
        "--stats", action="store_true", help="Report budget, usage and counting mode on stderr"
    )
    if argv and argv[0] not in {"add", "search", "context", "-h", "--help"}:
        advanced_commands(sub, make, compact)
    args = cli.parse_args(argv)
    return dispatch(cli, args)


def advanced_commands(sub, make, compact):
    sub.add_parser("doctor", help="List available optional tools and OCR languages")
    vocab = sub.add_parser(
        "fetch-tokenizer", help="Cache an optional token vocabulary for offline use"
    )
    vocab.add_argument("--encoding", choices=list(context.VOCABS), default="o200k_base")
    download = sub.add_parser(
        "fetch-model", help="Download and verify the pinned multilingual E5 model"
    )
    download.add_argument("--model", type=Path, required=True)
    build_cmd = sub.add_parser("build", parents=[make], help="Index with explicit paths")
    check = sub.add_parser("verify", help="Compare the source and output hashes")
    for cmd in (build_cmd, check):
        cmd.add_argument("--out", type=Path, required=True)
        cmd.add_argument("--src", type=Path, required=True)
    worker = sub.add_parser(
        "serve",
        parents=[compact],
        help="Keep a local model loaded for stdin requests (hybrid by default)",
        description="Read one JSON object per line and flush one JSON reply per request. Stop with EOF or Ctrl+C.",
    )
    worker.add_argument(
        "--interactive",
        action="store_true",
        help="Read plain questions and print context. Type /quit to exit.",
    )


def dispatch(cli, args):
    if args.command == "fetch-tokenizer":
        context.counter(args.encoding, fetch=True)
        print(dump({"encoding": args.encoding, "cached": True}))
        return 0
    if args.command == "fetch-model":
        semantic.fetch_model(args.model.resolve())
        print(dump({"model": semantic.MODEL_ID}))
        return 0
    if args.command == "doctor":
        print(
            dump(
                {
                    **tools(),
                    "semantic_packages": {
                        name: find_spec(name) is not None
                        for name in ("numpy", "onnxruntime", "tokenizers")
                    },
                }
            )
        )
        return 0
    out = args.out.resolve()
    if args.command in {"search", "context", "serve"}:
        try:
            service.validate(args)
        except ValueError as exc:
            cli.error(str(exc))
        if args.command == "serve" or args.mode in {"semantic", "hybrid"}:
            if args.model is None and os.getenv("CORPUS_MODEL"):
                args.model = Path(os.environ["CORPUS_MODEL"])
            if args.model is None:
                cli.error("Supply --model or set CORPUS_MODEL for vector search or serve")
        elif args.model is not None:
            cli.error("Search with --model requires --mode semantic or hybrid")
        if args.command == "serve":
            return serve(args, out)
        return search(args, out)
    src = args.src.resolve()
    if not src.is_dir() or src.is_relative_to(out) or out.is_relative_to(src):
        cli.error("Use an existing source directory and separate, non-overlapping output")
    if args.command == "verify":
        return verify(src, *load(out, src))
    if not 1 <= args.workers <= 64:
        cli.error("Use 1 to 64 workers")
    if (args.only or args.watch) and (args.preview or args.force or args.drop_vectors):
        cli.error("Use a separate build for preview, force or dropping vectors")
    if not args.watch and (args.interval is not None or args.audit_seconds is not None):
        cli.error("Polling options require --watch")
    if args.watch:
        args.interval = 5 if args.interval is None else args.interval
        args.audit_seconds = 900 if args.audit_seconds is None else args.audit_seconds
        if not 0.1 <= args.interval <= args.audit_seconds <= 86400:
            cli.error("Use 0.1 <= interval <= audit-seconds <= 86400")
    if args.transcripts:
        tr = args.transcripts.resolve()
        if any(tr.is_relative_to(d) or d.is_relative_to(tr) for d in (src, out)):
            cli.error("Keep transcripts separate from source and output")
    meta, rows = load(out, src, create=True)
    saved = [] if args.reset_excludes else meta.get("exclude", [])
    args.exclude = list(dict.fromkeys(saved + (args.exclude or [])))
    if args.preview:
        files, skipped = scan(src, args.exclude, args.include_sqlite)
        print(dump({"included": list(files), "skipped": skipped}))
        return 0
    if args.watch:
        try:
            return watch(args, src, out, meta, rows)
        except KeyboardInterrupt:
            return 130
    return build(args, src, out, meta, rows)


def cli_entry():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding=UTF, newline="\n")
    try:
        sys.exit(main())
    except (OSError, ValueError, KeyError) as exc:
        sys.exit(f"corpus: {exc}")


if __name__ == "__main__":
    cli_entry()
