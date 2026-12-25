"""Offline integration tests for the short corpus CLI workflow."""

import io
import json
import os
import re
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import corpus


class SimpleCliTests(unittest.TestCase):
    def setUp(self):
        work = tempfile.TemporaryDirectory()
        self.addCleanup(work.cleanup)
        self.root = Path(work.name)
        self.addCleanup(os.chdir, Path.cwd())
        os.chdir(self.root)
        environment = patch.dict(os.environ)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop("CORPUS_OUT", None)
        detected_tools = patch.object(corpus, "tools", return_value={"languages": ["eng"]})
        detected_tools.start()
        self.addCleanup(detected_tools.stop)

    def call(self, *args):
        stdout = io.StringIO()
        with redirect_stdout(stdout):
            self.assertEqual(corpus.main(list(args)), 0)
        return [json.loads(line) for line in stdout.getvalue().splitlines()]

    def help_text(self, *args):
        stdout = io.StringIO()
        with redirect_stdout(stdout), self.assertRaises(SystemExit) as exit_status:
            corpus.main(list(args))
        self.assertEqual(exit_status.exception.code, 0)
        return stdout.getvalue()

    def source(self, path, contents):
        file = self.root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(contents, encoding="utf-8")

    def test_main_help_lists_the_three_workflow_commands(self):
        help_text = self.help_text("--help")
        for command in ("add", "search", "context"):
            self.assertRegex(help_text, rf"(?m)^\s+{command}\s+\S")
        for command in ("build", "verify", "serve", "doctor", "fetch-model", "fetch-tokenizer"):
            self.assertNotRegex(help_text, rf"(?m)^\s+{command}\s+\S")
        self.assertIn("--help-all", help_text)

    def test_help_all_lists_advanced_commands(self):
        help_text = self.help_text("--help-all")
        for command in ("add", "search", "context", "build", "verify", "serve"):
            self.assertRegex(help_text, rf"(?m)^\s+{command}\s+\S")

    def test_add_shares_build_options_with_a_positional_source(self):
        add_options = set(re.findall(r"--[\w-]+", self.help_text("add", "--help")))
        build_options = set(re.findall(r"--[\w-]+", self.help_text("build", "--help")))
        self.assertNotIn("--src", add_options)
        self.assertEqual(add_options, build_options - {"--src"})
        self.source("docs/keep.txt", "amber compass")
        self.source("docs/draft.txt", "draft notes")
        preview = self.call("add", "./docs", "--preview", "--exclude", "draft*")[0]
        self.assertEqual(preview["included"], ["keep.txt"])
        self.assertFalse((self.root / "corpus").exists())

    def test_default_corpus_supports_literal_search_and_ranked_context(self):
        self.source("docs/exact.txt", "The amber compass points east.")
        self.source("docs/separate.txt", "The amber trail runs past the spare compass.")
        self.call("add", "./docs")

        hits = self.call("search", "amber compass")
        self.assertEqual([hit["source"] for hit in hits], ["exact.txt"])
        passages = self.call("context", "compass amber", "--encoding", "bytes")
        self.assertIn("exact.txt", [passage["source"] for passage in passages])

    def test_corpus_out_default_and_explicit_out_precedence(self):
        self.source("docs/env.txt", "amber compass")
        self.source("other/explicit.txt", "amber compass")
        os.environ["CORPUS_OUT"] = "./env-index"
        self.call("add", "./docs")
        self.call("add", "./other", "--out", "./explicit-index")
        self.assertFalse((self.root / "corpus").exists())

        for args in (("search",), ("context", "--encoding", "bytes")):
            with self.subTest(command=args[0]):
                default = self.call(*args, "amber compass")
                explicit = self.call(*args, "amber compass", "--out", "./explicit-index")
                self.assertEqual([hit["source"] for hit in default], ["env.txt"])
                self.assertEqual([hit["source"] for hit in explicit], ["explicit.txt"])

    def test_add_incrementally_refreshes_a_legacy_build(self):
        self.source("docs/first.txt", "amber compass")
        self.call("build", "--src", "./docs", "--out", "./corpus")
        self.source("docs/second.txt", "silver sextant")

        refresh = self.call("add", "./docs")[0]
        self.assertEqual(refresh["reused"], 1)
        self.assertEqual(refresh["index_mode"], "incremental")
        self.assertEqual(self.call("search", "silver sextant")[0]["source"], "second.txt")
        self.assertEqual(self.call("build", "--src", "./docs", "--out", "./corpus")[0]["reused"], 2)


if __name__ == "__main__":
    unittest.main()
