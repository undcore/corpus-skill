"""Local file extractors. Each result records its parser, coverage and warnings."""

import gzip
import hashlib
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import xml.etree.ElementTree as ET
import zipfile
import zlib
from collections import Counter
from contextlib import closing
from functools import lru_cache
from importlib.util import find_spec
from pathlib import Path


def find_tool(names, windows_files):
    """Prefer PATH, then standard Windows installs without editing PATH."""
    for name in names:
        found = shutil.which(name)
        if found:
            return found
    if os.name == "nt":
        for env in ("ProgramW6432", "ProgramFiles", "ProgramFiles(x86)"):
            root = os.environ.get(env)
            if not root:
                continue
            for relative in windows_files:
                candidate = Path(root) / relative
                if candidate.is_file():
                    return str(candidate)
    return None


@lru_cache(maxsize=1)
def pandoc_path():
    """Check PATH first and probe the optional bundle only when needed."""
    path = shutil.which("pandoc")
    if path or not find_spec("pypandoc"):
        return path
    from pypandoc import get_pandoc_path

    try:
        return get_pandoc_path()
    except OSError:
        return None


def _require_pandoc():
    path = pandoc_path()
    if not path:
        raise ImportError(
            'Pandoc. Add pandoc to PATH or run python -m pip install ".[pandoc]" in the project'
        )
    return path


PDFTOTEXT = shutil.which("pdftotext")
PDFTOPPM = shutil.which("pdftoppm")
TESSERACT = find_tool(("tesseract",), ("Tesseract-OCR/tesseract.exe",))
SOFFICE = find_tool(
    ("soffice", "libreoffice"),
    ("LibreOffice/program/soffice.com", "LibreOffice/program/soffice.exe"),
)
TESSDATA = os.environ.get("CORPUS_TESSDATA")
TESS_ARGS = ["--tessdata-dir", TESSDATA] if TESSDATA else []
DOC_EXT = {".pdf", ".docx", ".doc", ".pptx", ".pptm", ".xlsx", ".hwp", ".hwpx"}
CODE_LANG = {
    ".java": "java",
    ".c": "c",
    ".cpp": "cpp",
    ".h": "c",
    ".hpp": "cpp",
    ".py": "python",
    ".css": "css",
    ".bat": "bat",
    ".xml": "xml",
    ".js": "javascript",
    ".sql": "sql",
}
TEXT_EXT = {
    ".txt",
    ".log",
    ".properties",
    ".conf",
    ".sln",
    ".vcxproj",
    ".filters",
    ".user",
    ".iml",
    ".form",
    ".mf",
    ".manifest",
    ".desert",
    ".trail",
    ".mdj",
    ".md",
    ".csv",
    ".json",
    ".tsv",
    "",
}
HTML_EXT = {".html", ".htm"}
IMAGE_EXT = {".png", ".jpg", ".jpeg", ".gif", ".bmp", ".tif", ".tiff"}
ARCHIVE_EXT = {".zip", ".jar"}
OCR_AFFECTED_EXT = {".pdf", ".docx", ".doc", ".pptx", ".pptm", ".hwpx"} | IMAGE_EXT
BINARY_EXT = {
    ".ipch",
    ".pdb",
    ".obj",
    ".exe",
    ".class",
    ".tlog",
    ".lastbuildstate",
    ".idb",
    ".ilk",
    ".sdf",
    ".suo",
    ".iobj",
    ".ipdb",
    ".cache",
    ".ds_store",
    ".dll",
    ".lib",
    ".pch",
}
BUILD_DIRS = {
    ".vs",
    "debug",
    "release",
    "x64",
    "ipch",
    "obj",
    "bin",
    ".idea",
    "out",
    "__pycache__",
}

THIRD_PARTY_MARKERS = {"third_party", "third-party", "vendor", "vendors"}
DATA_BYTES = 1_000_000  # 이보다 큰 텍스트는 데이터 프로파일
NUMERIC_DATA_BYTES = 10_000  # 숫자 위주이면서 이보다 크면 데이터 프로파일
EMPTY_PAGE_CHARS = 15
NUMERIC_LINE = re.compile(r"^[\s\d.,:;\-+eE/()\[\]|]*$")


# ------------------------------------------------------------ 공통 유틸
def long_path(p: Path) -> str:
    return str(p.resolve())


