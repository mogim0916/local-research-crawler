"""Synthetic HTML and archive-only projection tests."""

from datetime import datetime, timedelta
from hashlib import sha256
import json

from fastapi.testclient import TestClient
from fastmcp import Client
from pydantic_core import to_json
import pytest

from local_crawler.config import Settings
from local_crawler.extraction import extract_html_page
from local_crawler.network import FetchResult
from local_crawler.scrape_fields import FIELDS, select_fields
from local_crawler.server import build_mcp, create_http_app
from local_crawler.service import CrawlerService

URL = "https://source.example/news"
TOKEN = "synthetic-token-access-for-offline-only"
HTML = b"""<html><head><title>Title</title></head><body><main><div itemprop="articleBody">
<h1>Testing</h1><p>Something <a href="/go">read more</a>.</p>
<table><caption>annual</caption><tr><th>year</th><th>count</th></tr>
<tr><th>2027</th><td>12</td></tr></table></div></main></body></html>"""


class Fetcher:
    calls = 0

    async def fetch(self, url, **kwargs):
        assert url == URL
        self.calls += 1
        return FetchResult(URL, HTML, "text/html", 200, {})

    async def aclose(self):
        pass


def crawler(tmp_path):
    return CrawlerService(Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox",
                                   bearer_token=TOKEN), fetcher=Fetcher())


@pytest.mark.asyncio
async def test_fields_archive_and_mcp(tmp_path):
    service = crawler(tmp_path)
    async with Client(build_mcp(service)) as client:
        default = await service.scrape_url(URL, mode="static")
        assert "links" not in default and "markdown" in default
        reply = await client.call_tool("scrape_url", {"url": URL, "fields": list(FIELDS)})
        selected = reply.structured_content
        assert selected["metadata"]["title"] == "Testing"
        assert selected["quote_eligible"] is False
        link, = selected["links"]
        assert link["content_read"] is False and link["label"] == "read more"
        text = selected["markdown"]
        assert text[link["start"]:link["end"]] == "[read more](https://source.example/go)"
        table, = selected["tables"]
        assert text[slice(*table["caption_span"])] == "<caption>annual</caption>"
        cell = table["rows"][1]["cells"][1]
        assert {text[slice(*span)] for span in cell["header_spans"]} == {"<th>2027</th>", "<th>count</th>"}
        hint = selected["read_archive_hint"]
        assert hint["expected_content_sha256"] == sha256(text.encode()).hexdigest()
        assert service.read_archive(**dict(hint, offset=table["start"]))["markdown"].startswith(table["source"])
        assert service.fetcher.calls == 1
        page = service.archive.get_stored(URL, 10**12)
        page["markdown"] += " changed"
        stamp = datetime.fromisoformat(page["fetched_at"])
        earlier, later = stamp - timedelta(seconds=1), stamp + timedelta(seconds=1)
        service.archive.save_capture(page | {"fetched_at": earlier.isoformat()}, fetched_at=earlier.timestamp())
        assert service.read_archive(**hint)["markdown"] == text
        service.archive.save_capture(page | {"fetched_at": later.isoformat()}, fetched_at=later.timestamp(),
                                     require_current=True)
        assert service.read_archive(URL)["markdown"] == page["markdown"]
        with pytest.raises(ValueError, match="content_sha256"):
            service.read_archive(**hint)
    await service.aclose()


def test_http_selection(tmp_path):
    service = crawler(tmp_path)
    with TestClient(create_http_app(service.settings, service)) as client:
        response = client.post("/api/scrape", headers={"Authorization": f"Bearer {TOKEN}"},
                               json={"url": URL, "mode": "static", "fields": ["links"]})
        assert response.status_code == 200, response.text
        assert response.json()["links"][0]["url"] == "https://source.example/go"
        assert "markdown" not in response.json()


@pytest.mark.asyncio
async def test_invalid_requests(tmp_path):
    service = crawler(tmp_path)
    for value in [[], ["x"], "links", ["links", "links"], [{}]]:
        with pytest.raises(ValueError):
            await service.scrape_url(URL, fields=value)
    for extra in [{"pages": "1"}, {"include_source_images": True}]:
        with pytest.raises(ValueError):
            await service.scrape_url(URL, fields=["links"], **extra)
    assert service.fetcher.calls == 0
    for page in [{"historical_source": "archived_html_extraction"}, {"engine": "pypdf"}]:
        with pytest.raises(ValueError, match="HTML"):
            select_fields(page, ["links"], service.archive)
    await service.aclose()


