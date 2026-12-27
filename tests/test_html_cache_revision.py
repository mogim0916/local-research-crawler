"""Pre-selection HTML captures require a verified, offline replay before use."""

from datetime import UTC, datetime
from hashlib import sha256

import pytest

from local_crawler.extraction import extract_html_page
from local_crawler.html_visibility import HTML_VISIBILITY_REVISION
from local_crawler.universal_research import _extract_research_html
from test_devdocs_refresh import FINAL, QUERY, ROOT, START, html, refresh
from test_public_main_selection import BULLETIN, CONTROLS, FIRST, HEADING, LEAD, SECOND, TITLE, _document
from test_research_intent import make as make


MIME = "text/html; charset=utf-8"
STUB = html(head=refresh("b"))[2]
HOURS = "해솔과학관의 개장 시간은 매일 오전 {}시입니다. 입장 마감 후에는 입장이 불가능합니다. 어린이도 마찬가지입니다."
HIDDEN = _document(f'<article aria-hidden="true"><p>{HOURS.format(9)}</p></article>'
                   f'<main><p>{HOURS.format(10)}</p></main>', "해솔과학관 개장 시간")
OG_TITLE = f'<meta property="og:title" content="{TITLE}">'.encode()
FORM = _document(f'<main><form name="searchForm">{CONTROLS}{BULLETIN}</form></main>').replace(
    b"<title>", OG_TITLE + b"<title>")


def seed(service, raw, old, *, original="saved", final=START, revision="static-html-v6"):
    stamp = datetime.now(UTC)
    old["quality"]["html_visibility_revision"] = revision
    old.update(url=START, final_url=final, fetched_at=stamp.isoformat())
    if original != "absent":
        old["original"] = service.originals.save(
            raw, ".bin", url=START, final_url=final, mime=MIME, fetched_at=stamp.timestamp())
    old["devdocs"] = {
        "retrieved_at": stamp.isoformat(), "response_url": final, "canonical_url": final,
        "raw_sha256": "f" * 64 if original == "mismatch" else sha256(raw).hexdigest(),
        "content_sha256": sha256(old["markdown"].encode()).hexdigest(),
        "representation": old.get("representation", "html-extracted"), "anchors": {},
        "version_label": {"kind": "unknown", "value": None},
    }
    service.archive.save_capture(old, fetched_at=stamp.timestamp())
    return service.archive.get_stored(START, 3600)


async def test_old_free_notice_is_rechecked_before_reusing_a_protected_section(make):
    service = make([])
    key = "Locked archive passage"
    raw = ('<html><head><title>Public introduction</title>'
           '<script type="application/ld+json">{"isAccessibleForFree":true}</script></head>'
           '<body><article><h1>Introduction</h1><p>Visitors can see the schedule at the entrance. '
           'The museum posts the dates in advance for school groups and other visitors.</p>'
           f'<p data-paywall="true">{key}.</p></article></body></html>').encode()
    old = extract_html_page(raw.replace(b' data-paywall="true"', b""), START, content_type=MIME)
    saved = seed(service, raw, old, revision="static-html-v9")
    assert key in saved["markdown"]
    fresh = await service.scrape_url(START)
    assert "Visitors" in fresh["markdown"] and key not in fresh["markdown"]
    assert not service.read_archive(START)["quote_eligible"]
    hit, = service.search_archive(key)
    assert hit["excerpt"] is None and not hit["quote_eligible"]
    assert service.archive.get_stored(START, 3600) == saved and not service.fetcher.calls


@pytest.mark.parametrize("raw,previous,query,answer", [
    (HIDDEN, html()[2], QUERY, "오전 10시"),
    (_document(f"<main>{HEADING}{FIRST}{SECOND}</main>"), _document(FIRST), "특별 신청 장학생 수수료", "“수수료”"),
    (FORM, b"<html><head>" + OG_TITLE + b"</head></html>", "솔빛대 생활관 입주 신청", LEAD),
], ids=["hidden", "parallel", "search-form"])
async def test_v6_body_selection_uses_the_retained_bytes_and_preserves_old_offsets(make, raw, previous, query, answer):
    service = make([])
    saved = seed(service, raw, _extract_research_html(previous, START, content_type=MIME))
    if raw == FORM:
        assert saved["engine"] == "html-structured-metadata"
    digest = saved["devdocs"]["content_sha256"]
    assert answer not in saved["markdown"]
    current = await service.scrape_url(START)
    assert answer in current["markdown"] and "오전 9시" not in current["markdown"]
    replay = current["quality"]["cache_source_revalidation"]
    assert not replay["same_body_as_archive"] and replay["archived_body_sha256"] == digest
    assert replay["http_mime_verified"] and current["quality"]["html_visibility_revision"] == HTML_VISIBILITY_REVISION
    research = await service.research_web(query, urls=[START])
    docs = await service.query_docs(query, root_url=ROOT, urls=[START])
    assert not research["pages"][0]["archive_saved"]
    for result in (research, docs):
        assert "오전 9시" not in str(result) and "read_archive_hint" not in str(result)
        assert any(answer in row["text"] for row in result["sections"])
        for row in result["sections"]:
            assert row["text"] == current["markdown"][slice(*row["char_range"])]
            assert row["content_sha256"] == sha256(current["markdown"].encode()).hexdigest() != digest
            assert row["raw_sha256"] == sha256(raw).hexdigest()
    archived = service.read_archive(START, offset=7, max_chars=100, expected_content_sha256=digest)
    assert archived["markdown"] == saved["markdown"][7:107]
    assert archived["historical_markdown_sha256"] == digest and archived["quote_eligible"] is False
    assert service.originals.read(saved["original"]) == raw
    assert service.archive.get_stored(START, 3600) == saved and not service.fetcher.calls


