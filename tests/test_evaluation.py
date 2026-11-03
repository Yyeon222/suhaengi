"""4단계 평가 함수 테스트. AI를 부르지 않는다. 2026-11-02는 월요일이다."""
from datetime import date

from core.evaluation import (
    compare_handout,
    label_errors,
    label_warnings,
    make_scenarios,
    match_rubric,
    normalize_name,
    schedule_by_deadline,
    schedule_metrics,
    summarize,
)
from core.scheduler import schedule_tasks
from core.schemas import Handout, PrepTask, RubricItem

MON = date(2026, 11, 2)
TUE, WED, THU, FRI, SAT, SUN = (date(2026, 11, d) for d in range(3, 9))


def make_handout(due: str | None = None, total: float | None = None, rubric=None, title: str = "A") -> Handout:
    return Handout(
        subject="국어",
        title=title,
        due_date=due,
        due_date_evidence=None,
        total_points=total,
        weight_percent=None,
        submission_format=None,
        rubric=rubric or [],
        notes=[],
        uncertain_fields=[],
    )


def item(criterion: str, points: float | None = None) -> RubricItem:
    return RubricItem(criterion=criterion, points=points, description="")


def tasks(*minutes: int) -> list[PrepTask]:
    return [
        PrepTask(title=f"작업{n}", rubric_criterion="기준", est_minutes=m, order=n)
        for n, m in enumerate(minutes, start=1)
    ]


def every_day(minutes: int) -> list[int]:
    return [minutes] * 7


# ---------------------------------------------------------------- 채점 항목 짝짓기


def test_normalize_ignores_spaces_punctuation_and_case():
    assert normalize_name("내용의 타당성 (10점)") == normalize_name("내용의타당성(10점)")
    assert normalize_name("Q&A · 발표") == "qa발표"


def test_match_exact_partial_and_missing():
    labels = [item("출처의 신뢰성"), item("논리적 구성"), item("발표 태도")]
    preds = [item("출처의신뢰성"), item("논리적 구성 및 전개")]
    kinds = [kind for _, _, kind in match_rubric(labels, preds)]
    assert kinds == ["exact", "partial", "missing"]


def test_one_predicted_item_is_used_only_once():
    # 짧은 추출 이름 '자료' 하나가 두 정답 항목에 모두 붙으면 누락이 가려진다.
    labels = [item("자료 수집"), item("자료 분석")]
    preds = [item("자료")]
    kinds = [kind for _, _, kind in match_rubric(labels, preds)]
    assert kinds == ["partial", "missing"]


def test_exact_match_is_not_stolen_by_partial():
    # '구성'이 먼저 나와도 '구성 및 표현'의 정확 일치 짝을 빼앗으면 안 된다.
    labels = [item("구성"), item("구성 및 표현")]
    preds = [item("구성 및 표현"), item("글의 구성")]
    pairs = match_rubric(labels, preds)
    assert [(p.criterion, kind) for _, p, kind in pairs] == [("글의 구성", "partial"), ("구성 및 표현", "exact")]


# ---------------------------------------------------------------- 안내문 비교와 집계


def test_compare_counts_null_null_as_correct():
    result = compare_handout("a", make_handout(due=None, total=None), make_handout(due=None, total=None))
    assert result.due_ok and result.total_ok


def test_compare_detects_wrong_due_total_and_item_points():
    label = make_handout(due="2026-11-10", total=30, rubric=[item("내용", 20), item("형식", 10)])
    pred = make_handout(due="2026-11-11", total=30, rubric=[item("내용", 15)])
    result = compare_handout("a", label, pred)
    assert not result.due_ok
    assert result.total_ok
    assert result.points_checked == 1
    assert result.points_wrong == [("내용", 20, 15)]
    assert result.missing == ["형식"]


def test_summarize_rates_and_mistakes():
    good = compare_handout(
        "good", make_handout(due="2026-11-10", total=10, rubric=[item("내용", 10)]),
        make_handout(due="2026-11-10", total=10, rubric=[item("내용", 10)]),
    )
    bad = compare_handout(
        "bad", make_handout(due="2026-11-10", total=10, rubric=[item("내용", 5), item("형식", 5)]),
        make_handout(due="2026-11-09", total=10, rubric=[item("내용", 5)]),
    )
    summary = summarize([good, bad])
    assert summary["count"] == 2
    assert summary["due_accuracy"] == 0.5
    assert summary["total_accuracy"] == 1.0
    assert summary["item_points_accuracy"] == 1.0
    assert summary["missing_rate"] == 1 / 3
    assert "good" not in summary["mistakes"]
    assert summary["mistakes"]["bad"] == ["마감일: 정답 2026-11-10 / 추출 2026-11-09", "누락 항목: 형식"]


