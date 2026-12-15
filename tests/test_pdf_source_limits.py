from copy import deepcopy
from hashlib import sha256
from io import BytesIO
import json

from fastmcp import Client
import httpx
from pypdf import PdfReader, PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject
import pytest

from local_crawler import server, universal_research as research
from local_crawler.config import Settings
from local_crawler.documents import (
    PDF_QUOTE_HOLD,
    document_index,
    parse_document_bytes,
    pdf_section_source_limits,
)
from local_crawler.network import FetchResult, SafeFetcher
from local_crawler.service import CrawlerService
from pdf_factory import make_blank_pdf, make_text_pdf
from test_research_discovery_outcomes import attempt, reply
from test_universal_research import Fetcher, rows


URL = "https://public.example.test/guidance.pdf"
QUERY = "habitat recovery"


def sample_pdf(*, title=None):
    writer = PdfWriter(clone_from=PdfReader(BytesIO(make_text_pdf(
        4, lambda n: "Habitat recovery does not increase by 12.5%." if n == 4 else "",
    ))))
    cover = writer.pages[0]
    image = DecodedStreamObject()
    image.set_data(b"\x00\x20\x40")
    image.update({NameObject(key): NameObject(value) for key, value in (
        ("/Type", "/XObject"), ("/Subtype", "/Image"), ("/ColorSpace", "/DeviceRGB"),
    )})
    image.update({NameObject(key): NumberObject(value) for key, value in (
        ("/Width", 1), ("/Height", 1), ("/BitsPerComponent", 8),
    )})
    cover[NameObject("/Resources")] = DictionaryObject({
        NameObject("/XObject"): DictionaryObject({NameObject("/Cover"): writer._add_object(image)}),
    })
    stream = DecodedStreamObject()
    stream.set_data(b"q 72 0 0 72 72 640 cm /Cover Do Q")
    cover[NameObject("/Contents")] = stream
    table = DecodedStreamObject()
    table.set_data(b"BT /F1 12 Tf 72 720 Td (Habitat recovery by region) Tj "
                   b"0 -24 Td (North) Tj 130 0 Td (19.7) Tj -130 -24 Td (South) Tj 130 0 Td (28.4) Tj ET")
    writer.pages[1][NameObject("/Contents")] = table
    if title is not None:
        writer.add_metadata({"/Title": title})
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


