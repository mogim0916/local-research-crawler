"""Offline visual comparison of one page of a current public PDF acquisition."""

from __future__ import annotations

import asyncio
from contextlib import suppress
from datetime import datetime
from hashlib import sha256
import os
import re
import sqlite3
import subprocess

from . import _pdf_page_worker as worker
from ._pdf_access import open_reader
from .document_base import DocumentParseError
from .document_formats import is_pdf_extraction
from .documents import MAX_DOCUMENT_PAGES, MAX_INPUT_BYTES, MAX_PDF_PAGES, PDF_QUOTE_HOLD, parse_range
from .document_types import _PDF_HEADER
from .errors import VisualUnavailable
from .native_process import KEPT_ENVIRONMENT, command
from .visual_source import (
    SHA256_PATTERN, SourceImage, _png_dimensions, _read_regular,
    checked_image, public_archive_url, unavailable, verified_acquisition,
)

_PDF_TYPES = {"application/pdf", "application/x-pdf", "application/octet-stream", "binary/octet-stream"}
_RENDER_TIMEOUT = 12
_READ_ERRORS = (OSError, ValueError, KeyError, TypeError, OverflowError, sqlite3.Error)
_HOLD = {"quote_eligible": False, "quote_omission_reason": PDF_QUOTE_HOLD,
         "visual_content_verified": False}


def _capture(page, originals, max_bytes, *, key, capture_sha256=None, acquisition_sha256=None, raw_only=False):
    if not page:
        raise VisualUnavailable("capture_not_found")
    if not isinstance(page, dict):
        raise VisualUnavailable("unverified_capture")
    if not raw_only and not is_pdf_extraction(page):
        raise VisualUnavailable("unsupported_source_format")
    if key != page.get("url"):
        raise VisualUnavailable("unverified_capture")
    final = page.get("final_url")
    public_archive_url(final)
    ref = page.get("original")
    if (not originals.enabled or not isinstance(ref, dict) or ref.get("stored") is not True
            or ref.get("ext") != "pdf" or type(ref.get("size")) is not int or ref["size"] < 1
            or not isinstance(ref.get("sha256"), str) or not re.fullmatch(SHA256_PATTERN, ref["sha256"])):
        raise VisualUnavailable("raw_unavailable")
    if ref["size"] > min(max_bytes, MAX_INPUT_BYTES):
        raise VisualUnavailable("pdf_input_byte_limit")
    digest = ref["sha256"]
    if capture_sha256 is not None and digest != capture_sha256:
        raise VisualUnavailable("capture_sha256_mismatch")
    count = page.get("page_count")
    if type(count) is not int or not 1 <= count <= MAX_DOCUMENT_PAGES:
        raise VisualUnavailable("pdf_page_count_limit")
    # A merged page window may retain a DevDocs profile from an earlier
    # acquisition of identical bytes. Its timestamp cannot certify this row.
    # Require the immutable sidecar for the current URLs and time below.
    profile = page.get("devdocs", {})
    if (not isinstance(profile, dict) or profile.get("raw_sha256", digest) != digest
            or page.get("raw_sha256", digest) != digest):
        raise VisualUnavailable("unverified_capture")
    try:
        raw = _read_regular(originals._path(digest, "pdf"), ref["size"])
    except OSError:
        raise VisualUnavailable("raw_unavailable") from None
    if len(raw) != ref["size"] or sha256(raw).hexdigest() != digest:
        raise VisualUnavailable("capture_integrity_failed")
    if not _PDF_HEADER.match(raw[:1024]):
        raise VisualUnavailable("unsupported_source_format")
    acquisition = verified_acquisition(page, originals, "pdf", _PDF_TYPES)
    if not acquisition:
        raise VisualUnavailable("unverified_capture")
    if acquisition_sha256 is not None and acquisition[1] != acquisition_sha256:
        raise VisualUnavailable("acquisition_sha256_mismatch")
    if raw_only and acquisition_sha256 is not None and page.get("acquisition_sha256") != acquisition[1]:
        raise VisualUnavailable("unverified_capture")
    parent = {"requested_url": key, "final_url": final, "captured_at": page["fetched_at"],
              "raw_sha256": digest, "acquisition_sha256": acquisition[1]}
    return raw, parent, count


