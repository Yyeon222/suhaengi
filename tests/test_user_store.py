"""Supabase 저장소 테스트. httpx.MockTransport로 가짜 응답을 돌려줘서 실제 DB를 부르지 않는다."""
import json

import httpx
import pytest

from core.auth import UsernameTakenError
from core.schemas import UserProfile
from core.user_store import SupabaseUserStore, UserStoreError

URL = "https://example.supabase.co"
KEY = "test-secret-key"
PROFILE = UserProfile(username="student01", grade=2, weekday_minutes=[60] * 7)


def make_store(handler) -> tuple[SupabaseUserStore, list[httpx.Request]]:
    """handler(request) -> Response 로 응답을 정하고, 보낸 요청을 기록한다."""
    sent: list[httpx.Request] = []

    def record(request: httpx.Request) -> httpx.Response:
        sent.append(request)
        return handler(request)

    client = httpx.Client(transport=httpx.MockTransport(record))
    return SupabaseUserStore(URL, KEY, client=client), sent


def test_get_found():
    row = {"username": "student01", "password_hash": "scrypt$...", "grade": 2, "weekday_minutes": [60] * 7}
    store, sent = make_store(lambda r: httpx.Response(200, json=[row]))
    assert store.get("student01") == (PROFILE, "scrypt$...")
    request = sent[0]
    assert request.method == "GET"
    assert request.url.path == "/rest/v1/users"
    assert request.url.params["username"] == "eq.student01"
    assert request.headers["apikey"] == KEY


def test_get_not_found():
    store, _ = make_store(lambda r: httpx.Response(200, json=[]))
    assert store.get("nobody99") is None


def test_create_sends_hash_and_asks_minimal_return():
    store, sent = make_store(lambda r: httpx.Response(201))
    store.create(PROFILE, "scrypt$hash")
    body = json.loads(sent[0].content)
    assert body == {"username": "student01", "grade": 2, "weekday_minutes": [60] * 7, "password_hash": "scrypt$hash"}
    assert sent[0].headers["Prefer"] == "return=minimal"


def test_create_conflict_means_username_taken():
    store, _ = make_store(lambda r: httpx.Response(409, json={"code": "23505"}))
    with pytest.raises(UsernameTakenError):
        store.create(PROFILE, "scrypt$hash")


def test_update_does_not_send_password():
    store, sent = make_store(lambda r: httpx.Response(204))
    store.update_profile(PROFILE)
    assert sent[0].method == "PATCH"
    assert "password_hash" not in json.loads(sent[0].content)


def test_server_error_becomes_user_store_error():
    store, _ = make_store(lambda r: httpx.Response(500, text="boom"))
    with pytest.raises(UserStoreError):
        store.get("student01")


def test_network_error_message_has_no_key():
    def fail(request):
        raise httpx.ConnectError("connection refused", request=request)

    store, _ = make_store(fail)
    with pytest.raises(UserStoreError) as e:
        store.get("student01")
    assert KEY not in str(e.value)
