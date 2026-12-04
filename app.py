"""수행이 화면: 로그인 → PDF 업로드 → 추출 → 확인·수정 → 확정 → 준비 작업 분해 → 일정 배치.

이 파일에는 Streamlit 호출과 배치만 둔다.
값 검사와 변환은 core/handout_form.py, core/tasks.py, 날짜 배치는 core/scheduler.py의 함수가 하고,
AI 호출은 core/llm_client.py가 한다. 회원가입·로그인 규칙은 core/auth.py, 회원 DB는 core/user_store.py가 맡는다.
"""
import html
import secrets
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pandas as pd
import streamlit as st

from core.auth import AuthError, log_in, sign_up, update_profile
from core.calendar_client import CalendarAuthError, CalendarError, GoogleCalendarClient, TokenHandoff, make_pkce
from core.calendar_export import plan_events, schedule_to_ics
from core.handout_form import (
    MAX_ANALYSES_PER_SESSION,
    HandoutFormError,
    build_handout,
    check_pdf_signature,
    check_upload_size,
    label_for,
    parse_due_date,
    remaining_analyses,
    rubric_points_warning,
    rubric_to_rows,
)
from core.llm_client import ApiKeyError, ServerBusyError, decompose_handout, extract_handout
from core.scheduler import WEEKDAY_NAMES, daily_load, day_label, items_by_day, schedule_tasks
from core.tasks import TaskFormError, build_tasks, task_warnings, tasks_to_rows, total_minutes
from core.user_store import SupabaseUserStore, UserStoreError

# 이모지 대신 Material 아이콘을 쓴다. 운영체제마다 이모지 모양이 달라 화면 인상이 흔들리기 때문. (docs/DESIGN.md)
# layout="wide": 기본(가운데 736px)은 넓은 화면에서 양옆이 비고 표가 좁아진다. 넓게 열되 최대 폭은 styles/app.css가 제한한다.
st.set_page_config(page_title="수행이", page_icon=":material/edit_note:", layout="wide")

# 화면 스타일은 styles/ 폴더의 CSS 두 개에 있다. 색·글꼴 값은 tokens.css에만, 규칙은 app.css에만 둔다.
# 파일을 읽어 <style>로 넣는 이유: Streamlit은 로컬 CSS 파일을 직접 연결하는 기능이 없기 때문.
# st.html은 <style>만 있는 내용을 버려서 st.markdown을 쓴다. 빈 줄이 있으면 마크다운이 HTML 블록을 거기서 끊어
# 나머지 CSS를 글자로 보여주므로, 빈 줄을 빼고 넣는다. (내용은 우리 파일뿐이라 unsafe_allow_html을 써도 안전하다)
STYLE_DIR = Path(__file__).parent / "styles"
_css_lines = [line for name in ("tokens.css", "app.css")
              for line in (STYLE_DIR / name).read_text(encoding="utf-8").splitlines() if line.strip()]
st.markdown("<style>\n" + "\n".join(_css_lines) + "\n</style>", unsafe_allow_html=True)

# 배포 서버(Streamlit Cloud)는 UTC 시계라서, 그냥 date.today()를 쓰면 한국 밤 0~9시에 '어제'가 된다.
# 한국은 서머타임이 없어 +9시간 고정으로 충분하다. (zoneinfo는 Windows에서 tzdata 패키지가 더 필요해서 피함)
KST = timezone(timedelta(hours=9))
# 요일별 가용 시간 기본값(분). 학기 중 평일 1시간, 주말 2시간을 가정했다. 회원가입 화면의 처음 값으로 쓴다.
DEFAULT_WEEKDAY_MINUTES = [60, 60, 60, 60, 60, 120, 120]

# Streamlit은 버튼을 누를 때마다 파일 전체를 위에서부터 다시 실행한다.
# 그래서 실행 사이에 유지해야 하는 값은 session_state에 둔다. (브라우저 탭이 닫히면 사라짐 = 서버에 영구 저장 안 함)
st.session_state.setdefault("handouts", [])        # 확정된 수행평가 목록
st.session_state.setdefault("analysis_count", 0)   # 이번 세션에서 분석한 횟수
st.session_state.setdefault("draft", None)         # 확인 대기 중인 추출 결과(Handout)
st.session_state.setdefault("draft_id", 0)         # 새 결과가 오면 폼 칸을 새로 그리기 위한 번호
st.session_state.setdefault("flash", None)         # 확정 직후 보여줄 안내 문구
st.session_state.setdefault("flash_warning", None) # 확정은 됐지만 다시 볼 만한 점(배점 합 불일치 등)
st.session_state.setdefault("flash_error", None)   # 분석 실패 문구 (rerun 뒤에 보여주기 위해 보관)
st.session_state.setdefault("task_drafts", {})     # 수행평가 번호 → 확인 대기 중인 준비 작업 목록
st.session_state.setdefault("task_lists", {})      # 수행평가 번호 → 확정된 준비 작업 목록
st.session_state.setdefault("task_draft_id", 0)    # 새 작업 결과가 오면 표를 새로 그리기 위한 번호
st.session_state.setdefault("user", None)          # 로그인한 학생의 UserProfile (비밀번호 해시는 담지 않음)
st.session_state.setdefault("calendar_state", None)  # 구글 캘린더 연결을 시작할 때 만든 무작위 이름표
st.session_state.setdefault("calendar_token", None)  # 구글 캘린더 access token. DB에 저장하지 않고 여기에만 둔다
st.session_state.setdefault("calendar_auth_url", None)  # 새 탭에서 열 구글 로그인 주소
st.session_state.setdefault("privacy_confirmed_file_id", None)  # 개인정보 확인을 마친 파일의 업로드 id
st.session_state.setdefault("uploader_id", 0)      # 올린 파일을 비울 때 업로더를 새로 그리기 위한 번호

