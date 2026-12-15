import json
from datetime import datetime, timezone
from hashlib import sha1, sha256

from lxml import html
from markdown_it import MarkdownIt
import pytest

from local_crawler.config import Settings
from local_crawler.extraction import extract_html_page
from local_crawler.network import FetchResult
from local_crawler.service import CrawlerService


URL = "https://publisher.example/current/"
GITHUB = "https://github.com/example/public/blob/main/notes.md?plain=1"


def _page(body, url=URL, title="Public record"):
    return extract_html_page(f"<html><head><title>{title}</title></head><body>{body}</body></html>".encode(), url)


def _authored(fragment):
    return _page(f"""<main><h1>Public record</h1>
    <section id="first"><h2>First section</h2><p>Public source paragraph.</p>
    <p>Public second paragraph.</p>{fragment}</section>
    <section id="last"><h2>Last section</h2><p>Public following paragraph.</p></section></main>""")


def _render(markdown):
    return html.fragment_fromstring(MarkdownIt("commonmark", {"html": True}).enable("table").render(markdown),
                                    create_parent="main")


def test_literal_html_text_does_not_create_markdown_or_raw_markup():
    page = _authored(r"""<p>Grammar &lt;var&gt;, quoted slash "\" and `literal`, &amp;lt;,
    [label](/fake), <a href="/real"><em>real</em> [link]</a>.</p>
    <p>{| &lt;table&gt; literal |}</p><p>Start table below.</p>
    <table><caption>Values</caption><tr><td rowspan="2">&lt;var&gt; &amp; \</td><td>7</td></tr>
    <tr><td><code>*keep*</code></td></tr></table>
    <p>After the table <strong>strong</strong> A<sup>-1</sup> <code>code_x</code></p>
    <pre>&lt;a&gt; \</pre>""")
    rendered = _render(page["markdown"])
    expected = r'Grammar <var>, quoted slash "\" and `literal`, &lt;, [label](/fake), real [link].'
    assert expected in " ".join(rendered.text_content().split())
    assert rendered.xpath(".//a/@href") == ["https://publisher.example/real"]
    assert rendered.xpath(".//a/em/text()") == ["real"]
    assert rendered.xpath(".//table/caption/text()") == ["Values"]
    assert rendered.xpath(".//td[@rowspan='2']/text()") == ["<var> & \\"]
    assert rendered.xpath(".//td/code/text()") == ["*keep*"]
    assert rendered.xpath(".//sup/text()") == ["-1"]
    assert rendered.xpath(".//pre/code/text()") == ["<a> \\\n"]
    labels = [tag.text_content() for tag in rendered]
    assert labels.index("{| <table> literal |}") < labels.index("Start table below.")
    table_position = next(i for i, tag in enumerate(rendered) if tag.tag == "table")
    assert labels.index("Start table below.") < table_position < next(
        i for i, text in enumerate(labels) if text.startswith("After the table"))


def test_definition_continuation_retains_visible_literal_text_and_real_link():
    page = _authored("""<dl><dt>Definition</dt><dd><p>First paragraph.</p>
        <p>&lt;<a href="/terms">Reference</a>&gt; and <code>&lt;x&gt;</code>.</p></dd></dl>""")
    rendered = _render(page["markdown"])
    assert "<Reference> and <x>." in rendered.text_content()
    assert rendered.xpath(".//a/@href") == ["https://publisher.example/terms"]
    assert rendered.xpath(".//code/text()") == ["<x>"]
    assert not rendered.xpath(".//pre")


