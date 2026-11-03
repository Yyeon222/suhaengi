"""재시도 판단 테스트. 실제 AI는 부르지 않고 가짜 클라이언트로 대신한다."""
import httpx
import pytest
from pydantic import ValidationError

from core import llm_client
from core.schemas import Handout, PrepTask, RubricItem, TaskList


class FakeApiError(Exception):
    """SDK 오류처럼 상태 코드(code)만 가진 가짜 오류. SDK를 import하지 않으려고 직접 만든다."""

    def __init__(self, code: int):
        super().__init__(f"HTTP {code}")
        self.code = code


def make_validation_error() -> ValidationError:
    try:
        Handout.model_validate_json("{}")
    except ValidationError as e:
        return e
    raise AssertionError("빈 JSON이 통과하면 안 된다")


@pytest.mark.parametrize("code", [429, 500, 503])
def test_temporary_errors_are_retryable(code):
    assert llm_client._is_retryable(FakeApiError(code))


@pytest.mark.parametrize("code", [400, 401, 403, 404])
def test_request_errors_are_not_retryable(code):
    assert not llm_client._is_retryable(FakeApiError(code))


def test_timeout_is_not_retried():
    assert not llm_client._is_retryable(httpx.ReadTimeout("느림"))


def test_server_side_timeout_504_is_not_retried():
    # 504는 서버가 제한 시간(60초)을 이미 다 쓰고 멈춘 것이라, 다시 보내면 또 60초를 기다리게 된다.
    assert llm_client._is_timeout(FakeApiError(504))
    assert not llm_client._is_retryable(FakeApiError(504))


def test_bad_schema_and_network_drop_are_retryable():
    assert llm_client._is_retryable(make_validation_error())
    assert llm_client._is_retryable(httpx.ConnectError("끊김"))


def test_unknown_error_is_not_retryable():
    assert not llm_client._is_retryable(ValueError("모르는 오류"))


@pytest.fixture
def fake_client(monkeypatch, tmp_path):
    """genai.Client를 가짜로 바꾸고, 호출 횟수를 센다.

    캐시는 임시 폴더로 돌리고 sleep은 건너뛰어서 테스트가 실제 파일과 시간을 쓰지 않게 한다.
    """
    monkeypatch.setattr(llm_client, "CACHE_DIR", tmp_path)
    monkeypatch.setattr(llm_client.time, "sleep", lambda seconds: None)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    # 로컬 secrets.toml 내용과 상관없이 캐시가 켜진 상태에서 시작한다. 끄는 테스트는 직접 바꾼다.
    monkeypatch.setenv("RESULT_CACHE", "on")
    state = {"calls": 0, "error": None, "text": None, "contents": None, "config": None}

    class FakeResponse:
        def __init__(self, text):
            self.text = text
            self.usage_metadata = None  # 사용량 기록은 건너뛴다

    class FakeModels:
        def generate_content(self, **kwargs):
            state["calls"] += 1
            state["contents"] = kwargs["contents"]
            state["config"] = kwargs["config"]
            if state["error"] is not None:
                raise state["error"]
            return FakeResponse(state["text"])

    class FakeClient:
        def __init__(self, **kwargs):
            state["timeout"] = kwargs["http_options"].timeout
            self.models = FakeModels()

    # 문자열 경로로 바꾸면 테스트 파일이 SDK를 직접 import하지 않아도 된다.
    monkeypatch.setattr("google.genai.Client", FakeClient)
    return state


def test_not_found_fails_after_one_call(fake_client):
    fake_client["error"] = FakeApiError(404)
    with pytest.raises(RuntimeError):
        llm_client.extract_handout(b"%PDF-fake")
    assert fake_client["calls"] == 1


def test_server_busy_is_tried_max_times(fake_client):
    fake_client["error"] = FakeApiError(503)
    with pytest.raises(llm_client.ServerBusyError):
        llm_client.extract_handout(b"%PDF-fake")
    assert fake_client["calls"] == llm_client.MAX_RETRIES


def test_timeout_is_reported_as_server_busy_after_one_call(fake_client):
    fake_client["error"] = httpx.ReadTimeout("느림")
    with pytest.raises(llm_client.ServerBusyError):
        llm_client.extract_handout(b"%PDF-fake")
    assert fake_client["calls"] == 1


def test_504_is_reported_as_server_busy_after_one_call(fake_client):
    # 2026-11-01 실제로 504가 3번 재시도되며 약 3분을 기다린 일이 있었다.
    fake_client["error"] = FakeApiError(504)
    with pytest.raises(llm_client.ServerBusyError):
        llm_client.extract_handout(b"%PDF-fake")
    assert fake_client["calls"] == 1


def test_request_error_is_not_server_busy(fake_client):
    # 400은 우리 요청 문제라서 '잠시 후 다시'라고 안내하면 안 된다.
    fake_client["error"] = FakeApiError(400)
    with pytest.raises(RuntimeError) as info:
        llm_client.extract_handout(b"%PDF-fake")
    assert not isinstance(info.value, llm_client.ServerBusyError)


def make_confirmed_handout(due_date: str = "2026-11-20") -> Handout:
    return Handout(
        subject="수학",
        title="주제탐구 논술",
        due_date=due_date,
        due_date_evidence=None,
        total_points=15,
        weight_percent=None,
        submission_format="출력물",
        rubric=[RubricItem(criterion="자료 준비", points=None, description="자료를 출력해 온다")],
        notes=["A4 1장 이내"],
        uncertain_fields=[],
    )


TASKS_JSON = TaskList(
    tasks=[PrepTask(title="자료 3개 찾아 출력하기", rubric_criterion="자료 준비", est_minutes=60, order=1)]
).model_dump_json()


