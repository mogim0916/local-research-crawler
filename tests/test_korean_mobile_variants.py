"""Offline DDGS read selection with distinct mobile and desktop source addresses."""

import pytest

from local_crawler.network import CrawlerNetworkError, FetchResult
from local_crawler.query_intent import build_query_plan, rank_web_candidates, select_candidates_for_read
from test_research_intent import archive_count, exact_sections, make as make


QUERY = "솔마을수목원 별빛정원 야간 개방"
MOBILE = "https://m.blog.example.test/author/123"
DESKTOP = "https://blog.example.test/author/123"
OTHER = "https://blog.example.test/author/456"
GUIDE = "https://park.example.test/guide"
TITLE = QUERY + " 방문 후기"
BODY = "# 솔마을수목원\n\n솔마을수목원 별빛정원 야간 개방 일정은 금요일 저녁입니다.".encode()


def leads():
    return [
        {"url": addr, "title": title, "provider_local_rank": i, "source_engine": "ddgs"}
        for i, (addr, title) in enumerate([
            (MOBILE, TITLE), (DESKTOP, TITLE), (OTHER, QUERY + " 산책 기록"),
            (GUIDE, "솔마을수목원 별빛정원 개방시간"),
        ], 1)
    ]


def setup(make, rows):
    service = make([])

    async def discover(query, **kwargs):
        return {"status": "ok", "results": rows}

    service.discovery.search = discover
    for row in rows:
        addr = row["url"]
        body = BODY if addr == GUIDE else "# 꽃다발 포장\n\n꽃다발 포장과 배송에 관한 안내입니다.".encode()
        service.fetcher.routes[addr] = FetchResult(addr, body, "text/markdown", 200)
    return service


@pytest.mark.parametrize(("first", "second", "language"), [
    (MOBILE, DESKTOP, None), (DESKTOP, MOBILE, "ko-KR"),
])
async def test_keep_first_address_and_try_a_new_title_without_promoting_its_metadata(
    make, first, second, language,
):
    rows = leads()
    rows[0]["url"], rows[1]["url"] = first, second
    service = setup(make, rows)
    result = await service.research_web(QUERY, language=language)
    assert [addr for addr, _ in service.fetcher.calls] == [first, OTHER, GUIDE]
    assert result["limits"]["candidate_reads"] == result["limits"]["logical_fetch_calls"] == 3
    by_url = {row["url"]: row for row in result["candidates"]}
    assert set(by_url) == {first, second, OTHER, GUIDE}
    assert by_url[first]["selection_reason"] == "selected_provider_guard"
    assert by_url[second]["selection_reason"] == "not_read_page_limit"
    assert not by_url[second]["fetched"] and by_url[second]["provider_local_rank"] == 2
    assert by_url[GUIDE]["meta_tier"] == "demoted_meta"
    assert by_url[GUIDE]["intent_alignment"]["weak_short_terms"] == ["개방"]
    assert not by_url[GUIDE]["intent_alignment"]["metadata_is_body_evidence"]
    assert {s["url"] for s in result["sections"]} == {GUIDE}
    assert archive_count(service) == 1
    exact_sections(result, service)


async def test_deferred_address_remains_in_the_existing_recovery_order(make):
    service = setup(make, leads())
    service.fetcher.routes[MOBILE] = CrawlerNetworkError("missing", status_code=404)
    result = await service.research_web(QUERY, max_read_attempts=4, save_to_archive=False)
    assert [addr for addr, _ in service.fetcher.calls] == [MOBILE, OTHER, GUIDE, DESKTOP]
    receipt = result["read_recovery"]["receipts"][-1]
    assert receipt["url"] == DESKTOP and receipt["status"] == "captured"
    assert result["limits"]["recovered_page_count"] == 1
    assert result["limits"]["candidate_reads"] == 4 and result["limits"]["pages_read"] == 3
    assert not archive_count(service)


async def test_metadata_only_destination_does_not_displace_a_readable_address(make):
    service = setup(make, leads())
    service.devdocs.registry = [{"id": "guide", "access_policy": "metadata_only", "scopes": [GUIDE]}]
    result = await service.research_web(QUERY, save_to_archive=False)
    assert [addr for addr, _ in service.fetcher.calls] == [MOBILE, DESKTOP, OTHER]
    guide = next(row for row in result["candidates"] if row["url"] == GUIDE)
    assert guide["followup_blocked_reason"] == "metadata_only"


@pytest.mark.parametrize("options", [
    {"language": "en"}, {"category": "news"}, {"domains": ["example.test"]},
    {"domains": ["blog.example.test", "park.example.test"]},
    {"urls": [MOBILE, DESKTOP, OTHER, GUIDE]}, {"domains": ["blog.example.test"]},
])
async def test_explicit_constraints_keep_requested_order_and_domain_filter(make, options):
    service = setup(make, leads())
    result = await service.research_web(QUERY, save_to_archive=False, **options)
    assert [addr for addr, _ in service.fetcher.calls] == [MOBILE, DESKTOP, OTHER]
    if options.get("domains") == ["blog.example.test"]:
        assert GUIDE not in {row["url"] for row in result["candidates"]}


