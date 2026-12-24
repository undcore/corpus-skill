"""Offline CLI integration and hard budget checks on complete JSONL output."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import context
import corpus


class ContextTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.src, self.out = self.root / "src", self.root / "corpus"
        self.src.mkdir()
        self.text = (
            "기록\n" * 90 + '회의 일정은 "수요일"로 확정 👋 <|endoftext|>\n' + "다른 내용\n" * 70
        )
        (self.src / "한글 문서.txt").write_text(self.text, encoding="utf8")
        (self.src / "other.txt").write_text("회의 일정 후보일은 월요일", encoding="utf8")
        with patch.object(corpus, "tools", return_value={"languages": ["eng"]}):
            self.call("build", "--src", str(self.src), "--out", str(self.out))

    def call(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with (
            redirect_stdout(out),
            redirect_stderr(err),
            patch.dict(os.environ, {"CORPUS_OUT": str(self.out)}),
        ):
            self.assertEqual(corpus.main(list(args)), 0)
        return out.getvalue(), err.getvalue()

    def test_context_counts_exact_serialization_and_preserves_source(self):
        text, err = self.call(
            "context", "확정 일정", "--budget", "310", "--encoding", "bytes", "--stats"
        )
        stats = json.loads(err)
        self.assertEqual(stats["used"], len(text.encode()))
        self.assertLessEqual(stats["used"], 310)
        item = json.loads(text.splitlines()[0])
        self.assertEqual(item["source"], "한글 문서.txt")
        self.assertIn("수요일", item["text"])
        self.assertTrue(item["clipped"])
        self.assertIn(item["text"], self.text)
        a, b = item["lines"]
        self.assertEqual(b - a, item["text"].count("\n"))
        self.assertEqual(a, 5 + self.text[: self.text.index(item["text"])].count("\n"))

    def test_hybrid_focused_clip_and_unmatched_passage(self):
        text = "unrelated sentence\n" * 33 + "target decision 🍏\n" + "other line\n" * 15
        hit = dict(
            source="a.txt",
            snippet=text,
            body_line=7,
            evidence="extracted",
            location="page 5",
            status="ok",
        )

        def count(s):
            return len(s.encode())

        for budget in (1, 128, 240, 512, 2000):
            output, info = context.pack([hit, hit], "target decision", "hybrid", budget, count)
            self.assertLessEqual(info["used"], budget)
            self.assertEqual(info["used"], count(output))
            if budget >= 240:
                item = json.loads(output)
                self.assertIn("target decision", item["text"])
                self.assertIn(item["text"], text)
                self.assertTrue(item["clipped"])
                self.assertEqual(item["location"], "page 5")
                self.assertEqual(item["lines"][0], 7 + text[: text.index(item["text"])].count("\n"))
        output, _ = context.pack([hit], "결정", "hybrid", 2000, count)
        self.assertEqual(json.loads(output)["text"], text.strip())

    def test_hybrid_drops_weak_tail_only_after_complete_evidence(self):
        def item(text, rank):
            return dict(
                source="log",
                snippet=text,
                location=None,
                body_line=1,
                status="ok",
                evidence="extracted",
                semantic_rank=rank,
            )

        direct = item("station closure notice", 2)
        lead = item("train service suspended", 1)
        tail = item("weather notice", 3)
        for hits, n in [([direct, lead, tail], 2), ([lead, tail], 2), ([direct, tail], 1)]:
            body, stats = context.pack(hits, "station closure notice", "hybrid", 1000, len)
            self.assertEqual(stats["passages"], n)
            self.assertEqual(
                [json.loads(x)["text"] for x in body.splitlines()], [h["snippet"] for h in hits[:n]]
            )

    def test_evidence_assessment_keeps_alternatives_and_rejects_weak_leads(self):
        def hit(text, cosine, gap):
            return dict(
                source="a",
                snippet=text,
                location=None,
                body_line=1,
                evidence="extracted",
                status="ok",
                score=0.2,
                semantic_rank=1,
                _signals=[(cosine, gap)],
            )

        weak = hit("Clouds over Manila", 0.74, 0.01)
        strong = hit("Lemon cake needs flour", 0.80, 0.06)
        opts = dict(query="레몬 케이크", mode="hybrid", budget=512, count=len)
        output, stats = context.pack([weak], **opts, evidence="auto")
        self.assertEqual(output, "")
        self.assertEqual(stats["evidence"], "insufficient")
        self.assertEqual(stats["filtered"], 1)
        self.assertFalse(
            context.pack([hit("마닐라의 구름", 0.74, 0.1)], **opts, evidence="auto")[0]
        )
        self.assertTrue(context.pack([weak], **opts, evidence="off")[0])
        for mode in ("semantic", "hybrid"):
            output, stats = context.pack([strong, weak], **{**opts, "mode": mode}, evidence="auto")
            self.assertEqual(json.loads(output)["text"], strong["snippet"])
            self.assertNotIn("_signals", output)
            self.assertEqual(stats["evidence"], "supported")
            self.assertEqual(stats["used"], len(output))
        output, _ = context.pack([weak], **opts, evidence="auto", expand=["Manila"])
        self.assertEqual(json.loads(output)["text"], weak["snippet"])

    def test_auto_compacts_direct_hits_and_drops_partial_tail(self):
        hit = dict(
            source="log",
            snippet="preface " * 40 + "station closure notice today " + "end " * 90,
            location=None,
            body_line=1,
            status="ok",
            evidence="extracted",
        )
        tail = dict(hit, snippet="station notice")
        args = ([hit, tail], "station closure notice", "bm25", 1000, len)
        body, stats = context.pack(*args, evidence="auto")
        self.assertIn("station closure notice", json.loads(body)["text"])
        self.assertEqual(stats["filtered"], 1)
        self.assertLess(len(body), len(context.pack(*args, evidence="off")[0]))
        self.assertEqual(context.pack([], *args[1:], evidence="auto")[1]["evidence"], "no_matches")
        self.assertFalse(
            context.pack(
                [dict(hit, snippet="the weather is mild")],
                "What is the orbital period?",
                "bm25",
                512,
                len,
                evidence="auto",
            )[0]
        )

    def test_repeated_query_keeps_explanation_beyond_heading(self):
        hit = dict(
            source="a",
            snippet="station closure notice\n"
            + "details " * 40
            + "station closure notice effective Wednesday",
            location=None,
            body_line=1,
            status="ok",
            evidence="extracted",
        )
        for mode in ("bm25", "hybrid"):
            out, _ = context.pack([hit], "station closure notice", mode, 1000, len, evidence="auto")
            self.assertIn("Wednesday", json.loads(out)["text"])

    def test_byte_budget_without_optional_packages_or_network(self):
        with patch.dict(os.environ, {"TIKTOKEN_CACHE_DIR": str(self.root / "empty")}):
            text, stats = self.call("context", "일정", "--budget", "1", "--stats")
            self.assertEqual(text, "")
            self.assertEqual(
                json.loads(stats),
                dict(
                    budget=1,
                    encoding="bytes",
                    used=0,
                    passages=0,
                    evidence="budget_too_small",
                    filtered=0,
                ),
            )
            with self.assertRaisesRegex(ValueError, "fetch-tokenizer"):
                self.call("context", "일정", "--encoding", "o200k_base")
        command = [
            sys.executable,
            "-S",
            corpus.__file__,
            "context",
            "일정",
            "--stats",
            "--budget",
            "350",
        ]
        reply = subprocess.run(
            command,
            cwd=self.root,
            env={**os.environ, "CORPUS_OUT": "./corpus"},
            capture_output=True,
            check=True,
        )
        self.assertTrue(reply.stdout)
        self.assertEqual(len(reply.stdout), json.loads(reply.stderr)["used"])
        self.assertNotIn(b"\r", reply.stdout)

    def test_no_match_and_invalid_budget(self):
        text, stats = self.call("context", "absent", "--encoding", "bytes", "--stats")
        self.assertEqual(text, "")
        self.assertEqual(json.loads(stats)["used"], 0)
        with self.assertRaises(SystemExit):
            self.call("context", "일정", "--budget", "0")

    def test_ordinary_search_and_context_integrity(self):
        raw, _ = self.call("search", "수요일", "--out", str(self.out))
        self.assertIn("snippet", json.loads(raw))
        (self.out / "SEARCH.sqlite3").write_bytes(b"changed")
        with self.assertRaisesRegex(ValueError, "Output changed"):
            self.call("context", "수요일", "--encoding", "bytes")

    def test_evidence_and_duplicate_filter(self):
        hit = dict(
            source='a"\t.txt',
            snippet="secret phrase",
            body_line=10,
            status="partial",
            evidence="uncertain_ocr",
            location="page 3",
        )
        out, info = context.pack([hit, dict(hit, source="b")], "phrase", "literal", 500, len)
        self.assertEqual(info["passages"], 1)
        record = json.loads(out)
        for name in ("source", "location", "evidence", "status"):
            self.assertEqual(record[name], hit[name])
        self.assertEqual(record["lines"], [10, 10])

    def test_distant_terms_do_not_produce_empty_middle(self):
        hit = dict(
            source="memo",
            snippet="red " + "filler " * 100 + "blue",
            body_line=1,
            status="ok",
            evidence="extracted",
            location=None,
        )
        text, _ = context.pack([hit], "red blue", "bm25", 200, len)
        self.assertIn("red", json.loads(text)["text"])

    @unittest.skipUnless(find_spec("tiktoken"), "optional exact token counting")
    def test_offline_tokenizers_recount_full_output(self):
        import tiktoken

        for name in context.VOCABS:
            if not context.cached(name):
                self.skipTest("prefetch tokenizers to test exact counts")
            enc = tiktoken.get_encoding(name)
            for amount in (1, 32, 75, 127, 256, 1024):
                with self.subTest(name=name, amount=amount):
                    data, stats = self.call(
                        "context", "확정", "--budget", str(amount), "--encoding", name, "--stats"
                    )
                    measured = len(enc.encode(data, disallowed_special=()))
                    self.assertLessEqual(measured, amount)
                    self.assertEqual(measured, json.loads(stats)["used"])
                    if amount >= 127:
                        self.assertIn("수요일", json.loads(data)["text"])
