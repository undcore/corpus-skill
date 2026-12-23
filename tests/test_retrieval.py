"""Search regressions using real temporary corpora and synthetic documents."""

import io
import json
import math
import sqlite3
import sys
import tempfile
import unicodedata
import unittest
import zipfile
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import corpus as c
import retrieval as r


class RetrievalTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.src, self.out = self.root / "src", self.root / "out"
        self.src.mkdir()
        mock = patch.object(c, "tools", return_value={"languages": ["eng"]})
        mock.start()
        self.addCleanup(mock.stop)

    def call(self, command, *args):
        argv = [command, "--out", str(self.out), *args]
        if command != "search":
            argv += ["--src", str(self.src)]
        log = io.StringIO()
        with redirect_stdout(log):
            self.assertEqual(c.main(argv), 0)
        return [json.loads(x) for x in log.getvalue().splitlines()]

    def ranked(self, query, *args):
        return self.call("search", query, "--mode", "bm25", *args)

    def note(self, name, value):
        (self.src / name).write_text(value, encoding="utf-8")

    def test_bm25_math_and_stable_ties(self):
        for key in ("b", "a"):
            self.note(key, "quartz quartz rose " + key)
        self.note("c", "rose")
        self.call("build")
        hits = self.ranked("QUARTZ quartz")
        self.assertEqual([h["source"] for h in hits], ["a", "b"])
        # Two out of three passages contain quartz. Lengths 4,4,1 give avgdl=3.
        expected = math.log(1 + 1.5 / 2.5) * (2 * 2.2) / (2 + 1.2 * (0.25 + 0.75 * 4 / 3))
        self.assertAlmostEqual(hits[0]["score"], expected)
        self.assertEqual(self.ranked("quartz", "--limit", "1"), hits[:1])

    def test_generated_fence_is_not_evidence(self):
        self.note("hello.py", "print('안녕하세요')")
        self.call("build")
        self.assertFalse(self.ranked("python"))
        hit = self.ranked("안녕")[0]
        self.assertEqual(hit["snippet"], "print('안녕하세요')")
        self.assertEqual((hit["body_line"], hit["end_line"]), (5, 5))

    def test_shortest_span_ignores_order_and_requires_every_term(self):
        terms = {"blue", "red", "green"}
        self.assertEqual(r.proximity("red blue red", terms), 0)
        self.assertEqual(r.proximity("red x x blue red x green", terms), 3 / 4)
        self.assertEqual(r.proximity("red x green blue RED", terms), 1)
        self.assertEqual(r.proximity("연구계획서", set(r.tokens("계획서 연구"))), 3 / 4)

    def test_proximity_pool_is_independent_of_limit(self):
        for i in range(40):
            self.note(f"{i:02}.txt", f"red {i} x blue" if i != 31 else f"{i} x blue red")
        self.call("build")
        hits = self.ranked("red blue", "--limit", "40")
        self.assertEqual(hits[0]["source"], "31.txt")
        self.assertEqual(self.ranked("blue RED red", "--limit", "1"), hits[:1])
        self.assertEqual(self.ranked("red blue", "--limit", "33"), hits[:33])
        self.assertEqual(len(hits), 40)
        self.assertEqual(len({h["source"] for h in hits}), 40)
        self.assertGreater(hits[0]["score"], hits[1]["score"])
        self.assertEqual(self.ranked("red")[0]["source"], "00.txt")

    def test_old_index_without_length_index_has_identical_results(self):
        self.note("near", "사과 배추 재배")
        self.note("far", "사과 재배 배추")
        self.call("build")
        hits = self.ranked("사과 배추")
        db = sqlite3.connect(self.out / r.INDEX)
        try:
            db.execute("DROP INDEX passage_lengths")
            db.commit()
        finally:
            db.close()
        legacy = list(r.bm25(self.out, "사과 배추", False, 5))
        self.assertEqual(legacy, [{k: v for k, v in h.items() if k != "corpus_md"} for h in hits])

    def test_ko_spacing_particles_mixed_scripts_and_expansion(self):
        self.note("a", "유전알고리즘을 활용한\n연구 일정은 확정됐다")
        self.note("b", "Genetic algorithm with BM25")
        self.call("build")
        self.assertFalse(self.call("search", "유전 알고리즘"))
        query = unicodedata.normalize("NFD", "유전 알고리즘")
        hit = self.ranked(query)[0]
        self.assertEqual(hit["source"], "a")
        self.assertGreater(hit["end_line"], hit["body_line"])
        self.assertEqual(self.ranked("연구일정을")[0]["source"], "a")
        self.assertEqual(self.ranked("ＢＭ２５를")[0]["source"], "b")
        self.assertEqual(
            {h["source"] for h in self.ranked(query, "--expand", "genetic algorithm")}, {"a", "b"}
        )
        self.assertEqual(
            self.call("search", "BM25"), self.call("search", "BM25", "--mode", "literal")
        )

    def test_long_line_and_boundaries(self):
        text = "z " * 446 + "earth orbit" + " y" * 700
        self.note("long.txt", text)
        self.call("build")
        self.assertTrue(any("earth orbit" in h["snippet"] for h in self.ranked("earth orbit")))
        parts = list(r.windows([text, "last"], 17))
        self.assertGreater(len(parts), 1)
        self.assertTrue(all(len(part[2]) <= r.CHARS for part in parts))
        self.assertEqual(parts[-1][1], 18)

    def test_page_slide_and_evidence_boundaries(self):
        with zipfile.ZipFile(self.src / "talk.pptx", "w") as z:
            for n, word in enumerate(("intro", "decision"), 1):
                z.writestr(
                    f"ppt/slides/slide{n}.xml",
                    f'<a:p xmlns:a="http://schemas.openxmlformats.org/drawingml/2006/main"><a:t>{word}</a:t></a:p>',
                )
        self.call("build")
        hit = self.ranked("decision")[0]
        self.assertEqual(hit["location"], "slide 2")
        self.assertNotIn("intro", hit["snippet"])
        doc = self.out / "manual.md"
        doc.write_text(
            "---\n---\n\n# doc\n\n<!-- page 1 -->\nalpha\n<!-- ocr: image recognized -->\nbeta\n<!-- /ocr -->\n<!-- page 2 -->\ngamma",
            encoding="utf8",
        )
        row = dict(corpus_md="manual.md", status="ok", category="document")
        parts = list(r.segments(self.out, row))
        self.assertEqual(
            [(loc, kind) for loc, kind, *_ in parts],
            [("page 1", "extracted"), ("page 1", "ocr"), ("page 2", "extracted")],
        )

    def test_hidden_evidence_does_not_affect_ranking(self):
        self.note("public.txt", "visible phrase")
        self.call("build")
        before = self.ranked("visible")
        (self.src / "vendor").mkdir()
        self.note("vendor/lib.txt", "privatevendor visible")
        self.note("scan.png", "fake image")
        self.note("copy.txt", "visible phrase")
        tr = self.root / "reviews"
        tr.mkdir()
        opts = ["--ocr", "--langs", "eng", "--transcripts", str(tr)]
        with patch.object(c.p, "ocr_image", return_value=("uncertain visible", 25, None)):
            self.call("build", *opts)
            self.assertFalse(self.ranked("uncertain"))
            self.assertFalse(self.ranked("privatevendor"))
            self.assertEqual(len(self.ranked("visible")), 1)
            self.assertAlmostEqual(self.ranked("visible")[0]["score"], before[0]["score"])
            self.assertEqual(self.ranked("uncertain", "--all")[0]["evidence"], "uncertain_ocr")
            q = json.loads((self.out / "review_queue.jsonl").read_text(encoding="utf8"))
            (tr / (q["img_sha"] + ".md")).write_text("corrected", encoding="utf8")
            self.call("build", *opts)
            self.assertFalse(self.ranked("uncertain"))
            self.assertEqual(self.ranked("corrected")[0]["evidence"], "transcript")

    def test_refresh_remove_edit_and_exclude(self):
        self.note("x", "original")
        self.note("y", "another")
        self.call("build")
        with patch.object(r, "build_index", side_effect=AssertionError("unnecessary rebuild")):
            self.assertEqual(self.call("build")[0]["reused"], 2)
        self.note("x", "replacement")
        self.call("build", "--exclude", "y")
        self.assertFalse(self.ranked("original another"))
        self.assertEqual(self.ranked("replacement")[0]["source"], "x")
        (self.src / "x").unlink()
        self.call("build")
        self.assertFalse(self.ranked("replacement"))
        self.call("verify")

    def test_legacy_corpus_read_only_fallback(self):
        self.note("memo", "legacy words")
        self.call("build")
        state = self.out / c.STATE
        meta = json.loads(state.read_text(encoding="utf8"))
        (self.out / r.INDEX).unlink()
        del meta["outputs"][r.INDEX], meta["index_code"], meta["chunks"]
        state.write_text(json.dumps(meta), encoding="utf8")
        self.assertEqual(self.ranked("words")[0]["source"], "memo")
        self.assertFalse((self.out / r.INDEX).exists())
        self.call("build")
        self.assertTrue((self.out / r.INDEX).is_file())

    def test_reject_modified_index_and_hit(self):
        self.note("test", "sample")
        self.call("build")
        path = self.out / self.ranked("sample")[0]["corpus_md"]
        path.write_text("edited")
        with self.assertRaisesRegex(ValueError, "Output changed"):
            self.ranked("sample")
        (self.out / r.INDEX).write_bytes(b"tampered")
        with self.assertRaisesRegex(ValueError, "SEARCH.sqlite3"):
            self.ranked("absent")
