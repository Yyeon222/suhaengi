"""스케줄러 v1 테스트. AI를 부르지 않는다. 2026-11-02는 월요일이다."""
from datetime import date

import pytest

from core.evaluation import make_scenarios, schedule_by_deadline
from core.scheduler import daily_load, day_label, items_by_day, schedule_tasks
from core.schemas import Handout, PrepTask

MON = date(2026, 11, 2)
TUE, WED, THU, FRI, SAT, SUN = (date(2026, 11, d) for d in range(3, 9))


def make_handout(title: str, due: str | None) -> Handout:
    return Handout(
        subject="국어",
        title=title,
        due_date=due,
        due_date_evidence=None,
        total_points=None,
        weight_percent=None,
        submission_format=None,
        rubric=[],
        notes=[],
        uncertain_fields=[],
    )


def tasks(*minutes: int) -> list[PrepTask]:
    """분 단위 숫자들을 order 1, 2, 3... 작업으로 만든다."""
    return [
        PrepTask(title=f"작업{n}", rubric_criterion="기준", est_minutes=m, order=n)
        for n, m in enumerate(minutes, start=1)
    ]


def every_day(minutes: int) -> list[int]:
    return [minutes] * 7


def days_of(schedule, handout_index: int) -> list[date]:
    """한 수행평가의 작업이 놓인 날을 order 순서로."""
    placed = [it for it in schedule.items if it.handout_index == handout_index]
    return [it.day for it in sorted(placed, key=lambda it: it.task.order)]


def test_never_on_or_after_due_date():
    # 마감 11/05(목)이면 월·화·수에만 놓여야 한다.
    result = schedule_tasks([(make_handout("A", "2026-11-05"), tasks(30, 30, 30, 30))], MON, every_day(120))
    assert result.unscheduled == []
    assert all(it.day < THU for it in result.items)


def test_spreads_to_lowest_load_day():
    # 하루 120분, 60분짜리 3개, 3일 → 하루에 하나씩 퍼져야 한다.
    result = schedule_tasks([(make_handout("A", "2026-11-05"), tasks(60, 60, 60))], MON, every_day(120))
    assert days_of(result, 0) == [MON, TUE, WED]


def test_tie_goes_to_earliest_day():
    result = schedule_tasks([(make_handout("A", "2026-11-05"), tasks(30))], MON, every_day(120))
    assert days_of(result, 0) == [MON]


def test_compares_load_after_placing():
    # 금(60분)과 토(180분)가 둘 다 비어 있으면, 놓은 뒤 부담이 낮은 토요일(1/3)을 고른다.
    weekday_minutes = [60, 60, 60, 60, 60, 180, 180]
    result = schedule_tasks([(make_handout("A", "2026-11-09"), tasks(60))], FRI, weekday_minutes)
    assert days_of(result, 0) == [SAT]


def test_closer_due_date_is_placed_first():
    # 입력 순서는 A(마감 늦음)가 먼저지만, B(11/03 마감 → 월요일만 가능)를 먼저 놓아야 둘 다 들어간다.
    later = (make_handout("A", "2026-11-05"), tasks(60))
    sooner = (make_handout("B", "2026-11-03"), tasks(60))
    result = schedule_tasks([later, sooner], MON, every_day(60))
    assert result.unscheduled == []
    assert days_of(result, 1) == [MON]
    assert days_of(result, 0) == [TUE]


def test_keeps_task_order_within_handout():
    # 입력 목록 순서가 뒤섞여 있어도 order를 기준으로 날짜가 줄지 않아야 한다.
    shuffled = list(reversed(tasks(60, 60, 60, 60, 60)))
    result = schedule_tasks([(make_handout("A", "2026-11-07"), shuffled)], MON, every_day(90))
    placed = days_of(result, 0)
    assert placed == sorted(placed)


def test_later_task_is_not_put_before_earlier_task():
    # 월요일은 600분 중 500분이 이미 찼고, 화요일은 120분이다.
    # B의 1번(120분)은 월요일에 안 들어가서 화요일로 간다.
    # B의 2번(10분)은 월요일 빈 100분에 들어갈 수 있지만, 순서를 지키려면 화요일 이후여야 하고 화요일은 꽉 찼다.
    weekday_minutes = [600, 120, 120, 120, 120, 120, 120]
    fill_monday = (make_handout("A", "2026-11-03"), tasks(240, 240, 20))
    b = (make_handout("B", "2026-11-04"), tasks(120, 10))
    result = schedule_tasks([fill_monday, b], MON, weekday_minutes)
    assert days_of(result, 1) == [TUE]
    assert [u.task.order for u in result.unscheduled if u.handout_index == 1] == [2]


def test_never_exceeds_daily_capacity():
    weekday_minutes = [60, 90, 30, 120, 60, 200, 0]
    assignments = [
        (make_handout("A", "2026-11-08"), tasks(50, 40, 30, 60)),
        (make_handout("B", "2026-11-06"), tasks(30, 30, 20)),
        (make_handout("C", "2026-11-09"), tasks(100, 80)),
    ]
    result = schedule_tasks(assignments, MON, weekday_minutes)
    used: dict[date, int] = {}
    for it in result.items:
        used[it.day] = used.get(it.day, 0) + it.task.est_minutes
    assert all(m <= weekday_minutes[d.weekday()] for d, m in used.items())
    # 놓인 작업과 못 놓은 작업을 합치면 입력 작업 수와 같아야 한다. (조용히 사라진 작업이 없는지)
    assert len(result.items) + len(result.unscheduled) == 9


