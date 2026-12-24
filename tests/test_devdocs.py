"""Synthetic static-document contracts; no product or vendor behavior is inferred."""

from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import time

import httpx
import pytest

from local_crawler.devdocs import DevDocs, RESPONSE_BYTES, discover_docs
from local_crawler.doc_sections import index_sections
from local_crawler.doc_terms import tokenize
from local_crawler.markdown_source import markdown_alternates, parse_markdown_source
from local_crawler.page_source import ParsedPage
from local_crawler.network import CrawlerNetworkError, FetchResult, SafeFetcher

ROOT = "https://docs.example.test/docs/"
URL = ROOT + "model-config"
MD = Path(__file__).with_name("fixtures").joinpath("devdocs/model-config.md").read_bytes()


class Fetcher:
    def __init__(self, responses):
        self.responses, self.calls = responses, []

    async def fetch(self, url, *, scope_prefix=None, respect_robots=True, max_bytes=None):
        self.calls.append((url, scope_prefix, respect_robots))
        value = self.responses.get(url, ValueError("HTTP missing fixture"))
        if isinstance(value, Exception):
            raise value
        return value


def response(url=URL, body=MD, mime="text/markdown", headers=None):
    return FetchResult(url, body, mime, 200, headers or {})


def registry(**changes):
    item = {"id": "synthetic", "aliases": [], "scopes": [ROOT],
            "discovery": {"llms_txt": [ROOT + "llms.txt"], "sitemap": []},
            "markdown_alternate": {"verified": True, "rule": "append_md"},
            "versioning": {"kind": "rolling_current"}, "verification": {"status": "pending"}}
    item.update(changes)
    return [item]


def client(fetcher, **kwargs):
    return DevDocs(fetcher, registry=registry(), **kwargs)


def test_strict_markdown_preserves_crlf_spaces_bom_and_mdx():
    raw = b'\xef\xbb\xbf# Title\r\n\r\n<Note>  spaces  </Note>\r\n'
    page = parse_markdown_source(raw, "text/markdown; charset=utf-8", URL)
    assert page["markdown"] == raw[3:].decode("utf-8")
    assert page["engine"] == "markdown-source" and page["warnings"]


@pytest.mark.parametrize("body,mime,error", [
    (b"# Test\xff", "text/markdown", "invalid_utf8"),
    (b"<!DOCTYPE html><html># title</html>", "text/markdown", "is_html"),
    (b"<html># title</html>", "text/plain", "is_html"),
    (b"ordinary text", "text/plain", "heading_missing"),
    (b"# Test", "application/json", "unsupported_mime"),
    (b"# Test\x00", "text/markdown", "empty_or_binary"),
    (b"```md\n# Only code\n```", "text/markdown", "heading_missing"),
])
def test_invalid_markdown_rejected_without_repair(body, mime, error):
    with pytest.raises(ValueError, match=error):
        parse_markdown_source(body, mime, URL)


def test_alternates_require_explicit_signal_and_same_scope():
    assert markdown_alternates(URL, [ROOT]) == []
    assert markdown_alternates(URL, [ROOT], rule="append_md") == [URL + ".md"]
    links = '<link rel="alternate" type="text/markdown" href="model-config.md">'
    assert markdown_alternates(URL, [ROOT], page=ParsedPage(links.encode(), URL)) == [URL + ".md"]
    assert markdown_alternates(URL, [ROOT], headers={"link": '<https://evil.test/a.md>; rel="alternate"; type="text/markdown"'}) == []


def test_index_has_exact_original_offsets_and_ignores_fenced_headings():
    text = "Title\r\n=====\r\n\r\n## Config\r\n```md\r\n# Fake\r\n```\r\n\r\nEnd\r\n---\r\ntext"
    sections, excluded = index_sections(text)
    assert excluded == 0
    assert [s.heading_path for s in sections] == [("Title",), ("Title", "Config"), ("Title", "End")]
    assert "".join(text[s.start:s.end] for s in sections) == text
    assert sections[1].code_count == 1