def test_closed_details_retains_public_source_order_and_reports_default_state():
    page = _authored("""<p>BEFORE_DETAILS</p>
    <details>PUBLIC_DIRECT<!-- note -->PUBLIC_COMMENT_TAIL<span>PUBLIC_CHILD</span>PUBLIC_CHILD_TAIL
    <summary>PUBLIC_SUMMARY <em>PUBLIC_EM</em><span hidden>HIDDEN_SUMMARY_CHILD</span> PUBLIC_SUMMARY_TAIL</summary>
    PUBLIC_AFTER_SUMMARY<summary>PUBLIC_EXTRA_SUMMARY</summary>PUBLIC_EXTRA_TAIL
    <details open><summary>PUBLIC_NESTED_OPEN</summary>PUBLIC_OPEN_TEXT</details></details>
    PUBLIC_AFTER_CLOSED
    <details>PUBLIC_NO_SUMMARY<em>PUBLIC_NO_LABEL_CHILD</em></details>PUBLIC_AFTER_EMPTY
    <details open="false">PUBLIC_OPEN_DIRECT<summary>PUBLIC_OPEN_LABEL</summary>PUBLIC_OPEN_TAIL
    <details>PUBLIC_NESTED_DIRECT<summary>PUBLIC_NESTED_LABEL</summary>PUBLIC_NESTED_TAIL</details>
    PUBLIC_AFTER_NESTED</details>PUBLIC_AFTER_OPEN""")
    text = _render(page["markdown"]).text_content()
    assert "HIDDEN_" not in text and "HIDDEN\\_" not in page["markdown"]
    expected = ("BEFORE_DETAILS", "PUBLIC_DIRECT", "PUBLIC_COMMENT_TAIL", "PUBLIC_CHILD", "PUBLIC_CHILD_TAIL",
                "PUBLIC_SUMMARY", "PUBLIC_EM", "PUBLIC_SUMMARY_TAIL", "PUBLIC_AFTER_SUMMARY", "PUBLIC_EXTRA_SUMMARY",
                "PUBLIC_EXTRA_TAIL", "PUBLIC_NESTED_OPEN", "PUBLIC_OPEN_TEXT", "PUBLIC_AFTER_CLOSED",
                "PUBLIC_NO_SUMMARY", "PUBLIC_NO_LABEL_CHILD", "PUBLIC_AFTER_EMPTY",
                "PUBLIC_OPEN_DIRECT", "PUBLIC_OPEN_LABEL", "PUBLIC_OPEN_TAIL", "PUBLIC_NESTED_DIRECT",
                "PUBLIC_NESTED_LABEL", "PUBLIC_NESTED_TAIL", "PUBLIC_AFTER_NESTED", "PUBLIC_AFTER_OPEN")
    assert [text.index(item) for item in expected] == sorted(text.index(item) for item in expected)
    assert text.count("PUBLIC_EXTRA_SUMMARY") == 1
    assert page["markdown"].count("collapsed_by_default") == 3
    assert "collapsed_by_default" not in text


def test_public_details_preserves_local_code_math_and_tables_and_prunes_restricted_descendants():
    page = _page("""<main><article><h1>Publisher record</h1><div itemprop="articleBody">
        <p>The authored introduction records the expected impact of this change.</p>
        <details class="spoiler"><summary>Compatibility note</summary>
        <p>The flag does not change silently.</p><pre>run --safe</pre>
        <script type="math/tex">a-b</script><script>SCRIPT_PRIVATE</script>
        <table><tr><th>Version</th><th>Flag</th></tr><tr><td>3.11</td><td>Enabled</td></tr></table>
        <span style="filter:blur(1px)">BLUR_PRIVATE</span> Retained tail.
        <span data-state="closed">SCRIPT_TAB_PRIVATE</span><p aria-hidden="true">ARIA_PRIVATE</p>
        <div data-private="true"><details open><summary>PRIVATE_LABEL</summary>PRIVATE_DESCENDANT</details></div>
        <div data-auth-required="true">AUTH_PRIVATE</div><div data-paywall="locked">PAYWALL_PRIVATE</div>
        <div inert>INERT_PRIVATE</div><div style="display:none"><pre>DISPLAY_PRIVATE</pre></div>
        <div class="stylesheet-hidden">CSS_PRIVATE</div></details>
        <p>The authored conclusion remains after the panel.</p>
        </div></article><style>.stylesheet-hidden { display: none }</style></main>""")
    markdown = page["markdown"]
    document = _render(markdown)
    assert not any(marker in json.dumps(page).replace("\\_", "_") for marker in (
        "SCRIPT_PRIVATE", "BLUR_PRIVATE", "SCRIPT_TAB_PRIVATE", "ARIA_PRIVATE", "PRIVATE_LABEL",
        "PRIVATE_DESCENDANT", "AUTH_PRIVATE", "PAYWALL_PRIVATE", "INERT_PRIVATE", "DISPLAY_PRIVATE", "CSS_PRIVATE",
    ))
    assert document.xpath(".//pre/code/text()") == ["run --safe\n"]
    assert document.xpath(".//table//td/text()") == ["3.11", "Enabled"]
    witnesses = ("Compatibility note", "does not change silently", "run --safe", "a-b", "3.11",
                 "Retained tail", "authored conclusion")
    assert [markdown.index(item) for item in witnesses] == sorted(markdown.index(item) for item in witnesses)


