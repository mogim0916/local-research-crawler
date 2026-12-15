"""Regression checks for provider ordinals and evidence-bound intent gates."""

import hashlib
import json

import httpx
import pytest

from local_crawler.discovery import WebDiscovery
from local_crawler.query_intent import (
    build_query_plan, evaluate_document_alignment, rank_web_candidates,
    section_alignment, select_candidates_for_read,
)
from test_decision_rerank import _make_service
from test_discovery_orchestration import Official, engine, reply
from test_universal_research import check_sections, make_service as make_service, response, rows


@pytest.mark.parametrize("deduplicated_top", [False, True])
async def test_discovery_first_provider_rank_can_compete_for_a_read(make_service, monkeypatch, deduplicated_top):
    query = "Python asyncio tutorial"
    text = "# Python asyncio tutorial\n\nPython asyncio tutorial explains how tasks yield to the event loop."
    ddgs = [f"ddg-{i}" for i in range(3)]
    official = [ddgs[0] if deduplicated_top else "official-0", "official-1", "official-2"]
    prefix = "https://example.org/"
    service = make_service({prefix + path: response(prefix + path, text) for path in (*ddgs, *official)})
    await service.discovery.aclose()
    provider = Official(reply(*official))
    service.discovery = WebDiscovery(None, openai_provider=provider, discovery_policy="parallel")
    monkeypatch.setattr(WebDiscovery, "_health_identity", lambda _, name: f"w14-int:{deduplicated_top}:{name}")
    ddgs_calls = engine(monkeypatch, service.discovery, "ddgs", [
        {"url": prefix + path, "title": query, "snippet": text} for path in ddgs
    ])
    try:
        result = await service.research_web(query, max_pages=3)
        assert len(ddgs_calls) == len(provider.calls) == 1
        candidates = {candidate["url"]: candidate for candidate in result["candidates"]}
        expected = ddgs if deduplicated_top else [ddgs[0], official[0], ddgs[1]]
        assert [url for url, _ in service.fetcher.calls] == [prefix + path for path in expected]
        first_official = candidates[prefix + (official[1] if deduplicated_top else official[0])]
        assert first_official["provider_local_rank"] == (2 if deduplicated_top else 1)
        assert first_official["meta_tier"] == "neutral_meta"
        assert candidates[prefix + ddgs[1]]["intent_alignment"]["score"] - first_official["intent_alignment"]["score"] > 1.5
        assert rows(service) == len(expected)
        check_sections(result, service)
    finally:
        await service.aclose()


@pytest.mark.parametrize("rank", [None, False, -1, "1", 0, 2])
def test_legacy_or_later_provider_rank_cannot_claim_first_slot(rank):
    query = "Python asyncio tutorial"
    candidates = [
        {"source_engine": "ddgs", "title": query, "snippet": query, "provider_local_rank": 1},
        {"source_engine": "openai_web_search", "provider_local_rank": rank},
        {"source_engine": "ddgs", "title": query, "snippet": query, "provider_local_rank": 2},
    ]
    ranked, _ = rank_web_candidates(candidates, build_query_plan(query))
    assert [row["source_engine"] for row in select_candidates_for_read(ranked, 2)] == ["ddgs", "ddgs"]


def test_repeated_excluded_sense_cannot_count_overlapping_bigram_evidence_twice():
    plan = build_query_plan("Python web framework", exclude_terms=["Django"])
    body = "Django is a Python web framework. " * 5 + "Django Django Django."
    alignment = evaluate_document_alignment({"title": "Django: The Python web framework", "markdown": body}, plan)
    assert not alignment["eligible"] and alignment["reason"] == "excluded_by_intent"


@pytest.mark.parametrize("query", ["사회 운동", "사회운동"])
def test_unwanted_sense_can_demote_a_passage_without_banning_author_contrast(query):
    plan = build_query_plan(query, exclude_terms=["신체 운동"])
    allowed = "신체 운동이 아닌 사회 운동은 시민의 집합행동이다. 수치는 17.5이며 자동 환산하지 않았다."
    assert evaluate_document_alignment({"title": "시민의 집합행동", "markdown": allowed}, plan)["eligible"]
    first = section_alignment("사회 운동은 집합행동이다. 신체 운동도 언급한다.", [], plan, {"level": "strong"})
    repeated = section_alignment("사회 운동은 집합행동이다. 신체 운동, 신체 운동도 언급한다.", [], plan, {"level": "strong"})
    assert first["eligible"] and repeated["eligible"]
    assert repeated["score_multiplier"] <= first["score_multiplier"] < 1
    unrelated = evaluate_document_alignment({"title": "헬스", "markdown": "신체 운동은 심박수를 높인다."}, plan)
    assert unrelated["reason"] == "excluded_by_intent"
    positive = evaluate_document_alignment({
        "title": "시민의 집합행동", "markdown": allowed + " 사회 운동은 시민이 조직한다. 신체 운동도 언급한다.",
    }, plan)
    assert positive["eligible"]