def test_sibling_headings_with_skipped_levels_do_not_inherit_previous_institution():
    text = (
        "## 한빛대\r\n학부\r\n\r\n#### 지원 자격\r\n공지\r\n\r\n#### 서류\r\n접수\r\n"
        "\r\n### 추가\r\n일정\r\n\r\n새별대\r\n---\r\n다른 공지\r\n\r\n## 다솔대\r\n안내"
    )
    rows, _ = index_sections(text)
    assert [row.heading_path for row in rows] == [
        ("한빛대",), ("한빛대", "지원 자격"), ("한빛대", "서류"),
        ("한빛대", "추가"), ("새별대",), ("다솔대",),
    ]
    assert "".join(text[row.start:row.end] for row in rows) == text


def test_numeric_query_equivalence_and_identifier_tokens():
    for text in ["1M", "1000000", "1,000,000", "1 million"]:
        assert "1000000" in tokenize(text)
    assert {"--autocompact", "claude_code_auto_compact_window", "package.option"} <= set(tokenize(
        "--autocompact CLAUDE_CODE_AUTO_COMPACT_WINDOW package.option"))


async def test_known_url_exact_text_provenance_and_zero_network_cache():
    fetcher = Fetcher({URL + ".md": response(URL + ".md", headers={"etag": 'W/"original"', "last-modified": "Mon, 01 Dec 2025 00:00:00 GMT"})})
    docs = client(fetcher)
    result = await docs.query_docs("--autocompact 1M", site="synthetic", urls=[URL])
    assert result["status"] == "ok"
    section = result["sections"][0]
    assert "--autocompact" in section["text"]
    source = MD.decode()
    assert source[slice(*section["char_range"])] == section["text"]
    assert section["http_etag"] == 'W/"original"'
    assert section["http_last_modified"] == "Mon, 01 Dec 2025 00:00:00 GMT"
    assert section["content_sha256"] == hashlib.sha256(MD).hexdigest()
    assert section["anchor"]["verified"] is False
    assert result["scope"]["official_status"] == "user_supplied_unverified"
    first_calls = len(fetcher.calls)
    cached = await docs.query_docs("--autocompact 1M", site="synthetic", urls=[URL])
    assert len(fetcher.calls) == first_calls
    assert cached["pages"][0]["status"] == "cached"
    assert cached["limits"]["page_requests"] == 0
    await docs.query_docs("--autocompact 1M", site="synthetic", urls=[URL], ttl_hours=0)
    assert len(fetcher.calls) == first_calls + 1
    assert all(scope == ROOT and respect for _, scope, respect in fetcher.calls)


async def test_archive_callbacks_receive_hours_and_complete_unchanged_markdown():
    saved, read = [], []
    docs = client(Fetcher({URL + ".md": response(URL + ".md")}),
                  save_page=lambda page: saved.append(page), get_cached=lambda url, hours: read.append((url, hours)))
    await docs.query_docs("--model", site="synthetic", urls=[URL], ttl_hours=12)
    assert read == [(URL, 12)]
    assert saved[0]["markdown"] == MD.decode()
    assert saved[0]["url"] == URL and saved[0]["devdocs"]["retrieved_at"] == saved[0]["fetched_at"]
    docs2 = client(Fetcher({}), get_cached=lambda url, hours: saved[0])
    cached = await docs2.query_docs("--model", site="synthetic", urls=[URL])
    assert cached["pages"][0]["status"] == "cached" and not docs2.fetcher.calls


async def test_stale_archive_age_is_not_reset_in_process_cache():
    obtained = datetime.fromtimestamp(time.time() - 3601, timezone.utc).isoformat()
    page = parse_markdown_source(MD, "text/markdown", URL)
    page["devdocs"] = {"retrieved_at": obtained}
    docs = client(Fetcher({}), get_cached=lambda url, hours: page)
    assert docs._cache(URL, 2) is page
    docs.get_cached = None
    assert docs._cache(URL, 0) is None
    assert docs._cache(URL, 1) is None


