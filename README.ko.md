# Corpus CLI

로컬 문서를 색인해 정확한 문구를 찾고, 토큰 한도 안에서 관련 구절을 출처와 함께 뽑습니다. Python 3.10 이상이 필요합니다.

저장소 폴더에서 실행하세요.

```sh
python -m pip install .
corpus add ./docs
corpus search "찾을 문구"
corpus context "질문" --budget 1000
```

원본 파일을 바꾼 뒤에는 `corpus add ./docs`를 다시 실행하세요. 색인에 문서 본문이 들어가므로 비공개로 보관하세요.

[English](README.md) · [에이전트 스킬](SKILL.md) · [릴리스](https://github.com/undcore/corpus-skill/releases) · [MIT](LICENSE)
