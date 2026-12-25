# Corpus CLI

[English](README.md) · [에이전트 지침](SKILL.md) · [MIT 라이선스](LICENSE)

로컬 폴더를 색인하고, 지정한 문자열을 찾고, 토큰 예산 안에서 근거를 출처와 함께 발췌합니다. 기본 기능은 Python 3.10 이상에서 동작하며 모델이나 외부 패키지가 필요 없습니다.

## 빠른 시작

이미 열어 둔 문서나 짧은 텍스트에서 정확한 문구 하나를 찾을 때는 편집기 검색이 간편합니다. 여러 형식의 자료를 반복 조회하거나 출처까지 포함한 발췌 길이를 제한해야 할 때 이 CLI를 사용하세요.

복제한 저장소나 릴리스 ZIP을 푼 폴더에서 CLI를 설치하고 문서 폴더를 지정합니다.

```sh
python -m pip install .
corpus add ./docs
corpus search "검색어"
corpus context "질문" --budget 1000
```

- `add`는 `./docs`의 색인을 만듭니다. 문서를 수정하거나 옮기거나 삭제한 뒤 같은 옵션으로 실행하면 색인을 갱신합니다.
- `search`는 기본적으로 대소문자를 구분하지 않고 문자열을 찾아 상세 결과를 반환합니다. 정확한 문구나 식별자를 찾을 때 사용합니다.
- `context`는 BM25로 관련 구절의 순위를 매기고, 출처와 발췌를 JSON 줄 단위로 반환합니다. 질문에 답할 근거를 모을 때 사용합니다.

세 명령 모두 `--out`으로 지정한 경로를 우선 사용합니다. 생략하면 `CORPUS_OUT`, 이 값도 없으면 현재 작업 폴더의 `./corpus`를 사용합니다. 색인 폴더는 원본 밖에 두고 비공개로 관리하세요. `corpus add ./docs --preview`로 대상 파일을 미리 확인할 수 있습니다. 설치 없이 실행하려면 저장소에서 `corpus` 대신 `python scripts/corpus.py`를 사용하세요.

## 지원 형식과 선택 설치

기본 설치로 텍스트, 소스 코드, HWPX, PPTX, PPTM과 압축 파일 목록을 처리합니다. 필요한 항목만 선택해 설치하세요. 예를 들어 PDF와 토큰 수 계산이 필요하면 `python -m pip install ".[pdf,tokens]"`를 실행합니다.

| 추가 항목 | 설치되는 기능 |
| --- | --- |
| `pdf` | pypdf로 PDF 본문을 추출합니다. 별도로 설치한 Poppler의 `pdftotext`도 사용할 수 있습니다. |
| `hwp` | olefile로 HWP 5 본문 문단을 읽습니다. 보호 문서는 미리보기만 추출될 수 있습니다. |
| `ocr` | Pillow로 OCR에 사용할 이미지를 준비합니다. Tesseract와 언어 데이터는 별도로 설치합니다. 스캔 PDF에는 Poppler의 `pdftoppm`도 필요합니다. |
| `pandoc` | Pandoc으로 DOCX, XLSX, HTML을 변환합니다. PATH에 있는 Pandoc도 사용할 수 있습니다. |
| `documents` | 위의 문서 처리 항목 네 가지를 한꺼번에 설치합니다. |
| `tokens` | 로컬 캐시에 저장된 토큰 사전과 tiktoken으로 정확한 토큰 수를 계산합니다. |
| `semantic` | 선택 사항인 로컬 E5 모델의 실행 라이브러리를 설치합니다. |

`corpus doctor`로 변환 도구와 OCR 언어를 확인합니다. 한영 OCR은 `corpus add ./docs --ocr --langs kor+eng`로 실행합니다. 구형 DOC는 신뢰할 수 있는 파일에 한해 LibreOffice와 Pandoc을 설치하고 `--legacy-doc`을 지정하세요. 닫힌 SQLite DB 사본에 `--include-sqlite`를 사용하면 스키마와 행 수를 기록합니다.

## 근거를 읽고 인용하기

