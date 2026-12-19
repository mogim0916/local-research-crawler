"""The documentation reader must not archive a superseded navigation page."""
from contextlib import aclosing
import hashlib
from unittest.mock import AsyncMock

import pytest

from local_crawler.network import CrawlerNetworkError, guard_redirects
from pdf_factory import make_text_pdf
from test_research_read_recovery import stock_service as stock_service, targets


ROOT = "https://museum.example.test/guide/"
START, NEXT, FINAL = (ROOT + name for name in ("a", "b", "c"))
OTHER = "https://other.example.test/"
QUERY = "해솔과학관의 개장 시간은 언제인가요?"


def refresh(url):
    return f'<meta http-equiv="refresh" content="0;url={url}">'


def html(hour=9, head=""):
    body = (f"<p>해솔과학관의 개장 시간은 매일 오전 {hour}시입니다. 입장 마감 후에는 입장이 불가능합니다. "
            "어린이도 마찬가지입니다.</p>") if hour else ""
    raw = (f'<html lang="ko"><head><title>해솔과학관 개장 시간</title>{head}</head>'
           f"<body><main><article>{body}</article></main></body></html>").encode()
    return 200, {"content-type": "text/html;charset=utf-8", "etag": f'"hour-{hour}"'}, raw


@pytest.fixture
def offline(stock_service):
    def make(routes, **options):
        service, wires, _ = stock_service(routes, **options)
        service.fetcher.interval = 0
        return service, wires

    return make


@pytest.mark.parametrize("reader", ["query_docs", "research_web"])
@pytest.mark.parametrize("old_hour", [None, 9])
async def test_refresh_resolves_before_body_selection_and_caching(offline, reader, old_hour):
    start = html(old_hour, refresh("b"))
    final = html(10)
    service, wires = offline({START: start, NEXT: (302, {"location": FINAL}, b"hop"), FINAL: final})
    service.discovery.search = AsyncMock(return_value={"status": "ok", "results": [{"url": START, "title": QUERY}]})
    async with aclosing(service):
        if reader == "research_web":
            result = await service.research_web(QUERY, max_pages=1)
        else:
            result = await service.query_docs(QUERY, root_url=ROOT, urls=[START])
        assert targets(wires) == [START, NEXT, FINAL]
        page, = result["pages"]
        assert page["url"] == START and page["final_url"] == FINAL
        stored = service.archive.get_stored(START, 3600)
        assert stored["devdocs"]["response_url"] == FINAL
        assert stored["devdocs"]["http_etag"] == '"hour-10"'
        assert stored["navigation"] == [{"from": START, "to": NEXT, "source": "meta_refresh"}]
        assert page["raw_sha256"] == hashlib.sha256(final[2]).hexdigest()
        assert "오전 9시" not in stored["markdown"]
        assert any("오전 10시" in section["text"] for section in result["sections"])
        for section in result["sections"]:
            assert section["text"] == stored["markdown"][slice(*section["char_range"])]
            assert section["content_sha256"] == hashlib.sha256(stored["markdown"].encode()).hexdigest()
        if reader == "research_web":
            assert result["limits"]["logical_fetch_calls"] == 2
            assert result["limits"]["downloaded_bytes"] == len(start[2]) + 3 + len(final[2])
            assert service.originals.read(stored["original"]) == final[2]
        else:
            assert result["limits"]["page_requests"] == 2
        replay = await service.query_docs(QUERY, root_url=ROOT, urls=[START])
        assert replay["pages"][0]["status"] == "cached" and replay["pages"][0]["final_url"] == FINAL
        assert replay["sections"] and targets(wires) == [START, NEXT, FINAL]


@pytest.mark.parametrize("head", [
    refresh(OTHER), refresh("b").replace("0;", "2;"), refresh("b") + refresh("c"),
    '<script>location.href="b"</script>', refresh("b").replace("<meta ", "<meta hidden "),
])
async def test_only_unique_public_immediate_same_origin_meta_navigates(offline, head):
    service, wires = offline({START: html(head=head)})
    service.devdocs.registry = [{"id": "museum", "scopes": [ROOT, OTHER]}]
    async with aclosing(service):
        result = await service.query_docs(QUERY, site="museum", urls=[START])
        assert any("오전 9시" in section["text"] for section in result["sections"])
        assert targets(wires) == [START]