async def test_relevant_comparison_remains_an_exact_excerpt(make_service):
    url = "https://example.org/comparison"
    text = "사회 운동은 신체 운동이 아닌 시민의 집합행동이다. 참여율은 17.5%이며 모든 집단에 적용되지 않는다."
    fetched = response(url, f"# 사회 운동\n\n{text}")
    service = make_service({url: fetched})
    try:
        result = await service.research_web("사회 운동", urls=[url], exclude_terms=["신체 운동"])
        assert any(text in section["text"] for section in result["sections"])
        check_sections(result, service)
        assert service.originals.read(service.archive.get(url, 3600)["original"]) == fetched.content
    finally:
        await service.aclose()


def test_author_noncoverage_is_distinct_from_reported_opinion_and_positive_evidence():
    plan = build_query_plan("GraphQL", scoped=True)
    for body, expected in [
        ("This document does not cover GraphQL. It explains relational database indexes.", "topical_denial_conflict"),
        ('This document does not cover "GraphQL".', "topical_denial_conflict"),
        ("They wrote, ‘The earlier draft is short. This document does not cover GraphQL.’ Then the editors discussed the draft.",
         "metadata_only_match"),
        ("> The earlier draft is short. This document does not cover GraphQL.\n\nThe editors discussed the draft.",
         "metadata_only_match"),
        ("This document does not cover GraphQL. GraphQL defines a query language.", "bare_meaning_unverified"),
    ]:
        result = evaluate_document_alignment({"title": "Notes", "markdown": body}, plan)
        assert result["reason"] == expected


@pytest.mark.parametrize("author_text,reason", [
    ("The editors reviewed feedback.", "metadata_only_match"),
    ("This article does not cover finance. The editors reviewed feedback.", "metadata_only_match"),
    ("This article does not cover Moon. The editors reviewed feedback.", "metadata_only_match"),
    ('This article does not cover "Moon Harbor".', "topical_denial_conflict"),
    ("This article does not cover Moon Harbor. Moon Harbor documents the harbour dispute.", "phrase_match"),
])
def test_quoted_multi_term_denial_requires_authored_evidence_for_the_same_terms(author_text, reason):
    body = f"> This document does not cover Moon Harbor.\n\n{author_text}"
    plan = build_query_plan("Moon Harbor")
    result = evaluate_document_alignment({"title": "Notes", "markdown": body}, plan)
    if reason == "metadata_only_match":
        assert result["denied_only_terms"] == ["moon", "harbor"]
    assert result["reason"] == reason


@pytest.mark.parametrize("kind,pointer,reason", [
    ("VideoGame", "", "partial_meaning_support"),
    ("VideoGame", "/mentions/0", "partial_meaning_support"),
    ("CreativeWork", "", "phrase_match"),
])
def test_specific_type_mismatch_is_soft_for_root_and_nested_records(kind, pointer, reason):
    plan = build_query_plan("Moon Harbor", entity_type="film_tv")
    result = evaluate_document_alignment({
        "title": "Moon Harbor", "markdown": "Moon Harbor follows players as they solve puzzles and build ships.",
        "structured_metadata": {"json_ld": [{
            "json_pointer": pointer, "types": [kind], "properties": {"name": "Moon Harbor"},
        }]},
    }, plan)
    assert result["reason"] == reason


_SCREEN_ADAPTATION = (
    "Moon Harbor reached cinemas in 2025. The screen adaptation was directed by Maya Chen "
    "and stars Lena Park as the harbour pilot. It premiered at the Venice festival, "
    "runs for 118 minutes, and adapts the final chapter while changing the ending."
)
_GAME_ONLY = (
    "Moon Harbor follows players as they solve puzzles and build ships. "
    "Players unlock new islands by completing challenges and charting the harbor."
)


def _game_page(heading, text):
    return ('<html><head><title>Moon Harbor</title><script type="application/ld+json">'
            '{"@context":"https://schema.org","@type":"VideoGame","name":"Moon Harbor"}'
            '</script></head><body><main><h1>Moon Harbor</h1>'
            '<p>Moon Harbor was released for home consoles in 2019.</p>'
            f'<h2>{heading}</h2><p>{text}</p></main></body></html>')


