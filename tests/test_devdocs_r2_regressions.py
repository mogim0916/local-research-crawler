"""Offline regressions for bounded institutional document retrieval."""

import asyncio
import copy
from datetime import datetime, timezone
import hashlib
import unicodedata

import pytest

from local_crawler import devdocs
from local_crawler.devdocs import DevDocs, _blocks, _error, _excerpt, index_sections
from local_crawler.network import CrawlerNetworkError, FetchResult

ROOT = "https://admission.example.test/"
URL = ROOT + "guide.md"


class Fetcher:
    def __init__(self, responses):
        self.responses, self.calls = responses, []

    async def fetch(self, url, **kwargs):
        self.calls.append((url, kwargs))
        value = self.responses[url]
        if isinstance(value, Exception):
            raise value
        return value


def response(url, text, mime="text/markdown"):
    return FetchResult(url, text.encode(), mime, 200, {})


def registry():
    return [{"id": "test", "kind": "admissions", "scopes": [ROOT]}]


@pytest.mark.parametrize("message,status", [
    ("unsupported_document_format:hwp: this download cannot be read", "unsupported_format"),
    ("unsupported_document_format:gzip: download size unknown", "unsupported_format"),
    ("hwpx_output_limit: extracted output is too large", "parser_limit"),
    ("docc_structure_limit", "parser_limit"),
    ("hwpx_encrypted_unsupported", "encrypted_document"),
    ("hwpx_invalid_package", "unsupported_format"),
    ("page_request_limit", "budget_exhausted"),
    ("Response exceeds download size limit", "too_large"),
])
def test_parser_failures_are_distinct_from_transport_budget(message, status):
    assert _error(ValueError(message)) == status


@pytest.mark.parametrize("normalization", ["NFC", "NFD"])
async def test_long_compound_match_uses_original_position(normalization):
    text = "# 안내\n\n" + "가" * 5000 + "수시모집요강을" + "나" * 5000
    text = unicodedata.normalize(normalization, text)
    fetcher = Fetcher({URL: response(URL, text)})
    result = await DevDocs(fetcher, registry=registry()).query_docs(
        "모집요강", site="test", urls=[URL], max_chars_per_section=500)
    assert len(result["sections"]) == 1
    section = result["sections"][0]
    assert text[slice(*section["char_range"])] == section["text"]
    assert "모집요강" in unicodedata.normalize("NFC", section["text"])
    assert section["content_sha256"] == hashlib.sha256(text.encode()).hexdigest()


@pytest.mark.parametrize("term,body", [
    ("1000000", "1 million"), ("--max-context", "--max-context"),
])
def test_long_prose_numeric_and_identifier_position(term, body):
    text = "가" * 5000 + " " + body + " " + "나" * 5000
    section = index_sections(text)[0][0]
    span = _excerpt(text, section, {term}, 500)
    assert span is not None and body in text[slice(*span)]


async def test_admission_alias_requires_the_actual_phrase():
    text = "# 학사\n2027학년도 일반 학사 안내\n\n# 실제\n2027학년도 모집 안내입니다.\n"
    result = await DevDocs(Fetcher({URL: response(URL, text)}), registry=registry()).query_docs(
        "모집요강", site="test", urls=[URL])
    assert len(result["sections"]) == 1
    assert "모집 안내" in result["sections"][0]["text"]
    assert result["sections"][0]["match_kinds"] == ["admissions_guide_alias"]
    # A different requested term must not make the unrelated 안내 an alias.
    result = await DevDocs(Fetcher({URL: response(URL, "# 학사\n2027학년도 일반 학사 안내\n")}), registry=registry()).query_docs(
        "2027학년도 모집요강", site="test", urls=[URL])
    assert not result["sections"]


def test_nested_html_tables_blank_lines_headings_and_code_are_indivisible():
    table = "<table>\n<tr><td>모집요강\n\n<table>\n<tr><td>안내</td></tr>\n</table>\n\n# 셀 내용\n</td></tr>\n</table>\n"
    text = "# 원문\n\n" + table + "\n```html\n<table><tr><td>code</td></tr></table>\n```\n"
    sections, _ = index_sections(text)
    assert len(sections) == 1 and sections[0].table_count == 2
    blocks = _blocks(text, 0, len(text))
    assert any(text[a:b] == table for a, b in blocks)
    assert sections[0].code_count == 1
    big_table = table.replace("안내", "안내" * 1000)
    big_text = "# 원문\n\n" + big_table
    section = index_sections(big_text)[0][0]
    assert _excerpt(big_text, section, {"모집요강"}, 500) is None


async def test_oversized_html_table_is_reported_without_partial_cells():
    text = "# 원문\n<table>\n<tr><td>모집요강 " + "가" * 1000 + "</td></tr>\n\n</table>\n"
    result = await DevDocs(Fetcher({URL: response(URL, text)}), save_page=lambda page: page).query_docs(
        "모집요강", root_url=ROOT, urls=[URL], max_chars_per_section=500)
    assert not result["sections"]
    assert "oversized_protected_block" in result["warnings"]
    assert result["continue"] == {"url": URL, "offset": text.index("<table>"),
                                  "reason": "oversized_protected_block", "limited": True,
                                  "reader": "read_archive"}


def test_noise_exclusion_cannot_cut_a_protected_table():
    text = "# 원문\n<table>\n<tr><td>모집요강</td></tr>\n" + "A" * 2500 + "\n</table>\n"
    section = index_sections(text)[0][0]
    assert _excerpt(text, section, {"모집요강"}, 500) is None


