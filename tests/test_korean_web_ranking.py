"""Synthetic DDGS leads only. The read slot and body checks are separate."""

from copy import deepcopy
import unicodedata

import pytest

from local_crawler.query_intent import (
    build_query_plan,
    evaluate_document_alignment,
    matched_query_terms,
    rank_web_candidates,
    select_candidates_for_read,
)
from test_research_intent import archive_count, make as make, response, url


def rank(query, entries, **hints):
    plan = build_query_plan(query, **hints)
    originals = [
        dict(url=url(str(i)), source_engine="ddgs", provider_local_rank=i, **entry)
        for i, entry in enumerate(entries, 1)
    ]
    before = deepcopy(originals)
    ranked, summary = rank_web_candidates(originals, plan)
    assert originals == before
    assert summary["eligible"] == len(entries)
    assert all(not row["intent_alignment"]["metadata_is_body_evidence"] for row in ranked)
    return ranked


QUERY = "고운 도시 생태 연구소의 XR2 관측 자료를 찾아줘"
TITLE = "관측자료 XR 2 | 고운도시생태연구소"


@pytest.mark.parametrize(("query", "first", "target"), [
    (QUERY, "XR2 관측 자료", {"title": TITLE}),
    (unicodedata.normalize("NFD", QUERY), "XR2 관측 자료",
     {"title": unicodedata.normalize("NFD", TITLE)}),
    ("새길 사진 아카이브의 대기 오염 실태 조사", "대기 오염 뉴스",
     {"title": "대기오염실태조사 | 새길사진아카이브"}),
    ("가람 문화 재단의 시민 지원 사업 안내", "신규 채용 공고",
     {"title": "시민지원사업 안내", "description": "가람문화재단에서 주관합니다."}),
    ("여울문화재단 2026년도 시민 지원 사업", "여울문화재단 2025년도 시민 지원 사업",
     {"title": "2026년 시민지원사업 | 여울 문화 재단"}),
])
def test_bounded_compounds_can_win_a_single_read_slot(query, first, target):
    ranked = rank(query, [{"title": first}, target])
    selected, = select_candidates_for_read(ranked, 1)
    assert selected["title"] == target["title"]
    assert selected["meta_tier"] == "strong_meta"
    assert selected["intent_alignment"]["weak_short_terms"] == []
    assert selected["provider_local_rank"] == 2


@pytest.mark.parametrize("name", [
    "고운도시생태연구소장", "동고운도시생태연구소", "고운도시생태연구소2",
    "고운도시생태연구소_code", "고운도시생태연구소별관",
])
def test_a_longer_word_is_not_the_named_group(name):
    candidate, = rank(QUERY, [{"title": f"관측자료 XR 2 | {name}"}])
    assert candidate["intent_alignment"]["weak_short_terms"]
    assert candidate["meta_tier"] != "strong_meta"


@pytest.mark.parametrize(("extra", "hints"), [
    (" 사설", {"exclude_terms": ["사설"]}),
    ("", {"must_include": ['"확정 공고"']}),
    ("", {"context": "해양 관측"}),
    ("", {"exclude_terms": ["연구소"]}),
])
def test_spacing_does_not_remove_existing_constraints(extra, hints):
    candidate, = rank(QUERY, [{"title": TITLE + extra}], **hints)
    assert candidate["meta_tier"] != "strong_meta"
    if "must_include" in hints:
        assert candidate["intent_alignment"]["missing_must_include"] == hints["must_include"]


@pytest.mark.parametrize("other", ["XR20", "XR 20", "XR2.1", "FXR2", "XR2_code"])
def test_a_similar_identifier_does_not_gain_strength_from_the_organization_name(other):
    ranked = rank(QUERY, [{"title": TITLE.replace("XR 2", other)}, {"title": TITLE}])
    assert select_candidates_for_read(ranked, 1)[0]["title"] == TITLE


@pytest.mark.parametrize(("wanted", "other"), [
    ("XR-2", "XR-20"), ("XR-2", "XR-2.1"), ("2.1", "2.2"), ("2.1", "2.10"),
    ("2025년", "2024년"), ("C++", "C#"), ("C++의", "C#"), ("C#", "C++"),
])
def test_fused_institution_alone_cannot_replace_an_explicit_identifier(wanted, other):
    topic = "교육" if "C" in wanted else "관측"
    query = f"고운 도시 생태 연구소의 {wanted} {topic} 자료를 찾아줘"
    head = f"{wanted} {topic}"
    wrong = f"{topic}자료 {other} | 고운도시생태연구소"
    ranked = rank(query, [{"title": head}, {"title": wrong}])
    assert select_candidates_for_read(ranked, 1)[0]["title"] == head
    assert next(r for r in ranked if r["title"] == wrong)["intent_alignment"]["weak_short_terms"]


@pytest.mark.parametrize("label", ["XR-2", "2.1", "2025년", "C++", "C#"])
def test_exact_identifier_still_allows_the_fused_name(label):
    candidate, = rank(QUERY.replace("XR2", label), [{"title": TITLE.replace("XR 2", label)}])
    assert candidate["meta_tier"] == "strong_meta"


def test_a_spaced_identifier_keeps_the_whole_number():
    correct = TITLE.replace("XR 2", "XR2")
    ranked = rank(QUERY.replace("XR2", "XR 2"), [{"title": correct.replace("XR2", "XR20")}, {"title": correct}])
    assert select_candidates_for_read(ranked, 1)[0]["title"] == correct