DB_ERROR = "회원 정보를 불러오거나 저장하지 못했습니다. 잠시 후 다시 시도해 주세요."


@st.cache_resource
def get_user_store() -> SupabaseUserStore:
    # 연결 객체를 매 실행마다 새로 만들지 않고 서버에서 하나를 같이 쓴다. (설정이 없으면 예외가 나고 캐시되지 않음)
    return SupabaseUserStore.from_settings()


@st.cache_resource
def get_token_handoff() -> TokenHandoff:
    # 모든 접속자가 같은 보관함 하나를 쓴다. 그래야 새 탭(콜백)이 맡긴 토큰을 원래 탭이 꺼낼 수 있다.
    return TokenHandoff()


def get_calendar_client() -> GoogleCalendarClient | None:
    """구글 설정이 없으면 None. 그때는 캘린더 연결 버튼을 숨기고 .ics 파일만 보여준다."""
    try:
        return GoogleCalendarClient.from_settings()
    except CalendarError:
        return None


def handle_calendar_callback() -> None:
    """구글 로그인을 마친 '새 탭'이 여기로 돌아온다. 토큰을 받아 보관함에 맡기고 이 탭은 닫으라고 안내한다.

    이 탭은 수행이 로그인 전이라서, 로그인 화면보다 먼저 처리하고 멈춘다.
    """
    params = st.query_params
    state = params.get("state")
    code = params.get("code")
    st.query_params.clear()  # 주소창에 코드가 남지 않게 지운다.
    handoff = get_token_handoff()
    verifier = handoff.pop_verifier(state, time.time()) if state else None
    client = get_calendar_client()
    if code is None or verifier is None or client is None:
        # 학생이 동의 화면에서 취소했거나(error=access_denied), 너무 오래 걸려 대기가 지워진 경우.
        st.warning("구글 캘린더 연결이 취소되었거나 시간이 지났습니다. 원래 탭에서 다시 시도해 주세요.")
        st.stop()
    try:
        token = client.exchange_code(code, verifier)
    except CalendarError as e:
        st.error("구글 캘린더 연결에 실패했습니다. 원래 탭에서 다시 시도해 주세요.")
        print(f"[캘린더] {e}", file=sys.stderr)
        st.stop()
    handoff.finish(state, token, time.time())
    st.success("구글 캘린더가 연결됐어요. 이 탭을 닫고, 원래 탭에서 '연결 확인'을 눌러 주세요.")
    st.stop()


def show_calendar_export(events) -> None:
    """구글 캘린더 연결과 보내기. 연결 → (새 탭에서 로그인) → 연결 확인 → 보내기 순서로 버튼이 바뀐다."""
    client = get_calendar_client()
    if client is None:
        return
    token = st.session_state["calendar_token"]
    if token is None:
        state = st.session_state["calendar_state"]
        if state is None:
            if st.button("구글 캘린더 연결하기"):
                state = secrets.token_urlsafe(32)
                verifier, challenge = make_pkce()
                get_token_handoff().start(state, verifier, time.time())
                # verifier는 보관함에만 두고, 세션에는 이름표(state)와 로그인 주소만 남긴다.
                st.session_state["calendar_state"] = state
                st.session_state["calendar_auth_url"] = client.auth_url(state, challenge)
                st.rerun()
            st.caption("'수행이' 캘린더를 새로 만들어 그 안에만 일정을 넣어요. 다른 일정은 읽지 않습니다.")
            return
        # link_button은 새 탭으로 열린다. 이 탭은 그대로 남아서 확정한 안내문이 사라지지 않는다.
        st.link_button("구글 로그인 창 열기 (새 탭)", st.session_state["calendar_auth_url"])
        if st.button("연결 확인"):
            token = get_token_handoff().take(state, time.time())
            if token is None:
                st.warning("아직 연결되지 않았어요. 새 탭에서 구글 로그인과 권한 허용을 마쳤는지 확인해 주세요.")
            else:
                st.session_state["calendar_token"] = token
                st.session_state["calendar_state"] = None
                st.rerun()
        return

    if st.button(f"구글 캘린더로 일정 {len(events)}개 보내기", type="primary"):
        try:
            with st.spinner("구글 캘린더에 넣는 중입니다..."):
                count = client.export(token, events)
        except CalendarAuthError as e:
            # 토큰은 1시간이면 만료된다. 지우고 다시 연결하게 한다.
            st.session_state["calendar_token"] = None
            st.warning("구글 캘린더 연결이 만료됐어요. 다시 연결해 주세요.")
            print(f"[캘린더] {e}", file=sys.stderr)
        except CalendarError as e:
            st.error("구글 캘린더에 넣지 못했습니다. 잠시 후 다시 시도해 주세요.")
            print(f"[캘린더] {e}", file=sys.stderr)
        else:
            st.success(f"'수행이' 캘린더에 일정 {count}개를 넣었어요. 다시 보내면 겹치지 않고 고쳐집니다.")


