"""Offline caller regressions for visible Markdown literals."""

import hashlib
import socket
import weakref

import httpx
import pytest
from lxml import html
from markdown_it import MarkdownIt

from local_crawler import query_intent
from local_crawler.config import Settings
from local_crawler.extraction import extract_html_page
from local_crawler.network import SafeFetcher
from local_crawler.query_intent import (
    build_query_plan,
    evaluate_document_alignment,
    has_active_candidate_exclusion,
    rank_web_candidates,
    section_alignment,
)
from local_crawler.service import CrawlerService


@pytest.mark.parametrize("term", ["<variable>", "[legacy]", r"C:\records", "grammar"])
async def test_authored_html_visible_required_term_preserves_original(term, tmp_path, monkeypatch):
    url = "https://public.example/article"
    raw = br"""<html><head><meta charset="utf-8"><title>Public record</title></head><body>
    <article><h1>Public record</h1><div itemprop="articleBody">
    <p>Unicode syntax reference displays runtime grammar.</p>
    <p>Literal grammar: &lt;variable&gt;, [legacy], C:\records and two values.</p>
    </div></article></body></html>"""
    source = extract_html_page(raw, url)["markdown"]
    visible = html.fragment_fromstring(MarkdownIt("commonmark").render(source), create_parent="main")
    assert term in visible.text_content()

    def deny_network(*_args, **_kwargs):
        pytest.fail("The fixture must use only the mocked transport")

    for name in ("connect", "connect_ex", "sendto"):
        monkeypatch.setattr(socket.socket, name, deny_network)
    for name in ("create_connection", "getaddrinfo"):
        monkeypatch.setattr(socket, name, deny_network)

    calls = []

    def transport(request):
        assert request.method == "GET" and request.headers["host"] == "public.example"
        calls.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /\n")
        return httpx.Response(200, headers={"content-type": "text/html; charset=utf-8"}, content=raw)

    async def resolve(host, port):
        assert (host, port) == ("public.example", 443)
        return ["93.184.216.34"]

    args = Settings(db_path=tmp_path / "caller.db", document_root=tmp_path / "inbox",
                    keep_originals="documents", decisions_api="off", openai_web_search="off", ddgs_search="off")
    service = CrawlerService(args, fetcher=SafeFetcher(resolver=resolve,
                             transport=httpx.MockTransport(transport), interval=0))
    try:
        result = await service.research_web("Unicode syntax reference", urls=[url], must_include=[term],
                                            max_pages=1, max_sections=3, save_to_archive=True)
        assert result["pages"], result.get("failed_urls")
        page = result["pages"][0]
        assert result["status"] == "ok", page["intent_alignment"]
        assert result["sections"]
        assert calls == ["/robots.txt", "/article"]
        saved = service.archive.get(url, 3600)
        assert saved["markdown"] == source
        assert service.originals.read(saved["original"]) == raw
        assert page["content_sha256"] == hashlib.sha256(source.encode()).hexdigest()
        for section in result["sections"]:
            start, end = section["char_range"]
            assert section["evidence_kind"] == "source_passages"
            assert section["text"] == source[start:end]
            assert section["content_sha256"] == page["content_sha256"]
    finally:
        await service.aclose()


