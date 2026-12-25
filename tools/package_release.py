"""Verify Python distributions and build the agent skill archive. Requires Python 3.11+."""

import hashlib
import json
import os
import re
import subprocess
import sys
import tarfile
import tempfile
import zipfile
from email.parser import BytesParser
from pathlib import Path

import tomllib

ROOT = Path(__file__).resolve().parents[1]
DIST = ROOT / "dist"
SKILL = (
    "LICENSE",
    "README.md",
    "README.ko.md",
    "SKILL.md",
    "agents/openai.yaml",
    "scripts/__init__.py",
    "scripts/corpus.py",
    "scripts/context.py",
    "scripts/editions.py",
    "scripts/parsers.py",
    "scripts/retrieval.py",
    "scripts/semantic.py",
    "scripts/service.py",
    "pyproject.toml",
)


def require(condition, message):
    if not condition:
        raise SystemExit(message)


def release_version():
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    version = project["version"]
    require(re.fullmatch(r"\d+\.\d+\.\d+", version), "Expected a stable X.Y.Z version")
    if os.environ.get("GITHUB_REF_TYPE") == "tag":
        require(os.environ.get("GITHUB_REF_NAME") == f"v{version}", "Tag/version mismatch")
    return version


def verify_python(wheel, source, version):
    stem = f"corpus_skill-{version}"
    with zipfile.ZipFile(wheel) as whl, tarfile.open(source) as sdist:

        def read_source(name):
            return sdist.extractfile(f"{stem}/{name}").read()

        for data in (whl.read(f"{stem}.dist-info/METADATA"), read_source("PKG-INFO")):
            meta = BytesParser().parsebytes(data)
            require(meta["Name"] == "corpus-skill" and meta["Version"] == version, "Wrong package")
            require(meta["License-Expression"] == "MIT", "Expected MIT license metadata")
            require(meta.get_all("License-File") == ["LICENSE"], "Missing LICENSE metadata")
            require(
                all("extra ==" in dep for dep in meta.get_all("Requires-Dist", [])),
                "Base CLI must have no runtime dependencies",
            )
            require(
                {"pdf", "hwp", "ocr", "pandoc", "documents", "tokens", "semantic"}
                <= set(meta.get_all("Provides-Extra", [])),
                "Missing optional install groups",
            )

        for name in SKILL:
            if name == "LICENSE":
                member = f"{stem}.dist-info/licenses/LICENSE"
            elif name.startswith("scripts/"):
                member = name.replace("scripts/", "corpus_skill/")
            else:
                continue
            require(
                whl.read(member) == read_source(name) == (ROOT / name).read_bytes(),
                f"Distribution mismatch: {name}",
            )


def build_skill(path):
    with zipfile.ZipFile(path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name in SKILL:
            archive.write(ROOT / name, f"corpus-skill/{name}")

    with tempfile.TemporaryDirectory() as tmp, zipfile.ZipFile(path) as archive:
        archive.extractall(tmp)
        root = Path(tmp)
        skill = root / "corpus-skill"
        require(
            "name: corpus-skill" in (skill / "SKILL.md").read_text(encoding="utf-8"),
            "Missing skill name",
        )
        notes = root / "notes"
        notes.mkdir()
        (notes / "example.txt").write_text("회의 일정 확정", encoding="utf-8")

        def run(*args):
            return json.loads(
                subprocess.check_output(
                    [
                        sys.executable,
                        "-S",
                        str(skill / "scripts/corpus.py"),
                        *args,
                        "--out",
                        "index",
                    ],
                    cwd=root,
                )
            )

        require(run("add", "notes")["files"] == 1, "Skill add failed")
        require(run("verify", "--src", "notes")["outputs"] == "intact", "Verification failed")
        require(run("search", "일정")["source"] == "example.txt", "Skill search failed")
        hit = run("search", "--mode", "bm25", "확정된 회의일정")
        require(hit["source"] == "example.txt" and hit["score"] > 0, "BM25 search failed")
        packed = run("context", "일정", "--budget", "200", "--encoding", "bytes")
        require(packed["source"] == "example.txt" and "일정" in packed["text"], "Context failed")
        (notes / "example_v2.txt").write_text("회의  일정 확정", encoding="utf-8")
        run("build", "--src", "notes")
        grouped = run("search", "--mode", "bm25", "회의", "--dedupe")
        require(len(grouped["alternates"]) == 1, "Document grouping failed")
        filtered = run("search", "--mode", "bm25", "회의", "--edition", "v2")
        require(filtered["source"] == "example_v2.txt", "Edition selection failed")


def main():
    version = release_version()
    wheel = DIST / f"corpus_skill-{version}-py3-none-any.whl"
    source = DIST / f"corpus_skill-{version}.tar.gz"
    skill = DIST / f"corpus-skill-v{version}.zip"
    sums = DIST / "SHA256SUMS.txt"
    files = (wheel, source, skill)
    require(set(DIST.iterdir()) <= {*files, sums}, "Unexpected files in dist/")
    verify_python(wheel, source, version)
    build_skill(skill)
    sums.write_text(
        "".join(f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n" for f in files),
        encoding="ascii",
        newline="\n",
    )
    print(f"Verified corpus-skill v{version} and generated {sums.name}")


if __name__ == "__main__":
    main()
