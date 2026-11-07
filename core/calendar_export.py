"""날짜별 계획을 캘린더 일정 목록으로 바꾸고, .ics(iCalendar, RFC 5545) 파일 내용으로도 만든다.

일정 목록(plan_events)은 .ics 파일과 Google Calendar API(core/calendar_client.py)가 함께 쓴다.
API 연결은 구글 검증 전이라 등록된 테스트 사용자만 쓸 수 있어서, .ics 파일을 누구나 쓰는 대체 수단으로 남겼다. (2026-11-06)

순수 함수만 둔다. '지금 시각'도 인자로 받아서 같은 입력이면 항상 같은 문자열이 나오고 pytest로 검증할 수 있다.
알림(VALARM)은 일부러 넣지 않는다. PLAN.md의 '하지 않을 것: 알림 푸시'를 지키기 위해서다.
"""
import hashlib
from datetime import date, datetime, timedelta

from core.schemas import CalendarEvent, Handout, Schedule

# RFC 5545: 한 줄은 75바이트(옥텟)를 넘기면 접어야 한다. 한글은 UTF-8로 3바이트라 글자 수가 아니라 바이트로 센다.
_MAX_LINE_BYTES = 75


def _escape(text: str) -> str:
    # TEXT 값에서 \ ; , 줄바꿈은 특별한 뜻이 있어서 앞에 \를 붙인다. \를 가장 먼저 바꿔야 두 번 바뀌지 않는다.
    return (
        text.replace("\\", "\\\\")
        .replace(";", "\\;")
        .replace(",", "\\,")
        .replace("\r\n", "\\n")
        .replace("\n", "\\n")
    )


def _fold(line: str) -> list[str]:
    """75바이트를 넘는 줄을 나눈다. 이어지는 줄은 공백 한 칸으로 시작한다(그 공백도 75바이트에 포함)."""
    parts: list[str] = []
    current = ""
    limit = _MAX_LINE_BYTES
    for ch in line:
        # 글자 단위로 붙여서, 한글 한 글자의 3바이트가 두 줄로 쪼개지지 않게 한다.
        if len((current + ch).encode("utf-8")) > limit:
            parts.append(current)
            current = ""
            limit = _MAX_LINE_BYTES - 1
        current += ch
    parts.append(current)
    return [parts[0]] + [" " + p for p in parts[1:]]


def _event_id(*keys: object) -> str:
    # 같은 작업이면 다시 내보내도 같은 ID가 나오게, 무작위 값 대신 내용으로 해시를 만든다.
    return hashlib.sha1("|".join(str(k) for k in keys).encode("utf-8")).hexdigest()[:32]


def plan_events(schedule: Schedule, handouts: list[Handout]) -> list[CalendarEvent]:
    """마감일과 배치된 작업을 종일 일정 목록으로 만든다.

    handouts: schedule의 handout_index가 가리키는 순서 그대로의 안내문 목록. 마감일 일정을 만드는 데 쓴다.
    배치하지 못한 작업(schedule.unscheduled)은 날짜가 없으므로 넣지 않는다. 화면에서 따로 알린다.
    """
    events = []
    for h in handouts:
        if h.due_date is None:
            continue
        events.append(CalendarEvent(
            event_id=_event_id("due", h.subject, h.title, h.due_date),
            day=date.fromisoformat(h.due_date),
            summary=f"[마감] {h.title}",
            description=f"{h.subject} 수행평가 제출 마감일",
        ))
    for it in schedule.items:
        events.append(CalendarEvent(
            event_id=_event_id("task", it.handout_title, it.task.order, it.task.title),
            day=it.day,
            summary=f"{it.task.title} ({it.task.est_minutes}분)",
            description=f"{it.handout_title} · 채점 기준: {it.task.rubric_criterion}",
        ))
    return events


def _all_day_event(uid: str, day: date, summary: str, description: str, stamp: str) -> list[str]:
    # 스케줄러는 시각 없이 날짜만 정하므로 '종일 일정'으로 만든다. DTEND는 다음 날(그날은 포함하지 않음)이다.
    return [
        "BEGIN:VEVENT",
        f"UID:{uid}",
        f"DTSTAMP:{stamp}",
        f"DTSTART;VALUE=DATE:{day:%Y%m%d}",
        f"DTEND;VALUE=DATE:{day + timedelta(days=1):%Y%m%d}",
        f"SUMMARY:{_escape(summary)}",
        f"DESCRIPTION:{_escape(description)}",
        # 종일 일정이 '바쁨'으로 잡혀 다른 약속을 막지 않게 한다.
        "TRANSP:TRANSPARENT",
        "END:VEVENT",
    ]


def schedule_to_ics(schedule: Schedule, handouts: list[Handout], now: datetime) -> str:
    """계획을 .ics 문자열로 만든다. now: 파일을 만든 시각(DTSTAMP). UTC로 넘긴다."""
    stamp = f"{now:%Y%m%dT%H%M%S}Z"
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//Suhaengi//Plan Export//KO",
        "CALSCALE:GREGORIAN",
    ]
    for e in plan_events(schedule, handouts):
        lines += _all_day_event(f"{e.event_id}@suhaengi", e.day, e.summary, e.description, stamp)

    lines.append("END:VCALENDAR")
    folded = [part for line in lines for part in _fold(line)]
    # 표준은 줄 끝을 CRLF로 정한다. 마지막 줄에도 붙인다.
    return "\r\n".join(folded) + "\r\n"
