"""Different acquisitions of the same final URL, using only synthetic responses."""
from datetime import datetime
from hashlib import sha256
import json

import pytest

from local_crawler.fs_paths import path_for_io
from local_crawler.network import FetchResult
from pdf_factory import make_blank_pdf, make_text_pdf
from test_research_document_links import QUERY, ROOT, notice
from test_research_read_recovery import stock_service as stock_service, targets
from test_universal_research import check_sections, make_service as make_service, rows
from test_visual_source import source


FIRST, SECOND = ROOT + "first", ROOT + "second"
FINAL = ROOT + "download?edition=one"
OTHER = ROOT + "download?edition=two"


@pytest.mark.parametrize("save", [True, False])
async def test_same_final_keeps_each_body_and_unread_attachment(make_service, save):
    routes = {url: notice(f'<a href="{key}.pdf">Schedule for {key}</a>', FINAL)
              for url, key in ((FIRST, "first"), (SECOND, "second"))}
    service = make_service(routes)
    result = await service.research_web(QUERY, urls=list(routes), save_to_archive=save)
    assert [url for url, _ in service.fetcher.calls] == list(routes)
    assert result["limits"]["downloaded_bytes"] == sum(len(r.content) for r in routes.values())
    assert [row["url"] for row in result["pages"]] == list(routes)
    for row in result["pages"]:
        url = row["requested_url"]
        assert row["url"] == url and row["final_url"] == FINAL
        assert row["raw_sha256"] == sha256(routes[url].content).hexdigest()
        assert row["raw_original_stored"] is row["archive_saved"] is save
        link, = row["document_links"]
        assert link["url"] == url + ".pdf" and link["content_read"] is False
        if save:
            stored = service.archive.get_stored(url, 3600)
            assert service.originals.read(stored["original"]) == routes[url].content
            assert service.read_archive(**row["read_archive_hint"])["markdown"] == stored["markdown"]
    if save:
        check_sections(result, service)
    else:
        assert not service.originals.root.exists() and rows(service) == 0


@pytest.mark.parametrize("case", ["accepted", "rejected", "identical"])
async def test_same_final_markdown_alternate_keeps_selected_response(make_service, case):
    html = notice('<a href="files.pdf">Schedule</a>', FINAL).content
    headers = {"link": '<guide.md>; rel="alternate"; type="text/markdown"', "etag": '"html"'}
    alternate = b"# Winter festival\n\n<p>Opening times and admission information follow below.</p>\n"
    if case == "identical":
        html = alternate
    elif case == "rejected":
        alternate = b"Missing heading."
    service = make_service({FIRST: FetchResult(FINAL, html, "text/html", 200, headers),
                            ROOT + "guide.md": FetchResult(FINAL, alternate, "text/markdown", 200, {"etag": '"md"'})})
    result = await service.research_web(QUERY, urls=[FIRST])
    assert [url for url, _ in service.fetcher.calls] == [FIRST, ROOT + "guide.md"]
    row, = result["pages"]
    stored = service.archive.get_stored(FIRST, 3600)
    expected = html if case == "rejected" else alternate
    assert row["raw_sha256"] == sha256(expected).hexdigest()
    assert service.originals.read(stored["original"]) == expected
    assert bool(row.get("document_links")) is (case == "rejected")
    capture, = path_for_io(service.originals.root).glob("*/*.capture-*.json")
    receipt = json.loads(capture.read_text(encoding="utf-8"))
    assert receipt["headers"]["etag"] == stored["devdocs"]["http_etag"]
    assert receipt["mime"] == ("text/html" if case == "rejected" else "text/markdown")


async def test_identical_bytes_keep_their_own_acquisition_headers(make_service):
    raw = notice("", FINAL).content
    routes = {url: FetchResult(FINAL, raw, "text/html", 200, {"etag": tag, "set-cookie": "private-value"})
              for url, tag in ((FIRST, '"one"'), (SECOND, '"two"'))}
    service = make_service(routes)
    result = await service.research_web(QUERY, urls=list(routes))
    files = path_for_io(service.originals.root).glob("*/*.capture-*.json")
    captures = (json.loads(path.read_text(encoding="utf-8")) for path in files)
    receipts = {receipt["url"]: receipt for receipt in captures}
    assert set(receipts) == set(routes)
    assert "private-value" not in json.dumps(result)
    for page in result["pages"]:
        url = page["requested_url"]
        assert receipts[url]["headers"] == {"etag": routes[url].headers["etag"]}
        assert receipts[url]["fetched_at"] == datetime.fromisoformat(page["retrieved_at"]).timestamp()
        assert receipts[url]["final_url"] == FINAL


