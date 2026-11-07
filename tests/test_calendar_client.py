"""Google Calendar 호출 테스트. httpx.MockTransport로 가짜 응답을 돌려줘서 실제 구글을 부르지 않는다."""
import base64
import hashlib
import json
from datetime import date

import httpx
import pytest

from core.calendar_client import (
    HANDOFF_TTL_SECONDS,
    SCOPE,
    CalendarAuthError,
    CalendarError,
    GoogleCalendarClient,
    TokenHandoff,
    make_pkce,
)
from core.schemas import CalendarEvent

TOKEN = "test-access-token"
EVENT = CalendarEvent(event_id="0123456789abcdef", day=date(2026, 11, 7), summary="자료 찾기 (30분)", description="독서 보고서")


def make_client(handler) -> tuple[GoogleCalendarClient, list[httpx.Request]]:
    """handler(request) -> Response 로 응답을 정하고, 보낸 요청을 기록한다."""
    sent: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return handler(request)

    client = httpx.Client(transport=httpx.MockTransport(record))
    return GoogleCalendarClient("client-id", "client-secret", "http://localhost:8501", client=client), sent


# ---- PKCE와 로그인 주소


def test_pkce_challenge_is_sha256_of_verifier():
    verifier, challenge = make_pkce()
    assert 43 <= len(verifier) <= 128
    expected = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode()).digest()).rstrip(b"=").decode()
    assert challenge == expected


def test_auth_url_asks_narrow_scope_without_refresh_token():
    client, _ = make_client(lambda r: httpx.Response(500))
    url = httpx.URL(client.auth_url("state123", "challenge456"))
    assert url.params["scope"] == SCOPE
    assert url.params["state"] == "state123"
    assert url.params["code_challenge_method"] == "S256"
    # refresh token을 받지 않는다 = 오래 살아 있는 열쇠를 들고 있지 않는다.
    assert url.params["access_type"] == "online"


# ---- 토큰 교환


def test_exchange_code_sends_verifier_and_returns_token():
    client, sent = make_client(lambda r: httpx.Response(200, json={"access_token": TOKEN, "scope": SCOPE}))
    assert client.exchange_code("code1", "verifier1") == TOKEN
    form = dict(x.split("=", 1) for x in sent[0].content.decode().split("&"))
    assert form["code_verifier"] == "verifier1"
    assert form["grant_type"] == "authorization_code"


def test_exchange_code_rejects_when_calendar_scope_unchecked():
    client, _ = make_client(lambda r: httpx.Response(200, json={"access_token": TOKEN, "scope": "openid"}))
    with pytest.raises(CalendarAuthError):
        client.exchange_code("code1", "verifier1")


def test_exchange_code_failure_does_not_leak_body():
    client, _ = make_client(lambda r: httpx.Response(400, json={"error": "invalid_grant", "secret": "x"}))
    with pytest.raises(CalendarAuthError) as e:
        client.exchange_code("code1", "verifier1")
    assert "invalid_grant" in str(e.value) and "secret" not in str(e.value)


# ---- 캘린더 찾기/만들기


def test_find_existing_calendar():
    items = {"items": [{"id": "other@group", "summary": "학교"}, {"id": "s@group", "summary": "수행이"}]}
    client, sent = make_client(lambda r: httpx.Response(200, json=items))
    assert client.find_or_create_calendar(TOKEN) == "s@group"
    assert len(sent) == 1
    assert sent[0].headers["Authorization"] == f"Bearer {TOKEN}"


def test_create_calendar_when_missing_or_list_forbidden():
    for list_response in (httpx.Response(200, json={"items": []}), httpx.Response(403)):
        responses = iter([list_response, httpx.Response(200, json={"id": "new@group"})])
        client, sent = make_client(lambda r: next(responses))
        assert client.find_or_create_calendar(TOKEN) == "new@group"
        assert sent[1].method == "POST" and json.loads(sent[1].content)["summary"] == "수행이"


# ---- 일정 넣기


def test_insert_event_without_reminders():
    client, sent = make_client(lambda r: httpx.Response(200, json={}))
    assert client.upsert_events(TOKEN, "s@group", [EVENT]) == 1
    request = sent[0]
    # 캘린더 ID의 '@'는 주소 안에서 인코딩되어야 한다.
    assert request.url.raw_path.decode().startswith("/calendar/v3/calendars/s%40group/events")
    body = json.loads(request.content)
    assert body["id"] == EVENT.event_id
    assert body["start"] == {"date": "2026-11-07"} and body["end"] == {"date": "2026-11-08"}
    assert body["reminders"] == {"useDefault": False, "overrides": []}


def test_existing_event_is_updated_not_duplicated():
    responses = iter([httpx.Response(409), httpx.Response(200, json={})])
    client, sent = make_client(lambda r: next(responses))
    client.upsert_events(TOKEN, "s@group", [EVENT])
    assert [r.method for r in sent] == ["POST", "PUT"]
    assert sent[1].url.path.endswith(f"/events/{EVENT.event_id}")


def test_expired_token_raises_auth_error():
    client, _ = make_client(lambda r: httpx.Response(401))
    with pytest.raises(CalendarAuthError):
        client.upsert_events(TOKEN, "s@group", [EVENT])


def test_server_error_raises_calendar_error_without_token():
    client, _ = make_client(lambda r: httpx.Response(500))
    with pytest.raises(CalendarError) as e:
        client.upsert_events(TOKEN, "s@group", [EVENT])
    assert TOKEN not in str(e.value)


# ---- 새 탭 → 원래 탭 토큰 넘기기


def test_handoff_passes_token_once():
    box = TokenHandoff()
    box.start("s1", "v1", now=0)
    assert box.take("s1", now=1) is None  # 아직 로그인 전
    assert box.pop_verifier("s1", now=2) == "v1"
    assert box.pop_verifier("s1", now=3) is None  # 같은 코드로 두 번 교환하지 못한다
    box.finish("s1", TOKEN, now=4)
    assert box.take("s1", now=5) == TOKEN
    assert box.take("s1", now=6) is None  # 꺼내면 바로 지운다


def test_handoff_unknown_or_expired_state():
    box = TokenHandoff()
    assert box.pop_verifier("nope", now=0) is None
    box.start("s1", "v1", now=0)
    assert box.pop_verifier("s1", now=HANDOFF_TTL_SECONDS + 1) is None
