"""Synthetic named-source reads share the existing budget and evidence checks."""

from copy import deepcopy
from unittest.mock import AsyncMock
from urllib.parse import quote

import pytest

from local_crawler._korean_institution import named_source_index
from local_crawler.discovery import WebDiscovery
from local_crawler.network import CrawlerNetworkError, FetchResult
from local_crawler.query_intent import build_query_plan, rank_web_candidates, select_candidates_for_read
from test_research_intent import archive_count, exact_sections, make as make


QUERY = "국립직물원 자수공예 바늘 매듭법 역할"
PROSE = "자수공예의 도구로 바늘과 실을 쓴다. 매듭법을 익혀 무늬를 만든다."
ART = "여울미술관의 윤초롱 작품 빛누리에는 나무판이 몇 장 쓰였나요?"
BIO = "윤초롱은 빛과 색을 이용하는 조각가이다. 전통과 현대를 아우르는 표현을 추구했다."
RECORD = "art.go.kr/detail?id=16&who=" + quote("윤초롱")


def leads(items):
    return [
        dict(url="https://" + path, title=title, snippet=snippet, source_engine="ddgs",
             provider_local_rank=i)
        for i, (path, title, snippet) in enumerate(items, 1)
    ]


def dictionary():
    return leads([
        ("intro.example.test/one", "매듭법 설명", "자수공예에 필요한 재료."),
        ("blog.example.test/a", "자수공예 매듭법과 바늘의 역할", "세 번째 수업입니다."),
        ("press.example.test/other", "자수공예와 매듭법", "실을 사러 가는 길."),
        ("blog.example.test/b", "자수공예 바늘 매듭법 역할", "자수공예란 무엇인가요?"),
        ("garam.go.kr/entry", "직물사전 : 표제어", PROSE),
    ])


def collection():
    return leads([
        ("press.example.test/article", "윤초롱 신작 빛누리 나무판 열두 장", "여울미술관의 소장 작품이다."),
        ("blog.example.test/first", "윤초롱 빛누리 비평", "여울미술관에서 선보인 작품입니다. 나무판이 열두 장 들어갔다."),
        ("m.blog.example.test/second", "윤초롱 빛누리 여울미술관 전시회", "작품을 소개한다. 나무 조각으로 이뤄진 장식이다."),
        (RECORD, "여울미술관 > 소장품 > 상세", BIO),
        ("art.go.kr/detail?id=16", "여울미술관 > 소장품 > 상세", BIO),
    ])


def ranks(rows):
    return [row["provider_local_rank"] for row in rows]


def service_with(make, rows, request):
    service = make([])
    service.discovery = WebDiscovery(None)
    service.discovery._health_identity = lambda name: f"{request.node.nodeid}:{name}"
    service.discovery._search_ddgs = AsyncMock(return_value=[
        {"href": r["url"], "title": r["title"], "body": r["snippet"]} for r in rows
    ])
    other = "# 반려 식물\n\n화분에 물을 주기 전에 겉흙이 충분히 말랐는지 살핍니다. 잎은 부드럽게 닦아 줍니다.".encode()
    for row in rows:
        url = row["url"]
        service.fetcher.routes[url] = FetchResult(url, other, "text/markdown", 200)
    return service


@pytest.mark.parametrize("destination", ["answer", "unrelated", "redirect"])
async def test_discovery_hint_can_reach_a_read_but_never_qualifies_a_body(make, request, destination):
    rows = dictionary()
    service = service_with(make, rows, request)
    url = rows[4]["url"]
    if destination != "unrelated":
        final = url if destination == "answer" else "https://www.garam.go.kr/entry"
        body = ("# 국립직물원\n\n자수공예 바늘 매듭법 역할 안내입니다. " + PROSE).encode()
        service.fetcher.routes[url] = FetchResult(final, body, "text/markdown", 200)
    result = await service.research_web(QUERY)
    service.discovery._search_ddgs.assert_awaited_once_with(QUERY, 12)
    assert [u for u, _ in service.fetcher.calls] == [rows[i]["url"] for i in (3, 0, 4)]
    assert result["limits"]["candidate_reads"] == result["limits"]["logical_fetch_calls"] == 3
    by_rank = {r["provider_local_rank"]: r for r in result["candidates"]}
    assert by_rank[4]["selection_reason"] == "selected_intent_top"
    assert by_rank[1]["selection_reason"] == "selected_provider_guard"
    assert by_rank[2]["selection_reason"] == "not_read_page_limit"
    assert by_rank[5]["provider_rank"] == 1
    assert by_rank[5]["fetched"] is (destination != "redirect")
    assert by_rank[5]["selection_reason"] == "selected_hybrid"
    assert not by_rank[5]["intent_alignment"]["metadata_is_body_evidence"]
    assert archive_count(service) == int(destination == "answer")
    assert {s["url"] for s in result["sections"]} == ({url} if destination == "answer" else set())
    exact_sections(result, service)
    if destination == "redirect":
        assert by_rank[5]["read_status"] == "redirect_out_of_scope"


