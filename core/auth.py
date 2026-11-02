"""회원가입·로그인 규칙과 비밀번호 해시.

비밀번호는 원문을 저장하지 않고 '해시'만 저장한다. 해시는 한쪽 방향으로만 계산되는 값이라,
DB가 유출되어도 원래 비밀번호를 바로 알 수 없다. 로그인할 때는 입력값을 같은 방법으로 해시해서 비교한다.

- scrypt: 일부러 느리고 메모리를 많이 쓰게 만든 해시. 빠른 해시(sha256)는 초당 수십억 번 대입해 볼 수 있어서 비밀번호에 쓰면 안 된다.
- 솔트(salt): 사용자마다 다른 무작위 값을 섞는다. 같은 비밀번호라도 해시가 달라져서, 미리 계산해 둔 표로 한꺼번에 풀 수 없다.
- 둘 다 파이썬 표준 라이브러리(hashlib, secrets)라서 새 패키지가 필요 없다.

저장소는 인자로 받는다(store). 그래서 테스트에서는 실제 DB 대신 메모리 저장소를 넣어 검증할 수 있다.
이 파일은 Streamlit도 httpx도 import하지 않는다.
"""
import hashlib
import hmac
import re
import secrets
from typing import Protocol

from pydantic import ValidationError

from core.schemas import UserProfile

# DB의 check 제약(username ~ '^[a-z0-9_]{4,20}$')과 같은 규칙. 둘 중 하나만 바꾸면 가입이 이상하게 실패한다.
USERNAME_PATTERN = re.compile(r"^[a-z0-9_]{4,20}$")
MIN_PASSWORD_LENGTH = 8
# 너무 긴 입력으로 해시 계산에 시간을 쓰게 만드는 공격을 막는 상한.
MAX_PASSWORD_LENGTH = 64

# scrypt 설정. n이 클수록 느려진다. 2**14는 로그인 한 번에 수십 ms, 메모리 16MB 정도다.
# 설정값을 해시 문자열에 함께 저장하므로, 나중에 값을 올려도 예전 해시를 그대로 확인할 수 있다.
SCRYPT_N = 2**14
SCRYPT_R = 8
SCRYPT_P = 1
SALT_BYTES = 16

# 아이디가 없는 경우와 비밀번호가 틀린 경우를 같은 문구로 알린다.
# 다르게 알리면 "이 아이디는 가입되어 있다"는 정보를 남에게 알려주게 된다.
LOGIN_FAILED = "아이디 또는 비밀번호가 맞지 않습니다."


class AuthError(ValueError):
    """가입·로그인을 할 수 없을 때 던진다. 사용자에게 보여줄 문구 목록을 담는다."""

    def __init__(self, messages: list[str]):
        super().__init__("; ".join(messages))
        self.messages = messages


class UsernameTakenError(Exception):
    """저장소가 '이미 있는 아이디'라고 알려줄 때 쓴다."""


class UserStore(Protocol):
    """회원 저장소가 갖춰야 할 기능. 실제 구현은 core/user_store.py, 테스트에서는 메모리 저장소."""

    def get(self, username: str) -> tuple[UserProfile, str] | None:
        """(프로필, 비밀번호 해시)를 돌려준다. 없으면 None."""
        ...

    def create(self, profile: UserProfile, password_hash: str) -> None:
        """새 회원을 저장한다. 아이디가 이미 있으면 UsernameTakenError."""
        ...

    def update_profile(self, profile: UserProfile) -> None:
        """학년과 공부 시간을 바꾼다. 비밀번호는 건드리지 않는다."""
        ...


# ---------------------------------------------------------------- 해시


def hash_password(password: str) -> str:
    """'scrypt$n$r$p$솔트$해시' 형식의 문자열을 돌려준다. 확인에 필요한 값을 한 칸에 모두 담는다."""
    salt = secrets.token_bytes(SALT_BYTES)
    digest = hashlib.scrypt(password.encode("utf-8"), salt=salt, n=SCRYPT_N, r=SCRYPT_R, p=SCRYPT_P)
    return f"scrypt${SCRYPT_N}${SCRYPT_R}${SCRYPT_P}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    """입력한 비밀번호가 저장된 해시와 맞는지 확인한다. 저장값이 망가져 있으면 False."""
    try:
        scheme, n, r, p, salt_hex, digest_hex = stored.split("$")
        if scheme != "scrypt":
            return False
        expected = bytes.fromhex(digest_hex)
        digest = hashlib.scrypt(
            password.encode("utf-8"), salt=bytes.fromhex(salt_hex), n=int(n), r=int(r), p=int(p), dklen=len(expected)
        )
    except (ValueError, TypeError):
        return False
    # ==로 비교하면 앞에서부터 다른 글자가 나오는 순간 멈춰서, 걸린 시간으로 정답을 추측할 수 있다.
    # compare_digest는 항상 끝까지 비교한다.
    return hmac.compare_digest(digest, expected)


# ---------------------------------------------------------------- 입력 검사


def signup_errors(username: str, password: str, password_confirm: str) -> list[str]:
    """회원가입 입력에서 고칠 곳을 모두 모아 돌려준다. 한 번에 다 알려줘야 여러 번 고쳐 보내지 않는다."""
    errors = []
    if not USERNAME_PATTERN.match(username):
        errors.append("아이디는 영어 소문자, 숫자, _ 로 4~20자여야 합니다.")
    if not MIN_PASSWORD_LENGTH <= len(password) <= MAX_PASSWORD_LENGTH:
        errors.append(f"비밀번호는 {MIN_PASSWORD_LENGTH}~{MAX_PASSWORD_LENGTH}자여야 합니다.")
    elif password == username:
        errors.append("비밀번호를 아이디와 다르게 정해 주세요.")
    if password != password_confirm:
        errors.append("비밀번호 확인이 일치하지 않습니다.")
    return errors


def _profile(username: str, grade: int, weekday_minutes: list[int]) -> UserProfile:
    try:
        return UserProfile(username=username, grade=grade, weekday_minutes=weekday_minutes)
    except ValidationError:
        raise AuthError(["학년은 1~3, 공부 시간은 요일마다 0~1440분이어야 합니다."])


# ---------------------------------------------------------------- 가입·로그인·프로필 수정


def sign_up(
    store: UserStore, username: str, password: str, password_confirm: str, grade: int, weekday_minutes: list[int]
) -> UserProfile:
    # 아이디 앞뒤 공백과 대문자는 사용자가 의도한 게 아닐 가능성이 커서 정리해 준다. 비밀번호는 그대로 둔다.
    username = username.strip().lower()
    errors = signup_errors(username, password, password_confirm)
    if errors:
        raise AuthError(errors)
    profile = _profile(username, grade, weekday_minutes)
    try:
        store.create(profile, hash_password(password))
    except UsernameTakenError:
        raise AuthError(["이미 사용 중인 아이디입니다."])
    return profile


def log_in(store: UserStore, username: str, password: str) -> UserProfile:
    found = store.get(username.strip().lower())
    if found is None or not verify_password(password, found[1]):
        raise AuthError([LOGIN_FAILED])
    return found[0]


def update_profile(store: UserStore, username: str, grade: int, weekday_minutes: list[int]) -> UserProfile:
    profile = _profile(username, grade, weekday_minutes)
    store.update_profile(profile)
    return profile
