"""Keep document CSS in force before projecting authored HTML to evidence."""

from datetime import UTC, datetime
import json

import pytest

from local_crawler.config import Settings
from local_crawler.extraction import extract_html_page
from local_crawler.html_visibility import HTML_VISIBILITY_REVISION
from local_crawler.network import FetchResult
from local_crawler.service import CrawlerService
from local_crawler.universal_research import _extract_research_html
from test_table_visibility import decisions, sha

URL = "https://synthetic.example/guide.html"
PUBLIC = "Public gallery schedule"
HIDDEN = "Closed rehearsal alpha"
INTRO = ("<h1>Museum schedule</h1><p>The museum schedule describes published opening dates, visitor hours "
         "and ticket prices for the exhibitions. This public guide helps visitors plan an afternoon and check "
         "which galleries are available.</p>")
ROW = f"<tr><td>Museum schedule</td><td>{PUBLIC}</td></tr>"
FADE_FRAMES = "@keyframes reveal {from {opacity:0} to {opacity:1}}"
FADE = "opacity:0;animation-name:reveal;animation-duration:1s;animation-fill-mode:forwards;"


def capture(head, content):
    return ('<!doctype html><html><head><meta charset="utf-8"><title>Museum schedule</title>'
            f'{head}</head><body><article><div itemprop="articleBody">{content}</div></article></body></html>').encode()


@pytest.fixture
def fixture_service(tmp_path):
    def create(raw, *, keep="documents", mime="text/html; charset=utf-8"):
        calls, received = [], []

        class Fetcher:
            async def fetch(self, url, **kwargs):
                assert url == URL
                calls.append(url)
                return FetchResult(url, raw, mime, 200, {}, len(raw), len(raw))

            async def aclose(self):
                pass

        settings = Settings(db_path=tmp_path / "test.db", document_root=tmp_path / "inbox", app_mcp="off",
                            decisions_api="on", openai_api_key="sk-fixture-not-a-secret",
                            browser=False, openai_web_search="off", keep_originals=keep)
        return (CrawlerService(settings, fetcher=Fetcher(), allow_local_files=False,
                               decision_transport=decisions(received)), calls, received)
    return create


def verify_projection(result, requests, stored, raw):
    source_payloads = [payload.get("documents") or payload.get("passages", []) for payload in requests]
    assert HIDDEN not in json.dumps([result.get("sections"), result.get("unverified_excerpts"), source_payloads])
    for section in [*result["sections"], *result.get("unverified_excerpts", [])]:
        assert stored[slice(*section["char_range"])] == section["text"]
        assert section["content_sha256"] == sha(stored)
        assert section["raw_sha256"] == sha(raw)
        if evidence := section.get("table_evidence"):
            for item in evidence["context"]:
                assert item["text_sha256"] == sha(stored[slice(*item["char_range"])])