async def test_html_fallback_on_invalid_md_and_verified_html_anchor():
    body = b'<html><body><main><h1>Title</h1><h2 id="configuration">Configuration</h2><p>Set --autocompact carefully.</p></main></body></html>'
    fetcher = Fetcher({URL + ".md": response(URL + ".md", b"# broken\xff"), URL: response(URL, body, "text/html")})
    docs = client(fetcher, extract_html=lambda raw, url: {"title": "Title", "markdown": "# Title\n\n## Configuration\nSet --autocompact carefully.\n"})
    result = await docs.query_docs("--autocompact", site="synthetic", urls=[URL])
    assert result["status"] == "ok"
    assert result["sections"][0]["representation"] == "html-extracted"
    assert result["sections"][0]["anchor"] == {"verified": True, "id": "configuration"}


async def test_html_signalled_bad_md_keeps_original_http_validators():
    body = b'<html><head><link rel="alternate" type="text/markdown" href="model.md"></head><body>body</body></html>'
    fetcher = Fetcher({URL: response(URL, body, "text/html", {"etag": '"html"'}), ROOT + "model.md": response(ROOT + "model.md", b"# Bad\xff")})
    docs = DevDocs(fetcher, extract_html=lambda raw, url: {"markdown": "# Heading\nSet --model here.\n"})
    result = await docs.query_docs("--model", root_url=ROOT, urls=[URL])
    assert result["pages"][0]["http_etag"] == '"html"'
    assert result["pages"][0]["representation"] == "html-extracted"
    assert result["pages"][0]["final_url"] == URL


@pytest.mark.parametrize("failure,status", [
    (CrawlerNetworkError("robots.txt disallows this URL.", code="robots_disallowed"), "robots_disallowed"),
    (CrawlerNetworkError("Redirect left requested crawl scope.", code="redirect_out_of_scope"), "redirect_out_of_scope"),
    (CrawlerNetworkError("Response exceeds download size limit.", code="too_large"), "too_large"),
])
async def test_denied_md_is_not_used_to_bypass_guards(failure, status):
    fetcher = Fetcher({URL + ".md": failure, URL: response(URL)})
    result = await client(fetcher).query_docs("--model", site="synthetic", urls=[URL])
    assert result["pages"][0]["status"] == status
    if status != "too_large":
        assert len(fetcher.calls) == 1


async def test_out_of_scope_input_fails_before_network():
    fetcher = Fetcher({})
    with pytest.raises(ValueError, match="outside"):
        await client(fetcher).query_docs("flag", site="synthetic", urls=["https://evil.test/docs/"])
    assert not fetcher.calls


async def test_bad_redirect_from_fake_fetcher_is_rejected():
    fetcher = Fetcher({URL + ".md": response("https://evil.test/stolen.md")})
    result = await client(fetcher).query_docs("--model", site="synthetic", urls=[URL])
    assert result["pages"][0]["status"] == "redirect_out_of_scope"
    assert not result["sections"]


async def test_registered_scope_migration_rechecks_new_target_without_widening_scope():
    new_root = "https://newdocs.example.test/manual/"
    new_url = new_root + "model.md"
    fetcher = Fetcher({URL + ".md": CrawlerNetworkError("Redirect left requested scope.", code="redirect_out_of_scope", url=new_url),
                       new_url: response(new_url)})
    docs = DevDocs(fetcher, registry=registry(scopes=[ROOT, new_root]))
    result = await docs.query_docs("--model", site="synthetic", urls=[URL])
    assert result["pages"][0]["final_url"] == new_url
    assert fetcher.calls == [(URL + ".md", ROOT, True), (new_url, new_root, True)]


async def test_noise_is_excluded_only_from_index_and_return_spans():
    noise = "\n" + "\n".join(f"[Menu {n}](https://docs.example.test/nav{n})" for n in range(10)) + "\n"
    noise += "self.__next_f.push(" + '"x"' * 2500 + ")\n\n"
    body = ("# Configuration\n\n" + noise + "Set --autocompact 1M.\n").encode()
    saved = []
    docs = client(Fetcher({URL + ".md": response(URL + ".md", body)}), save_page=lambda page: saved.append(page))
    result = await docs.query_docs("--autocompact", site="synthetic", urls=[URL])
    assert result["sections"]
    for section in result["sections"]:
        assert "__next_f" not in section["text"] and "[Menu" not in section["text"]
        assert saved[0]["markdown"][slice(*section["char_range"])] == section["text"]
    assert "__next_f" in saved[0]["markdown"]


