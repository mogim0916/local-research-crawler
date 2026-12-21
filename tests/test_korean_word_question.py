"""Synthetic word questions, with independent checks of sampling and source evidence."""

from copy import deepcopy
from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler.network import FetchResult
from local_crawler.query_formulation import formulate_provider_queries
from local_crawler.query_intent import (
    build_query_plan, evaluate_document_alignment, rank_web_candidates, section_alignment,
    select_candidates_for_read,
)
from local_crawler.query_language import query_tokens, quoted_literals
from local_crawler.universal_research import _apply_document_decision
from test_korean_institutional_reading import leads, ranks, service_with
from test_research_intent import make as make


QUERY = "국립말소리원 표준 발음법에 따르면 ‘눈길’은 어떻게 발음하나요?"
RULE = "국립말소리원 표준 발음법에 따르면 받침의 자리는 정해진 규칙에 따라 읽습니다. 이어지는 소리에 따라 달라지기도 합니다."
REPLY = "‘눈길’은 앞뒤 문맥에 따라 달리 읽는 예입니다. " + RULE
TITLE = "문답 (눈길 발음 질문) | 게시판 | 게시판 | 국립말소리원"


def pool():
    return leads([
        ("grammar.example.test/form", "'눈길을'은 어떻게 발음하나요?", "국립말소리원에 물은 내용을 요약했습니다."),
        ("words.go.kr/rules", "표준 발음법 | 국립말소리원", "표준 발음법에 대한 일반 원칙을 다룹니다."),
        ("words.go.kr/reply", TITLE, "표준대사전 관련 질문을 받습니다."),
        ("grammar.example.test/example", "'눈길'은 왜 이렇게 발음하나요?", "표준 발음법에 이런 내용이 있습니다."),
        ("daily.example.test/news", "눈길은 왜 그렇게 읽을까?", "국립말소리원의 표준 발음법을 살펴봅니다."),
    ])


@pytest.mark.parametrize("literal, particle", [
    ("‘고양이’", "가"), ("'경기도'", "는"), ('"소리는"', "을"), ("“통과”", "로"),
    ("‘은’", "은"), ("‘몇 날’", "에는"), ("‘소리’", "의"), ("'질문'", "이라고"),
])
@pytest.mark.parametrize("form", ["NFC", "NFD"])
def test_only_an_attached_particle_is_outside_the_quoted_literal(literal, particle, form):
    text = normalize(form, f"{literal}{particle} 조사 은")
    assert quoted_literals(text) == [normalize(form, literal[1:-1])]
    assert query_tokens(text) == [*literal[1:-1].split(), "조사", "은"]
    plan = build_query_plan(text)
    assert plan.raw_query == plan.provider_query == text
    assert plan._alias_lookup[literal[1:-1].split()[0]] == (literal[1:-1].split()[0],)


def test_apostrophes_and_incomplete_particle_boundaries_do_not_open_a_quote():
    text = "Mozart's students' notes don't explain Python’s 'is' operator."
    assert quoted_literals(text) == ["is"]
    assert query_tokens(text) == [
        "mozart", "students", "notes", "do", "not", "explain", "python", "is", "operator",
    ]
    assert quoted_literals("‘지명’은하수") == []
    assert query_tokens("‘지명’은하수") == ["지명", "은하수"]
    assert query_tokens("‘은’을 ‘는’과 비교") == ["은", "는", "비교"]


def test_two_spellings_do_not_reduce_to_one_word_or_lose_negation():
    query = "국립말소리원에 따르면 ‘한밤’은 왜 ‘한 밤’으로 쓰지 않나요?"
    plan = build_query_plan(query)
    assert plan.word_question is None and formulate_provider_queries(plan, query) == [query]
    assert plan.core_terms == ("국립말소리원에", "따르면", "한밤", "한", "밤", "쓰지", "않나요")
    assert plan.core_phrases[:2] == ("한밤", "한 밤")
    body = "국립말소리원에 따르면 ‘한밤’과 ‘한 밤’의 표기는 문맥을 참고하여 판단합니다."
    alignment = evaluate_document_alignment({"markdown": body}, plan)
    assert section_alignment(body, [], plan, alignment)["eligible"]


