"""Synthetic map identity, scope and timeout regressions; no network or DB."""

import time

import pytest

from local_crawler.devdocs import DevDocs
from local_crawler.network import CrawlerNetworkError, FetchResult
from local_crawler.read_budget import ReadBudget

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
        if isinstance(value, FetchResult):
            return value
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
        await docs._page(outside, [ROOT], None, 24, ReadBudget(fetcher, max_calls=1))
    assert fetcher.calls == []


@pytest.mark.parametrize("cold", [False, True])
@pytest.mark.parametrize("outside", ["final_url", "canonical_url"])
async def test_narrowed_scope_revalidates_cached_document_identity(cold, outside):
    url, final = ROOT + "start.md", OTHER + "actual.md"
    if outside == "final_url":
        response = FetchResult(final, b"# Keyword\n\nkeyword outside body.\n", "text/markdown", 200)
    else:
        html = (f'<html><head><title>Keyword</title><link rel="canonical" href="{final}"></head>'
                '<body><article><h1>Keyword</h1><p>' + "keyword original article. " * 100
                + "</p></article></body></html>")
        response = FetchResult(url, html.encode(), "text/html", 200)
    fetcher = Fetcher({url: response})
    saved = {}
    docs = DevDocs(fetcher, get_cached=lambda key, ttl: saved.get(key),
                   save_page=lambda page: saved.update({page["url"]: page}))
    wide = await docs.query_docs("keyword", root_url="https://docs.example.test/", urls=[url])
    assert wide["sections"]
    if cold:
        docs = DevDocs(fetcher, get_cached=lambda key, ttl: saved.get(key))
    count = len(fetcher.calls)
    narrow = await docs.query_docs("keyword", root_url=ROOT, urls=[url])
    if outside == "final_url":
        assert narrow["sections"] == []
        assert narrow["pages"][0]["status"] == "redirect_out_of_scope"
    else:
        # A valid in-scope body may declare a broader alias as canonical.
        # Match the fresh-network path's in-scope source fallback, without
        # rewriting the saved canonical evidence from the broader request.
        assert narrow["sections"] and narrow["pages"][0]["status"] == "cached"
        assert narrow["pages"][0]["canonical_url"] == url
        assert all(section["canonical_url"] == url for section in narrow["sections"])
        assert saved[url]["devdocs"]["canonical_url"] == final
    assert len(fetcher.calls) == count
    assert saved[url]["markdown"]


@pytest.mark.parametrize("cold", [False, True])
async def test_narrowed_scope_keeps_valid_cached_redirect_without_network(cold):
    url, final = ROOT + "start.md", ROOT + "actual.md"
    fetcher = Fetcher({url: FetchResult(final, b"# Keyword\n\nkeyword body.\n", "text/markdown", 200)})
    saved = {}
    docs = DevDocs(fetcher, get_cached=lambda key, ttl: saved.get(key),
                   save_page=lambda page: saved.update({page["url"]: page}))
    await docs.query_docs("keyword", root_url="https://docs.example.test/", urls=[url])
    if cold:
        docs = DevDocs(fetcher, get_cached=lambda key, ttl: saved.get(key))
    count = len(fetcher.calls)
    result = await docs.query_docs("keyword", root_url=ROOT, urls=[url])
    assert result["pages"][0]["status"] == "cached" and result["sections"]
    assert result["pages"][0]["final_url"] == final
    assert len(fetcher.calls) == count


@pytest.mark.parametrize("failure", [
    CrawlerNetworkError("Request exceeded its total time limit.", code="timeout"),
    CrawlerNetworkError("HTTP request failed (ReadTimeout).", code="timeout"),
    CrawlerNetworkError("Request timed out while waiting for the response.", code="timeout"),
    TimeoutError("download time limit"),
])
async def test_request_timeout_is_not_mislabeled_as_document_budget(failure):
    url = ROOT + "page.md"
    fetcher = Fetcher({url: failure})
    result = await DevDocs(fetcher).query_docs("keyword", root_url=ROOT, urls=[url])
    assert result["pages"][0]["status"] == "timeout"
    assert result["sections"] == []
