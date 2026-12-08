"""Opt-in generic discovery uses existing limits and scope checks."""

import pytest

from local_crawler.devdocs import DevDocs
from local_crawler.network import FetchResult

ROOT = "https://generic.example.test/"


class Fetcher:
    def __init__(self):
        self.calls = []

    async def fetch(self, url, **kwargs):
        self.calls.append((url, kwargs))
        if url == ROOT:
            body = ('<a href="noise/">일반 안내</a><a href="art/">반 고흐 자료</a>'
                    '<a href="https://elsewhere.test/a">반고흐</a>'
                    '<a href="http://127.0.0.1/">반고흐</a>')
        elif url == ROOT + "art/":
            body = '<a href="catalog.md">반고흐 원문</a><a href="deeper/">다음 색인</a>'
        elif url == ROOT + "noise/":
            body = "<p>일반 안내입니다.</p>"
        else:
            raise ValueError("HTTP missing fixture")
        return FetchResult(url, body.encode(), "text/html", 200, {})


@pytest.mark.parametrize("depth", [True, False, -1, 2, "1", None])
def test_generic_depth_constructor_rejects_non_integer_or_outside_contract(depth):
    with pytest.raises(ValueError, match="generic_link_depth"):
        DevDocs(Fetcher(), generic_link_depth=depth)


@pytest.mark.parametrize("depth,expected", [(0, False), (1, True)])
async def test_generic_depth_is_opt_in_query_focused_and_one_level(depth, expected):
    fetcher = Fetcher()
    result = await DevDocs(fetcher, generic_link_depth=depth).map_docs(root_url=ROOT, filter="반고흐", ttl_hours=0)
    urls = {row["url"] for row in result["entries"]}
    assert (ROOT + "art/catalog.md" in urls) is expected
    followed = [url for url, _ in fetcher.calls]
    assert (ROOT + "art/" in followed) is expected
    assert ROOT + "art/deeper/" not in followed
    assert not any("elsewhere" in url or "127.0.0.1" in url for url in followed)
    assert len(followed) <= 8
    if depth:
        assert followed.index(ROOT + "art/") < followed.index(ROOT + "noise/")
    assert all(options.get("scope_prefix") == ROOT for _, options in fetcher.calls)
    assert not any(options.get("respect_robots") is False for _, options in fetcher.calls)


async def test_registered_discovery_is_unchanged_by_generic_setting():
    registry = [{"id": "registered", "scopes": [ROOT], "discovery": {"llms_txt": [], "sitemap": []}}]
    fetcher = Fetcher()
    await DevDocs(fetcher, registry=registry, generic_link_depth=1).map_docs(site="registered", ttl_hours=0)
    assert [url for url, _ in fetcher.calls] == [ROOT]
    assert registry[0]["discovery"] == {"llms_txt": [], "sitemap": []}
