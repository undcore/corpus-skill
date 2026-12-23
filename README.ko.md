# Corpus Skill

[English](README.md) · [에이전트 지침](SKILL.md) · [MIT 라이선스](LICENSE)

저장해 둔 논문, 메모, 보고서에서 질문에 답할 근거를 찾고 원본 경로와 PDF 쪽 번호, 슬라이드 위치를 확인합니다. 문자열·BM25 검색은 모델 없이 쓸 수 있습니다. 다국어 임베딩을 선택하면 한국어 질문으로 영어 자료도 검색할 수 있습니다. 문서 변환, 임베딩, 검색은 모두 로컬에서 실행됩니다.

## 설치와 사용

Python 3.10 이상이 필요합니다. 프로젝트 루트에서 다음 명령으로 Codex 스킬을 설치합니다.

```sh
git clone https://github.com/undcore/corpus-skill.git .agents/skills/corpus-skill
```

Claude Code에서 사용하려면 설치 경로를 `.claude/skills/corpus-skill`로 바꿉니다. 독립 실행할 때는 원하는 폴더에 복제합니다.

> $corpus-skill로 회의 자료에서 초안 폴더를 제외하고 색인을 만들어 줘. 일정이 확정된 근거를 원본 파일명과 슬라이드 번호로 알려 줘.

터미널 명령으로 설치하려면 복제한 폴더에서 가상 환경을 활성화하고 `python -m pip install .`을 실행합니다. 문서 처리용 Python 패키지까지 설치하려면 `python -m pip install ".[documents]"`를 사용합니다. 이후 아래 명령의 `python scripts/corpus.py` 부분을 `corpus-skill`로 바꿔 실행할 수 있습니다.

아래 명령은 복제한 폴더에서 실행합니다. 원본은 이미 존재하는 폴더로, 출력은 원본과 겹치지 않는 새 폴더로 지정합니다. 개인 자료의 출력 경로는 공유 저장소 밖에 두세요.

```sh
python scripts/corpus.py doctor
python scripts/corpus.py build --src ../자료 --out ../색인 --exclude "초안" --preview
python scripts/corpus.py build --src ../자료 --out ../색인 --exclude "초안"
python scripts/corpus.py verify --src ../자료 --out ../색인
python scripts/corpus.py search --out ../색인 "일정 확정" --limit 5
```

## 저장한 자료로 질문에 답하기

웹에서 찾은 글은 본문과 출처 URL을 Markdown으로 저장하고 논문은 PDF로 같은 자료 폴더에 모으세요. 스킬이 로컬 파일에서 근거를 찾아 주면 호출한 AI가 발췌와 원문을 확인해 출처가 있는 답변을 작성합니다. 웹 수집과 답변 생성은 별도 단계입니다.

### 처음 한 번 준비하기

모델, 자료, 색인 폴더를 서로 분리하세요. 인터넷이 필요한 단계는 의존성 설치와 모델 다운로드입니다.

```sh
python -m pip install ".[documents,semantic]"
corpus-skill fetch-model --model ../e5
corpus-skill build --src ../자료 --out ../색인 --model ../e5
```

