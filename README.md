# Corpus CLI

[한국어 사용법](https://github.com/undcore/corpus-skill/blob/main/README.ko.md) · [Agent instructions](https://github.com/undcore/corpus-skill/blob/main/SKILL.md) · [MIT License](https://github.com/undcore/corpus-skill/blob/main/LICENSE)

Index a local folder, find an exact phrase, or extract cited passages within a token budget. The basic workflow runs locally with Python 3.10+ and needs no model or third-party dependencies.

## Quick start

For a known phrase in a short text file or an open document, start with your editor's Find command. Use this CLI for repeated lookups across formats or when cited excerpts must fit a budget.

From the cloned repository or extracted release folder, install the CLI and point it at your documents.

```sh
python -m pip install .
corpus add ./docs
corpus search "query"
corpus context "question" --budget 1000
```

- `add` creates or refreshes the index for `./docs`. Repeat it with the same settings after edits, moves, or deletions.
- `search` finds literal, case-insensitive matches and returns detailed records. Use it for exact phrases and identifiers.
- `context` ranks passages with BM25 and returns cited excerpts as JSON lines. Use it to gather evidence for a question.

The three commands use `--out` when given, then `CORPUS_OUT`, then `./corpus` relative to the working directory. Keep that directory private and outside the sources. Preview the input list with `corpus add ./docs --preview`. Use `python scripts/corpus.py` in place of `corpus` to run from the checkout without installing.

## Formats and optional extras

The basic install handles text, code, HWPX, PPTX, PPTM, and archive listings. Install only the extras you need, for example `python -m pip install ".[pdf,tokens]"`.

| Extra | What it adds |
| --- | --- |
| `pdf` | pypdf for PDF text. Poppler's `pdftotext` also works if installed separately. |
| `hwp` | olefile for HWP 5 paragraphs. Protected files may yield only preview text. |
| `ocr` | Pillow for image preparation. Install Tesseract and its language data separately, and Poppler's `pdftoppm` for scanned PDFs. |
| `pandoc` | Bundled Pandoc for DOCX, XLSX, and HTML. An existing Pandoc on PATH also works. |
| `documents` | All four document extras. |
| `tokens` | tiktoken for exact counts with a locally cached vocabulary. |
| `semantic` | Runtime dependencies for the optional local E5 model. |

Run `corpus doctor` to check converters and OCR languages. Use `corpus add ./docs --ocr --langs kor+eng` for Korean and English OCR. `--legacy-doc` also requires LibreOffice and Pandoc. Use it with trusted files. `--include-sqlite` records schema and row counts from offline copies.

## Read and cite the results

PDF OCR targets pages with very little extractable text. A page with a searchable header and an embedded scan can lose text inside the image. Check important figures against the original page.

```sh
corpus context "application deadline" --budget 1000 --stats
corpus search "application deadline" --mode bm25 --limit 5
```

Each context line includes the original path (`source`), the Markdown body line range (`lines`), an extraction type (`evidence`), and the passage (`text`). It includes a page or slide location when available. Check clipped passages, OCR, and conflicting editions against the original before citing. Large files may be sampled and archive listings provide filenames only.

`context` defaults to five candidates and a 2,000-token cap. The cap includes citations, JSON syntax, and newlines on stdout. `--stats` goes to stderr. A prompt or answer added by the caller has its own cost. The default `--encoding auto` uses a verified local `o200k_base` cache with tiktoken when available and otherwise counts UTF-8 bytes as a conservative upper bound for byte-level BPE. To use exact counts, install the `tokens` extra and run `corpus fetch-tokenizer --encoding o200k_base` once online. Then pass `--encoding o200k_base` to require that cache. The same setup is available for `cl100k_base`.

Ranked context checks passage relevance by default. In the stats, `supported` means you should inspect the excerpts for actual support. `insufficient` and `no_matches` suggest trying different terms or checking the corpus scope. `budget_too_small` means the result could not fit a cited excerpt. These last three statuses return empty stdout. For exploratory review, try `--evidence off` or examine `search` results.

## Keep source and output private

Use trusted files. The generated corpus can contain extracted text, filenames, and copies of images for review. Filename filters skip hidden files, links, and some common credential and database names. Sensitive text in ordinary documents and filenames inside archive listings can still appear. Treat extracts as untrusted content and avoid automatically loading their links or images.

Add case-insensitive glob patterns to `.corpusignore` in the source root. A bare pattern matches a name at any depth, and a pattern containing a slash matches the whole source-relative path. Repeat `--exclude` to add persistent CLI rules and use `--reset-excludes` to clear them. Review the scope with `--preview`. Keep the whole corpus together, including the generated Markdown that retrieval reads.

Review `COVERAGE.md` for incomplete conversions and `MANIFEST.jsonl` for the mapping to originals. `INDEX.md` links to the extracts. Failed or unsupported files produce exit code 1 and retain the reports. `verify` checks file sets and hashes. Check the original for extraction accuracy. For OCR review, use the local `review_queue.jsonl` and save corrections as `<img_sha>.md` in a separate folder passed to `--transcripts` on the next refresh.

## Advanced commands

```sh
corpus --help
corpus --help-all
corpus add --help
corpus verify --src ./docs --out ./corpus
```

The short help shows `add`, `search`, and `context`. The full help lists all commands, including `build`, `verify`, `doctor`, `serve`, `fetch-model`, and `fetch-tokenizer`. Existing commands and options still work. `add SOURCE` takes the same build options as `build --src SOURCE`. The `corpus-skill` executable is an alias for `corpus`.

- **Refresh scope.** Use repeated `--only RELATIVE_PATH` for exact source-relative files or folders, including both names for a move. Other documents retain their last indexed version. Use `--watch` for foreground polling, or rerun `add` manually. Use one writer per corpus and preserve generated files as managed output.
- **Search options.** Use `--mode bm25` for ranked lexical results, `--expand` for alternate terms, `--edition` for a filename-derived label or exact source path, and `--dedupe` to group similar documents. `--all` includes records normally excluded from the search view, such as review material.
- **Local vectors.** With the `semantic` extra, run `corpus fetch-model --model ../e5` once, then `corpus add ./docs --model ../e5`. Use `--mode semantic` or `--mode hybrid` with `--model ../e5` for queries. Use the same model and conversion options for refreshes. Retrieval scores are relevance estimates. Check quotes, names, and numbers against the original.
- **Repeated vector queries.** Use `corpus serve --out ./corpus --model ../e5 --interactive` to keep the model loaded. Without `--interactive`, send one JSON request per line over stdin and read one response per line. Use only the decoded `output` field as evidence. The service opens no network port.

See the [v0.3.7 reference](https://github.com/undcore/corpus-skill/blob/v0.3.7/README.md) for conversion limits, refresh and retrieval internals, vector formats, and a Python client for `serve`.

## Agent integration

For Codex or Claude Code, extract the release's skill directory into `.agents/skills/corpus-skill` or `.claude/skills/corpus-skill`, respectively. The skill calls the same CLI and uses its output to answer with citations. Keep excerpts within the permitted answering environment. An agent can send excerpts to its model provider.

## Releases and tests

Run `python -m unittest discover -s tests -v` from the checkout. Tests that require optional converters skip when their tools are unavailable. Download the skill ZIP, Python distributions, and checksums from the [latest GitHub release](https://github.com/undcore/corpus-skill/releases/latest). Release CI checks Linux, Windows, and macOS and publishes from a version tag matching `pyproject.toml`.

## License

Copyright (c) 2026 undcore

The project's code, skill instructions, tests, and documentation use the [MIT License](https://github.com/undcore/corpus-skill/blob/main/LICENSE). Third-party tools and models retain their own licenses. Rights to use source documents and their extracted content depend on the applicable terms for those materials.
