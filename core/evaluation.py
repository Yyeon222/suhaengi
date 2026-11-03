"""4단계 평가: 추출 정확도 비교와 '마감순 단순 배치 vs 균형 배치' 시뮬레이션.

순수 파이썬 함수만 둔다. AI를 부르지 않는다. 실제 추출은 scripts/evaluate.py가 llm_client를 통해 하고,
여기서는 '정답 Handout'과 '추출된 Handout'을 받아 비교만 한다. 그래서 pytest로 검증할 수 있다.

정답으로 세는 기준 (CLAUDE.md 평가 규칙)
- 마감일, 총점, 항목별 배점은 정확히 같아야 정답. 둘 다 null이면 '없는 걸 없다고 맞춘 것'이라 정답으로 센다.
- 채점 항목은 누락률을 따로 센다. 이름이 조금 달라도 같은 항목일 수 있어서, 포함 관계로 짝지은 건 '애매'로 따로 보여준다.
"""
import random
import string
from dataclasses import dataclass, field
from datetime import date, timedelta
from typing import Optional

from core.handout_form import rubric_points_warning
from core.scheduler import _check_weekday_minutes, daily_load
from core.schemas import Handout, PrepTask, RubricItem, Schedule, ScheduledTask, UnscheduledTask

# 그날 가용 시간의 80% 이상을 쓰면 '몰리는 날'로 센다. (사용자와 정한 값, 2026-11-03)
CROWDED_THRESHOLD = 0.8

# 한국어 안내문에 자주 나오는 기호도 함께 지운다. string.punctuation에는 ASCII 기호만 있다.
_PUNCTUATION = set(string.punctuation) | set("·ㆍ•‧「」『』【】〈〉《》（）［］～、。")


# ---------------------------------------------------------------- 추출 정확도


def normalize_name(name: str) -> str:
    """공백과 문장부호를 지우고 소문자로 만든다. '내용의 타당성(10점)'과 '내용의 타당성 (10점)'을 같게 보려고."""
    return "".join(ch for ch in name.lower() if not ch.isspace() and ch not in _PUNCTUATION)


def match_rubric(
    label_items: list[RubricItem], pred_items: list[RubricItem]
) -> list[tuple[RubricItem, Optional[RubricItem], str]]:
    """정답 항목마다 추출 항목 하나를 짝짓는다. 결과 종류는 "exact" / "partial" / "missing".

    추출 항목 하나는 한 번만 쓴다. 안 그러면 '자료'처럼 짧은 이름 하나가 여러 정답 항목에 붙어
    누락이 가려진다. 정확 일치를 먼저 다 짝지은 뒤에 포함 관계를 본다. 포함 관계가 정확 일치를 뺏지 않게 하려고.
    """
    used: set[int] = set()
    matched: dict[int, tuple[int, str]] = {}  # 정답 위치 → (추출 위치, 종류)
    pred_names = [normalize_name(p.criterion) for p in pred_items]

    for li, label in enumerate(label_items):
        name = normalize_name(label.criterion)
        for pi, pname in enumerate(pred_names):
            if pi not in used and pname == name:
                matched[li] = (pi, "exact")
                used.add(pi)
                break

    for li, label in enumerate(label_items):
        if li in matched:
            continue
        name = normalize_name(label.criterion)
        for pi, pname in enumerate(pred_names):
            # 빈 이름은 모든 문자열에 '포함'되므로 짝짓지 않는다.
            if pi not in used and name and pname and (name in pname or pname in name):
                matched[li] = (pi, "partial")
                used.add(pi)
                break

    result = []
    for li, label in enumerate(label_items):
        if li in matched:
            pi, kind = matched[li]
            result.append((label, pred_items[pi], kind))
        else:
            result.append((label, None, "missing"))
    return result


@dataclass
class HandoutResult:
    """안내문 한 장의 비교 결과. 틀린 사례 목록을 만들 수 있게 정답값과 추출값을 함께 남긴다."""

    name: str
    due_ok: bool
    label_due: Optional[str]
    pred_due: Optional[str]
    total_ok: bool
    label_total: Optional[float]
    pred_total: Optional[float]
    rubric_total: int  # 정답 채점 항목 수 (누락률의 분모)
    missing: list[str]
    partial: list[tuple[str, str]]  # (정답 이름, 추출 이름): 사람이 같은 항목이 맞는지 확인할 것
    points_checked: int  # 짝지어진 항목 수 (항목 배점 정확도의 분모)
    points_wrong: list[tuple[str, Optional[float], Optional[float]]] = field(default_factory=list)


def compare_handout(name: str, label: Handout, pred: Handout) -> HandoutResult:
    pairs = match_rubric(label.rubric, pred.rubric)
    matched = [(lab, pr, kind) for lab, pr, kind in pairs if pr is not None]
    return HandoutResult(
        name=name,
        due_ok=label.due_date == pred.due_date,
        label_due=label.due_date,
        pred_due=pred.due_date,
        total_ok=label.total_points == pred.total_points,
        label_total=label.total_points,
        pred_total=pred.total_points,
        rubric_total=len(label.rubric),
        missing=[lab.criterion for lab, _, kind in pairs if kind == "missing"],
        partial=[(lab.criterion, pr.criterion) for lab, pr, kind in matched if kind == "partial"],
        points_checked=len(matched),
        points_wrong=[(lab.criterion, lab.points, pr.points) for lab, pr, _ in matched if lab.points != pr.points],
    )


