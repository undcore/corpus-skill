"""Offline vector lifecycle and ranking with a deterministic encoder double."""

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from importlib.util import find_spec
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import corpus
import semantic
import service


class FakeEncoder:
    def __init__(self, model):
        pass

    def encode(self, texts, *, query=False):
        np = semantic.numpy()
        matrix = np.zeros((len(texts), semantic.DIM), dtype="<f4")
        for i, text in enumerate(texts):
            matrix[i, 0 if ("arrival" in text or "도착" in text) else 1] = 1
        return matrix


@unittest.skipUnless(find_spec("numpy"), "optional NumPy unavailable")
class SemanticTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name)
        self.model = base / "model"
        self.src = base / "src"
        self.out = base / "corpus"
        self.src.mkdir()
        for mock in (
            patch.object(semantic, "Encoder", FakeEncoder),
            patch.object(semantic, "check_model"),
            patch.object(corpus, "tools", return_value={"languages": ["eng"]}),
            patch.dict(os.environ, {"CORPUS_MODEL": ""}),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        self.note("a.txt", "leaving at noon")
        self.note("b_v2.txt", "evening arrival")

    def note(self, name, body):
        (self.src / name).write_text(body, encoding="utf8")

    def run_cli(self, *args):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(corpus.main([*args, "--out", str(self.out)]), 0)
        return [json.loads(line) for line in stdout.getvalue().splitlines()]

    def build(self, *args):
        return self.run_cli("build", "--src", str(self.src), *args)[0]

    def search(self, *args):
        return self.run_cli(
            "search", "도착", "--mode", "semantic", "--model", str(self.model), *args
        )

    def test_refresh_persists_content_and_drops_stale_passages(self):
        self.build()
        with self.assertRaisesRegex(ValueError, "build with --model"):
            self.search()
        self.assertEqual(self.build("--model", str(self.model))["encoded"], 2)
        self.assertEqual(self.search("--limit", "1")[0]["source"], "b_v2.txt")
        with self.assertRaisesRegex(ValueError, "--drop-vectors"):
            self.build()
        with patch.dict(os.environ, {"CORPUS_MODEL": str(self.model)}):
            self.assertEqual(self.build()["encoded"], 0)
            (self.src / "a.txt").unlink()
            self.note("c.txt", "sunset")
            result = self.build()
            self.assertEqual((result["encoded"], result["reused_vectors"]), (1, 1))
        self.assertEqual([h["source"] for h in self.search()], ["b_v2.txt", "c.txt"])
        self.assertEqual(self.run_cli("verify", "--src", str(self.src))[0]["outputs"], "intact")
        self.build("--drop-vectors")
        self.assertFalse((self.out / semantic.VECTORS).exists())
        self.assertTrue(self.run_cli("search", "sunset", "--mode", "bm25"))

    def test_vector_slices_follow_shifted_passages_and_removal(self):
        model = ("--model", str(self.model))
        self.build(*model)
        self.note("0.txt", "arrival " * 260)
        self.note("aa.txt", "new departure")
        result = self.build(*model)
        self.assertEqual(result["reused_chunks"], 2)
        self.assertEqual(result["reused_vectors"], 2)
        actual = (self.out / semantic.VECTORS).read_bytes()
        self.build(*model, "--force")
        self.assertEqual(actual, (self.out / semantic.VECTORS).read_bytes())
        (self.src / "0.txt").unlink()
        with (
            patch.object(semantic, "Encoder", side_effect=AssertionError("encoding")),
            patch.object(
                corpus.retrieval.Reader,
                "_body",
                side_effect=AssertionError("reading unchanged text"),
            ),
        ):
            report = self.build(*model)
        self.assertEqual((report["reused_vectors"], report["encoded"]), (3, 0))
        self.assertEqual(self.search()[0]["source"], "b_v2.txt")
        self.note("a.txt", "replacement")
        report = self.build(*model, "--vector-format", "int8")
        self.assertEqual(report["encoded"], 3)
        self.assertEqual(self.search()[0]["source"], "b_v2.txt")

    def test_format_migration_reuse_and_precision(self):
        model = ("--model", str(self.model))
        with self.assertRaisesRegex(ValueError, "--vector-format"):
            self.build("--vector-format", "int8")
        self.build(*model, "--vector-format", "float32")
        state = self.out / corpus.STATE
        meta = json.loads(state.read_text(encoding="utf8"))
        del meta["vector_format"]
        state.write_text(json.dumps(meta), encoding="utf8")
        self.assertEqual(self.search()[0]["source"], "b_v2.txt")
        for fmt, width, encoded in [
            ("int16", 2, 0),
            ("int8", 1, 2),
            ("float32", 4, 2),
            ("int8", 1, 0),
        ]:
            options = [] if fmt == "int16" else ["--vector-format", fmt]
            report = self.build(*model, *options)
            self.assertEqual((report["vector_format"], report["encoded"]), (fmt, encoded))
            path = self.out / semantic.FORMATS[fmt]
            self.assertEqual(list(self.out.glob("VECTORS.*")), [path])
            self.assertEqual(path.stat().st_size, 2 * semantic.DIM * width)
            self.assertEqual(self.build(*model)["vector_format"], fmt)
            self.assertEqual(self.search()[0]["source"], "b_v2.txt")
        with self.assertRaisesRegex(ValueError, "--vector-format"):
            self.build("--drop-vectors", "--vector-format", "int8")

    def test_quantized_cosine_rescales_signed_rows_across_blocks(self):
        np = semantic.numpy()
        rng = np.random.default_rng(23)
        rows = rng.standard_normal((2051, semantic.DIM)).astype("<f4")
        rows /= np.linalg.norm(rows, axis=1, keepdims=True)
        q = rows[[0, 2050]]
        for dtype, tolerance in [("<i2", 0.00002), ("i1", 0.003)]:
            codes = semantic.quantize(rows, np.dtype(dtype))
            scores = semantic.similarities(codes, q)
            np.testing.assert_allclose(scores, rows @ q.T, atol=tolerance)
            np.testing.assert_array_equal(scores.argmax(axis=0), [0, 2050])
            codes[-1] = 0
            with self.assertRaisesRegex(ValueError, "Invalid vector"):
                semantic.similarities(codes, q)

    def test_privacy_grouping_and_integrity(self):
        (self.src / "vendor").mkdir()
        self.note("vendor/extra.txt", "arrival hidden")
        self.note("c_v3.txt", "evening  arrival")
        self.build("--model", str(self.model))
        self.assertEqual(len(self.search()), 3)
        self.assertEqual(len(self.search("--all")), 4)
        self.assertEqual([h["source"] for h in self.search("--edition", "v3")], ["c_v3.txt"])
        hit = self.search("--dedupe", "--limit", "1")[0]
        self.assertEqual(hit["score"], 1.0)
        self.assertEqual(hit["alternates"][0]["corpus_md"], corpus.md_name("c_v3.txt"))
        packed = self.run_cli(
            "context",
            "도착",
            "--mode",
            "semantic",
            "--model",
            str(self.model),
            "--dedupe",
            "--encoding",
            "bytes",
            "--budget",
            "150",
        )
        self.assertEqual([item["source"] for item in packed], ["b_v2.txt"])
        self.assertNotIn("alternates", packed[0])
        (self.out / semantic.VECTORS).write_bytes(b"corrupt")
        with self.assertRaisesRegex(ValueError, "VECTORS"):
            self.search()

    def test_failed_refresh_preserves_previous_index(self):
        self.build("--model", str(self.model))
        self.note("a.txt", "changed")
        with patch.object(FakeEncoder, "encode", side_effect=ValueError("inference failed")):
            with self.assertRaisesRegex(ValueError, "inference failed"):
                self.build("--model", str(self.model))
        self.assertEqual(self.search()[0]["source"], "b_v2.txt")

    def test_query_expansions_interleave_distinct_passages(self):
        self.note("c.txt", "another arrival")
        self.build("--model", str(self.model))
        hits = self.search("--expand", "departure", "--expand", "arrival")
        self.assertEqual([h["source"] for h in hits], ["b_v2.txt", "a.txt", "c.txt"])
        self.assertEqual([h["query_index"] for h in hits], [0, 1, 0])
        self.assertEqual(self.search("--expand", "departure", "--limit", "2"), hits[:2])
        self.assertEqual(self.search("--dedupe", "--expand", "departure")[1]["query_index"], 1)
        self.assertNotIn("query_index", self.search()[0])

    def hybrid(self, query, *args, command="search"):
        return self.run_cli(command, query, "--mode", "hybrid", "--model", str(self.model), *args)

    def test_hybrid_reuses_existing_vectors_and_verifies_outputs(self):
        self.build()
        with self.assertRaisesRegex(ValueError, "build with --model"):
            self.hybrid("arrival")
        self.build("--model", str(self.model))
        before = corpus.inventory(self.out)
        hits = self.hybrid("도착")
        self.assertEqual(hits[0]["source"], "b_v2.txt")
        self.assertIsNone(hits[0]["bm25_rank"])
        self.assertEqual(hits[0]["semantic_rank"], 1)
        self.assertIsNone(self.hybrid("?!")[0]["bm25_rank"])
        self.assertEqual(self.hybrid("arrival", "--limit", "1")[0]["bm25_rank"], 1)
        self.assertEqual(corpus.inventory(self.out), before)
        (self.out / semantic.VECTORS).write_bytes(b"bad")
        with self.assertRaisesRegex(ValueError, "VECTORS"):
            self.hybrid("arrival")

    def test_hybrid_scope_expansion_context_and_dedupe(self):
        (self.src / "vendor").mkdir()
        self.note("vendor/hidden.txt", "secret arrival")
        self.note("c_v3.txt", "evening   arrival")
        self.build("--model", str(self.model))
        hits = self.hybrid("도착", "--expand", "noon")
        self.assertEqual(len(hits), 3)
        self.assertEqual(len(self.hybrid("도착", "--all")), 4)
        self.assertEqual(
            [x["source"] for x in self.hybrid("도착", "--edition", "v3")], ["c_v3.txt"]
        )
        expanded = next(h for h in hits if h["source"] == "a.txt")
        self.assertEqual((expanded["query_index"], expanded["bm25_rank"]), (1, 1))
        group = self.hybrid("evening arrival", "--dedupe")[0]
        self.assertEqual(group["source"], "b_v2.txt")
        self.assertEqual(group["alternates"][0]["source"], "c_v3.txt")
        packed = self.hybrid(
            "evening arrival",
            "--dedupe",
            "--budget",
            "150",
            "--encoding",
            "bytes",
            command="context",
        )
        self.assertEqual([x["source"] for x in packed], ["b_v2.txt"])
        self.assertFalse({"alternates", "bm25_rank", "semantic_rank", "score"} & packed[0].keys())
        self.assertEqual(self.hybrid("도착", "--budget", "1", command="context"), [])

    def test_hybrid_fixed_pool_and_stable_ties(self):
        for i in range(semantic.FUSION_DEPTH + 8):
            self.note(f"f{i:03}.txt", f"arrival platform {i}")
        self.note("z.txt", "unique evening")
        self.build("--model", str(self.model), "--vector-format", "int8")
        few = self.hybrid("unique evening arrival", "--limit", "5")
        many = self.hybrid("unique evening arrival", "--limit", "200")
        self.assertEqual(few, many[:5])
        self.assertEqual(len(many), semantic.FUSION_DEPTH + 11)
        self.assertEqual(len(many), len({h["source"] for h in many}))
        self.assertEqual(
            [h["score"] for h in many], sorted((h["score"] for h in many), reverse=True)
        )
        lexical = next(h for h in many if h["source"] == "z.txt")
        self.assertEqual(lexical["bm25_rank"], 1)
        self.assertIsNone(lexical["semantic_rank"])

    def serve(self, stream, *args):
        stdout, stderr = io.StringIO(), io.StringIO()
        with patch("sys.stdin", stream), redirect_stdout(stdout), redirect_stderr(stderr):
            code = corpus.main(["serve", "--out", str(self.out), "--model", str(self.model), *args])
        self.assertEqual(code, 0)
        self.assertIn("Ready.", stderr.getvalue())
        return stdout.getvalue(), stderr.getvalue()

    def test_service_reuses_one_encoder_and_matches_cli(self):
        self.build("--model", str(self.model))
        before = corpus.inventory(self.out)
        queries = [
            dict(query="도착", budget=140),
            dict(
                query="arrival",
                command="search",
                mode="semantic",
                dedupe=True,
                expand=["departure"],
            ),
            dict(query="noon", mode="bm25", limit=1),
            dict(query="leaving", mode="literal", command="search"),
            dict(query="도착", budget=1),
        ]
        data = "".join(json.dumps(item) + "\n" for item in queries)
        with patch.object(semantic, "Encoder", side_effect=FakeEncoder) as load:
            output, _ = self.serve(io.StringIO(data), "--encoding", "bytes")
        load.assert_called_once_with(self.model.resolve())
        replies = [json.loads(x) for x in output.splitlines()]
        self.assertEqual(len(replies), len(queries))
        self.assertTrue(all(x["ok"] for x in replies))
        self.assertEqual(
            json.loads(replies[0]["output"]),
            self.hybrid("도착", "--encoding", "bytes", "--budget", "140", command="context")[0],
        )
        self.assertEqual(len(replies[0]["output"].encode()), replies[0]["stats"]["used"])
        self.assertIsNone(replies[1]["stats"])
        self.assertEqual(
            [json.loads(x) for x in replies[1]["output"].splitlines()],
            self.run_cli(
                "search",
                "arrival",
                "--mode",
                "semantic",
                "--model",
                str(self.model),
                "--dedupe",
                "--expand",
                "departure",
            ),
        )
        self.assertEqual(json.loads(replies[2]["output"])["source"], "a.txt")
        self.assertEqual(json.loads(replies[3]["output"])["source"], "a.txt")
        self.assertEqual(replies[-1]["output"], "")
        self.assertEqual(corpus.inventory(self.out), before)

    def test_service_evidence_override_and_raw_output(self):
        self.build("--model", str(self.model))
        queries = [
            dict(query="도착"),
            dict(query="도착", evidence="off"),
            dict(query="도착", command="search", evidence="auto"),
            dict(query="도착", evidence="unknown"),
            dict(query="도착", command="search"),
            dict(query="도착", mode="semantic", limit=1, evidence="auto"),
        ]
        data = "".join(json.dumps(item) + "\n" for item in queries)
        output, _ = self.serve(io.StringIO(data), "--encoding", "bytes")
        replies = [json.loads(x) for x in output.splitlines()]
        self.assertEqual([r["ok"] for r in replies], [True, True, False, False, True, True])
        self.assertEqual(replies[0]["stats"]["evidence"], "supported")
        self.assertEqual(replies[0]["stats"]["passages"], 1)
        self.assertEqual(replies[1]["stats"]["passages"], 2)
        self.assertNotIn("evidence", replies[1]["stats"])
        self.assertNotIn("_signals", replies[4]["output"])
        self.assertEqual(replies[5]["stats"]["evidence"], "supported")
        output, _ = self.serve(io.StringIO(data), "--evidence", "off", "--encoding", "bytes")
        self.assertEqual(json.loads(output.splitlines()[0]), replies[1])

    def test_service_rejects_malformed_and_out_of_scope_requests(self):
        (self.src / "vendor").mkdir()
        self.note("vendor/other.txt", "secret arrival")
        self.build("--model", str(self.model))
        invalid = ["{", "null", "[]", "{}", "x" * (service.MAX_LINE + 20)]
        invalid += [
            json.dumps({"query": "arrival", **values})
            for values in (
                {"query": 123},
                {"limit": False},
                {"limit": 0},
                {"budget": 0},
                {"mode": "other"},
                {"command": "build"},
                {"model": "elsewhere"},
                {"out": "elsewhere"},
                {"all": True},
                {"expand": [1]},
                {"expand": ["a"] * 8},
                {"mode": "literal", "dedupe": True},
                {"edition": " "},
                {"encoding": "other"},
                {"command": "search", "budget": 100},
                {"query": "\ud800"},
            )
        ]
        valid = json.dumps(dict(command="search", query="arrival"))
        output, _ = self.serve(io.StringIO("\n".join([*invalid, valid])))
        replies = [json.loads(x) for x in output.splitlines()]
        self.assertEqual(len(replies), len(invalid) + 1)
        self.assertTrue(all(not item["ok"] for item in replies[:-1]))
        self.assertTrue(replies[-1]["ok"])
        self.assertNotIn("vendor", replies[-1]["output"])

    def test_service_reopens_verified_index_after_changes(self):
        self.build("--model", str(self.model))
        path = self.out / semantic.VECTORS
        original = path.read_bytes()

        def requests():
            yield '{"query":"arrival","command":"search"}\n'
            path.write_bytes(bytes(len(original)))
            yield '{"query":"arrival"}\n'
            path.write_bytes(original)
            self.note("c.txt", "new arrival")
            self.build("--model", str(self.model), "--vector-format", "int8")
            yield '{"query":"arrival","command":"search"}\n'
            (self.out / corpus.md_name("c.txt")).write_bytes(b"changed")
            yield '{"query":"arrival","command":"search"}\n'

        gen = requests()

        class Input:
            def readline(self, size):
                return next(gen, "")

        output, _ = self.serve(Input())
        first, bad, updated, edited = map(json.loads, output.splitlines())
        self.assertNotIn("c.txt", first["output"])
        self.assertIn("Output changed", bad["error"])
        self.assertIn("c.txt", updated["output"])
        self.assertIn("Output changed", edited["error"])

    def test_service_interactive_quit_and_missing_vectors(self):
        self.build()
        with self.assertRaisesRegex(ValueError, "build with --model"):
            self.serve(io.StringIO(""))
        self.build("--model", str(self.model))
        output, err = self.serve(
            io.StringIO("\n도착\n/quit\nignored\n"),
            "--interactive",
            "--limit",
            "1",
            "--encoding",
            "bytes",
        )
        self.assertEqual(json.loads(output)["source"], "b_v2.txt")
        self.assertEqual(json.loads(err.splitlines()[-1])["used"], len(output.encode()))

    def test_empty_index(self):
        for item in self.src.iterdir():
            item.unlink()
        self.assertEqual(self.build("--model", str(self.model))["vectors"], 0)
        self.assertEqual(self.search(), [])
        self.assertEqual(self.hybrid("arrival"), [])


class ModelTests(unittest.TestCase):
    def test_fusion_votes_by_passage_and_rewards_agreement(self):
        order, scores, ranks = semantic.fuse([1, 2, 3], [2, 1, 4], False)
        self.assertEqual(set(order), {1, 2, 3, 4})
        self.assertEqual(ranks[1], (1, 2))
        self.assertEqual(ranks[4], (None, 3))
        self.assertGreater(scores[1], scores[3])
        self.assertGreater(scores[2], scores[4])
        self.assertEqual(semantic.fuse([1, 2, 3], [2, 1, 4], True)[0][0], 1)
        self.assertEqual(semantic.fuse([1, 2], [2, 3], False)[0][0], 2)
        self.assertEqual(semantic.fuse([1, 2], [2, 3], True)[0][0], 1)

    def test_fetch_does_not_overwrite_foreign_files(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / "tokenizer.json"
            path.write_bytes(b"other")
            with self.assertRaisesRegex(ValueError, "Refusing"):
                semantic.fetch_model(path.parent)
            self.assertEqual(path.read_bytes(), b"other")

    @unittest.skipUnless(os.getenv("CORPUS_TEST_MODEL"), "set CORPUS_TEST_MODEL for local E5")
    def test_real_cross_language(self):
        model = semantic.Encoder(Path(os.environ["CORPUS_TEST_MODEL"]))
        passages = model.encode(
            ["The last train leaves at midnight.", "Lemon cake needs flour and sugar."]
        )
        q = model.encode(["기차 막차는 언제 출발하나요?"], query=True)[0]
        self.assertGreater(passages[0] @ q, passages[1] @ q)

    @unittest.skipUnless(os.getenv("CORPUS_TEST_MODEL"), "set CORPUS_TEST_MODEL for local E5")
    def test_real_context_abstains_and_preserves_cross_language(self):
        model = Path(os.environ["CORPUS_TEST_MODEL"])
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            src, out = root / "src", root / "out"
            src.mkdir()
            (src / "cake.txt").write_text("Lemon cake needs flour and sugar.", encoding="utf8")
            (src / "rail.txt").write_text("The last train leaves at midnight.", encoding="utf8")
            opts = ["--out", str(out), "--model", str(model)]
            with redirect_stdout(io.StringIO()):
                self.assertEqual(corpus.main(["build", "--src", str(src), *opts]), 0)
            for question, source in [
                ("기차 막차는 언제 출발하나요?", "rail.txt"),
                ("레몬 케이크를 만들려면 어떤 재료가 필요해?", "cake.txt"),
                ("목성의 위성 유로파의 공전 주기는?", None),
            ]:
                stream = io.StringIO()
                with redirect_stdout(stream):
                    self.assertEqual(
                        corpus.main(
                            [
                                "context",
                                question,
                                *opts,
                                "--mode",
                                "hybrid",
                                "--limit",
                                "1",
                                "--encoding",
                                "bytes",
                            ]
                        ),
                        0,
                    )
                if source is None:
                    self.assertEqual(stream.getvalue(), "")
                else:
                    self.assertEqual(json.loads(stream.getvalue())["source"], source)
