"""Google Calendar API 호출. 구글 캘린더 호출은 이 파일에만 둔다.

user_store.py처럼 새 패키지 없이 이미 쓰는 httpx로 REST 주소를 직접 부른다.
- 권한 받기: OAuth 2.0 인가 코드 방식 + PKCE (아래 make_pkce 참고)
- 캘린더 찾기/만들기: GET /users/me/calendarList, POST /calendars
- 일정 넣기/고치기: POST /calendars/{id}/events, 이미 있으면(409) PUT /calendars/{id}/events/{eventId}

개인정보 원칙 (2026-11-06 사용자 결정)
- 권한은 가장 좁은 calendar.app.created를 쓴다. 수행이가 만든 캘린더에만 쓸 수 있고, 학생의 다른 일정은 읽지 못한다.
- 받은 토큰(access token)은 DB에 저장하지 않는다. 화면의 세션 메모리에만 두고, 1시간 뒤 만료되면 다시 연결한다.
  refresh token은 아예 요청하지 않는다(access_type=online). 오래 살아 있는 열쇠를 들고 있지 않기 위해서다.
- 일정에 알림을 붙이지 않는다(reminders.useDefault=false). PLAN.md의 '하지 않을 것: 알림 푸시'를 지킨다.
- 토큰과 client secret은 화면·로그·예외 문구에 절대 넣지 않는다.
"""
import base64
import hashlib
import os
import secrets
import threading
from datetime import timedelta
from typing import Optional
from urllib.parse import quote

import httpx

from core.schemas import CalendarEvent

AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
TOKEN_URL = "https://oauth2.googleapis.com/token"
API_BASE = "https://www.googleapis.com/calendar/v3"
SCOPE = "https://www.googleapis.com/auth/calendar.app.created"
CALENDAR_NAME = "수행이"
TIME_ZONE = "Asia/Seoul"
TIMEOUT_SECONDS = 10
# 구글 로그인 창에서 돌아오기까지 기다려 주는 시간. 그보다 오래된 '연결 대기'는 버린다.
HANDOFF_TTL_SECONDS = 600


class CalendarError(RuntimeError):
    """설정 누락이나 캘린더 통신 실패. 화면에는 '잠시 후 다시'만 보여주고 자세한 내용은 서버 로그에 남긴다."""


class CalendarAuthError(CalendarError):
    """토큰이 만료됐거나 권한이 없을 때. 화면에서 '다시 연결'을 안내하려고 따로 구분한다."""


def _setting(name: str) -> str:
    """환경 변수, 없으면 Streamlit secrets에서 읽는다. llm_client, user_store와 같은 순서다."""
    value = os.environ.get(name)
    if value:
        return value
    try:
        import streamlit as st

        return st.secrets[name]
    except Exception:
        raise CalendarError(f"{name}가 설정되지 않았습니다. .streamlit/secrets.toml 또는 환경 변수를 확인하세요.")


def make_pkce() -> tuple[str, str]:
    """PKCE용 (verifier, challenge) 한 쌍을 만든다.

    PKCE: 로그인을 시작한 쪽만 아는 무작위 값(verifier)의 해시(challenge)를 먼저 구글에 보내 두고,
    코드를 토큰으로 바꿀 때 원래 값을 보여준다. 중간에 코드를 가로챈 사람은 verifier를 몰라서 토큰을 받을 수 없다.
    """
    verifier = secrets.token_urlsafe(64)  # 86자. 규칙상 43~128자.
    digest = hashlib.sha256(verifier.encode("ascii")).digest()
    # base64url에서 끝의 '=' 채움 문자를 빼는 것이 PKCE 규칙이다.
    challenge = base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")
    return verifier, challenge


