"""Synthetic, offline coverage for optional attachment leads."""
import json
from types import SimpleNamespace

from pydantic_core import to_json
import pytest

from local_crawler import universal_research as research
from local_crawler.network import CrawlerNetworkError
from test_universal_research import check_sections, make_service as make_service, response, rows

ROOT = "https://culture.example.test/events/"
URL = ROOT + "notice"
QUERY = "Winter festival"


def notice(links, url=URL):
    html = f"""<html><title>Winter festival</title><body><main><h1>Winter festival</h1>
    <p>Winter festival opens in snowy mountains on Saturday. Registration is free for everyone.</p>
    {links}</main></body></html>"""
    return response(url, html, "text/html")


SCHEDULE = '<a href="schedule.pdf">Festival <strong>schedule</strong></a>'


@pytest.mark.parametrize("save", [True, False])
async def test_static_leads_are_unread_and_never_requested(make_service, save):
    links = SCHEDULE * 2 + """
        <a href="/events/form.DOCX">Application</a>
        <a href="안내.hwpx">안내문</a>
        <a href="book.epub">Book</a>
        <a href="fifth.pdf">Extra</a>"""
    service = make_service({URL: notice(links)})
    result = await service.research_web(QUERY, urls=[URL], save_to_archive=save)
    page, = result["pages"]
    items = page["document_links"]
    assert [item["format_hint"] for item in items] == ["pdf", "docx", "hwpx", "epub"]
    assert [item["link_text"] for item in items] == ["Festival schedule", "Application", "안내문", "Book"]
    assert items[0]["url"] == ROOT + "schedule.pdf"
    assert all(item["content_read"] is False and "Do not cite" in item["notice"]
               and item["discovery_basis"] == "static_html_anchor_href" for item in items)
    assert result["sections"] and all(section["url"] == URL for section in result["sections"])
    if save:
        check_sections(result, service)
        cached = await service.research_web(QUERY, urls=[URL])
        assert cached["pages"][0]["cached"] and cached["pages"][0]["document_links"] == items
    assert [url for url, _ in service.fetcher.calls] == [URL]
    assert rows(service) == int(save)


async def test_only_public_authored_links_in_scope(make_service):
    links = """
    <style>.invisible {display:none}</style>
    <nav><a href="menu.pdf">Menu</a></nav>
    <span class="invisible"><a href="css.pdf">Invisible</a></span>
    <a hidden href="hidden.pdf">Hidden</a>
    <a href="style.pdf" style="display:none">Hidden</a>
    <div aria-hidden="true"><a href="aria.pdf">Hidden</a></div>
    <details><summary>Expand</summary><a href="closed.pdf">Hidden</a></details>
    <a href="script.pdf" onclick="login()">Click first</a>
    <a href="icon.pdf"><span hidden>Hidden label</span></a>
    <a href="account.pdf">Sign in</a>"""
    for target in ("https://other.example.test/events/form.pdf", "//127.0.0.1/doc.pdf",
                   "https://user@culture.example.test/events/credential.pdf",
                   "/events/%2e%2e/out.pdf", "../outside.pdf", "login/file.pdf",
                   "file.pdf?signature=secret", "key.pdf?utm_token=secret",
                   "secret.pdf#token", "javascript:fake.pdf", "fake.hwp", "blocked.pdf"):
        links += f'<a href="{target}">Document</a>'
    service = make_service({URL: notice(links + SCHEDULE)})
    service.devdocs.registry = [{"id": "restricted", "access_policy": "metadata_only",
                                 "scopes": [ROOT + "blocked.pdf"]}]
    result = await service.research_web(QUERY, urls=[URL], root_url=ROOT)
    assert [item["url"] for item in result["pages"][0]["document_links"]] == [ROOT + "schedule.pdf"]


@pytest.mark.parametrize("extra", ['<base href="https://other.example.test/">', ""])
async def test_no_ambiguous_base_or_refused_target(make_service, extra):
    denied = ROOT + "schedule.pdf"
    service = make_service({URL: notice(extra + SCHEDULE), denied: CrawlerNetworkError(
        "denied", url=denied, status_code=403)})
    result = await service.research_web(QUERY, urls=[URL] if extra else [URL, denied])
    assert "document_links" not in result["pages"][0]


@pytest.mark.parametrize("stored", [True, False])
async def test_cache_requires_matching_original(make_service, monkeypatch, stored):
    service = make_service({URL: notice(SCHEDULE)})
    monkeypatch.setattr(service.originals, "enabled", stored)
    first = await service.research_web(QUERY, urls=[URL])
    assert first["pages"][0]["document_links"]
    if stored:
        monkeypatch.setattr(service.originals, "read", lambda ref: notice(SCHEDULE + "different").content)
    cached = await service.research_web(QUERY, urls=[URL])
    assert cached["pages"][0]["cached"] and "document_links" not in cached["pages"][0]
    assert len(service.fetcher.calls) == 1


async def test_links_use_only_spare_bytes(make_service, monkeypatch):
    # Isolate the link's byte cost from growth of the elapsed-time field.
    now = research.time.monotonic()
    monkeypatch.setattr(research, "time", SimpleNamespace(monotonic=lambda: now))
    service = make_service({URL: notice(SCHEDULE)})
    original = research._bounded
    baseline = {}

    def fit_exactly(result):
        result["decision_api"] = {"estimated_cost_usd": 0.00007}
        bounded = original(result)
        baseline.update(json.loads(json.dumps(bounded)))
        monkeypatch.setattr(research, "RESPONSE_BYTES", max(research._size(bounded), len(to_json(bounded))))
        return bounded

    monkeypatch.setattr(research, "_bounded", fit_exactly)
    result = await service.research_web(QUERY, urls=[URL])
    assert result == baseline and result["sections"]
    assert "document_links" not in result["pages"][0]
    assert max(research._size(result), len(to_json(result))) <= research.RESPONSE_BYTES


async def test_fastmcp_preserves_lead_and_first_citation(make_service):
    from fastmcp import Client
    from local_crawler.server import build_mcp

    service = make_service({URL: notice(SCHEDULE)})
    async with Client(build_mcp(service)) as client:
        call = await client.call_tool("research_web", {"query": QUERY, "urls": [URL]})
        result = call.structured_content
        text = call.content[0].text.encode()
        assert json.loads(text) == result
        assert result["pages"][0]["document_links"][0]["content_read"] is False
        assert result["sections"][0]["url"] == URL
        check_sections(result, service)
        assert max(len(text), research._size(result)) <= 48 * 1024


async def test_host_refusal_also_suppresses_other_leads(make_service):
    denied = ROOT + "forbidden"
    service = make_service({URL: notice(SCHEDULE), denied: CrawlerNetworkError(
        "denied", url=denied, status_code=403)})
    result = await service.research_web(QUERY, urls=[URL, denied])
    assert "document_links" not in result["pages"][0]


async def test_document_label_does_not_copy_query(make_service):
    links = '<a href="other.pdf">https://culture.example.test/?key=secret</a>'
    service = make_service({URL: notice(links + SCHEDULE)})
    result = await service.research_web(QUERY, urls=[URL], save_to_archive=False)
    items = result["pages"][0]["document_links"]
    assert [item["url"] for item in items] == [ROOT + "schedule.pdf"]
    assert [url for url, _ in service.fetcher.calls] == [URL]
    assert rows(service) == 0
