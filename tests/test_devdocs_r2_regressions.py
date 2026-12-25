"""Offline regressions for bounded institutional document retrieval."""

import asyncio
import copy
from datetime import datetime, timezone
import hashlib
import unicodedata

import pytest

from local_crawler import devdocs, doc_sections
from local_crawler.devdocs import DevDocs
from local_crawler.doc_passages import _excerpt
from local_crawler.doc_sections import _blocks, index_sections
from local_crawler.docc import parse_docc
from local_crawler.document_base import DocumentParseError
from local_crawler.document_types import reject_unsupported_binary
from local_crawler.errors import error_code
from local_crawler.hwpx import parse_hwpx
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


def _parser_failure(case):
    """Each failure as the real parser raises it, so a renamed message cannot change its class."""
    with pytest.raises(ValueError) as caught:
        if case == "disguised_download":
            reject_unsupported_binary(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1", "application/x-hwp", URL)
        elif case == "hwpx_not_a_zip":
            parse_hwpx(b"not a package")
        elif case == "docc_too_deep":
            parse_docc(b"[" * 200 + b"]" * 200,
                       "https://developer.apple.com/tutorials/data/documentation/swift/deep.json")
        elif case == "encrypted":
            raise DocumentParseError("Encrypted PDF is unsupported.", code="encrypted_document")
    return caught.value


@pytest.mark.parametrize("case,status", [
    ("disguised_download", "unsupported_format"),
    ("hwpx_not_a_zip", "unsupported_format"),
    ("docc_too_deep", "parser_limit"),
    ("encrypted", "encrypted_document"),
])
def test_parser_failures_are_distinct_from_transport_budget(case, status):
    assert error_code(_parser_failure(case)) == status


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
    error = CrawlerNetworkError("Redirect left requested crawl scope", url=other,
                                code="redirect_out_of_scope")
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


@pytest.mark.parametrize("literal", [
    "Use the `<table>` element for tabular data.",
    "Use the `<table></table>` element for tabular data.",
    "Use `` `<table>` `` as an inline example.",
    "Use ``<table></table>`` as an inline example.",
    "Use the <table> element for tabular data.",
    "    <table>",
    "<!-- <table> -->",
    "<!--\n<table>\n-->",
])
async def test_table_literals_do_not_hide_later_markdown_sections(literal):
    # Same shape and source text as Astra R2's 6,620-character public-query case.
    text = ("# Element names\n\n" + literal + "\n\n" + "Ordinary explanatory text. " * 240
            + "\n\n## Restrictions\n\nuniquemarker requires source attribution and preservation.\n")
    result = await DevDocs(Fetcher({URL: response(URL, text)})).query_docs(
        "uniquemarker", root_url=ROOT, urls=[URL], max_chars_per_section=4000)
    assert result["status"] == "ok" and len(result["sections"]) == 1
    section = result["sections"][0]
    assert section["heading_path"] == ["Element names", "Restrictions"]
    assert text[slice(*section["char_range"])] == section["text"]
    assert section["table_count"] == 0
    assert not doc_sections._protected_blocks(text)[0]


async def test_inline_literal_before_real_nested_table_keeps_actual_structure():
    table = "  <table>\n<tr><td>지원\n\n<table>\n<tr><td>모집요강</td></tr>\n</table>\n</td></tr>\n  </table>\n"
    text = "# 원문\nUse `<table>` for tabular data.\n\n" + table + "\n## 다음\n모집요강 지원\n"
    result = await DevDocs(Fetcher({URL: response(URL, text)})).query_docs("모집요강 지원", root_url=ROOT, urls=[URL])
    section = next(section for section in result["sections"] if section["table_count"])
    assert table in section["text"] and section["table_count"] == 2
    assert text[slice(*section["char_range"])] == section["text"]
    protected = doc_sections._protected_blocks(text)[0]
    assert protected == [(text.index("  <table>"), text.index("  </table>") + len("  </table>\n"), "table")]


async def test_actual_hwpx_budget_keeps_limits_with_every_returned_source():
    from test_hwpx import make_hwpx, paragraph

    # Original Astra R2 input: five 9,471-byte HWPX parser outputs, 3,262 chars.
    text = "모집요강: 지원 자격과 원문 조건을 반드시 확인하십시오. " + "가나다라마바 사아자차카타파하. " * 190
    raw = make_hwpx([paragraph(text) + "<hp:p><hp:run><hp:pic/></hp:run></hp:p>"])
    urls = [ROOT + f"guide{i}.hwpx" for i in range(5)]
    saved = {}

    def save(page):
        saved[page["url"]] = copy.deepcopy(page)

    fetcher = Fetcher({url: FetchResult(url, raw, "application/hwp+zip", 200, {}) for url in urls})
    result = await DevDocs(fetcher, save_page=save).query_docs(
        "모집요강 지원", root_url=ROOT, urls=urls, max_pages=5, max_sections=6, max_chars_per_section=4000)
    assert 0 < len(result["sections"]) < 5 and result["status"] == "partial"
    assert devdocs._size(result) <= devdocs.RESPONSE_BYTES and result["truncated"]
    assert "response_byte_limit" in result["warnings"]
    for section in result["sections"]:
        page = next(page for page in result["pages"] if page["url"] == section["url"])
        assert page.get("full_text") is not True
        assert page["extraction_quality"]["status"] == "limited"
        assert page["warnings"] == saved[section["url"]]["warnings"]
        assert page["extraction_quality"] == saved[section["url"]]["quality"]
        source = saved[section["url"]]["markdown"]
        assert source[slice(*section["char_range"])] == section["text"]
        assert page["content_sha256"] == section["content_sha256"] == hashlib.sha256(source.encode()).hexdigest()
    assert len(saved) == 5


async def test_budget_continuation_tracks_the_next_omitted_priority_section():
    text = "# 원문\n" + "".join(f"\n## 지원 안내 {n}\n모집요강 지원 " + "가나다" * 900 + "\n" for n in range(10))
    result = await DevDocs(Fetcher({URL: response(URL, text)})).query_docs(
        "모집요강 지원", root_url=ROOT, urls=[URL], max_sections=10, max_chars_per_section=4000)
    assert 0 < len(result["sections"]) < 8 and result["status"] == "partial"
    assert result["continue"] == {"url": URL, "offset": text.index(f"## 지원 안내 {len(result['sections'])}")}
    assert len(result["pages"]) == 1
    assert devdocs._size(result) <= devdocs.RESPONSE_BYTES


async def test_redirected_archive_alias_keeps_exact_source_quality_context():
    actual = ROOT + "canonical.md"
    final = ROOT + "download/"
    source = "# 모집요강\n지원 " + "가나다" * 1100
    cached = archived(source)
    cached.update(url=actual, final_url=final, full_text=False, quality={"status": "limited"}, warnings=["source caution"])
    unrelated_url = ROOT + "unrelated.md"
    unrelated = archived("# 다른자료\n일치하지않음")
    unrelated["url"] = unrelated_url
    unrelated["warnings"] = ["unrelated evidence " * 2500]
    docs = DevDocs(Fetcher({}), get_cached=lambda url, _: cached if url == URL else unrelated)
    # Force the real public response through byte-pressure trimming.
    result = await docs.query_docs("모집요강 지원", root_url=ROOT, urls=[URL, unrelated_url])
    page = next(page for page in result["pages"] if page.get("source_url") == actual)
    assert page["url"] == URL and page["final_url"] == final
    assert page["full_text"] is False and page["warnings"] == ["source caution"]
    assert result["sections"][0]["url"] == actual
    assert page["content_sha256"] == result["sections"][0]["content_sha256"]
    assert result["truncated"] and len(result["pages"]) == 1


@pytest.mark.parametrize("query,expected", [
    ("모집요강 지역균형", "지역균형전형"),
    ("2027학년도 모집요강 부산캠퍼스", "부산캠퍼스"),
])
async def test_admissions_multiterm_queries_keep_actual_track_and_campus(query, expected):
    text = "# 2027학년도 수시 모집요강\n개요\n\n# 지역균형전형\n모집인원 27명과 면접 조건\n\n# 부산캠퍼스\n지원 자격과 일정\n"
    result = await DevDocs(Fetcher({URL: response(URL, text)}), registry=registry()).query_docs(query, site="test", urls=[URL])
    section = next(section for section in result["sections"] if section["heading_path"] == [expected])
    assert section["match_kinds"] == ["query_terms"]
    assert text[slice(*section["char_range"])] == section["text"]


async def test_long_admissions_excerpt_uses_real_topic_after_year_only_prose():
    text = "# 개별 전형\n2027학년도 " + "가" * 2500 + "\n\n" + "나" * 2500 + "지역균형전형의 지원조건" + "다" * 2500
    result = await DevDocs(Fetcher({URL: response(URL, text)}), registry=registry()).query_docs(
        "2027학년도 모집요강 지역균형", site="test", urls=[URL], max_chars_per_section=500)
    assert len(result["sections"]) == 1 and "지역균형전형" in result["sections"][0]["text"]
    assert result["sections"][0]["match_kinds"] == ["query_terms"]


@pytest.mark.parametrize("title", ["모집 안내", "모집안내"])
async def test_candidate_guide_phrase_outranks_generic_information(title):
    generic, guide = ROOT + "aaa.md", ROOT + "zzz.md"
    docs = DevDocs(Fetcher({guide: response(guide, "# 모집안내\n지원 자격")}), registry=registry())

    async def mapping(*args):
        return {"entries": [{"url": generic, "title": "일반 안내와 모집 일정", "description": ""},
                            {"url": guide, "title": title, "description": ""}],
                "truncated": False, "discovery": {"requests": 0, "errors": [], "limits_reached": []}}

    docs._mapping = mapping
    result = await docs.query_docs("모집요강", site="test", max_pages=1)
    assert result["pages"][0]["url"] == guide
    assert result["sections"]


@pytest.mark.parametrize("title,years,tracks", [
    ("2024학년도 모집요강", ["2027학년도"] * 17, ["수시"] * 9),
    ("입학전형 안내", ["2027학년도", "2028학년도"] * 3 + ["2027학년도"], ["수시", "정시"] * 4 + ["수시"]),
])
async def test_bounded_admissions_observations_retain_year_track_fields_and_ranges(title, years, tracks):
    from local_crawler.admissions import admissions_context

    url = "https://synthetic.ac.kr/admission/"
    text = "# 모집요강\n" + "\n".join(years + tracks)
    page = {"title": title, "markdown": text}
    expected = admissions_context(page, url)
    assert devdocs._size(expected) > 1200
    saved = []
    docs = DevDocs(Fetcher({url: response(url, "<p>모집요강</p>", "text/html")}),
                   extract_html=lambda *_: copy.deepcopy(page), save_page=lambda page: saved.append(page))
    result = await docs.query_docs("모집요강", root_url="https://synthetic.ac.kr/", urls=[url])
    actual = result["pages"][0]["admissions_context"]
    assert actual == expected == saved[0]["admissions_context"]
    assert actual["edition_status"] == "unverified"
    for field in ("academic_years", "tracks", "revision_markers"):
        assert isinstance(actual[field], list)
        for observation in actual[field]:
            original = page[observation["field"]]
            assert original[slice(*observation["char_range"])] == observation["text"]


def test_projected_structured_lists_preserve_whole_observations_and_scalar_limits():
    observations = [{"text": "2027학년도", "field": "markdown", "char_range": [number, number + 7]}
                    for number in range(30)]
    quality = {"status": "limited", "full_text": False, "limited": True,
               "text_fidelity_verified": False, "scientific_validity_verified": False,
               "limitations": ["OCR is unavailable", "Source review required"],
               "warnings": ["Partial extraction"], "observations": observations}
    projected = devdocs._metadata_projection(quality)
    assert devdocs._size(projected) <= 1200 and projected["metadata_truncated"]
    for key in ("status", "full_text", "limited", "text_fidelity_verified", "scientific_validity_verified",
                "warnings", "limitations"):
        assert projected[key] == quality[key]
    assert isinstance(projected["observations"], list) and projected["observations"]
    assert all(item in observations and set(item) == {"text", "field", "char_range"}
               for item in projected["observations"])
    assert quality["observations"] == observations