async def test_response_budget_keeps_utf8_whole_sections_and_offsets():
    body = ("# Title\n" + "".join(f"\n## 주제 {n}\n" + "설정 옵션 " * 1500 for n in range(12))).encode()
    docs = client(Fetcher({URL + ".md": response(URL + ".md", body)}))
    result = await docs.query_docs("설정 옵션", site="synthetic", urls=[URL], max_sections=10, max_chars_per_section=12000)
    assert len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode()) <= RESPONSE_BYTES
    assert all(body.decode()[slice(*s["char_range"])] == s["text"] for s in result["sections"])


async def test_no_relevant_sections_instead_of_arbitrary_text():
    result = await client(Fetcher({URL + ".md": response(URL + ".md")})).query_docs("unfindable_xyz", site="synthetic", urls=[URL])
    assert result["status"] == "no_relevant_sections" and result["sections"] == []


async def test_sections_do_not_cut_fences_or_tables_when_limited():
    body = ("# Title\n\n## Prose\n" + "ordinary " * 100 + "--model final.\n\n"
            "## Code\n```shell\n" + "--model " * 100 + "\n```\n\n"
            "## Table\n| Option | Value |\n| --- | --- |\n" + "| --model | test |\n" * 50).encode()
    docs = client(Fetcher({URL + ".md": response(URL + ".md", body)}))
    result = await docs.query_docs("--model", site="synthetic", urls=[URL], max_chars_per_section=500)
    assert result["sections"]
    for section in result["sections"]:
        assert len(section["text"]) <= 500
        assert "```" not in section["text"] and "| --model" not in section["text"]
        assert body.decode()[slice(*section["char_range"])] == section["text"]


async def test_html_alternate_denial_never_counts_as_markdown_success():
    raw = b'<html><link rel="alternate" type="text/markdown" href="model.md"><h1>Config</h1></html>'
    fetcher = Fetcher({URL: response(URL, raw, "text/html"), ROOT + "model.md": CrawlerNetworkError("robots.txt disallows this URL.", code="robots_disallowed")})
    docs = DevDocs(fetcher, extract_html=lambda raw, url: {"markdown": "# Configuration\nUse --model.\n"})
    result = await docs.query_docs("--model", root_url=ROOT, urls=[URL])
    assert result["sections"][0]["representation"] == "html-extracted"
    assert result["sections"][0]["http_etag"] is None
    assert len(fetcher.calls) == 2 and result["limits"]["page_requests"] == 2


async def test_map_llms_sitemap_index_limits_scope_dedup_and_cache():
    llms = "\n".join(f"- [Page {n}]({ROOT}page-{n}.md): flag" for n in range(3000)).encode()
    sitemap = ('<sitemapindex xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">' +
               ''.join(f'<sitemap><loc>https://docs.example.test/child-{n}.xml</loc></sitemap>' for n in range(10)) + '</sitemapindex>').encode()
    responses = {ROOT + "llms.txt": response(ROOT + "llms.txt", llms, "text/plain"),
                 "https://docs.example.test/sitemap.xml": response("https://docs.example.test/sitemap.xml", sitemap, "application/xml")}
    for n in range(5):
        loc = f"https://docs.example.test/child-{n}.xml"
        body = f'<urlset><url><loc>{ROOT}extra-{n}</loc><lastmod>2026-12-01</lastmod></url><url><loc>https://evil.test/a</loc></url></urlset>'.encode()
        responses[loc] = response(loc, body, "application/xml")
    fetcher = Fetcher(responses)
    reg = registry(discovery={"llms_txt": [ROOT + "llms.txt"], "sitemap": ["https://docs.example.test/sitemap.xml"]})
    docs = DevDocs(fetcher, registry=reg)
    result = await docs.map_docs(site="synthetic", limit=10)
    assert result["total"] == 2005
    assert result["discovery"]["requests"] <= 8
    assert {"llms_link_limit", "sitemap_child_limit"} <= set(result["discovery"]["limits_reached"])
    assert result["next_offset"] == 10
    first = len(fetcher.calls)
    second = await docs.map_docs(site="synthetic", limit=10, offset=10)
    assert not {r["url"] for r in result["entries"]} & {r["url"] for r in second["entries"]}
    assert len(fetcher.calls) == first and second["discovery"]["requests"] == 0