async def test_a_creator_record_only_borrows_the_covered_host_slot(make, request):
    rows = collection()
    service = service_with(make, rows, request)
    result = await service.research_web(ART)
    service.discovery._search_ddgs.assert_awaited_once_with(ART, 12)
    assert [u for u, _ in service.fetcher.calls] == [r["url"] for r in (rows[0], rows[1], rows[3])]
    target = next(r for r in result["candidates"] if r["provider_local_rank"] == 4)
    assert target["fetched"] and target["provider_rank"] == 3 and target["meta_tier"] == "neutral_meta"
    assert target["intent_alignment"]["weak_short_terms"] == ["장"]
    assert "빛누리에는" in target["intent_alignment"]["missing_terms"]
    assert not result["sections"] and not archive_count(service)


async def test_failed_source_leaves_the_deferred_address_available_for_recovery(make, request):
    rows = dictionary()
    service = service_with(make, rows, request)
    service.fetcher.routes[rows[4]["url"]] = CrawlerNetworkError("missing", status_code=404)
    result = await service.research_web(QUERY, max_read_attempts=4, save_to_archive=False)
    service.discovery._search_ddgs.assert_awaited_once_with(QUERY, 12)
    assert [u for u, _ in service.fetcher.calls] == [rows[i]["url"] for i in (3, 0, 4, 1)]
    assert result["limits"]["candidate_reads"] == result["limits"]["logical_fetch_calls"] == 4
    assert result["limits"]["recovered_page_count"] == 1
    receipts = result["read_recovery"]["receipts"]
    assert receipts[3]["url"] == rows[1]["url"] and receipts[3]["status"] == "captured"
    assert receipts[4]["url"] == rows[2]["url"] and not receipts[4]["read_attempted"]


@pytest.mark.parametrize("query, source, before, after", [
    (QUERY, dictionary, [4, 1, 2], [4, 1, 5]),
    (ART, collection, [1, 2, 3], [1, 2, 4]),
])
@pytest.mark.parametrize("provider", ["ddgs", "searxng"])
def test_slots_and_recovery_preserve_scores_addresses_and_order(query, source, before, after, provider):
    rows = [dict(row, source_engine=provider) for row in source()]
    plan = build_query_plan(query)
    ranked, _ = rank_web_candidates(rows, plan)
    original = deepcopy(ranked)
    baseline = select_candidates_for_read(ranked, len(rows))
    assert ranks(baseline[:3]) == before
    assert ranks(select_candidates_for_read(ranked, 3, plan=plan)) == after
    recovered = select_candidates_for_read(ranked, len(rows), plan=plan, initial_pages=3)
    assert ranks(recovered) == [*after, *(r for r in ranks(baseline) if r not in after)]
    for limit in (1, 2, len(rows)):
        assert ranks(select_candidates_for_read(ranked, limit, plan=plan)) == ranks(baseline[:limit])
    for row in ranked:
        row.pop("selection_reason")
    assert ranked == original


@pytest.mark.parametrize("text", ["", "  ", " ？", " .", " ? "])
def test_empty_topic_has_no_ordering_hint(text):
    assert named_source_index(text, text, dictionary()) is None


def unchanged(rows, query=QUERY, *, read_stop=None, **hints):
    plan = build_query_plan(query, **hints)
    ranked, _ = rank_web_candidates(rows, plan)
    old = ranks(select_candidates_for_read(ranked, 3))
    assert ranks(select_candidates_for_read(ranked, 3, plan=plan, read_stop=read_stop)) == old


