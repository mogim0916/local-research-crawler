"""Synthetic, offline PDF comparison. A rendered page still carries the quote hold."""

import asyncio
import base64
from datetime import UTC, datetime, timedelta
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import json
import os
import random
import struct
import sys
import zlib

from fastapi.testclient import TestClient
from fastmcp import Client
from pypdf import PdfReader, PdfWriter
from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject
import pytest

from local_crawler import _pdf_page_worker as worker, pdf_page, server
from local_crawler.config import Settings
from local_crawler.documents import MAX_DOCUMENT_PAGES, MAX_INPUT_BYTES, PDF_QUOTE_HOLD
from local_crawler.fs_paths import path_for_io
from local_crawler.network import FetchResult
from local_crawler.service import CrawlerService
from local_crawler.errors import VisualUnavailable
from local_crawler.visual_source import MAX_IMAGE_WIRE_BYTES, PNG_SIGNATURE
from pdf_factory import make_text_pdf

ROOT = "https://public.example.test/"
URL = ROOT + "book"
FINAL = ROOT + "version.pdf"
TOKEN = "local-pdf-page-tests-only-synthetic-token"
AUTH = {"Authorization": f"Bearer {TOKEN}"}


def pdf(*, password=None, forms=False, huge=False, photo=False):
    writer = PdfWriter(clone_from=PdfReader(BytesIO(make_text_pdf(2))))
    for index, page in enumerate(writer.pages):
        stream = DecodedStreamObject()
        fill = b"0 0 1" if index else b"1 0 0"
        stream.set_data(page.get_contents().get_data() + b"\n" + fill + b" rg 100 100 400 500 re f")
        page[NameObject("/Contents")] = writer._add_object(stream)
    writer.pages[1].rotate(90)
    if forms:
        writer.root_object[NameObject("/AcroForm")] = DictionaryObject({NameObject("/Fields"): ArrayObject()})
    if huge:
        writer.pages[0].mediabox.upper_right = (50_000, 50_000)
    if photo:
        image = DecodedStreamObject()
        image.set_data(random.Random(2026).randbytes(512 * 512 * 3))
        for key, value in (("/Type", "/XObject"), ("/Subtype", "/Image"), ("/ColorSpace", "/DeviceRGB"),
                           ("/Width", 512), ("/Height", 512), ("/BitsPerComponent", 8)):
            image[NameObject(key)] = NameObject(value) if isinstance(value, str) else NumberObject(value)
        page = writer.pages[0]
        page["/Resources"][NameObject("/XObject")] = DictionaryObject({NameObject("/Photo"): writer._add_object(image)})
        picture = DecodedStreamObject()
        picture.set_data(b"q 600 0 0 600 0 0 cm /Photo Do Q")
        page[NameObject("/Contents")] = writer._add_object(picture)
    if password is not None:
        writer.encrypt(password)
    output = BytesIO()
    writer.write(output)
    return output.getvalue()


class Fetcher:
    def __init__(self):
        self.calls = []
        self.raw = pdf()

    async def fetch(self, url, **_kwargs):
        assert self.raw and url == URL, "offline visual reads must never request a new copy"
        self.calls.append(url)
        return FetchResult(FINAL, self.raw, "application/pdf", 200, {"content-type": "application/pdf"})

    async def aclose(self):
        pass


def make_service(tmp_path, **options):
    return CrawlerService(Settings(db_path=tmp_path / "test.db", document_root=tmp_path / "synthetic",
                                   bearer_token=TOKEN, **options), fetcher=Fetcher())


def args(result):
    hint = result["read_pdf_page_hint"]
    assert hint["tool"] == "read_pdf_page" and result["visual_status"] == "visual_unread"
    return hint["arguments"]


