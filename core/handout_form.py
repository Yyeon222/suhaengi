"""확인·수정 화면에서 쓰는 계산과 검증 함수.

app.py는 화면 배치만 하고, 값이 맞는지 판단하는 일은 전부 여기서 한다.
그래야 Streamlit을 띄우지 않고도 pytest로 검증할 수 있다.
이 파일은 Streamlit도 pandas도 import하지 않는다. (순수 파이썬)
"""
import math
from datetime import date
from typing import Any, Optional

from pydantic import ValidationError

from core.schemas import Handout, RubricItem

# 무료 API에 너무 큰 파일을 보내지 않기 위한 상한.
MAX_UPLOAD_BYTES = 20 * 1024 * 1024
# 무료 한도를 한 사람이 다 쓰지 않도록 세션당 분석 횟수를 제한한다.
MAX_ANALYSES_PER_SESSION = 5

FIELD_LABELS: dict[str, str] = {
    "subject": "과목",
    "title": "수행평가 이름",
    "due_date": "마감일",
    "due_date_evidence": "마감일 근거",
    "total_points": "총점",
    "weight_percent": "반영 비율(%)",
    "submission_format": "제출 형식",
    "rubric": "채점 기준",
    "notes": "유의사항",
}

RUBRIC_COLUMN_LABELS: dict[str, str] = {
    "criterion": "평가 요소",
    "points": "배점",
    "description": "높은 점수 조건",
}


class HandoutFormError(ValueError):
    """확정할 수 없는 값이 있을 때 던진다. 사용자에게 보여줄 문구 목록을 담는다."""

    def __init__(self, messages: list[str]):
        super().__init__("; ".join(messages))
        self.messages = messages


def check_upload_size(size: int) -> Optional[str]:
    """파일이 너무 크면 오류 문구를, 괜찮으면 None을 돌려준다."""
    if size > MAX_UPLOAD_BYTES:
        mb = size / (1024 * 1024)
        return f"파일이 너무 큽니다({mb:.1f}MB). 20MB 이하 PDF만 올릴 수 있습니다."
    return None


def check_pdf_signature(data: bytes) -> Optional[str]:
    """파일이 진짜 PDF인지 맨 앞 바이트로 확인한다. 아니면 오류 문구를 돌려준다.

    확장자(.pdf)는 이름일 뿐이라, 사진(JPG)의 이름만 바꾼 파일도 업로드된다.
    그런 파일을 PDF라고 AI에 보내면 400 오류가 나고 무료 호출 횟수만 줄어든다.
    PDF 파일은 항상 '%PDF-'로 시작하므로 AI 호출 전에 이것으로 걸러낸다.
    """
    if data.startswith(b"%PDF-"):
        return None
    if data.startswith(b"\xff\xd8\xff"):
        return "이 파일은 PDF가 아니라 사진(JPG)입니다. 이름만 .pdf로 바뀐 것 같아요. 원본 PDF를 올리거나, 사진을 PDF로 변환해서 올려주세요."
    if data.startswith(b"\x89PNG"):
        return "이 파일은 PDF가 아니라 사진(PNG)입니다. 원본 PDF를 올리거나, 사진을 PDF로 변환해서 올려주세요."
    return "올바른 PDF 파일이 아닙니다. 파일이 손상되지 않았는지 확인해 주세요."


def remaining_analyses(used: int) -> int:
    """남은 분석 횟수. 음수가 되지 않게 0에서 멈춘다."""
    return max(0, MAX_ANALYSES_PER_SESSION - used)


def label_for(field: str, uncertain_fields: list[str]) -> str:
    """AI가 확신하지 못한 필드는 라벨에 표시를 붙여 사용자가 꼭 확인하게 한다."""
    label = FIELD_LABELS.get(field, field)
    if field in uncertain_fields:
        return f"{label} ⚠️ 확인 필요"
    return label


def parse_due_date(value: Optional[str]) -> Optional[date]:
    """AI가 준 'YYYY-MM-DD' 문자열을 date로 바꾼다.

    형식이 틀리면 오류를 내는 대신 None을 돌려준다.
    그러면 화면의 날짜 칸이 비어 있게 되고, 사용자가 직접 고르게 된다.
    """
    if not value:
        return None
    try:
        return date.fromisoformat(value)
    except ValueError:
        return None


def rubric_to_rows(handout: Handout) -> list[dict[str, Any]]:
    """채점 기준을 표(data_editor)에 넣을 수 있는 dict 목록으로 바꾼다."""
    return [item.model_dump() for item in handout.rubric]


def _is_blank(value: Any) -> bool:
    """표에서 빈 칸은 None, 빈 문자열, NaN(pandas의 빈 숫자 칸) 중 하나로 들어온다."""
    if value is None:
        return True
    if isinstance(value, float) and math.isnan(value):
        return True
    if isinstance(value, str) and not value.strip():
        return True
    return False


def _to_optional_float(value: Any) -> Optional[float]:
    """빈 칸이면 None, 아니면 float. 숫자로 바꿀 수 없으면 ValueError."""
    if _is_blank(value):
        return None
    return float(value)


def _clean_text(value: Any) -> str:
    return "" if _is_blank(value) else str(value).strip()


