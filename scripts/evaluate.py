"""4단계 평가 스크립트. (앱과 테스트에서는 쓰지 않는다)

accuracy: data/samples/X.pdf를 추출해 data/labels/X.json(정답, Handout 형식)과 비교한다.
          실제 AI를 부르지만 같은 PDF는 캐시(.cache/)를 쓰므로, 다시 돌려도 무료 한도를 또 쓰지 않는다.
          출력에는 안내문 본문을 넣지 않고 필드 이름과 정답값/추출값만 보여준다.
simulate: 가상 시나리오에서 마감순 단순 배치와 균형 배치(스케줄러 v1)를 비교한다. AI를 부르지 않는다.
check:    data/labels/의 정답 JSON 형식만 점검한다. AI를 부르지 않는다. accuracy 전에 돌린다.

실행 (프로젝트 폴더에서):
    python -m scripts.evaluate check
    python -m scripts.evaluate accuracy
    python -m scripts.evaluate simulate
    python -m scripts.evaluate simulate --seed 1 --count 300
"""
import argparse
from pathlib import Path
from typing import Optional

from pydantic import ValidationError

from core.evaluation import (
    CROWDED_THRESHOLD,
    HandoutResult,
    compare_handout,
    label_errors,
    label_warnings,
    make_scenarios,
    schedule_by_deadline,
    schedule_metrics,
    summarize,
)
from core.handout_form import format_validation_error
# AI SDK는 여기서 import하지 않는다. AI 호출은 core/llm_client.py 한 곳에만 두는 규칙 때문이다.
from core.llm_client import extract_handout
from core.scheduler import schedule_tasks
from core.schemas import Handout

SAMPLES_DIR = Path("data/samples")
LABELS_DIR = Path("data/labels")
# 'utf-8-sig'는 메모장이 'UTF-8 (BOM)'으로 저장할 때 맨 앞에 붙는 표시를 떼고 읽는다.
# 그냥 'utf-8'로 읽으면 그 표시 때문에 JSON 문법 오류가 난다.
LABEL_ENCODING = "utf-8-sig"


def _percent(value: Optional[float]) -> str:
    return "-" if value is None else f"{value * 100:.1f}%"


def run_accuracy() -> None:
    labels = {p.stem: p for p in sorted(LABELS_DIR.glob("*.json"))}
    pdfs = {p.stem: p for p in sorted(SAMPLES_DIR.glob("*.pdf"))}

    for stem in sorted(pdfs.keys() - labels.keys()):
        print(f"[경고] 정답 없음, 건너뜀: {stem}.pdf")
    for stem in sorted(labels.keys() - pdfs.keys()):
        print(f"[경고] PDF 없음, 건너뜀: {stem}.json")

    results: list[HandoutResult] = []
    failed: list[str] = []
    for stem in sorted(labels.keys() & pdfs.keys()):
        try:
            label = Handout.model_validate_json(labels[stem].read_text(encoding=LABEL_ENCODING))
        except ValidationError as error:
            print(f"[오류] 정답 JSON 형식이 Handout과 다름: {stem}.json ({error.error_count()}개 문제)")
            failed.append(stem)
            continue
        # 정답이 잘못돼 있으면 AI가 맞혀도 오답으로 세진다. 그런 샘플은 AI를 부르기 전에 뺀다. (한도도 아낀다)
        if label_errors(label):
            print(f"[오류] 정답 라벨에 문제가 있음: {stem}.json (python -m scripts.evaluate check 로 확인)")
            failed.append(stem)
            continue
        try:
            pred = extract_handout(pdfs[stem].read_bytes())
        except Exception as error:  # 한 장이 실패해도 나머지는 계속 측정한다.
            # 오류 메시지에 키가 섞일 가능성을 피하려고 종류 이름만 찍는다.
            print(f"[오류] 추출 실패: {stem}.pdf ({type(error).__name__})")
            failed.append(stem)
            continue
        results.append(compare_handout(stem, label, pred))

    if not results:
        print("비교할 샘플이 없습니다. data/samples/X.pdf와 data/labels/X.json을 같은 이름으로 넣어 주세요.")
        return

    summary = summarize(results)
    print()
    print(f"비교한 샘플: {summary['count']}개  (실패·건너뜀 {len(failed)}개는 정확도 계산에서 빠짐)")
    print(f"마감일 정확도      {_percent(summary['due_accuracy'])}   (목표 95% 이상)")
    print(f"총점 정확도        {_percent(summary['total_accuracy'])}   (목표 90% 이상)")
    print(f"항목별 배점 정확도 {_percent(summary['item_points_accuracy'])}   (짝지어진 항목 기준)")
    print(f"채점 항목 누락률   {_percent(summary['missing_rate'])}   (목표 10% 이하)")

    if summary["mistakes"]:
        print("\n틀린 사례")
        for name, lines in summary["mistakes"].items():
            print(f"- {name}")
            for line in lines:
                print(f"    {line}")
    if failed:
        print("\n실패·건너뜀: " + ", ".join(failed))