@pytest.mark.parametrize("text", [
    "", "‘눈길을’은 다릅니다.", "'눈길이'는 다른 표현입니다.", "‘눈길 따라’의 예입니다.",
    "첫눈길을 설명합니다.", "눈길잡이", "눈길이 아닙니다.", "‘눈길’은 다루지 않습니다.",
    "## 눈길", "> 눈길", "[눈길](https://example.test)", "https://example.test/눈길",
    "<span hidden>눈길</span>", "<code>눈길</code>",
])
def test_title_or_related_form_cannot_verify_an_absent_word(text):
    plan = build_query_plan(QUERY)
    page = {"title": "눈길 발음 질문", "markdown": RULE + "\n\n" + text}
    alignment = evaluate_document_alignment(page, plan)
    assert alignment["support_level"] == "weak_unverified"
    assert "눈길" not in alignment["positive_body_terms"]
    assert not alignment["semantic_truth_verified"]
    force = dict(choice="same_sense_relevant", choice_confidence=.98, score=3, score_confidence=.95)
    result = _apply_document_decision(deepcopy(alignment), force, page, plan)
    assert result["support_level"] == "weak_unverified"
    # A sibling passage with the exact word cannot qualify this passage.
    valid = evaluate_document_alignment({"markdown": REPLY}, plan)
    assert valid["level"] == "strong"
    assert not section_alignment(page["markdown"], ["눈길"], plan, valid)["eligible"]


@pytest.mark.parametrize("query", [
    QUERY.replace("‘눈길’은", "‘눈길’과 ‘비길’은"),
    QUERY.replace("표준", "시간을 비교한 표준"), QUERY.replace("표준", "이전 표준"),
    QUERY.replace("표준", "원작 표준"), QUERY.replace("표준", "2025년 표준"),
    QUERY.replace("표준", "말고 표준"), QUERY.replace("발음하나요", "발음하지 않나요"),
    QUERY.replace("‘눈길’은", "‘눈 오는 길’은"), QUERY.replace("‘눈길’은", "‘눈길'은"),
])
def test_other_quoted_requests_keep_their_own_constraints(query):
    plan = build_query_plan(query)
    assert plan.word_question is None
    assert formulate_provider_queries(plan, query) == [query]


@pytest.mark.parametrize("provider", ["ddgs", "searxng"])
@pytest.mark.parametrize("field", ["발음", "표기"])
def test_same_source_only_trades_the_last_slot_and_retains_the_recovery_tail(provider, field):
    plan = build_query_plan(QUERY.replace("발음", field))
    rows = [dict(row, source_engine=provider, title=row["title"].replace("발음", field),
                 snippet=row["snippet"].replace("발음", field)) for row in pool()]
    ranked, _ = rank_web_candidates(rows, plan)
    before = deepcopy(ranked)
    baseline = ranks(select_candidates_for_read(ranked, len(rows)))
    assert baseline[:3] == [1, 4, 2]
    assert ranks(select_candidates_for_read(ranked, 3, plan=plan)) == [1, 4, 3]
    assert ranks(select_candidates_for_read(ranked, 5, plan=plan, initial_pages=3)) == [1, 4, 3, 2, 5]
    for limit in (1, 2, 5):
        assert ranks(select_candidates_for_read(ranked, limit, plan=plan)) == baseline[:limit]
    for row in ranked:
        row.pop("selection_reason")
    assert ranked == before
    by_rank = {row["provider_local_rank"]: row for row in ranked}
    assert by_rank[1]["meta_tier"] != "strong_meta"
    assert by_rank[2]["meta_tier"] != "strong_meta"
    assert by_rank[3]["intent_alignment"]["weak_short_terms"] == ["표준"]


