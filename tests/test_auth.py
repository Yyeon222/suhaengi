"""회원가입·로그인 테스트. 실제 DB 대신 메모리 저장소를 쓴다."""
import pytest

from core.auth import (
    LOGIN_FAILED,
    AuthError,
    UsernameTakenError,
    hash_password,
    log_in,
    sign_up,
    signup_errors,
    update_profile,
    verify_password,
)
from core.schemas import UserProfile

WEEK = [60, 60, 60, 60, 60, 120, 120]


class MemoryStore:
    """core.auth.UserStore와 같은 기능을 dict로 흉내 낸다."""

    def __init__(self):
        self.rows: dict[str, tuple[UserProfile, str]] = {}

    def get(self, username):
        return self.rows.get(username)

    def create(self, profile, password_hash):
        if profile.username in self.rows:
            raise UsernameTakenError(profile.username)
        self.rows[profile.username] = (profile, password_hash)

    def update_profile(self, profile):
        _, password_hash = self.rows[profile.username]
        self.rows[profile.username] = (profile, password_hash)


# ---------------------------------------------------------------- 해시


def test_hash_verifies_only_the_right_password():
    stored = hash_password("correct horse")
    assert verify_password("correct horse", stored)
    assert not verify_password("correct horsE", stored)


def test_same_password_gives_different_hash_because_of_salt():
    assert hash_password("same-password") != hash_password("same-password")


def test_hash_does_not_contain_the_password():
    assert "secret123" not in hash_password("secret123")


@pytest.mark.parametrize("stored", ["", "plain-text", "md5$abc", "scrypt$16384$8$1$zz$zz", "scrypt$x$8$1$00$00"])
def test_broken_stored_value_is_false_not_crash(stored):
    assert verify_password("anything", stored) is False


# ---------------------------------------------------------------- 입력 검사


def test_signup_errors_collects_all_problems():
    errors = signup_errors("AB", "short", "different")
    assert len(errors) == 3


def test_password_must_differ_from_username():
    assert signup_errors("student01", "student01", "student01") == ["비밀번호를 아이디와 다르게 정해 주세요."]


def test_valid_signup_has_no_errors():
    assert signup_errors("student_01", "pass-word-1", "pass-word-1") == []


# ---------------------------------------------------------------- 가입·로그인


def test_sign_up_then_log_in():
    store = MemoryStore()
    profile = sign_up(store, "student01", "pass-word-1", "pass-word-1", 2, WEEK)
    assert profile == UserProfile(username="student01", grade=2, weekday_minutes=WEEK)
    assert log_in(store, "student01", "pass-word-1") == profile
    # 저장소에는 원문이 아니라 해시가 들어간다.
    assert store.rows["student01"][1] != "pass-word-1"


def test_username_is_trimmed_and_lowercased():
    store = MemoryStore()
    sign_up(store, "  Student01 ", "pass-word-1", "pass-word-1", 1, WEEK)
    assert log_in(store, "STUDENT01", "pass-word-1").username == "student01"


def test_duplicate_username_is_rejected():
    store = MemoryStore()
    sign_up(store, "student01", "pass-word-1", "pass-word-1", 1, WEEK)
    with pytest.raises(AuthError) as e:
        sign_up(store, "student01", "other-pass-2", "other-pass-2", 3, WEEK)
    assert e.value.messages == ["이미 사용 중인 아이디입니다."]


def test_wrong_password_and_unknown_user_give_same_message():
    store = MemoryStore()
    sign_up(store, "student01", "pass-word-1", "pass-word-1", 1, WEEK)
    with pytest.raises(AuthError) as wrong:
        log_in(store, "student01", "wrong-pass")
    with pytest.raises(AuthError) as unknown:
        log_in(store, "nobody99", "pass-word-1")
    assert wrong.value.messages == unknown.value.messages == [LOGIN_FAILED]


@pytest.mark.parametrize("grade, week", [(0, WEEK), (4, WEEK), (1, WEEK[:6]), (1, [-10] + WEEK[1:]), (1, [1500] + WEEK[1:])])
def test_bad_grade_or_minutes_rejected(grade, week):
    with pytest.raises(AuthError):
        sign_up(MemoryStore(), "student01", "pass-word-1", "pass-word-1", grade, week)


def test_update_profile_keeps_password():
    store = MemoryStore()
    sign_up(store, "student01", "pass-word-1", "pass-word-1", 1, WEEK)
    new_week = [30] * 7
    update_profile(store, "student01", 2, new_week)
    profile = log_in(store, "student01", "pass-word-1")
    assert (profile.grade, profile.weekday_minutes) == (2, new_week)
