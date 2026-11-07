"""앱 전체에서 쓰는 데이터 구조.

AI가 돌려주는 JSON은 반드시 이 구조에 맞아야 한다.
화면, 스케줄러, 테스트는 모두 이 구조만 믿고 동작한다.

주의: AI에게 넘기는 스키마라서 기본값(default)을 쓰지 않았다.
값이 없을 수 있는 항목은 Optional(= null 허용)로 두고 '반드시 응답에 포함'시킨다.
"""
from datetime import date
from typing import Annotated, Optional

from pydantic import BaseModel, Field


class RubricItem(BaseModel):
    """채점 기준 한 줄 (예: '출처의 신뢰성 / 5점')."""

    criterion: str = Field(description="평가 요소 이름")
    points: Optional[float] = Field(description="배점(숫자만). 안내문에 없으면 null")
    description: str = Field(description="이 요소에서 높은 점수를 받는 조건을 한두 문장으로")


class Handout(BaseModel):
    """수행평가 안내문 한 장에서 추출한 정보."""

    subject: str = Field(description="교과목 이름")
    title: str = Field(description="수행평가 이름")
    due_date: Optional[str] = Field(description="제출 마감일, YYYY-MM-DD 형식. 안내문에 없으면 null")
    due_date_evidence: Optional[str] = Field(description="마감일의 근거가 된 원문 문구(짧게). 없으면 null")
    total_points: Optional[float] = Field(description="수행평가 총점. 없으면 null")
    weight_percent: Optional[float] = Field(description="학기 성적 반영 비율(%). 없으면 null")
    submission_format: Optional[str] = Field(description="제출 형식(예: 출력물, 파일 업로드). 없으면 null")
    # 처음엔 '표의 한 행이 한 항목'이라고만 적었다. 그런데 "기준 중 몇 가지를 만족하면 몇 점"인 점수 구간형 표에서
    # 구간 행이 채점 기준으로 들어와 버렸다. (2026-11-03) 그래서 '평가 요소'를 담는다고 바꿨다.
    rubric: list[RubricItem] = Field(description="평가 요소 목록. 점수 구간이나 예외 규정 행은 넣지 않는다")
    notes: list[str] = Field(description="감점 조건, 유의사항 등")
    uncertain_fields: list[str] = Field(description="확실하지 않아 사용자 확인이 필요한 필드 이름 목록")


class PrepTask(BaseModel):
    """채점 기준에서 역산한 준비 작업 한 개. (다음 단계에서 사용)"""

    title: str = Field(description="해야 할 일 (예: 출처 3개 이상 확보하기)")
    rubric_criterion: str = Field(description="어느 채점 기준을 위한 작업인지")
    est_minutes: int = Field(description="예상 소요 시간(분)")
    order: int = Field(description="작업 순서(1부터)")


class TaskList(BaseModel):
    """한 수행평가를 분해한 준비 작업 목록. (다음 단계에서 사용)"""

    tasks: list[PrepTask]


# ---- 아래는 스케줄러(core/scheduler.py)의 출력이다. AI에 넘기지 않지만 같은 규칙(기본값 없음)을 따른다.


class ScheduledTask(BaseModel):
    """날짜가 정해진 준비 작업 한 개."""

    day: date
    handout_index: int = Field(description="입력 목록에서 몇 번째 수행평가인지(0부터). 제목이 같아도 구분하려고 둔다")
    handout_title: str
    task: PrepTask


class UnscheduledTask(BaseModel):
    """배치하지 못한 작업과 그 이유. 조용히 빼지 않고 사용자에게 보여주기 위해 따로 모은다."""

    handout_index: int
    handout_title: str
    task: PrepTask
    reason: str


class Schedule(BaseModel):
    items: list[ScheduledTask]
    unscheduled: list[UnscheduledTask]


class CalendarEvent(BaseModel):
    """캘린더에 넣을 종일 일정 한 개. .ics 파일과 Google Calendar API가 같은 목록을 쓰게 하려고 둔다."""

    # 같은 작업이면 다시 보내도 같은 값이 나온다. 그래서 두 번 보내도 일정이 겹치지 않고 고쳐진다.
    # Google Calendar의 일정 ID 규칙(0-9, a-v 문자, 5~1024자)에 맞게 16진수만 쓴다.
    event_id: str
    day: date
    summary: str
    description: str


# ---- 회원 프로필. AI에 넘기지 않는다. 회원 DB(core/user_store.py)와 화면이 이 구조만 믿고 동작한다.


class UserProfile(BaseModel):
    """로그인한 학생의 프로필. 비밀번호(해시)는 일부러 넣지 않았다. 화면까지 해시가 흘러가지 않게 하려고."""

    username: str
    # 나이 대신 학년을 받는다. 나이보다 덜 민감하고, 수행평가 계획에는 학년이면 충분하다. (2026-11-03 사용자 결정)
    grade: int = Field(ge=1, le=3, description="고등학교 학년(1~3)")
    # 스케줄러의 weekday_minutes와 같은 형식(월~일, 분). 길이와 범위는 DB에서도 한 번 더 막는다.
    weekday_minutes: list[Annotated[int, Field(ge=0, le=1440)]] = Field(min_length=7, max_length=7)