@pytest.mark.parametrize("options", [
    {"scoped": True}, {"context": "발음"}, {"entity_type": "concept_event"},
    {"aliases": {"눈길": ["설로"]}}, {"must_include": ["법령"]}, {"exclude_terms": ["질문"]},
])
def test_no_slot_hint_over_caller_constraints(options):
    plan = build_query_plan(QUERY, **options)
    ranked, _ = rank_web_candidates(pool(), plan)
    assert ranks(select_candidates_for_read(ranked, 3, plan=plan)) == ranks(select_candidates_for_read(ranked, 3))


def test_exact_word_does_not_override_caller_requirements():
    page = {"title": "필수자료", "markdown": REPLY}
    plan = build_query_plan(QUERY, must_include=["필수자료"])
    assert evaluate_document_alignment(page, plan)["reason"] == "missing_must_include"
    plan = build_query_plan(QUERY, exclude_terms=["다른자료"])
    page["markdown"] += " 다른자료 " * 10
    assert evaluate_document_alignment(page, plan)["reason"] == "excluded_by_intent"


@pytest.mark.parametrize("changes", [
    {"title": TITLE.replace("눈길", "눈길을")}, {"title": TITLE.replace("눈길", "'눈길을'")},
    {"title": TITLE.replace("발음", "표기")}, {"title": TITLE.replace("국립", "동국립")},
    {"title_generated": True}, {"snippet": "눈길은 다루지 않습니다."},
    {"snippet": "다솔연구원이 제공한 사례입니다."}, {"url": "https://words.go.kr/go?u=https%3a%2f%2felsewhere.test"},
    {"url": "https://elsewhere.go.kr/reply"}, {"source_engine": "searxng"},
])
def test_unsupported_titles_keep_ordinary_read_order(changes):
    rows = pool()
    rows[2].update(changes)
    plan = build_query_plan(QUERY)
    ranked, _ = rank_web_candidates(rows, plan)
    assert ranks(select_candidates_for_read(ranked, 3, plan=plan)) == ranks(select_candidates_for_read(ranked, 3))


@pytest.mark.parametrize("stopped", [1, 2])
def test_stopped_addresses_do_not_supply_or_receive_a_read(stopped):
    rows = pool()
    plan = build_query_plan(QUERY)
    ranked, _ = rank_web_candidates(rows, plan)
    assert ranks(select_candidates_for_read(
        ranked, 3, plan=plan, read_stop=lambda url: url == rows[stopped]["url"],
    )) == [1, 4, 2]


@pytest.mark.parametrize("content", [REPLY, RULE, REPLY.replace("눈길’", "눈길을’")])
async def test_discovery_reads_the_named_title_but_checks_the_answer_again(make, request, content):
    rows = pool()
    service = service_with(make, rows, request)
    url = rows[2]["url"]
    markdown = "# 답변\n\n" + content + "\n\n## 관련 규정\n\n" + RULE
    service.fetcher.routes[url] = FetchResult(url, markdown.encode(), "text/markdown", 200)
    result = await service.research_web(QUERY, save_to_archive=False)
    service.discovery._search_ddgs.assert_awaited_once_with(QUERY, 12)
    assert [u for u, _ in service.fetcher.calls] == [rows[i]["url"] for i in (0, 3, 2)]
    assert result["limits"]["logical_fetch_calls"] == result["limits"]["candidate_reads"] == 3
    lead = next(row for row in result["candidates"] if row["url"] == url)
    assert lead["selection_reason"] == "selected_hybrid"
    assert not lead["intent_alignment"]["metadata_is_body_evidence"]
    if content != REPLY:
        assert not result["sections"]
        assert result["unverified_excerpts"][0]["support_level"] == "weak_unverified"
        return
    section, = result["sections"]
    assert section["url"] == url and REPLY in section["text"] and not section["archive_saved"]
    assert section["text"] == markdown[slice(*section["char_range"])]
    assert section["content_sha256"] == sha256(markdown.encode()).hexdigest()