async def test_docc_failure_preserves_specific_error_code():
    url = "https://developer.apple.com/tutorials/data/documentation/swift/broken.json"
    result = await DevDocs(Fetcher({url: response(url, "{}", "application/json")})).query_docs(
        "swift", root_url="https://developer.apple.com/tutorials/data/documentation/", urls=[url])
    assert result["pages"][0]["status"] == "unsupported_format"
    assert result["pages"][0]["error_code"] == "docc_invalid_render_node"


async def test_registered_cross_scope_redirect_and_non_html_indexes():
    other = "https://second.example.test/"
    error = CrawlerNetworkError("Redirect left requested crawl scope", url=other)
    body = '<html><body><a href="literal/한글/">모집</a><a href="data.json">JSON</a><a href="guide.md">MD</a></body></html>'
    fetcher = Fetcher({ROOT: error, other: response(other, body, "text/html"),
                       other + "literal/한글/": response(other + "literal/한글/", "<p>done</p>", "text/html")})
    result = await devdocs.discover_docs(fetcher, ROOT, scopes=[ROOT, other], discovery={
        "llms_txt": [], "sitemap": [], "link_depth": 1})
    assert any("%ED%95%9C%EA%B8%80" in row["url"] or "한글" in row["url"] for row in result["entries"])
    assert [url for url, _ in fetcher.calls].count(other) == 1
    assert not any(url.endswith((".md", ".json")) for url, _ in fetcher.calls)
    assert result["discovery"]["requests"] <= 8


async def test_decoded_xml_declaration_html_anchor_is_exact():
    url = ROOT + "html/"
    body = '<?xml version="1.0" encoding="UTF-32"?><html><body><h2 id="모집">모집요강</h2></body></html>'
    raw = b"\xff\xfe\x00\x00" + body.encode("utf-32-le")
    fetcher = Fetcher({url: FetchResult(url, raw, "text/html", 200, {})})
    docs = DevDocs(fetcher, extract_html=lambda *_: {"markdown": "## 모집요강\n원문"})
    result = await docs.query_docs("모집요강", root_url=ROOT, urls=[url])
    assert result["sections"][0]["anchor"] == {"verified": True, "id": "모집"}


def archived(text):
    return {"url": URL, "markdown": text, "devdocs": {
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "content_sha256": hashlib.sha256(text.encode()).hexdigest()}}


async def test_save_callback_merged_body_and_latest_archive_replace_memory():
    current = None

    def save(page):
        nonlocal current
        current = copy.deepcopy(page)
        current["markdown"] += "\n\n## 추가\n새로운 모집요강"
        return current

    docs = DevDocs(Fetcher({URL: response(URL, "# 원문\n모집요강")}), save_page=save,
                   get_cached=lambda *_: current)
    result = await docs.query_docs("모집요강", root_url=ROOT, urls=[URL])
    assert len(result["sections"]) == 2
    assert all(row["content_sha256"] == hashlib.sha256(current["markdown"].encode()).hexdigest()
               for row in result["sections"])
    current = archived("# 확장\n새로운 세번째 자료")
    result = await docs.query_docs("세번째", root_url=ROOT, urls=[URL])
    assert result["sections"] and result["pages"][0]["status"] == "cached"
    current["markdown"] += "\n불일치"
    assert docs._cache(URL, 24) is None
    current = archived("# 인증된 과거\n모집요강")
    assert docs._cache(URL, 24)
    current = {"markdown": "일반 수집이 새 본문으로 교체함"}
    assert docs._cache(URL, 24) is None
    current = archived("# 다른 최종 주소\n모집요강")
    current["final_url"] = ROOT + "new.md"
    current["devdocs"]["response_url"] = URL
    assert docs._cache(URL, 24) is None


async def test_timeout_keeps_registry_seeds(monkeypatch):
    class SlowFetcher:
        async def fetch(self, *args, **kwargs):
            await asyncio.sleep(1)

    timeout = asyncio.timeout
    monkeypatch.setattr(devdocs.asyncio, "timeout", lambda _: timeout(.01))
    result = await devdocs.discover_docs(SlowFetcher(), ROOT, discovery={
        "include_root": True, "root_title": "등록 기관", "root_description": "공식 설명",
        "seed_urls": [{"url": URL, "title": "등록 요강", "description": "등록 설명"}]})
    assert [row["source"] for row in result["entries"]] == ["registered_root", "registry_seed"]
    assert result["entries"][0]["description"] == "공식 설명"
    assert "total_timeout" in result["discovery"]["limits_reached"]


async def test_large_quality_metadata_preserves_source_sections_and_archive():
    evidence = {"status": "limited", "details": ["한글" * 1000] * 100}
    saved = []
    url = ROOT + "page/"
    docs = DevDocs(Fetcher({url: response(url, "<p>내용</p>", "text/html")}),
                   extract_html=lambda *_: {"markdown": "# 자료\n모집요강", "quality": evidence},
                   save_page=lambda page: saved.append(page))
    result = await docs.query_docs("모집요강", root_url=ROOT, urls=[url])
    assert result["sections"] and saved[0]["quality"] == evidence
    assert result["pages"][0]["extraction_quality"]["metadata_truncated"]
    assert devdocs._size(result) <= devdocs.RESPONSE_BYTES