class TokenHandoff:
    """구글 로그인을 '새 탭'에서 하고, 받은 토큰을 원래 탭에 넘겨주는 서버 메모리 보관함.

    왜 필요한가: 같은 탭에서 구글로 갔다 돌아오면 Streamlit 세션이 새로 시작되어 확정한 안내문이 모두 사라진다.
    그래서 새 탭에서 로그인하고, 그 탭이 받은 토큰을 state(무작위 비밀 값) 이름표로 여기 잠깐 맡긴다.
    원래 탭은 자기가 만든 state를 알고 있으니 '연결 확인'을 누를 때 꺼내 간다. 꺼내면 바로 지운다.
    DB가 아니라 메모리라서 서버가 다시 시작되면 사라진다. 시간(now, 초)은 테스트를 위해 인자로 받는다.
    """

    def __init__(self) -> None:
        # Streamlit은 접속자마다 다른 스레드에서 실행되므로, 여러 탭이 동시에 건드려도 꼬이지 않게 잠근다.
        self._lock = threading.Lock()
        self._pending: dict[str, tuple[str, float]] = {}  # state → (verifier, 시작 시각)
        self._done: dict[str, tuple[str, float]] = {}     # state → (access token, 받은 시각)

    def _expire(self, now: float) -> None:
        for box in (self._pending, self._done):
            for state in [s for s, (_, t) in box.items() if now - t > HANDOFF_TTL_SECONDS]:
                del box[state]

    def start(self, state: str, verifier: str, now: float) -> None:
        with self._lock:
            self._expire(now)
            self._pending[state] = (verifier, now)

    def pop_verifier(self, state: str, now: float) -> Optional[str]:
        """콜백 탭이 쓴다. 한 번 꺼내면 지워서 같은 코드로 두 번 교환하지 못하게 한다."""
        with self._lock:
            self._expire(now)
            entry = self._pending.pop(state, None)
            return entry[0] if entry else None

    def finish(self, state: str, token: str, now: float) -> None:
        with self._lock:
            self._done[state] = (token, now)

    def take(self, state: str, now: float) -> Optional[str]:
        """원래 탭이 쓴다. 아직 로그인이 안 끝났으면 None."""
        with self._lock:
            self._expire(now)
            entry = self._done.pop(state, None)
            return entry[0] if entry else None


def _event_body(e: CalendarEvent) -> dict:
    # 스케줄러는 날짜만 정하므로 종일 일정이다. 끝 날짜는 다음 날(그날은 포함하지 않음)로 적는 것이 API 규칙이다.
    return {
        "id": e.event_id,
        "summary": e.summary,
        "description": e.description,
        "start": {"date": e.day.isoformat()},
        "end": {"date": (e.day + timedelta(days=1)).isoformat()},
        # 종일 일정이 '바쁨'으로 잡혀 다른 약속을 막지 않게 한다.
        "transparency": "transparent",
        "reminders": {"useDefault": False, "overrides": []},
        # 학생이 캘린더에서 지운 일정도 다시 보내면 되살아나게 한다. (지운 일정의 ID는 남아 있어서 409가 난다)
        "status": "confirmed",
    }