def test_unknown_access_or_dynamic_ancestry_does_not_admit_native_details():
    page = _authored("""<div data-auth-required><details open><summary>PRIVATE_LABEL</summary>
        <p>PRIVATE_BODY</p></details></div><div hidden><details><summary>HIDDEN_LABEL</summary>
        HIDDEN_BODY</details></div><div aria-hidden="true"><details><summary>UNCERTAIN_LABEL</summary>
        UNKNOWN_BODY</details></div><div role="tabpanel" data-state="closed"><details>
        <summary>TAB_LABEL</summary>TAB_BODY</details></div>""")
    rendered = _render(page["markdown"]).text_content()
    for text in ("PRIVATE_LABEL", "PRIVATE_BODY", "HIDDEN_LABEL", "HIDDEN_BODY", "UNKNOWN_BODY", "TAB_BODY"):
        assert text not in rendered
    assert "collapsed_by_default" not in page["markdown"]


def test_visibility_signals_do_not_conflate_aria_and_zero_blur_with_restrictions():
    page = _authored("""<p aria-hidden="true">Visually public aria-marked prose.</p>
    <p style="filter: grayscale(1) blur(0px)">Public zero blur claim.</p>
    <p style="filter: blur(0px) blur(2px)">Invisible blur claim.</p>
    <aside><h3>Research context</h3><p>Public authored sidebar.</p></aside>
    <aside role="complementary"><h3>Other entries</h3><p>Navigation sidebar.</p></aside>""")
    assert page["full_text"] is False
    for visible in ("Visually public", "Public zero blur", "### Research context", "Public authored sidebar"):
        assert visible in page["markdown"]
    for hidden in ("Invisible blur", "Other entries", "Navigation sidebar"):
        assert hidden not in page["markdown"]


@pytest.mark.parametrize("headline, expected", [
    ("<h1>Public record</h1>", True),
    ("<h1 hidden>Public record</h1>", False),
    ("<h1>Different record</h1>", False),
    ("<h1>Public record</h1><h1>Another heading</h1>", False),
])
def test_external_article_heading_requires_one_visible_identity_in_order(headline, expected):
    page = _page(f"""<article><header>{headline}</header>
        <p>Wrapper prose not in the source body.</p>
        <div itemprop="articleBody"><p>Authored body text.</p></div></article>""")
    assert page["markdown"].startswith("# Public record\n\n") is expected
    assert "Authored body text." in page["markdown"]
    assert "Wrapper prose" not in page["markdown"]


