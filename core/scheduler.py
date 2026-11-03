"""스케줄러 v1: 확정된 준비 작업을 날짜에 배치한다.

순수 파이썬 함수만 둔다. AI를 부르지 않고, '오늘'도 인자로 받는다(date.today()를 안에서 부르지 않음).
그래야 같은 입력이면 언제 실행해도 같은 결과가 나오고, pytest로 검증할 수 있다.

규칙
- 하루 부담 = 그날 배정된 작업 시간 합 ÷ 그날 가용 시간(요일별 사용자 입력).
- 마감이 가까운 작업부터, 배치했을 때 부담이 가장 낮아지는 날에 놓는다. 동률이면 이른 날.
- 단, 뒤 작업들이 들어갈 자리를 남기도록 '마지막 가능일'(역산) 이후로는 놓지 않는다.
  남은 작업을 다 넣을 방법이 아예 없으면, 최대한 많이 넣으려고 들어가는 가장 이른 날에 놓는다.
- 마감일 당일과 그 이후에는 놓지 않는다. (당일은 제출하느라 시간이 없을 수 있어서 전날까지만)
- 작업은 쪼개지 않는다. 작업 하나 = 하루 한 칸.
- 같은 수행평가 안에서는 order 순서를 지킨다. 뒤 작업은 앞 작업과 같은 날이거나 그 이후.
- 가용 시간을 넘겨서 놓지 않는다. 놓을 곳이 없으면 unscheduled에 이유와 함께 담는다.
"""
from datetime import date, timedelta
from fractions import Fraction
from typing import Optional

from core.schemas import Handout, PrepTask, Schedule, ScheduledTask, UnscheduledTask

# date.weekday()와 같은 순서(월=0). 요일별 가용 시간 입력과 화면 표시에 쓴다.
WEEKDAY_NAMES = ["월", "화", "수", "목", "금", "토", "일"]


def _check_weekday_minutes(weekday_minutes: list[int]) -> None:
    # date.weekday()가 월=0 ... 일=6이라 같은 순서로 7개를 받는다.
    if len(weekday_minutes) != 7:
        raise ValueError("요일별 가용 시간은 월~일 7개가 필요합니다.")
    if any(m < 0 for m in weekday_minutes):
        raise ValueError("가용 시간은 0분 이상이어야 합니다.")


def _days(start: date, last: date) -> list[date]:
    return [start + timedelta(days=n) for n in range((last - start).days + 1)]


def _latest_days(
    tasks: list[PrepTask],
    earliest: date,
    last_day: date,
    used: dict[date, int],
    weekday_minutes: list[int],
) -> Optional[list[date]]:
    """남은 작업들을 마감 전날부터 거꾸로, 최대한 늦은 날에 채워 본다. (역산)

    돌려주는 목록의 k번째 날 = k번째 작업의 '마지막 가능일'. 그보다 늦게 놓으면 뒤 작업이 들어갈 자리가 모자란다.
    거꾸로 채워도 다 안 들어가면 어떻게 놓아도 다 넣을 수 없다는 뜻이라 None을 돌려준다.

    균형 배치만 쓰면 1번 작업이 부담이 낮은 마감 직전 주말로 가고, 순서 규칙 때문에 뒤 작업이
    그 뒤 며칠에 몰려 실패했다. (2026-11-03 simulate: 배치 실패가 단순 배치의 2배) 그래서 넣었다.
    """
    trial = dict(used)  # 시험 삼아 채워 보는 것이라 실제 배정(used)은 건드리지 않는다.
    days: list[date] = []
    day = last_day
    for task in reversed(tasks):
        # 순서 규칙을 거꾸로 적용: 앞 작업은 뒤 작업과 같은 날이거나 그 전이어야 하므로 day를 늘리지 않는다.
        while day >= earliest:
            cap = weekday_minutes[day.weekday()]
            if cap != 0 and trial.get(day, 0) + task.est_minutes <= cap:
                break
            day -= timedelta(days=1)
        if day < earliest:
            return None
        trial[day] = trial.get(day, 0) + task.est_minutes
        days.append(day)
    return list(reversed(days))


