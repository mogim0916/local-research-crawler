"""No extracted bodies for scans. All URLs, PDF files and archives are synthetic."""

import base64
from hashlib import sha256
from io import BytesIO
import json
import sys

from fastapi.testclient import TestClient
from fastmcp import Client
from pypdf import PdfWriter
from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject
import pytest

from local_crawler import archive_sync_bundle, pdf_page, server
from local_crawler.config import Settings
from local_crawler.documents import EmptyPDFTextError, PDF_QUOTE_HOLD
from local_crawler.fs_paths import path_for_io
from local_crawler.network import FetchResult
from local_crawler.service import CrawlerService
from pdf_factory import make_blank_pdf, make_text_pdf
from test_pdf_page import AUTH, FINAL, URL, Fetcher, args, center, denied, make_service, pdf


def image_pdf():
    writer = PdfWriter()
    writer.add_metadata({"/Title": "NeverIndexThisMetadata"})
    page = writer.add_blank_page(100, 100)
    image = DecodedStreamObject()
    image.set_data(bytes((23, 204, 97)) * 4)
    for key, value in (("/Type", "/XObject"), ("/Subtype", "/Image"), ("/ColorSpace", "/DeviceRGB"),
                       ("/Width", 2), ("/Height", 2), ("/BitsPerComponent", 8)):
        image[NameObject(key)] = NameObject(value) if isinstance(value, str) else NumberObject(value)
    page["/Resources"][NameObject("/XObject")] = DictionaryObject({NameObject("/Scan"): writer._add_object(image)})
    stream = DecodedStreamObject()
    stream.set_data(b"q 100 0 0 100 0 0 cm /Scan Do Q")
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


def assert_visual_only(result, first=1):
    assert result["status"] == "visual_only" and result["extraction_status"] == "pdf_no_extracted_text"
    assert result["quality"]["body_usable"] is result["full_text"] is result["ocr_performed"] is False
    assert result["quote_eligible"] is result["source_text_verified"] is result["visual_content_verified"] is False
    assert result["quote_omission_reason"] == PDF_QUOTE_HOLD
    assert not {"title", "markdown", "authors", "content_sha256", "read_archive_hint", "page_index"} & result.keys()
    assert "NeverIndexThisMetadata" not in json.dumps(result)
    assert args(result)["page_number"] == first
    return args(result)


async def test_one_image_mcp_exact_download_offline_review_and_no_text_cache(tmp_path):
    service = make_service(tmp_path)
    raw = service.fetcher.raw = image_pdf()
    async with Client(server.build_mcp(service)) as client:
        request = {"url_or_path": URL, "allow_visual_only": True}
        tool = next(tool for tool in await client.list_tools() if tool.name == "parse_document")
        assert tool.inputSchema["properties"]["allow_visual_only"]["default"] is False
        for invalid in ("true", 1):
            assert (await client.call_tool("parse_document", request | {"allow_visual_only": invalid},
                                           raise_on_error=False)).is_error
        result = (await client.call_tool("parse_document", request)).structured_content
        arguments = assert_visual_only(result)
        assert arguments["capture_sha256"] == sha256(raw).hexdigest()
        assert service.originals.read(result["original"]) == raw
        reply = await client.call_tool("read_pdf_page", arguments)
        assert center(base64.b64decode(reply.content[1].data))[2] == bytes((23, 204, 97))
        assert reply.structured_content["quote_eligible"] is False
        assert reply.structured_content["parent"]["final_url"] == FINAL
        assert service.fetcher.calls == [URL]
        assert service.archive.get(URL, 10**12) is service.archive.get_stored(URL, 10**12) is None
        assert not service.search_archive("NeverIndexThisMetadata")
        with pytest.raises(ValueError, match="보관함"):
            service.read_archive(URL)
        for normal_read in (service.parse_document, service.scrape_url):
            with pytest.raises(EmptyPDFTextError):
                await normal_read(URL)
        assert service.fetcher.calls == [URL] * 3