def weekday_inputs(key_prefix: str, defaults: list[int]) -> list[int]:
    """월~일 가용 시간 입력칸 7개. 회원가입, 프로필 수정, 준비 일정에서 같은 모양으로 쓴다."""
    columns = st.columns(7)
    return [
        int(col.number_input(f"{name}(분)", min_value=0, max_value=1440, step=10, value=default, key=f"{key_prefix}_{n}"))
        for n, (col, name, default) in enumerate(zip(columns, WEEKDAY_NAMES, defaults))
    ]


def run_user_action(action, success_message: str) -> None:
    """가입·로그인·프로필 저장을 실행하고, 성공하면 로그인 상태로 바꿔 화면을 다시 그린다."""
    try:
        profile = action(get_user_store())
    except AuthError as e:
        for message in e.messages:
            st.error(message)
    except UserStoreError as e:
        # 자세한 원인은 서버 로그에만 남긴다. (키 값은 e에 들어 있지 않음)
        st.error(DB_ERROR)
        print(f"[회원 DB] {e}", file=sys.stderr)
    else:
        st.session_state["user"] = profile
        st.session_state["flash"] = success_message
        st.rerun()


def show_login() -> None:
    # 넓은 화면에서 입력칸이 끝까지 늘어나면 읽기 어렵다. 제목과 같은 왼쪽 선에 맞춰 좁은 칸 하나에만 둔다.
    col_form, _ = st.columns([3, 2])
    # key를 준 container에는 'st-key-login_card' 이름표가 붙는다. styles/app.css가 이 칸을 카드지 모양으로 그린다.
    with col_form, st.container(key="login_card"):
        show_login_tabs()


def show_login_tabs() -> None:
    tab_login, tab_signup = st.tabs(["로그인", "회원가입"])
    with tab_login:
        with st.form("login_form"):
            username = st.text_input("아이디")
            password = st.text_input("비밀번호", type="password")
            submitted = st.form_submit_button("로그인", type="primary")
        if submitted:
            run_user_action(lambda store: log_in(store, username, password), "로그인했습니다.")

    with tab_signup:
        st.caption("이름·이메일은 받지 않습니다. 그래서 비밀번호를 잊으면 찾을 수 없어요. 다른 사이트와 같은 비밀번호는 쓰지 마세요.")
        with st.form("signup_form"):
            username = st.text_input("아이디 (영어 소문자·숫자·_ 4~20자)")
            password = st.text_input("비밀번호 (8자 이상)", type="password")
            password_confirm = st.text_input("비밀번호 확인", type="password")
            grade = st.selectbox("학년", [1, 2, 3], format_func=lambda g: f"고{g}")
            st.markdown("**요일별로 수행평가 준비에 쓸 수 있는 시간**")
            weekday_minutes = weekday_inputs("signup_minutes", DEFAULT_WEEKDAY_MINUTES)
            submitted = st.form_submit_button("가입하기", type="primary")
        if submitted:
            run_user_action(
                lambda store: sign_up(store, username, password, password_confirm, grade, weekday_minutes),
                "가입했습니다. 환영해요!",
            )


def show_account_sidebar(user) -> None:
    with st.sidebar:
        st.markdown(f"**{user.username}**")
        st.caption(f"고{user.grade}")
        with st.expander("프로필 수정"):
            with st.form("profile_form"):
                grade = st.selectbox("학년", [1, 2, 3], index=user.grade - 1, format_func=lambda g: f"고{g}")
                # 사이드바는 좁아서 7칸을 한 줄에 두지 않고 세로로 놓는다.
                weekday_minutes = [
                    int(st.number_input(f"{name}(분)", min_value=0, max_value=1440, step=10,
                                        value=user.weekday_minutes[n], key=f"profile_minutes_{n}"))
                    for n, name in enumerate(WEEKDAY_NAMES)
                ]
                saved = st.form_submit_button("저장")
            if saved:
                # 준비 일정의 입력칸은 key로 값을 기억하므로, 지워야 새 프로필 값으로 다시 채워진다.
                for n in range(7):
                    st.session_state.pop(f"weekday_minutes_{n}", None)
                run_user_action(
                    lambda store: update_profile(store, user.username, grade, weekday_minutes), "프로필을 저장했습니다."
                )
        if st.button("로그아웃"):
            # 분석 결과까지 모두 지운다. 공용 컴퓨터에서 다음 사람이 보지 못하게 하려고.
            st.session_state.clear()
            st.rerun()


def show_handout_heading(h) -> None:
    """수행평가 머리. 이름, 남은 일수, 총점을 잉크 선으로 나눈 칸에 나란히 둔다. 숫자는 제목만큼 크게."""
    days_left = (parse_due_date(h.due_date) - today).days
    st.html(handout_head_html(h, days_left))


def handout_head_html(h, days_left: int) -> str:
    """수행평가 머리 칸. 모양은 styles/app.css의 .handout-head 규칙.

    과목과 이름은 AI가 안내문에서 읽은 글(학생이 고칠 수는 있음)이라 html.escape로 넣는다. (구조 규칙 6번)
    """
    cells = [
        f"<div class='head-cell head-name'><span class='head-label'>{html.escape(h.subject)}</span>"
        f"<span class='head-title'>{html.escape(h.title)}</span></div>",
        f"<div class='head-cell'><span class='head-label'>마감까지</span><span class='head-number'>{days_left}일</span></div>",
    ]
    if h.total_points is not None:
        cells.append(
            f"<div class='head-cell'><span class='head-label'>총점</span>"
            f"<span class='head-number'>{h.total_points:g}점</span></div>"
        )
    return f"<div class='handout-head'>{''.join(cells)}</div>"