def _github_payload(source, path="notes.md", language="Markdown"):
    lines = source.removesuffix("\n").split("\n")
    header = {"mode": "file", "isGitLfs": False,
              "shortPath": sha1(f"blob {len(source.encode())}\0".encode() + source.encode(),
                                usedforsecurity=False).hexdigest()[:7],
              "lineInfo": {"truncatedLoc": str(len(lines)), "truncatedSloc": str(sum(bool(x.strip()) for x in lines))}}
    ref = {"name": "main", "currentOid": "a" * 40}
    return {"payload": {
        "codeViewLayoutRoute": {"repo": {"ownerLogin": "example", "name": "public", "public": True, "private": False},
                                "path": path, "refInfo": dict(ref), "currentUser": None},
        "codeViewBlobLayoutRoute": {"path": path, "refInfo": dict(ref), "blob": {
            "displayName": path, "displayUrl": f"https://github.com/example/public/blob/main/{path}?raw=true",
            "language": language, "viewable": True, "isPlain": True, "truncated": False, "large": False,
            "renderImageOrRaw": False, "image": False, "headerInfo": header}},
        "codeViewBlobLayoutRoute.StyledBlob": {"rawLines": lines},
    }}


def _github_html(payload, *, initial="/example/public/blob/main/notes.md", restriction=""):
    data = payload if isinstance(payload, str) else json.dumps(payload).replace("<", "\\u003c")
    return f"""<html><head><title>File title</title></head><body>
        <main><react-app app-name="code-view" initial-path="{initial}" {restriction}>
        <script type="application/json" data-target="react-app.embeddedData">{data}</script>
        <div>UI gutter 0001</div><div>UI gutter 1000</div>
        <p>Wrapper can contain independently incomplete rendered text.</p>
        </react-app></main></body></html>""".encode()


def _github_page(payload, *, url=GITHUB, **kwargs):
    return extract_html_page(_github_html(payload, **kwargs), url)


def test_public_file_payload_preserves_source_and_has_blob_provenance():
    source = "# File title\n\n```python\nvalue = 3\n```\n\n## Final heading\n\nTail.\n"
    page = _github_page(_github_payload(source))
    assert page["full_text"] is True
    assert page["markdown"] == source
    assert page["quality"]["source_line_count"] == len(source.splitlines())
    assert page["quality"]["source_scope"] == "public_blob_raw_lines"


def test_public_file_code_is_fenced_without_executing_authored_markup():
    source = '<script>alert("literal")</script>\n```\n'
    page = _github_page(_github_payload(source, "code.html", "HTML"),
                        url=GITHUB.replace("notes.md", "code.html"), initial="/example/public/blob/main/code.html")
    assert page["full_text"] is True
    rendered = _render(page["markdown"])
    assert rendered.xpath(".//pre/code/text()") == [source]
    assert not rendered.xpath(".//script")


