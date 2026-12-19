"""One-shot, stdin-only rasterizer. Only this child imports the native PDF library."""

from __future__ import annotations

from contextlib import closing
from enum import IntEnum
import math
import os
import struct
import sys
import zlib

from .documents import MAX_DOCUMENT_PAGES, MAX_INPUT_BYTES

MAX_EDGE = 1800
MAX_PNG_BYTES = 176 * 1024  # Leave room for base64 and duplicated metadata in 256 KiB.
_MEMORY_LIMIT = 512 * 1024 * 1024
_CPU_SECONDS = 8
REQUEST = struct.Struct(">HH")  # one-based page, archived page count
REPLY = struct.Struct(">HHB")  # rendered page, observed count, size reduced


class Failure(IntEnum):
    renderer_unavailable = 20
    renderer_limits_unavailable = 21
    pdf_render_failed = 22
    encrypted_document_unsupported = 23
    pdf_forms_unsupported = 24
    pdf_page_count_mismatch = 25
    pdf_page_size_limit = 26
    image_byte_limit = 27


def _limit_process():
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        from .desktop.owned_process import _EXTENDED_LIMIT, _WindowsAPI

        # A private job covering only this short-lived child. Keep its handle
        # open until process exit. Never change the desktop launcher's own job.
        api = _WindowsAPI()
        job = api.create_job()
        limits = _EXTENDED_LIMIT()
        basic = limits.BasicLimitInformation
        basic.LimitFlags = 0x100 | 0x08 | 0x02  # PROCESS_MEMORY, ACTIVE_PROCESS, PROCESS_TIME
        basic.PerProcessUserTimeLimit = _CPU_SECONDS * 10_000_000
        basic.ActiveProcessLimit = 1
        limits.ProcessMemoryLimit = _MEMORY_LIMIT
        if not api.kernel.SetInformationJobObject(job, 9, ctypes.byref(limits), ctypes.sizeof(limits)):
            api.fail("SetInformationJobObject")
        api.kernel.GetCurrentProcess.restype = wintypes.HANDLE
        api.assign(job, api.kernel.GetCurrentProcess())
    else:
        import resource

        def lower(kind, value):
            soft, hard = resource.getrlimit(kind)
            limit = min(n for n in (soft, hard, value) if n != resource.RLIM_INFINITY)
            resource.setrlimit(kind, (limit, limit))

        lower(resource.RLIMIT_CORE, 0)
        lower(resource.RLIMIT_CPU, _CPU_SECONDS)
        if sys.platform.startswith("linux"):
            lower(resource.RLIMIT_AS, _MEMORY_LIMIT)


def _stream(write=False):
    stream = sys.stdout if write else sys.stdin
    if stream is not None:
        return stream.buffer
    # Windowed PyInstaller builds can omit Python's standard streams even
    # when the caller provided explicit pipe handles with STARTUPINFO.
    import ctypes
    from ctypes import wintypes
    import msvcrt

    handle = ctypes.WinDLL("kernel32").GetStdHandle
    handle.argtypes = [wintypes.DWORD]
    handle.restype = wintypes.HANDLE
    flags = os.O_BINARY | (os.O_WRONLY if write else os.O_RDONLY)
    fd = msvcrt.open_osfhandle(handle(-11 if write else -10), flags)
    return os.fdopen(fd, "wb" if write else "rb")


def _chunk(name, data):
    return struct.pack(">I", len(data)) + name + data + struct.pack(">I", zlib.crc32(name + data))


def _png(bitmap):
    width, height = bitmap.width, bitmap.height
    if (bitmap.mode != "RGB" or not 1 <= width <= MAX_EDGE or not 1 <= height <= MAX_EDGE
            or bitmap.stride != 3 * width or len(bitmap.buffer) != bitmap.stride * height):
        raise ValueError("Invalid bitmap")
    rgb = memoryview(bitmap.buffer).cast("B")
    rows = bytearray()
    for start in range(0, len(rgb), bitmap.stride):
        rows.append(0)  # PNG filter None
        rows.extend(rgb[start:start + bitmap.stride])
    header = struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n" + _chunk(b"IHDR", header)
            + _chunk(b"IDAT", zlib.compress(rows)) + _chunk(b"IEND", b""))


def _render(doc, number, count):
    with closing(doc[number - 1]) as page:
        dimensions = page.get_size()
        if not all(math.isfinite(d) and 1 <= d <= 14_400 for d in dimensions):
            return Failure.pdf_page_size_limit
        scale = min(2.5, (MAX_EDGE - 1) / max(dimensions))
        for attempt in range(4):
            with closing(page.render(scale=scale, rev_byteorder=True, may_draw_forms=False,
                                     draw_annots=True, limit_image_cache=True)) as bitmap:
                png = _png(bitmap)
            if len(png) <= MAX_PNG_BYTES:
                return REPLY.pack(number, count, attempt > 0) + png
            # Re-render the same entire page. Do not crop, threshold or
            # selectively remove material to fit a large raster on the wire.
            scale *= min(0.8, 0.92 * math.sqrt(MAX_PNG_BYTES / len(png)))
    return Failure.image_byte_limit


def main():
    try:
        _limit_process()
    except Exception:
        return Failure.renderer_limits_unavailable
    try:
        source = _stream()
        number, count = REQUEST.unpack(source.read(REQUEST.size))
        data = source.read(MAX_INPUT_BYTES + 1)
        if not 1 <= number <= count <= MAX_DOCUMENT_PAGES or not 0 < len(data) <= MAX_INPUT_BYTES:
            return Failure.pdf_render_failed
        import pypdfium2 as pdfium
        import pypdfium2.raw as raw
    except (ImportError, OSError):
        return Failure.renderer_unavailable
    except Exception:
        return Failure.pdf_render_failed
    try:
        # Supply bytes only. Never initialize a form environment, JavaScript,
        # URL actions, an external file provider, or an attachment handler.
        raw.FPDF_SetSandBoxPolicy(raw.FPDF_POLICY_MACHINETIME_ACCESS, False)
        with pdfium.PdfDocument(data) as doc:
            if raw.FPDF_GetSecurityHandlerRevision(doc) != -1:
                return Failure.encrypted_document_unsupported  # Includes empty user passwords.
            if doc.get_formtype() != raw.FORMTYPE_NONE:
                return Failure.pdf_forms_unsupported
            if len(doc) != count:
                return Failure.pdf_page_count_mismatch
            result = _render(doc, number, len(doc))
        if isinstance(result, Failure):
            return result
        output = _stream(write=True)
        output.write(result)
        output.flush()
        return 0
    except pdfium.PdfiumError as exc:
        if exc.err_code in {raw.FPDF_ERR_PASSWORD, raw.FPDF_ERR_SECURITY}:
            return Failure.encrypted_document_unsupported
        return Failure.pdf_render_failed
    except Exception:
        return Failure.pdf_render_failed