STEP_NAMES = ["안내문 올리기", "읽은 내용 확인", "할 일 나누기", "날짜별 계획"]


def progress_strip_html(has_draft: bool, has_handouts: bool, has_tasks: bool) -> str:
    """맨 위 단계 줄: 네 단계 중 지금 할 단계만 파랗게 칠하고, 앞 단계에는 '끝'을 붙인다.

    순서: 확인할 결과가 있으면 그것부터(새 안내문을 확인하는 중), 다음은 계획, 할 일, 처음.
    단계 이름은 아래 단계 제목과 같은 글이다. 화면에 없는 내용을 새로 만들지 않는다.
    """
    if has_draft:
        current = 1
    elif has_tasks:
        current = 3
    elif has_handouts:
        current = 2
    else:
        current = 0
    cells = []
    for n, name in enumerate(STEP_NAMES):
        # 단계 줄은 네 칸이 항상 다 보이므로 번호를 붙여도 '1, 3, 4'처럼 비지 않는다. (아래 단계 제목에는 번호를 안 붙인다)
        num = f"<span class='step-num' aria-hidden='true'>{n + 1}</span>"
        if n < current:
            cells.append(f"<li class='step is-done'>{num}<span class='step-name'>{name}</span><span class='step-state'>끝</span></li>")
        elif n == current:
            cells.append(
                f"<li class='step is-current' aria-current='step'>{num}<span class='step-name'>{name}</span>"
                f"<span class='step-state'>지금</span></li>"
            )
        else:
            cells.append(f"<li class='step'>{num}<span class='step-name'>{name}</span></li>")
    return f"<ol class='steps' aria-label='진행 단계'>{''.join(cells)}</ol>"


def show_rubric_map(h) -> None:
    """배점 지도: 채점 기준을 배점 크기 막대로 보여준다. 화면에서 유일하게 강하게 강조하는 곳이다.

    학생이 채점 기준표에 형광펜을 긋는 모습을 옮겼다. 가장 배점 큰 기준만 형광펜 노랑, 나머지는 옅은 남색.
    예전에는 st.bar_chart였는데, 차트 위에서 마우스 휠을 굴리면 페이지가 내려가지 않고 차트가 확대됐다.
    그래서 날짜별 장부처럼 HTML 막대로 바꿨다. 색은 styles/app.css가 정하므로 여기에는 색 값이 없다.
    """
    scored = sorted((item for item in h.rubric if item.points), key=lambda item: item.points, reverse=True)
    if not scored:
        return
    top = scored[0]
    st.markdown(f"가장 큰 건 **{top.criterion}**({top.points:g}점)이에요. 여기부터 챙기세요.")
    st.html(rubric_map_html(scored))


def rubric_map_html(scored) -> str:
    """배점이 큰 순서로 정렬된 채점 기준을 막대 목록으로 만든다. 가장 큰 배점을 막대 100%로 둔다.

    기준 이름은 AI가 안내문에서 읽은 글이라 믿을 수 없어서 html.escape로 넣는다. (구조 규칙 6번)
    """
    top_points = scored[0].points
    rows = []
    for n, item in enumerate(scored):
        width = round(item.points / top_points * 100)
        rows.append(
            f"<li class='rubric-row{' is-top' if n == 0 else ''}'>"
            f"<span class='rubric-name'>{html.escape(item.criterion)}</span>"
            f"<span class='rubric-bar'><span style='width:{width}%'></span></span>"
            f"<span class='rubric-points'>{item.points:g}점</span></li>"
        )
    return f"<ol class='rubric-map' aria-label='배점 지도'>{''.join(rows)}</ol>"


def day_ledger_html(by_day, loads, weekday_minutes: list[int]) -> str:
    """날짜별 장부: 한 줄에 날짜, 그날 할 일, 하루 부담(분과 막대)을 둔다. 모양은 styles/app.css의 .ledger 규칙.

    할 일 제목은 AI가 안내문에서 만든 글이라 믿을 수 없다. html.escape로 태그를 글자로 바꿔서 넣는다.
    (escape를 빼면 안내문에 숨긴 <script> 같은 글이 화면에서 실행될 수 있다)
    """
    rows = []
    for day, items in by_day.items():
        used = sum(it.task.est_minutes for it in items)
        percent = round(loads[day] * 100)
        # 80% 이상인 날만 빨간 펜으로 짚어 준다. 경고 색을 한 화면에 몇 군데로 줄이기 위해 기준을 높게 잡았다.
        tight = loads[day] >= 0.8
        tasks = "".join(
            f"<li>{html.escape(it.task.title)} <span class='ledger-min'>{it.task.est_minutes}분</span>"
            f"<span class='ledger-source'>{html.escape(it.handout_title)}</span></li>"
            for it in items
        )
        flag = "<span class='ledger-flag'>빠듯해요</span>" if tight else ""
        rows.append(
            f"<li class='ledger-day{' is-tight' if tight else ''}'>"
            f"<div class='ledger-date'>{day_label(day)}</div>"
            f"<ul class='ledger-tasks'>{tasks}</ul>"
            f"<div class='ledger-load'><span class='ledger-figure'>{used} / {weekday_minutes[day.weekday()]}분</span>"
            # 부담이 100%를 넘을 수는 없지만(스케줄러가 막는다), 막대가 칸 밖으로 나가지 않게 한 번 더 자른다.
            f"<span class='ledger-bar'><span style='width:{min(percent, 100)}%'></span></span>"
            f"하루 부담 {percent}% {flag}</div></li>"
        )
    return f"<ol class='ledger' aria-label='날짜별 계획'>{''.join(rows)}</ol>"