async def test_discovery_depth_and_size_limits():
    origin = "https://docs.example.test/"
    responses = {ROOT + "llms.txt": response(ROOT + "llms.txt", b"x" * (1024 * 1024 + 1), "text/plain"),
        origin + "sitemap.xml": response(origin + "sitemap.xml", f'<sitemapindex><sitemap><loc>{origin}child.xml</loc></sitemap></sitemapindex>'.encode(), "text/xml"),
        origin + "child.xml": response(origin + "child.xml", b'<sitemapindex><sitemap><loc>https://evil.test/x</loc></sitemap></sitemapindex>', "text/xml")}
    result = await discover_docs(Fetcher(responses), ROOT, discovery={"llms_txt": [ROOT + "llms.txt"], "sitemap": [origin + "sitemap.xml"]})
    assert "sitemap_depth_limit" in result["discovery"]["limits_reached"]
    assert result["discovery"]["errors"][0]["status"] == "too_large"
    assert result["entries"] == []


async def test_site_discovery_ranks_flag_page_and_cache_uses_no_network():
    llms = f"- [Unrelated]({ROOT}other.md): unrelated\n- [Model effort autocompact]({URL}.md): --model --effort --autocompact\n"
    fetcher = Fetcher({ROOT + "llms.txt": response(ROOT + "llms.txt", llms.encode(), "text/plain"),
                       URL + ".md": response(URL + ".md")})
    docs = client(fetcher)
    result = await docs.query_docs("--autocompact", site="synthetic", max_pages=1)
    assert result["sections"] and result["pages"][0]["url"] == URL + ".md"
    before = len(fetcher.calls)
    cached = await docs.query_docs("--autocompact", site="synthetic", max_pages=1)
    assert len(fetcher.calls) == before and cached["limits"]["discovery_requests"] == 0


async def test_version_alias_is_not_invented_explicit_release():
    url = "https://docs.example.test/3/library.html"
    reg = registry(scopes=["https://docs.example.test/3/"], markdown_alternate={},
                   versioning={"kind": "path_segment", "pattern": r"^/([\d.]+)/", "aliases": ["3"]})
    docs = DevDocs(Fetcher({url: response(url)}), registry=reg)
    result = await docs.query_docs("--model", site="synthetic", urls=[url])
    assert result["pages"][0]["version_label"] == {"kind": "path_segment", "value": "3", "alias": True}


async def test_transport_keeps_only_allowed_original_headers():
    async def resolver(host, port):
        return ["93.184.216.34"]
    headers = {"Content-Type": "text/markdown", "ETag": 'W/"original"', "Last-Modified": "exact-date",
               "Content-Language": "ko", "Link": '<a.md>; rel="alternate"; type="text/markdown"',
               "Set-Cookie": "secret=hidden", "Authorization": "secret", "X-Api-Key": "secret"}
    async with SafeFetcher(transport=httpx.MockTransport(lambda req: httpx.Response(200, content=MD, headers=headers)),
                           resolver=resolver, interval=0) as fetcher:
        result = await fetcher.fetch(URL, respect_robots=False)
    assert result.headers == {"etag": 'W/"original"', "last-modified": "exact-date", "content-language": "ko", "link": headers["Link"]}
    assert FetchResult(URL, MD, "text/markdown", 200).headers == {}


@pytest.mark.parametrize("kwargs", [{"max_pages": 9}, {"max_sections": 11}, {"max_chars_per_section": 100},
                                    {"ttl_hours": -1}, {"urls": []}, {"query": ""}])
async def test_query_input_bounds_without_network(kwargs):
    fetcher = Fetcher({})
    with pytest.raises(ValueError):
        await client(fetcher).query_docs(**{"query": "test", "site": "synthetic", **kwargs})
    assert not fetcher.calls