def _rate(numerator: int, denominator: int) -> Optional[float]:
    # 분모가 0이면 비율을 낼 수 없다. 0%로 적으면 '다 틀렸다'로 오해되니 None으로 둔다.
    return numerator / denominator if denominator else None


def summarize(results: list[HandoutResult]) -> dict:
    """정확도 숫자와 틀린 사례 목록을 함께 돌려준다. 숫자만 남기면 왜 틀렸는지 분석할 수 없어서."""
    n = len(results)
    points_checked = sum(r.points_checked for r in results)
    points_wrong = sum(len(r.points_wrong) for r in results)
    rubric_total = sum(r.rubric_total for r in results)
    missing = sum(len(r.missing) for r in results)

    mistakes: dict[str, list[str]] = {}
    for r in results:
        lines = []
        if not r.due_ok:
            lines.append(f"마감일: 정답 {r.label_due} / 추출 {r.pred_due}")
        if not r.total_ok:
            lines.append(f"총점: 정답 {r.label_total} / 추출 {r.pred_total}")
        for criterion, lab, pr in r.points_wrong:
            lines.append(f"항목 배점 [{criterion}]: 정답 {lab} / 추출 {pr}")
        for criterion in r.missing:
            lines.append(f"누락 항목: {criterion}")
        for lab, pr in r.partial:
            lines.append(f"애매한 짝(직접 확인): 정답 '{lab}' ↔ 추출 '{pr}'")
        if lines:
            mistakes[r.name] = lines

    return {
        "count": n,
        "due_accuracy": _rate(sum(r.due_ok for r in results), n),
        "total_accuracy": _rate(sum(r.total_ok for r in results), n),
        "item_points_accuracy": _rate(points_checked - points_wrong, points_checked),
        "missing_rate": _rate(missing, rubric_total),
        "mistakes": mistakes,
    }


# ---------------------------------------------------------------- 정답 라벨 점검


def label_errors(label: Handout) -> list[str]:
    """정답 라벨에서 '이대로 두면 정확도 숫자가 틀어지는' 문제를 찾는다.

    스키마(Handout)는 AI 응답 형식이라 날짜 형식 같은 제약이 없다. 그래서 형식은 통과해도
    비교에서 엉뚱하게 '오답'으로 세지는 라벨이 생길 수 있다. 그런 것만 골라 낸다.
    """
    errors = []

    if label.due_date is not None:
        # fromisoformat만 쓰면 Python 3.11부터 '20261120' 같은 다른 ISO 형식도 통과한다.
        # 비교는 글자 그대로 하므로, 다시 문자열로 바꿨을 때 똑같은지까지 본다.
        try:
            ok = date.fromisoformat(label.due_date).isoformat() == label.due_date
        except ValueError:
            ok = False
        if not ok:
            errors.append(f"마감일 '{label.due_date}': YYYY-MM-DD 형식이 아닙니다. (예: 2026-11-05)")

    seen: dict[str, str] = {}
    for index, item in enumerate(label.rubric, start=1):
        name = normalize_name(item.criterion)
        if not name:
            errors.append(f"채점 기준 {index}번: 평가 요소 이름이 비어 있습니다.")
            continue
        # 정규화한 이름이 같은 항목이 둘이면 어느 쪽과 짝지을지 정할 수 없어 누락률이 틀어진다.
        if name in seen:
            errors.append(f"채점 기준 {index}번 '{item.criterion}': '{seen[name]}'과 이름이 같습니다.")
        else:
            seen[name] = item.criterion
        if item.points is not None and item.points < 0:
            errors.append(f"채점 기준 {index}번 '{item.criterion}' 배점: 0 이상이어야 합니다.")

    if label.total_points is not None and label.total_points < 0:
        errors.append("총점: 0 이상이어야 합니다.")
    return errors


def label_warnings(label: Handout) -> list[str]:
    """틀렸다고 단정할 수는 없지만 안내문을 다시 볼 만한 점. 계산은 그대로 한다."""
    warnings = []
    # 확인 화면과 같은 기준을 쓰려고 handout_form의 함수를 그대로 쓴다.
    points_warning = rubric_points_warning(label)
    if points_warning:
        warnings.append(points_warning)
    if not label.rubric:
        warnings.append("채점 기준이 비어 있습니다. 이 샘플은 누락률 계산에 들어가지 않습니다.")
    return warnings


# ---------------------------------------------------------------- 마감순 단순 배치 (비교 기준)