def test_latin_particle_and_inflected_intent_preserve_the_original_and_exact_identifiers():
    question = "XR-2와 map과 배열의 위치를 고정하려면"
    plan = build_query_plan(question)
    assert plan.raw_query == question
    terms = matched_query_terms("XR-2 map 배열 위치 고정 안내", plan)
    assert {"xr-2와", "map과", "고정하려면"} <= set(terms)
    assert not matched_query_terms("XR-20 mapping", plan)
    assert not matched_query_terms("map", build_query_plan('"map과" 배열'))
    assert not matched_query_terms("고정", build_query_plan('"고정하려면" 배열'))


def test_no_compound_bonus_from_a_generated_title_or_a_quoted_query_fragment():
    [generated] = rank(QUERY, [{"title": TITLE, "title_generated": True}])
    quoted = QUERY.replace("고운 도시 생태", '"고운 도시 생태"')
    [literal] = rank(quoted, [{"title": TITLE}])
    assert generated["meta_tier"] != "strong_meta"
    assert literal["meta_tier"] != "strong_meta"


def test_denied_group_and_url_cannot_supply_the_join():
    denied, = rank(QUERY, [{"title": "XR2 관측 자료", "snippet": "고운도시생태연구소가 아닌 다른 기관"}])
    assert denied["intent_alignment"]["denied_only_terms"]
    assert denied["meta_tier"] != "strong_meta"
    [path], _ = rank_web_candidates(
        [{"title": "관측자료 XR 2", "url": url("고운도시생태연구소/")}],
        build_query_plan(QUERY),
    )
    assert path["meta_tier"] != "strong_meta"


def test_parallel_years_prefer_a_complete_matching_title_but_keep_both_readable():
    entries = [{"title": f"하늘 환경 연구소 {year}년 실태 보고서"} for year in (2024, 2025)]
    ranked = rank("하늘 환경 연구소 2025년 실태 보고서", entries)
    assert select_candidates_for_read(ranked, 1)[0]["title"] == entries[1]["title"]
    assert all(row["meta_tier"] == "strong_meta" for row in ranked)


@pytest.mark.parametrize(("first", "second"), [
    ("", "2025년"), ("2024년", "2025년 발행"), ("2024년", "2025년 이후"), ("2024년", "2025년 2023년"),
])
def test_unresolved_years_preserve_the_provider_guard(first, second):
    entries = [{"title": f"하늘 환경 연구소 {year} 실태 보고서"} for year in (first, second)]
    ranked = rank("하늘 환경 연구소 2025년 실태 보고서", entries)
    assert select_candidates_for_read(ranked, 1)[0]["title"] == entries[0]["title"]


@pytest.mark.parametrize("note", ["아님", "자료 없음", "해당 없음", "미제공", "공개 안 함", "미발표"])
def test_unavailable_or_denied_year_is_not_a_matching_parallel_heading(note):
    ranked = rank("하늘 환경 연구소 2025년 실태 보고서", [
        {"title": "하늘 환경 연구소 2024년 실태 보고서"},
        {"title": f"하늘 환경 연구소 실태 보고서 2025년 {note}"},
    ])
    assert select_candidates_for_read(ranked, 1)[0]["provider_local_rank"] == 1


def test_mixed_year_description_keeps_the_provider_guard():
    ranked = rank("하늘 환경 연구소 2025년 실태 보고서", [
        {"title": "하늘 환경 연구소 2024년 실태 보고서", "snippet": "2025년 관측도 포함"},
        {"title": "하늘 환경 연구소 2025년 실태 보고서"},
    ])
    assert select_candidates_for_read(ranked, 1)[0]["provider_local_rank"] == 1


def test_english_parallel_titles_keep_the_provider_guard():
    entries = [{"title": f"Ice lab {year} survey report"} for year in (2024, 2025)]
    ranked = rank("Ice lab 2025 survey report", entries)
    assert select_candidates_for_read(ranked, 1)[0]["title"] == entries[0]["title"]


def test_equivalent_titles_keep_local_prior_and_body_still_needs_its_own_support():
    ranked = rank(QUERY, [{"title": TITLE}, {"title": "고운 도시 생태 연구소 XR2 관측 자료"}])
    assert [row["provider_local_rank"] for row in ranked] == [1, 2]
    assert select_candidates_for_read(ranked, 1)[0]["selection_reason"] == "selected_provider_guard"
    alignment = evaluate_document_alignment(
        {"title": TITLE, "markdown": "주말 식당 휴무 일정과 예약 안내입니다."},
        build_query_plan(QUERY),
    )
    assert not alignment["eligible"]


@pytest.mark.parametrize("aligned", [False, True])
async def test_research_web_fetches_the_lead_then_checks_the_actual_body(make, aligned):
    service = make([
        ("other", "XR2 관측 자료", "신형 촬영 장비 사용 후기입니다."),
        ("lead", TITLE, "목록에서 원문으로 이동합니다."),
    ])
    body = (
        "# 고운 도시 생태 연구소\n\n고운 도시 생태 연구소의 XR2 관측 자료는 매월 15일 공개합니다."
        if aligned else "주말 식당 휴무 일정과 예약 안내입니다."
    )
    service.fetcher.routes[url("lead")] = response("lead", body)
    result = await service.research_web(QUERY, max_pages=1)
    assert [link for link, _ in service.fetcher.calls] == [url("lead")]
    assert bool(result["sections"]) is aligned
    assert archive_count(service) == int(aligned)
    if aligned:
        assert "매월 15일" in result["sections"][0]["text"]