def schedule_tasks(
    assignments: list[tuple[Handout, list[PrepTask]]],
    start: date,
    weekday_minutes: list[int],
) -> Schedule:
    """(확정된 안내문, 확정된 작업 목록) 쌍들을 받아 날짜별로 배치한다.

    start: 배치를 시작할 날(보통 오늘). 이 날도 배치 대상이다.
    weekday_minutes: 월~일 순서의 하루 가용 시간(분).
    """
    _check_weekday_minutes(weekday_minutes)

    used: dict[date, int] = {}  # 날짜별로 이미 배정된 분
    items: list[ScheduledTask] = []
    unscheduled: list[UnscheduledTask] = []

    def capacity(day: date) -> int:
        return weekday_minutes[day.weekday()]

    # 마감이 가까운 수행평가부터 처리한다. 마감이 없으면 배치할 수 없으니 맨 뒤로 보낸다.
    # 마감이 같으면 입력 순서(index)로 정해서 결과가 흔들리지 않게 한다.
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
        earliest = start  # 순서를 지키기 위해, 앞 작업을 놓은 날부터만 찾는다.
        blocked = False  # 앞 작업을 못 놓았으면 뒤 작업도 순서를 보장할 수 없다.

        for k, task in enumerate(ordered):
            if blocked:
                skip(task, "앞 순서의 작업을 배치하지 못해 이 작업도 배치하지 않았습니다.")
                continue
            if last_day < earliest:
                skip(task, "마감 전날까지 남은 날이 없습니다.")
                blocked = True
                continue

            latest = _latest_days(ordered[k:], earliest, last_day, used, weekday_minutes)
            # 이 작업을 '마지막 가능일' 이전에 놓으면, 뒤 작업들은 역산할 때 채운 자리(그날 이후)에 그대로 들어간다.
            # 그래서 다 넣을 수 있었던 작업을 균형 배치 때문에 놓치는 일이 없다.
            limit = latest[0] if latest is not None else last_day

            best: Optional[date] = None
            best_load: Optional[Fraction] = None
            for day in _days(earliest, limit):
                cap = capacity(day)
                after = used.get(day, 0) + task.est_minutes
                if cap == 0 or after > cap:
                    continue
                # '놓은 뒤의 부담'으로 비교한다. 놓기 전 부담으로 비교하면 빈 평일(60분)과
                # 빈 주말(180분)이 둘 다 0이라 평일이 먼저 꽉 차 버린다.
                # Fraction을 쓰는 이유: 소수 계산 오차로 동률 판정이 흔들리지 않게 하려고.
                if latest is None:
                    # 어떻게 해도 다 못 넣는 경우다. 부담을 고르게 하기보다 최대한 많이 넣는 게 낫다.
                    # 들어가는 가장 이른 날에 놓아야 뒤 작업이 쓸 날이 가장 많이 남는다.
                    best = day
                    break
                load = Fraction(after, cap)
                if best_load is None or load < best_load:  # 동률이면 먼저 본(이른) 날이 남는다.
                    best, best_load = day, load

            if best is None:
                skip(task, f"마감 전날({last_day.isoformat()})까지 {task.est_minutes}분을 넣을 빈 시간이 없습니다.")
                blocked = True
                continue

            used[best] = used.get(best, 0) + task.est_minutes
            items.append(ScheduledTask(day=best, handout_index=index, handout_title=handout.title, task=task))
            earliest = best

    # 화면에서 날짜순으로 바로 쓸 수 있게 정렬한다. 같은 날 안에서는 배치한 순서를 유지한다(sorted는 안정 정렬).
    items = sorted(items, key=lambda it: it.day)
    return Schedule(items=items, unscheduled=unscheduled)


def daily_load(schedule: Schedule, weekday_minutes: list[int]) -> dict[date, float]:
    """날짜별 부담(0~1)을 돌려준다. 작업이 있는 날만 담는다. 화면 표시와 4단계 비교 실험에 쓴다."""
    _check_weekday_minutes(weekday_minutes)
    minutes: dict[date, int] = {}
    for it in schedule.items:
        minutes[it.day] = minutes.get(it.day, 0) + it.task.est_minutes
    # schedule_tasks는 가용 시간이 0인 날에 배치하지 않으므로 0으로 나눌 일은 없다.
    return {day: m / weekday_minutes[day.weekday()] for day, m in sorted(minutes.items())}


def items_by_day(schedule: Schedule) -> dict[date, list[ScheduledTask]]:
    """화면에서 날짜별로 묶어 보여주기 위해 작업을 날짜 → 목록으로 모은다. 날짜순, 같은 날은 배치 순서 유지."""
    grouped: dict[date, list[ScheduledTask]] = {}
    for it in schedule.items:
        grouped.setdefault(it.day, []).append(it)
    return dict(sorted(grouped.items()))


def day_label(day: date) -> str:
    """예: 11/03(화)"""
    return f"{day.month}/{day.day:02d}({WEEKDAY_NAMES[day.weekday()]})"