async def test_distinct_pdf_visual_hints_reopen_each_requested_acquisition(make_service):
    routes = {url: FetchResult(FINAL, make_text_pdf(count), "application/pdf", 200)
              for url, count in ((FIRST, 1), (SECOND, 2))}
    service = make_service(routes)
    result = await service.research_web(QUERY, urls=list(routes))
    assert result["sections"] == result["unverified_excerpts"] == []
    assert [page["url"] for page in result["pages"]] == list(routes)
    for page in result["pages"]:
        url = page["requested_url"]
        args = page["read_pdf_page_hint"]["arguments"]
        assert args["url"] == page["read_document_hint"]["url_or_path"] == url
        assert args["capture_sha256"] == sha256(routes[url].content).hexdigest() == page["raw_sha256"]
        assert args == service.read_archive(**page["read_archive_hint"])["read_pdf_page_hint"]["arguments"]
        view = await service.read_pdf_page(**args, pixels=True)
        assert view.metadata["parent"]["requested_url"] == url
        assert view.metadata["parent"]["captured_at"] == page["retrieved_at"]
    assert [url for url, _ in service.fetcher.calls] == list(routes)


async def test_embedded_image_hints_keep_their_parent_capture(make_service):
    routes = {url: FetchResult(FINAL, source().replace(b"Declared caption", label), "text/html", 200)
              for url, label in ((FIRST, b"First chart"), (SECOND, b"Second chart"))}
    service = make_service(routes)
    result = await service.research_web("Image research", urls=list(routes))
    assert [page["url"] for page in result["pages"]] == list(routes)
    for page in result["pages"]:
        url = page["requested_url"]
        args = page["embedded_images"][0]["read_source_image_hint"]["arguments"]
        view = await service.read_source_image(**args, pixels=True)
        assert view.metadata["parent"] == {"requested_url": url, "final_url": FINAL,
            "captured_at": page["retrieved_at"], "raw_sha256": sha256(routes[url].content).hexdigest()}
    assert [url for url, _ in service.fetcher.calls] == list(routes)


@pytest.mark.parametrize("with_other", [False, True])
async def test_empty_pdf_withholds_final_snippet_and_followup_only_for_observed_urls(make_service, with_other):
    service = make_service({FIRST: FetchResult(FINAL, make_blank_pdf(1), "application/pdf", 200)})

    async def discover(query, **kwargs):
        candidates = [
            {"url": FIRST, "title": QUERY, "snippet": "Unverified date 7192"},
            {"url": FINAL + "&utm_source=search#page=1", "title": "Schedule", "snippet": "Unverified date 7193"},
        ]
        if with_other:
            candidates.append({"url": OTHER, "title": "Separate edition", "snippet": "Other edition metadata"})
        return {"status": "ok", "results": candidates}

    service.discovery.search = discover
    result = await service.research_web(QUERY, max_pages=1)
    assert [url for url, _ in service.fetcher.calls] == [FIRST]
    assert result["failed_urls"] == [{"url": FIRST, "status": "pdf_no_extracted_text", "stage": "read"}]
    assert not result["pages"] and not rows(service)
    assert "Unverified date" not in json.dumps(result)
    candidates = {row["url"]: row for row in result["candidates"]}
    for url in (FIRST, FINAL):
        assert candidates[url]["snippet"] == ""
        assert candidates[url]["snippet_omission_reason"] == "pdf_no_extracted_text"
    assert not candidates[FINAL].get("read_attempted")
    assert candidates[FINAL]["followup_blocked_reason"] == "duplicate_response_url"
    handoff = result["intent_diagnostics"]["caller_handoff"]
    assert handoff["followup_candidates_count"] == result["limits"]["followup_candidates_count"] == int(with_other)
    if with_other:
        other = candidates[OTHER]
        assert other["snippet"] == "Other edition metadata" and "snippet_omission_reason" not in other
        assert f"candidates[{result['candidates'].index(other)}].url" in handoff["action_hint"]
    else:
        assert handoff["next_if_needed"] == "disclose_limits"
        assert not handoff["suggested_next_tools"]


async def test_empty_pdf_recovery_does_not_request_known_destination_again(stock_service):
    redirect = (302, {"location": FINAL}, b"hop")
    scan = make_blank_pdf(1)
    service, wires, _ = stock_service({
        FIRST: redirect, SECOND: redirect, FINAL: (200, {"content-type": "application/pdf"}, scan),
        OTHER: (200, {"content-type": "text/html"}, notice("", OTHER).content),
    })
    service.fetcher.interval = 0
    async with service.fetcher:
        result = await service.research_web(QUERY, urls=[FIRST, SECOND, FINAL, OTHER],
                                            max_pages=2, max_read_attempts=4)
    assert targets(wires) == [FIRST, FINAL, SECOND, OTHER]
    assert [page["url"] for page in result["pages"]] == [OTHER]
    assert result["limits"]["logical_fetch_calls"] == 3
    assert result["limits"]["pages_read"] == 1
    receipts = {row["url"]: row for row in result["read_recovery"]["receipts"]}
    candidates = {row["url"]: row for row in result["candidates"]}
    for url in (SECOND, FINAL):
        assert receipts[url]["status"] == "duplicate_response_url" and receipts[url]["duplicate_of"] == FIRST
        assert candidates[url]["snippet_omission_reason"] == "pdf_no_extracted_text"
    assert "snippet_omission_reason" not in candidates[OTHER]