def center(png):
    # Read this encoder's lossless RGB scanlines directly, without Pillow.
    assert png.startswith(PNG_SIGNATURE)
    width, height, depth, color = struct.unpack_from(">IIBB", png, 16)
    assert (depth, color) == (8, 2)
    assert png[37:41] == b"IDAT"
    rows = zlib.decompress(png[41:41 + struct.unpack_from(">I", png, 33)[0]])
    stride = 1 + 3 * width
    assert len(rows) == stride * height and set(rows[::stride]) == {0}
    index = (height // 2) * stride + 1 + (width // 2) * 3
    return width, height, rows[index:index + 3]


async def test_saved_public_pdf_mcp_has_real_page_pixels_and_keeps_quote_hold(tmp_path):
    service = make_service(tmp_path)
    raw = service.fetcher.raw
    async with Client(server.build_mcp(service)) as client:
        research = (await client.call_tool("research_web", {"query": "Synthetic page", "urls": [URL]})).structured_content
        assert not research["sections"] and not research["unverified_excerpts"]
        row, = research["pages"]
        arguments = args(row)
        service.fetcher.raw = None
        assert arguments == args(service.read_archive(**row["read_archive_hint"]))
        assert arguments == args(await service.scrape_url(URL))
        assert arguments["capture_sha256"] == sha256(raw).hexdigest() == row["raw_sha256"]
        assert arguments["capture_sha256"] != row["content_sha256"]
        assert arguments["page_number"] == 1
        second = await service.parse_document(**row["read_document_hint"], pages="2")
        assert args(second) == args(service.read_archive(URL, pages="2")) == arguments | {"page_number": 2}
        assert second["quote_eligible"] is False
        stored = service.archive.get_stored(URL, 10**12)
        assert "read_pdf_page_hint" not in stored
        tool = next(t for t in await client.list_tools() if t.name == "read_pdf_page")
        assert set(tool.inputSchema["properties"]) == set(tool.inputSchema["required"]) == set(arguments)
        for number, color in ((1, b"\xff\0\0"), (2, b"\0\0\xff")):
            reply = await client.call_tool("read_pdf_page", arguments | {"page_number": number})
            text, image = reply.content
            meta = reply.structured_content
            assert image.type == "image" and image.mimeType == "image/png" and json.loads(text.text) == meta
            png = base64.b64decode(image.data, validate=True)
            width, height, pixel = center(png)
            assert pixel == color and (width > height) == (number == 2)  # /Rotate applied.
            assert (width, height) == (meta["width"], meta["height"])
            assert max(width, height) <= worker.MAX_EDGE
            assert sha256(png).hexdigest() == meta["image_sha256"]
            assert len(png) == meta["image_bytes"] <= worker.MAX_PNG_BYTES
            assert len(text.text.encode()) * 2 + len(image.data) + 1024 <= MAX_IMAGE_WIRE_BYTES
            assert meta["page_number"] == number and meta["page_count"] == 2
            assert meta["parent"] == {"requested_url": URL, "final_url": FINAL,
                "captured_at": stored["fetched_at"], "raw_sha256": arguments["capture_sha256"],
                "acquisition_sha256": arguments["acquisition_sha256"]}
            assert meta["quote_eligible"] is meta["visual_content_verified"] is meta["source_text_verified"] is False
            assert meta["quote_omission_reason"] == PDF_QUOTE_HOLD
            assert meta["pixels_delivered"] and meta["visual_status"] == "delivered_for_review"
        assert service.archive.get_stored(URL, 10**12) == stored
        assert service.originals.read(stored["original"]) == raw and service.fetcher.calls == [URL]
        assert service.read_archive(URL)["quote_omission_reason"] == PDF_QUOTE_HOLD
        assert service.search_archive("Synthetic")[0]["excerpt"] is None


async def test_query_docs_sidecar_matches_and_offline_restart_uses_saved_raw(tmp_path):
    service = make_service(tmp_path)
    result = await service.query_docs("Synthetic", root_url=ROOT, urls=[URL])
    row, = result["pages"]
    assert row["section_omission_reason"] == PDF_QUOTE_HOLD
    await service.aclose()
    restarted = make_service(tmp_path)
    restarted.fetcher.raw = None
    try:
        arguments = args(await restarted.parse_document(**row["read_document_hint"]))
        assert arguments == args(row)
        assert arguments["capture_sha256"] == row["raw_sha256"]
        assert (await restarted.read_pdf_page(**arguments, pixels=True))._png
        assert restarted.fetcher.calls == []
    finally:
        await restarted.aclose()


async def test_fresh_window_of_identical_bytes_uses_latest_sidecar_and_preserves_archive_history(tmp_path, monkeypatch):
    monkeypatch.setattr("local_crawler.devdocs._now", lambda: "2025-03-12T00:00:00+00:00")
    service = make_service(tmp_path)
    try:
        result = await service.query_docs("Synthetic", root_url=ROOT, urls=[URL])
        previous = args(result["pages"][0])
        current = args(await service.scrape_url(URL, pages="2", ttl_hours=0))
        service.fetcher.raw = None
        assert previous["capture_sha256"] == current["capture_sha256"]
        assert previous["acquisition_sha256"] != current["acquisition_sha256"]
        denied(await service.read_pdf_page(**previous), "acquisition_sha256_mismatch")
        assert (await service.read_pdf_page(**current, pixels=True))._png
        assert args(await service.parse_document(URL)) == current | {"page_number": 1}
    finally:
        await service.aclose()


async def test_authenticated_rest_checks_metadata_only_and_validates_strict_pages(tmp_path):
    service = make_service(tmp_path)
    arguments = args(await service.parse_document(URL))
    service.fetcher.raw = None
    path = "/api/archive/pdf-page"
    with TestClient(server.create_http_app(service.settings, service)) as client:
        assert client.post(path, json=arguments).status_code == 401
        assert client.post(path, json=arguments, headers=AUTH | {"Origin": ROOT}).status_code == 403
        for invalid in (False, 0, "1", 1.5, 3001):
            assert client.post(path, json=arguments | {"page_number": invalid}, headers=AUTH).status_code == 422
        assert client.post(path, json=arguments | {"pixels": True}, headers=AUTH).status_code == 422
        reply = client.post(path, json=arguments, headers=AUTH)
        assert reply.status_code == 200
        meta = reply.json()
        assert meta["visual_status"] == "metadata_only" and meta["pixel_delivery"] == "mcp_only"
        assert meta["pixels_delivered"] is False and "base64" not in reply.text and "data" not in meta
        assert meta["width"] and meta["image_sha256"] and meta["quote_eligible"] is False
        bad = client.post(path, json=arguments | {"url": "file:///private/book.pdf"}, headers=AUTH)
        assert bad.json()["reason"] == "invalid_archive_url" and "private" not in bad.text


def test_cli_reopens_only_the_requested_page_metadata(tmp_path, monkeypatch, capsys):
    service = make_service(tmp_path)
    arguments = args(asyncio.run(service.parse_document(URL)))
    service.fetcher.raw = None
    monkeypatch.setattr(Settings, "from_env", lambda: service.settings)
    monkeypatch.setattr(server, "CrawlerService", lambda _: service)
    monkeypatch.setattr(sys, "argv", ["local-crawler", "read-pdf-page", URL,
        "--capture-sha256", arguments["capture_sha256"], "--page-number", "2",
        "--acquisition-sha256", arguments["acquisition_sha256"]])
    server.main()
    result = json.loads(capsys.readouterr().out)
    assert result["page_number"] == 2 and result["visual_status"] == "metadata_only"
    assert result["pixels_delivered"] is False and result["pixel_delivery"] == "mcp_only"


def denied(result, reason):
    assert result._png is None and result.metadata["reason"] == reason
    assert result.metadata["visual_status"] == "visual_unavailable"
    assert result.metadata["pixels_delivered"] is result.metadata["quote_eligible"] is False
    assert result.metadata["quote_omission_reason"] == PDF_QUOTE_HOLD


@pytest.mark.parametrize("save,keep,reason", [
    (False, "documents", "capture_not_saved"), (True, "off", "raw_unavailable"),
])
async def test_no_hints_or_fallback_for_unretained_originals(tmp_path, save, keep, reason):
    service = make_service(tmp_path, keep_originals=keep)
    try:
        result = await service.research_web("Synthetic", urls=[URL], save_to_archive=save)
        row, = result["pages"]
        assert row["visual_reason"] == reason and "read_pdf_page_hint" not in row
        service.fetcher.raw = None
        if save:
            assert "read_pdf_page_hint" not in await service.parse_document(URL)
        denied(await service.read_pdf_page(URL, row["raw_sha256"], "b" * 64, 1, pixels=True),
               "raw_unavailable" if save else "capture_not_found")
        assert not service.originals.root.exists()
    finally:
        await service.aclose()


async def test_retention_off_after_restart_does_not_reopen_an_earlier_original(tmp_path):
    owner = make_service(tmp_path)
    arguments = args(await owner.scrape_url(URL))
    await owner.aclose()
    current = make_service(tmp_path, keep_originals="off")
    current.fetcher.raw = None
    try:
        assert "read_pdf_page_hint" not in current.read_archive(URL)
        denied(await current.read_pdf_page(**arguments, pixels=True), "raw_unavailable")
        assert current.fetcher.calls == []
        assert owner.originals.read(owner.archive.get_stored(URL, 10**12)["original"]) == owner.fetcher.raw
    finally:
        await current.aclose()


async def test_research_handoff_withdraws_visual_hint_when_text_replaced(tmp_path, monkeypatch):
    service = make_service(tmp_path)
    save = service._save_capture

    def replace(page, *, fetched_at):
        original = save(page, fetched_at=fetched_at)
        service.archive.save(original | {"markdown": "Later extraction"})
        return original

    monkeypatch.setattr(service, "_save_capture", replace)
    try:
        result = await service.research_web("Synthetic", urls=[URL])
        row, = result["pages"]
        assert "archive_link_unavailable" in result["warnings"] and not row["archive_saved"]
        assert "read_archive_hint" not in row and "read_pdf_page_hint" not in row
        assert row["visual_reason"] == "capture_changed"
    finally:
        await service.aclose()


async def test_strict_input_and_archive_checks_precede_worker(tmp_path, monkeypatch):
    service = make_service(tmp_path)
    try:
        arguments = args(await service.scrape_url(URL))
        service.fetcher.raw = None
        monkeypatch.setattr(pdf_page, "_render", lambda *_: pytest.fail("must reject before rendering"))
        for url in ("file:///private/inbox/book.pdf", "book.pdf", "../book.pdf", "C:\\secret.pdf", "data:foo",
                    "https://localhost/book.pdf", "https://user:pass@public.example.test/book.pdf",
                    "http://127.1/doc", "http://0x7f.0.0.1/doc", "http://127.0.0.1/doc", "http://[::1]/",
                    "http://10.0.0.1/doc", "http://host.local/x"):
            denied(await service.read_pdf_page(**(arguments | {"url": url})), "invalid_archive_url")
        for key, value, reason in (
            ("page_number", True, "invalid_page_number"), ("page_number", "2", "invalid_page_number"),
            ("page_number", -1, "invalid_page_number"), ("page_number", 3, "page_out_of_range"),
            ("capture_sha256", "../", "invalid_capture_sha256"),
            ("acquisition_sha256", None, "invalid_acquisition_sha256"),
            ("capture_sha256", "f" * 64, "capture_sha256_mismatch"),
            ("acquisition_sha256", "a" * 64, "acquisition_sha256_mismatch"),
            ("url", FINAL, "capture_not_found"),
        ):
            denied(await service.read_pdf_page(**(arguments | {key: value})), reason)
        page = service.archive.get_stored(URL, 10**12)
        for change, reason in (
            ({"page_count": MAX_DOCUMENT_PAGES + 1}, "pdf_page_count_limit"),
            ({"raw_sha256": "b" * 64}, "unverified_capture"),
            ({"final_url": "http://10.0.0.1/private"}, "invalid_archive_url"),
            ({"final_url": ROOT + "other.pdf"}, "unverified_capture"),
            ({"engine": "epub", "content_scope": None}, "unsupported_source_format"),
            ({"original": page["original"] | {"ext": "../pdf"}}, "raw_unavailable"),
            ({"original": page["original"] | {"size": MAX_INPUT_BYTES + 1}}, "pdf_input_byte_limit"),
            ({"original": page["original"] | {"stored": False}}, "raw_unavailable"),
        ):
            service.archive.save(page | change)
            denied(await service.read_pdf_page(**arguments, pixels=True), reason)
            assert "read_pdf_page_hint" not in service.read_archive(URL)
    finally:
        await service.aclose()


async def test_hint_is_bound_to_immutable_public_acquisition_even_for_identical_bytes(tmp_path):
    service = make_service(tmp_path)
    try:
        old = args(await service.parse_document(URL))
        page = service.archive.get_stored(URL, 10**12)
        raw = service.fetcher.raw
        service.fetcher.raw = None
        stamp = datetime.fromisoformat(page["fetched_at"]) + timedelta(seconds=1)
        ref = service.originals.save(raw, ".pdf", url=URL, final_url=FINAL, mime="application/pdf",
                                     fetched_at=stamp.timestamp())
        service.archive.save(page | {"fetched_at": stamp.isoformat(), "original": ref})
        current = args(service.read_archive(URL))
        assert old["acquisition_sha256"] != current["acquisition_sha256"]
        denied(await service.read_pdf_page(**old, pixels=True), "acquisition_sha256_mismatch")
        path = path_for_io(service.originals._path(current["capture_sha256"], "pdf"))
        sidecar = path.with_name(path.name + ".capture-" + current["acquisition_sha256"] + ".json")
        sidecar.write_bytes(b"{}")
        denied(await service.read_pdf_page(**current, pixels=True), "unverified_capture")
        assert "read_pdf_page_hint" not in service.read_archive(URL)
        path.write_bytes(b"x" + raw[1:])
        denied(await service.read_pdf_page(**current, pixels=True), "capture_integrity_failed")
        path.unlink()
        denied(await service.read_pdf_page(**current, pixels=True), "raw_unavailable")
    finally:
        await service.aclose()


@pytest.mark.parametrize("url,mime,raw", [
    ("file:///inbox/local.pdf", "application/pdf", None),
    (URL, "text/html", None),
    (URL, "application/pdf", b"<html>this is not %PDF-1.7</html>"),
])
async def test_mime_local_provenance_and_raw_header_cannot_be_inferred_from_extension(tmp_path, url, mime, raw):
    service = make_service(tmp_path)
    try:
        await service.parse_document(URL)
        stamp = datetime(2026, 3, 1, tzinfo=UTC)
        ref = service.originals.save(raw or service.fetcher.raw, ".pdf", url=url, final_url=FINAL, mime=mime,
                                     fetched_at=stamp.timestamp())
        original = service.archive.get_stored(URL, 10**12)
        service.archive.save(original | {"original": ref, "fetched_at": stamp.isoformat()})
        result = await service.read_pdf_page(URL, ref["sha256"], "f" * 64, 1, pixels=True)
        denied(result, "unsupported_source_format" if raw else "unverified_capture")
        assert "read_pdf_page_hint" not in service.read_archive(URL)
    finally:
        await service.aclose()


async def test_refresh_during_render_withholds_stale_pixels(tmp_path, monkeypatch):
    service = make_service(tmp_path)
    try:
        arguments = args(await service.scrape_url(URL))
        render = pdf_page._render

        async def refresh(*params):
            raster = await render(*params)
            page = service.archive.get_stored(URL, 10**12)
            stamp = datetime.now(UTC)
            new = service.originals.save(make_text_pdf(2), ".pdf", url=URL, final_url=FINAL,
                                         mime="application/pdf", fetched_at=stamp.timestamp())
            service.archive.save(page | {"original": new, "fetched_at": stamp.isoformat()})
            return raster

        monkeypatch.setattr(pdf_page, "_render", refresh)
        denied(await service.read_pdf_page(**arguments, pixels=True), "capture_sha256_mismatch")
        assert service.fetcher.calls == [URL]
    finally:
        await service.aclose()


@pytest.mark.parametrize("options,count,reason", [
    ({"password": ""}, 2, "encrypted_document_unsupported"),
    ({"password": "locked"}, 2, "encrypted_document_unsupported"),
    ({"forms": True}, 2, "pdf_forms_unsupported"),
    ({"huge": True}, 2, "pdf_page_size_limit"),
    ({}, 1, "pdf_page_count_mismatch"),
    (None, 2, "pdf_render_failed"),
])
async def test_native_worker_rejects_unsupported_documents(options, count, reason):
    with pytest.raises(VisualUnavailable, match="^" + reason + "$"):
        await pdf_page._render(pdf(**options) if options is not None else b"%PDF-invalid", 1, count)


async def test_a_protected_page_is_drawn_if_everybody_may_copy_it():
    content = pdf(password="")
    assert pdf_page._unlocked(content) is True and pdf_page._unlocked(pdf()) is False
    assert (await pdf_page._render(content, 1, 2, True))[1] > 0
    with pytest.raises(VisualUnavailable, match="^encrypted_document_unsupported$"):
        pdf_page._unlocked(pdf(password="locked"))
    with pytest.raises(VisualUnavailable, match="^encrypted_document_unsupported$"):
        await pdf_page._render(pdf(password="locked"), 1, 2, True)


async def test_photo_is_rerendered_at_bounded_resolution_and_wire_size():
    png, width, height, reduced = await pdf_page._render(pdf(photo=True), 1, 2)
    assert reduced and 0 < width < height < worker.MAX_EDGE
    assert len(png) <= worker.MAX_PNG_BYTES and center(png)[:2] == (width, height)


@pytest.mark.parametrize("cancel", [False, True])
async def test_timeout_and_cancellation_reap_only_the_owned_worker(monkeypatch, cancel):
    real_spawn = asyncio.create_subprocess_exec
    started = asyncio.Event()
    children = []

    async def observe(*command, **options):
        assert "OPENAI_API_KEY" not in options["env"] and "CRAWLER_HTTP_TOKEN" not in options["env"]
        child = await real_spawn(*command, **options)
        children.append(child)
        started.set()
        return child

    monkeypatch.setenv("CRAWLER_HTTP_TOKEN", "synthetic-private")
    monkeypatch.setattr(asyncio, "create_subprocess_exec", observe)
    monkeypatch.setattr(pdf_page, "_command", lambda: [sys.executable, "-I", "-c", "import time;time.sleep(30)"])
    monkeypatch.setattr(pdf_page, "_RENDER_TIMEOUT", 10 if cancel else 0.5)
    task = asyncio.create_task(pdf_page._render(b"x" * 1_000_000, 1, 1))
    async with asyncio.timeout(5):
        await started.wait()
        if cancel:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        else:
            with pytest.raises(VisualUnavailable, match="pdf_render_timeout"):
                await task
    child, = children
    assert child.returncode is not None and child.stdin.is_closing()


@pytest.mark.parametrize("script,reason", [
    ("import sys;sys.stdout.buffer.write(b'x'*500000)", "image_byte_limit"),
    ("import sys;sys.exit(88)", "pdf_render_failed"),
    ("import sys;sys.stdout.buffer.write(b'x'*20)", "pdf_render_failed"),
])
async def test_worker_overflow_crash_and_invalid_output_do_not_escape(monkeypatch, script, reason):
    monkeypatch.setattr(pdf_page, "_command", lambda: [sys.executable, "-I", "-c", script])
    with pytest.raises(VisualUnavailable, match="^" + reason + "$"):
        await pdf_page._render(b"%PDF-synthetic", 1, 1)


@pytest.mark.skipif(os.name != "nt", reason="windowed bootstrap is Windows-only")
async def test_windows_bootstrap_can_use_inherited_pipes_without_python_stdio(monkeypatch):
    root = Path(__file__).resolve().parents[1]
    code = ("import runpy,sys; sys.path.insert(0,sys.argv[1]); entry=sys.argv[2]; "
            "streams=(sys.stdin,sys.stdout,sys.stderr); sys.stdin=sys.stdout=sys.stderr=None; "
            "sys.argv=[entry,'--pdf-page-worker']; runpy.run_path(entry,run_name='__main__')")
    command = [sys.executable, "-I", "-B", "-c", code, str(root / "src"),
               str(root / "packaging/windows/app_entry.py")]
    monkeypatch.setattr(pdf_page, "_command", lambda: command)
    png, *_ = await pdf_page._render(pdf(), 2, 2)
    assert center(png)[2] == b"\0\0\xff"


async def test_hardlinked_original_is_not_eligible(tmp_path):
    service = make_service(tmp_path)
    try:
        arguments = args(await service.scrape_url(URL))
        path = path_for_io(service.originals._path(arguments["capture_sha256"], "pdf"))
        try:
            os.link(path, tmp_path / "alias.pdf")
        except OSError:
            pytest.skip("hard links unavailable")
        denied(await service.read_pdf_page(**arguments, pixels=True), "raw_unavailable")
        assert "read_pdf_page_hint" not in service.read_archive(URL)
    finally:
        await service.aclose()
