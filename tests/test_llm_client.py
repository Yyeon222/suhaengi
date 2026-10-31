"""재시도 판단 테스트. 실제 AI는 부르지 않고 가짜 클라이언트로 대신한다."""
import httpx
import pytest
from pydantic import ValidationError

from core import llm_client
from core.schemas import Handout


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


@pytest.mark.parametrize("code", [429, 500, 503, 504])
def test_temporary_errors_are_retryable(code):
    assert llm_client._is_retryable(FakeApiError(code))


@pytest.mark.parametrize("code", [400, 401, 403, 404])
def test_request_errors_are_not_retryable(code):
    assert not llm_client._is_retryable(FakeApiError(code))


def test_timeout_is_not_retried():
    assert not llm_client._is_retryable(httpx.ReadTimeout("느림"))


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
    state = {"calls": 0, "error": None}

    class FakeModels:
        def generate_content(self, **kwargs):
            state["calls"] += 1
            raise state["error"]

    class FakeClient:
        def __init__(self, **kwargs):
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
    with pytest.raises(RuntimeError):
        llm_client.extract_handout(b"%PDF-fake")
    assert fake_client["calls"] == llm_client.MAX_RETRIES