@pytest.mark.parametrize(("css", "markup"), [
    (".hush {display:none}", f'<td class="hush">{HIDDEN}</td>'),
    ("#hush {visibility:collapse}", f'<td id="hush">{HIDDEN}</td>'),
    (".closed > td.hush {opacity:0}", f'<td class="hush">{HIDDEN}</td>'),
    (".closed td span {content-visibility:hidden}", f"<td>Visible hours <span>{HIDDEN}</span> after noon</td>"),
    (".closed th {filter:blur(3px)}", f"<th>{HIDDEN}</th>"),
    ("", f'<td style="display:none">{HIDDEN}</td>'),
    (FADE_FRAMES + f".hush {{{FADE}}}", f'<td class="hush">{HIDDEN}</td>'),
    (FADE_FRAMES + f".hush {{{FADE}animation-play-state:paused}}", f'<td class="hush">{HIDDEN}</td>'),
    (FADE_FRAMES + f".hush {{{FADE}animation-direction:reverse}}", f'<td class="hush">{HIDDEN}</td>'),
    (FADE_FRAMES.replace("to {opacity:1}", "to {opacity:1} 90%, 100% {opacity:0}") + f".hush {{{FADE}}}",
     f'<td class="hush">{HIDDEN}</td>'),
    (FADE_FRAMES + f".hush {{{FADE}animation-name:reveal, unknown}}", f'<td class="hush">{HIDDEN}</td>'),
    (FADE_FRAMES + ".hush {opacity:0;animation:var(--playback)}", f'<td class="hush">{HIDDEN}</td>'),
])
async def test_raw_html_hides_source_before_positive_match_and_decisions(css, markup, fixture_service):
    raw = capture(f"<style>{css}</style>", INTRO + '<table><tr><th>Event</th><th>Schedule</th></tr>'
                  f'<tr class="closed"><td>Museum schedule</td>{markup}</tr>{ROW}</table>')
    service, calls, requests = fixture_service(raw)
    try:
        blocked = await service.research_web("Museum schedule", urls=[URL], must_include=[HIDDEN])
        assert blocked["status"] == "no_relevant_sections"
        assert not blocked["sections"] and not blocked["unverified_excerpts"]
        page = service.archive.get_stored(URL, 10**12)
        assert HIDDEN not in json.dumps(page, ensure_ascii=False)
        assert page["quality"]["html_visibility_revision"] == HTML_VISIBILITY_REVISION
        assert service.originals.read(page["original"]) == raw
        verify_projection(blocked, requests, page["markdown"], raw)

        requests.clear()
        accepted = await service.research_web("Museum schedule", urls=[URL], must_include=[PUBLIC])
        verify_projection(accepted, requests, page["markdown"], raw)
        assert accepted["status"] == "ok"
        assert any(PUBLIC in section["text"] for section in accepted["sections"]), (accepted, page["markdown"])
        assert len(requests) == 2
        assert PUBLIC in json.dumps(requests[0]["documents"])
        assert PUBLIC in json.dumps(requests[1]["passages"])

        unverified = await service.research_web("Museum lunar ocean acoustic telescope", urls=[URL])
        verify_projection(unverified, requests, page["markdown"], raw)
        assert calls == [URL]
    finally:
        await service.aclose()


def test_css_matching_uses_original_context_and_native_disclosures():
    raw = capture('<style>.different .example, .conceal + .later {display:none}</style>'
                  '<style media="print">td {display:none}</style>'
                  '<link rel="stylesheet" href="/styles.css">',
                  INTRO + '<pre><code>&lt;style&gt;.example {display:none}&lt;/style&gt;</code></pre>'
                  '<details><summary>Published details</summary><p class="example">Public disclosure text.</p>'
                  '<p class="conceal">Actual previous sibling.</p><p class="later">Hidden adjacent content.</p>'
                  '<p class="example">Still public.</p><p inert>Inert content.</p>'
                  '<p style="filter:blur(4px)">Blurred content.</p><p data-requires-auth>Auth content.</p>'
                  '<p data-paywall>Paywall content.</p></details><details hidden><p>Hidden details.</p></details>')
    page = extract_html_page(raw, URL)
    markdown = page["markdown"]
    for value in ("Public disclosure text.", "Still public.", "Actual previous sibling.", "collapsed_by_default",
                  "<style>.example {display:none}</style>"):
        assert value in markdown
    for value in ("Hidden adjacent content.", "Inert content.", "Blurred content.", "Auth content.",
                  "Paywall content.", "Hidden details.", "data-local-crawler-disclosure"):
        assert value not in markdown


def test_metadata_only_fallback_prunes_hidden_values_and_keeps_script_provenance():
    public = '<script type="application/ld+json">{"@type":"Article","name":"Public title"}</script>'
    hidden = '<script type="application/ld+json">{"@type":"Article","name":"' + HIDDEN + '"}</script>'
    raw = ('<html><head><style>.hush {display:none}</style></head><body>'
           f'<div class="hush">{hidden}</div>{public}</body></html>').encode()
    page = _extract_research_html(raw, URL)
    assert page["content_kind"] == "metadata_observation"
    assert page["quality"]["html_visibility_revision"] == HTML_VISIBILITY_REVISION
    observed, = page["structured_metadata"]["json_ld"]
    assert observed["script_index"] == 1
    assert observed["properties"]["name"] == "Public title"
    assert HIDDEN not in json.dumps(page)


def test_static_opacity_controls_public_text_without_assuming_an_animation_frame():
    raw = capture(f"<style>{FADE_FRAMES}.fade {{{FADE}}}"
                  ".opaque {opacity:1} .deleted {display:none} .fixed {opacity:0}</style>",
                  '<section class="opaque">' + INTRO + '</section>'
                  '<p class="fade">Animated source text.</p><p class="fade deleted">Still suppressed.</p>'
                  '<p class="fixed">Always transparent.</p>')
    markdown = extract_html_page(raw, URL)["markdown"]
    assert "# Museum schedule" in markdown and "visitor hours" in markdown
    assert all(text not in markdown for text in ("Animated source text.", "Still suppressed.", "Always transparent."))


