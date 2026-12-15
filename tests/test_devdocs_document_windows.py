"""DevDocs and document reads share window revisions in a synthetic archive."""

import hashlib
import json
import sqlite3

import pytest

from local_crawler.config import Settings
from local_crawler.documents import PDF_QUOTE_HOLD
from local_crawler.fs_paths import path_for_io
from local_crawler.network import FetchResult
from local_crawler.service import CrawlerService
from pdf_factory import make_text_pdf
from scripts.generate_synthetic_epub import make_epub


ROOT = "https://windows.example.test/"


class Fetcher:
    def __init__(self, responses=None):
        self.responses, self.calls = responses or {}, []

    async def fetch(self, url, **kwargs):
        self.calls.append(url)
        if url not in self.responses:
            raise AssertionError("Unexpected fetch; synthetic fixtures only")
        return self.responses[url]

    async def aclose(self):
        pass


def digest(text):
    return hashlib.sha256(text.encode()).hexdigest()


def raw_document(kind):
    def text(number):
        marker = "sentinel301" if number == 301 else "initialmarker" if number == 1 else "ordinarymarker"
        return f"{marker} original observation {number}: 1.25 NOT 12.5."

    if kind == "pdf":
        return make_text_pdf(301, text)
    return make_epub(chapters=301, texts=[f"<p>{text(n)}</p>" for n in range(1, 302)])


def stored(service, url):
    with sqlite3.connect(service.settings.db_path) as connection:
        payload, fetched = connection.execute(
            "SELECT payload, fetched_at FROM archive_pages WHERE url=?", (url,)).fetchone()
        fts = connection.execute("SELECT markdown FROM archive_fts WHERE url=?", (url,)).fetchall()
    page = json.loads(payload)
    assert fts == [(page["markdown"],)]
    return page, fetched


def check_representation(result, page, marker):
    if page["engine"] == "pypdf":
        assert result["sections"] == []
        row, = result["pages"]
        assert row["section_omission_reason"] == PDF_QUOTE_HOLD
        assert row["source_limits"]["quote_eligible"] is False
        assert row["content_sha256"] == digest(page["markdown"])
        assert marker in page["markdown"]
    else:
        assert result["sections"]
        assert any(marker in section["text"] for section in result["sections"])
        for section in result["sections"]:
            assert page["markdown"][slice(*section["char_range"])] == section["text"]
            assert section["content_sha256"] == digest(page["markdown"])
    assert page["devdocs"]["content_sha256"] == digest(page["markdown"])
    if "page_index" in page or "chapter_index" in page:
        assert page["extraction_revision_sha256"] == digest(page["markdown"])


@pytest.mark.parametrize("kind", ["pdf", "epub"])
@pytest.mark.parametrize("query_first", [True, False])
async def test_301_units_survive_query_extend_refresh_and_restart(tmp_path, kind, query_first):
    raw = raw_document(kind)
    url, final = ROOT + "download", ROOT + f"original.{kind}"
    mime = "application/pdf" if kind == "pdf" else "application/epub+zip"
    fetcher = Fetcher({url: FetchResult(final, raw, mime, 200, {"etag": '"original-source"'})})
    settings = Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "synthetic-inbox",
                        browser=False, keep_originals="documents")
    range_key, index_key = ("pages", "page_index") if kind == "pdf" else ("chapters", "chapter_index")
    first = CrawlerService(settings, fetcher=fetcher)
    try:
        if query_first:
            result = await first.query_docs("initialmarker", root_url=ROOT, urls=[url])
            check_representation(result, stored(first, url)[0], "initialmarker")
        else:
            await first.parse_document(url, **{range_key: "1-300"})
        before, before_time = stored(first, url)
        original_path = first.originals._path(before["original"]["sha256"], kind)
        original_mtime = path_for_io(original_path).stat().st_mtime_ns
        await first.parse_document(url, **{range_key: "301"})
        complete, complete_time = stored(first, url)
        assert before_time == complete_time and before["fetched_at"] == complete["fetched_at"]
        assert before["capture_id"] == complete["capture_id"]
        assert len(complete[index_key]) == 301 and complete["coverage"]["status"] == "complete"
        assert fetcher.calls == [url]

        # The in-memory DevDocs page must not conceal the newly extended row.
        # The parse-first branch also exercises the callback's fresh merge.
        result = await first.query_docs("sentinel301", root_url=ROOT, urls=[url],
                                        ttl_hours=24 if query_first else 0)
        current, _ = stored(first, url)
        check_representation(result, current, "sentinel301")
        assert len(current[index_key]) == 301 and current["markdown"] == complete["markdown"]
        assert not current.get("document_revisions") and not current.get("page_revisions")
        assert current["original"]["sha256"] == hashlib.sha256(raw).hexdigest()
        assert current["raw_sha256"] == current["devdocs"]["raw_sha256"] == hashlib.sha256(raw).hexdigest()
        assert first.originals.read(current["original"]) == raw
        assert path_for_io(original_path).stat().st_mtime_ns == original_mtime
        sidecars = [json.loads(path.read_text(encoding="utf-8"))
                    for path in path_for_io(original_path.parent).glob(original_path.name + "*.json")]
        assert sidecars and all(row["url"] == url and row["final_url"] == final for row in sidecars)
        assert first.search_archive("sentinel301")[0]["url"] == url
        assert len(fetcher.calls) == (1 if query_first else 2)
    finally:
        await first.aclose()

    blocked = Fetcher()
    restarted = CrawlerService(settings, fetcher=blocked)
    try:
        result = await restarted.query_docs("sentinel301", root_url=ROOT, urls=[url])
        after, after_time = stored(restarted, url)
        check_representation(result, after, "sentinel301")
        assert len(after[index_key]) == 301 and after["markdown"] == current["markdown"]
        assert after["fetched_at"] == current["fetched_at"]
        assert result["pages"][0]["status"] == "cached" and blocked.calls == []
        assert restarted.originals.read(after["original"]) == raw
    finally:
        await restarted.aclose()