PDF OCR은 추출한 텍스트가 거의 없는 페이지만 대상으로 합니다. 머리말과 이미지가 섞인 페이지에서는 이미지 속 글자가 빠질 수 있습니다. 중요한 수치는 원본 페이지에서 확인하세요.

```sh
corpus context "신청 기한" --budget 1000 --stats
corpus search "신청 기한" --mode bm25 --limit 5
```

`context`의 각 줄에는 원본 경로(`source`), 추출한 Markdown 본문의 줄 범위(`lines`), 추출 방식(`evidence`), 발췌(`text`)가 들어갑니다. 확인 가능한 경우 쪽이나 슬라이드 위치도 포함합니다. 잘린 발췌, OCR 결과, 판본이 다른 자료는 인용 전에 원본과 대조하세요. 대용량 파일은 일부만 추출될 수 있고 압축 파일 목록에는 파일 이름만 들어갑니다.

`context`의 기본값은 후보 5개와 2,000토큰입니다. 예산에는 출처, JSON 문법, 개행을 포함한 표준 출력 전체가 들어갑니다. `--stats`는 표준 오류로 나갑니다. 호출자가 덧붙인 질문과 답변은 별도로 계산해야 합니다. 기본 `--encoding auto`는 tiktoken과 검증된 로컬 `o200k_base` 사전이 있으면 이를 사용합니다. 없으면 바이트 기반 BPE 토큰 수의 보수적인 상한으로 UTF-8 바이트 수를 사용합니다. 정확한 수가 필요하면 `tokens`를 설치하고 온라인에서 `corpus fetch-tokenizer --encoding o200k_base`를 한 번 실행한 뒤 조회에 `--encoding o200k_base`를 지정하세요. `cl100k_base`도 같은 방법으로 준비할 수 있습니다.

순위 검색으로 얻은 근거는 기본적으로 관련성을 검사합니다. 통계의 `supported`는 발췌가 질문을 뒷받침하는지 확인할 후보가 있다는 뜻입니다. `insufficient`나 `no_matches`이면 표현을 바꾸거나 자료 범위를 확인하세요. `budget_too_small`은 출처와 발췌를 함께 담기에는 예산이 작다는 뜻입니다. 마지막 세 상태에서는 표준 출력이 비어 있습니다. 후보를 더 넓게 검토하려면 `--evidence off`를 지정하거나 `search`를 사용하세요.

## 원본과 색인을 비공개로 관리하기

신뢰할 수 있는 파일을 사용하세요. 색인에는 추출한 본문, 파일명, 검토용 이미지 사본이 포함될 수 있습니다. 숨김 파일, 링크, 일부 인증 정보와 DB 파일명은 기본으로 제외하지만, 일반 문서 본문의 민감한 내용이나 압축 파일 내부의 파일명은 결과에 남을 수 있습니다. 발췌문에 포함된 링크나 이미지는 자동으로 열지 마세요.

원본 폴더의 `.corpusignore`에 대소문자를 구분하지 않는 제외 패턴을 한 줄씩 추가합니다. 이름만 쓰면 모든 하위 폴더에 적용되고 슬래시가 들어가면 원본 기준 상대 경로 전체와 비교합니다. `--exclude`를 여러 번 지정하면 규칙을 추가로 저장하며, `--reset-excludes`로 기존 명령행 규칙을 지울 수 있습니다. `--preview`로 범위를 확인하세요. 검색에 쓰이는 추출 Markdown을 포함해 색인 폴더 전체를 함께 보관하세요.

`COVERAGE.md`에서 불완전한 변환을 확인하고, `MANIFEST.jsonl`에서 원본과 결과물의 대응 관계를 확인합니다. 추출문은 `INDEX.md`에서 열 수 있습니다. 실패하거나 지원되지 않는 파일이 있으면 보고서를 남기고 종료 코드 1을 반환합니다. `verify`는 파일 목록과 해시를 확인합니다. 추출 정확도는 원본과 대조하세요. OCR은 `review_queue.jsonl`에서 검토 대상을 확인하고, 전사문을 별도 폴더에 `<img_sha>.md`로 저장한 뒤 다음 갱신에 `--transcripts`로 폴더를 지정할 수 있습니다.