@pytest.mark.parametrize("case", [
    "truncated", "missing_line", "private", "wrong_repo", "wrong_ref", "wrong_path", "wrong_language",
    "wrong_oid", "wrong_blob", "wrong_initial", "wrong_display", "embedded_newline", "oversize", "oversize_script",
    "active_markup", "active_link", "escaped_active_link", "unsafe_comment", "bot_only", "locked",
    "malformed", "duplicate",
])
def test_unverified_file_payload_stays_partial_without_wrapper_evidence(case):
    source = {
        "oversize": "x" * (1024 * 1024 + 1),
        "active_markup": '<img src="/x" onerror="x">',
        "active_link": "[bad](j&#x61;vascript:boom)",
        "escaped_active_link": r"[bad](javascript\:boom)",
        "unsafe_comment": '<!--> <img src="/x" onerror="x"> -->',
    }.get(case, "# Authored heading\n\nAuthored text.\n")
    payload = _github_payload(source)
    p = payload["payload"]
    view, layout, styled = (p[k] for k in ("codeViewBlobLayoutRoute", "codeViewLayoutRoute",
                                         "codeViewBlobLayoutRoute.StyledBlob"))
    blob = view["blob"]
    kwargs = {}
    if case == "truncated":
        blob["truncated"] = True
    elif case == "missing_line":
        styled["rawLines"].pop()
    elif case == "private":
        layout["repo"]["private"] = True
    elif case == "wrong_repo":
        layout["repo"]["ownerLogin"] = "different"
    elif case == "wrong_ref":
        view["refInfo"]["name"] = "different"
    elif case == "wrong_path":
        view["path"] = "../notes.md"
    elif case == "wrong_language":
        blob["language"] = "JavaScript"
    elif case == "wrong_oid":
        view["refInfo"]["currentOid"] = "b" * 40
    elif case == "wrong_blob":
        blob["headerInfo"]["shortPath"] = "9999999"
    elif case == "wrong_initial":
        kwargs["initial"] = "/example/public/blob/main/else.md"
    elif case == "wrong_display":
        blob["displayUrl"] = "https://unrelated.example/mirror"
    elif case == "embedded_newline":
        styled["rawLines"][0] += "\n"
    elif case == "bot_only":
        kwargs["restriction"] = 'class="bot-only"'
    elif case == "locked":
        kwargs["restriction"] = 'data-paywall="locked"'
    elif case == "malformed":
        payload = "{bad json}"
    elif case == "duplicate":
        payload = json.dumps(payload).replace('"viewable": true', '"viewable": false, "viewable": true')
    elif case == "oversize_script":
        payload = json.dumps(payload) + " " * (4 * 1024 * 1024)
    page = _github_page(payload, **kwargs)
    assert page["full_text"] is False
    assert page["content_kind"] == "metadata_observation"
    assert page["quality"]["source_scope"] == "unverified_file_wrapper"
    assert "UI gutter" not in page["markdown"] and "Authored" not in page["markdown"]


def test_labeled_generated_wrapper_text_is_metadata_and_restricted_text_stays_out():
    page = _page("""<section data-e2e="center-col-desktop-metadata"><div>
        <div><h1 data-e2e="doc_page_title"></h1><p>Public identity</p>
        <button data-e2e="ai-enhanced-tag">AI-enhanced description</button></div>
        <div data-e2e="description">This wrapper claims 99 notices.</div></div></section>
        <div class="blurred_page"><p>Restricted evidence marker.</p></div>""",
        "https://www.scribd.com/document/123/example")
    assert page["title"] == "Public identity"
    assert page["full_text"] is False
    assert page["content_kind"] == "metadata_observation"
    assert page["content_scope"] == "generated_description_metadata_only"
    assert "99 notices" not in page["markdown"]
    assert "Restricted evidence" not in str(page)
    assert page["structured_metadata"]["generated_description"] == {
        "label": "AI-enhanced description", "text": "This wrapper claims 99 notices.", "truncated": False,
        "source": "Scribd document wrapper", "source_scope": "generated_description",
        "authored_document_text": False,
    }


def test_generated_wrapper_metadata_prunes_descendants_and_keeps_visible_tails():
    page = _page("""<section data-e2e="center-col-desktop-metadata"><div>
        <div><h1 data-e2e="doc_page_title">Record</h1>
        <p>Public <em>document<span hidden><i>TITLE_HIDDEN</i></span></em> identity</p>
        <button data-e2e="ai-enhanced-tag">AI<span hidden>LABEL_HIDDEN</span>-enhanced description</button></div>
        <div data-e2e="description">Description
        <span class="blurred_page"><i>RESTRICTED_HIDDEN</i></span>visible tail.
        <span aria-hidden="true">Visible ARIA.</span>
        <span style="filter:blur(3px);filter:none">Visible override.</span>
        <span style="filter:blur(3px)!important;filter:none">FILTER_HIDDEN</span>
        <span style="filter:blur(3px);--raw:';filter:none;'">FAKE_RESET_HIDDEN</span>
        <span title="a"><i inert>INERT_HIDDEN</i>Visible nested tail.</span>
        <script>SCRIPT_HIDDEN</script><template>TEMPLATE_HIDDEN</template>
        <details><summary>Visible summary.<b hidden>SUMMARY_HIDDEN</b></summary>
        Public expandable description.</details>
        </div></div></section>""", "https://www.scribd.com/document/123/example")
    assert page["title"] == "Public document identity"
    metadata = page["structured_metadata"]["generated_description"]
    assert metadata["label"] == "AI-enhanced description"
    assert metadata["text"] == ("Description visible tail. Visible ARIA. Visible override. "
                               "Visible nested tail. Visible summary. Public expandable description.")
    assert metadata["contains_collapsed_by_default"] is True
    assert metadata["authored_document_text"] is False
    assert "_HIDDEN" not in json.dumps(page)
    assert "Description" not in page["markdown"]