class GoogleCalendarClient:
    def __init__(self, client_id: str, client_secret: str, redirect_uri: str, client: httpx.Client | None = None):
        self._client_id = client_id
        self._client_secret = client_secret
        self._redirect_uri = redirect_uri
        # 테스트에서는 가짜 응답을 돌려주는 client를 넣는다. (실제 구글을 부르지 않기 위해)
        self._client = client or httpx.Client(timeout=TIMEOUT_SECONDS)

    @classmethod
    def from_settings(cls) -> "GoogleCalendarClient":
        return cls(_setting("GOOGLE_CLIENT_ID"), _setting("GOOGLE_CLIENT_SECRET"), _setting("GOOGLE_REDIRECT_URI"))

    def auth_url(self, state: str, code_challenge: str) -> str:
        """학생이 열 구글 로그인·권한 동의 주소."""
        params = {
            "client_id": self._client_id,
            "redirect_uri": self._redirect_uri,
            "response_type": "code",
            "scope": SCOPE,
            "state": state,
            "code_challenge": code_challenge,
            "code_challenge_method": "S256",
            "access_type": "online",
        }
        return str(httpx.URL(AUTH_URL, params=params))

    def exchange_code(self, code: str, verifier: str) -> str:
        """구글이 돌려준 인가 코드를 access token으로 바꾼다."""
        data = {
            "code": code,
            "client_id": self._client_id,
            "client_secret": self._client_secret,
            "redirect_uri": self._redirect_uri,
            "grant_type": "authorization_code",
            "code_verifier": verifier,
        }
        try:
            response = self._client.post(TOKEN_URL, data=data)
        except httpx.HTTPError as e:
            raise CalendarError(f"토큰 교환 연결 실패: {type(e).__name__}") from e
        if response.status_code != 200:
            # 응답 본문에는 오류 종류(error)만 꺼내 쓴다. 본문 전체를 남기지 않는다.
            try:
                reason = response.json().get("error", "")
            except ValueError:
                reason = ""
            raise CalendarAuthError(f"토큰 교환 실패: {response.status_code} {reason}")
        body = response.json()
        # 동의 화면에서 학생이 캘린더 권한 체크를 풀 수 있다. 그러면 토큰은 오지만 쓸 수 없으니 여기서 막는다.
        if SCOPE not in body.get("scope", "").split():
            raise CalendarAuthError("캘린더 권한이 허용되지 않았습니다.")
        return body["access_token"]

    def _request(self, method: str, path: str, token: str, ok: tuple[int, ...] = (200,), **kwargs) -> httpx.Response:
        try:
            response = self._client.request(
                method, f"{API_BASE}{path}", headers={"Authorization": f"Bearer {token}"}, **kwargs
            )
        except httpx.HTTPError as e:
            # 예외 문구에 주소·헤더가 섞일 수 있어 종류 이름만 남긴다.
            raise CalendarError(f"캘린더 연결 실패: {type(e).__name__}") from e
        if response.status_code in ok:
            return response
        if response.status_code == 401:
            raise CalendarAuthError("토큰이 만료되었거나 올바르지 않습니다.")
        raise CalendarError(f"캘린더 요청 실패: {method} {response.status_code}")

    def find_or_create_calendar(self, token: str) -> str:
        """'수행이' 캘린더의 ID를 돌려준다. 없으면 만든다. 다시 보낼 때 캘린더가 계속 늘어나지 않게 먼저 찾는다."""
        # 이 권한으로 목록을 못 읽는 경우(403)에도 멈추지 않고 새로 만든다.
        listed = self._request("GET", "/users/me/calendarList", token, ok=(200, 403), params={"minAccessRole": "owner"})
        if listed.status_code == 200:
            for item in listed.json().get("items", []):
                if item.get("summary") == CALENDAR_NAME:
                    return item["id"]
        created = self._request("POST", "/calendars", token, json={"summary": CALENDAR_NAME, "timeZone": TIME_ZONE})
        return created.json()["id"]

    def upsert_events(self, token: str, calendar_id: str, events: list[CalendarEvent]) -> int:
        """일정을 넣는다. 같은 ID가 이미 있으면(409) 내용을 고친다. 넣거나 고친 개수를 돌려준다."""
        # 캘린더 ID에는 '@'가 들어 있어서 주소에 넣을 때 인코딩한다.
        base = f"/calendars/{quote(calendar_id, safe='')}/events"
        for e in events:
            body = _event_body(e)
            inserted = self._request("POST", base, token, ok=(200, 409), json=body)
            if inserted.status_code == 409:
                self._request("PUT", f"{base}/{e.event_id}", token, json=body)
        return len(events)

    def export(self, token: str, events: list[CalendarEvent]) -> int:
        """화면이 부르는 한 가지 함수. 캘린더를 찾거나 만들고 일정을 넣는다."""
        return self.upsert_events(token, self.find_or_create_calendar(token), events)