@pytest.mark.parametrize("heading,text,entity_type,mime,mode,expected", [
    ("Screen adaptation", _SCREEN_ADAPTATION, "film_tv", "html", "positive", "decision_semantic_alignment"),
    ("베네치아 최초 공개",
     "마야 첸이 연출했고 레나 박이 항구 도선사로 출연한다. 2025년 베네치아에서 처음 공개됐으며 "
     "상영 시간은 118분이다. 원작 마지막 장의 결말을 바꾸었다.",
     "film_tv", "html", "positive", "decision_semantic_alignment"),
    ("Screen adaptation", _GAME_ONLY, "film_tv", "html", "negative", "decision_off_sense"),
    ("Screen adaptation", _GAME_ONLY, "film_tv", "html", "off", "partial_meaning_support"),
    ("", "# Moon Harbor\n\n> This document does not cover Moon Harbor.\n\n"
     "This article does not cover finance. The editors discuss the quoted statement, "
     "its wording and the scope dispute between the two drafts.",
     "any", "markdown", "positive", "decision_semantic_alignment"),
    ("", "# Moon Harbor\n\n> This document does not cover Moon Harbor.\n\n"
     "This article does not cover Moon Harbor. It discusses finance.",
     "any", "markdown", "positive", "topical_denial_conflict"),
    ("", "# Moon Harbor\n\nRather than Moon Harbor, this guide covers regional finance.",
     "any", "markdown", "positive", "topical_denial_conflict"),
], ids=["cinema-adaptation", "korean-paraphrase", "game-only-negative", "game-only-off",
        "quoted-with-unrelated-denial", "authored-target-denial", "authored-target-contrast"])
async def test_research_routes_uncertain_type_and_quoted_denial_to_semantic_check(
    tmp_path, heading, text, entity_type, mime, mode, expected,
):
    source = _game_page(heading, text) if mime == "html" else text
    url = "https://fixture.example.test/w15-intent"
    stages = []

    def model(request):
        data = json.loads(request.content)["input"][1]["content"][1]["data"]
        if "documents" in data:
            stages.append("documents")
            choice = "off_sense_homonym" if mode == "negative" else "same_sense_relevant"
            score = 0.0 if mode == "negative" else 3.0
            answers = [
                {"type": "choice", "name": "doc_choice_0", "choice": choice, "confidence": .99},
                {"type": "score", "name": "doc_score_0", "score": score, "confidence": .99},
            ]
        else:
            stages.append("sections")
            answers = [
                {"type": "predicate", "name": f"sec_{passage['index']}",
                 "probability": .99 if text in passage["text"] else 0.0}
                for passage in data["passages"]
            ]
        return httpx.Response(200, json={"answers": answers})

    service = _make_service(tmp_path, {url: {
        "title": "Moon Harbor", "markdown": source, "mime": f"text/{mime}; charset=utf-8",
    }}, decision_transport=model, decisions_api=mode != "off")
    try:
        result = await service.research_web(
            "Moon Harbor", domains=["fixture.example.test"], max_pages=1, entity_type=entity_type,
        )
        page, = result["pages"]
        raw = source.encode("utf-8")
        assert page["raw_sha256"] == hashlib.sha256(raw).hexdigest()
        assert page["intent_alignment"]["reason"] == expected
        if mime == "html":
            assert page["intent_alignment"]["entity_signal"]["match"] == "conflict"
        saved = service.archive.get(url, 3600)
        if mode == "off":
            assert not stages
            assert page["intent_alignment"]["support_level"] == "weak_unverified"
            assert not page["archive_saved"] and saved is None
            handoff = result["intent_diagnostics"]["caller_handoff"]
            assert handoff["verification_required"] and not handoff["semantic_truth_verified"]
            assert result["sections"]
            assert all(row["intent_alignment"]["document_level"] == "weak" for row in result["sections"])
            return
        if expected != "decision_semantic_alignment":
            assert not page["archive_saved"] and saved is None
            assert not result["sections"]
            assert not result["unverified_excerpts"]
            assert stages == (["documents"] if mode == "negative" else [])
            return
        assert page["archive_saved"]
        assert service.originals.read(saved["original"]) == raw
        if mime == "markdown":
            assert stages == ["documents"]
            assert not result["sections"]
            assert "> This document does not cover Moon Harbor." in saved["markdown"]
            assert "This article does not cover finance." in saved["markdown"]
            return
        assert stages == ["documents", "sections"]
        section, = result["sections"]
        start, end = section["char_range"]
        assert text in section["text"]
        assert section["text"] == saved["markdown"][start:end]
        assert section["content_sha256"] == hashlib.sha256(saved["markdown"].encode("utf-8")).hexdigest()
        assert section["raw_sha256"] == page["raw_sha256"]
    finally:
        await service.aclose()