def sha256_of(p: Path) -> str:
    h = hashlib.sha256()
    with open(long_path(p), "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


class AsciiCopy:
    """poppler·tesseract는 한글/긴 경로를 못 열어서, 임시 폴더에 ASCII 이름으로 복사해 넘긴다."""

    def __init__(self, p: Path):
        self.p = p

    def __enter__(self) -> Path:
        self.td = tempfile.TemporaryDirectory()
        target = Path(self.td.name) / ("input" + self.p.suffix.lower())
        shutil.copyfile(long_path(self.p), target)
        return target

    def __exit__(self, *exc):
        self.td.cleanup()


def run(cmd, timeout=180, input_bytes=None):
    r = subprocess.run(cmd, capture_output=True, timeout=timeout, input=input_bytes)
    return r.returncode, r.stdout, r.stderr.decode("utf-8", "replace")


def decode_text(b: bytes):
    if b.startswith((b"\xff\xfe", b"\xfe\xff")):
        return b.decode("utf-16", "replace"), "utf-16"
    for enc in ("utf-8-sig", "cp949"):
        try:
            return b.decode(enc), enc
        except UnicodeDecodeError:
            pass
    return b.decode("utf-8", "replace"), "utf-8(replace)"


def looks_binary(b: bytes) -> bool:
    if b.startswith((b"\xff\xfe", b"\xfe\xff")):
        return False
    return b"\x00" in b[:8192]


def numeric_ratio(text: str) -> float:
    lines = [line for line in text.splitlines()[:60] if line.strip()]
    return sum(bool(NUMERIC_LINE.match(line)) for line in lines) / max(1, len(lines))


def fence(content: str, lang: str = "") -> str:
    longest = max((len(m) for m in re.findall(r"`+", content)), default=0)
    ticks = "`" * max(3, longest + 1)
    return f"{ticks}{lang}\n{content.rstrip()}\n{ticks}"


def normalize(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "")


def category_of(rel: Path, ext: str) -> str:
    parts = [p.lower() for p in rel.parts]
    if any(p in BUILD_DIRS for p in parts[:-1]) or ext in BINARY_EXT:
        return "build_or_binary"
    if any(part in THIRD_PARTY_MARKERS for part in parts[:-1]):
        return "third_party"
    if ext in DOC_EXT:
        return "document"
    if ext in CODE_LANG:
        return "code"
    if ext in HTML_EXT:
        return "html"
    if ext in IMAGE_EXT:
        return "image"
    if ext in ARCHIVE_EXT:
        return "archive"
    if ext == ".gz":
        return "data"
    if ext in {".db", ".sqlite", ".sqlite3"}:
        return "database"
    return "text"


# ------------------------------------------------------------ OCR
def flatten_on_white(img_path: Path, target: Path) -> bool:
    """투명 배경 이미지는 검은 배경으로 해석돼 검은 글자·선이 사라진다 → 흰 배경에 합성한 사본을 만든다."""
    try:
        from PIL import Image

        with Image.open(img_path) as im:
            has_alpha = im.mode in ("RGBA", "LA") or (im.mode == "P" and "transparency" in im.info)
            if not has_alpha:
                return False
            rgba = im.convert("RGBA")
            bg = Image.new("RGB", rgba.size, (255, 255, 255))
            bg.paste(rgba, mask=rgba.split()[-1])
            bg.save(target, "PNG")
            return True
    except Exception:
        return False


def ocr_image(img_path: Path, langs: str):
    """투명 배경은 흰 배경으로 합성한 뒤 인식한다. 신뢰도가 낮으면 90/180/270도 회전본도 인식해 가장 높은 결과를 쓴다."""
    with tempfile.TemporaryDirectory() as td:
        flat = Path(td) / "flat.png"
        if flatten_on_white(img_path, flat):
            return _ocr_with_rotation(flat, langs)
        return _ocr_with_rotation(img_path, langs)


def _ocr_with_rotation(img_path: Path, langs: str):
    text, conf, err = _ocr_once(img_path, langs)
    if err or (conf is not None and conf >= 60):
        return text, conf, err
    try:
        from PIL import Image
    except ImportError:
        return text, conf, err
    best = (conf if conf is not None else -1, text, 0)
    with tempfile.TemporaryDirectory() as td:
        for deg in (90, 180, 270):
            try:
                with Image.open(img_path) as im:
                    rot = Path(td) / f"rot{deg}.png"
                    im.rotate(deg, expand=True).save(rot)
            except Exception:
                break
            t2, c2, e2 = _ocr_once(rot, langs)
            if not e2 and c2 is not None and c2 > best[0]:
                best = (c2, t2, deg)
    if best[2]:
        return (
            f"[rotated {best[2]}° counter-clockwise before OCR]\n{best[1]}",
            best[0],
            None,
        )
    return text, conf, err


def _ocr_once(img_path: Path, langs: str):
    """tesseract TSV로 줄 단위 텍스트와 평균 신뢰도를 얻는다."""
    if not TESSERACT:
        return None, None, "Install Tesseract and the requested OCR language data"
    # 텍스트는 tesseract txt 출력을 그대로 쓴다 (한국어는 TSV가 음절 단위로 쪼개져 단어 재조립 시 띄어쓰기가 깨짐).
    # TSV는 평균 신뢰도 계산에만 쓴다. 한 번 실행으로 두 출력을 함께 만든다.
    with tempfile.TemporaryDirectory() as td:
        base = Path(td) / "ocr"
        code, _, err = run(
            [
                TESSERACT,
                *TESS_ARGS,
                str(img_path),
                str(base),
                "-l",
                langs,
                "--psm",
                "3",
                # Custom tessdata folders may contain traineddata only, without configs/.
                "-c",
                "tessedit_create_txt=1",
                "-c",
                "tessedit_create_tsv=1",
            ],
            timeout=300,
        )
        txt, tsv = base.with_suffix(".txt"), base.with_suffix(".tsv")
        if code != 0 or not txt.exists():
            return None, None, err.strip()[:200] or "ocr failed"
        text = normalize(txt.read_text(encoding="utf-8", errors="replace")).strip()
        confs = []
        if tsv.exists():
            for row in tsv.read_text(encoding="utf-8", errors="replace").splitlines()[1:]:
                cols = row.split("\t")
                if len(cols) >= 12 and cols[0] == "5" and cols[11].strip() and float(cols[10]) >= 0:
                    confs.append(float(cols[10]))
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text, (round(sum(confs) / len(confs), 1) if confs else None), None


def ocr_to_block(label, img_path, opt):
    data = img_path.read_bytes()
    sha = hashlib.sha256(data).hexdigest()
    text, conf, err = ocr_image(img_path, opt.langs)
    if err:
        opt.errors.append(f"OCR failed for {label}")
        return f"<!-- ocr-failed: {label} -->"
    needs = conf is None or conf < 60 or not text
    state = "needs-review" if needs else "recognized"
    transcript = None
    if needs and opt.transcripts:
        path = opt.transcripts / (sha + ".md")
        if path.is_file() and not path.is_symlink():
            transcript = path.read_text(encoding="utf-8").strip()
            if transcript:
                state = "transcribed"
    if needs and not transcript:
        opt.review.append({"img_sha": sha, "label": label, "confidence": conf, "ocr": text[:1500]})
        opt.save_image(sha, data)
    head = f"<!-- ocr: {label} img_sha={sha} mean_conf={conf} {state} -->"
    block = f"\n{head}\n{text or ''}\n<!-- /ocr -->\n"
    if transcript:
        opt.transcribed += 1
        block += f"\n<!-- transcript: {sha} -->\n{transcript}\n<!-- /transcript -->\n"
    return block


class Result:
    def __init__(self):
        self.body, self.parser, self.status = "", "", "ok"
        self.meta, self.warnings = {}, []


def parse_pdf(p: Path, opt) -> Result:
    r = Result()
    r.parser = "poppler pdftotext -layout"
    with AsciiCopy(p) as src:
        return _parse_pdf(src, opt, r)


def _parse_pdf(p: Path, opt, r: Result) -> Result:
    if not PDFTOTEXT:
        from pypdf import PdfReader

        r.parser = "pypdf"
        pages = [normalize(page.extract_text() or "") for page in PdfReader(p).pages]
    else:
        code, out, err = run([PDFTOTEXT, "-layout", "-enc", "UTF-8", str(p), "-"])
        if code != 0:
            r.status, r.warnings = "failed", ["Conversion failed"]
            return r
        pages = normalize(out.decode("utf-8", "replace")).split("\f")
        if pages and not pages[-1].strip():
            pages = pages[:-1]
    if not pages:
        raise ValueError("No PDF pages")
    empty = [i + 1 for i, t in enumerate(pages) if len(re.sub(r"\s", "", t)) < EMPTY_PAGE_CHARS]
    r.meta.update(pages=len(pages), empty_pages=empty)
    parts = []
    for i, t in enumerate(pages, 1):
        parts.append(f"<!-- page {i} -->\n{t.rstrip()}")
        if i in empty and opt.ocr and PDFTOPPM:
            with tempfile.TemporaryDirectory() as td:
                base = Path(td) / "pg"
                run(
                    [
                        PDFTOPPM,
                        "-r",
                        "300",
                        "-f",
                        str(i),
                        "-l",
                        str(i),
                        "-png",
                        str(p),
                        str(base),
                    ]
                )
                imgs = sorted(Path(td).glob("pg*.png"))
                if imgs:
                    parts.append(ocr_to_block(f"page {i} (text layer empty)", imgs[0], opt))
                else:
                    opt.errors.append(f"No raster for page {i}")
    r.body = "\n\n".join(parts)
    if empty:
        r.status = "partial" if len(empty) < len(pages) else "needs_ocr"
        if opt.ocr and PDFTOPPM and not opt.errors:
            r.status = "ok_with_ocr"
        elif opt.ocr and not PDFTOPPM:
            r.warnings.append("Add Poppler pdftoppm to PATH for PDF OCR")
        r.warnings.append(f"텍스트 레이어가 빈 페이지: {empty}")
    return r


def media_ocr(zf: zipfile.ZipFile, prefix: str, opt) -> str:
    names = [
        n for n in zf.namelist() if n.startswith(prefix) and Path(n).suffix.lower() in IMAGE_EXT
    ]
    if not names or not opt.ocr:
        return ""
    out = ["\n## 문서 내 이미지 OCR\n"]
    with tempfile.TemporaryDirectory() as td:
        for n in sorted(names):
            tmp = Path(td) / Path(n).name
            tmp.write_bytes(zf.read(n))
            out.append(ocr_to_block(n, tmp, opt))
    return "\n".join(out)


def parse_docx(p: Path, opt, source_label=None) -> Result:
    r = Result()
    r.parser = "pandoc docx→gfm"
    code, out, err = run(
        [_require_pandoc(), "-f", "docx", "-t", "gfm", "--wrap=none", long_path(p)]
    )
    if code != 0:
        r.status, r.warnings = "failed", ["Conversion failed"]
        return r
    r.body = normalize(out.decode("utf-8", "replace"))
    try:
        with zipfile.ZipFile(long_path(p)) as zf:
            media = [n for n in zf.namelist() if n.startswith("word/media/")]
            r.meta["embedded_images"] = len(media)
            if media:
                r.warnings.append(
                    f"문서 내 이미지 {len(media)}개" + ("" if opt.ocr else " (OCR 미실행)")
                )
                r.body += media_ocr(zf, "word/media/", opt)
    except zipfile.BadZipFile:
        pass
    if err.strip():
        r.warnings.append("Pandoc reported warnings")
    return r


def parse_doc(p, opt):
    if not opt.legacy_doc or not SOFFICE:
        r = Result()
        r.status, r.parser = "unsupported", "legacy-doc"
        r.warnings.append("Requires --legacy-doc and LibreOffice (soffice)")
        return r
    with tempfile.TemporaryDirectory() as td, AsciiCopy(p) as src:
        profile = (Path(td) / "profile").as_uri()
        code, _, _ = run(
            [
                SOFFICE,
                "-env:UserInstallation=" + profile,
                "--headless",
                "--convert-to",
                "docx",
                "--outdir",
                td,
                str(src),
            ]
        )
        target = Path(td) / "input.docx"
        if code or not target.is_file():
            r = Result()
            r.parser, r.status = "LibreOffice", "failed"
            r.warnings.append(
                f"LibreOffice produced no usable DOCX (exit {code}). "
                "Check the DOC file and permission to run headless with a temporary profile."
            )
            return r
        r = parse_docx(target, opt)
        r.parser = "LibreOffice + " + r.parser
        return r


def slide_order(zf):
    ns = {
        "p": "http://schemas.openxmlformats.org/presentationml/2006/main",
        "r": "http://schemas.openxmlformats.org/officeDocument/2006/relationships",
    }
    rels = ET.fromstring(zf.read("ppt/_rels/presentation.xml.rels"))
    rid_target = {e.get("Id"): e.get("Target") for e in rels}
    pres = ET.fromstring(zf.read("ppt/presentation.xml"))
    order = []
    for s in pres.iter("{%s}sldId" % ns["p"]):
        t = rid_target.get(s.get("{%s}id" % ns["r"]))
        if t:
            order.append(
                "ppt/" + t.lstrip("/").replace("ppt/", "", 1) if not t.startswith("ppt/") else t
            )
    return order


def drawing_text(xml_bytes: bytes) -> str:
    a = "{http://schemas.openxmlformats.org/drawingml/2006/main}"
    root = ET.fromstring(xml_bytes)
    lines = []
    for para in root.iter(a + "p"):
        line = "".join(t.text or "" for t in para.iter(a + "t"))
        if line.strip():
            lines.append(line)
    return "\n".join(lines)


def parse_pptx(p: Path, opt) -> Result:
    r = Result()
    r.parser = "ooxml slide/notes XML (a:t in document order)"
    try:
        with zipfile.ZipFile(long_path(p)) as zf:
            try:
                slides = slide_order(zf)
            except KeyError:
                slides = []
            if not slides:
                slides = sorted(
                    [n for n in zf.namelist() if re.match(r"ppt/slides/slide\d+\.xml$", n)],
                    key=lambda n: int(re.findall(r"\d+", n)[-1]),
                )
            parts = []
            for i, s in enumerate(slides, 1):
                parts.append(
                    f"<!-- slide {i} ({s}) -->\n## Slide {i}\n\n{drawing_text(zf.read(s))}"
                )
                rel = s.replace("slides/", "slides/_rels/") + ".rels"
                if rel in zf.namelist():
                    for e in ET.fromstring(zf.read(rel)):
                        typ, tgt = e.get("Type", ""), e.get("Target", "")
                        full = os.path.normpath(os.path.join("ppt/slides", tgt)).replace("\\", "/")
                        if typ.endswith("/notesSlide") and full in zf.namelist():
                            notes = drawing_text(zf.read(full))
                            if notes.strip():
                                parts.append(f"### Notes\n\n{notes}")
                        elif typ.endswith("/image") and opt.ocr and full in zf.namelist():
                            with tempfile.TemporaryDirectory() as td:
                                tmp = Path(td) / Path(full).name
                                tmp.write_bytes(zf.read(full))
                                parts.append(ocr_to_block(f"slide {i} image {full}", tmp, opt))
            if not slides:
                raise ValueError("No slides")
            r.meta["slides"] = len(slides)
            imgs = [
                n
                for n in zf.namelist()
                if n.startswith("ppt/media/") and Path(n).suffix.lower() in IMAGE_EXT
            ]
            r.meta["embedded_images"] = len(imgs)
            if imgs and not opt.ocr:
                r.warnings.append(f"슬라이드 이미지 {len(imgs)}개 (OCR 미실행)")
            r.body = "\n\n".join(parts)
    except Exception as e:
        r.status, r.warnings = "failed", [type(e).__name__]
    return r


def parse_xlsx(p: Path, opt) -> Result:
    r = Result()
    r.parser = "pandoc xlsx→gfm"
    code, out, err = run(
        [_require_pandoc(), "-f", "xlsx", "-t", "gfm", "--wrap=none", long_path(p)], timeout=300
    )
    if code != 0:
        r.status, r.warnings = "failed", ["Conversion failed"]
        return r
    r.body = normalize(out.decode("utf-8", "replace"))
    return r


HWP_EXT_CTRL = {1, 2, 3, 11, 12, 14, 15, 16, 17, 18, 21, 22, 23}
HWP_INLINE_CTRL = {4, 5, 6, 7, 8, 9, 19, 20}


def hwp_para_text(data: bytes) -> str:
    out, i, n = [], 0, len(data) // 2
    units = [int.from_bytes(data[k * 2 : k * 2 + 2], "little") for k in range(n)]
    while i < n:
        c = units[i]
        if c in HWP_EXT_CTRL or c in HWP_INLINE_CTRL:
            if c == 9:
                out.append("\t")
            i += 8
            continue
        if c in (10, 13):
            out.append("\n")
        elif c in (30, 31):
            out.append(" ")
        elif c == 24:
            out.append("-")
        elif c >= 32:
            out.append(chr(c))
        i += 1
    # HWP stores UTF-16 code units. Rejoin surrogate pairs after filtering controls.
    return "".join(out).encode("utf-16le", "surrogatepass").decode("utf-16le", "replace")


def parse_hwp(p: Path, opt) -> Result:
    import olefile

    r = Result()
    r.parser = "olefile HWP5 BodyText PARA_TEXT(tag 67)"
    ole = None
    try:
        ole = olefile.OleFileIO(long_path(p))
        header = ole.openstream("FileHeader").read()
        flags = int.from_bytes(header[36:40], "little")
        compressed, encrypted, distribution = flags & 1, flags & 2, flags & 4
        r.meta.update(
            hwp_compressed=bool(compressed),
            hwp_encrypted=bool(encrypted),
            hwp_distribution=bool(distribution),
        )
        sections = sorted(
            [s for s in ole.listdir() if s[0] == "BodyText"],
            key=lambda s: int(re.findall(r"\d+", s[1])[0]),
        )
        paras = []
        if not encrypted and not distribution:
            for s in sections:
                data = ole.openstream(s).read()
                if compressed:
                    data = zlib.decompress(data, -15)
                i = 0
                while i + 4 <= len(data):
                    h = int.from_bytes(data[i : i + 4], "little")
                    tag, size = h & 0x3FF, (h >> 20) & 0xFFF
                    i += 4
                    if size == 0xFFF:
                        size = int.from_bytes(data[i : i + 4], "little")
                        i += 4
                    if tag == 67:
                        t = hwp_para_text(data[i : i + size]).rstrip("\n")
                        paras.append(t)
                    i += size
            r.body = "\n".join(paras)
            r.meta["sections"] = len(sections)
        if not r.body.strip() and ole.exists("PrvText"):
            r.body = ole.openstream("PrvText").read().decode("utf-16le", "replace")
            r.status, r.parser = "partial", "olefile HWP5 PrvText (미리보기 텍스트만)"
            r.warnings.append("본문 추출 실패 또는 배포용/암호화 문서 → 미리보기 텍스트만 수록")
        if not r.body.strip():
            r.status = "partial"
            r.warnings.append("No HWP body extracted")
        bindata = [s for s in ole.listdir() if s[0] == "BinData"]
        if bindata:
            r.meta["embedded_objects"] = len(bindata)
            r.warnings.append(f"BinData 개체 {len(bindata)}개 (이미지 등, OCR 미포함)")
    except Exception as e:
        r.status, r.warnings = "failed", [type(e).__name__]
    finally:
        if ole is not None:
            ole.close()
    return r


def parse_hwpx(p: Path, opt) -> Result:
    r = Result()
    r.parser = "hwpx Contents/section*.xml (t 텍스트, p 단위 줄바꿈)"
    try:
        with zipfile.ZipFile(long_path(p)) as zf:
            secs = sorted(
                [n for n in zf.namelist() if re.match(r"Contents/section\d+\.xml$", n)],
                key=lambda n: int(re.findall(r"\d+", n)[-1]),
            )
            out = []
            for s in secs:
                buf = []
                with zf.open(s) as section:
                    for _, el in ET.iterparse(section, events=("end",)):
                        tag = el.tag.rsplit("}", 1)[-1]
                        if tag == "t":
                            buf.append("".join(el.itertext()))
                        elif tag == "p":
                            buf.append("\n")
                out.append(re.sub(r"\n{3,}", "\n\n", "".join(buf)))
            r.body = "\n".join(out)
            if not secs:
                raise ValueError("No sections")
            r.meta["sections"] = len(secs)
            imgs = [n for n in zf.namelist() if n.startswith("BinData/")]
            r.meta["embedded_images"] = len(imgs)
            if imgs:
                r.body += media_ocr(zf, "BinData/", opt)
                if not opt.ocr:
                    r.warnings.append(f"문서 내 이미지 {len(imgs)}개 (OCR 미실행)")
    except Exception as e:
        r.status, r.warnings = "failed", [type(e).__name__]
    return r


def data_profile(p: Path, opener=None, label="text") -> Result:
    r = Result()
    r.parser = f"data-profile ({label})"
    r.status = "data_profile"
    open_fn = opener or (lambda: open(long_path(p), "rb"))
    lines, head, tail = 0, [], []
    with open_fn() as f:
        while raw := f.readline(4096):
            lines += 1
            if not raw.endswith(b"\n"):
                while more := f.readline(65536):
                    if more.endswith(b"\n"):
                        break
            if len(head) < 30:
                head.append(raw)
            tail.append(raw)
            if len(tail) > 5:
                tail.pop(0)

    def dec(ls):
        return normalize(decode_text(b"".join(ls))[0])

    head_text = dec(head)
    cols = Counter(
        len(re.split(r"[\s,\t]+", line.strip())) for line in head_text.splitlines() if line.strip()
    )
    r.meta.update(lines=lines, column_counts_in_head=dict(cols))
    r.body = (
        "Sample only. Lines are limited to 4096 bytes.\n\n"
        f"- 줄 수: {lines:,}\n- 앞 30줄 기준 열 개수 분포: {dict(cols)}\n\n"
        f"### 처음 30줄\n\n{fence(head_text)}\n\n### 마지막 5줄\n\n{fence(dec(tail))}"
    )
    return r


def parse_text(p: Path, opt, rel: Path, ext: str, size: int) -> Result:
    with open(long_path(p), "rb") as f:
        head = f.read(65536)
    if looks_binary(head):
        r = Result()
        r.parser, r.status = "metadata-only", "binary"
        r.body = "텍스트가 아닌 파일(NUL 바이트 포함). 메타데이터만 기록."
        return r
    text_head, _ = decode_text(head)
    if size > DATA_BYTES or (
        ext in {".txt", ".log", ""} and size > NUMERIC_DATA_BYTES and numeric_ratio(text_head) > 0.8
    ):
        return data_profile(p)
    r = Result()
    with open(long_path(p), "rb") as f:
        text, enc = decode_text(f.read())
    r.parser = f"verbatim ({enc})"
    r.meta["encoding"] = enc
    if "replace" in enc:
        r.warnings.append("UTF-8/CP949로 디코딩되지 않는 바이트가 있어 치환됨")
    lang = CODE_LANG.get(ext, "json" if ext in {".mdj", ".json"} else "")
    r.body = fence(normalize(text), lang)
    return r


def parse_html(p: Path, opt) -> Result:
    r = Result()
    r.parser = "pandoc html→gfm"
    with open(long_path(p), "rb") as f:
        raw = f.read()
    text, enc = decode_text(raw)
    code, out, err = run(
        [_require_pandoc(), "-f", "html", "-t", "gfm", "--wrap=none"],
        input_bytes=text.encode("utf-8"),
    )
    if code != 0:
        r.status, r.warnings = "failed", ["Conversion failed"]
        return r
    r.body = normalize(out.decode("utf-8", "replace"))
    r.meta["encoding"] = enc
    return r


def parse_gz(p: Path, opt) -> Result:
    try:
        with gzip.open(long_path(p), "rb") as g:
            head = g.read(65536)
        if looks_binary(head):
            r = Result()
            r.parser, r.status = "gzip metadata-only", "binary"
            r.body = "압축 해제 내용이 텍스트가 아님."
            return r
        return data_profile(p, opener=lambda: gzip.open(long_path(p), "rb"), label="gzip text")
    except Exception as e:
        r = Result()
        r.status, r.parser, r.warnings = "failed", "gzip", [type(e).__name__]
        return r


def parse_archive(p: Path, opt) -> Result:
    r = Result()
    r.parser, r.status = "zipfile entry listing", "listing"
    try:
        with zipfile.ZipFile(long_path(p)) as zf:
            infos = [i for i in zf.infolist() if not i.is_dir()]
        r.meta["entries"] = len(infos)
        rows = ["| 항목 | 크기(bytes) | CRC32 |", "|---|---|---|"]
        rows += [f"| {i.filename} | {i.file_size} | {i.CRC:08x} |" for i in infos[:5000]]
        extra = f"\n\n(항목 {len(infos) - 5000}개 생략)" if len(infos) > 5000 else ""

        r.body = "\n".join(rows) + extra
    except Exception as e:
        r.status, r.warnings = "failed", [type(e).__name__]
    return r


def parse_db(p: Path, opt) -> Result:
    r = Result()
    with open(long_path(p), "rb") as f:
        magic = f.read(16)
    if not magic.startswith(b"SQLite format 3"):
        r.parser, r.status = "metadata-only", "binary"
        r.body = "SQLite가 아닌 데이터베이스 파일. 메타데이터만 기록."
        return r

    r.parser, r.status = "sqlite schema and counts", "data_profile"
    with closing(sqlite3.connect(p.as_uri() + "?mode=ro&immutable=1", uri=True)) as con:
        parts = []
        for name, sql in con.execute("SELECT name, sql FROM sqlite_master WHERE type='table'"):
            ident = name.replace('"', '""')
            n = con.execute(f'SELECT count(*) FROM "{ident}"').fetchone()[0]
            parts.append(f"### {name} ({n:,} rows)\n\n{fence(sql or '', 'sql')}")
        r.body = "\n\n".join(parts)
    return r


def parse_image(p: Path, opt) -> Result:
    r = Result()
    try:
        from PIL import Image

        with Image.open(long_path(p)) as im:
            r.meta.update(width=im.width, height=im.height, mode=im.mode)
    except Exception:
        pass
    if not opt.ocr:
        r.parser, r.status = "metadata-only (OCR 미실행)", "needs_ocr"
        r.body = "이미지 파일. OCR을 실행하지 않았다 (`--ocr`)."
        return r
    with AsciiCopy(p) as src:
        block = ocr_to_block("image", src, opt)
    r.parser = f"tesseract ({opt.langs})"
    m = re.search(r"mean_conf=([\d.]+|None)", block)
    r.meta["ocr_mean_conf"] = float(m.group(1)) if m and m.group(1) != "None" else None
    r.body = block

    r.status = (
        "failed"
        if opt.errors
        else "needs_review"
        if opt.review
        else "ok_with_transcript"
        if opt.transcribed
        else "ok_with_ocr"
    )
    return r


def parse_file(p: Path, rel: Path, ext: str, size: int, opt) -> Result:
    cat = category_of(rel, ext)

    if ext == ".doc" and (not opt.legacy_doc or not SOFFICE):
        return parse_doc(p, opt)
    if ext in {".docx", ".xlsx", ".doc"} | HTML_EXT:
        _require_pandoc()
    if ext == ".pdf" and not PDFTOTEXT and not find_spec("pypdf"):
        raise ImportError(
            "PDF text extractor. Add Poppler pdftotext to PATH or run "
            'python -m pip install ".[pdf]" in the project'
        )
    if ext == ".hwp" and not find_spec("olefile"):
        raise ImportError('olefile. Run python -m pip install ".[hwp]" in the project')
    if cat == "build_or_binary" and ext not in TEXT_EXT | set(CODE_LANG):
        r = Result()
        r.parser, r.status = "metadata-only", "metadata_only"
        r.body = "빌드 산출물 또는 바이너리. 메타데이터만 기록."
        return r
    if ext == ".pdf":
        return parse_pdf(p, opt)
    if ext == ".docx":
        return parse_docx(p, opt)
    if ext == ".doc":
        return parse_doc(p, opt)
    if ext in {".pptx", ".pptm"}:
        return parse_pptx(p, opt)
    if ext == ".xlsx":
        return parse_xlsx(p, opt)
    if ext == ".hwp":
        return parse_hwp(p, opt)
    if ext == ".hwpx":
        return parse_hwpx(p, opt)
    if ext in HTML_EXT:
        return parse_html(p, opt)
    if ext in IMAGE_EXT:
        return parse_image(p, opt)
    if ext in ARCHIVE_EXT:
        return parse_archive(p, opt)
    if ext == ".gz":
        return parse_gz(p, opt)
    if ext in {".db", ".sqlite", ".sqlite3"}:
        return parse_db(p, opt)
    return parse_text(p, opt, rel, ext, size)