@pytest.mark.parametrize("title, headers, provenance", [
    (None, {}, None),
    (None, {"content-disposition": "attachment; filename=filename-title.pdf"}, "content_disposition_filename_hint"),
    ("Embedded title", {"content-disposition": "attachment; filename=filename-title.pdf"}, "PDF metadata /Title"),
])
async def test_pdf_quote_hold_survives_mcp_and_leaves_archive_source_unchanged(tmp_path, title, headers, provenance):
    raw = sample_pdf(title=title)
    expected = parse_document_bytes(raw, ".pdf")
    capture = FetchResult(URL, raw, "application/pdf", 200, headers, len(raw), len(raw))
    settings = Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox")
    service = CrawlerService(settings, fetcher=Fetcher({URL: capture}), allow_local_files=False)
    try:
        async with Client(server.build_mcp(service)) as client:
            result = await client.call_tool("research_web", {"query": QUERY, "urls": [URL]})
        data = result.structured_content
        assert not data["sections"] and not data["unverified_excerpts"]
        assert data["status"] == "no_relevant_sections"
        assert data["limits"]["candidate_reads"] == data["limits"]["logical_fetch_calls"] == 1
        assert data["limits"]["pages_read"] == data["limits"]["pdf_extractions_withheld"] == 1
        assert data["limits"]["pages_accepted"] == 0
        stored = service.archive.get(URL, 3600)
        assert stored["markdown"].encode("utf-8") == expected["markdown"].encode("utf-8")
        assert "source_limits" not in stored
        assert service.originals.read(stored["original"]) == raw
        assert "North" in stored["markdown"] and "19.7" in stored["markdown"]
        assert "South" in stored["markdown"] and "28.4" in stored["markdown"]
        page = data["pages"][0]
        assert page["evidence_kind"] == "pdf_extracted_unverified"
        assert page["raw_sha256"] == sha256(raw).hexdigest()
        assert page["content_sha256"] == sha256(stored["markdown"].encode("utf-8")).hexdigest()
        assert page["read_document_hint"] == {"url_or_path": URL}
        assert page["read_archive_hint"] == {
            "url": URL, "offset": 0, "expected_content_sha256": page["content_sha256"],
        }
        reopened = service.read_archive(**page["read_archive_hint"])
        assert reopened["quote_eligible"] is False and reopened["markdown"] == expected["markdown"]
        assert page["section_omission_reason"] == PDF_QUOTE_HOLD
        limits = page["source_limits"]
        assert limits["representation"] == "document-extracted"
        assert limits["coverage"] == {"status": "complete", "basis": "parsed_pdf_pages",
                                      "extracted": 4, "total": 4, "unobserved_pages": 0}
        assert limits["parsed_page_bounds"] == [1, 4]
        assert limits["pages_without_text_layer"] == [1, 3]
        assert limits["pages_without_text_layer_basis"] == "empty_extracted_text"
        assert "tables_not_reconstructed" in limits["layout_limits"]
        assert limits["title_provenance"] == provenance
        assert limits["title_visually_verified"] is False
        assert limits["visual_content_verified"] is limits["quote_eligible"] is False
        assert limits["raster_presence"] == "unverified"

        again = await service.research_web(QUERY, urls=[URL])
        assert again["pages"][0]["cached"]
        assert again["pages"][0]["source_limits"] == limits
        assert again["sections"] == again["unverified_excerpts"] == []

        from_docs = await service.query_docs(QUERY, root_url="https://public.example.test/", urls=[URL])
        assert from_docs["sections"] == []
        assert from_docs["pages"][0]["source_limits"] == limits
        matches = service.search_archive(QUERY)
        assert matches[0]["url"] == URL and matches[0]["excerpt"] is None
        assert matches[0]["excerpt_omission_reason"] == PDF_QUOTE_HOLD
        direct = service.read_archive(URL, pages="2")
        assert direct["quote_eligible"] is False and "19.7" in direct["markdown"]
        await service.parse_document(URL)
        crawl = await service.crawl_docs(URL, max_depth=0)
        assert crawl["results"][0]["excerpt"] is None
        assert crawl["results"][0]["excerpt_omission_reason"] == PDF_QUOTE_HOLD
        assert len(service.fetcher.calls) == 1
    finally:
        await service.aclose()


def test_exact_half_open_pdf_page_overlap_does_not_include_empty_pages():
    page = parse_document_bytes(sample_pdf(), ".pdf")
    before = deepcopy(page)
    index = document_index(page)
    left, right = index["2"][1] - 2, index["4"][0] + 3
    limits = pdf_section_source_limits(page, [left, right], page["markdown"][left:right])
    assert limits["pdf_pages"] == [2, 4]
    assert limits["pdf_pages_status"] == "verified_offsets"
    assert limits["pdf_pages_overlapping"] == [2, 4]
    assert limits["full_text"] is None
    only_separator = [index["2"][1], index["4"][0]]
    limits = pdf_section_source_limits(page, only_separator, "\n\n")
    assert limits["pdf_pages"] is None
    assert limits["pdf_pages_status"] == "no_text_page_overlap"
    assert limits["pdf_pages_overlapping"] == []
    assert page == before


