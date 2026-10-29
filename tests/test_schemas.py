"""API 키 없이 돌아가는 기본 테스트. (AI를 실제로 호출하지 않는다)"""
from core.llm_client import _cache_path
from core.schemas import Handout, RubricItem


def make_handout() -> Handout:
    return Handout(
        subject="국어",
        title="독서 감상문",
        due_date="2026-11-20",
        due_date_evidence="11월 20일(금)까지 제출",
        total_points=20,
        weight_percent=15,
        submission_format="출력물",
        rubric=[RubricItem(criterion="출처의 신뢰성", points=5, description="출처 3개 이상, 신뢰도 확인")],
        notes=["지각 제출 시 감점"],
        uncertain_fields=[],
    )


def test_handout_json_roundtrip():
    h = make_handout()
    assert Handout.model_validate_json(h.model_dump_json()) == h


def test_nullable_fields_accept_none():
    h = make_handout().model_copy(update={"due_date": None, "total_points": None})
    assert Handout.model_validate(h.model_dump()).due_date is None


def test_cache_key_depends_on_input():
    assert _cache_path(b"a", "m") == _cache_path(b"a", "m")
    assert _cache_path(b"a", "m") != _cache_path(b"b", "m")
    assert _cache_path(b"a", "m") != _cache_path(b"a", "other-model")
