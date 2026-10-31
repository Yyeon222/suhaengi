"""준비 작업(PrepTask) 목록을 확인·수정할 때 쓰는 계산과 검증 함수.

AI가 채점 기준을 작업으로 나눠 주면, 사람이 표에서 고친 뒤 확정한다.
이 파일은 그 사이에서 'AI 결과가 이상한 곳'을 짚고, '확정해도 되는 값인지'를 검사한다.
handout_form.py와 마찬가지로 Streamlit도 pandas도 import하지 않는다. (순수 파이썬)
"""
from typing import Any

from core.handout_form import _clean_text, _is_blank
from core.schemas import Handout, PrepTask

# 작업 하나의 상식적인 시간 범위. 10분보다 짧으면 따로 일정에 넣을 의미가 없고,
# 4시간보다 길면 하루에 끝내기 어려워 스케줄러가 배치하기 힘들다. (더 잘게 나누라는 신호)
MIN_TASK_MINUTES = 10
MAX_TASK_MINUTES = 240


class TaskFormError(ValueError):
    """확정할 수 없는 작업이 있을 때 던진다. 사용자에게 보여줄 문구 목록을 담는다."""

    def __init__(self, messages: list[str]):
        super().__init__("; ".join(messages))
        self.messages = messages


def tasks_to_rows(tasks: list[PrepTask]) -> list[dict[str, Any]]:
    """작업을 표(data_editor)에 넣을 dict 목록으로 바꾼다.

    order 열은 보여주지 않는다. 표의 행 순서가 곧 작업 순서라서,
    번호 칸을 따로 두면 사용자가 행 순서와 다른 번호를 적어 헷갈릴 수 있기 때문이다.
    """
    ordered = sorted(tasks, key=lambda t: t.order)
    return [
        {"title": t.title, "rubric_criterion": t.rubric_criterion, "est_minutes": t.est_minutes}
        for t in ordered
    ]


def _criteria(handout: Handout) -> list[str]:
    return [item.criterion for item in handout.rubric]


def task_warnings(handout: Handout, tasks: list[PrepTask]) -> list[str]:
    """확정을 막지는 않지만 사용자가 다시 볼 만한 점을 돌려준다.

    가장 중요한 것은 '작업이 하나도 없는 채점 기준'이다.
    이 앱의 핵심이 채점 기준에서 할 일을 역산하는 것이라, 빠진 기준은 곧 놓칠 점수다.
    """
    warnings: list[str] = []
    covered = {t.rubric_criterion for t in tasks}
    for criterion in _criteria(handout):
        if criterion not in covered:
            warnings.append(f"'{criterion}' 기준을 위한 작업이 없습니다.")

    known = set(_criteria(handout))
    for t in tasks:
        if t.rubric_criterion not in known:
            warnings.append(f"'{t.title}': 채점 기준 목록에 없는 기준('{t.rubric_criterion}')에 연결돼 있습니다.")
        if not MIN_TASK_MINUTES <= t.est_minutes <= MAX_TASK_MINUTES:
            warnings.append(
                f"'{t.title}': 예상 시간 {t.est_minutes}분은 "
                f"{MIN_TASK_MINUTES}~{MAX_TASK_MINUTES}분 범위를 벗어납니다."
            )
    return warnings


def _to_minutes(value: Any) -> int:
    """표의 숫자 칸 값을 분(정수)으로 바꾼다. pandas는 정수 칸도 30.0처럼 float로 줄 수 있다."""
    number = float(value)
    if not number.is_integer():
        raise ValueError("정수가 아님")
    return int(number)


def build_tasks(handout: Handout, rows: list[dict[str, Any]]) -> list[PrepTask]:
    """사용자가 고친 표를 확정된 작업 목록으로 만든다.

    다음 단계의 스케줄러가 이 값을 그대로 믿고 날짜에 배치하므로,
    시간이 비었거나 범위를 벗어나거나 없는 채점 기준에 연결된 작업은 확정하지 않는다.
    문제가 있으면 모두 모아서 TaskFormError로 한 번에 알려준다.
    """
    known = set(_criteria(handout))
    errors: list[str] = []
    tasks: list[PrepTask] = []

    for index, row in enumerate(rows, start=1):
        title = _clean_text(row.get("title"))
        criterion = _clean_text(row.get("rubric_criterion"))
        raw_minutes = row.get("est_minutes")

        # '행 추가'만 누르고 아무것도 안 쓴 행은 실수로 보고 조용히 버린다. (채점 기준 표와 같은 규칙)
        if not title and not criterion and _is_blank(raw_minutes):
            continue

        row_errors: list[str] = []
        if not title:
            row_errors.append(f"작업 {index}행: 할 일이 비어 있습니다.")
        if criterion not in known:
            row_errors.append(f"작업 {index}행: 채점 기준을 목록에서 골라 주세요.")
        minutes = None
        if _is_blank(raw_minutes):
            row_errors.append(f"작업 {index}행: 예상 시간이 비어 있습니다.")
        else:
            try:
                minutes = _to_minutes(raw_minutes)
            except (TypeError, ValueError):
                row_errors.append(f"작업 {index}행: 예상 시간은 분 단위 정수여야 합니다.")
        if minutes is not None and not MIN_TASK_MINUTES <= minutes <= MAX_TASK_MINUTES:
            row_errors.append(
                f"작업 {index}행: 예상 시간은 {MIN_TASK_MINUTES}~{MAX_TASK_MINUTES}분이어야 합니다. "
                "더 길면 작업을 나눠 주세요."
            )

        if row_errors:
            errors.extend(row_errors)
            continue
        # order는 표의 행 순서대로 다시 매긴다. 사용자가 행을 지우거나 더해도 1, 2, 3...이 끊기지 않는다.
        tasks.append(
            PrepTask(title=title, rubric_criterion=criterion, est_minutes=minutes, order=len(tasks) + 1)
        )

    if not tasks and not errors:
        errors.append("작업이 하나도 없습니다.")
    if errors:
        raise TaskFormError(errors)
    return tasks


def total_minutes(tasks: list[PrepTask]) -> int:
    return sum(t.est_minutes for t in tasks)