def schedule_by_deadline(
    assignments: list[tuple[Handout, list[PrepTask]]],
    start: date,
    weekday_minutes: list[int],
) -> Schedule:
    """비교용 단순 배치: 마감순·order순으로, 시간이 남는 '가장 이른 날'에 놓는다.

    core/scheduler.py의 schedule_tasks와 '날을 고르는 방식'만 다르다. 마감 전날까지만, 순서 유지,
    가용 시간 초과 금지, 못 놓으면 이유와 함께 unscheduled라는 나머지 규칙은 똑같이 맞췄다.
    그래야 두 결과의 차이를 '부담이 낮은 날 고르기' 하나의 효과로 설명할 수 있다.
    스케줄러 파일은 앱이 쓰는 코드라서 실험용 방식을 섞지 않고 여기에 따로 둔다.
    """
    _check_weekday_minutes(weekday_minutes)

    used: dict[date, int] = {}
    items: list[ScheduledTask] = []
    unscheduled: list[UnscheduledTask] = []

    def sort_key(i: int) -> tuple:
        due = assignments[i][0].due_date
        return (due is None, due or "", i)

    for index in sorted(range(len(assignments)), key=sort_key):
        handout, tasks = assignments[index]

        def skip(task: PrepTask, reason: str) -> None:
            unscheduled.append(
                UnscheduledTask(handout_index=index, handout_title=handout.title, task=task, reason=reason)
            )

        ordered = sorted(tasks, key=lambda t: t.order)
        if handout.due_date is None:
            for task in ordered:
                skip(task, "마감일이 없어 배치할 수 없습니다.")
            continue

        last_day = date.fromisoformat(handout.due_date) - timedelta(days=1)
        day = start
        blocked = False
        for task in ordered:
            if blocked:
                skip(task, "앞 순서의 작업을 배치하지 못해 이 작업도 배치하지 않았습니다.")
                continue
            # 앞 작업을 놓은 날부터 하루씩 넘기며 처음으로 들어가는 날을 찾는다.
            while day <= last_day and used.get(day, 0) + task.est_minutes > weekday_minutes[day.weekday()]:
                day += timedelta(days=1)
            if day > last_day:
                skip(task, f"마감 전날({last_day.isoformat()})까지 {task.est_minutes}분을 넣을 빈 시간이 없습니다.")
                blocked = True
                continue
            used[day] = used.get(day, 0) + task.est_minutes
            items.append(ScheduledTask(day=day, handout_index=index, handout_title=handout.title, task=task))

    items = sorted(items, key=lambda it: it.day)
    return Schedule(items=items, unscheduled=unscheduled)


def schedule_metrics(schedule: Schedule, weekday_minutes: list[int], threshold: float = CROWDED_THRESHOLD) -> dict:
    """일정 균형 지표. 하루 최대 부담, 몰리는 날 수, 배치하지 못한 작업 수."""
    loads = daily_load(schedule, weekday_minutes)
    return {
        "max_load": max(loads.values(), default=0.0),
        "crowded_days": sum(1 for load in loads.values() if load >= threshold),
        "unscheduled": len(schedule.unscheduled),
    }


# ---------------------------------------------------------------- 가상 시나리오


@dataclass
class Scenario:
    start: date
    weekday_minutes: list[int]
    assignments: list[tuple[Handout, list[PrepTask]]]


def _blank_handout(title: str, due: date) -> Handout:
    # 스케줄러는 제목과 마감일만 본다. 나머지는 스키마를 채우려는 빈 값이다.
    return Handout(
        subject="가상",
        title=title,
        due_date=due.isoformat(),
        due_date_evidence=None,
        total_points=None,
        weight_percent=None,
        submission_format=None,
        rubric=[],
        notes=[],
        uncertain_fields=[],
    )


# 시작일을 고정해야 요일 배치가 매번 같다. 2026-11-02는 월요일이다.
SCENARIO_START = date(2026, 11, 2)


def make_scenarios(seed: int, count: int) -> list[Scenario]:
    """수행평가가 몰린 상황을 무작위로 만든다. random.Random(seed)를 따로 써서 같은 seed면 항상 같은 결과가 나온다.

    범위(수행평가 2~4개, 마감 5~14일 뒤, 작업 2~5개 × 20~90분, 평일 60~120분, 주말 120~240분)는
    고등학생 한 명이 한 시기에 겪을 만한 정도로 잡은 가정이다. 실제 자료로 정한 값은 아니다.
    """
    rng = random.Random(seed)
    scenarios = []
    for _ in range(count):
        weekday = rng.choice([60, 90, 120])
        weekend = rng.choice([120, 180, 240])
        minutes = [weekday] * 5 + [weekend] * 2
        assignments = []
        for h in range(rng.randint(2, 4)):
            due = SCENARIO_START + timedelta(days=rng.randint(5, 14))
            tasks = [
                PrepTask(title=f"작업{n}", rubric_criterion="기준", est_minutes=rng.randrange(20, 91, 10), order=n)
                for n in range(1, rng.randint(2, 5) + 1)
            ]
            assignments.append((_blank_handout(f"수행평가{h + 1}", due), tasks))
        scenarios.append(Scenario(start=SCENARIO_START, weekday_minutes=minutes, assignments=assignments))
    return scenarios
