"""Cached policy hints do not grant access or trigger an extra robots fetch."""
import time

from protego import Protego

from local_crawler.devdocs import discover_docs
from local_crawler.network import FetchResult, SafeFetcher, _origin, _RobotsPolicy

ROOT = "https://unregistered.example.test/"


async def test_cached_hints_are_bounded_same_origin_and_expire_without_network():
    async def forbidden_dns(*args):
        raise AssertionError("cached hints must not perform DNS or HTTP")

    fetcher = SafeFetcher(resolver=forbidden_dns)
    try:
        lines = ["Sitemap: " + ROOT + f"sitemaps/{number}.xml" for number in range(12)]
        lines += ["Sitemap: https://private.example.test/map.xml", "Sitemap: http://unregistered.example.test/map.xml"]
        parser = Protego.parse("User-agent: *\nAllow: /\n" + "\n".join(lines))
        fetcher._robots[_origin(ROOT)] = _RobotsPolicy(parser, time.monotonic() + 60)
        assert fetcher.cached_sitemaps(ROOT) == [ROOT + f"sitemaps/{number}.xml" for number in range(5)]
        fetcher._robots[_origin(ROOT)] = _RobotsPolicy(parser, time.monotonic() - 1)
        assert fetcher.cached_sitemaps(ROOT) == []
        assert fetcher.cached_sitemaps("https://other.example.test/") == []
    finally:
        await fetcher.aclose()


async def test_discovery_uses_cached_custom_map_only_in_scope_and_budget():
    target = ROOT + "sitemaps/current.xml"
    item = ROOT + "guides/patch.md"

    class Fetcher:
        def __init__(self):
            self.calls = []

        def cached_sitemaps(self, url):
            return [target, "https://outside.example.test/map.xml"]

        async def fetch(self, url, **kwargs):
            self.calls.append((url, kwargs))
            assert kwargs.get("respect_robots", True)
            raw = (f'<urlset><url><loc>{item}</loc></url></urlset>' if url == target
                   else "<html><main>Public catalogue</main></html>").encode()
            return FetchResult(url, raw, "application/xml" if url == target else "text/html", 200)

    fetcher = Fetcher()
    result = await discover_docs(fetcher, ROOT, discovery={
        "llms_txt": [], "sitemap": [], "robots_sitemap_hints": True})
    assert any(row["url"] == item and row["source"] == "sitemap" for row in result["entries"])
    assert target in [url for url, _ in fetcher.calls]
    assert not any("outside" in url for url, _ in fetcher.calls)
    assert result["discovery"]["requests"] <= 8


async def test_cached_map_does_not_expand_explicit_subpath_scope():
    class Fetcher:
        def __init__(self):
            self.calls = []

        def cached_sitemaps(self, url):
            return [ROOT + "private/map.xml"]

        async def fetch(self, url, **kwargs):
            self.calls.append(url)
            return FetchResult(url, b"<html><p>Public source</p></html>", "text/html", 200)

    fetcher = Fetcher()
    await discover_docs(fetcher, ROOT + "public/", discovery={
        "llms_txt": [], "sitemap": [], "robots_sitemap_hints": True})
    assert ROOT + "private/map.xml" not in fetcher.calls
