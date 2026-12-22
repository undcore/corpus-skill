"""Reproduce a small lexical retrieval comparison or score a local JSONL answer key."""

import argparse
import io
import json
import statistics
import sys
import tempfile
import time
from contextlib import redirect_stdout
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import corpus

# Each query has one expected source. Some have deliberately sparse lexical overlap.
DOCUMENTS = {
    "a": "회의 일정은 검토 중이다. 예산 계획은 다음 분기에 다룬다.",
    "b": "신입 교육 시간표와 강의실 위치를 공지했다.",
    "c": "여름 세미나 일정이 최종 확정됐다. 장소는 서울이다.",
    "d": "연구계획서 제출 기한은 금요일이다.",
    "e": "발표 자료를 검토했다.\n최종 승인자는 편집위원이다.",
    "f": "배송비 환불 규정은 별도다. 교환 신청은 매장에서 받는다.",
    "g": "작년 실험은 유전알고리즘으로 경로를 최적화했다.",
    "h": "Database backup recovery guide. Restore the snapshot.",
    "i": "Quarterly budget review. The finance team approved the budget.",
    "j": "BM25 검색 성능 평가에 재현율을 사용했다.",
    "k": "회의록을 정리했다. 소프트웨어 배포는 수요일로 결정했다.",
    "l": "The calibration procedure uses sensor KX17.",
    "m": "Genetic algorithm crossover and mutation rates.",
    "n": "현장 안전 교육 이수증은 인사팀에 낸다.",
    "o": "The annual budget is still a draft.",
    "p": "The support desk will replace a damaged parcel.",
}
CASES = [
    ("배송비 환불", "f"),
    ("서울", "c"),
    ("KX17", "l"),
    ("quarterly budget", "i"),
    ("안전 교육", "n"),
    ("snapshot", "h"),
    ("연구 계획서", "d"),
    ("유전 알고리즘", "g"),
    ("신입교육", "b"),
    ("세미나 일정을 확정", "c"),
    ("배포 결정", "k"),
    ("발표 자료 승인", "e"),
    ("BM25 평가", "j"),
    ("review budget", "i"),
    ("recovery backup", "h"),
    ("sensor calibration", "l"),
    ("배포일 수요일", "k"),
    ("crossover rates", "m"),
    ("broken shipment", "p"),
    ("재무 분기 승인", "i"),
]


def run(*args):
    stream = io.StringIO()
    with redirect_stdout(stream):
        if corpus.main(list(args)):
            raise RuntimeError("Corpus command failed")
    return [json.loads(line) for line in stream.getvalue().splitlines()]


def compare(out, cases, details):
    result = {"queries": len(cases)}
    for mode in ("literal", "bm25"):
        ranks, times = [], []
        for query, target in cases:
            start = time.perf_counter()
            hits = run("search", "--out", str(out), "--mode", mode, "--limit", "5", query)
            times.append(1000 * (time.perf_counter() - start))
            ranks.append(next((i for i, h in enumerate(hits, 1) if h["source"] == target), 0))
        stats = {
            "hit_at_1": ranks.count(1),
            "hit_at_3": sum(0 < rank <= 3 for rank in ranks),
            "mrr_at_5": round(statistics.mean(1 / rank if rank else 0 for rank in ranks), 4),
            "median_ms": round(statistics.median(times), 2),
        }
        if details:
            stats["ranks"] = ranks
        result[mode] = stats
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, help="Existing corpus to evaluate without changing it")
    parser.add_argument("--cases", type=Path, help="JSON Lines with query and source fields")
    parser.add_argument("--extra", type=int, default=0, help="Synthetic background files")
    parser.add_argument("--details", action="store_true", help="Include ranks (zero for a miss)")
    args = parser.parse_args()
    if bool(args.out) != bool(args.cases) or args.extra < 0 or (args.out and args.extra):
        parser.error("Use --out and --cases together or --extra N for the synthetic corpus")
    if args.out:
        labels = [
            json.loads(line)
            for line in args.cases.read_text(encoding="utf-8-sig").splitlines()
            if line.strip()
        ]
        cases = [(item["query"], item["source"]) for item in labels]
        _, rows = corpus.load(args.out.resolve())
        if not cases or any(source not in rows for _, source in cases):
            parser.error("Supply at least one query and use valid manifest source paths")
        result = compare(args.out, cases, args.details)
        result.update(files=len(rows), dataset="local")
    else:
        with tempfile.TemporaryDirectory() as temp:
            src, out = Path(temp) / "in", Path(temp) / "out"
            src.mkdir()
            for key, body in DOCUMENTS.items():
                (src / f"{key}.txt").write_text(body, encoding="utf-8")
            for i in range(args.extra):
                (src / f"archive-{i}.txt").write_text(
                    f"보관 기록 {i} / inventory {i} / 정기 점검 보고서", encoding="utf-8"
                )
            summary = run("build", "--src", str(src), "--out", str(out))[0]
            cases = [(q, key + ".txt") for q, key in CASES]
            result = compare(out, cases, args.details)
            result.update(files=summary["files"], dataset="synthetic")
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