@pytest.mark.parametrize(("source", "term", "present"), [
    (r"Literal \<variable\> in prose.", '"<variable>"', True),
    (r"Literal \[legacy\] in prose.", "‘[legacy]’", True),
    (r"Literal \\q in prose.", r"\q", True),
    (r"Literal \q in prose.", r"\q", True),
    (r"Literal \\\\q in prose.", r"\q", False),
    (r"Literal \\\[legacy\\\] in prose.", r"\[legacy\]", True),
    (r"Literal \[legacy\] in prose.", r"\[legacy\]", False),
    (r"Literal C:\records in prose.", r"C:\records", True),
    (r"Literal C:\\records in prose.", r"C:\records", True),
    (r"Literal C:\\\\records in prose.", r"C:\records", False),
    (r"Literal C:\\\\records in prose.", r"C:\\records", True),
    ("Literal &lt;variable&gt; in prose.", "<variable>", True),
    ("Literal &amp;lt;variable&amp;gt; in prose.", "<variable>", False),
    (r"Literal \&lt;variable\&gt; in prose.", "<variable>", False),
    ("Literal &amp;lt;variable&amp;gt; in prose.", "&lt;variable&gt;", True),
    ("Literal &notit; in prose.", "¬it;", False),
    ("Literal &#x5c;&#91;legacy&#92;&#93; in prose.", r"\[legacy\]", True),
    ("Literal <variable> in an HTML tag.", "<variable>", False),
    ("Run \x60[legacy]\x60 as a command.", "[legacy]", False),
    ("Run \x60\x60 \x60[legacy]\x60 \x60\x60 as a command.", "[legacy]", False),
    ("This is an unclosed \x60 marker followed by [legacy].", "[legacy]", True),
    ("Literal \\\x60 and \\[legacy\\] in prose.", "[legacy]", True),
    (r"Literal \$ \[legacy\] and \$ in prose.", "[legacy]", True),
    ("A quoted example:\n\n\x60\x60\x60text\n[legacy]\n\x60\x60\x60\n", "[legacy]", False),
    ("A quoted example:\n\n    [legacy]\n", "[legacy]", False),
    ("An example:\n\n> ~~~\n>\n> [legacy]\n> ~~~\n", "[legacy]", False),
    ("A formula $[legacy]$.", "[legacy]", False),
    (r"A formula \( [legacy] \).", "[legacy]", False),
    ("A formula:\n\\[\n[legacy]\n\\]\n", "[legacy]", False),
    ("A formula <math><mi>[legacy]</mi></math>.", "[legacy]", False),
    ("An HTML <table><tr><td>[legacy]</td></tr></table>.", "[legacy]", False),
    ("An HTML <table><table></table>\n[legacy]</table>.", "[legacy]", False),
    ("A remark <!-- [legacy] -->.", "[legacy]", False),
    ("A label <span title='note > [legacy]'>ordinary</span>.", "[legacy]", False),
    ("A label <span title='hidden'>[legacy]</span>.", "[legacy]", True),
    ("A label <span hidden><span>inner</span> [legacy]</span>.", "[legacy]", False),
    ("A label <span hidden>inner</span> [legacy].", "[legacy]", True),
    ("A label <span style='display: none'>[legacy]</span>.", "[legacy]", False),
    ("<details><summary>Help</summary><p>[legacy]</p></details>", "[legacy]", False),
    ("<details><summary>[legacy]</summary><p>Help</p></details>", "[legacy]", True),
    ("An ordinary [link](/go '[legacy]')", "[legacy]", False),
    ("An ordinary [link][ref].\n\n[ref]: /go '[legacy]'", "[legacy]", False),
    ("A prose distinction uses *legacy*.", "*legacy*", False),
    (r"A prose distinction uses \*legacy\*.", "*legacy*", True),
    (r"A prose distinction uses file\_format.", "file_format", True),
    (r"This reference does not cover \[legacy\].", "[legacy]", False),
    ("# \\[legacy\\]\n\nThis reference does not cover \\[legacy\\].", "[legacy]", False),
    (r"This reference does not cover \[legacy\]. Examples include \[legacy\].", "[legacy]", True),
    (r"This reference covers [legacy](https://public.example/legacy).", "[legacy]", False),
])
def test_literal_requirement_comparison(source, term, present):
    body = "Unicode syntax reference displays runtime grammar.\n\n" + source
    page = {"title": term, "markdown": body, "structured_metadata": {"description": term}}
    plan = build_query_plan("Unicode syntax reference", context="runtime grammar", must_include=[term])

    first = evaluate_document_alignment(page, plan)
    assert first["eligible"] is present
    assert first["missing_must_include"] == ([] if present else [term])
    assert first == evaluate_document_alignment(page, plan)
    assert page["markdown"] == body
    assert plan.must_include == (term,)


def test_candidate_literal_support_is_soft_and_metadata_does_not_certify_body():
    plan = build_query_plan("Unicode syntax", must_include=[r'"C:\records"'])
    rows, _ = rank_web_candidates([
        {"title": "Unicode syntax", "snippet": r"See C:\\records"},
        {"title": "Unicode syntax", "snippet": r"See C:\records"},
    ], plan, use_provider_prior=False)

    assert rows[0]["snippet"] == r"See C:\records"
    assert rows[0]["intent_alignment"]["missing_must_include"] == []
    assert rows[1]["intent_alignment"]["missing_must_include"] == [r'"C:\records"']
    assert all(row["intent_alignment"]["eligible"] for row in rows)
    assert not rows[0]["intent_alignment"]["metadata_is_body_evidence"]
    for page in (
        {"title": rows[0]["snippet"], "markdown": "Unicode syntax is documented."},
        {"title": "Unicode syntax", "markdown": rows[0]["snippet"], "content_kind": "metadata_observation"},
    ):
        assert evaluate_document_alignment(page, plan)["reason"] == "missing_must_include"


