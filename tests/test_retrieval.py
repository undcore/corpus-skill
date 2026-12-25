"""Search regressions using real temporary corpora and synthetic documents."""

import io
import json
import math
import os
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

    def test_partial_keeps_unselected_edits_and_deletions_pending(self):
        self.note("a", "alpha")
        self.note("b", "bravo")
        self.note("c", "charlie")
        self.call("build")
        self.note("a", "changed")
        self.note("b", "pending")
        (self.src / "c").unlink()
        (self.src / "notes").mkdir()
        self.note("notes/new.txt", "fresh")
        report = self.call("build", "--only", "a", "--only", "notes")[0]
        self.assertEqual(report["checked_sources"], 2)
        self.assertTrue(self.ranked("fresh"))
        self.assertTrue(self.ranked("changed"))
        self.assertTrue(self.ranked("bravo"))
        self.assertTrue(self.ranked("charlie"))
        self.assertFalse(self.ranked("pending"))
        self.call("build", "--only", "c")
        self.assertFalse(self.ranked("charlie"))
        self.call("build")
        self.assertTrue(self.ranked("pending"))
        self.call("verify")

    def test_only_guards_configuration_and_duplicate_promotion(self):
        self.note("a", "duplicate")
        self.note("b", "duplicate")
        self.call("build")
        for bad in ("../a", str(self.src / "a"), "missing", "."):
            with self.assertRaises(ValueError):
                self.call("build", "--only", bad)
        (self.src / "a").unlink()
        with self.assertRaises(c.NeedsFull):
            self.call("build", "--only", "a")
        self.call("build", "--only", "a", "--only", "b")
        self.assertEqual(self.ranked("duplicate")[0]["source"], "b")
        self.note(".corpusignore", "b")
        with self.assertRaises(c.NeedsFull):
            self.call("build", "--only", "b")

    def test_watch_batches_and_full_audit(self):
        self.note("a", "first")
        self.note("b", "bravo")
        output = io.StringIO()

        def ticks():
            self.note("a", "second")
            yield
            self.note("a", "third version")
            yield
            yield
            self.note("b", "delta")
            yield
            raise KeyboardInterrupt

        sequence = ticks()
        with (
            patch.object(c.time, "sleep", side_effect=lambda _: next(sequence)),
            patch.object(c.time, "monotonic", side_effect=[0, 1, 2, 3, 4, 4]),
            redirect_stdout(output),
        ):
            code = c.main(
                [
                    "build",
                    "--src",
                    str(self.src),
                    "--out",
                    str(self.out),
                    "--watch",
                    "--interval",
                    "1",
                    "--audit-seconds",
                    "4",
                ]
            )
        self.assertEqual(code, 130)
        events = list(map(json.loads, output.getvalue().splitlines()))
        self.assertEqual([e["checked_sources"] for e in events], [2, 1, 2])
        self.assertTrue(self.ranked("third"))
        self.assertTrue(self.ranked("delta"))

    def test_busy_database_does_not_publish_a_new_manifest(self):
        self.note("memo", "old")
        self.call("build")
        before = c.inventory(self.out)
        self.note("memo", "new")
        replace = Path.replace

        def busy(path, target):
            if path.name == r.INDEX:
                raise PermissionError("busy")
            return replace(path, target)

        with patch.object(Path, "replace", busy), patch.object(c.time, "sleep"):
            with self.assertRaises(PermissionError):
                self.call("build")
        self.assertEqual(c.inventory(self.out), before)
        self.call("build")
        self.call("verify")

    def test_unchanged_build_skips_staging_but_checks_content(self):
        self.note("note.txt", "before")
        initial = self.call("build")[0]
        self.assertEqual(initial["index_mode"], "full")
        with patch.object(c.tempfile, "TemporaryDirectory", side_effect=AssertionError("stage")):
            result = self.call("build")[0]
        self.assertEqual((result["index_mode"], result["reused_chunks"]), ("unchanged", 1))
        path = self.src / "note.txt"
        stamp = path.stat().st_mtime_ns
        self.note("note.txt", "edited")
        os.utime(path, ns=(stamp, stamp))
        self.assertEqual(self.call("build")[0]["reused"], 0)
        self.assertTrue(self.ranked("edited"))
        (self.out / c.md_name("note.txt")).write_text("manual edit")
        with self.assertRaisesRegex(ValueError, "Output changed"):
            self.call("build")

    def test_incremental_rows_match_fresh_build_after_shifts(self):
        self.note("a.txt", "obsolete")
        self.note("b.txt", "first marker " * 250)
        self.note("c.txt", "station words")
        self.note("d.txt", "unchanged notes " * 150)
        self.note("empty.txt", "...")
        self.note("copy.txt", "station words")
        self.call("build")
        (self.src / "a.txt").unlink()
        self.note("aa.txt", "new 구절 " * 500)
        self.note("c.txt", "revision")
        with patch.object(r.editions, "store", wraps=r.editions.store) as store:
            result = self.call("build")[0]
        self.assertEqual(result["index_mode"], "incremental")
        self.assertGreater(result["reused_chunks"], 1)
        self.assertEqual(
            {call.args[1] for call in store.call_args_list}, {"aa.txt", "c.txt", "copy.txt"}
        )
        self.assertFalse(self.ranked("obsolete"))
        self.assertEqual(self.ranked("station")[0]["source"], "copy.txt")

        def snapshot():
            db = sqlite3.connect(self.out / r.INDEX)
            try:
                return [
                    db.execute(f"SELECT * FROM {table} ORDER BY 1,2").fetchall()
                    for table in ("documents", "spans", "postings", "sketches")
                ]
            finally:
                db.close()

        actual = snapshot()
        self.assertEqual(self.call("build", "--force")[0]["index_mode"], "full")
        self.assertEqual(actual, snapshot())

    def test_refresh_failure_preserves_output_and_incompatible_index_rebuilds(self):
        self.note("a", "original")
        self.note("b", "retained")
        self.call("build")
        before = c.inventory(self.out)
        self.note("a", "latest")
        with patch.object(r, "copy_terms", side_effect=ValueError("interrupted")):
            with self.assertRaisesRegex(ValueError, "interrupted"):
                self.call("build")
        self.assertEqual(before, c.inventory(self.out))
        self.assertTrue(self.ranked("original"))
        state = self.out / c.STATE
        meta = json.loads(state.read_text(encoding="utf8"))
        meta["index_code"] = ["unknown", "version"]
        c.write(state, c.dump(meta))
        result = self.call("build")[0]
        self.assertEqual((result["index_mode"], result["reused"]), ("full", 1))
        self.assertTrue(self.ranked("retained"))
        self.assertTrue(self.ranked("latest"))

    def test_saved_exclusions_and_skipped_count_refresh_without_reindexing(self):
        self.note("one.txt", "doc")
        self.call("build")
        self.note("skip.txt", "omitted")
        report = self.call("build", "--exclude", "skip.txt")[0]
        self.assertEqual((report["skipped"], report["index_mode"]), (1, "unchanged"))
        self.assertEqual(self.call("build")[0]["skipped"], 1)
        (self.src / "skip.txt").unlink()
        self.assertEqual(self.call("build")[0]["skipped"], 0)
        self.assertIn("roots: 0", (self.out / "COVERAGE.md").read_text(encoding="utf8"))

    def test_compact_offsets_across_unicode_and_line_endings(self):
        source = "mixed.txt"
        (self.out / "files").mkdir(parents=True)
        path = self.out / c.md_name(source)
        lines = ["   ", "  alpha 시작", "한글💡" * 720, "next line  ", "tail"]
        path.write_bytes(
            (
                "---\r\nkey: val\r\n---\r\nheader\r\n\r\n###\r\n<!-- page 3 -->\r\n"
                + "\r\n".join(lines[:-1])
                + "\u2028"
                + lines[-1]
            ).encode()
        )
        row = dict(
            source=source,
            status="ok",
            category="document",
            parser="test",
            corpus_md=c.md_name(source),
        )
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        expected = list(r.windows(lines, 5))
        self.assertEqual(r.populate(db, self.out, [row]), len(expected))
        self.assertNotIn("snippet", [x[1] for x in db.execute("PRAGMA table_info(passages)")])
        reader = r.Reader(db, self.out)
        self.assertEqual(list(reader.all_texts()), [(i, w[2]) for i, w in enumerate(expected, 1)])
        for i, w in enumerate(expected, 1):
            h = reader.hit(i)
            self.assertEqual((h["body_line"], h["end_line"], h["snippet"]), w)
            self.assertEqual(h["location"], "page 3")
        path.write_bytes(b"edited")
        with self.assertRaisesRegex(ValueError, "Output changed"):
            r.Reader(db, self.out).hit(1)

    def test_legacy_embedded_passage(self):
        db = sqlite3.connect(":memory:")
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        db.executescript("""
            CREATE TABLE passages(id,source,status,location,evidence,body_line,end_line,snippet,size,hidden);
            INSERT INTO passages VALUES(1,'old.txt','ok',NULL,'extracted',5,5,'old memo',2,0);
            CREATE TABLE postings(term,passage,tf);
            INSERT INTO postings VALUES('old',1,1),('memo',1,1);
        """)
        self.assertEqual(list(r.Reader(db).all_texts()), [(1, "old memo")])
        self.assertEqual(list(r.ranked(db, "memo old", False, 5))[0]["snippet"], "old memo")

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

    def test_group_similar_documents_before_limit_and_keep_citations(self):
        base = " ".join(f"test{i}" for i in range(150))
        self.note("report_v1.txt", "calibration " + base)
        self.note("report_v2.txt", "calibration " + base.replace("test82 ", "changed "))
        self.note("other.txt", "calibration " + " ".join(f"other{i}" for i in range(200)))
        self.call("build")
        hits = self.ranked("calibration", "--dedupe", "--limit", "2")
        self.assertEqual(len(hits), 2)
        leader = next(h for h in hits if h["alternates"])
        self.assertEqual(len(leader["alternates"]), 1)
        alt = leader["alternates"][0]
        self.assertEqual({leader["source"], alt["source"]}, {"report_v1.txt", "report_v2.txt"})
        self.assertGreaterEqual(alt["similarity"], 0.8)
        self.assertEqual(alt["corpus_md"], c.md_name(alt["source"]))
        self.assertIn("calibration", alt["snippet"])
        self.assertEqual(hits[:1], self.ranked("calibration", "--dedupe", "--limit", "1"))
        self.assertNotIn("alternates", self.ranked("calibration")[0])
        (self.out / alt["corpus_md"]).write_text("changed", encoding="utf8")
        with self.assertRaisesRegex(ValueError, "Output changed"):
            self.ranked("calibration", "--dedupe")

    def test_edition_filter_precedes_limit_and_handles_dates(self):
        self.note("report_v10_FINAL.txt", "blue blue")
        self.note("report_v1_초안_250402.txt", "blue sky")
        self.note("report_v1.2_20250230.txt", "blue cloud")
        self.call("build")
        draft = self.ranked("blue", "--edition", "V1", "--limit", "1")[0]
        self.assertEqual(draft["edition_labels"], ["v1", "초안", "2025-04-02"])
        for tag in ("초안", "2025-04-02", draft["source"]):
            self.assertEqual(self.ranked("blue", "--edition", tag), [draft])
        self.assertEqual(
            self.ranked("blue", "--edition", "final")[0]["edition_labels"], ["v10", "final"]
        )
        self.assertEqual(self.ranked("blue", "--edition", "v1.2")[0]["edition_labels"], ["v1.2"])
        self.assertFalse(self.ranked("blue", "--edition", "v2"))
        self.assertEqual(self.ranked("blue", "--dedupe", "--edition", "v1")[0]["alternates"], [])

    def test_short_numeric_changes_and_hidden_text(self):
        self.note("a.txt", "approved budget 30")
        self.note("b.txt", "approved budget 31")
        self.note("c.txt", "approved  budget 30")
        (self.src / "vendor").mkdir()
        self.note("vendor/d_final.txt", "approved  budget  30")
        self.call("build")
        hits = self.ranked("budget", "--dedupe")
        self.assertEqual(len(hits), 2)
        self.assertEqual(sum(len(h["alternates"]) for h in hits), 1)
        self.assertFalse(self.ranked("budget", "--edition", "final"))
        self.assertEqual(len(self.ranked("budget", "--edition", "final", "--all")), 1)
        self.assertEqual(
            sum(len(h["alternates"]) for h in self.ranked("budget", "--dedupe", "--all")), 2
        )

    def test_existing_index_supports_filter_and_requests_rebuild_for_grouping(self):
        self.note("note_v3", "alpha")
        self.call("build")
        db = sqlite3.connect(self.out / r.INDEX)
        try:
            db.execute("DROP TABLE sketches")
            db.commit()
        finally:
            db.close()
        self.assertEqual(len(list(r.bm25(self.out, "alpha", False, 2, edition="v3"))), 1)
        with self.assertRaisesRegex(ValueError, "Repeat build"):
            list(r.bm25(self.out, "alpha", False, 2, dedupe=True))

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
