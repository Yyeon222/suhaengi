"""회원 DB(Supabase) 저장소. 회원 DB 호출은 이 파일에만 둔다.

Supabase는 표마다 REST 주소를 열어 준다(PostgREST). 그래서 새 패키지 없이 이미 쓰는 httpx로 부른다.
- 읽기: GET    /rest/v1/users?username=eq.<아이디>
- 쓰기: POST   /rest/v1/users
- 수정: PATCH  /rest/v1/users?username=eq.<아이디>

secret 키는 RLS(행 수준 보안)를 무시하고 표 전체에 접근하는 강한 키다. 그래서 서버(이 파일)에서만 쓰고,
화면이나 로그에 절대 내보내지 않는다. 표에는 RLS를 켜고 정책을 만들지 않아, 공개 키로는 아무것도 읽을 수 없다.
"""
import os
import sys

import httpx
from pydantic import ValidationError

from core.auth import UsernameTakenError
from core.schemas import UserProfile

TABLE = "users"
# DB가 응답하지 않을 때 화면이 오래 멈추지 않게 한다.
TIMEOUT_SECONDS = 10


class UserStoreError(RuntimeError):
    """설정 누락이나 DB 통신 실패. 화면에는 '잠시 후 다시'만 보여주고 자세한 내용은 서버 로그에 남긴다."""


def _setting(name: str) -> str:
    """환경 변수, 없으면 Streamlit secrets에서 읽는다. llm_client의 키 읽기와 같은 순서다."""
    value = os.environ.get(name)
    if value:
        return value
    try:
        import streamlit as st

        return st.secrets[name]
    except Exception:
        raise UserStoreError(f"{name}가 설정되지 않았습니다. .streamlit/secrets.toml 또는 환경 변수를 확인하세요.")


class SupabaseUserStore:
    def __init__(self, url: str, secret_key: str, client: httpx.Client | None = None):
        self._base = f"{url.rstrip('/')}/rest/v1/{TABLE}"
        # 새 방식의 secret 키(sb_secret_...)는 apikey 헤더로만 보낸다.
        self._headers = {"apikey": secret_key, "Content-Type": "application/json"}
        # 테스트에서는 가짜 응답을 돌려주는 client를 넣는다. (실제 DB를 부르지 않기 위해)
        self._client = client or httpx.Client(timeout=TIMEOUT_SECONDS)

    @classmethod
    def from_settings(cls) -> "SupabaseUserStore":
        return cls(_setting("SUPABASE_URL"), _setting("SUPABASE_SECRET_KEY"))

    def _request(self, method: str, extra_headers: dict | None = None, **kwargs) -> httpx.Response:
        try:
            return self._client.request(method, self._base, headers={**self._headers, **(extra_headers or {})}, **kwargs)
        except httpx.HTTPError as e:
            # 예외 문구에 주소·헤더가 섞일 수 있어 종류 이름만 남긴다.
            raise UserStoreError(f"DB 연결 실패: {type(e).__name__}") from e

    def _fail(self, response: httpx.Response, action: str) -> UserStoreError:
        # 응답 본문에는 DB 내부 정보가 있을 수 있어 화면에는 보내지 않고 서버 로그에만 남긴다. 키는 본문에 없다.
        print(f"[회원 DB] {action} 실패: {response.status_code} {response.text[:300]}", file=sys.stderr)
        return UserStoreError(f"{action} 실패 ({response.status_code})")

    def get(self, username: str) -> tuple[UserProfile, str] | None:
        # params로 넘기면 httpx가 주소에 맞게 인코딩한다. 직접 문자열을 이어 붙이면 특수문자로 조건이 바뀔 수 있다.
        response = self._request(
            "GET", params={"username": f"eq.{username}", "select": "username,password_hash,grade,weekday_minutes"}
        )
        if response.status_code != 200:
            raise self._fail(response, "회원 조회")
        rows = response.json()
        if not rows:
            return None
        row = rows[0]
        try:
            profile = UserProfile(username=row["username"], grade=row["grade"], weekday_minutes=row["weekday_minutes"])
        except (KeyError, ValidationError) as e:
            raise UserStoreError("DB의 회원 정보 형식이 맞지 않습니다.") from e
        return profile, row["password_hash"]

    def create(self, profile: UserProfile, password_hash: str) -> None:
        response = self._request(
            "POST",
            # return=minimal: 저장한 행(비밀번호 해시 포함)을 응답으로 되돌려 받지 않는다.
            extra_headers={"Prefer": "return=minimal"},
            json={**profile.model_dump(), "password_hash": password_hash},
        )
        # 409: 기본 키(username)가 겹침 = 이미 있는 아이디. 동시에 같은 아이디로 가입해도 DB가 하나만 받아 준다.
        if response.status_code == 409:
            raise UsernameTakenError(profile.username)
        if response.status_code not in (200, 201, 204):
            raise self._fail(response, "회원 가입")

    def update_profile(self, profile: UserProfile) -> None:
        response = self._request(
            "PATCH",
            params={"username": f"eq.{profile.username}"},
            json={"grade": profile.grade, "weekday_minutes": profile.weekday_minutes},
        )
        if response.status_code not in (200, 204):
            raise self._fail(response, "프로필 저장")
