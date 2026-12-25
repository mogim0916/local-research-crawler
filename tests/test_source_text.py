"""JSON, generic XML and other text data are returned as sent; articles and unsafe input keep their rules."""

import httpx
import pytest

from local_crawler.config import Settings
from local_crawler.document_types import document_suffix
from local_crawler.jats import is_article_xml
from local_crawler.network import SafeFetcher
from local_crawler.service import CrawlerService
from local_crawler.source_text import parse_source_text, source_language

URL = "https://data.example.org/api/items.json"


async def _public(host, port):
    return ["93.184.216.34"]


async def _scrape(tmp_path, body, mime, url=URL):
    fetcher = SafeFetcher(transport=httpx.MockTransport(
        lambda request: httpx.Response(404) if request.url.path == "/robots.txt"
        else httpx.Response(200, headers={"content-type": mime}, content=body)), resolver=_public, interval=0)
    service = CrawlerService(Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox"), fetcher=fetcher)
    try:
        return await service.scrape_url(url)
    finally:
        await service.aclose()


@pytest.mark.parametrize("mime,label,body", [
    ("application/json", "json", '{"가격": 1.10, "수": 1e3, "z": 1, "a": 2}'),
    ("application/ld+json; charset=utf-8", "json", '[{"id": 1}]'),
    ("application/xml;charset=UTF-8", "xml", '<?xml version="1.0"?><dcat:Catalog xmlns:dcat="urn:x"><title>표준</title></dcat:Catalog>'),
    ("text/x-python", "", "def f():\n    return 1.50"),
])
async def test_data_files_are_kept_character_for_character(tmp_path, mime, label, body):
    page = await _scrape(tmp_path, body.encode(), mime)
    assert page["markdown"].strip() == f"```{label}\n{body}\n```"


async def test_a_text_table_becomes_a_table_and_other_text_stays_text(tmp_path):
    page = await _scrape(tmp_path / "a", "이름,값\n가,1.50".encode(), "text/csv", "https://data.example.org/a.csv")
    assert page["markdown"] == "| 이름 | 값 |\n| --- | --- |\n| 가 | 1.50 |" and page["engine"] == "csv"
    page = await _scrape(tmp_path / "b", "한 줄의 안내문입니다.".encode(), "text/csv", "https://data.example.org/b.csv")
    assert page["markdown"] == "```csv\n한 줄의 안내문입니다.\n```"


async def test_binary_types_and_damaged_articles_are_still_refused(tmp_path):
    with pytest.raises(ValueError, match="nsupported"):
        await _scrape(tmp_path, b"anything", "application/x-shockwave-flash", "https://data.example.org/a")
    with pytest.raises(ValueError):
        await _scrape(tmp_path, b"<article><b></article>", "text/xml", "https://data.example.org/b")


def test_article_routing_and_labels():
    assert is_article_xml(b"<article><body/></article>") and is_article_xml(b"<pmc-articleset/>")
    assert is_article_xml(b'<!DOCTYPE x [<!ENTITY a "b">]><x>&a;</x>') and is_article_xml(b"<<x")
    assert not is_article_xml(b"<catalog><item/></catalog>")
    assert source_language("text/html") is source_language("image/svg+xml") is source_language("video/mp4") is None
    assert source_language("text/x-python") == ""


def test_a_fence_inside_the_file_cannot_close_the_block():
    page = parse_source_text("a\n````\nb".encode(), "text/x-log", "https://x.example/a%20b.log")
    assert page["markdown"].startswith("`````\n") and page["markdown"].endswith("\n`````") and page["title"] == "a b.log"
    assert "한글" in parse_source_text("한글".encode("cp949"), "text/csv", "https://x.example/")["markdown"]


def test_a_document_address_that_answers_with_a_web_page_is_read_as_one():
    page = b"<!DOCTYPE html>\n<html><body>moved</body></html>"
    assert document_suffix("https://x.example/a.pdf", "text/html", page) is None
    assert document_suffix("https://x.example/a.pdf", "application/pdf", page) == ".pdf"
    assert document_suffix("https://x.example/a.pdf", "text/html", b"not a page") == ".pdf"
    assert document_suffix("https://x.example/a.pdf", "text/html", b"%PDF-1.7 <html>") == ".pdf"


@pytest.mark.parametrize("mime, raw", [("application/json; charset=punycode", b'{"a": "b-c"}'),
                                       ("application/json; charset=euc-kr", '{"a": "\uad00\ub78c"}'.encode("cp949"))])
def test_only_usual_character_sets_are_followed(mime, raw):
    text = raw.decode("cp949")
    assert parse_source_text(raw, mime, URL)["markdown"] == f"```json\n{text}\n```"