`fetch-model`은 [multilingual-e5-small](https://huggingface.co/intfloat/multilingual-e5-small)의 고정 버전에서 ONNX 모델과 토크나이저 약 487 MB를 받아 SHA-256을 확인합니다. 오프라인 PC에는 준비한 모델 폴더를 복사하면 됩니다. 스킬 ZIP이나 휠에 가중치는 들어 있지 않습니다.

### 필요할 때 질문하기

```sh
corpus-skill search --out ../색인 --mode semantic --model ../e5 "일정이 바뀐 이유는 무엇인가?" --limit 5
corpus-skill search --out ../색인 --mode semantic --model ../e5 "일정 변경" --expand "schedule changes" --limit 10
corpus-skill search --out ../색인 --mode bm25 "일정 변경" --dedupe --limit 5
```

> $corpus-skill로 저장한 자료에서 일정 변경 이유를 찾아 줘. 한글과 영어 자료를 모두 확인하고 근거마다 파일명과 쪽 번호를 달아 줘. 자료만으로 확인할 수 없는 내용은 따로 표시해 줘.

- 의미 검색은 질의를 새로 임베딩하고 저장해 둔 384차원 벡터와 코사인 유사도를 계산합니다. 입력은 접두어를 포함해 최대 512토큰입니다. 관련 자료가 없어도 가까운 결과가 나오므로 인용 전에 원문을 확인하세요. 정확한 식별자와 수치는 문자열 검색이나 BM25로 교차 확인하세요.
- 여러 언어가 섞이면 질문과 같은 언어의 결과가 앞설 수 있습니다. 영문 근거가 필요하면 영어 용어로 검색하거나 `--expand`에 영어 표현을 직접 추가하세요. 의미 검색은 원래 질문과 추가 표현을 각각 임베딩한 뒤 순위별로 번갈아 보여 주고 같은 구간은 한 번만 표시합니다. `query_index`는 원래 질문이 0, 추가 표현은 순서대로 1~7입니다. 점수는 해당 표현과의 유사도이며 여러 표현을 합친 결과는 점수순이 아닙니다. 내장 자동 번역은 없습니다.
- 자료를 추가·수정·삭제한 뒤에는 원래 옵션으로 `build`를 다시 실행하세요. 동일한 본문 구간은 재사용하고 빠진 구간은 색인에서 제거합니다. `encoded`는 새로 계산한 고유 구간 수, `reused_vectors`는 이전 색인에서 가져온 구간 수입니다. 검색과 기존 벡터 색인 갱신 시 `CORPUS_MODEL` 환경 변수로 모델 경로를 지정할 수도 있습니다. `build --drop-vectors`는 선택적 벡터 색인을 제거합니다.
- 모델은 기본적으로 CPU에서 실행합니다. `VECTORS.f32`, `SEARCH.sqlite3` 및 추출 본문은 비공개로 보관하세요. 답변을 만드는 AI가 클라우드에서 실행된다면 그 서비스가 발췌를 처리할 수 있습니다. 완전한 오프라인 사용에는 답변 생성기도 로컬에서 실행해야 합니다.

## 검색어와 관련성이 높은 본문 찾기

```sh
python scripts/corpus.py search --out ../색인 --mode bm25 "세미나 일정을 확정" --limit 5
python scripts/corpus.py search --out ../색인 --mode bm25 "유전 알고리즘" --expand "genetic algorithm"
```

- 기본값 `--mode literal`은 기존처럼 한 줄에서 대소문자를 구분하지 않고 문자열을 찾습니다. 정확한 인용문이나 기호, 단어 안의 한 글자를 찾을 때 적합합니다.
- `--mode bm25`는 검색어의 일부라도 일치하는 본문을 관련도 순으로 보여 줍니다. 유니코드와 대소문자를 정규화한 뒤 한글은 두 음절씩 겹쳐 비교합니다. 예를 들어 ‘연구계획서’와 ‘연구 계획서’에 공통으로 들어가는 ‘연구’, ‘계획’, ‘획서’를 찾습니다. 영문과 숫자는 단어 단위로 비교합니다. 자동 번역은 하지 않으며 관련어와 번역어는 `--expand`로 여러 개 지정할 수 있습니다.
- v0.2.1부터 BM25 상위 32개 후보 중 모든 검색 토큰이 가까이 모인 구절에 가점을 줍니다. 순서는 상관없습니다. 예를 들어 ‘예산 승인’을 검색하면 두 단어가 서로 멀리 떨어진 구절보다 ‘승인 예산’처럼 붙어 있는 구절이 더 큰 가점을 받습니다. `--expand`로 추가한 토큰도 함께 고려합니다. 일부만 일치하면 기본 BM25 점수를 유지합니다.
- 결과에는 원본 경로, 쪽 또는 슬라이드 위치, 추출 방식, 본문 발췌와 Markdown 본문 줄 범위(`body_line`부터 `end_line`)가 들어갑니다. `score`는 같은 검색 결과 안에서 순서를 비교하는 값입니다. 정답 확률을 뜻하지 않습니다.
- 본문을 최대 900자씩 자르고 같은 구간 안에서는 앞뒤 100자를 겹칩니다. 페이지, 슬라이드, OCR, 전사 경계에서는 새 구간을 시작합니다. 한 파일에서 여러 결과가 나올 수 있습니다.
- `build`가 만드는 `SEARCH.sqlite3`에는 원문 일부와 단어 빈도가 담깁니다. 다른 결과물처럼 비공개로 보관하세요. 변동이 없으면 기존 색인을 재사용하고 원본이 바뀌면 다시 만듭니다. BM25 검색에서는 색인과 반환할 Markdown 파일의 해시를 검사합니다. 전체 검증은 `verify`로 실행합니다.
- v0.2.0 색인에도 새 순위 계산이 바로 적용됩니다. 기존 옵션으로 `build`를 한 번 더 실행하면 구간 길이 통계를 빠르게 읽는 SQLite 보조 색인도 생성됩니다. v0.1.3 코퍼스는 다시 빌드할 때까지 메모리에 임시 색인을 만듭니다.

### 비슷한 문서를 묶고 판본 찾기

```sh
python scripts/corpus.py search --out ../색인 --mode bm25 "예산 승인" --dedupe --limit 5
python scripts/corpus.py search --out ../색인 --mode bm25 "예산 승인" --edition v2
python scripts/corpus.py search --out ../색인 --mode bm25 "예산 승인" --edition "보고서/예산_v2_최종.pdf"
```

v0.2.0이나 v0.2.1의 디스크 색인에서 `--dedupe`를 쓰려면 기존 옵션으로 `build`를 한 번 더 실행하세요. 두 옵션은 BM25와 의미 검색에 함께 쓸 수 있습니다. 원본 파일은 변경하지 않습니다.

- `--dedupe`는 파일별 최고 점수 구간을 고른 뒤 본문이 비슷한 파일을 묶습니다. `--limit`은 대표 결과 수입니다. 대표는 검색 점수가 높은 파일입니다. 다른 판본은 `alternates`에 각자의 출처, 발췌, 위치, 대표와의 유사도(`similarity`)를 담습니다. 대표에서 빠진 구절은 다른 판본이나 일반 검색으로 확인하세요.
- 본문에서 연속된 다섯 단어의 조합을 최대 256개씩 표본으로 뽑아 자카드 유사도를 추정합니다. 길이 비율과 추정 유사도가 모두 0.8 이상인 문서를 묶습니다. 비교 가능한 조합이 40개 미만이면 공백을 정리한 검색 구간이 같아야 합니다. 비슷한 양식을 쓰는 별개 문서도 묶일 수 있습니다. 인용할 수치와 문구는 해당 판본에서 다시 확인하세요.
- `--edition`은 파일명에서 추출한 `edition_labels` 중 하나 또는 색인에 기록된 정확한 상대 경로로 좁힙니다. 예를 들어 `예산_v2_최종_250402.pdf`의 표기는 `v2`, `최종`, `2025-04-02`입니다. 두 자리 연도는 20xx로 해석합니다. 표기는 최신본이나 공식 발간 여부를 보증하지 않습니다. 바이트가 같은 복사본은 기존처럼 매니페스트의 `duplicate_of`가 가리키는 원본 경로로 검색하세요.

### 내 자료에서 검색 품질 비교하기

저장소 루트에서 `python tools/benchmark_search.py --details`를 실행하면 합성 문서 16개와 질의 20개로 두 방식을 비교합니다. 첫 결과가 정답 문서였던 횟수는 문자열 검색 6회, BM25 18회였습니다. 띄어쓰기와 어순을 바꾼 예시가 많으며 동의어나 번역이 필요한 두 질의는 둘 다 찾지 못했습니다. 이 수치는 해당 예제에만 적용됩니다.

실제 자료로 평가하려면 입력 및 출력 폴더 밖에 `{"query":"일정 확정","source":"회의/5월.pdf"}` 형식으로 한 줄에 한 건씩 정답 파일을 만드세요. `source`는 매니페스트의 상대 경로입니다. `python tools/benchmark_search.py --out ../색인 --cases ../정답.jsonl`로 실행하면 첫 번째와 상위 3개 결과에 정답이 포함된 횟수, 상위 5개에서 정답 순위의 역수 평균(없으면 0), 무결성 검사를 포함한 프로세스 내 검색 시간 중앙값이 나옵니다.

## 형식별 준비

텍스트, 소스 코드, HWPX, PPTX, PPTM과 압축 파일 목록에는 Python만 필요합니다. 텍스트는 UTF-8, BOM이 있는 UTF-16, CP949를 인식합니다. 아래 패키지 중 필요한 것만 설치해도 됩니다.

```sh
python -m pip install olefile pypdf pypandoc-binary Pillow
```

| 형식 | 필요한 도구와 한계 |
| --- | --- |
| HWP 5 | olefile로 본문 문단을 읽습니다. 보호 문서는 미리보기만 남을 수 있고 내장 개체는 처리하지 않습니다. |
| PDF | Poppler의 pdftotext 또는 pypdf로 쪽별 본문을 추출합니다. 스캔본 OCR에는 pdftoppm이 필요합니다. |
| DOCX, XLSX, HTML | Pandoc을 사용합니다. XLSX 입력을 지원하는 버전을 사용하세요. |
| 구형 DOC | 신뢰할 수 있는 파일에 한해 LibreOffice와 Pandoc을 설치하고 `--legacy-doc`을 지정합니다. |
| 이미지 | Tesseract와 언어 데이터를 설치합니다. Pillow가 있으면 투명 배경과 회전도 처리합니다. |
| SQLite | 기본 제외합니다. 닫힌 DB 사본에 `--include-sqlite`를 사용하면 스키마와 행 수만 기록합니다. |

Windows에서는 PATH에서 먼저 찾은 다음 Program Files의 기본 설치 경로에서 Tesseract와 LibreOffice를 찾습니다. LibreOffice 폴더에는 별도의 Python이 들어 있을 수 있으므로 해당 폴더 전체를 PATH에 추가할 필요가 없습니다.

```powershell
winget install --id tesseract-ocr.tesseract --exact --source winget
winget install --id TheDocumentFoundation.LibreOffice --exact --source winget
python scripts/corpus.py doctor
```

한영 OCR을 사용하려면 `languages`에 `kor`와 `eng`이 모두 있는지 확인합니다. 별도 언어 데이터 폴더는 `CORPUS_TESSDATA`로 지정합니다. 스캔 PDF는 PATH에서 `pdftoppm`을 찾을 수 있어야 하며, `pdftotext` 또는 `pypdf`도 필요합니다. 구형 DOC는 임시 프로필로 LibreOffice를 실행할 수 있는 환경에서 변환합니다. 실패 시 처리 기록의 종료 코드를 확인하세요.

## 제외 규칙과 개인정보

색인에는 원문, 파일명, 검토용 이미지가 남습니다. 숨김 파일, 링크, 일부 인증 정보 파일명과 DB 등은 기본으로 제외합니다. 보통 이름의 문서 본문이나 압축 파일 내부의 개인정보는 자동으로 가려지지 않습니다. 신뢰할 수 있는 자료만 사용하고 미리보기로 포함 범위를 확인하세요.

원본 폴더의 `.corpusignore`에 한 줄에 하나씩 제외 패턴을 적습니다. 대소문자는 구분하지 않습니다. 이름만 쓰면 모든 하위 폴더에 적용됩니다. 중간에 슬래시가 있으면 원본 기준 상대 경로 전체에 적용되며 별표는 폴더 경계를 넘을 수 있습니다.

```text
초안/
*연락처*
회의/비공개/*
```

`--exclude`는 여러 번 지정할 수 있고, 빌드 때 저장된 규칙에 새 규칙이 추가됩니다. 기존 명령행 규칙은 `--reset-excludes`로 초기화합니다. `--preview`는 규칙을 저장하지 않습니다.

## 검증과 갱신

같은 옵션으로 다시 빌드하면 모든 원본의 해시를 확인하고 조건이 같은 추출 결과를 재사용합니다. 삭제·이동·제외된 원본의 이전 결과도 정리합니다. 결과 폴더를 직접 수정하면 갱신이 중단됩니다. 수정본은 보존하고 새 폴더에 다시 구축하세요. 외부 변환기 업데이트 후에는 `--force`로 다시 추출할 수 있습니다.

- `INDEX.md`에서 원문별 Markdown을 열고 `MANIFEST.jsonl`에서 원본 경로와 처리 상태를 대조합니다.
- `verify`는 파일 목록과 해시가 일치하는지 검사합니다. 추출 정확도는 원문과 비교해야 합니다. 실패 및 미지원 파일이 있으면 빌드 종료 코드는 1입니다. 종료 코드가 0이어도 `COVERAGE.md`의 부분 추출과 검토 항목을 확인합니다.
- 한영 OCR은 `--ocr --langs kor+eng`로 실행합니다. 평균 신뢰도 60 미만이거나 결과가 비면 `review_queue.jsonl`에 기록합니다. 검토 폴더의 `.img`에는 이미지 원본 바이트 또는 PDF 쪽을 이미지로 변환한 결과가 들어 있습니다.
- 검토한 전사는 별도 폴더에 `<img_sha>.md`로 저장합니다. 작성 주체와 판독 불가 부분을 표시하고, 같은 OCR 옵션에 `--transcripts ../전사`를 추가해 다시 빌드합니다. 기존 OCR과 전사는 구분됩니다.
- 검색 결과의 `source`와 `location`을 확인해 인용합니다. 검토 대상 및 외부 라이브러리도 찾으려면 `--all`을 붙입니다. 대용량 자료의 표본과 압축 목록만으로 수치나 내용을 단정하지 마세요.

테스트는 `python -m unittest discover -s tests -v`로 실행합니다. 합성 자료로 구형 DOC 왕복 변환, 한영 이미지와 스캔 PDF의 OCR, 언어 데이터만 있는 폴더에서의 신뢰도 계산, 빈 이미지 검토 분류를 검사합니다. 필요한 프로그램이나 한글 글꼴이 없으면 관련 테스트를 건너뜁니다. 전사 가져오기에는 모의 OCR 결과를 사용합니다.

## 릴리스

[최신 릴리스](https://github.com/undcore/corpus-skill/releases/latest)에서 스킬 ZIP, Python 휠, 소스 배포본과 SHA-256 체크섬을 받을 수 있습니다.

브랜치에 코드를 푸시하거나 PR을 열면 Linux, Windows, macOS에서 자동으로 테스트합니다. Linux에서는 OCR과 구형 DOC 변환도 검사합니다. 배포할 때는 `pyproject.toml`의 버전을 올리고 CI가 통과한 커밋에 같은 버전의 `vX.Y.Z` 태그를 푸시합니다. 태그에서도 CI를 다시 실행하며 패키지와 압축을 푼 스킬을 검증한 후 GitHub Releases에 공개합니다. 공개 작업에만 저장소 쓰기 권한을 부여합니다.

## 라이선스

Copyright (c) 2026 undcore

이 프로젝트의 코드, 스킬 지침, 테스트, 문서에는 [MIT 라이선스](LICENSE)를 적용합니다. 상업적 이용, 수정, 재배포가 가능합니다. 사본이나 소프트웨어의 상당 부분을 배포할 때는 저작권 고지와 허가문을 함께 포함하세요.

외부 프로그램, 라이브러리, OCR 모델에는 각각의 라이선스가 적용됩니다. 이 라이선스는 사용자의 원본 문서나 생성된 코퍼스에 수록된 원문에 대한 권리를 부여하지 않습니다.