@pytest.mark.parametrize("mode", ["query", "research", "recovery"])
@pytest.mark.parametrize("case", ["scope", "robots", "denied", "loop", "redirect", "policy", "policy_redirect"])
async def test_refused_refresh_never_falls_back_to_old_body(offline, mode, case):
    target = "/outside" if case == "scope" else NEXT
    response = {"denied": (403, {}, b""), "loop": html(head=refresh(START)),
                "redirect": (302, {"location": OTHER}, b""),
                "policy_redirect": (302, {"location": FINAL}, b"")}.get(case, html(10))
    routes = {START: html(head=refresh(target)), NEXT: response, FINAL: html(11), OTHER: html(12)}
    robots = {"museum.example.test": "User-agent: *\nDisallow: /guide/b"} if case == "robots" else None
    service, wires = offline(routes, robots=robots)
    service.devdocs.registry = [{"id": "museum", "scopes": [ROOT, OTHER]},
                                {"id": "catalog", "scopes": [NEXT if case == "policy" else FINAL],
                                 "access_policy": "metadata_only"}]
    async with aclosing(service):
        if mode == "query":
            result = await service.query_docs(QUERY, site="museum", urls=[START])
        else:
            result = await service.research_web(QUERY, site="museum", urls=[START],
                                                max_read_attempts=4 if mode == "recovery" else None)
            assert not result["pages"] and not result.get("unverified_excerpts")
            if mode == "recovery" and case.startswith("policy"):
                assert result["read_recovery"]["receipts"][0]["status"] == "metadata_only"
        assert targets(wires) == ([START] if case in {"scope", "robots", "policy"} else [START, NEXT])
        assert not result["sections"] and service.archive.get_stored(START, 3600) is None
        assert not service.originals.root.exists()


@pytest.mark.parametrize("limit", ["pages", "bytes", "redirect_bytes", "hops"])
async def test_mandatory_hops_share_limits(offline, limit):
    routes = {START: html(head=refresh(NEXT)), NEXT: (302, {"location": FINAL}, b"hop"), FINAL: html(10)}
    if limit == "hops":
        routes.update({NEXT: html(head=refresh(FINAL)), FINAL: html(head=refresh("d")),
                       ROOT + "d": html(head=refresh("e"))})
    service, wires = offline(routes)
    if limit == "bytes":
        service.devdocs.max_download_bytes = len(routes[START][2])
    elif limit == "redirect_bytes":
        service.devdocs.max_download_bytes = len(routes[START][2]) + len(routes[FINAL][2])
    async with aclosing(service):
        result = await service.query_docs(QUERY, root_url=ROOT, urls=[START], max_pages=1 if limit == "pages" else 8)
        assert result["limits"]["page_requests"] == {"pages": 1, "bytes": 1, "redirect_bytes": 2, "hops": 4}[limit]
        if limit in {"pages", "bytes"}:
            assert targets(wires) == [START]
        assert not result["sections"] and service.archive.get_stored(START, 3600) is None


async def test_narrower_scope_checks_cached_intermediate_destination(offline):
    outside = "https://museum.example.test/elsewhere"
    service, wires = offline({START: html(head=refresh(outside)), outside: html(head=refresh(FINAL)),
                                       FINAL: html(10)})
    async with aclosing(service):
        result = await service.research_web(QUERY, urls=[START])
        assert result["pages"][0]["final_url"] == FINAL
        narrow = await service.query_docs(QUERY, root_url=ROOT, urls=[START])
        assert not narrow["sections"] and narrow["pages"][0]["status"] == "redirect_out_of_scope"
        assert targets(wires) == [START, outside, FINAL]


async def test_refresh_keeps_outer_redirect_refusals(offline):
    service, wires = offline({START: html(head=refresh("b")),
                                       NEXT: (302, {"location": FINAL}, b""), FINAL: html(10)})

    def refuse(url):
        if url == FINAL:
            raise CrawlerNetworkError("Outside the caller scope", url=url)

    async with aclosing(service):
        with guard_redirects(refuse):
            result = await service.query_docs(QUERY, root_url=ROOT, urls=[START])
        assert targets(wires) == [START, NEXT]
        assert not result["sections"] and service.archive.get_stored(START, 3600) is None