def select(rows, query=QUERY, pages=3, **hints):
    plan = build_query_plan(query, **hints)
    ranked, _ = rank_web_candidates(rows, plan)
    return [row["url"] for row in select_candidates_for_read(ranked, pages, plan=plan)]


@pytest.mark.parametrize("changes", [
    {"url": DESKTOP.replace("https:", "http:")}, {"url": DESKTOP.replace(".test", ".test:444")},
    {"url": DESKTOP + "/"}, {"url": DESKTOP + "?view=other"},
    {"url": DESKTOP.replace("blog.", "www.blog.")},
    {"url": DESKTOP.replace("blog.", "m.m.blog.")},
    {"title": TITLE + "!"}, {"title_generated": True}, {"source_engine": "searxng"},
])
def test_only_one_mobile_label_can_differ(changes):
    rows = leads()
    rows[1].update(changes)
    assert select(rows) == [MOBILE, rows[1]["url"], OTHER]


@pytest.mark.parametrize("changes", [
    {"title": "기온과 강수량"}, {"title": "야간 개방"}, {"title": "솔마을수목원 개방시간"},
    {"title": "솔마을수목원 별빛정원이 아닌 다른 장소"}, {"title_generated": True},
    {"title": "동솔마을수목원 별빛정원 개방시간"},
    {"title": "다른 이름", "snippet": QUERY},
    {"url": "https://blog.example.test/author/777"},
])
def test_no_substitute_from_unrelated_or_conflicting_metadata(changes):
    rows = leads()
    rows[-1].update(changes)
    assert select(rows) == [MOBILE, DESKTOP, OTHER]


@pytest.mark.parametrize(("query", "hints"), [
    ("Garden evening opening hours", {}), (QUERY + " 비교", {}), (QUERY + " 원작", {}),
    (QUERY + " 2026년", {}), (QUERY, {"context": "입장료"}), (QUERY, {"exclude_terms": ["시간"]}),
    (QUERY, {"must_include": ["개방"]}), (QUERY, {"scoped": True}),
])
def test_language_scope_comparison_and_hints_keep_the_old_selection(query, hints):
    rows = leads()
    for row in rows:
        row["title"] = query
    assert select(rows, query, **hints) == [MOBILE, DESKTOP, OTHER]


def test_keep_one_read_and_full_pool_order_and_all_non_ddgs_leads():
    rows = leads()
    assert select(rows, pages=1) == [MOBILE]
    assert select(rows, pages=4) == [MOBILE, DESKTOP, OTHER, GUIDE]
    assert select(rows[:3]) == [MOBILE, DESKTOP, OTHER]
    assert select([dict(row, source_engine="searxng") for row in rows]) == [MOBILE, DESKTOP, OTHER]


def test_skip_a_sparse_result_and_use_the_first_matching_new_host():
    rows = leads()
    rows[0]["url"] += "?part=2"
    rows[1]["url"] += "?part=2"
    rows.insert(3, {"url": "https://first.example.test/", "source_engine": "ddgs", "title": "주말"})
    assert select(rows) == [MOBILE + "?part=2", OTHER, GUIDE]
    rows[-1]["title"] = QUERY + " 공지"
    assert select(rows, pages=2) == [MOBILE + "?part=2", GUIDE]


def test_blank_or_potentially_truncated_titles_cannot_establish_a_pair():
    rows = leads()
    rows[0]["title"] = rows[1]["title"] = TITLE.ljust(600, "가")
    assert select(rows) == [MOBILE, DESKTOP, OTHER]
    rows[0]["title"] = rows[1]["title"] = ""
    rows[0]["snippet"] = rows[1]["snippet"] = QUERY
    assert select(rows) == [MOBILE, OTHER, DESKTOP]


def test_a_later_guard_slot_is_not_reserved_for_a_second_copy_of_the_same_lead():
    query = "가람자료관 자료에서 대보름에 달맞이를 즐기는 이유를 찾아줄래?"
    title = "대보름에 달맞이를 즐기는 이유는 무엇인가요?"
    items = [
        ("https://outside.example.test/", "달맞이", "일상 산책 " * 24),
        (GUIDE, "달맞이 | 가람자료관 어린이관", "대보름에 밝은 달을 맞이합니다."),
        (DESKTOP, title, ""), (MOBILE, title, ""),
        (OTHER, "대보름에 달맞이 즐기는 이유를 소개합니다", ""),
    ]
    rows = [dict(url=url, title=name, snippet=desc, source_engine="ddgs", provider_local_rank=i)
            for i, (url, name, desc) in enumerate(items, 1)]
    assert select(rows, query) == [DESKTOP, OTHER, GUIDE]
    plan = build_query_plan(query)
    ranked, _ = rank_web_candidates(rows, plan)
    all_rows = select_candidates_for_read(ranked, len(rows), plan=plan, initial_pages=3)
    assert [row["url"] for row in all_rows][:4] == [DESKTOP, OTHER, GUIDE, MOBILE]
    assert len({row["url"] for row in all_rows}) == len(rows)