def run_ai_call(call, failure_message: str, log_label: str):
    """AI 호출 하나를 실행하고, 실패하면 화면 문구와 사용 횟수를 정리한다. 성공하면 결과를, 실패하면 None을 돌려준다.

    분석과 분해가 같은 오류 처리를 쓰도록 한곳에 모았다.
    오류 문구는 st.error로 바로 띄우지 않고 session_state에 담는다.
    호출 뒤 st.rerun()이 화면을 처음부터 다시 그리면서, 바로 띄운 메시지는 지워지기 때문이다.
    """
    counts_as_used = True  # 실패해도 API 요청은 나갔을 수 있으므로 기본은 횟수에 포함한다.
    try:
        return call()
    except ApiKeyError as e:
        # 사용자가 아니라 앱 설정 문제이므로 그렇게 알려준다. 키 값은 절대 출력하지 않는다.
        st.session_state["flash_error"] = "AI 서비스 설정(API 키)에 문제가 있습니다. 앱 관리자에게 알려주세요."
        print(f"[{log_label}] 키 설정 오류: {e}", file=sys.stderr)
    except ServerBusyError as e:
        # 서버 사정으로 결과를 못 받았는데 횟수까지 잃으면 사용자는 아무것도 못 하게 된다. 그래서 빼 준다.
        counts_as_used = False
        st.session_state["flash_error"] = (
            "AI 서버가 지금 붐비거나 응답이 늦습니다. 몇 분 뒤에 다시 시도해 주세요. (이번 시도는 횟수에서 빼지 않았어요)"
        )
        print(f"[{log_label}] 서버 혼잡: {e}", file=sys.stderr)
    except Exception:
        # 원본 오류 문구에는 내부 정보가 섞일 수 있어 화면에는 보여주지 않는다.
        # 대신 개발자가 원인을 찾을 수 있도록 터미널(서버 로그)에만 자세히 남긴다.
        st.session_state["flash_error"] = failure_message
        print(f"[{log_label}] AI 호출 오류:", file=sys.stderr)
        traceback.print_exc()
    finally:
        if counts_as_used:
            st.session_state["analysis_count"] += 1
    return None


# X·바깥 클릭으로 닫히면 확인도 취소도 아닌 채 '분석하기'만 잠겨 있게 되므로, 버튼으로만 닫게 한다.
@st.dialog("올리기 전에 확인해 주세요", dismissible=False)
def confirm_privacy_dialog(file_id: str) -> None:
    st.markdown(
        "안내문에 **이름, 학번, 연락처, 선생님 성함** 같은 개인정보가 남아 있지 않나요?\n\n"
        "이 PDF는 분석을 위해 무료 AI 서비스로 전달되고, 입력 내용이 서비스 개선에 쓰일 수 있습니다."
    )
    col_ok, col_cancel = st.columns(2)
    if col_ok.button("확인했어요", type="primary", width="stretch"):
        # 파일 이름이 아니라 업로드 id로 기억한다: 같은 이름의 다른 파일도 다시 확인받게 하려고.
        st.session_state["privacy_confirmed_file_id"] = file_id
        st.rerun()  # 앱 전체를 다시 실행해야 팝업이 닫힌다
    if col_cancel.button("다른 파일 올리기", width="stretch"):
        # Streamlit에는 업로더를 코드로 비우는 기능이 없어서, key를 바꿔 새 위젯으로 만든다.
        st.session_state["uploader_id"] += 1
        st.rerun()


st.title("수행이")
st.markdown("안내문 PDF를 올리면 채점 기준을 읽고, 마감까지 할 일을 날짜별로 나눠 드려요.")

# 구글 로그인을 마치고 돌아온 새 탭이면, 수행이 로그인 화면보다 먼저 처리하고 멈춘다.
if "state" in st.query_params:
    handle_calendar_callback()

if st.session_state["user"] is None:
    show_login()
    st.stop()  # 로그인 전에는 아래 화면을 그리지 않는다.
show_account_sidebar(st.session_state["user"])
# 남은 일수 계산과 4단계 배치가 같은 '오늘'을 쓰도록 한 번만 구한다.
today = datetime.now(KST).date()

st.html(progress_strip_html(
    st.session_state["draft"] is not None, bool(st.session_state["handouts"]), bool(st.session_state["task_lists"])
))

if st.session_state["flash"]:
    st.success(st.session_state["flash"])
    st.session_state["flash"] = None
if st.session_state["flash_warning"]:
    st.warning(st.session_state["flash_warning"])
    st.session_state["flash_warning"] = None

# ---------------- 1. 업로드와 분석 ----------------
# 단계 제목에 번호를 붙이지 않는다: 확정하면 2단계가 사라져 '1, 3, 4'로 보였기 때문.
st.subheader("안내문 올리기")
remaining = remaining_analyses(st.session_state["analysis_count"])