@pytest.mark.asyncio
async def test_unsafe_and_unbound_links_budget_and_missing_archive(tmp_path):
    service = crawler(tmp_path)
    page = dict(extract_html_page(HTML, URL), url=URL, final_url=URL)
    unsafe = ["https://127.0.0.1/file", "https://public.example/file?token=secret",
              "https://name:secret@public.example/file", "https://a.local/file",
              "https://127.1/file", "https://a.example/private/file"]
    page["links"].extend([*unsafe, "https://public.example/code"])
    page["markdown"] += "\n\n`[code](https://public.example/code)`\n\n" + " ".join(
        f"[bad]({url})" for url in unsafe)
    value = select_fields(page, ["links"], service.archive)
    assert len(value["links"]) == 1 and "secret" not in str(value)
    assert "read_archive_hint" not in value and not value["archive_saved"]
    protected = select_fields(page, list(FIELDS), service.archive)
    assert "secret" not in str(protected) and protected["omissions"]["markdown"] == ["filtered_url"]
    page["markdown"] = page["markdown"].split(" [bad]")[0]
    page.update(title="🙂" * 10000, authors=[{"token": "secret"}], engine={}, content_sha256="wrong")
    page["markdown"] += "\n\n" + "🙂\x01한" * 25000
    value = select_fields(page, list(FIELDS), service.archive)
    assert "authors" not in value["metadata"] and "title" not in value["metadata"]
    assert value["truncated"] and value["markdown"] == page["markdown"][:value["next_offset"]]
    assert len(to_json(value)) <= 48 * 1024
    assert len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode()) <= 48 * 1024
    await service.aclose()


@pytest.mark.asyncio
async def test_simple_markdown_table_and_hidden_or_ambiguous_blocks(tmp_path):
    service = crawler(tmp_path)
    page = dict(extract_html_page(HTML, URL), url=URL, final_url=URL)
    block = "| year | count | \n|---|---|\n| 2027 | 12 |"
    text = f"~~~\n{block}\n~~~\n\n{block}\n\n{block} missing |\n\n<table hidden><tr><td>hidden</td></tr></table>"
    page["markdown"] = text
    value = select_fields(page, ["tables"], service.archive)
    table, = value["tables"]
    assert table["source"] == block == text[table["start"]:table["end"]]
    data = table["rows"][1]["cells"][1]
    assert text[slice(*data["span"])] == " 12 "
    assert text[slice(*data["header_spans"][0])] == " count "
    assert "hidden" not in str(value) and "tables" in value["omissions"]
    await service.aclose()


def test_cli_fields(tmp_path, monkeypatch, capsys):
    from local_crawler import server

    service = crawler(tmp_path)
    monkeypatch.setattr(server.Settings, "from_env", lambda: service.settings)
    monkeypatch.setattr(server, "CrawlerService", lambda settings: service)
    monkeypatch.setattr("sys.argv", ["local-crawler", "scrape", URL, "--mode", "static", "--fields", "links", "tables"])
    server.main()
    result = json.loads(capsys.readouterr().out)
    assert result["links"][0]["context"].startswith("Something")
    assert result["tables"][0]["read_archive_hint"]["offset"] == result["tables"][0]["start"]
    assert "metadata" not in result and "markdown" not in result

@pytest.mark.asyncio
async def test_collapsed_link_and_query_after_parentheses(tmp_path):
    service = crawler(tmp_path)
    markup = HTML.replace(b"</div>", b"""
        <details><summary>More</summary><a href="/inside">Inside</a></details>
        <p><a href="/outside">Outside</a></p>
        <p><a href="/doc(1).pdf?key=secret">Download</a></p></div>""")
    page = dict(extract_html_page(markup, URL), url=URL, final_url=URL)
    page["title"] = "https://source.example/doc(1).pdf?key=secret"
    page["markdown"] += "\n\n| item |\n|---|\n| https://source.example/doc(1).pdf?key=secret |"
    result = select_fields(page, list(FIELDS), service.archive)
    assert [item["label"] for item in result["links"]] == ["read more", "Outside"]
    assert "secret" not in str(result)
    assert "title" in result["omissions"]["metadata"]
    assert "filtered_url" in result["omissions"]["tables"]
    assert result["markdown"] == page["markdown"][:result["next_offset"]]
    await service.aclose()
