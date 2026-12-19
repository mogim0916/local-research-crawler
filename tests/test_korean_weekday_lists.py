"""Only visible hours attached to an explicit weekday enumeration support the abbreviation."""

from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import (
    build_query_plan,
    evaluate_document_alignment,
    matched_query_terms,
    rank_web_candidates,
)
from test_research_intent import archive_count, make as make, url


QUERY = "수요일 운영시간"
EARLY = "월, 화, 목, 금, 일요일: 8:00 – 16:30 (접수 마감: 16:00)"
LATE = "수, 토요일: 8:00 – 20:00 (접수 마감: 19:30)"
HOURS = f"  - ### 운영시간\n  - {EARLY} {LATE} 별관은 예약자만 이용할 수 있습니다."


def alignment(text, query=QUERY, **options):
    return evaluate_document_alignment(
        {"title": "안내", "markdown": text}, build_query_plan(query, **options)
    )


@pytest.mark.parametrize("days", [
    "월, 수, 금요일", "수·금요일", "수,토요일", "화ㆍ수ㆍ목요일", "수， 일요일", "수、토요일",
])
def test_only_named_days_in_a_visible_time_range_match(days):
    body = f"운영 시간은 매주 {days}에 오전 8시부터 오후 5시까지입니다."
    for day in "월화수목금토일":
        term = day + "요일"
        result = alignment(body, term + " 운영시간")
        assert (term in result["positive_body_terms"]) == (day in days[:-2])
        assert result["eligible"] == (day in days[:-2])
        assert not result["semantic_truth_verified"]


@pytest.mark.parametrize("body", [
    HOURS,
    f"## 운영 시간\n\n- {EARLY}\n- {LATE}",
    f"운영시간: {EARLY}\n{LATE}",
    f"운영시간: {LATE}",
    f"운영시간: {LATE}\n월요일 휴관",
    f"운영시간은 {LATE}",
])
def test_hours_can_follow_a_label_or_another_interval(body):
    match = alignment(body, "수요일에는 운영시간을 알려줘")
    assert match["eligible"] and set(match["matched_terms"]) == {"수요일에는", "운영시간을"}
    assert match["support_level"] == "moderate"


@pytest.mark.parametrize("body", [
    "운영시간: 입장객 수, 토요일: 08:00~20:00",
    "이용자 수, 토요일 운영시간: 08:00~20:00",
    "운영시간: 수, 토요일 안내",
    "운영시간: 수, 토요일까지 08:00~20:00",
    "운영시간: 수, 토요일표기는 생략합니다.",
    "운영시간: 수~토요일 08:00~20:00",
    "운영시간: 수/토요일 08:00~20:00",
    "운영시간: 수. 토요일 08:00~20:00",
    "운영시간: 수, 토 08:00~20:00",
    "운영시간: 수, 수, 목요일 08:00~20:00",
    "운영시간: 수, 국어, 토요일 08:00~20:00",
    "운영시간: 수, 토요일 12월 3일",
    "운영시간: 수, 토요일 08:00~26:20",
    "운영시간: 수, 토요일 08:00~20:60",
    "운영시간: 수, 토요일 08:00~20:00분기",
    "운영시간: 수, 토요일 08:00~20:00에는 개장하지 않습니다.",
    "운영시간: 수, 토요일 08:00~20:00이 아닙니다.",
    "운영시간: 수, 토요일 08:00~20:00 미제공",
    "운영시간: 수, 토요일 제외. 금요일 08:00~20:00",
    "운영시간: 수,\n토요일 08:00~20:00",
    "운영시간: 목, 금요일 08:00~20:00. 수, 토요일: 10:00~14:00",
    "## 운영시간\n\n### 식당\n\n" + LATE,
    "운영시간: " + EARLY + "\n\n셔틀 시간: " + LATE,
    "운영시간: " + EARLY + "\n\n" + LATE,
    "## 운영시간\n\n---\n\n" + LATE,
    "운영시간: " + LATE + "\n(수, 토요일 제외)",
    "운영시간: " + LATE + ". 단, 수, 토요일 임시 휴관.",
    "운영시간: " + LATE + " 미개방",
    "수, 토요일 08:00~20:00\n\n운영시간 " + EARLY,
    "이용시간: " + LATE + "\n\n운영시간: " + EARLY,
    "공사로 중단된 운영시간: " + LATE,
    "운영시간:" + " " * 120 + LATE,
    "## 운영시간\n\n> 다른 자료의 일정입니다.\n\n" + LATE,
    "## 운영시간\n\n<aside>차량 일정</aside>\n\n" + LATE,
    "“운영시간: " + LATE + "”라는 표기를 검토합니다.",
])
def test_no_bare_character_ranges_unrelated_hours_or_denials(body):
    result = alignment(body)
    assert "수요일" not in result["positive_body_terms"]
    assert not result["eligible"]