# 넓은 화면에서는 왼쪽에 파일 칸과 버튼, 오른쪽에 남은 횟수를 큰 숫자로 둔다. ("숫자가 주인공" 원칙)
# key를 준 container는 HTML에 'st-key-<key>' 이름표가 붙는다. styles/app.css가 이 이름표로 칸에 선을 긋는다.
with st.container(key="sheet_upload"):
    col_upload, col_quota = st.columns([2, 1], gap=None)
    col_quota.metric("이번 접속에서 남은 분석", f"{remaining}번")
    col_quota.caption(f"최대 {MAX_ANALYSES_PER_SESSION}번까지 분석할 수 있어요.")

    with col_upload:
        uploaded = st.file_uploader(
            "수행평가 안내문 PDF", type=["pdf"], key=f"handout_pdf_{st.session_state['uploader_id']}"
        )
        upload_error = check_upload_size(uploaded.size) if uploaded else None
        # 크기가 괜찮을 때만 내용을 확인한다. (진짜 PDF인지 = 맨 앞 바이트 검사)
        if uploaded and upload_error is None:
            upload_error = check_pdf_signature(uploaded.getvalue())
        if upload_error:
            st.error(upload_error)

        # 확인 전에는 버튼을 잠근다. PDF가 AI로 넘어가는 길은 '분석하기' 하나뿐이라 여기만 막으면 된다.
        privacy_ok = uploaded is not None and st.session_state["privacy_confirmed_file_id"] == uploaded.file_id
        if uploaded and upload_error is None and not privacy_ok:
            confirm_privacy_dialog(uploaded.file_id)

        can_analyze = uploaded is not None and upload_error is None and remaining > 0 and privacy_ok
        if remaining == 0:
            st.warning("이번 세션의 분석 횟수를 모두 사용했습니다.")

    # 패널 아래 띠: 왼쪽에 개인정보 안내, 오른쪽에 이 패널의 유일한 행동(분석하기).
    # 고급 대시보드(Linear, Vercel)의 설정 카드처럼 '읽을 것'과 '누를 것'을 한 줄에 둔다. 누르기 직전에 안내가 보이게.
    col_note, col_action = st.container(key="panel_foot_upload").columns([3, 1], vertical_alignment="center")
    col_note.caption(
        ":material/shield_person: 이름·학번 등 개인정보는 지우고 올려주세요. "
        "무료 AI 서비스를 사용하므로 입력 내용이 서비스 개선에 쓰일 수 있습니다."
    )
    with col_action:
        if st.button("분석하기", type="primary", disabled=not can_analyze):
            with st.spinner("안내문을 읽는 중입니다... (최대 1분 정도 걸릴 수 있어요)"):
                handout = run_ai_call(
                    lambda: extract_handout(uploaded.getvalue()),
                    "AI 분석에 실패했습니다. 잠시 후 다시 시도하거나 다른 PDF로 해보세요.",
                    "분석 실패",
                )
            if handout is not None:
                st.session_state["draft"] = handout
                st.session_state["draft_id"] += 1
            st.rerun()  # 남은 횟수 표시를 바로 갱신

# rerun 뒤에 보여주므로 메시지가 사라지지 않는다. 한 번 보여주면 비워서 다음 실행에는 안 뜬다.
if st.session_state["flash_error"]:
    st.error(st.session_state["flash_error"])
    st.session_state["flash_error"] = None