def _hint(parent, first):
    arguments = {"url": parent["requested_url"], "capture_sha256": parent["raw_sha256"],
                 "acquisition_sha256": parent["acquisition_sha256"], "page_number": first}
    return {"visual_status": "visual_unread",
            "read_pdf_page_hint": {"tool": "read_pdf_page", "arguments": arguments}}


def pdf_page_view(page, originals, max_bytes, pages=None):
    """A hint verifies the stored capture only. No PDF engine runs until requested."""
    try:
        url = public_archive_url(page.get("url"))
        _, parent, count = _capture(page, originals, max_bytes, key=url)
        first, *_ = parse_range(pages or "1", count)
        return _hint(parent, first)
    except VisualUnavailable as exc:
        return {"visual_status": "visual_unavailable", "visual_reason": str(exc)}
    except _READ_ERRORS:
        return {"visual_status": "visual_unavailable", "visual_reason": "raw_or_manifest_unavailable"}


def visual_only_response(archive, originals, max_bytes, key, page, pages, *, response=None):
    """Retain the exact download or use the current extraction's verified original."""
    if key != public_archive_url(page.get("url")):
        raise VisualUnavailable("unverified_capture")
    public_archive_url(page.get("final_url"))
    count = page["page_count"]
    if type(count) is not int or not 1 <= count <= MAX_DOCUMENT_PAGES:
        raise VisualUnavailable("pdf_page_count_limit")
    first, _, window, clipped = parse_range(pages or f"1-{min(count, MAX_PDF_PAGES)}", count)
    fresh = response is not None
    try:
        if fresh:
            if (not originals.enabled or response.status_code != 200
                    or not _PDF_HEADER.match(response.content[:1024])
                    or response.content_type.partition(";")[0].strip().lower() not in _PDF_TYPES
                    or any(k.lower() == "content-type" and v != response.content_type
                           for k, v in (response.headers or {}).items())):
                raise VisualUnavailable("unverified_capture")
            if len(response.content) > min(max_bytes, MAX_INPUT_BYTES):
                raise VisualUnavailable("pdf_input_byte_limit")
            if archive.get_stored(key, 10**12):
                raise VisualUnavailable("existing_archive_extraction")
            stamp = datetime.fromisoformat(page["fetched_at"]).timestamp()
            page["page_window"] = window
            page["raw_sha256"] = sha256(response.content).hexdigest()
            page["original"] = originals.save(response.content, ".pdf", url=key, final_url=page["final_url"],
                                              mime=response.content_type, fetched_at=stamp, headers=response.headers)
        _, parent, _ = _capture(page, originals, max_bytes, key=key, raw_only=fresh)
        if fresh:
            page["acquisition_sha256"] = parent["acquisition_sha256"]
            archive.save_visual_pdf(page, fetched_at=stamp)
            current = archive.get_visual_pdf(key)
        else:
            current = archive.get_stored(key, 10**12)
        if not current or any(current.get(k) != page.get(k) for k in (
                "url", "final_url", "fetched_at", "original", "page_count", "engine", "raw_sha256", "acquisition_sha256")):
            raise VisualUnavailable("capture_changed")
    except (OSError, sqlite3.Error):
        raise VisualUnavailable("raw_or_manifest_unavailable") from None
    warnings = ["No text was extracted on the selected pages. No OCR was performed. Check the rendered original."]
    if clipped:
        warnings.append("Requested last page exceeds page_count and was clipped.")
    original = {field: page["original"][field] for field in ("sha256", "size", "ext", "stored")}
    return {**_HOLD, **_hint(parent, first), "status": "visual_only", "extraction_status": "pdf_no_extracted_text",
            "full_text": False, "quality": {"body_usable": False, "text_page_count": 0},
            "source_text_verified": False, "ocr_performed": False, "warnings": warnings,
            "url": key, "final_url": page["final_url"], "fetched_at": page["fetched_at"], "cached": not fresh,
            "original": original, "raw_sha256": parent["raw_sha256"], "page_count": count,
            "page_window": window}


def _unlocked(raw):
    try:
        return open_reader(raw)[1]
    except DocumentParseError:
        raise VisualUnavailable("encrypted_document_unsupported") from None
    except Exception:       # the renderer tells what is wrong with the file
        return False


def _command():
    return command("_pdf_page_worker", "--pdf-page-worker")