def test_pdf_window_distinguishes_empty_parsed_page_and_unobserved_pages():
    raw = make_text_pdf(305, lambda number: "" if number == 302 else f"Window text {number}")
    page = parse_document_bytes(raw, ".pdf", pages="301-303")
    index = document_index(page)
    left, right = index["301"][0], index["303"][1]
    limits = pdf_section_source_limits(page, [left, right], page["markdown"][left:right])
    assert limits["coverage"] == {"status": "partial", "basis": "parsed_pdf_pages", "extracted": 3,
                                  "total": 305, "unobserved_pages": 302}
    assert limits["full_text"] is False
    assert limits["pdf_pages"] == [301, 303]
    assert limits["pdf_pages_overlapping"] == [301, 303]
    assert limits["pages_without_text_layer"] == [302]
    assert limits["title_provenance"] is None
    left, right = index["302"]
    limits = pdf_section_source_limits(page, [left, right], page["markdown"][left:right])
    assert limits["pdf_pages_status"] == "no_text_page_overlap"
    limits = pdf_section_source_limits(page, [0, index["301"][0]], page["markdown"][:index["301"][0]])
    assert limits["pdf_pages_status"] == "no_text_page_overlap"


@pytest.mark.parametrize("span, text", [
    ([-1, 1], ""), ([0, 1_000_000], ""), ([4, 4], ""), ([True, 2], "#"), ([0, 1], "tampered quote"),
])
def test_invalid_pdf_excerpt_offsets_have_unknown_page_provenance(span, text):
    page = parse_document_bytes(sample_pdf(), ".pdf")
    limits = pdf_section_source_limits(page, span, text)
    assert limits["pdf_pages"] is None
    assert limits["pdf_pages_status"] == "unknown"
    assert limits["pdf_pages_overlapping"] is None
    assert limits["pages_without_text_layer"] == [1, 3]


def test_inconsistent_index_provenance_fails_closed_even_with_matching_body_quote():
    page = parse_document_bytes(sample_pdf(), ".pdf", pages="2-4")
    page["page_index"]["2"][0] += 1
    limits = pdf_section_source_limits(page, [0, 1], page["markdown"][0])
    assert limits["pdf_pages"] is None
    assert limits["pdf_pages_status"] == "unknown"
    assert limits["coverage"]["status"] == "unknown"
    assert limits["pages_without_text_layer"] is None


def test_long_pdf_page_lists_have_exact_bounds_and_explicit_omission_counts():
    page = parse_document_bytes(make_text_pdf(80, lambda n: "Words" if n % 2 else ""), ".pdf")
    markdown = page["markdown"]
    limits = pdf_section_source_limits(page, [0, len(markdown)], markdown)
    assert limits["pdf_pages"] == [1, 79]
    assert limits["pdf_pages_overlapping"] == list(range(1, 32, 2))
    assert limits["pdf_pages_overlapping_omitted_count"] == 24
    assert limits["pages_without_text_layer"] == list(range(2, 33, 2))
    assert limits["pages_without_text_layer_omitted_count"] == 24


async def test_capped_research_response_retains_pdf_hold_and_attempts(tmp_path):
    raw = sample_pdf()
    capture = FetchResult(URL, raw, "application/pdf", 200, {}, len(raw), len(raw))
    settings = Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox")
    service = CrawlerService(settings, fetcher=Fetcher({URL: capture}), allow_local_files=False)

    async def discover(query, **kwargs):
        first = attempt("ddgs", query, "network_error")
        first["provider_metadata"] = {"optional_detail": "가" * research.RESPONSE_BYTES}
        second = attempt("openai_web_search", query, "ok")
        return reply("ok", "complete", [first, second],
                     results=[{"url": URL, "title": "Habitat recovery", "snippet": "North 19.7; South 28.4"}],
                     fallback=True)

    try:
        service.discovery.search = discover
        result = await service.research_web(QUERY, save_to_archive=False)
        assert research._size(result) <= 48 * 1024
        assert result["truncated"] and "response_byte_limit" in result["warnings"]
        assert result["discovery"]["attempt_details_omitted_count"] == 1
        assert [row["outcome"] for row in result["discovery"]["attempts"]] == ["network_error", "ok"]
        assert result["sections"] == result["unverified_excerpts"] == []
        page = result["pages"][0]
        assert page["source_limits"]["parsed_page_bounds"] == [1, 4]
        assert page["raw_sha256"] == sha256(raw).hexdigest()
        assert not page["archive_saved"] and not page["raw_original_stored"]
        assert result["limits"]["logical_fetch_calls"] == 1
        assert rows(service) == 0
    finally:
        await service.aclose()


