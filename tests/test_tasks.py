"""준비 작업 표 검증 테스트. AI를 부르지 않는다."""
import math

import pytest

from core.schemas import Handout, PrepTask, RubricItem
from core.tasks import (
    MAX_TASK_MINUTES,
    TaskFormError,
    build_tasks,
    task_warnings,
    tasks_to_rows,
    total_minutes,
)


def make_handout() -> Handout:
    return Handout(
        subject="수학",
        title="주제탐구 논술",
        due_date="2026-11-20",
        due_date_evidence=None,
        total_points=15,
        weight_percent=None,
        submission_format=None,
        rubric=[
            RubricItem(criterion="자료 준비", points=None, description="자료를 출력해 온다"),
            RubricItem(criterion="주제 선정 이유", points=None, description="동기를 쓴다"),
        ],
        notes=[],
        uncertain_fields=[],
    )


def task(title: str, criterion: str, minutes: int, order: int) -> PrepTask:
    return PrepTask(title=title, rubric_criterion=criterion, est_minutes=minutes, order=order)


def row(title, criterion, minutes) -> dict:
    return {"title": title, "rubric_criterion": criterion, "est_minutes": minutes}


def test_rows_follow_order_not_list_position():
    tasks = [task("나중", "자료 준비", 30, 2), task("먼저", "자료 준비", 30, 1)]
    assert [r["title"] for r in tasks_to_rows(tasks)] == ["먼저", "나중"]


def test_build_tasks_renumbers_by_row_position():
    rows = [row("자료 찾기", "자료 준비", 60), row("동기 정리", "주제 선정 이유", 30.0)]
    tasks = build_tasks(make_handout(), rows)
    assert [t.order for t in tasks] == [1, 2]
    assert tasks[1].est_minutes == 30 and isinstance(tasks[1].est_minutes, int)


def test_completely_blank_row_is_ignored():
    rows = [row("자료 찾기", "자료 준비", 60), row(None, None, math.nan)]
    assert len(build_tasks(make_handout(), rows)) == 1


@pytest.mark.parametrize(
    "bad_row, expected",
    [
        (row("", "자료 준비", 60), "할 일이 비어"),
        (row("자료 찾기", "없는 기준", 60), "채점 기준을 목록에서"),
        (row("자료 찾기", "자료 준비", math.nan), "예상 시간이 비어"),
        (row("자료 찾기", "자료 준비", 30.5), "정수"),
        (row("자료 찾기", "자료 준비", 5), "10~240분"),
        (row("자료 찾기", "자료 준비", MAX_TASK_MINUTES + 1), "나눠 주세요"),
    ],
)
def test_bad_rows_are_rejected_with_reason(bad_row, expected):
    with pytest.raises(TaskFormError) as info:
        build_tasks(make_handout(), [bad_row])
    assert any(expected in m for m in info.value.messages)


def test_all_errors_are_reported_at_once():
    rows = [row("", "자료 준비", 60), row("동기 정리", "없는 기준", 30)]
    with pytest.raises(TaskFormError) as info:
        build_tasks(make_handout(), rows)
    assert len(info.value.messages) == 2


def test_empty_table_cannot_be_confirmed():
    with pytest.raises(TaskFormError):
        build_tasks(make_handout(), [])


def test_warns_about_criterion_without_task():
    warnings = task_warnings(make_handout(), [task("자료 찾기", "자료 준비", 60, 1)])
    assert warnings == ["'주제 선정 이유' 기준을 위한 작업이 없습니다."]


def test_warns_about_unknown_criterion_and_odd_minutes():
    tasks = [
        task("자료 찾기", "자료 준비", 60, 1),
        task("동기 정리", "주제 선정 이유", 30, 2),
        task("이상한 작업", "AI가 만든 기준", 500, 3),
    ]
    warnings = task_warnings(make_handout(), tasks)
    assert len(warnings) == 2


def test_total_minutes():
    assert total_minutes([task("a", "자료 준비", 60, 1), task("b", "자료 준비", 45, 2)]) == 105