def test_skips_days_with_zero_minutes():
    # 주말 0분: 금(11/06)에 시작해 화(11/10) 마감이면 금·월만 가능하다.
    weekday_minutes = [60, 60, 60, 60, 60, 0, 0]
    result = schedule_tasks([(make_handout("A", "2026-11-10"), tasks(60, 60))], FRI, weekday_minutes)
    assert days_of(result, 0) == [FRI, date(2026, 11, 9)]


def test_too_long_task_is_reported_and_blocks_the_rest():
    result = schedule_tasks([(make_handout("A", "2026-11-05"), tasks(30, 200, 30))], MON, every_day(120))
    assert days_of(result, 0) == [MON]
    assert [u.task.order for u in result.unscheduled] == [2, 3]
    assert "빈 시간이 없습니다" in result.unscheduled[0].reason
    assert "앞 순서" in result.unscheduled[1].reason


def test_missing_due_date_is_reported():
    result = schedule_tasks([(make_handout("A", None), tasks(30))], MON, every_day(120))
    assert result.items == []
    assert "마감일이 없어" in result.unscheduled[0].reason


@pytest.mark.parametrize("due", ["2026-11-02", "2026-10-30"])
def test_due_today_or_past_has_no_days(due):
    # 오늘 마감이면 '전날까지' 규칙상 남은 날이 없다. 이미 지난 마감도 마찬가지.
    result = schedule_tasks([(make_handout("A", due), tasks(30))], MON, every_day(120))
    assert result.items == []
    assert "남은 날이 없습니다" in result.unscheduled[0].reason


def test_same_input_gives_same_result():
    assignments = [
        (make_handout("A", "2026-11-08"), tasks(50, 40, 30)),
        (make_handout("B", "2026-11-08"), tasks(30, 30, 20)),
    ]
    first = schedule_tasks(assignments, MON, every_day(90))
    second = schedule_tasks(assignments, MON, every_day(90))
    assert first == second


def test_items_are_sorted_by_day():
    assignments = [
        (make_handout("A", "2026-11-08"), tasks(50, 40, 30)),
        (make_handout("B", "2026-11-05"), tasks(30, 30, 20)),
    ]
    days = [it.day for it in schedule_tasks(assignments, MON, every_day(90)).items]
    assert days == sorted(days)


@pytest.mark.parametrize("bad", [[60] * 6, [60] * 8, [60, 60, 60, -1, 60, 60, 60]])
def test_rejects_bad_weekday_minutes(bad):
    with pytest.raises(ValueError):
        schedule_tasks([], MON, bad)


def test_leaves_room_for_later_tasks():
    # 평일 60분·주말 180분, 60분 작업 5개, 일요일까지 가능.
    # 역산 전에는 1번이 토(부담 1/3), 2~4번이 일요일로 몰리고 5번은 실패했다.
    # 역산하면 2번의 마지막 가능일이 토요일로 당겨져 토 2개·일 3개로 모두 들어간다.
    weekday_minutes = [60, 60, 60, 60, 60, 180, 180]
    result = schedule_tasks([(make_handout("A", "2026-11-09"), tasks(60, 60, 60, 60, 60))], MON, weekday_minutes)
    assert result.unscheduled == []
    assert days_of(result, 0) == [SAT, SAT, SUN, SUN, SUN]


def test_impossible_chain_places_as_many_as_baseline():
    # 120분 작업은 하루 100분에 못 들어가므로 다 넣을 방법이 없다. 이때는 가장 이른 날부터 채운다.
    result = schedule_tasks([(make_handout("A", "2026-11-05"), tasks(50, 50, 120))], MON, every_day(100))
    assert days_of(result, 0) == [MON, MON]
    assert [u.task.order for u in result.unscheduled] == [3]


def test_single_handout_never_fails_more_than_baseline():
    # 수행평가 하나만 놓고 보면, 역산 덕분에 균형 배치가 단순 배치보다 더 많이 실패하는 일은 없어야 한다.
    for scenario in make_scenarios(seed=0, count=100):
        for pair in scenario.assignments:
            balanced = schedule_tasks([pair], scenario.start, scenario.weekday_minutes)
            baseline = schedule_by_deadline([pair], scenario.start, scenario.weekday_minutes)
            assert len(balanced.unscheduled) <= len(baseline.unscheduled)


def test_daily_load():
    weekday_minutes = [120, 60, 60, 60, 60, 60, 60]
    result = schedule_tasks([(make_handout("A", "2026-11-04"), tasks(60, 30))], MON, weekday_minutes)
    # 1번 60분: 월 60/120=0.5, 화 60/60=1.0 → 월. 2번 30분: 월 90/120=0.75, 화 30/60=0.5 → 화.
    assert daily_load(result, weekday_minutes) == {MON: 0.5, TUE: 0.5}


def test_items_by_day_groups_in_date_order():
    assignments = [
        (make_handout("A", "2026-11-05"), tasks(60, 60)),
        (make_handout("B", "2026-11-04"), tasks(60)),
    ]
    grouped = items_by_day(schedule_tasks(assignments, MON, every_day(120)))
    assert list(grouped) == sorted(grouped)
    assert sum(len(v) for v in grouped.values()) == 3


def test_day_label():
    assert day_label(TUE) == "11/03(화)"