@pytest.mark.parametrize("template", [
    "## {0}\n\n공지가 없습니다.", "{0}\n========", "> {0}", "    {0}", "\x60{0}\x60", "\x60\x60\x60\n{0}\n\x60\x60\x60",
    "0$", "[{0}](https://example.test)", "![{0}](pic.png)", "<!--{0}-->",
    "<span hidden>{0}</span>", "<span aria-hidden='true'>{0}</span>", "<nav>{0}</nav>",
    "<span style='display:none'>{0}</span>", "<details><p>{0}</p></details>",
    "<table><tr><td>{0}</td></tr></table>", "| 운영시간 |\n| --- |\n| {0} |",
])
def test_protected_content_and_headings_cannot_supply_a_schedule(template):
    result = alignment(template.format("운영시간: " + LATE))
    assert "수요일" not in result["positive_body_terms"]


@pytest.mark.parametrize("query,options", [
    ('"수요일" 운영시간', {}), ("수요일부터 운영시간", {}), ("수요일 제외 운영시간", {}),
    ("수요일 휴관 운영시간", {}), ("수요일 목요일 운영시간", {}), ("수요일 운영시간 비교", {}), ("2028년 수요일 운영시간", {}),
    ("12월 수요일 운영시간", {}), ("수요일 운영시간 21시", {}), ("수요일 운영시간 API7", {}),
    (QUERY, {"must_include": ["수요일"]}), (QUERY, {"exclude_terms": ["토요일"]}),
    (QUERY, {"context": "금요일"}), (QUERY, {"entity_type": "place"}),
    (QUERY, {"aliases": {"운영시간": ["대여시간"]}}),
])
def test_extra_constraints_do_not_gain_weekday_support(query, options):
    result = alignment(HOURS, query, **options)
    assert not any("수요일" in term for term in result["positive_body_terms"])
    if "must_include" in options:
        assert result["reason"] == "missing_must_include"


def test_day_with_spaced_field_requires_both_parts_in_the_same_visible_label():
    query = "수요일 상담 시간"
    body = "상담시간: " + LATE
    assert alignment(body, query)["positive_body_terms"] == ["수요일", "상담", "시간"]
    assert "수요일" not in alignment("상담 안내\n\n운영시간: " + LATE, query)["positive_body_terms"]


def test_abbreviation_does_not_expand_query_title_candidate_metadata_or_generic_matchers():
    plan = build_query_plan(QUERY)
    assert plan.raw_query == plan.provider_query == QUERY
    assert plan.core_terms == ("수요일", "운영시간")
    assert matched_query_terms(HOURS, plan) == ["운영시간"]
    page = {"title": "운영시간: " + LATE, "markdown": "운영시간 안내입니다."}
    assert not evaluate_document_alignment(page, plan)["eligible"]
    ranked, _ = rank_web_candidates([{"title": "안내", "url": url("hours"), "snippet": HOURS}], plan)
    assert "수요일" not in ranked[0]["intent_alignment"]["matched_terms"]
    for kind in ("collection_record", "metadata_observation"):
        page = {"title": "안내", "markdown": HOURS, "content_kind": kind}
        assert not evaluate_document_alignment(page, plan)["eligible"]


@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_local_schedule_ranks_first_without_merging_other_sections(form):
    body = normalize(form, f"## 운영시간\n\n{EARLY}\n\n## 운영시간\n\n{LATE}\n별관은 예약 필수입니다.")
    page = {"url": url("hall"), "title": "자료실", "markdown": body, "devdocs": {}}
    result = DevDocs(None, registry=[]).select_sections([page], normalize(form, QUERY), max_sections=1)
    (row,) = result["sections"]
    assert "korean_weekday_list" in row["match_kinds"]
    assert "수요일" in row["matched_terms"] and "수요일" not in normalize("NFC", row["text"])
    assert row["text"] == body[slice(*row["char_range"])]
    assert "19:30" in row["text"] and "16:00" not in row["text"]
    assert "예약 필수" in normalize("NFC", row["text"])


async def test_offline_reader_keeps_source_hash_missing_terms_and_restrictions(make):
    body = "# 안내\n\n운영시간은 계절별로 달라집니다.\n\n" + "참고 자료입니다. " * 60 + "\n\n" + HOURS
    service = make([("hall", "해솔회관", body)])
    query = "해솔회관 수요일 야간 개방 운영시간"
    result = await service.research_web(query, urls=[url("hall")], max_pages=1,
                                        max_chars_per_section=500, save_to_archive=False)
    assert not archive_count(service)
    (row,) = result["sections"]
    assert row["text"] == body[slice(*row["char_range"])]
    assert row["content_sha256"] == sha256(body.encode()).hexdigest()
    assert LATE in row["text"] and EARLY in row["text"] and "예약자만" in row["text"]
    assert set(row["matched_terms"]) == {"운영시간", "수요일"}
    assert "korean_weekday_list" in row["match_kinds"]
    page = result["pages"][0]["intent_alignment"]
    assert {"야간", "개방"} <= set(page["missing_terms"])
    assert not page["semantic_truth_verified"]
    assert result["intent_diagnostics"]["caller_handoff"]["evidence_counts"]["weak_sections"] == 1