def rendered_negation_pdf():
    writer = PdfWriter(clone_from=PdfReader(BytesIO(make_text_pdf(3))))
    stream = DecodedStreamObject()
    # The negation is drawn on the first baseline, after the second line in stream order.
    stream.set_data(
        b"BT /F1 12 Tf 1 0 0 1 72 720 Tm (An origin server) Tj "
        b"1 0 0 1 252 720 Tm (perform the requested method.) Tj "
        b"1 0 0 1 72 690 Tm (The precondition failed with 412.) Tj "
        b"1 0 0 1 180 720 Tm (MUST NOT) Tj ET"
    )
    writer.pages[1][NameObject("/Contents")] = stream
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def fetched(url, raw, mime):
    return FetchResult(url, raw, mime, 200, {}, len(raw), len(raw))


async def test_late_drawn_negation_is_withheld_from_mixed_result_and_cached_window(tmp_path):
    raw = rendered_negation_pdf()
    html_url = "https://public.example.test/guidance.html"
    sentence = "An origin server MUST NOT perform the requested method."
    html = f"<html><head><title>Origin server method</title></head><body><article><h1>Origin server</h1><p>{sentence} The precondition failed with 412.</p></article></body></html>".encode("utf-8")
    fetcher = Fetcher({URL: fetched(URL, raw, "application/pdf"), html_url: fetched(html_url, html, "text/html")})
    settings = Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox")
    service = CrawlerService(settings, fetcher=fetcher, allow_local_files=False)
    try:
        direct = await service.parse_document(URL, pages="2")
        assert direct["quote_eligible"] is False
        assert direct["pages_returned"] == [2]
        assert direct["markdown"].index("perform") < direct["markdown"].index("MUST NOT")
        assert "The precondition failed with 412." in direct["markdown"]
        result = await service.research_web("origin server requested method", urls=[URL, html_url])
        pdf, web = result["pages"]
        assert result["status"] == "partial"
        assert pdf["cached"] and pdf["archive_saved"]
        assert pdf["source_limits"]["parsed_page_bounds"] == [2, 2]
        assert pdf["source_limits"]["coverage"]["status"] == "partial"
        assert pdf["source_limits"]["baseline_visit_diagnostic"]["pages_with_return_observed"] == [2]
        assert pdf["read_document_hint"] == {"url_or_path": URL, "pages": "2"}
        assert result["unverified_excerpts"] == []
        assert result["limits"]["candidate_reads"] == 2
        assert result["limits"]["logical_fetch_calls"] == 1
        assert web["evidence_kind"] == "source_passages"
        quote, = result["sections"]
        assert quote["url"] == html_url and quote["raw_sha256"] == sha256(html).hexdigest()
        assert "source_limits" not in quote
        assert sentence in quote["text"]
        saved = service.archive.get(html_url, 3600)
        assert saved["markdown"][slice(*quote["char_range"])] == quote["text"]
        assert quote["content_sha256"] == sha256(saved["markdown"].encode("utf-8")).hexdigest()
        assert service.originals.read(service.archive.get(URL, 3600)["original"]) == raw
    finally:
        await service.aclose()


@pytest.mark.parametrize("is_image", [False, True], ids=["blank", "image_only"])
async def test_no_extracted_pdf_text_is_a_read_failure(tmp_path, is_image):
    raw = make_blank_pdf(1)
    if is_image:
        writer = PdfWriter()
        writer.add_page(PdfReader(BytesIO(sample_pdf())).pages[0])
        output = BytesIO()
        writer.write(output)
        raw = output.getvalue()
    settings = Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox")
    service = CrawlerService(settings, fetcher=Fetcher({URL: fetched(URL, raw, "application/pdf")}))
    try:
        result = await service.research_web(QUERY, urls=[URL])
        assert result["status"] == "fetch_failed"
        assert result["failed_urls"] == [{"url": URL, "status": "pdf_no_extracted_text", "stage": "read"}]
        assert result["pages"] == result["sections"] == result["unverified_excerpts"] == []
        assert result["limits"]["candidate_reads"] == result["limits"]["logical_fetch_calls"] == 1
        assert rows(service) == 0
    finally:
        await service.aclose()