async def _communicate(process, raw, number, count, unlocked):
    try:
        with suppress(BrokenPipeError, ConnectionResetError):
            process.stdin.write(worker.REQUEST.pack(number, count, unlocked))
            process.stdin.write(raw)
            await process.stdin.drain()
        process.stdin.close()
        try:
            await process.stdout.readexactly(worker.REPLY.size + worker.MAX_PNG_BYTES + 1)
        except asyncio.IncompleteReadError as exc:
            output = exc.partial
        else:
            raise VisualUnavailable("image_byte_limit")
        status = await process.wait()
        if status:
            try:
                reason = worker.Failure(status).name
            except ValueError:  # Crash or an unrecognized exit status.
                reason = "pdf_render_failed"
            raise VisualUnavailable(reason)
        return output
    finally:
        if process.returncode is None:
            with suppress(ProcessLookupError):
                process.kill()
            process.stdin.close()
            # Drain after kill so a paused transport cannot block process.wait().
            while await process.stdout.read(65536):
                pass
            await process.wait()


async def _render(raw, number, count, unlocked=False):
    env = {k: v for k, v in os.environ.items() if k.upper() in KEPT_ENVIRONMENT}
    try:
        async with asyncio.timeout(_RENDER_TIMEOUT):
            process = await asyncio.create_subprocess_exec(
                *_command(), stdin=asyncio.subprocess.PIPE, stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.DEVNULL, env=env,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0,
            )
            output = await _communicate(process, raw, number, count, unlocked)
    except TimeoutError:
        raise VisualUnavailable("pdf_render_timeout") from None
    except (OSError, NotImplementedError):
        raise VisualUnavailable("renderer_unavailable") from None
    if len(output) < worker.REPLY.size:
        raise VisualUnavailable("pdf_render_failed")
    rendered, observed_count, reduced = worker.REPLY.unpack_from(output)
    if (rendered, observed_count) != (number, count) or reduced not in (0, 1):
        raise VisualUnavailable("pdf_render_failed")
    png = output[worker.REPLY.size:]
    width, height = _png_dimensions(png)
    if max(width, height) > worker.MAX_EDGE:
        raise VisualUnavailable("image_pixel_limit")
    return png, width, height, bool(reduced)


async def read_pdf_page(archive, originals, max_bytes, url, capture_sha256, acquisition_sha256,
                        page_number, *, pixels) -> SourceImage:
    try:
        key = public_archive_url(url)
        for name, value in (("capture", capture_sha256), ("acquisition", acquisition_sha256)):
            if not isinstance(value, str) or not re.fullmatch(SHA256_PATTERN, value):
                raise VisualUnavailable(f"invalid_{name}_sha256")
        if type(page_number) is not int or not 1 <= page_number <= MAX_DOCUMENT_PAGES:
            raise VisualUnavailable("invalid_page_number")

        @archive.operation()
        def current():
            page = archive.get_stored(key, 10**12)
            raw_only = page is None
            if raw_only:
                page = archive.get_visual_pdf(key)
            return _capture(page, originals, max_bytes, key=key, capture_sha256=capture_sha256,
                            acquisition_sha256=acquisition_sha256, raw_only=raw_only)

        raw, parent, count = await asyncio.to_thread(current)
        if page_number > count:
            raise VisualUnavailable("page_out_of_range")
        png, width, height, reduced = await _render(raw, page_number, count, await asyncio.to_thread(_unlocked, raw))
        # Do not deliver stale pixels if a refresh or raw replacement raced the worker.
        _, latest, latest_count = await asyncio.to_thread(current)
        if latest != parent or latest_count != count:
            raise VisualUnavailable("capture_changed")
        metadata = {**_HOLD, "parent": parent, "page_number": page_number, "page_count": count,
                    "renderer": "pdfium", "mime_type": "image/png", "image_bytes": len(png),
                    "image_sha256": sha256(png).hexdigest(), "width": width, "height": height,
                    "reduced_to_fit_bytes": reduced, "source_text_verified": False,
                    "visual_status": "delivered_for_review", "pixel_delivery": "mcp_only",
                    "pixels_delivered": True}
        return checked_image(metadata, png, pixels=pixels)
    except VisualUnavailable as exc:
        reason = str(exc)
    except _READ_ERRORS:
        reason = "raw_or_manifest_unavailable"
    return SourceImage({**unavailable(reason).metadata, **_HOLD})
