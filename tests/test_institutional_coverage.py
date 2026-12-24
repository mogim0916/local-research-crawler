"""Institutional retrieval contracts against synthetic public sources."""
from io import BytesIO
import json
import unicodedata

import pytest
from docx import Document

from local_crawler.admissions import admissions_context
from local_crawler.config import Settings
from local_crawler.devdocs import DevDocs, discover_docs
from local_crawler.doc_terms import rank_candidates
from local_crawler.document_types import document_suffix
from local_crawler.network import CrawlerNetworkError, FetchResult
from local_crawler.service import CrawlerService
from local_crawler.site_navigation import embedded_documents, immediate_refresh, navigation_links

ROOT = "https://admission.example.ac.kr/"


class Fetcher:
    def __init__(self, responses=None):
        self.responses = responses or {}
        self.calls = []

    async def fetch(self, url, **kwargs):
        self.calls.append((url, kwargs))
        value = self.responses.get(url)
        if value is None:
            raise CrawlerNetworkError("HTTP missing synthetic endpoint", url=url, status_code=404)
        if isinstance(value, Exception):
            raise value
        return value

    async def aclose(self):
        pass


def html(url, body):
    return FetchResult(url, body.encode(), "text/html", 200)


def settings(tmp_path):
    return Settings(db_path=tmp_path / "test.db", document_root=tmp_path / "synthetic-inbox")


def test_parameter_year_track_rank_and_source_urls_remain_exact():
    rows = [{"url": ROOT + "notice?year=2026&track=regular", "title": "입학 안내"},
            {"url": ROOT + "notice?year=2027&track=early", "title": "입학 안내"}]
    ranked = rank_candidates(rows, "2027 early")
    assert ranked[0] is rows[1]
    assert ranked[0]["url"].endswith("year=2027&track=early")


async def test_deep_year_index_and_download_found_inside_shared_request_budget():
    fetcher = Fetcher({ROOT: html(ROOT, '<a href="2027/">2027학년도</a>'),
                       ROOT + "2027/": html(ROOT + "2027/", '<a href="early/">수시</a>'),
                       ROOT + "2027/early/": html(ROOT + "2027/early/", '<a href="/download.do?id=7">모집요강.pdf</a>')})
    mapped = await discover_docs(fetcher, ROOT, discovery={"llms_txt": [], "sitemap": [], "link_depth": 2}, query="2027 수시")
    assert ROOT + "download.do?id=7" in [row["url"] for row in mapped["entries"]]
    assert mapped["discovery"]["requests"] == 3
    assert all(call[1].get("scope_prefix") == ROOT for call in fetcher.calls)
    assert not any(call[1].get("respect_robots") is False for call in fetcher.calls)


async def test_index_expansion_never_fetches_private_or_other_origin_links():
    fetcher = Fetcher({ROOT: html(ROOT, '<a href="http://127.0.0.1/private">2027 수시</a><a href="https://elsewhere.example.org/a">2027</a>')})
    mapped = await discover_docs(fetcher, ROOT, discovery={"llms_txt": [], "sitemap": [], "link_depth": 2})
    assert mapped["entries"] == []
    assert len(fetcher.calls) == 1


@pytest.mark.parametrize("site", ["nvidia", "adiga"])
async def test_restricted_profiles_never_request_bodies_even_with_explicit_urls(site):
    fetcher = Fetcher()
    docs = DevDocs(fetcher)
    mapped = await docs.map_docs(site=site)
    result = await docs.query_docs("terms admission", site=site, urls=[mapped["scope"]["root_url"]])
    assert result["status"] == mapped["status"] == "metadata_only"
    assert not result["sections"] and fetcher.calls == []