async def test_scan_capture_survives_verified_backup_without_fts_or_body(tmp_path):
    service = make_service(tmp_path)
    service.fetcher.raw = make_blank_pdf(3)
    try:
        result = await service.parse_document(URL, pages="2-5", allow_visual_only=True)
        arguments = assert_visual_only(result, 2)
        assert result["page_window"] == "2-3" and result["page_count"] == 3
        assert any("clipped" in warning for warning in result["warnings"])
    finally:
        await service.aclose()
    secret = "A" * 43
    scratch, output, destination = tmp_path / "scratch", tmp_path / "out", tmp_path / "restored"
    scratch.mkdir()
    output.mkdir()
    bundle = archive_sync_bundle.build_library(service.archive.path, output, secret,
                                                scratch_root=scratch, min_free_bytes=0)
    report = bundle["manifest"]["database"]
    assert report["archive_pages"]["count"] == report["archive_fts"]["count"] == 0
    assert report["archive_pdf_visual"]["count"] == 1
    assert len(bundle["manifest"]["originals"]["existing_referenced"]) == 1
    archive_sync_bundle.restore_library(bundle["snapshot"]["path"], secret, destination,
                                         {item["object_id"]: item["path"] for item in bundle["packs"]},
                                         scratch_root=scratch, min_free_bytes=0)
    settings = Settings(db_path=destination / "archive.db", document_root=tmp_path / "inbox")
    restored = CrawlerService(settings, fetcher=Fetcher())
    restored.fetcher.raw = None
    try:
        assert (await restored.read_pdf_page(**arguments, pixels=True))._png
        assert not restored.fetcher.calls
    finally:
        await restored.aclose()


async def test_scan_replacement_hash_and_acquisition_guards_and_text_priority(tmp_path):
    service = make_service(tmp_path)
    service.fetcher.raw = image_pdf()
    try:
        old = args(await service.parse_document(URL, allow_visual_only=True))
        current = args(await service.parse_document(URL, allow_visual_only=True))
        assert current["acquisition_sha256"] != old["acquisition_sha256"]
        denied(await service.read_pdf_page(**old), "acquisition_sha256_mismatch")
        denied(await service.read_pdf_page(**(current | {"url": FINAL})), "capture_not_found")
        denied(await service.read_pdf_page(**(current | {"page_number": 2})), "page_out_of_range")
        denied(await service.read_pdf_page(**(current | {"capture_sha256": "a" * 64})), "capture_sha256_mismatch")
        path = path_for_io(service.originals._path(current["capture_sha256"], "pdf"))
        sidecar = path.with_name(path.name + ".capture-" + current["acquisition_sha256"] + ".json")
        sidecar.write_bytes(b"{}")
        denied(await service.read_pdf_page(**current), "unverified_capture")
        path.write_bytes(b"x" + service.fetcher.raw[1:])
        denied(await service.read_pdf_page(**current), "capture_integrity_failed")
        service.fetcher.raw = make_text_pdf(1)
        normal = await service.parse_document(URL)
        assert "Synthetic page" in normal["markdown"] and service.archive.get_visual_pdf(URL) is None
        denied(await service.read_pdf_page(**current), "capture_sha256_mismatch")
    finally:
        await service.aclose()


async def test_render_byte_cap_and_retention_change_block_visual_access(tmp_path, monkeypatch):
    service = make_service(tmp_path)
    raw = service.fetcher.raw = image_pdf()
    try:
        with monkeypatch.context() as patch:
            patch.setattr(pdf_page, "MAX_INPUT_BYTES", len(raw) - 1)
            with pytest.raises(ValueError, match="pdf_input_byte_limit"):
                await service.parse_document(URL, allow_visual_only=True)
            assert not service.originals.root.exists()
        recorded = await service.parse_document(URL, allow_visual_only=True)
    finally:
        await service.aclose()
    disabled = make_service(tmp_path, keep_originals="off")
    try:
        denied(await disabled.read_pdf_page(**args(recorded), pixels=True), "raw_unavailable")
        assert not disabled.fetcher.calls
        assert service.originals.read(recorded["original"]) == raw
    finally:
        await disabled.aclose()