def test_plain_text_body_backslashes_are_original_characters():
    body = r"Unicode syntax documents \[legacy\]."
    page = {"markdown": body, "content_kind": "plain_text"}
    plan = build_query_plan("Unicode syntax", must_include=[r"\[legacy\]"])
    assert evaluate_document_alignment(page, plan)["eligible"]
    assert evaluate_document_alignment({"markdown": body}, plan)["reason"] == "missing_must_include"


def test_quoted_phrase_and_exclusion_compare_the_visible_literal():
    body = r"The storage guide documents the literal \[legacy\] directive."
    plan = build_query_plan('storage "[legacy]"')
    visible = evaluate_document_alignment({"markdown": body}, plan)
    assert visible["reason"] == "phrase_match"
    assert section_alignment(body, (), plan, visible)["score_bonus"] > section_alignment(
        body.replace(r"\[legacy\]", "[legacy](/guide)"), (), plan, visible)["score_bonus"]

    excluding = build_query_plan("storage", exclude_terms=["[legacy]"])
    row = {"title": "Storage guide", "snippet": "An example is [legacy]."}
    assert has_active_candidate_exclusion(row, excluding)
    ranked, _ = rank_web_candidates([row], excluding)
    assert ranked[0]["meta_tier"] == "demoted_meta"
    assert evaluate_document_alignment({"markdown": body}, excluding)["reason"] == "excluded_by_intent"
    contrast = evaluate_document_alignment(
        {"markdown": r"The storage guide does not cover \[legacy\]. It describes storage options."}, excluding
    )
    assert contrast["eligible"] and contrast["contrastive_mention"]


def test_simple_visible_blocks_keep_the_same_prose_and_heading_boundaries(monkeypatch):
    source = "\n## 거리 3.25  \n\nA title and \"a quote\" in prose. \n\n###### Café\n\n한국어 본문.\n\n   "
    original = query_intent._simple_visible_markdown
    monkeypatch.setattr(query_intent, "_simple_visible_markdown", lambda text: None)
    reference = query_intent._visible_markdown(source)
    monkeypatch.setattr(query_intent, "_simple_visible_markdown", original)

    assert query_intent._simple_visible_markdown(source) == reference
    assert reference == ('\n거리 3.25\n\n\nA title and "a quote" in prose.\n\n\nCafé\n\n\n한국어 본문.\n\n', {1, 7})


@pytest.mark.parametrize("body", [
    "# A closing ATX fence ##",
    "Setext title\n------------",
    "first\nsecond",
    "paragraph\n\n    indented code",
    "paragraph\n\n1. ordered",
    "paragraph\n\n+ unordered",
    "paragraph\n\n~~~\nfenced code\n~~~",
    "paragraph\n\n> quoted",
    "paragraph with an &amp; entity",
    r"paragraph with a \[literal\]",
    "paragraph with an inline <span hidden>secret</span>",
    "paragraph with a \x60code span\x60",
    "paragraph with a $formula$",
    "paragraph\r\n\r\nwith CRLF",
    "paragraph with \x00 and \uffff",
])
def test_complex_markdown_keeps_the_canonical_projection(body):
    assert query_intent._simple_visible_markdown(body) is None


def test_body_projection_reused_only_within_each_document_alignment(monkeypatch):
    plan = build_query_plan('Unicode syntax "[legacy]"', context="runtime grammar",
                            must_include=["[legacy]", "grammar", "version", "path", "format", "value"],
                            exclude_terms=["[obsolete]"])
    body = r"Unicode syntax runtime grammar explains \[legacy\], version, path, format and value."
    seen = []
    original = query_intent._visible_markdown

    def project(text):
        seen.append(text)
        return original(text)

    monkeypatch.setattr(query_intent, "_visible_markdown", project)
    assert evaluate_document_alignment({"markdown": body}, plan)["eligible"]
    only_code = "Unicode syntax runtime grammar explains \x60[legacy]\x60, version, path, format and value."
    updated = evaluate_document_alignment({"markdown": only_code}, plan)
    assert updated["missing_must_include"] == ["[legacy]"]
    assert seen == [body, only_code]


def test_plain_literal_view_does_not_keep_its_index_alive():
    view = query_intent.PreparedText("Plain evidence", markdown=True)
    assert view.literal_view is view
    ref = weakref.ref(view)
    del view
    assert ref() is None