async def test_query_reads_extensionless_docx_and_retains_original_and_exact_offsets(tmp_path):
    document = Document()
    document.add_heading("Admission terms", 1)
    document.add_paragraph("Do not submit after the deadline. Places: 27; fee: 0.")
    out = BytesIO()
    document.save(out)
    raw = out.getvalue()
    url = ROOT + "download.do?id=27"
    assert document_suffix(url, "application/octet-stream", raw) == ".docx"
    fetcher = Fetcher({url: FetchResult(url, raw, "application/octet-stream", 200)})
    service = CrawlerService(settings(tmp_path), fetcher=fetcher)
    try:
        result = await service.query_docs("deadline", root_url=ROOT, urls=[url])
        saved = service.archive.get(url, 3600)
        assert result["sections"] and result["pages"][0]["representation"] == "document-extracted"
        assert service.originals.read(saved["original"]) == raw
        for section in result["sections"]:
            assert saved["markdown"][slice(*section["char_range"])] == section["text"]
        assert "Do not submit" in saved["markdown"]
        assert len(fetcher.calls) == 1
    finally:
        await service.aclose()


def test_navigation_literal_targets_only_and_unique_same_origin_refresh():
    raw = b'<meta http-equiv="refresh" content="0; url=\'/guide.asp?year=2027\'"/><frame src="/legacy">'
    assert immediate_refresh(raw, ROOT) == ROOT + "guide.asp?year=2027"
    assert navigation_links(raw, ROOT)[1] == {"url": ROOT + "legacy", "source": "frame"}
    assert immediate_refresh(b'<meta http-equiv="refresh" content="0;url=http://127.0.0.1/">', ROOT) is None
    assert immediate_refresh(b'<meta http-equiv="refresh" content="2;url=/wait">', ROOT) is None
    # A page without text whose whole script is this one literal: tests/test_script_forward.py has the limits.
    assert immediate_refresh(b'<script>location.href="/run"</script>', ROOT) == ROOT + "run"
    assert immediate_refresh(b'<meta http-equiv="refresh" content="0;url=javascript:alert(1)">', ROOT) is None
    assert immediate_refresh(b'<meta http-equiv="refresh" content="0;url=/one"><meta http-equiv="refresh" content="0;url=/two">', ROOT) is None


async def test_scrape_refresh_retains_requested_and_final_url_and_cannot_bypass_robots(tmp_path):
    target = ROOT + "main.asp"
    fetcher = Fetcher({ROOT: html(ROOT, '<meta http-equiv="refresh" content="0;url=/main.asp">'),
                       target: html(target, '<main><h1>2027학년도 수시 수정 안내</h1><p>원서 접수 수수료는 0원. 모집인원 27명이며 변경 전 30명입니다.</p></main>')})
    service = CrawlerService(settings(tmp_path), fetcher=fetcher)
    try:
        page = await service.scrape_url(ROOT, mode="static", ttl_hours=0)
        assert page["url"] == ROOT and page["final_url"] == target
        assert page["navigation"][0]["source"] == "meta_refresh"
        assert page["admissions_context"]["edition_status"] == "unverified"
        fetcher.responses[target] = CrawlerNetworkError("robots.txt disallows this URL.", url=target)
        with pytest.raises(ValueError, match="robots"):
            await service.scrape_url(ROOT, mode="static", ttl_hours=0)
        assert all(kwargs.get("respect_robots", True) for _, kwargs in fetcher.calls)
    finally:
        await service.aclose()


async def test_crawl_refresh_respects_prefix_and_refresh_loops_are_errors(tmp_path):
    source = ROOT + "scope/"
    fetcher = Fetcher({source: html(source, '<meta http-equiv="refresh" content="0;url=/outside/">')})
    service = CrawlerService(settings(tmp_path), fetcher=fetcher)
    try:
        result = await service.crawl_docs(source, max_depth=0)
        assert result["saved"] == 0 and "scope" in result["results"][0]["error"]
        assert len(fetcher.calls) == 1
        fetcher.responses[ROOT] = html(ROOT, '<meta http-equiv="refresh" content="0;url=/second">')
        fetcher.responses[ROOT + "second"] = html(ROOT + "second", '<meta http-equiv="refresh" content="0;url=/">')
        with pytest.raises(ValueError, match="loop"):
            await service.scrape_url(ROOT, mode="static")
    finally:
        await service.aclose()