@pytest.mark.parametrize("marked_node", ["parent", "label", "title", "description"])
def test_hidden_components_cannot_turn_generated_prose_into_document_text(marked_node):
    attr = {marked_node: "hidden"}
    page = _page(f"""<section data-e2e="center-col-desktop-metadata" {attr.get("parent", "")}>
        <div><h1 data-e2e="doc_page_title">Record</h1>
        <p {attr.get("title", "")}>WRAPPER_TITLE</p>
        <button data-e2e="ai-enhanced-tag" {attr.get("label", "")}>AI-enhanced</button></div>
        <div data-e2e="description" {attr.get("description", "")}>UNATTRIBUTED_PROSE</div>
        </section>""", "https://www.scribd.com/document/123/example")
    assert page["content_scope"] == "generated_description_metadata_only"
    assert page["structured_metadata"] == {}
    assert "UNATTRIBUTED_PROSE" not in json.dumps(page)
    assert "WRAPPER_TITLE" not in json.dumps(page)


def test_details_preserve_public_block_boundaries():
    page = _authored("""<details><summary>PUBLIC_SUMMARY</summary>PUBLIC_DETAIL</details>PUBLIC_AFTER
        <details open>OPEN_BEFORE<summary>OPEN_SUMMARY</summary>OPEN_AFTER</details>PUBLIC_END""")
    rendered = _render(page["markdown"])
    assert [str(node) for node in rendered.xpath(".//p/text()")
            if any(prefix in node for prefix in ("PUBLIC_", "OPEN_"))] == [
        "PUBLIC_SUMMARY", "PUBLIC_DETAIL", "PUBLIC_AFTER", "OPEN_BEFORE", "OPEN_SUMMARY", "OPEN_AFTER", "PUBLIC_END",
    ]


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["github", "scribd"])
@pytest.mark.parametrize("original_state", ["saved", "missing", "hash_mismatch"])
async def test_old_html_cache_is_replayed_or_withheld_without_rewriting_archive(tmp_path, kind, original_state):
    subject = "Boreal lichens"
    wrapper_body = f"""<section data-e2e="center-col-desktop-metadata">
        <div><h1 data-e2e="doc_page_title">Record</h1><p>{subject}</p>
        <button data-e2e="ai-enhanced-tag">AI-enhanced description</button></div>
        <div data-e2e="description">Wrapper generated claim.
        <span class="blurred_page">RESTRICTED_CACHE_MARKER</span></div></section>"""
    source = f"# {subject}\n\n{subject} occur on exposed granite in the northern landscape.\n"
    if kind == "github":
        url = GITHUB
        raw = _github_html(_github_payload(source))
        legacy = source + "\nUI gutter 0001\n"
    else:
        url = "https://www.scribd.com/document/123/field-record"
        raw = wrapper_body.encode()
        legacy = f"# {subject}\n\n{subject} Wrapper generated claim. RESTRICTED_CACHE_MARKER\n"
    alias = url + ("&" if "?" in url else "?") + "utm_source=alias#fragment"
    calls = []

    class FixtureFetcher:
        async def fetch(self, target, **kwargs):
            calls.append(target)
            assert target == url
            return FetchResult(url, raw, "text/html; charset=utf-8", 200)

        async def aclose(self):
            pass

    settings = Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox",
                        keep_originals="off" if original_state == "missing" else "documents",
                        decisions_api="off", openai_web_search="off", ddgs_search="off")
    service = CrawlerService(settings, fetcher=FixtureFetcher())
    try:
        now = datetime.now(timezone.utc).isoformat()
        raw_sha = sha256(raw).hexdigest()
        original = service.originals.save(raw, ".bin", url=url, mime="text/html")
        page = {"title": subject, "markdown": legacy, "engine": "markdownify:generic",
                "url": url, "final_url": url, "fetched_at": now, "original": original,
                "devdocs": {"retrieved_at": now, "response_url": url, "canonical_url": url,
                            "representation": "html-extracted", "version_label": {"kind": "unknown", "value": None},
                            "raw_sha256": "f" * 64 if original_state == "hash_mismatch" else raw_sha,
                            "content_sha256": sha256(legacy.encode()).hexdigest()}}
        service.archive.save(page)
        explicit_before = service.read_archive(url)
        research = await service.research_web(subject, urls=[alias], max_pages=1)
        docs = await service.query_docs(subject, urls=[alias], root_url=url, max_pages=1)
        assert calls == []
        if original_state == "saved":
            assert research["pages"], research["failed_urls"]
            projected = research["pages"][0]
            current = extract_html_page(raw, url)
            body_sha = sha256(current["markdown"].encode()).hexdigest()
            assert projected["cached"] and projected["raw_sha256"] == raw_sha
            assert not projected["archive_saved"] and "read_archive_hint" not in projected
            assert projected["content_sha256"] == body_sha != page["devdocs"]["content_sha256"]
            assert docs["pages"][0]["content_sha256"] == body_sha
            assert docs["pages"][0]["status"] == "cached"
            for result in (research, docs):
                assert "UI gutter" not in json.dumps(result)
                assert "RESTRICTED_CACHE_MARKER" not in json.dumps(result)
                if kind == "github":
                    assert result["sections"]
                for section in result["sections"]:
                    start, end = section["char_range"]
                    assert section["content_sha256"] == body_sha
                    assert section["text"] == current["markdown"][start:end]
                    assert "read_archive_hint" not in section
            assert projected["evidence_kind"] == ("source_passages" if kind == "github" else "metadata_observation")
        else:
            assert research["failed_urls"][0]["status"] == "cached_html_source_scope_unavailable"
            assert docs["pages"][0]["status"] == "cached_html_source_scope_unavailable"
            assert research["sections"] == research["unverified_excerpts"] == docs["sections"] == []

        no_save = await service.research_web(subject, urls=[url], max_pages=1, save_to_archive=False)
        assert not no_save["pages"][0]["cached"] and not no_save["pages"][0]["archive_saved"]
        assert "RESTRICTED_CACHE_MARKER" not in json.dumps(no_save)
        assert calls == [url]
        assert service.read_archive(alias) == explicit_before
        assert service.archive.get_stored(url, 60)["markdown"] == legacy
        assert service.originals.read(original) == (None if original_state == "missing" else raw)
    finally:
        await service.aclose()


def test_conflicting_generated_wrappers_do_not_fall_back_to_density_prose():
    wrapper = """<section data-e2e="center-col-desktop-metadata"><div>
        <div><h1 data-e2e="doc_page_title"></h1><p>Public identity</p>
        <button data-e2e="ai-enhanced-tag">AI-enhanced description</button></div>
        <div data-e2e="description">{}</div></div></section>"""
    page = _page(wrapper.format("Generated claim A") + wrapper.format("Generated claim B"),
                 "https://www.scribd.com/document/123/example")
    assert page["full_text"] is False and page["content_kind"] == "metadata_observation"
    assert not page["structured_metadata"]
    assert "Generated claim" not in str(page)
