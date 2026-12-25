# Corpus CLI

[한국어 사용법](https://github.com/undcore/corpus-skill/blob/main/README.ko.md) · [Agent instructions](https://github.com/undcore/corpus-skill/blob/main/SKILL.md) · [MIT License](https://github.com/undcore/corpus-skill/blob/main/LICENSE)

`corpus` is a local CLI that retrieves cited evidence from saved documents under a token budget. Index, search and extract passages without an LLM. Use it in scripts or connect the optional [agent skill](SKILL.md) when you want an AI to answer from that evidence.

## Start with the CLI

Use Python 3.10+ in a virtual environment. From the cloned repository or extracted release folder, point the commands at an existing source folder and a dedicated output outside the sources and any shared repository.

```sh
python -m pip install ".[tokens]"
corpus fetch-tokenizer --encoding o200k_base
corpus doctor
corpus build --src ../notes --out ./corpus
corpus verify --src ../notes --out ./corpus
corpus context "schedule approval" --budget 512 --stats
```

The existing `corpus-skill` command runs the same CLI. Use `python scripts/corpus.py` without installing. The basic installation (`python -m pip install .`) has no required third-party packages. To add document converters alongside exact token counting, install `".[documents,tokens]"`. Use `build --preview` with the same paths to inspect the file list first.

## Budgeted evidence

`context` defaults to BM25, five candidates and a 2,000-token budget. Set `--out` or let it read `CORPUS_OUT` or `./corpus`. The existing `search` command still defaults to literal matching and returns full records.

```sh
corpus context "application deadline" --out ../corpus --budget 1000 --encoding o200k_base --stats
corpus context "A-102" --out ../corpus --mode literal --budget 256
corpus context "schedule change" --out ../corpus --mode semantic --model ../e5 --budget 800
```

- Each JSON line includes a source path, Markdown body line range (`lines`), evidence type, page or slide when available, and contiguous `text`. A `clipped` flag marks shortened passages. Repeated excerpts are compared after whitespace normalization. `--dedupe` returns group representatives. Use `search` for alternate editions.
- The hard cap covers stdout including citations, JSON syntax, escaping and the final LF. Keep `--stats` on stderr. Your own prompt, chat formatting and generated answers are outside this budget.
- `--encoding auto` uses [tiktoken](https://github.com/openai/tiktoken) with a verified local `o200k_base` cache when available. Otherwise it bounds UTF-8 bytes conservatively for byte-level BPE. Byte counts can exceed actual token counts. An explicit `o200k_base` or `cl100k_base` request fails if unavailable. Run `corpus fetch-tokenizer --encoding cl100k_base` online once for the second encoding. Counts for other tokenizers may differ.

### When to send context

Ranked `context` and `serve` requests default to `--evidence auto`. This local check uses the existing index. It needs no extra model, network call or rebuild. It tightens excerpts around nearby matches and removes weak candidates while preserving the order of the rest. `search` and literal matching are unchanged. Use `--evidence off` to reproduce v0.3.4 packing and stats, especially when exploring indirect references.

Read `stats.evidence` separately from the extraction type on each citation. `stats.filtered` counts weak candidates examined and skipped before packing. No status text is added to the evidence stream.

| Status | What to do |
| --- | --- |
| `supported` | Check the excerpts against the question before citing them. |
| `insufficient` | Candidates looked weak. Try another phrasing, `--expand` or inspect raw results. |
| `no_matches` | Check spelling, scope and edition. |
| `budget_too_small` | Increase the budget to fit a useful cited excerpt. |

The last three states produce empty stdout. You can skip the downstream model call. This is a relevance estimate. Similar topics may pass without answering the question, and paraphrases may be missed. The filter checks content-term coverage for each phrasing. For vector modes it also considers the pinned E5 cosine and its gap from the fifth eligible neighbour (last if fewer), separately for each phrasing. Similarity applies to a passage as a whole, so inspect clipped text.

## Automatic and selective refresh

Start with an ordinary build. Keep the same source, output, conversion flags and model on later runs. No background process is installed.

```sh
corpus build --src notes --out corpus
corpus build --src notes --out corpus --only "meeting.md" --only "papers"
corpus build --src notes --out corpus --watch --interval 5 --audit-seconds 900
```

- **One-off selection.** Repeat `--only` for exact source-relative files or directories, including deleted paths. For a move include both names. Paths are case-sensitive. Other documents stay at their last indexed version, including edits and deletions. Run `verify` to see pending changes. A full build is required for initial setup, changed settings or duplicate ownership outside the selection.
- **Foreground watch.** A full build runs on startup. Every five seconds by default, the process polls file metadata. Two consecutive matching observations trigger a batched refresh. It checks the entire corpus again every 900 seconds by default to catch edits with unchanged metadata. The interval is measured between checks, so long builds can delay detection. Ignore rules, OCR transcript changes and duplicate dependencies can trigger full checks. Stop with Ctrl+C. Stop the watcher before refreshing the same corpus elsewhere. If it exits on an error, resolve the problem and restart.
- **Cost and scope.** Each build prints a JSON line with `scope` (`all` or `selected`) and `checked_sources`, the number of current source files selected for hashing. Managed outputs are still verified and the directory tree is scanned. A smaller selection does not guarantee a faster build. For infrequent edits use a manual refresh to avoid idle polling. Use a full build before relying on a time-sensitive result.

## Optional agent integration

Place the extracted skill directory in `.agents/skills/corpus-skill` for Codex or `.claude/skills/corpus-skill` for Claude Code. The skill calls the same CLI and guides the agent to check and cite the returned evidence. You can run every command without an agent.

## Ask questions about a saved collection

Save articles as Markdown with their source URLs and put papers, reports and notes in the same input folder. The skill retrieves supporting passages for your answering agent. Web collection and answer generation are separate steps.

Use separate directories for the model, sources and corpus. Install dependencies and download the model once.

```sh
python -m pip install ".[documents,semantic]"
corpus fetch-model --model ../e5
corpus build --src ../notes --out ../corpus --model ../e5
corpus search --out ../corpus --mode semantic --model ../e5 "Why did the schedule change?" --limit 5
corpus search --out ../corpus --mode semantic --model ../e5 "일정 변경" --expand "schedule changes" --limit 10
```

`fetch-model` downloads the ONNX model and tokenizer (about 487 MB) from a pinned [multilingual-e5-small revision](https://huggingface.co/intfloat/multilingual-e5-small/tree/614241f622f53c4eeff9890bdc4f31cfecc418b3/onnx) and checks their SHA-256 digests. You can copy the verified folder to an offline machine. Model weights are distributed separately. CPU is the default. When using a compatible ONNX Runtime installation, set `CORPUS_PROVIDER` to `DmlExecutionProvider` or `CUDAExecutionProvider` to request GPU execution.

- Search embeds the question and compares it with stored 384-dimensional passage vectors using cosine similarity. E5 inputs are truncated to 512 tokens including prefixes. The closest passage may be unrelated. Verify the original and check names and numbers with literal or BM25 search before citing.
- Same-language results can dominate a multilingual collection. For a specific language try its terms directly, or supply up to seven alternate phrasings via `--expand`. Semantic mode embeds each separately and interleaves their rankings, skipping repeated passages. With expansions, `query_index` identifies the original (0) or the alternate (1–7). The score belongs to that query, so the combined list need not descend by score. Translation is supplied by the caller.
- After edits, repeat the original build with the same options. Unchanged passage content reuses its vectors and removed passages leave the index. The build reports newly encoded distinct texts in `encoded` and rows copied from the previous index in `reused_vectors`. Set `CORPUS_MODEL` instead of repeating the model path for queries and refreshes of an existing vector corpus. To remove vectors explicitly, rebuild with `--drop-vectors`.
- Keep `VECTORS.*`, `SEARCH.sqlite3` and extracted text private. An answering agent may send retrieved excerpts to its provider. Use a local answering model as well for a fully offline workflow.

### Storage and upgrades in v0.3.2

Search existing corpora directly. To reclaim space, repeat your original build with the same source, output, conversion flags and model. Keep the entire output directory together. SQLite stores term counts and positions in the generated Markdown. Removing the Markdown breaks retrieval.

| `build --vector-format` | File | Bytes per passage | Use |
| --- | --- | ---: | --- |
| `int16` (default) | `VECTORS.i16` | 768 | Half the vector storage with fine precision |
| `int8` | `VECTORS.i8` | 384 | Smallest index, higher risk of changed rankings |
| `float32` | `VECTORS.f32` | 1,536 | Original embedding precision |

The first vector rebuild of an older corpus defaults to `int16`. Add `--vector-format float32` to retain full precision. Subsequent builds remember the selected format. Matching float32 vectors can be quantized locally without running the encoder again. Switching away from an integer format re-embeds the text. The model size stays the same.

Integer formats scale each passage by its largest absolute component and round to signed integers. Search normalizes scores in blocks for cosine similarity. Close matches can swap positions and decoding can add CPU time. Compare representative queries if exact ordering matters. The `context --budget` rule applies to all formats.

## Hybrid retrieval

Use `--mode hybrid` when you have both a concrete keyword and a question about its meaning. It works with an existing local vector corpus, including v0.3.2 indexes. For a text-only corpus, repeat the original build with `--model ../e5` first. Hybrid retrieval adds no persistent index. BM25 remains the fast, model-free default for `context`.

```sh
corpus context "Why was the schedule delayed?" --out ../corpus --mode hybrid --model ../e5 --budget 512 --stats
corpus search "schedule delay" --out ../corpus --mode hybrid --model ../e5 --expand "일정 연기" --limit 5 --dedupe
```

- Each passage can receive a vote from each of the first 64 BM25 and semantic results. Weighted reciprocal rank fusion adds `w / (4 + bm25_rank)` and `1 / (4 + semantic_rank)` where available. The BM25 weight is 6 when a top-32 lexical candidate contains every distinct query token in a multi-token query and 0.6 otherwise. After the combined pool, deeper results follow semantic order. Edition and visibility filters precede fusion. Document grouping follows it.
- Hybrid mode loads the local model for each CLI invocation. It can be considerably slower than BM25, especially on short queries. For a known identifier or exact code, try literal search first.
- `search` reports a fusion `score` and one-based `bm25_rank` and `semantic_rank`. A null rank means that branch did not contribute. Scores are local to each query. With `--expand`, BM25 uses all terms together, while semantic search interleaves separate phrasings. `query_index` identifies the semantic phrasing when available.
- `context` omits ranking metadata. After a complete match, further excerpts need full content-term coverage for a phrasing. The top semantic result can also qualify with strong semantic support alone.

## Keep a model loaded for multiple questions

For a sequence of queries, start one optional foreground service with a local E5 model and a vector corpus. It uses standard input and output, opens no network port and needs no additional packages beyond the existing semantic dependencies. Existing vector indexes work directly. There is no background installation or automatic startup.

```sh
corpus serve --out ../corpus --model ../e5 --interactive --budget 512
```

Wait for `Ready.`, then type one question per line. Each question returns cited context and separate usage stats. Type `/quit`, close stdin or press Ctrl+C to release the model. Each request is independent. The service retains the encoder, reads the current index on each request and applies the usual integrity checks. Refresh between requests. Restart to change the model or corpus. A separate `corpus context` process cannot reuse this worker. One-shot commands keep their existing defaults.

### Calling the service from a script

Run `corpus serve --out ../corpus --model ../e5` without `--interactive`. Keep stdin open, send one UTF-8 JSON object per line, flush and read one response line before sending the next. Startup status goes to stderr. For example, send these two lines in the same process.

```jsonl
{"query":"What changed in the schedule?","budget":512}
{"command":"search","query":"deadline","mode":"semantic","limit":3}
```

- The default request is `context` with `hybrid` retrieval, five candidates and a 2,000-token budget. `search` returns detailed records with a default limit of 20. Startup flags set defaults. Requests can set `command`, `query`, `mode`, `limit`, `expand` (array), `edition`, `dedupe` and, for context, `budget`, `encoding` and `evidence` (`auto` or `off`). Corpus, model and `--all` visibility are fixed at startup.
- On success, `ok` is true and `output` is a string identical to the corresponding CLI output for the same options. **Pass only the decoded output string to the LLM.** The budget covers that string, including citations and line endings. The JSON wrapper and `stats` are outside the budget. Raw search has no budget and returns null stats.
- A malformed request returns `{"ok":false,"error":"..."}` and the next line can still be processed. The input limit is 65,536 characters per line including the newline. Send EOF to finish. See [a Python client](#python-client) below.

### Python client

```python
import json
import subprocess

with subprocess.Popen(
    ["corpus", "serve", "--out", "../corpus", "--model", "../e5"],
    stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True, encoding="utf-8",
) as worker:
    for question in ["When is the deadline?", "Who approved the new deadline?"]:
        print(json.dumps({"query": question, "budget": 512}), file=worker.stdin, flush=True)
        reply = json.loads(worker.stdout.readline())
        if not reply["ok"]:
            raise RuntimeError(reply["error"])
        print(reply["output"], end="")
    worker.stdin.close()
```

## Ranked passage search

```sh
corpus search --out ../corpus --mode bm25 "schedule approval" --limit 5
corpus search --out ../corpus --mode bm25 "유전 알고리즘" --expand "genetic algorithm"
```

- The default `--mode literal` preserves case-insensitive line search. Use it for exact strings, punctuation, short identifiers and single syllables inside words.
- `--mode bm25` ranks passages matching any query term. It normalizes Unicode and case, splits Hangul into overlapping syllable pairs and indexes other words and numbers. This helps match variations such as `연구계획서` and `연구 계획서`. Add related terms with repeated `--expand` options. Translation and synonym inference are manual.
- As of v0.2.1 the top 32 BM25 candidates receive a proximity boost when all distinct query tokens occur together, in any order. Shorter spans earn a larger boost. This includes terms supplied via `--expand`. Partial matches keep their BM25 score. The candidate pool stays fixed when you change `--limit`.
- Each result includes a `score` (higher ranks first), `snippet`, original `source`, `location` when available, `evidence`, and the Markdown body range `body_line` through `end_line`. Scores are relative to one query, not probabilities. Passages cover at most 900 characters with 100 characters of overlap within a section. Page, slide, OCR and transcript boundaries stay separate. A source can contribute multiple hits.
- `build` creates a private `SEARCH.sqlite3` with passage offsets, citation metadata and term counts. It reuses the index when inputs are unchanged and carries forward compatible document data on edits. BM25 checks the index hash and the Markdown files it reads. Run `verify` for a full audit.
- Existing v0.2.0 indexes get the new ranking immediately. Repeat the original `build` command once to add a SQLite index for faster passage length statistics. Older v0.1.3 corpora work in memory until you rebuild and can require substantial memory.

### Group similar documents and select an edition

```sh
corpus search --out ../corpus --mode bm25 "budget approval" --dedupe --limit 5
corpus search --out ../corpus --mode bm25 "budget approval" --edition v2
corpus search --out ../corpus --mode bm25 "budget approval" --edition "reports/budget_v2_final.pdf"
```

For a v0.2.0 or v0.2.1 disk index, repeat the original `build` command once before using `--dedupe`. Both options work together in BM25 and semantic modes and leave the original files untouched.

- `--dedupe` selects the highest-scoring passage per file, then groups similar documents. The highest-ranked file represents the group. `--limit` counts representatives. Each entry in `alternates` retains its own source, passage, location and estimated `similarity` to the representative. Inspect these entries or search without grouping to find other passages.
- Grouping estimates Jaccard similarity using up to 256 sampled five-word sequences per document. Both the length ratio and similarity must reach 0.8. With fewer than 40 comparable sequences, only identical whitespace-normalized passage content qualifies. Separate reports using a common template can look alike. Check figures and quotations against the specific edition.
- `--edition` selects a single value from `edition_labels` or an exact indexed relative source path. For example, `budget_v2_final_250402.pdf` yields `v2`, `final` and `2025-04-02`. Two-digit years are interpreted as 20xx. Filename hints cannot establish recency or publication status. For byte-identical copies, search the canonical path listed in the manifest's `duplicate_of` field.

### Measure retrieval

From the repository root run `python tools/benchmark_search.py --details`. On 16 synthetic notes and 20 queries, literal search returned the labeled source first 6 times and BM25 18 times. The examples emphasize spacing and reordered words. Neither method resolved two queries requiring synonyms or translation. These numbers describe this fixture only.

To evaluate your own corpus, keep an answer key outside the input and output folders. Use one JSON object per line, for example `{"query":"schedule approval","source":"minutes/may.pdf"}`. Run `python tools/benchmark_search.py --out ../corpus --cases ../answers.jsonl`. The report counts queries with the expected source among the first one and three hits, averages reciprocal rank through five hits (zero on a miss), and measures median in-process search time including integrity checks. Use `--extra 1000` on the synthetic benchmark to add background files.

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
corpus doctor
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

Repeat the original `build` command with the same conversion flags and model. Refresh is automatic. The CLI still hashes the sources and checks managed outputs, so even a same-size edit with an unchanged timestamp is detected. It updates duplicate references and removes stale results for deleted, renamed or newly excluded sources.

| Build field | Meaning |
| --- | --- |
| `index_mode` | `unchanged` keeps the search database, `incremental` copies compatible rows into a staged database, `full` regenerates the lexical index. |
| `reused` / `reused_chunks` | Source extractions and passage records reused, respectively. |
| `encoded` / `reused_vectors` | Distinct texts embedded and existing vector rows reused in a vector build. |

An unchanged repeat skips staging and writes once the current state has been recorded. A first refresh can update metadata. Small edits reuse verified Markdown in place, term frequencies, citation offsets and duplicate sketches. Passage IDs and vector positions follow the same order as a clean build. Removing documents alone can copy the remaining vector blocks without encoding. Edits still involve reading and writing index data, so refresh time also depends on corpus size.

Compatible v0.3.5 outputs can be refreshed directly. A different extraction environment, changed conversion options or an unknown index revision may require more work. Use `--force` after external parser upgrades. Use one writer per corpus and allow room for staged indexes. Manual output edits block refresh. Preserve edits and rebuild in a new directory if interrupted.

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