def test_admissions_labels_point_to_exact_source_without_selecting_year_or_revision():
    page = {"title": "2027학년도 수시 수정", "markdown": "2026학년도 비교표. 2027학년도 정시 최종이라는 표기가 최신 여부를 증명하지 않습니다."}
    context = admissions_context(page, ROOT)
    assert context["edition_status"] == "unverified"
    for key in ("academic_years", "tracks", "revision_markers"):
        for item in context[key]:
            assert page[item["field"]][slice(*item["char_range"])] == item["text"]
    assert {row["text"] for row in context["academic_years"]} == {"2026학년도", "2027학년도"}
    assert admissions_context(page, "https://untrusted.example.org/") is None


async def test_korean_compound_match_uses_nfc_index_and_preserves_source_offsets():
    url = ROOT + "guide"
    raw = "# 수시모집요강\n\n수시모집요강을 확인하세요. 지원 불가 조건은 변경하지 않습니다. 2027학년도 자료입니다.\n"
    fetcher = Fetcher({url: FetchResult(url, raw.encode(), "text/markdown", 200)})
    docs = DevDocs(fetcher)
    result = await docs.query_docs(unicodedata.normalize("NFD", "모집요강"), root_url=ROOT, urls=[url])
    assert result["sections"]
    section = result["sections"][0]
    assert raw[slice(*section["char_range"])] == section["text"]
    assert "지원 불가" in section["text"] and section["academic_years"] == ["2027"]


async def test_catalogue_filter_pagination_and_response_budget_need_zero_network():
    fetcher = Fetcher()
    docs = DevDocs(fetcher)
    filtered = await docs.map_docs(filter="서울대학교")
    assert [row["id"] for row in filtered["sites"]] == ["snu-admissions"]
    first = await docs.map_docs(limit=2)
    second = await docs.map_docs(limit=2, offset=first["next_offset"])
    assert first["count"] == 23 and first["next_offset"] == 2
    assert not {row["id"] for row in first["sites"]} & {row["id"] for row in second["sites"]}
    docs.registry = [{"id": str(i), "scopes": [ROOT], "name": "가" * 2000} for i in range(40)]
    huge = await docs.map_docs()
    assert len(json.dumps(huge, ensure_ascii=False, separators=(",", ":")).encode()) <= 48 * 1024
    assert huge["truncated"] and huge["next_offset"] == len(huge["sites"])
    assert fetcher.calls == []


async def test_sitemap_budget_reserves_seed_and_reports_partial_map():
    origin = ROOT
    children = [ROOT + f"map-{n}.xml" for n in range(8)]
    index = "<sitemapindex>" + "".join(f"<sitemap><loc>{u}</loc></sitemap>" for u in children) + "</sitemapindex>"
    fetcher = Fetcher({ROOT: html(ROOT, '<a href="guide">2027 수시모집요강</a>'),
                       ROOT + "sitemap.xml": FetchResult(ROOT + "sitemap.xml", index.encode(), "application/xml", 200)})
    fetcher.responses.update({u: FetchResult(u, b"<urlset/>", "application/xml", 200) for u in children})
    result = await discover_docs(fetcher, ROOT, discovery={"llms_txt": [origin + "one.txt", origin + "two.txt"],
                                                         "sitemap": [ROOT + "sitemap.xml"]})
    assert len(fetcher.calls) <= 8 and ROOT in [url for url, _ in fetcher.calls]
    assert any(row["url"] == ROOT + "guide" for row in result["entries"])
    assert result["truncated"]


@pytest.mark.parametrize("body", [b"\x1f\x8b\x08\x00" + b"compressed" * 20,
                                  b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"HWP Document File" + b"\x00" * 80])
async def test_html_mislabeled_binary_is_never_decoded_or_saved(tmp_path, monkeypatch, body):
    url = ROOT + "download.do"
    fetcher = Fetcher({url: FetchResult(url, body, "text/html", 200)})
    service = CrawlerService(settings(tmp_path), fetcher=fetcher)
    def forbidden(*args, **kwargs):
        raise AssertionError("Binary must not reach HTML or text decompression")
    monkeypatch.setattr("local_crawler.service._html_page", forbidden)
    monkeypatch.setattr("local_crawler.acquire.decode_file", forbidden)
    try:
        with pytest.raises(ValueError, match="unsupported_document_format"):
            await service.scrape_url(url, mode="static")
        assert service.archive.get(url, 3600) is None
    finally:
        await service.aclose()