## 고급 명령

```sh
corpus --help
corpus --help-all
corpus add --help
corpus verify --src ./docs --out ./corpus
```

기본 도움말은 `add`, `search`, `context`를 표시합니다. 전체 도움말에는 `build`, `verify`, `doctor`, `serve`, `fetch-model`, `fetch-tokenizer`도 나옵니다. 기존 명령과 옵션도 계속 사용할 수 있습니다. `add SOURCE`는 `build --src SOURCE`와 같은 빌드 옵션을 받습니다. `corpus-skill`도 같은 CLI를 실행합니다.

- **갱신 범위.** 특정 파일이나 폴더만 갱신하려면 정확한 원본 기준 상대 경로를 `--only RELATIVE_PATH`로 지정합니다. 이동한 자료는 이전 경로와 새 경로를 함께 지정합니다. 그 밖의 문서는 마지막 색인 상태를 유지합니다. 직접 `add`를 다시 실행하거나 `--watch`로 변경을 감시할 수 있습니다. 한 번에 한 프로세스에서 갱신하고 생성된 파일은 그대로 보관하세요.
- **검색 옵션.** `--mode bm25`는 관련도 순으로 결과를 정렬하고, `--expand`는 관련 표현을 추가합니다. `--edition`은 파일명에서 얻은 판본 표기나 정확한 원본 상대 경로로 범위를 좁히고, `--dedupe`는 비슷한 문서를 묶습니다. 검토 자료처럼 기본 검색 범위에서 빠지는 항목을 포함하려면 `--all`을 사용합니다.
- **로컬 벡터.** `semantic`을 설치하고 `corpus fetch-model --model ../e5`로 모델을 한 번 받은 뒤 `corpus add ./docs --model ../e5`를 실행합니다. 검색할 때는 `--mode semantic` 또는 `--mode hybrid`와 함께 `--model ../e5`를 지정합니다. 갱신할 때 같은 모델과 변환 옵션을 사용하세요. 점수는 관련성 추정치이므로 인용문, 이름, 수치는 원본과 대조하세요.
- **반복 질문.** `corpus serve --out ./corpus --model ../e5 --interactive`를 실행하면 모델을 재사용합니다. `--interactive`를 생략하면 표준 입력으로 JSON 요청을 한 줄씩 보내고 표준 출력에서 응답을 한 줄씩 읽을 수 있습니다. 답변 근거로는 파싱한 `output` 문자열만 사용합니다. 서비스는 네트워크 포트를 열지 않습니다.

변환 한계, 갱신과 검색 방식, 벡터 저장 형식은 [v0.3.7 상세 안내](https://github.com/undcore/corpus-skill/blob/v0.3.7/README.ko.md)를 참고하세요.

## 에이전트 연결

릴리스에서 스킬을 받아 Codex는 `.agents/skills/corpus-skill`, Claude Code는 `.claude/skills/corpus-skill`에 넣습니다. 스킬은 같은 CLI를 호출하고 결과를 출처와 함께 답변에 사용합니다. 에이전트가 발췌를 모델 제공자에게 보낼 수 있으므로 허용된 환경 안에서만 자료를 사용하세요.

## 릴리스와 테스트

복제한 저장소에서 `python -m unittest discover -s tests -v`를 실행합니다. 선택 도구가 없으면 해당 테스트는 건너뜁니다. [최신 릴리스](https://github.com/undcore/corpus-skill/releases/latest)에서 스킬 ZIP, Python 배포본, 체크섬을 받을 수 있습니다. CI는 Linux, Windows, macOS에서 검사하고 `pyproject.toml`과 일치하는 버전 태그에서 배포합니다.

## 라이선스

Copyright (c) 2026 undcore

이 프로젝트의 코드, 스킬 지침, 테스트, 문서에는 [MIT 라이선스](LICENSE)를 적용합니다. 외부 도구와 모델에는 각각의 라이선스가 적용됩니다. 원본 문서와 추출문의 사용 권한은 해당 자료의 이용 조건에 따릅니다.
