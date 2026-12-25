"""Synthetic fixtures only. No network or user files required."""

import gzip
import io
import json
import os
import shutil
import sqlite3
import sys
import tempfile
import unittest
import zipfile
from contextlib import closing, redirect_stderr, redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import corpus as c
import parsers as p


class CorpusTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.src, self.out = self.root / "자료", self.root / "index"
        self.src.mkdir()

    def call(self, action="build", *args, code=0):
        opts = [action, "--out", str(self.out)]
        if action != "search":
            opts.extend(["--src", str(self.src)])
        log = io.StringIO()
        with redirect_stdout(log):
            result = c.main(opts + list(args))
        self.assertEqual(result, code, log.getvalue())
        return [json.loads(line) for line in log.getvalue().splitlines()]

    def rows(self):
        return {
            r["source"]: r
            for r in map(
                json.loads, (self.out / c.MANIFEST).read_text(encoding="utf8").splitlines()
            )
        }

    def test_refresh_and_prune(self):
        a = self.src / "가.txt"
        a.write_bytes("합성 회의록".encode("cp949"))
        b = self.src / "나.txt"
        b.write_bytes(a.read_bytes())
        self.call()
        self.assertEqual(self.rows()[b.name]["duplicate_of"], a.name)
        self.assertEqual(self.call("search", "회의록")[0]["source"], a.name)
        self.assertEqual(self.call()[0]["reused"], 2)
        a.unlink()
        b.rename(self.src / "다.txt")
        self.assertEqual(self.call("verify", code=1)[0]["added"], ["다.txt"])
        self.assertEqual(self.call()[0]["removed"], 2)
        self.assertEqual(len(list((self.out / "files").glob("*.md"))), 1)
        self.assertEqual(self.rows()["다.txt"]["status"], "ok")
        (self.src / "다.txt").write_text("next")
        self.assertEqual(self.call("verify", code=1)[0]["changed"], ["다.txt"])
        self.call()
        self.call("verify")

    def test_exclusions_persist(self):
        for name in [
            ".env",
            "sign.pem",
            "private_key.txt",
            "비밀번호.csv",
            "ignore.me",
            "draft.md",
            "report.txt",
        ]:
            (self.src / name).write_text("private" if name != "report.txt" else "public")
        (self.src / ".corpusignore").write_text("# comment\n*.me\n", encoding="utf8")
        self.call("build", "--exclude", "DRAFT.*")
        self.call()
        self.call("verify")
        self.assertEqual(list(self.rows()), ["report.txt"])
        self.assertEqual(self.call("search", "private", "--all"), [])
        self.assertNotIn(str(self.src), (self.out / c.MANIFEST).read_text(encoding="utf8"))

    def test_preview_and_saved_filters(self):
        for name in ("draft.txt", "one.txt", "two.txt"):
            (self.src / name).write_text(name)
        preview = self.call("build", "--preview", "--exclude", "draft*")
        self.assertFalse(self.out.exists())
        self.assertEqual(preview[0]["included"], ["one.txt", "two.txt"])
        self.call("build", "--exclude", "draft*")
        self.call("build", "--exclude", "one*")
        self.assertEqual(list(self.rows()), ["two.txt"])
        self.call("build", "--reset-excludes")
        self.assertEqual(len(self.rows()), 3)

    def test_no_overlap_or_clobber(self):
        self.out = self.src / "nested"
        with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
            self.call()
        self.out = self.root / "other"
        self.out.mkdir()
        keep = self.out / "keep.txt"
        keep.write_text("safe")
        with self.assertRaises(ValueError):
            self.call()
        self.assertEqual(keep.read_text(), "safe")

    def test_preserve_manual_edits(self):
        (self.src / "sample.txt").write_text("first")
        self.call()
        md = self.out / self.rows()["sample.txt"]["corpus_md"]
        md.write_text("edited")
        for action in ("verify", "build"):
            with self.assertRaises(ValueError):
                self.call(action)
        self.assertEqual(md.read_text(), "edited")

    def test_xml_and_citation(self):
        with zipfile.ZipFile(self.src / "자료.hwpx", "w") as z:
            z.writestr("Contents/section0.xml", "<section><p><t>초안 검토</t></p></section>")
        with zipfile.ZipFile(self.src / "slides.pptx", "w") as z:
            for n in (1, 2):
                z.writestr(
                    f"ppt/slides/slide{n}.xml",
                    f'<a:p xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:t>Meeting{n}</a:t></a:p>',
                )
        self.call()
        self.assertEqual(self.call("search", "초안")[0]["source"], "자료.hwpx")
        self.assertEqual(self.call("search", "meeting2")[0]["location"], "slide 2")
        self.assertEqual(p.hwp_para_text("한글 본문".encode("utf-16le")), "한글 본문")

    def test_sqlite_opt_in(self):
        with closing(sqlite3.connect(self.src / "test.db")) as db:
            db.execute("CREATE TABLE example (field TEXT)")
            db.execute("INSERT INTO example VALUES ('samplevalue')")
            db.commit()
        self.assertEqual(self.call()[0]["files"], 0)
        self.call("build", "--include-sqlite")
        self.call("verify")
        self.assertEqual(self.rows()["test.db"]["status"], "data_profile")
        self.assertFalse(self.call("search", "samplevalue"))

    def test_profiles_archive_and_vendor(self):
        with gzip.open(self.src / "data.gz", "wb") as stream:
            stream.write(b"1,2,3\n" * 75)
        with zipfile.ZipFile(self.src / "bundle.zip", "w") as z:
            z.writestr("inside.txt", "uniquecontent")
        (self.src / "vendor").mkdir()
        (self.src / "vendor" / "lib.js").write_text("external")
        self.call()
        self.assertEqual(self.rows()["data.gz"]["lines"], 75)
        self.assertEqual(self.rows()["bundle.zip"]["status"], "listing")
        self.assertFalse(self.call("search", "uniquecontent"))
        self.assertFalse(self.call("search", "external"))
        self.assertTrue(self.call("search", "external", "--all"))

    def test_failures_are_reported(self):
        (self.src / "bad.hwpx").write_bytes(b"invalid")
        (self.src / "old.doc").write_bytes(b"legacy")
        (self.src / "modern.docx").write_bytes(b"modern")
        with patch.object(p, "pandoc_path", return_value=None):
            result = self.call(code=1)[0]
        self.assertEqual(result["statuses"], {"failed": 1, "unsupported": 2})
        self.call("verify")

    def test_review_then_transcript(self):
        data = b"synthetic image, mock OCR"
        (self.src / "scan.png").write_bytes(data)
        transcripts = self.root / "reviews"
        transcripts.mkdir()
        opts = ("build", "--ocr", "--langs", "eng", "--transcripts", str(transcripts))
        with (
            patch.object(c, "tools", return_value={"languages": ["eng"]}),
            patch.object(p, "ocr_image", return_value=("uncertain", 33, None)),
        ):
            self.assertEqual(self.call(*opts)[0]["review_images"], 1)
            self.assertFalse(self.call("search", "uncertain"))
            self.assertEqual(self.call(*opts)[0]["reused"], 1)
            q = json.loads((self.out / "review_queue.jsonl").read_text(encoding="utf8"))
            self.assertEqual((self.out / q["image"]).read_bytes(), data)
            (transcripts / (q["img_sha"] + ".md")).write_text("reviewed123")
            self.assertEqual(self.call(*opts)[0]["review_images"], 0)
            self.assertFalse((self.out / q["image"]).exists())
            self.assertEqual(self.call("search", "reviewed123")[0]["evidence"], "transcript")
            self.assertFalse(self.call("search", "uncertain"))
            self.call("verify")

    def test_symlink_exclusion(self):
        target = self.root / "outside.txt"
        target.write_text("outside")
        try:
            (self.src / "alias.txt").symlink_to(target)
        except OSError:
            self.skipTest("symlink privilege unavailable")
        self.assertEqual(self.call()[0]["files"], 0)

    @unittest.skipUnless(os.name == "nt", "Windows discovery")
    def test_program_files_fallback(self):
        binary = self.root / "Example" / "tool.exe"
        binary.parent.mkdir()
        binary.touch()
        with patch.dict(os.environ, {"ProgramW6432": str(self.root)}):
            with patch.object(p.shutil, "which", return_value=None):
                self.assertEqual(p.find_tool(("tool",), ("Example/tool.exe",)), str(binary))
            with patch.object(p.shutil, "which", return_value="preferred"):
                self.assertEqual(p.find_tool(("tool",), ("Example/tool.exe",)), "preferred")

    @unittest.skipUnless(p.pandoc_path() and p.SOFFICE, "LibreOffice and Pandoc optional")
    def test_legacy_doc_round_trip(self):
        source = self.root / "회의록 원본.docx"
        code, _, err = p.run(
            [p.pandoc_path(), "-f", "markdown", "-t", "docx", "-o", str(source)],
            input_bytes="회의 결과 승인 2026\n\nArchive record 7824".encode(),
        )
        self.assertEqual(code, 0, err)
        code, _, err = p.run(
            [
                p.SOFFICE,
                "-env:UserInstallation=" + (self.root / "profile").as_uri(),
                "--headless",
                "--convert-to",
                "doc:MS Word 97",
                "--outdir",
                str(self.src),
                str(source),
            ]
        )
        self.assertEqual(code, 0, err)
        doc = self.src / source.with_suffix(".doc").name
        self.assertEqual(doc.read_bytes()[:8], bytes.fromhex("d0cf11e0a1b11ae1"))
        self.assertEqual(self.call(code=1)[0]["statuses"], {"unsupported": 1})
        self.call("build", "--legacy-doc")
        for phrase in ("회의 결과 승인", "Archive record 7824"):
            self.assertEqual(self.call("search", phrase)[0]["source"], doc.name)
        self.assertEqual(self.call("build", "--legacy-doc")[0]["reused"], 1)
        self.call("verify")

    def test_conversion_failure_report(self):
        (self.src / "fake.doc").write_bytes(b"fixture")
        with (
            patch.object(p, "SOFFICE", "soffice"),
            patch.object(p, "pandoc_path", return_value="pandoc"),
            patch.object(p, "TESSERACT", None),
            patch.object(p, "run", return_value=(42, b"", "sensitive path")),
        ):
            self.call("build", "--legacy-doc", code=1)
        row = self.rows()["fake.doc"]
        self.assertEqual((row["parser"], row["status"]), ("LibreOffice", "failed"))
        self.assertIn("exit 42", row["warnings"][0])
        self.assertNotIn("sensitive path", row["warnings"][0])

    def make_scan(self):
        if not c.find_spec("PIL") or not {"kor", "eng"} <= set(c.tools()["languages"]):
            self.skipTest("Requires Pillow and Korean/English Tesseract data")
        from PIL import Image, ImageDraw, ImageFont

        for name in ("malgun.ttf", "NanumGothic.ttf", "NotoSansCJK-Regular.ttc"):
            try:
                font = ImageFont.truetype(name, 56)
                break
            except OSError:
                continue
        else:
            self.skipTest("Korean font unavailable")
        scan = Image.new("RGB", (1600, 480), "white")
        draw = ImageDraw.Draw(scan)
        for i, line in enumerate(("회의 결과 보고서", "서울 연구 자료", "ARCHIVE 7824")):
            draw.text((110, 60 + i * 120), line, font=font, fill="black")
        return scan

    def ocr_hit(self, query):
        hits = self.call("search", query)
        row = next(iter(self.rows().values()))
        self.assertTrue(hits, (query, (self.out / row["corpus_md"]).read_text(encoding="utf8")))
        self.assertEqual(hits[0]["evidence"], "ocr")
        return hits[0]

    def test_real_ocr_image(self):
        image = self.make_scan()
        # Match PDF raster resolution instead of relying on Tesseract's DPI estimate.
        image.save(self.src / "한영 스캔.png", dpi=(300, 300))
        self.call("build", "--ocr", "--langs", "kor+eng")
        row = self.rows()["한영 스캔.png"]
        self.assertEqual(row["status"], "ok_with_ocr", row)
        self.assertGreaterEqual(row["ocr_mean_conf"], 60)
        for query in ("서울", "ARCHIVE", "7824"):
            self.ocr_hit(query)
        self.call("verify")

    def test_ocr_with_models_only(self):
        image = self.make_scan()
        models = Path(p.TESSDATA) if p.TESSDATA else Path(p.TESSERACT).parent / "tessdata"
        if not all((models / f"{lang}.traineddata").is_file() for lang in ("kor", "eng")):
            self.skipTest("Set CORPUS_TESSDATA to test with isolated language data")
        data = self.root / "models"
        data.mkdir()
        for lang in ("kor", "eng"):
            shutil.copyfile(models / f"{lang}.traineddata", data / f"{lang}.traineddata")
        image.save(self.src / "sample.png", dpi=(300, 300))
        with patch.object(p, "TESS_ARGS", ["--tessdata-dir", str(data)]):
            self.call("build", "--ocr", "--langs", "kor+eng")
        self.assertGreaterEqual(self.rows()["sample.png"]["ocr_mean_conf"], 60)
        self.ocr_hit("서울")

    def test_blank_image_review(self):
        if not c.find_spec("PIL") or "eng" not in c.tools()["languages"]:
            self.skipTest("Requires Pillow and Tesseract English")
        from PIL import Image

        Image.new("RGB", (800, 300), "white").save(self.src / "blank.png")
        self.assertEqual(self.call("build", "--ocr", "--langs", "eng")[0]["review_images"], 1)
        self.assertEqual(self.rows()["blank.png"]["status"], "needs_review")
        self.call("verify")

    @unittest.skipUnless(p.PDFTOPPM and (p.PDFTOTEXT or c.find_spec("pypdf")), "PDF OCR optional")
    def test_real_scanned_pdf(self):
        image = self.make_scan()
        image.save(self.src / "스캔.pdf", resolution=300)
        self.call("build", "--ocr", "--langs", "kor+eng")
        for query in ("서울", "7824"):
            self.assertEqual(self.ocr_hit(query)["location"], "page 1")
        self.call("verify")

    @unittest.skipUnless(p.pandoc_path(), "Pandoc optional")
    def test_docx(self):
        doc = self.src / "문서.docx"
        code, _, _ = p.run(
            [p.pandoc_path(), "-f", "markdown", "-t", "docx", "-o", str(doc)],
            input_bytes="문서 내용".encode(),
        )
        self.assertEqual(code, 0)
        self.call()
        self.assertTrue(self.call("search", "내용"))

    @unittest.skipUnless(
        c.find_spec("reportlab") and (p.PDFTOTEXT or c.find_spec("pypdf")), "optional PDF tooling"
    )
    def test_pdf_pages(self):
        from reportlab.pdfgen.canvas import Canvas

        pdf = Canvas(str(self.src / "two.pdf"))
        for line in ["Meeting summary for next week", "Decision to adopt example 42"]:
            pdf.drawString(40, 600, line)
            pdf.showPage()
        pdf.save()
        self.call()
        self.assertEqual(self.call("search", "example 42")[0]["location"], "page 2")
