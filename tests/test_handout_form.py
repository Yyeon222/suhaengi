"""확인·수정 화면 로직 테스트. Streamlit과 AI 없이 돌아간다."""
from datetime import date

import pytest
from pydantic import ValidationError

from core.handout_form import (
    MAX_ANALYSES_PER_SESSION,
    MAX_UPLOAD_BYTES,
    HandoutFormError,
    build_handout,
    check_pdf_signature,
    check_upload_size,
    format_validation_error,
    label_for,
    parse_due_date,
    remaining_analyses,
    rubric_points_warning,
    rubric_to_rows,
)
from core.schemas import Handout, RubricItem


def make_fields(**overrides):
    """화면 폼에서 넘어오는 값과 같은 모양의 dict."""
    fields = {
        "subject": "국어",
        "title": "독서 감상문",
        "due_date": date(2026, 11, 20),
        "due_date_evidence": "11월 20일(금)까지 제출",
        "total_points": 20.0,
        "weight_percent": 15.0,
        "submission_format": "출력물",
        "notes": "지각 제출 시 감점\n\n분량 2쪽 이내",
    }
    fields.update(overrides)
    return fields


def make_rows():
    return [
        {"criterion": "출처의 신뢰성", "points": 5.0, "description": "출처 3개 이상"},
        {"criterion": "내용의 깊이", "points": 15.0, "description": "근거를 들어 서술"},
    ]


# --- 업로드 크기, 횟수 제한 ---

def test_upload_size_boundary():
    assert check_upload_size(MAX_UPLOAD_BYTES) is None  # 정확히 20MB는 허용
    assert check_upload_size(MAX_UPLOAD_BYTES + 1) is not None


def test_pdf_signature():
    assert check_pdf_signature(b"%PDF-1.7\n...") is None
    # 사진(JPG)의 이름만 .pdf로 바꾼 파일 — 실제로 400 오류를 냈던 경우
    assert "JPG" in check_pdf_signature(b"\xff\xd8\xff\xe0\x00\x10JFIF")
    assert "PNG" in check_pdf_signature(b"\x89PNG\r\n\x1a\n")
    assert check_pdf_signature(b"") is not None


def test_remaining_analyses_never_negative():
    assert remaining_analyses(0) == MAX_ANALYSES_PER_SESSION
    assert remaining_analyses(MAX_ANALYSES_PER_SESSION) == 0
    assert remaining_analyses(MAX_ANALYSES_PER_SESSION + 3) == 0


# --- 라벨, 날짜 파싱 ---

def test_label_marks_uncertain_field():
    assert "확인 필요" in label_for("due_date", ["due_date"])
    assert "확인 필요" not in label_for("subject", ["due_date"])


def test_parse_due_date():
    assert parse_due_date("2026-11-20") == date(2026, 11, 20)
    assert parse_due_date(None) is None
    assert parse_due_date("11월 20일") is None  # 형식이 틀리면 비워서 사용자가 고르게


def test_rubric_rows_roundtrip():
    h = build_handout(make_fields(), make_rows())
    assert rubric_to_rows(h) == make_rows()


# --- 확정(build_handout) ---

def test_build_handout_success():
    h = build_handout(make_fields(), make_rows())
    assert h.due_date == "2026-11-20"
    assert h.notes == ["지각 제출 시 감점", "분량 2쪽 이내"]  # 빈 줄은 버림
    assert h.uncertain_fields == []  # 사람이 확정했으므로 비움
    assert len(h.rubric) == 2


def test_empty_rubric_rows_are_dropped():
    rows = make_rows() + [{"criterion": None, "points": float("nan"), "description": ""}]
    assert len(build_handout(make_fields(), rows).rubric) == 2


def test_nan_points_become_none():
    rows = [{"criterion": "태도", "points": float("nan"), "description": ""}]
    assert build_handout(make_fields(), rows).rubric[0].points is None


def test_missing_due_date_is_error():
    with pytest.raises(HandoutFormError) as exc:
        build_handout(make_fields(due_date=None), make_rows())
    assert any("마감일" in m for m in exc.value.messages)


def test_errors_are_collected_together():
    with pytest.raises(HandoutFormError) as exc:
        build_handout(make_fields(subject=" ", weight_percent=150.0), make_rows())
    assert len(exc.value.messages) == 2  # 하나씩 고치게 하지 않고 한 번에 알려줌


def test_rubric_row_without_criterion_is_error():
    rows = [{"criterion": "", "points": 5.0, "description": "설명만 있음"}]
    with pytest.raises(HandoutFormError) as exc:
        build_handout(make_fields(), rows)
    assert "1행" in exc.value.messages[0]


def test_negative_points_is_error():
    rows = [{"criterion": "태도", "points": -1.0, "description": ""}]
    with pytest.raises(HandoutFormError):
        build_handout(make_fields(), rows)


# --- 배점 합 경고 ---

def test_points_warning_when_sum_differs():
    h = build_handout(make_fields(total_points=30.0), make_rows())
    assert rubric_points_warning(h) is not None


def test_no_warning_when_sum_matches():
    assert rubric_points_warning(build_handout(make_fields(), make_rows())) is None


# --- pydantic 오류 한국어화 ---

def test_format_validation_error_points_to_row():
    with pytest.raises(ValidationError) as exc:
        Handout(
            subject="국어", title="t", due_date=None, due_date_evidence=None,
            total_points=None, weight_percent=None, submission_format=None,
            rubric=[RubricItem(criterion="a", points=1, description=""), {"criterion": "b", "points": "많음", "description": ""}],
            notes=[], uncertain_fields=[],
        )
    messages = format_validation_error(exc.value)
    assert messages == ["채점 기준 2행 배점: 숫자가 아닙니다."]