# ---------------- 2. 확인·수정과 확정 ----------------
draft = st.session_state["draft"]
if draft is not None:
    st.subheader("읽은 내용 확인")
    if draft.uncertain_fields:
        st.warning("표시된 항목은 AI가 확신하지 못한 값이에요. 꼭 원문과 비교해 주세요.", icon=":material/priority_high:")

    uncertain = draft.uncertain_fields
    k = st.session_state["draft_id"]  # 위젯 key에 붙여, 새 결과가 오면 이전 입력값이 남지 않게 함

    # st.form: 칸을 고칠 때마다 화면이 다시 실행되지 않고, 확정을 누를 때 한 번에 값이 넘어온다.
    # 폼 전체를 패널 하나로 감싼다(모양은 styles/app.css의 st-key-panel_confirm).
    with st.container(key="panel_confirm"), st.form(f"confirm_form_{k}", border=False):
        # 왼쪽은 '무슨 과제인가'(과목, 이름, 제출 형식), 오른쪽은 '언제, 몇 점인가'(마감일, 배점).
        # 꼭 확인해야 하는 날짜와 배점을 한쪽에 모아, 원문과 비교할 곳이 한눈에 보이게 했다.
        sheet = st.container(key="sheet_confirm")
        col_what, col_when = sheet.columns(2, gap=None)
        with col_what:
            subject = st.text_input(label_for("subject", uncertain), value=draft.subject, key=f"subject_{k}")
            title = st.text_input(label_for("title", uncertain), value=draft.title, key=f"title_{k}")
            submission_format = st.text_input(
                label_for("submission_format", uncertain), value=draft.submission_format or "", key=f"format_{k}"
            )
        with col_when:
            due_date = st.date_input(
                label_for("due_date", uncertain),
                value=parse_due_date(draft.due_date),
                format="YYYY-MM-DD",
                key=f"due_{k}",
            )
            st.caption(f"근거 문구: {draft.due_date_evidence or '(안내문에서 찾지 못함)'}")
            col_total, col_weight = st.columns(2)
            # min/max를 걸지 않는다: AI가 범위 밖 값을 주면 Streamlit이 화면 자체를 오류로 멈추기 때문.
            # 범위 검사는 확정할 때 build_handout이 하고, 사용자에게 고칠 곳을 알려준다.
            total_points = col_total.number_input(
                label_for("total_points", uncertain), value=draft.total_points, key=f"total_{k}"
            )
            weight_percent = col_weight.number_input(
                label_for("weight_percent", uncertain), value=draft.weight_percent, key=f"weight_{k}"
            )

        st.markdown(f"**{label_for('rubric', uncertain)}** (행 추가·삭제 가능)")
        rubric_df = pd.DataFrame(rubric_to_rows(draft), columns=["criterion", "points", "description"])
        edited_rubric = st.data_editor(
            rubric_df,
            num_rows="dynamic",
            column_config={
                "criterion": st.column_config.TextColumn("평가 요소"),
                "points": st.column_config.NumberColumn("배점", min_value=0),
                "description": st.column_config.TextColumn("높은 점수 조건", width="large"),
            },
            key=f"rubric_{k}",
        )

        notes = st.text_area(
            label_for("notes", uncertain) + " (한 줄에 하나)", value="\n".join(draft.notes), key=f"notes_{k}"
        )

        # 패널 아래 띠: 확정 전에 읽어야 할 한 문장과 확정 버튼을 한 줄에.
        col_note, col_action = st.container(key="panel_foot_confirm").columns([3, 1], vertical_alignment="center")
        col_note.markdown("AI는 틀릴 수 있습니다. 원문과 비교해서 고친 뒤 **확정**을 눌러주세요.")
        with col_action:
            submitted = st.form_submit_button("확정", type="primary")

    if submitted:
        fields = {
            "subject": subject,
            "title": title,
            "due_date": due_date,
            "due_date_evidence": draft.due_date_evidence,
            "total_points": total_points,
            "weight_percent": weight_percent,
            "submission_format": submission_format,
            "notes": notes,
        }
        try:
            confirmed = build_handout(fields, edited_rubric.to_dict("records"))
        except HandoutFormError as e:
            st.error("확정할 수 없습니다. 아래 항목을 고쳐주세요.")
            for message in e.messages:
                st.write(f"- {message}")
        else:
            st.session_state["handouts"].append(confirmed)
            st.session_state["draft"] = None
            st.session_state["flash"] = f"'{confirmed.title}'을(를) 확정했습니다."
            st.session_state["flash_warning"] = rubric_points_warning(confirmed)
            st.rerun()

# ---------------- 3. 확정된 목록과 준비 작업 ----------------
if st.session_state["handouts"]:
    st.subheader("할 일 나누기")
    st.write("채점 기준마다 해야 할 일을 AI가 나눠 줍니다. 시간과 내용을 고친 뒤 **작업 확정**을 눌러주세요.")

    # 확정 목록은 추가만 되고 지워지지 않으므로, 목록 안의 위치(i)를 수행평가 번호로 쓴다.
    for i, h in enumerate(st.session_state["handouts"]):
        # 수행평가 하나 = 패널 하나. 머리(이름·마감·총점)와 몸(배점 지도·작업 표)이 한 패널 안에 있다.
        # key 앞에 panel_을 붙였다: 'handout_'로 시작하는 다른 key(업로더의 handout_pdf_)와 CSS에서 섞이지 않게.
        with st.container(key=f"panel_handout_{i}"):
            show_handout_heading(h)
            # 넓은 화면에서는 배점 지도(왼쪽)와 작업 표(오른쪽)를 나란히 둔다. 어느 기준에 어떤 일을 하는지 같이 보이게.
            col_map, col_tasks = st.container(key=f"handout_body_{i}").columns([2, 3], gap=None)
            with col_map:
                show_rubric_map(h)
            with col_tasks:
                confirmed_tasks = st.session_state["task_lists"].get(i)
                draft_tasks = st.session_state["task_drafts"].get(i)

                if confirmed_tasks is not None:
                    st.dataframe(
                        pd.DataFrame(tasks_to_rows(confirmed_tasks)),
                        column_config={
                            "title": "할 일",
                            "rubric_criterion": "채점 기준",
                            "est_minutes": st.column_config.NumberColumn("예상 시간(분)"),
                        },
                        hide_index=True,
                    )
                    st.caption(f"작업 {len(confirmed_tasks)}개, 총 {total_minutes(confirmed_tasks)}분")

                elif draft_tasks is not None:
                    for warning in task_warnings(h, draft_tasks):
                        st.warning(warning)
                    k = st.session_state["task_draft_id"]
                    # 표 고치기와 확정 버튼을 form으로 묶어, 칸을 고칠 때마다 화면이 다시 실행되지 않게 한다.
                    with st.form(f"tasks_form_{i}_{k}"):
                        edited_tasks = st.data_editor(
                            pd.DataFrame(tasks_to_rows(draft_tasks), columns=["title", "rubric_criterion", "est_minutes"]),
                            num_rows="dynamic",
                            column_config={
                                # width="large"를 빼서 오른쪽 칸 안에 세 열이 다 보이게 했다. (두 칸 배치에서 '예상 시간' 열이 잘렸다)
                                "title": st.column_config.TextColumn("할 일"),
                                # 목록에서 고르게 해서 없는 채점 기준에 연결되는 실수를 줄인다.
                                "rubric_criterion": st.column_config.SelectboxColumn(
                                    "채점 기준", options=[item.criterion for item in h.rubric]
                                ),
                                # 범위(min/max)는 걸지 않는다: 확인·수정 폼과 같은 이유로, 검사는 build_tasks가 한다.
                                "est_minutes": st.column_config.NumberColumn("예상 시간(분)", step=1),
                            },
                            hide_index=True,
                            key=f"tasks_editor_{i}_{k}",
                        )
                        tasks_submitted = st.form_submit_button("작업 확정", type="primary")
                    if tasks_submitted:
                        try:
                            tasks = build_tasks(h, edited_tasks.to_dict("records"))
                        except TaskFormError as e:
                            st.error("확정할 수 없습니다. 아래 항목을 고쳐주세요.")
                            for message in e.messages:
                                st.write(f"- {message}")
                        else:
                            st.session_state["task_lists"][i] = tasks
                            st.session_state["task_drafts"].pop(i, None)
                            st.session_state["flash"] = f"'{h.title}'의 준비 작업 {len(tasks)}개를 확정했습니다."
                            warnings = task_warnings(h, tasks)
                            st.session_state["flash_warning"] = "\n\n".join(warnings) if warnings else None
                            st.rerun()

                else:
                    if not h.rubric:
                        st.caption("채점 기준이 없어 작업을 나눌 수 없습니다.")
                    # 분해도 AI를 한 번 부르므로, 무료 한도를 지키기 위해 분석 횟수를 함께 쓴다.
                    elif st.button("준비 작업 만들기", key=f"decompose_{i}", disabled=remaining == 0):
                        with st.spinner("채점 기준을 작업으로 나누는 중입니다..."):
                            task_list = run_ai_call(
                                lambda: decompose_handout(h),
                                "준비 작업을 만들지 못했습니다. 잠시 후 다시 시도해 주세요.",
                                "분해 실패",
                            )
                        if task_list is not None:
                            st.session_state["task_drafts"][i] = task_list.tasks
                            st.session_state["task_draft_id"] += 1
                        st.rerun()