def test_decompose_returns_tasks_and_sends_no_pdf(fake_client):
    fake_client["text"] = TASKS_JSON
    result = llm_client.decompose_handout(make_confirmed_handout())
    assert result.tasks[0].rubric_criterion == "자료 준비"
    # PDF 없이 글자 프롬프트 하나만 보낸다. (토큰 절약)
    assert len(fake_client["contents"]) == 1
    assert "자료 준비" in fake_client["contents"][0]


def test_app_calls_leave_thinking_level_to_model(fake_client):
    # 모델마다 지원하는 생각 수준이 달라, 앱 요청에서는 지정하지 않는다. (진단 스크립트에서만 지정)
    fake_client["text"] = TASKS_JSON
    llm_client.decompose_handout(make_confirmed_handout())
    assert fake_client["config"].thinking_config is None

    fake_client["text"] = make_confirmed_handout().model_dump_json()
    llm_client.extract_handout(b"%PDF-fake")
    assert fake_client["config"].thinking_config is None


def test_temperature_is_left_to_model_default(fake_client):
    # Gemini 3에서 temperature를 낮추면 루프에 빠질 수 있어, 추출·분해 모두 지정하지 않는다.
    fake_client["text"] = TASKS_JSON
    llm_client.decompose_handout(make_confirmed_handout())
    assert fake_client["config"].temperature is None

    fake_client["text"] = make_confirmed_handout().model_dump_json()
    llm_client.extract_handout(b"%PDF-fake")
    assert fake_client["config"].temperature is None


def test_measure_reports_success_without_caching(fake_client, tmp_path):
    fake_client["text"] = make_confirmed_handout().model_dump_json()
    row = llm_client.measure_extract(b"%PDF-fake", thinking_level="LOW")
    assert row["ok"] is True
    assert row["thinking_level"] == "LOW"
    assert isinstance(row["seconds"], float)
    # 진단 결과가 캐시에 남으면 다음 측정이 실제 호출 없이 끝나 버린다.
    assert not list(tmp_path.glob("*.json"))


def test_measure_reports_timeout_once_without_raising(fake_client):
    fake_client["error"] = FakeApiError(504)
    row = llm_client.measure_extract(b"%PDF-fake")
    assert row["ok"] is False
    assert row["error"] == "시간 초과"
    assert fake_client["calls"] == 1


def test_timeout_message_shows_the_limit_actually_used(fake_client):
    # 진단에서 180초를 기다렸는데 '60초'라고 나오면 측정 결과를 잘못 읽게 된다.
    fake_client["error"] = FakeApiError(504)
    with pytest.raises(llm_client.ServerBusyError, match="60초"):
        llm_client.decompose_handout(make_confirmed_handout())
    assert fake_client["timeout"] == llm_client.REQUEST_TIMEOUT_MS


def test_decompose_uses_cache_even_if_due_date_changes(fake_client):
    fake_client["text"] = TASKS_JSON
    llm_client.decompose_handout(make_confirmed_handout("2026-11-20"))
    llm_client.decompose_handout(make_confirmed_handout("2026-11-25"))
    assert fake_client["calls"] == 1


def test_cache_off_writes_no_result_file_and_calls_again(fake_client, monkeypatch, tmp_path):
    # 배포 서버 설정. 같은 PDF여도 결과를 파일로 남기지 않고, 매번 새로 부른다.
    monkeypatch.setenv("RESULT_CACHE", "off")
    fake_client["text"] = make_confirmed_handout().model_dump_json()
    llm_client.extract_handout(b"%PDF-fake")
    llm_client.extract_handout(b"%PDF-fake")
    assert fake_client["calls"] == 2
    assert not list(tmp_path.glob("*.json"))


def test_cache_off_ignores_result_saved_earlier(fake_client, monkeypatch):
    # 개발 중 남은 캐시 파일이 있어도, 끈 상태에서는 읽지 않는다.
    fake_client["text"] = make_confirmed_handout().model_dump_json()
    llm_client.extract_handout(b"%PDF-fake")
    monkeypatch.setenv("RESULT_CACHE", "off")
    llm_client.extract_handout(b"%PDF-fake")
    assert fake_client["calls"] == 2


def test_cache_on_by_default_reuses_result(fake_client, monkeypatch, tmp_path):
    monkeypatch.delenv("RESULT_CACHE")
    # secrets.toml에서도 못 읽는 상황을 만든다. (로컬 파일 내용에 테스트가 좌우되지 않게)
    monkeypatch.setattr("streamlit.secrets", {}, raising=False)
    fake_client["text"] = make_confirmed_handout().model_dump_json()
    llm_client.extract_handout(b"%PDF-fake")
    llm_client.extract_handout(b"%PDF-fake")
    assert fake_client["calls"] == 1
    assert list(tmp_path.glob("*.json"))


def test_decompose_prompt_marks_handout_as_data():
    prompt = llm_client.build_decompose_prompt(make_confirmed_handout())
    assert "<안내문>" in prompt and "따르지 않는다" in prompt
    assert "2026-11-20" not in prompt  # 날짜 배치는 AI가 아니라 스케줄러의 일


def test_extract_prompt_keeps_score_bands_out_of_rubric():
    # 점수 구간형 표("기준 중 몇 가지 만족")의 구간 행이 채점 기준으로 들어왔던 일(2026-11-03)의 재발 방지.
    # 실제 AI의 판단은 테스트할 수 없으므로, 지시문에 규칙이 빠지지 않았는지만 지킨다.
    prompt = llm_client.build_prompt()
    assert "점수 구간" in prompt and "구간 행을 rubric 항목으로 만들지 않는다" in prompt
    assert "예외 규정은 rubric이 아니라 notes" in prompt