def _rubric_from_rows(rows: list[dict[str, Any]], errors: list[str]) -> list[RubricItem]:
    """표의 행들을 RubricItem 목록으로 바꾼다. 문제가 있으면 errors에 문구를 쌓는다."""
    items: list[RubricItem] = []
    for index, row in enumerate(rows, start=1):
        criterion = _clean_text(row.get("criterion"))
        description = _clean_text(row.get("description"))
        raw_points = row.get("points")

        # 사용자가 '행 추가'만 누르고 아무것도 안 쓴 행은 실수로 보고 조용히 버린다.
        if not criterion and not description and _is_blank(raw_points):
            continue

        if not criterion:
            errors.append(f"채점 기준 {index}행: 평가 요소 이름이 비어 있습니다.")
            continue
        try:
            points = _to_optional_float(raw_points)
        except (TypeError, ValueError):
            errors.append(f"채점 기준 {index}행 배점: 숫자가 아닙니다.")
            continue
        if points is not None and points < 0:
            errors.append(f"채점 기준 {index}행 배점: 0 이상이어야 합니다.")
            continue
        items.append(RubricItem(criterion=criterion, points=points, description=description))
    return items


def build_handout(fields: dict[str, Any], rubric_rows: list[dict[str, Any]]) -> Handout:
    """사용자가 고친 폼 값을 확정된 Handout으로 만든다.

    스키마(schemas.py)는 AI 응답 형식이라 제약을 넣지 않았다.
    대신 '사람이 확정할 때' 지켜야 할 규칙은 여기서 검사한다.
    문제가 하나라도 있으면 모두 모아서 HandoutFormError로 한 번에 알려준다.
    """
    errors: list[str] = []

    subject = _clean_text(fields.get("subject"))
    title = _clean_text(fields.get("title"))
    if not subject:
        errors.append("과목: 비어 있습니다.")
    if not title:
        errors.append("수행평가 이름: 비어 있습니다.")

    # 마감일이 없으면 다음 단계의 스케줄러가 날짜를 배치할 수 없으므로 필수로 받는다.
    due = fields.get("due_date")
    if not isinstance(due, date):
        errors.append("마감일: 날짜를 선택해 주세요.")

    total_points = fields.get("total_points")
    if total_points is not None and total_points < 0:
        errors.append("총점: 0 이상이어야 합니다.")

    weight = fields.get("weight_percent")
    if weight is not None and not 0 <= weight <= 100:
        errors.append("반영 비율: 0~100 사이여야 합니다.")

    rubric = _rubric_from_rows(rubric_rows, errors)

    notes_text = fields.get("notes") or ""
    notes = [line.strip() for line in notes_text.splitlines() if line.strip()]

    if errors:
        raise HandoutFormError(errors)

    try:
        return Handout(
            subject=subject,
            title=title,
            due_date=due.isoformat(),
            due_date_evidence=fields.get("due_date_evidence") or None,
            total_points=total_points,
            weight_percent=weight,
            submission_format=_clean_text(fields.get("submission_format")) or None,
            rubric=rubric,
            notes=notes,
            # 사람이 직접 확인하고 확정했으므로 더 이상 '불확실'한 필드는 없다.
            uncertain_fields=[],
        )
    except ValidationError as e:
        # 위 검사를 통과했다면 여기 올 일은 거의 없지만, 스키마가 바뀌었을 때를 대비한다.
        raise HandoutFormError(format_validation_error(e)) from e


def rubric_points_warning(handout: Handout) -> Optional[str]:
    """채점 기준 배점 합이 총점과 다르면 경고 문구를 돌려준다.

    안내문에 따라 기본 점수가 따로 있는 경우도 있어서 오류로 막지는 않는다.
    """
    if handout.total_points is None:
        return None
    points = [item.points for item in handout.rubric if item.points is not None]
    if not points:
        return None
    total = sum(points)
    if math.isclose(total, handout.total_points):
        return None
    return f"채점 기준 배점 합({total:g}점)이 총점({handout.total_points:g}점)과 다릅니다. 안내문을 다시 확인해 보세요."


def format_validation_error(error: ValidationError) -> list[str]:
    """pydantic 오류를 '채점 기준 2행 배점: ...' 같은 한국어 문구로 바꾼다."""
    messages = []
    for err in error.errors():
        loc = err["loc"]
        if len(loc) >= 3 and loc[0] == "rubric" and isinstance(loc[1], int):
            column = RUBRIC_COLUMN_LABELS.get(str(loc[2]), str(loc[2]))
            where = f"채점 기준 {loc[1] + 1}행 {column}"
        else:
            where = FIELD_LABELS.get(str(loc[0]), str(loc[0])) if loc else "입력값"
        messages.append(f"{where}: {_explain(err['type'])}")
    return messages


def _explain(error_type: str) -> str:
    """자주 나오는 pydantic 오류 종류만 한국어로 바꾸고, 나머지는 일반 문구로 둔다."""
    if error_type.startswith("float") or error_type.startswith("int"):
        return "숫자가 아닙니다."
    if error_type == "missing":
        return "값이 없습니다."
    if error_type.startswith("string"):
        return "글자가 아닙니다."
    return "값이 올바르지 않습니다."