# ---------------- 4. 일정 배치 ----------------
task_lists = st.session_state["task_lists"]
if task_lists:
    st.subheader("날짜별 계획")
    st.write("요일별로 수행평가 준비에 쓸 수 있는 시간입니다. 마감이 가까운 작업부터 덜 바쁜 날에 나눠 놓습니다.")
    st.caption("프로필의 공부 시간으로 채웠어요. 여기서 바꾸면 이번 계획에만 쓰이고, 계속 쓰려면 왼쪽 '프로필 수정'에서 저장하세요.")

    # 위젯 key로 session_state에 남아서, 다른 버튼을 눌러 화면이 다시 그려져도 값이 유지된다.
    with st.container(key="sheet_week"):
        weekday_minutes = weekday_inputs("weekday_minutes", st.session_state["user"].weekday_minutes)

    # 스케줄러는 AI를 부르지 않고 빠르므로 버튼 없이 화면이 그려질 때마다 다시 계산한다.
    assignments = [(st.session_state["handouts"][i], tasks) for i, tasks in sorted(task_lists.items())]
    schedule = schedule_tasks(assignments, today, weekday_minutes)
    st.caption(f"오늘({day_label(today)})부터 각 마감 **전날**까지만 배치합니다. 작업 하나는 하루에 몰아서 합니다.")

    waiting = len(st.session_state["handouts"]) - len(task_lists)
    if waiting:
        st.caption(f"준비 작업을 확정하지 않은 수행평가 {waiting}개는 일정에서 빠졌습니다.")

    # 못 넣은 작업을 먼저 보여준다. 조용히 빠지면 학생은 계획이 완성된 줄 알기 때문이다.
    if schedule.unscheduled:
        st.error(f"배치하지 못한 작업이 {len(schedule.unscheduled)}개 있습니다. 가용 시간을 늘리거나 작업을 나눠 보세요.")
        for u in schedule.unscheduled:
            st.write(f"- **{u.task.title}** ({u.handout_title}, {u.task.est_minutes}분): {u.reason}")

    loads = daily_load(schedule, weekday_minutes)
    by_day = items_by_day(schedule)
    if by_day:
        # 예전에는 '하루 부담 표'와 '날짜별 할 일 목록'이 같은 날짜를 두 번 보여줬다. 장부 한 줄에 합친다.
        st.html(day_ledger_html(by_day, loads, weekday_minutes))

    if by_day:
        # 마지막 할 일(캘린더로 옮기기)은 카드 한 장에 모은다. 화면의 끝이 어디인지 보이게. (모양은 styles/app.css)
        with st.container(key="calendar_band"):
            st.markdown("**캘린더에 넣기**")
            events = plan_events(schedule, [h for h, _ in assignments])
            show_calendar_export(events)
            # 구글 연결은 등록된 테스트 사용자만 쓸 수 있어서, 누구나 쓸 수 있는 파일도 함께 둔다. 서버에 저장하지 않는다.
            ics = schedule_to_ics(schedule, [h for h, _ in assignments], datetime.now(timezone.utc))
            st.download_button(
                "캘린더 파일(.ics) 받기",
                data=ics.encode("utf-8"),
                file_name="suhaengi_plan.ics",
                mime="text/calendar",
            )
            note = "구글 캘린더는 PC 웹의 설정 → 가져오기에서 이 파일을 올리면 됩니다. 알림은 넣지 않았어요."
            if schedule.unscheduled:
                note += " 배치하지 못한 작업은 날짜가 없어서 파일에 들어가지 않습니다."
            st.caption(note)