@pytest.mark.parametrize("text, query", [
    ("Habitat recovery is assessed through observation.", "habitat recovery"),
    ("Habitat recovery is assessed through observation.", "habitat recovery governance"),
    ("Admissions | North 19.7 | South 28.4", "admissions north"),
])
async def test_no_diagnostic_signal_or_weak_alignment_does_not_qualify_a_pdf(tmp_path, text, query):
    raw = make_text_pdf(1, lambda _: text)
    settings = Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox")
    service = CrawlerService(settings, fetcher=Fetcher({URL: fetched(URL, raw, "application/pdf")}))
    try:
        result = await service.research_web(query, urls=[URL], save_to_archive=False)
        assert result["sections"] == result["unverified_excerpts"] == []
        page = result["pages"][0]
        assert page["source_limits"]["baseline_visit_diagnostic"]["pages_with_return_observed"] == []
        assert page["source_limits"]["visual_content_verified"] is page["source_limits"]["quote_eligible"] is False
        assert text not in json.dumps(result)
        assert not page["archive_saved"] and rows(service) == 0
    finally:
        await service.aclose()


async def test_pdf_provider_snippet_is_withheld_after_successful_identification(tmp_path, monkeypatch):
    raw = rendered_negation_pdf()
    settings = Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox")
    service = CrawlerService(settings, fetcher=Fetcher({URL: fetched(URL, raw, "application/pdf")}))
    unsafe = "An origin server perform the requested method."

    async def discover(query, **kwargs):
        return reply("ok", "complete", [attempt("ddgs", query, "ok")], results=[
            {"url": URL, "title": "Requested method guidance", "snippet": unsafe},
        ])

    async def forbidden(*args, **kwargs):
        raise AssertionError("The held PDF body reached document reranking")

    monkeypatch.setattr(service.discovery, "search", discover)
    monkeypatch.setattr(service.decision_reranker, "enabled", True)
    monkeypatch.setattr(service.decision_reranker, "evaluate_documents", forbidden)
    try:
        result = await service.research_web("origin server method", save_to_archive=False)
        candidate, = result["candidates"]
        assert candidate["title"] == "Requested method guidance"
        assert candidate["fetched"] and candidate["metadata_only"]
        assert candidate["snippet"] == "" and candidate["snippet_omission_reason"] == PDF_QUOTE_HOLD
        assert unsafe not in json.dumps(result)
        assert result["sections"] == result["unverified_excerpts"] == []
    finally:
        await service.aclose()


