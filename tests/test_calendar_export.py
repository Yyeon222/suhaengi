""".ics 내보내기 테스트. AI를 부르지 않는다."""
from datetime import date, datetime

from core.calendar_export import _escape, _fold, schedule_to_ics
from core.schemas import Handout, PrepTask, Schedule, ScheduledTask, UnscheduledTask

NOW = datetime(2026, 11, 6, 3, 0, 0)


def make_handout(title: str, due: str | None) -> Handout:
    return Handout(
        subject="국어",
        title=title,
        due_date=due,
        due_date_evidence=None,
        total_points=None,
        weight_percent=None,
        submission_format=None,
        rubric=[],
        notes=[],
        uncertain_fields=[],
    )


def make_task(title: str, order: int = 1, minutes: int = 30) -> PrepTask:
    return PrepTask(title=title, rubric_criterion="출처의 신뢰성", est_minutes=minutes, order=order)


def unfold(ics: str) -> list[str]:
    # 접힌 줄(CRLF + 공백)을 다시 이어 붙여서 내용을 검사한다. 캘린더 앱이 읽는 방식과 같다.
    return ics.replace("\r\n ", "").split("\r\n")


def test_task_and_deadline_become_all_day_events():
    h = make_handout("독서 보고서", "2026-11-10")
    schedule = Schedule(
        items=[ScheduledTask(day=date(2026, 11, 7), handout_index=0, handout_title=h.title, task=make_task("자료 찾기"))],
        unscheduled=[],
    )
    lines = unfold(schedule_to_ics(schedule, [h], NOW))

    assert lines[0] == "BEGIN:VCALENDAR"
    assert lines[-2] == "END:VCALENDAR" and lines[-1] == ""
    assert lines.count("BEGIN:VEVENT") == 2
    assert "SUMMARY:[마감] 독서 보고서" in lines
    assert "DTSTART;VALUE=DATE:20261110" in lines
    assert "SUMMARY:자료 찾기 (30분)" in lines
    # 종일 일정의 끝은 다음 날이다.
    assert "DTSTART;VALUE=DATE:20261107" in lines and "DTEND;VALUE=DATE:20261108" in lines
    assert "DTSTAMP:20261106T030000Z" in lines


def test_no_alarm_is_included():
    # '알림 푸시는 하지 않는다'는 원칙을 테스트로 고정한다.
    h = make_handout("독서 보고서", "2026-11-10")
    assert "VALARM" not in schedule_to_ics(Schedule(items=[], unscheduled=[]), [h], NOW)


def test_missing_due_date_and_unscheduled_tasks_are_skipped():
    h = make_handout("마감 없음", None)
    schedule = Schedule(
        items=[],
        unscheduled=[UnscheduledTask(handout_index=0, handout_title=h.title, task=make_task("못 넣은 작업"), reason="마감일 없음")],
    )
    ics = schedule_to_ics(schedule, [h], NOW)
    assert "BEGIN:VEVENT" not in ics


def test_same_input_gives_same_output():
    h = make_handout("독서 보고서", "2026-11-10")
    schedule = Schedule(
        items=[ScheduledTask(day=date(2026, 11, 7), handout_index=0, handout_title=h.title, task=make_task("자료 찾기"))],
        unscheduled=[],
    )
    assert schedule_to_ics(schedule, [h], NOW) == schedule_to_ics(schedule, [h], NOW)


def test_uids_differ_between_tasks():
    h = make_handout("독서 보고서", "2026-11-10")
    schedule = Schedule(
        items=[
            ScheduledTask(day=date(2026, 11, 7), handout_index=0, handout_title=h.title, task=make_task("자료 찾기", 1)),
            ScheduledTask(day=date(2026, 11, 8), handout_index=0, handout_title=h.title, task=make_task("초안 개요", 2)),
        ],
        unscheduled=[],
    )
    uids = [line for line in unfold(schedule_to_ics(schedule, [h], NOW)) if line.startswith("UID:")]
    assert len(uids) == 3 and len(set(uids)) == 3


def test_escape_special_characters():
    assert _escape("a,b;c\\d\ne") == "a\\,b\\;c\\\\d\\ne"


def test_fold_keeps_lines_within_75_bytes_without_breaking_korean():
    line = "SUMMARY:" + "가나다라마바사" * 10
    parts = _fold(line)
    assert len(parts) > 1
    assert all(len(p.encode("utf-8")) <= 75 for p in parts)
    assert all(p.startswith(" ") for p in parts[1:])
    # 다시 이으면 원래 줄과 같아야 한다(= 한글이 깨지지 않았다).
    assert parts[0] + "".join(p[1:] for p in parts[1:]) == line