@pytest.mark.parametrize("query", [
    QUERY + " 비교", QUERY + " 2026년", QUERY + " 이후", QUERY + " 원작",
    QUERY + " 제외", QUERY + " 여울박물관과", QUERY + " site:garam.go.kr",
    QUERY.replace("국립직물원", "국립직물원이 아닌"), QUERY.replace("바늘", "‘바늘’"),
    '"국립직물원" 자수공예 바늘 매듭법 역할', "자수공예 바늘 매듭법 역할", "Needle knots in embroidery",
])
def test_no_implicit_source_for_general_competing_or_scoped_queries(query):
    unchanged(dictionary(), query)


@pytest.mark.parametrize("hints", [
    {"context": "금속"}, {"must_include": ["바늘"]}, {"exclude_terms": ["비단"]},
    {"scoped": True}, {"aliases": {"바늘": ["침"]}}, {"entity_type": "art_heritage"},
])
def test_explicit_constraints_are_untouched(hints):
    unchanged(dictionary(), **hints)


@pytest.mark.parametrize("index, changes", [
    (1, {"url": "https://other.example.test/a"}), (1, {"title": "국립직물원 매듭법과 바늘의 역할"}),
    (1, {"title": "자수공예 바늘의 역할"}), (1, {"title_generated": True}),
    (3, {"title_generated": True}), (4, {"title_generated": True}), (4, {"title": "공예사전 : 항목"}),
    (4, {"snippet": "‘" + PROSE + "’"}), (4, {"snippet": PROSE + " 자료 미제공"}),
    (4, {"snippet": PROSE + " 매듭법은 다루지 않습니다."}),
    (4, {"snippet": "국립의류원에서 발표한 내용입니다. " + PROSE}),
    (4, {"snippet": PROSE.replace("바늘과", "바늘꽃과")}),
    (4, {"url": "https://garam.go.kr.example.test/entry"}),
    (4, {"url": "https://garam.go.kr/entry?redirect=https%3A%2F%2Fother.test"}),
    (4, {"source_engine": "searxng"}), (4, {"source_engine": "openai_web_search"}),
])
def test_no_trade_for_a_distinct_lead_or_an_unreliable_match(index, changes):
    rows = dictionary()
    rows[index].update(changes)
    unchanged(rows)


@pytest.mark.parametrize("index", [1, 3, 4])
def test_stopped_destinations_do_not_supply_or_receive_a_slot(index):
    rows = dictionary()
    unchanged(rows, read_stop=lambda url: url == rows[index]["url"])


@pytest.mark.parametrize("index, changes", [
    (3, {"title": "여울미술관 > 소장품 > 목록"}),
    (3, {"title": "여울미술관장 > 소장품 > 상세"}),
    (3, {"title": "새빛미술관 > 소장품 > 상세", "snippet": BIO + " 여울미술관 제공"}),
    (3, {"snippet": "“" + BIO + "”"}),
    (3, {"snippet": BIO.replace("윤초롱은", "윤초롱이는")}),
    (3, {"snippet": BIO.replace("조각가이다", "평론가이다")}),
    (3, {"snippet": BIO + " 작품명은 봄소식이다."}),
    (3, {"snippet": BIO + " 여울미술관 소장품이 아닙니다."}),
    (3, {"url": "https://art.go.kr/detail?id=16&who=" + quote("윤초롱이")}),
    (3, {"url": "https://" + RECORD + "&who=" + quote("이달빛")}),
    (4, {"url": "https://" + RECORD.replace("16", "17")}),
    (2, {"title": "윤초롱 여울미술관 전시회"}),
    (2, {"title": "윤초롱 빛누리판 여울미술관 전시회"}),
    (1, {"title": "‘윤초롱 빛누리’ 비평"}),
])
def test_incidental_or_ambiguous_creator_is_insufficient(index, changes):
    rows = collection()
    rows[index].update(changes)
    unchanged(rows, ART)


@pytest.mark.parametrize("options", [
    {"language": "en"}, {"category": "news"}, {"domains": ["example.test", "garam.go.kr"]},
])
async def test_explicit_language_category_and_domains_keep_original_attempts(make, request, options):
    rows = dictionary()
    service = service_with(make, rows, request)
    await service.research_web(QUERY, save_to_archive=False, **options)
    assert [url for url, _ in service.fetcher.calls] == [rows[i]["url"] for i in (3, 0, 1)]
