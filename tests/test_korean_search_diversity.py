"""Offline candidate order for broad Korean web discovery."""

from unittest.mock import AsyncMock

import pytest

from local_crawler.discovery import WebDiscovery


def rows(*hosts):
    return [
        {"title": f"안내 {i}", "href": f"https://{host}.example.test/{i}"}
        for i, host in enumerate(hosts, 1)
    ]


@pytest.fixture
def discovery(monkeypatch, request):
    search = WebDiscovery(None)
    monkeypatch.setattr(search, "_health_identity", lambda name: f"{request.node.nodeid}:{name}")
    search._search_ddgs = AsyncMock(return_value=rows("a", "m.a", "www.a", "a", "b", "c"))
    return search


def ranks(answer):
    return [row["provider_local_rank"] for row in answer["results"]]


async def test_diversify_before_cutoff_without_extra_calls(discovery):
    discovery._openai_provider = AsyncMock()
    answer = await discovery.search("Orion 2.1 관람 방법", limit=4)
    assert ranks(answer) == [1, 2, 5, 6]
    discovery._search_ddgs.assert_awaited_once_with("Orion 2.1 관람 방법", 4)
    discovery._openai_provider.search.assert_not_awaited()
    (attempt,) = answer["attempts"]
    assert attempt["provider_metadata"]["host_diversified"] is True
    assert attempt["result_count"] == attempt["candidate_counts"]["examined"] == 6


async def test_only_third_and_later_per_host_deferred_in_provider_order(discovery):
    source = rows("a", "b", "a", "m.a", "b", "a", "www.b", "news.a", "blog.a")
    discovery._search_ddgs.return_value = [source[0], {}, *source]
    answer = await discovery.search("Orion", language="ko-KR")
    assert ranks(answer) == [1, 4, 5, 7, 10, 11, 6, 8, 9]
    assert {row["url"] for row in answer["results"]} == {item["href"] for item in source}
    counts = answer["attempts"][0]["candidate_counts"]
    assert counts["invalid"] == counts["duplicate"] == 1


@pytest.mark.parametrize(
    "query, options",
    [
        ("Orion guide", {}),
        ("관람", {"language": "en"}),
        ("관람", {"category": "admissions"}),
        ("관람", {"domains": ["example.test"]}),
        ("관람 SITE:archive", {}),
        ("관람 a.example.test에서", {}),
        ("관람 한빛.한국", {}),
        ("관람 https://archive/guide", {}),
        ('관람 "이용 안내"', {}),
        ("관람 「안내」", {"queries": ["관람 안내"]}),
        ("관람", {"queries": ["관람 site:a.example.test"]}),
    ],
)
async def test_keep_scoped_or_other_language_order(discovery, query, options):
    answer = await discovery.search(query, **options)
    assert ranks(answer) == list(range(1, 7))
    assert "host_diversified" not in answer["attempts"][0].get("provider_metadata", {})


async def test_single_host_order_and_receipt(discovery):
    discovery._search_ddgs.return_value = rows("a", "m.a", "a", "www.a")
    answer = await discovery.search("관람")
    assert ranks(answer) == [1, 2, 3, 4]
    assert "host_diversified" not in answer["attempts"][0]["provider_metadata"]


async def test_only_ddgs_changes_in_parallel(discovery):
    discovery._policy = "parallel"
    discovery.searxng_url = "https://search.example.test"
    discovery._search_searxng = AsyncMock(return_value=rows("d", "d", "d", "e"))
    answer = await discovery.search("관람")
    assert ranks(answer) == [1, 1, 2, 2, 5, 3, 6, 4, 3, 4]