def test_summarize_empty_gives_none_not_zero():
    summary = summarize([])
    assert summary["due_accuracy"] is None
    assert summary["missing_rate"] is None


# ---------------------------------------------------------------- 정답 라벨 점검


def test_good_label_has_no_errors_or_warnings():
    label = make_handout(due="2026-11-05", total=10, rubric=[item("내용", 6), item("형식", 4)])
    assert label_errors(label) == []
    assert label_warnings(label) == []


def test_null_due_date_is_not_an_error():
    # 안내문에 마감일이 없으면 null이 정답이다.
    assert label_errors(make_handout(due=None, rubric=[item("내용")])) == []


def test_due_date_must_be_exact_yyyy_mm_dd():
    # '20261105'는 Python 3.11+의 fromisoformat이 받아 주지만, 비교는 글자 그대로라 오답이 된다.
    for bad in ["2026-11-5", "2026.11.05", "20261105", "2026-11-31"]:
        errors = label_errors(make_handout(due=bad, rubric=[item("내용")]))
        assert len(errors) == 1 and "마감일" in errors[0], bad


def test_blank_and_duplicate_criterion_are_errors():
    label = make_handout(due="2026-11-05", rubric=[item("내용 구성"), item(" "), item("내용구성")])
    errors = label_errors(label)
    assert len(errors) == 2
    assert "2번" in errors[0] and "비어" in errors[0]
    assert "3번" in errors[1] and "같습니다" in errors[1]


def test_negative_points_are_errors():
    label = make_handout(due="2026-11-05", total=-1, rubric=[item("내용", -5)])
    assert len(label_errors(label)) == 2


def test_points_sum_mismatch_and_empty_rubric_are_warnings_only():
    mismatch = make_handout(due="2026-11-05", total=30, rubric=[item("내용", 10)])
    assert label_errors(mismatch) == []
    assert len(label_warnings(mismatch)) == 1

    empty = make_handout(due="2026-11-05")
    assert label_errors(empty) == []
    assert "비어" in label_warnings(empty)[0]


# ---------------------------------------------------------------- 마감순 단순 배치


def test_baseline_fills_earliest_day_first():
    result = schedule_by_deadline([(make_handout(due="2026-11-07"), tasks(60, 60, 60))], MON, every_day(120))
    assert [it.day for it in result.items] == [MON, MON, TUE]


def test_baseline_never_on_or_after_due_and_reports_failure():
    # 마감 11/04(수) → 월·화만 쓸 수 있다. 하루 60분이면 세 번째 작업은 넣을 곳이 없다.
    result = schedule_by_deadline([(make_handout(due="2026-11-04"), tasks(60, 60, 60, 60))], MON, every_day(60))
    assert [it.day for it in result.items] == [MON, TUE]
    assert len(result.unscheduled) == 2
    assert "앞 순서" in result.unscheduled[1].reason


def test_baseline_keeps_order_even_if_earlier_day_has_room():
    # 1번(100분)이 월요일에 못 들어가 화요일로 가면, 2번(10분)은 월요일에 빈 자리가 있어도 화요일 이후여야 한다.
    minutes = [50, 120, 120, 120, 120, 120, 120]
    result = schedule_by_deadline([(make_handout(due="2026-11-07"), tasks(100, 10))], MON, minutes)
    assert [it.day for it in result.items] == [TUE, TUE]


def test_balanced_has_lower_max_load_than_baseline():
    assignments = [(make_handout(due="2026-11-07"), tasks(60, 60, 60, 60))]
    baseline = schedule_metrics(schedule_by_deadline(assignments, MON, every_day(120)), every_day(120))
    balanced = schedule_metrics(schedule_tasks(assignments, MON, every_day(120)), every_day(120))
    assert baseline["max_load"] == 1.0
    assert balanced["max_load"] == 0.5
    assert baseline["crowded_days"] == 2
    assert balanced["crowded_days"] == 0


def test_metrics_of_empty_schedule():
    result = schedule_by_deadline([], MON, every_day(60))
    assert schedule_metrics(result, every_day(60)) == {"max_load": 0.0, "crowded_days": 0, "unscheduled": 0}


# ---------------------------------------------------------------- 시나리오


def test_scenarios_are_reproducible_with_same_seed():
    assert make_scenarios(seed=7, count=5) == make_scenarios(seed=7, count=5)
    assert make_scenarios(seed=7, count=5) != make_scenarios(seed=8, count=5)
