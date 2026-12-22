# Corpus Skill

[한국어 사용법](https://github.com/undcore/corpus-skill/blob/main/README.ko.md) · [Agent instructions](https://github.com/undcore/corpus-skill/blob/main/SKILL.md) · [MIT License](https://github.com/undcore/corpus-skill/blob/main/LICENSE)

Turn a local folder into Markdown that an agent can search and cite. Each included file gets a manifest entry with its relative path, SHA-256, extractor, status and warnings. The source stays untouched. Search is literal and local. No API key, vector database or model download is required.

## Install

Use Python 3.10 or later. Clone the whole folder into your agent's skills directory. For a project-local Codex installation, run from the project root.

```sh
git clone https://github.com/undcore/corpus-skill.git .agents/skills/corpus-skill
```

For Claude Code use `.claude/skills/corpus-skill` as the destination. For standalone use, clone to any directory. Example request for Codex:

> Use $corpus-skill to index the meeting records, skip drafts, and find the slide where the schedule was approved. Cite the original file and flag uncertain results.

## Quick start

For an optional standalone command, run `python -m pip install .` in the clone using your virtual environment. Substitute `corpus-skill` for `python scripts/corpus.py` below. Use `python -m pip install ".[documents]"` to include the optional Python document dependencies.

Run these commands from the cloned folder. Replace the examples with two **separate** directories. Choose an existing input and an empty or new output. Keeping the corpus outside a shared repository helps protect private material.

```sh
python scripts/corpus.py doctor
python scripts/corpus.py build --src ../notes --out ../corpus --exclude "drafts" --preview
python scripts/corpus.py build --src ../notes --out ../corpus --exclude "drafts"
python scripts/corpus.py verify --src ../notes --out ../corpus
python scripts/corpus.py search --out ../corpus "approved" --limit 5
```

Preview lists the included names without parsing or saving rules. Search prints one JSON object per matching line. Use `source`, `location` and `corpus_md` to inspect the surrounding text. `--all` includes uncertain OCR, partial extractions, vendor and build content. Profiles contain samples and ZIP listings contain names only. Consult the original for calculations or quotations.

## Formats

| Input | Local requirement | Scope |
| --- | --- | --- |
| Text, code, CSV, JSON | Python | UTF-8, UTF-16 BOM or CP949. Large or numeric inputs may be sampled |
| HWPX, PPTX, PPTM | Python | XML text, slide markers and available speaker notes |
| HWP 5 | olefile | Body paragraphs. Restricted files may yield only a preview. Embedded objects are omitted |
| PDF | Poppler pdftotext or pypdf | Page markers. Sparse pages can use pdftoppm and Tesseract |
| DOCX, XLSX, HTML | Pandoc | Markdown conversion. Use a recent build with an XLSX reader |
| Legacy DOC | LibreOffice and Pandoc | Opt in with `--legacy-doc` for trusted files |
| Images | Tesseract | Use `--ocr`. Pillow enables transparency handling and rotation retries |
| ZIP, JAR, GZip | Python | Up to 5,000 entry names or a GZip text profile |
| SQLite | Python | Opt in with `--include-sqlite` for offline copies. Schema and row counts only |

Install optional Python dependencies in the interpreter that runs the skill. Skip packages for formats you do not use.

```sh
python -m pip install olefile pypdf pypandoc-binary Pillow
```

The Pandoc wheel is optional when `pandoc` is on PATH. For OCR, install Tesseract with the requested language data and Poppler for scanned PDFs. Set `CORPUS_TESSDATA` for a custom language data directory. No cloud transcription service is called.

On Windows, the tool checks PATH first and then the standard Program Files locations for Tesseract and LibreOffice. You do not need to add the entire LibreOffice program directory to PATH. It can contain another Python interpreter. For example, install with WinGet and check which languages are available.

```powershell
winget install --id tesseract-ocr.tesseract --exact --source winget
winget install --id TheDocumentFoundation.LibreOffice --exact --source winget
python scripts/corpus.py doctor
```

Check for `kor` and `eng` before requesting both. A scanned PDF also requires `pdftoppm` on PATH and either `pdftotext` or `pypdf`. Legacy DOC conversion needs Pandoc and permission to launch headless LibreOffice with a temporary profile. If the host blocks it, inspect the reported exit code and use an authorized local environment.

## Privacy and exclusions

Use trusted local inputs and a private output directory. The corpus contains extracted text, file names and potentially copies of review images. It is not anonymized. Treat generated Markdown as untrusted content and avoid automatic loading of remote links or images.

- Hidden names, links, common key or credential filenames, databases and some dependency directories are skipped by default. See `DEFAULTS` in [corpus.py](https://github.com/undcore/corpus-skill/blob/main/scripts/corpus.py). Name filters cannot detect sensitive text inside an ordinary document or names inside a ZIP listing.
- Add one case-insensitive glob per line to `.corpusignore` at the source root. Blank lines and lines starting with `#` are ignored. Bare patterns match a file or directory name anywhere. Patterns with a slash match the whole relative path. A star can span directories. There are no negation rules.
- Repeat `--exclude` to add filters. They persist on successful builds and combine with new filters. Use `--reset-excludes` to clear saved CLI rules. Preview the resulting scope first.

```text
drafts/
*payroll*
archive/internal/*
```

## Refresh and review

Repeat the build command with the same conversion flags. The tool hashes all included files and reuses matching extractions when configuration and code agree. It updates duplicate references and prunes generated copies for deleted, renamed or newly excluded sources. Use `--force` after external parser upgrades. Use one writer per corpus and allow room for a staged copy. Manually changed outputs block refresh. Preserve edits and rebuild in a new directory if interrupted.

- `INDEX.md` links to individual Markdown files. `MANIFEST.jsonl` maps sources to outputs. `COVERAGE.md` lists statuses and warnings.
- `verify` checks the current included file set, source hashes and generated file hashes. A clean result does not establish extraction accuracy. Build returns 1 for failed or unsupported files while retaining the report. Inspect partial and review statuses even when the exit code is zero.
- For Korean and English OCR, add `--ocr --langs kor+eng`. Empty results or mean word confidence below 60 enter `review_queue.jsonl`. The `.img` files contain the original image bytes or rasterized PDF page. Inspect them locally using a viewer that detects the format.
- Save reviewed text as `<img_sha>.md` in a separate directory, record its origin and mark unreadable spans. Rebuild with `--ocr --langs kor+eng --transcripts ../transcripts`. The original OCR and the supplied transcript stay in separate blocks. Confirm numbers and names against originals.

## Test

Run `python -m unittest discover -s tests -v`. Tests generate temporary synthetic inputs. The text PDF and DOCX cases require ReportLab plus a PDF reader, and Pandoc respectively. Optional integration cases exercise a Word 97 DOC round trip, Korean and English OCR with a Korean system font, scanned PDF page citations, traineddata-only folders and blank image review. Missing prerequisites trigger skips. The transcript import test uses simulated OCR.

## Releases

[Download the latest release](https://github.com/undcore/corpus-skill/releases/latest) for the skill ZIP, Python wheel, source distribution and SHA-256 checksums.

CI runs on branch pushes and pull requests. It tests Linux, Windows and macOS, with OCR and legacy DOC integration on Linux. To publish, update the version in `pyproject.toml`, wait for CI, then push a matching `vX.Y.Z` tag. The tag workflow reruns CI and publishes only after checking the packages and the extracted ZIP. Only the publishing job has write permission. This workflow publishes to GitHub Releases only.

## License

Copyright (c) 2026 undcore

The [MIT License](https://github.com/undcore/corpus-skill/blob/main/LICENSE) covers this project's code, skill instructions, tests and documentation. You may use, modify and redistribute them, including commercially. Include the copyright and permission notices in all copies or substantial portions.

Third-party tools, libraries and OCR models retain their own licenses. This license grants no rights to source documents or their content reproduced in a generated corpus.