async def test_third_refresh_to_non_html_is_not_parsed_as_another_html_hop(tmp_path):
    urls = [ROOT + str(n) for n in range(4)]
    responses = {urls[n]: FetchResult(urls[n], f'<meta http-equiv="refresh" content="0;url=/{n + 1}">'.encode(),
                                     "text/html", 200) for n in range(3)}
    plain = b'Literal text <meta http-equiv="refresh" content="0;url=/4"> is source data.'
    responses[urls[3]] = FetchResult(urls[3], plain, "text/plain", 200)
    service = CrawlerService(Settings(db_path=tmp_path / "a.db", browser=False), fetcher=Fetcher(responses))
    try:
        result = await service.scrape_url(urls[0], mode="static")
        assert result["markdown"] == plain.decode() and result["final_url"] == urls[3]
    finally:
        await service.aclose()


async def test_http_redirect_to_seen_html_refresh_is_rejected_without_saving(tmp_path):
    start, second = ROOT + "start", ROOT + "second"
    raw = b'<meta http-equiv="refresh" content="0;url=/second">'
    responses = {start: FetchResult(start, raw, "text/html", 200),
                 second: FetchResult(start, b"<html><body>Repeated</body></html>", "text/html", 200)}
    service = CrawlerService(Settings(db_path=tmp_path / "a.db", browser=False), fetcher=Fetcher(responses))
    try:
        with pytest.raises(ValueError, match="HTML refresh loop"):
            await service.scrape_url(start, mode="static")
        assert service.archive.get(start, 3600) is None
    finally:
        await service.aclose()


async def test_new_capture_without_devdocs_invalidates_prior_memory_source(tmp_path):
    url = ROOT + "changing.pdf"
    old_raw = make_text_pdf(2, lambda n: f"oldmarker observation {n}: 1.25 NOT 12.5.")
    new_raw = make_text_pdf(2, lambda n: f"newmarker revised observation {n}: 1.25 NOT 12.5.")
    fetcher = Fetcher({url: FetchResult(url, old_raw, "application/pdf", 200)})
    service = CrawlerService(Settings(db_path=tmp_path / "a.db", browser=False,
                                      keep_originals="documents"), fetcher=fetcher)
    try:
        before = await service.query_docs("oldmarker", root_url=ROOT, urls=[url])
        old_page, _ = stored(service, url)
        check_representation(before, old_page, "oldmarker")
        fetcher.responses[url] = FetchResult(url, new_raw, "application/pdf", 200)
        await service.scrape_url(url, mode="static", ttl_hours=0)
        fresh_page, _ = stored(service, url)
        assert "devdocs" not in fresh_page
        result = await service.query_docs("newmarker", root_url=ROOT, urls=[url])
        after, _ = stored(service, url)
        assert result["sections"] == []
        assert result["pages"][0]["content_sha256"] == digest(after["markdown"])
        assert result["pages"][0]["section_omission_reason"] == PDF_QUOTE_HOLD
        assert "newmarker" in after["markdown"] and "oldmarker" not in after["markdown"]
        assert after["devdocs"]["raw_sha256"] == hashlib.sha256(new_raw).hexdigest()
        assert fetcher.calls == [url, url, url]
        assert service.originals.read(old_page["original"]) == old_raw
        assert service.originals.read(after["original"]) == new_raw
        assert old_page["original"] in after["previous_originals"]
    finally:
        await service.aclose()