@pytest.mark.parametrize("cached, alignment_timeout, cap", [
    pytest.param(False, False, False, id="redirect"),
    pytest.param(False, True, False, id="alignment-timeout"),
    pytest.param(True, False, False, id="archive-window"),
    pytest.param(True, True, True, id="cached-timeout-cap"),
])
async def test_confirmed_pdf_alias_snippets_are_withheld(tmp_path, monkeypatch, cached, alignment_timeout, cap):
    origin = "https://public.example.test"
    requested = origin + "/link"
    final = origin + "/download?edition=one"
    unread = origin + "/download?edition=two"
    query = "Asterquill habitat recovery"
    body = "Asterquill habitat recovery does not exceed 12.5 percent. Source-only marker: cerulean-quince."
    raw = make_text_pdf(3, lambda _: body)
    wire = []

    def respond(request):
        wire.append(request.url.raw_path.decode())
        if request.url.path == "/robots.txt":
            return httpx.Response(200, text="User-agent: *\nAllow: /")
        if request.url.path == "/link":
            return httpx.Response(302, headers={"location": "/download?edition=one"})
        assert request.url.raw_path == b"/download?edition=one"
        return httpx.Response(200, content=raw, headers={"content-type": "application/pdf"})

    async def resolve(host, port):
        return ["93.184.216.34"]

    async def discover(query, **kwargs):
        attempts = [attempt("ddgs", query, "ok")]
        if cap:
            attempts[0] = attempt("ddgs", query, "network_error")
            attempts[0]["provider_metadata"] = {"extra": "\uac00" * 48000}
            attempts.append(attempt("searxng", query, "ok"))
        return reply("ok", "complete", attempts, fallback=cap, results=[
            {"url": requested, "title": query, "snippet": body},
            {"url": "HTTPS://PUBLIC.EXAMPLE.TEST:443/download?edition=one&utm_source=search#page=2",
             "title": "Conservation archive", "snippet": "Source-only marker: cerulean-quince."},
            {"url": unread, "title": "Separate edition", "snippet": "An unread candidate retains its metadata."},
        ])

    def fail_alignment(page, plan):
        assert page["engine"] == "pypdf"
        raise TimeoutError

    settings = Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox",
                        keep_originals="off", decisions_api="off", ddgs_search="off")
    service = CrawlerService(settings, fetcher=SafeFetcher(
        interval=0, resolver=resolve, transport=httpx.MockTransport(respond),
    ))
    monkeypatch.setattr(service.discovery, "search", discover)
    try:
        saved = None
        if cached:
            direct = await service.parse_document(requested, pages="2")
            assert direct["pages_returned"] == [2]
            assert direct["original"]["sha256"] == sha256(raw).hexdigest()
            saved = service.archive.get(requested, 3600)
            wire.clear()
        if alignment_timeout:
            monkeypatch.setattr(research, "evaluate_document_alignment", fail_alignment)
        result = await service.research_web(query, max_pages=1, save_to_archive=cached)
        assert wire == ([] if cached else ["/robots.txt", "/link", "/download?edition=one"])
        assert result["sections"] == result["unverified_excerpts"] == []
        assert "cerulean-quince" not in json.dumps(result)
        assert result["warnings"].count(PDF_QUOTE_HOLD) == 1
        assert result["intent_diagnostics"]["caller_handoff"]["reasons"].count(PDF_QUOTE_HOLD) == 1
        assert result["limits"]["pdf_extractions_withheld"] == result["limits"]["candidate_reads"] == 1
        assert result["limits"]["pages_read"] == 1
        assert result["limits"]["logical_fetch_calls"] == (0 if cached else 1)
        assert research._size(result) <= 49152
        assert len(result["discovery"]["attempts"]) == (2 if cap else 1)
        if cap:
            assert result["discovery"]["attempt_details_omitted_count"] == 1
            assert "response_byte_limit" in result["warnings"]
            # The existing byte cap drops low-priority rows first, but keeps totals.
            assert result["candidates"] == result["failed_urls"] == []
        else:
            candidates = {row["url"]: row for row in result["candidates"]}
            assert set(candidates) == {requested, final, unread}
            for url in (requested, final):
                candidate = candidates[url]
                assert candidate["snippet"] == "" and candidate["snippet_omission_reason"] == PDF_QUOTE_HOLD
                assert candidate["fetched"] is (url == requested)
                assert candidate.get("read_attempted", False) is (url == requested)
            assert candidates[final]["title"] == "Conservation archive"
            assert candidates[final]["selection_reason"] == "not_read_page_limit"
            assert candidates[unread]["snippet"] == "An unread candidate retains its metadata."
            assert "snippet_omission_reason" not in candidates[unread]
        if alignment_timeout:
            assert result["status"] == "partial" and result["pages"] == []
            assert result["limits"]["failed_urls_total"] == 1
            assert "total_timeout" in result["limits"]["limits_reached"]
            if not cap:
                assert result["failed_urls"] == [{"url": requested, "status": "total_timeout", "stage": "alignment"}]
        else:
            page, = result["pages"]
            assert not page["source_limits"]["quote_eligible"]
            assert page["raw_sha256"] == sha256(raw).hexdigest()
            assert page["final_url"] == final
            assert page["read_document_hint"] == {"url_or_path": requested, **({"pages": "2"} if cached else {})}
            if cached:
                assert page["content_sha256"] == sha256(saved["markdown"].encode()).hexdigest()
        assert service.archive.get(requested, 3600) == saved
    finally:
        await service.aclose()
