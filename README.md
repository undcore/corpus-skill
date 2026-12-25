# Corpus CLI

Index local documents, search for exact phrases, and pull excerpts with source citations within a token budget. Requires Python 3.10+.

From the repository root:

```sh
python -m pip install .
corpus add ./docs
corpus search "exact phrase"
corpus context "question" --budget 1000
```

Run `corpus add ./docs` again after changing the source files. Keep the index private. It contains extracted text.

[한국어](README.ko.md) · [Agent skill](SKILL.md) · [Releases](https://github.com/undcore/corpus-skill/releases) · [MIT](LICENSE)