@pytest.mark.parametrize("window", ["1", None])
async def test_missing_or_already_indexed_blank_window_preserves_mixed_document(tmp_path, window):
    service = make_service(tmp_path)
    service.fetcher.raw = make_text_pdf(2, lambda n: "Keep exact text" if n == 1 else "")
    try:
        original = await service.parse_document(URL, pages=window, allow_visual_only=True)
        assert "Keep exact text" in original["markdown"]
        before = service.archive.get_stored(URL, 10**12)
        service.fetcher.raw = None
        result = await service.parse_document(URL, pages="2", allow_visual_only=True)
        assert assert_visual_only(result, 2) == args(original) | {"page_number": 2}
        assert result["cached"] and service.archive.get_stored(URL, 10**12) == before
        assert service.fetcher.calls == [URL]
    finally:
        await service.aclose()


async def test_existing_expired_text_is_never_replaced_by_scan(tmp_path):
    service = make_service(tmp_path)
    try:
        original = await service.parse_document(URL)
        page = service.archive.get_stored(URL, 10**12)
        service.archive.save(page, fetched_at=1)
        service.fetcher.raw = image_pdf()
        with pytest.raises(ValueError, match="existing_archive_extraction"):
            await service.parse_document(URL, allow_visual_only=True)
        assert service.archive.get_stored(URL, 10**12) == page
        assert args(service.read_archive(URL)) == args(original)
        assert service.originals.stats()["count"] == 1
    finally:
        await service.aclose()


async def test_opt_in_rejects_local_disabled_invalid_and_unsafe_captures(tmp_path):
    off = make_service(tmp_path, keep_originals="off")
    try:
        with pytest.raises(ValueError, match="retention"):
            await off.parse_document(URL, allow_visual_only=True)
        assert off.fetcher.calls == []
    finally:
        await off.aclose()
    service = make_service(tmp_path)
    try:
        for url in ("scan.pdf", "file:///inbox/scan.pdf", "http://127.0.0.1/scan.pdf"):
            with pytest.raises(ValueError):
                await service.parse_document(url, allow_visual_only=True)
        assert not service.fetcher.calls
        for raw, pages in ((pdf(password="locked"), None), (b"%PDF-invalid", None),
                           (image_pdf(), "2"), (make_blank_pdf(2), "1-301")):
            service.fetcher.raw = raw
            with pytest.raises(ValueError):
                await service.parse_document(URL, pages=pages, allow_visual_only=True)
        for final, mime, code, headers in (
                ("http://127.0.0.1/", "application/pdf", 200, {}), (FINAL, "text/html", 200, {}),
                (FINAL, "application/pdf", 403, {}), (FINAL, "application/pdf", 200, {"content-type": "text/html"})):
            async def fetch(*_args, **_kwargs):
                return FetchResult(final, image_pdf(), mime, code, headers)
            service.fetcher.fetch = fetch
            with pytest.raises(ValueError):
                await service.parse_document(URL, allow_visual_only=True)
        assert not service.originals.root.exists() and service.archive.get_visual_pdf(URL) is None
    finally:
        await service.aclose()


def test_opt_in_rest_and_cli_are_explicit_and_strict(tmp_path, monkeypatch, capsys):
    service = make_service(tmp_path)
    service.fetcher.raw = make_blank_pdf(1)
    with TestClient(server.create_http_app(service.settings, service)) as client:
        path = "/api/document"
        body = {"url_or_path": URL, "allow_visual_only": True}
        assert client.post(path, json=body).status_code == 401
        assert client.post(path, json=body | {"allow_visual_only": "true"}, headers=AUTH).status_code == 422
        assert_visual_only(client.post(path, json=body, headers=AUTH).json())
    cli = make_service(tmp_path)
    cli.fetcher.raw = image_pdf()
    monkeypatch.setattr(Settings, "from_env", lambda: cli.settings)
    monkeypatch.setattr(server, "CrawlerService", lambda _: cli)
    monkeypatch.setattr(sys, "argv", ["local-crawler", "parse", URL, "--allow-visual-only"])
    server.main()
    assert_visual_only(json.loads(capsys.readouterr().out))
