"""Synthetic map identity, scope and timeout regressions; no network or DB."""

import time

import pytest

from local_crawler.devdocs import DevDocs, _Budget
from local_crawler.network import CrawlerNetworkError, FetchResult

ROOT = "https://docs.example.test/guide/"
OTHER = "https://docs.example.test/reference/"


class Fetcher:
    def __init__(self, rows):
        self.rows, self.calls = rows, []

    async def fetch(self, url, **kwargs):
        self.calls.append((url, kwargs))
        value = self.rows.get(url)
        if value is None:
            raise CrawlerNetworkError("Synthetic endpoint absent", url=url, status_code=404)
        if isinstance(value, Exception):
            raise value
        return FetchResult(url, value.encode("utf-8"), "text/plain", 200)


def site(identifier, scopes, index):
    return {"id": identifier, "scopes": scopes, "discovery": {"llms_txt": [index], "sitemap": []}}


@pytest.mark.parametrize("registered_first", [True, False])
async def test_registered_and_user_root_maps_do_not_share_different_scopes(registered_first):
    index = ROOT + "llms.txt"
    fetcher = Fetcher({index: f"- [Local]({ROOT}local.md)\n- [Other]({OTHER}other.md)\n"})
    docs = DevDocs(fetcher, registry=[site("synthetic", [ROOT, OTHER], index)])
    if registered_first:
        registered = await docs.map_docs(site="synthetic")
        user = await docs.map_docs(root_url=ROOT)
    else:
        user = await docs.map_docs(root_url=ROOT)
        registered = await docs.map_docs(site="synthetic")
    assert {row["url"] for row in registered["entries"]} == {ROOT + "local.md", OTHER + "other.md"}
    assert [row["url"] for row in user["entries"]] == [ROOT + "local.md"]
    count = len(fetcher.calls)
    cached = await docs.map_docs(root_url=ROOT)
    assert len(fetcher.calls) == count and cached["discovery"]["requests"] == 0


async def test_same_root_and_scopes_but_different_discovery_indexes_get_separate_maps():
    index_a, index_b = ROOT + "a.txt", ROOT + "b.txt"
    fetcher = Fetcher({index_a: f"- [First]({ROOT}first.md)\n", index_b: f"- [Second]({ROOT}second.md)\n"})
    docs = DevDocs(fetcher, registry=[site("a", [ROOT], index_a), site("b", [ROOT], index_b)])
    first = await docs.map_docs(site="a")
    second = await docs.map_docs(site="b")
    assert [row["url"] for row in first["entries"]] == [ROOT + "first.md"]
    assert [row["url"] for row in second["entries"]] == [ROOT + "second.md"]
    assert any(url == index_b for url, _ in fetcher.calls)


@pytest.mark.parametrize("cached", [False, True])
async def test_page_scope_is_validated_before_cache_or_fetch(cached):
    fetcher = Fetcher({})
    docs = DevDocs(fetcher)
    outside = OTHER + "outside.md"
    if cached:
        docs._pages[outside] = (time.time(), {"markdown": "# Outside\nPrivate test sentinel\n"})
    with pytest.raises(ValueError, match="scope"):
        await docs._page(outside, [ROOT], None, 24, _Budget(fetcher, max_pages=1))
    assert fetcher.calls == []


@pytest.mark.parametrize("failure", [
    CrawlerNetworkError("Request exceeded its total time limit."),
    CrawlerNetworkError("HTTP request failed (ReadTimeout)."),
    ValueError("Request timed out while waiting for the response."),
    TimeoutError("download time limit"),
])
async def test_request_timeout_is_not_mislabeled_as_document_budget(failure):
    url = ROOT + "page.md"
    fetcher = Fetcher({url: failure})
    result = await DevDocs(fetcher).query_docs("keyword", root_url=ROOT, urls=[url])
    assert result["pages"][0]["status"] == "timeout"
    assert result["sections"] == []