async def test_korean_source_titles_decode_and_pdfjs_embeds_keep_only_literal_in_scope_file():
    guide = ROOT + "guide/"
    pdf = ROOT + "attachments/guide.pdf"
    raw = '<title>2027학년도 모집요강</title><iframe src="/pdfJS/web/viewer.html?file=/attachments/guide.pdf"></iframe>'
    fetcher = Fetcher({ROOT: html(ROOT, '<a href="/guide/">모집요강</a>'), guide: html(guide, raw)})
    result = await discover_docs(fetcher, ROOT, discovery={"llms_txt": [], "sitemap": [], "link_depth": 1}, query="모집요강")
    entry = next(row for row in result["entries"] if row["url"] == pdf)
    assert entry["source"] == "pdfjs_literal_file" and "2027학년도 모집요강" in entry["title"]
    assert all("ì" not in row["title"] for row in result["entries"])
    assert embedded_documents(b'<iframe src="/pdfJS/web/viewer.html?file=javascript:alert(1)"></iframe>', ROOT) == []
    assert embedded_documents(b'<iframe src="/pdfJS/web/viewer.html?file=/a.pdf&file=/b.pdf"></iframe>', ROOT) == []


async def test_download_handler_hwp_hints_are_not_fetched_during_discovery():
    url = ROOT + "download.asp?furl=guide/2027.HWP&fname=guide.hwp"
    fetcher = Fetcher({ROOT: html(ROOT, f'<a href="{url}">HWP 다운로드</a>')})
    mapped = await discover_docs(fetcher, ROOT, discovery={"llms_txt": [], "sitemap": [], "link_depth": 2})
    assert mapped["entries"][0]["url"] == url
    assert len(fetcher.calls) == 1


async def test_admissions_guide_alias_is_explicit_and_does_not_match_unrelated_notice():
    url = ROOT + "guide.md"
    other = ROOT + "privacy.md"
    registry = [{"id": "admission", "kind": "admissions", "scopes": [ROOT]}]
    raw = "# 2027학년도 수시모집 안내\n\n지원 자격을 확인하세요. 수수료를 납부하지 않으면 응시할 수 없습니다.\n"
    fetcher = Fetcher({url: FetchResult(url, raw.encode(), "text/markdown", 200),
                       other: FetchResult(other, "# 개인정보 안내\n\n수집하지 않습니다.".encode(), "text/markdown", 200)})
    docs = DevDocs(fetcher, registry=registry)
    result = await docs.query_docs("모집요강", site="admission", urls=[url, other])
    assert result["query_normalization"]["admissions_guide_alias"]
    assert len(result["sections"]) == 1 and result["sections"][0]["url"] == url
    assert result["sections"][0]["match_kinds"] == ["admissions_guide_alias"]
    assert raw[slice(*result["sections"][0]["char_range"])] == result["sections"][0]["text"]


async def test_docc_service_and_query_have_the_same_text_offsets_and_offline_archive(tmp_path):
    url = "https://developer.apple.com/tutorials/data/documentation/swift.json"
    source = {"metadata": {"title": "Swift"}, "identifier": {"url": "doc://Swift/Swift", "interfaceLanguage": "swift"},
              "kind": "symbol", "schemaVersion": {"major": 0, "minor": 3, "patch": 0},
              "primaryContentSections": [{"kind": "content", "content": [{"type": "paragraph", "inlineContent": [
                  {"type": "text", "text": "Do not change numbers: 27 and 0."}]}]}], "references": {}}
    fetcher = Fetcher({url: FetchResult(url, json.dumps(source).encode(), "application/json", 200)})
    service = CrawlerService(settings(tmp_path), fetcher=fetcher)
    try:
        result = await service.query_docs("numbers", root_url="https://developer.apple.com/tutorials/data/documentation/", urls=[url])
        saved = service.archive.get(url, 3600)
        assert saved["engine"] == "apple-docc" and isinstance(saved["quality"], dict)
        assert result["sections"] and saved["markdown"][slice(*result["sections"][0]["char_range"])] == result["sections"][0]["text"]
        scraped = await service.scrape_url(url, mode="static")
        assert scraped["markdown"] == saved["markdown"] and len(fetcher.calls) == 1
    finally:
        await service.aclose()