@pytest.mark.parametrize("state", ["verified", "missing", "tampered"])
@pytest.mark.parametrize("stylesheet", [".hush {display:none}", FADE_FRAMES + f".hush {{{FADE}}}"])
async def test_legacy_actual_html_revalidates_or_withholds_without_archive_mutation(state, stylesheet, fixture_service):
    raw = capture(f"<style>{stylesheet}</style>", INTRO + '<table>'
                  f'<tr><th>Event</th><th>Schedule</th></tr>{ROW}'
                  f'<tr><td>Museum schedule</td><td class="hush">{HIDDEN}</td></tr></table>')
    service, calls, requests = fixture_service(raw, keep="off" if state == "missing" else "documents")
    try:
        captured_at = datetime.now(UTC)
        original = service.originals.save(raw, ".bin", url=URL, mime="text/html", fetched_at=captured_at.timestamp())
        old = extract_html_page(raw.replace(stylesheet.encode(), b""), URL)
        old["quality"]["html_visibility_revision"] = "static-html-v1"
        old.update(url=URL, final_url=URL, fetched_at=captured_at.isoformat(), original=original)
        stored = service.archive.save_capture(old, fetched_at=captured_at.timestamp())
        assert HIDDEN in stored["markdown"]
        if state == "tampered":
            path = service.originals._path(original["sha256"], "bin")
            path.write_bytes(raw[:-1] + b"x")
        direct = service.read_archive(URL)
        assert HIDDEN in json.dumps(direct, ensure_ascii=False) and "공개 범위가 미확인" in str(direct)
        assert direct["extraction_status"] == "visibility_unknown" and direct["quote_eligible"] is False
        explicit = await service.scrape_url(URL)
        hit, = service.search_archive(HIDDEN)
        assert hit["excerpt"] is None and hit["quote_eligible"] is False
        result = await service.research_web("Museum schedule", urls=[URL], must_include=[PUBLIC])
        docs = await service.query_docs("Museum schedule", urls=[URL], root_url=URL)
        assert not calls
        if state == "verified":
            current = extract_html_page(raw, URL)["markdown"]
            assert explicit["markdown"] == current and "historical_source" not in explicit
            verify_projection(result, requests, current, raw)
            assert result["sections"] and docs["sections"]
            assert docs["pages"][0]["content_sha256"] == sha(current)
            assert "read_archive_hint" not in result["sections"][0]
            assert "read_archive_hint" not in docs["sections"][0]
            assert service.originals.read(original) == raw
        else:
            assert explicit["markdown"] == stored["markdown"]
            assert explicit["extraction_status"] == "visibility_unknown" and explicit["quote_eligible"] is False
            assert explicit["fetched_at"] == stored["fetched_at"]
            with pytest.raises(ValueError, match="현재 공개 범위를 확인하지 못했습니다"):
                await service.news.scrape(URL, mode="static", ttl_hours=1)
            assert not result["sections"] and not result["unverified_excerpts"] and not docs["sections"]
            assert result["failed_urls"][0]["status"] == "cached_html_source_scope_unavailable"
            assert docs["pages"][0]["status"] == "cached_html_source_scope_unavailable"
        assert HIDDEN not in json.dumps([result, docs, requests])
        assert service.archive.get_stored(URL, 10**12) == stored | {"cached": True}
        assert service.read_archive(URL) == direct
    finally:
        await service.aclose()


async def test_standalone_markdown_is_not_marked_or_replayed_as_html(fixture_service):
    raw = b"# Museum schedule\n\nMuseum schedule visitors can check the public dates and the exhibition hours."
    service, calls, _ = fixture_service(raw, mime="text/markdown", keep="off")
    try:
        result = await service.research_web("Museum schedule", urls=[URL])
        later = await service.research_web("Museum schedule", urls=[URL])
        assert result["sections"] and later["sections"] and calls == [URL]
        stored = service.archive.get_stored(URL, 10**12)
        assert stored["engine"] == "markdown-source"
        assert "html_visibility_revision" not in stored.get("quality", {})
    finally:
        await service.aclose()