def run_check() -> None:
    labels = sorted(LABELS_DIR.glob("*.json"))
    if not labels:
        print("점검할 정답이 없습니다. data/labels/X.json을 넣어 주세요. (작성법: docs/LABELING.md)")
        return
    pdf_stems = {p.stem for p in SAMPLES_DIR.glob("*.pdf")}

    bad = 0
    for path in labels:
        try:
            label = Handout.model_validate_json(path.read_text(encoding=LABEL_ENCODING))
        except ValidationError as error:
            errors = format_validation_error(error)
            warnings = []
        else:
            errors = label_errors(label)
            warnings = label_warnings(label)
        if path.stem not in pdf_stems:
            warnings.append(f"짝이 되는 data/samples/{path.stem}.pdf가 없어 accuracy에서 건너뜁니다.")

        bad += bool(errors)
        print(f"{'[오류]' if errors else '[확인]' if warnings else '[통과]'} {path.name}")
        for line in errors:
            print(f"    오류: {line}")
        for line in warnings:
            print(f"    확인: {line}")

    print(f"\n정답 {len(labels)}개 중 오류 {bad}개. 오류가 있는 라벨은 고친 뒤 accuracy를 돌려 주세요.")


def run_simulate(seed: int, count: int) -> None:
    scenarios = make_scenarios(seed, count)
    rows = {"마감순 단순 배치": [], "균형 배치(v1)": []}
    for sc in scenarios:
        rows["마감순 단순 배치"].append(
            schedule_metrics(schedule_by_deadline(sc.assignments, sc.start, sc.weekday_minutes), sc.weekday_minutes)
        )
        rows["균형 배치(v1)"].append(
            schedule_metrics(schedule_tasks(sc.assignments, sc.start, sc.weekday_minutes), sc.weekday_minutes)
        )

    print(f"시나리오 {count}개 (seed={seed}), 몰리는 날 = 부담 {CROWDED_THRESHOLD} 이상\n")
    print(f"{'방식':<14}{'평균 최대 부담':>14}{'평균 몰리는 날':>14}{'배치 실패 합':>12}")
    for name, metrics in rows.items():
        avg_max = sum(m["max_load"] for m in metrics) / count
        avg_crowded = sum(m["crowded_days"] for m in metrics) / count
        total_failed = sum(m["unscheduled"] for m in metrics)
        print(f"{name:<14}{avg_max:>14.2f}{avg_crowded:>14.2f}{total_failed:>12}")

    # 평균만 보면 한두 시나리오의 큰 차이에 끌려갈 수 있어서, 시나리오별 승패도 센다.
    base, balanced = rows["마감순 단순 배치"], rows["균형 배치(v1)"]
    for key, label in [("max_load", "최대 부담"), ("crowded_days", "몰리는 날 수")]:
        win = sum(b[key] < a[key] for a, b in zip(base, balanced))
        lose = sum(b[key] > a[key] for a, b in zip(base, balanced))
        print(f"\n{label}: 균형 배치가 더 낮음 {win} / 더 높음 {lose} / 같음 {count - win - lose}")
    # 배치한 작업 수가 다르면 부담 비교가 공정하지 않다. 그런 시나리오 수를 따로 알린다.
    differ = sum(a["unscheduled"] != b["unscheduled"] for a, b in zip(base, balanced))
    print(f"\n배치 실패 수가 서로 다른 시나리오: {differ}개 (이 경우 부담 비교는 주의해서 해석)")


def main() -> None:
    parser = argparse.ArgumentParser(description="수행이 4단계 평가")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="정답 JSON 형식 점검 (AI 호출 없음)")
    sub.add_parser("accuracy", help="추출 정확도 측정 (실제 AI 호출, 캐시 사용)")
    sim = sub.add_parser("simulate", help="마감순 vs 균형 배치 시뮬레이션 (AI 호출 없음)")
    sim.add_argument("--seed", type=int, default=0, help="시나리오 난수 seed (기본 0)")
    sim.add_argument("--count", type=int, default=100, help="시나리오 개수 (기본 100)")
    args = parser.parse_args()

    if args.command == "check":
        run_check()
    elif args.command == "accuracy":
        run_accuracy()
    else:
        if args.count < 1:
            parser.error("--count는 1 이상이어야 합니다.")
        run_simulate(args.seed, args.count)


if __name__ == "__main__":
    main()