async def test_registered_migration_cannot_reset_refresh_download_limit(offline):
    landing, final = html(head=refresh("b")), html(10)
    routes = {START: (302, {"location": OTHER + "a"}, b"hop"), OTHER + "a": landing, OTHER + "b": final}
    service, wires = offline(routes)
    service.devdocs.registry = [{"id": "museum", "scopes": [ROOT, OTHER]}]
    service.devdocs.max_download_bytes = len(landing[2]) + len(final[2])
    async with aclosing(service):
        result = await service.query_docs(QUERY, site="museum", urls=[START])
        assert targets(wires) == list(routes) and result["limits"]["page_requests"] == 3
        assert not result["sections"] and service.archive.get_stored(START, 3600) is None


async def test_refresh_does_not_expand_to_another_registered_origin_via_markdown(offline):
    link = f'<link rel="alternate" type="text/markdown" href="{OTHER}c.md">'
    routes = {START: html(head=refresh("b")), NEXT: html(10, link),
              OTHER + "c.md": (200, {"content-type": "text/markdown"}, b"# Foreign\nA different body.\n")}
    service, wires = offline(routes)
    service.devdocs.registry = [{"id": "museum", "scopes": [ROOT, OTHER]}]
    async with aclosing(service):
        result = await service.query_docs(QUERY, site="museum", urls=[START])
        assert targets(wires) == [START, NEXT]
        assert result["pages"][0]["final_url"] == NEXT


async def test_refresh_to_pdf_preserves_final_original_and_quote_hold(offline):
    raw = make_text_pdf(1, lambda _: "Opening hours are 10:00.")
    service, wires = offline({START: html(head=refresh("b")),
                                       NEXT: (200, {"content-type": "application/pdf"}, raw)})
    async with aclosing(service):
        result = await service.query_docs(QUERY, root_url=ROOT, urls=[START])
        stored = service.archive.get_stored(START, 3600)
        assert targets(wires) == [START, NEXT] and not result["sections"]
        assert stored["final_url"] == NEXT and service.originals.read(stored["original"]) == raw
        assert result["pages"][0]["raw_sha256"] == stored["original"]["sha256"]


@pytest.mark.parametrize("failure", ["redirect_loop", "timeout", "missing"])
async def test_failed_navigation_preserves_prior_capture_without_returning_it(offline, failure):
    async def timed_out():
        raise TimeoutError("Synthetic timeout")

    routes = {START: html(8), NEXT: {"redirect_loop": (302, {"location": START}, b""),
                                    "timeout": timed_out, "missing": (404, {}, b"")}[failure]}
    service, wires = offline(routes)
    async with aclosing(service):
        await service.research_web(QUERY, urls=[START])
        saved = service.archive.get_stored(START, 3600)
        assert "오전 8시" in saved["markdown"]
        routes[START] = html(head=refresh("b"))
        result = await service.research_web(QUERY, urls=[START], ttl_hours=0)
        assert not result["pages"] and not result["sections"] and result["failed_urls"]
        assert targets(wires) == [START, START, NEXT]
        assert service.archive.get_stored(START, 3600) == saved
        assert service.originals.read(saved["original"]) == html(8)[2]


async def test_third_hop_plain_text_does_not_inherit_markdown_hint_or_navigate(offline):
    start = START + ".md"
    literal = ('해솔과학관의 개장 시간은 오전 10시입니다. ' + refresh("e")).encode()
    routes = {start: html(head=refresh("b")), NEXT: html(head=refresh("c")), FINAL: html(head=refresh("d")),
              ROOT + "d": (200, {"content-type": "text/plain"}, literal)}
    service, wires = offline(routes)
    async with aclosing(service):
        result = await service.query_docs(QUERY, root_url=ROOT, urls=[start])
        assert targets(wires) == list(routes) and result["limits"]["page_requests"] == 4
        assert service.archive.get_stored(start, 3600)["markdown"] == literal.decode()


async def test_broken_refresh_on_verified_alternate_cannot_retry_the_old_url(offline):
    routes = {START + ".md": html(head=refresh("b")), NEXT: (404, {}, b""), START: html()}
    service, wires = offline(routes)
    service.devdocs.registry = [{"id": "museum", "scopes": [ROOT],
                                 "markdown_alternate": {"verified": True, "rule": "append_md"}}]
    async with aclosing(service):
        result = await service.query_docs(QUERY, site="museum", urls=[START])
        assert targets(wires) == [START + ".md", NEXT]
        assert not result["sections"] and service.archive.get_stored(START, 3600) is None