@pytest.mark.parametrize("raw,original", [
    (HIDDEN, "absent"), (HIDDEN, "mismatch"), (STUB, "absent"), (STUB, "saved"),
], ids=["absent", "mismatch", "refresh-absent", "refresh-saved"])
async def test_unverifiable_v6_body_or_superseded_refresh_is_inspection_only(make, raw, original):
    service = make([])
    saved = seed(service, raw, extract_html_page(html()[2], START, content_type=MIME), original=original)
    research = await service.research_web(QUERY, urls=[START])
    docs = await service.query_docs(QUERY, root_url=ROOT, urls=[START])
    assert research["sections"] == research["unverified_excerpts"] == docs["sections"] == []
    assert research["failed_urls"][0]["status"] == docs["pages"][0]["status"] == "cached_html_source_scope_unavailable"
    assert "오전 9시" not in str((research, docs))
    for inspection in (await service.scrape_url(START), service.read_archive(START)):
        assert inspection["markdown"] == saved["markdown"] and "오전 9시" in inspection["markdown"]
        assert inspection["quote_eligible"] is False
        assert inspection["quote_omission_reason"] == "legacy_html_visibility_unverified"
    hit, = service.search_archive("개장")
    assert hit["excerpt"] is None and hit["quote_eligible"] is False
    assert service.archive.get_stored(START, 3600) == saved and not service.fetcher.calls


@pytest.mark.parametrize("problem", ["missing_time", "conflicting_raw_sha256"])
async def test_an_unprofiled_v6_capture_must_still_identify_the_original(make, problem):
    service = make([])
    saved = seed(service, HIDDEN, extract_html_page(html()[2], START, content_type=MIME))
    del saved["devdocs"]
    if problem == "missing_time":
        del saved["fetched_at"]
    else:
        saved["raw_sha256"] = "f" * 64
    service.archive.save(saved)
    direct = await service.scrape_url(START)
    assert direct["quote_eligible"] is False and direct["markdown"] == saved["markdown"]
    result = await service.research_web(QUERY, urls=[START])
    assert not result["sections"] and not service.fetcher.calls
    assert result["failed_urls"][0]["status"] == "cached_html_source_scope_unavailable"


@pytest.mark.parametrize("head", [refresh("b").replace("0;", "2;"), refresh("b") + refresh("c")])
async def test_delayed_or_ambiguous_navigation_does_not_block_offline_replay(make, head):
    service = make([])
    raw = html(head=head)[2]
    saved = seed(service, raw, extract_html_page(raw, START, content_type=MIME))
    result = await service.research_web(QUERY, urls=[START])
    assert result["pages"][0]["quality"]["cache_source_revalidation"]["same_body_as_archive"]
    assert result["sections"][0]["text"] == saved["markdown"] and not service.fetcher.calls


async def test_a_completed_refresh_retains_its_path_for_narrower_scope_checks(make):
    service = make([])
    raw = html(10)[2]
    page = extract_html_page(raw, FINAL, content_type=MIME)
    outside = "https://museum.example.test/outside"
    page["navigation"] = [{"from": START, "to": outside, "source": "meta_refresh"},
                          {"from": outside, "to": FINAL, "source": "meta_refresh"}]
    seed(service, raw, page, final=FINAL)
    broad = await service.query_docs(QUERY, root_url="https://museum.example.test/", urls=[START])
    assert broad["pages"][0]["final_url"] == FINAL and "오전 10시" in broad["sections"][0]["text"]
    scoped = await service.query_docs(QUERY, root_url=ROOT, urls=[START])
    assert not scoped["sections"] and not service.fetcher.calls


@pytest.mark.parametrize("same_body", [False, True])
async def test_an_archived_review_hold_stays_with_its_exact_body_without_a_registry_entry(make, same_body):
    service = make([])
    raw = html()[2] if same_body else HIDDEN
    page = extract_html_page(html()[2], START, content_type=MIME)
    page["quality"].update(body_usable=False, body_usable_reasons=["reviewed_extraction_hold"])
    page.update(content_scope="reviewed_unusable_extraction", full_text=False)
    saved = seed(service, raw, page)
    result = await service.research_web(QUERY, urls=[START])
    if same_body:
        assert not result["sections"] and not result["unverified_excerpts"]
        assert result["pages"][0]["section_omission_reason"] == "reviewed_extraction_hold"
    else:
        assert "오전 10시" in result["sections"][0]["text"]
    assert service.read_archive(START)["quality"]["reviewed_extraction_hold_present"]
    assert service.archive.get_stored(START, 3600) == saved and not service.fetcher.calls
