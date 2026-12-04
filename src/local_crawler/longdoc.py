"""Long PDFs: a regenerable raw-byte cache and page-window archive records (v0.4 W2).

A PDF longer than one window is read window by window. All windows of one URL share one
archive record: each new window's pages are merged in page order, and pages already stored
are kept (two captures of one page are never mixed). Merging happens only when the PDF
bytes have the same SHA-256 as the stored windows.

The raw cache only saves re-downloading a long PDF between windows. It is a regenerable
temporary copy, not evidence: the archive record and its source digest are the record.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import tempfile
import time
from pathlib import Path

_HEX64 = re.compile(r"[0-9a-f]{64}")
_PAGE_HEADING = re.compile(r"(?m)^## Page ([1-9][0-9]{0,4})\n\n")
# Merged records stay searchable and readable; a larger merged text is returned unarchived.
ARCHIVE_MAX_DOC_CHARS = 20_000_000
# Window-specific lines that a merged record replaces with one stored-pages line.
_WINDOW_ONLY_WARNINGS = ("This result covers PDF pages ", "This archive record stores PDF pages ")
_SCOPE_SEVERITY = {"cover_metadata_only": 2, "suspect_text_extraction": 1}


def sha256_hex(data: bytes | str) -> str:
    return hashlib.sha256(data.encode("utf-8") if isinstance(data, str) else data).hexdigest()


class RawCache:
    """Size- and age-bounded cache of long PDF bytes, keyed by normalized URL.

    Files are named only by SHA-256 digests, so no input can choose a path. Reads verify
    the digest; eviction removes only this cache's own digest-named files.
    """

    def __init__(self, root: Path, max_bytes: int, ttl_seconds: float):
        self.root = Path(root).expanduser().resolve()
        self.max_bytes = max(0, int(max_bytes))
        self.ttl_seconds = float(ttl_seconds)

    @property
    def enabled(self) -> bool:
        return self.max_bytes > 0

    def _path(self, name: str) -> Path:
        path = (self.root / name).resolve()
        if path.parent != self.root and path.parent != self.root / "index":
            raise ValueError("Raw cache path escaped its directory.")
        return path

    def _index(self, url: str) -> Path:
        return self._path(f"index/{sha256_hex(url)}.json")

    def get(self, url: str) -> tuple[bytes, dict] | None:
        if not self.enabled:
            return None
        try:
            entry = json.loads(self._index(url).read_text(encoding="utf-8"))
            digest = entry.get("sha256")
            if not isinstance(digest, str) or not _HEX64.fullmatch(digest):
                return None
            meta = json.loads(self._path(f"{digest}.json").read_text(encoding="utf-8"))
            if meta.get("url") != url or time.time() - float(meta.get("fetched_at", 0)) >= self.ttl_seconds:
                return None
            blob = self._path(f"{digest}.pdf")
            content = blob.read_bytes()
        except (OSError, ValueError, TypeError):
            return None
        if sha256_hex(content) != digest:
            # A damaged copy is discarded and downloaded again.
            self._remove(digest)
            return None
        try:
            os.utime(blob)  # least-recently-used order
        except OSError:
            pass
        return content, meta

    def put(self, url: str, *, final_url: str, content_type: str, content: bytes,
            fetched_at: float) -> str | None:
        if not self.enabled or len(content) > self.max_bytes:
            return None
        digest = sha256_hex(content)
        meta = {"url": url, "final_url": final_url, "content_type": content_type,
                "bytes": len(content), "sha256": digest, "fetched_at": fetched_at}
        try:
            (self.root / "index").mkdir(parents=True, exist_ok=True)
            self._atomic_write(self._path(f"{digest}.pdf"), content)
            self._atomic_write(self._path(f"{digest}.json"), json.dumps(meta).encode("utf-8"))
            self._atomic_write(self._index(url), json.dumps({"url": url, "sha256": digest}).encode("utf-8"))
            self.evict(keep=digest)
        except OSError:
            return None
        return digest

    def evict(self, keep: str | None = None) -> int:
        """Remove expired copies, then the least recently used, until under the size cap."""
        if not self.root.is_dir():
            return 0
        blobs = []
        for path in self.root.iterdir():
            if path.suffix == ".pdf" and _HEX64.fullmatch(path.stem) and path.is_file():
                stat = path.stat()
                blobs.append((stat.st_mtime, stat.st_size, path.stem))
        removed = 0
        now = time.time()
        total = sum(size for _, size, _ in blobs)
        for mtime, size, digest in sorted(blobs):
            expired = False
            try:
                meta = json.loads(self._path(f"{digest}.json").read_text(encoding="utf-8"))
                expired = now - float(meta.get("fetched_at", 0)) >= self.ttl_seconds
            except (OSError, ValueError, TypeError):
                expired = True
            if digest != keep and (expired or total > self.max_bytes):
                self._remove(digest)
                total -= size
                removed += 1
        return removed

    def _remove(self, digest: str) -> None:
        for suffix in (".pdf", ".json"):
            try:
                self._path(f"{digest}{suffix}").unlink(missing_ok=True)
            except OSError:
                pass

    @staticmethod
    def _atomic_write(path: Path, data: bytes) -> None:
        handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=".tmp-", suffix=path.suffix)
        try:
            with os.fdopen(handle, "wb") as stream:
                stream.write(data)
            os.replace(temporary, path)
        except BaseException:
            Path(temporary).unlink(missing_ok=True)
            raise


def page_chunks(record: dict) -> dict[int, str]:
    """Split a PDF record's Markdown into its `## Page N` sections."""
    markdown = record.get("markdown") or ""
    offsets = record.get("page_offsets")
    if not (isinstance(offsets, list) and offsets
            and all(isinstance(item, list) and len(item) == 2 for item in offsets)):
        # Records saved before page offsets existed: headings in increasing page order.
        offsets, last = [], 0
        for match in _PAGE_HEADING.finditer(markdown):
            number = int(match.group(1))
            if number > last:
                offsets.append([number, match.start()])
                last = number
    chunks = {}
    for index, (number, start) in enumerate(offsets):
        end = offsets[index + 1][1] - 2 if index + 1 < len(offsets) else len(markdown)
        chunk = markdown[start:end]
        if chunk.startswith(f"## Page {number}\n\n"):
            chunks[int(number)] = chunk
    return chunks


def stored_ranges(record: dict) -> list[list[int]]:
    """Pages read into a record (including pages without text), as merged inclusive ranges."""
    ranges = record.get("stored_ranges")
    if isinstance(ranges, list) and ranges:
        return [[int(a), int(b)] for a, b in ranges]
    window = record.get("page_window")
    if isinstance(window, dict) and window.get("start") and window.get("end"):
        return [[int(window["start"]), int(window["end"])]]
    if record.get("engine") == "pypdf" and record.get("page_count"):
        return [[1, int(record["page_count"])]]  # a whole-document capture
    return []


def _union(ranges: list[list[int]]) -> list[list[int]]:
    merged: list[list[int]] = []
    for start, end in sorted(ranges):
        if merged and start <= merged[-1][1] + 1:
            merged[-1][1] = max(merged[-1][1], end)
        else:
            merged.append([start, end])
    return merged


def covers(ranges: list[list[int]], start: int, end: int) -> bool:
    return any(a <= start and end <= b for a, b in ranges)


def _ranges_text(ranges: list[list[int]]) -> str:
    return ", ".join(f"{a}-{b}" if a != b else str(a) for a, b in ranges)


def first_gap(ranges: list[list[int]], page_count: int, window_pages: int) -> str | None:
    page = 1
    for start, end in ranges:
        if start > page:
            break
        page = max(page, end + 1)
    if page > page_count:
        return None
    return f"{page}-{min(page + window_pages - 1, page_count)}"


def _join(chunks: dict[int, str]) -> tuple[str, list[list[int]]]:
    parts, offsets, position = [], [], 0
    for number in sorted(chunks):
        if parts:
            position += 2
        offsets.append([number, position])
        parts.append(chunks[number])
        position += len(chunks[number])
    return "\n\n".join(parts), offsets


def _window_entry(window: dict, source_sha256: str, fetched_at: str) -> dict:
    quality = window.get("quality") or {}
    return {
        "start": window["page_window"]["start"], "end": window["page_window"]["end"],
        "source_sha256": source_sha256, "fetched_at": fetched_at,
        "complete": window.get("complete", True),
        **({"truncated_reason": window["truncated_reason"]} if window.get("truncated_reason") else {}),
        "sha256": sha256_hex(window.get("markdown", "")),
        "body_usable_reasons": list(quality.get("body_usable_reasons") or []),
        "content_scope": window.get("content_scope"),
        "text_metrics": quality.get("text_metrics"),
        "elapsed_ms": window.get("elapsed_ms"),
    }


def merge_window(existing: dict | None, window: dict, *, source_sha256: str, fetched_at: str,
                 window_pages: int) -> dict:
    """Return the archive record after adding one window; pages already stored are kept."""
    same = bool(existing) and existing.get("source_sha256") == source_sha256
    base_chunks = page_chunks(existing) if same else {}
    base_ranges = stored_ranges(existing) if same else []
    chunks = dict(base_chunks)
    start, end = window["page_window"]["start"], window["page_window"]["end"]
    for number, chunk in page_chunks(window).items():
        if not covers(base_ranges, number, number):
            chunks[number] = chunk
    ranges = _union([*base_ranges, [start, end]])
    markdown, offsets = _join(chunks)
    windows = [*(existing.get("pdf_windows") or [] if same else []),
               _window_entry(window, source_sha256, fetched_at)]
    windows.sort(key=lambda item: (item["start"], item["end"]))

    def merged_list(key: str, item_page) -> list:
        kept = [item for item in (existing.get(key) or [] if same else [])]
        kept += [item for item in window.get(key) or [] if not covers(base_ranges, item_page(item), item_page(item))]
        return sorted(kept, key=item_page)

    failed = merged_list("failed_pages", lambda item: item["page"])
    metrics = merged_list("page_text_metrics", lambda item: item.get("page_number", 0))
    page_count = window["page_count"]
    empty = sorted({*((existing.get("quality") or {}).get("empty_text_pages") or [] if same else []),
                    *[page for page in (window.get("quality") or {}).get("empty_text_pages") or []
                      if not covers(base_ranges, page, page)]})
    reasons = list(dict.fromkeys(reason for item in windows for reason in item["body_usable_reasons"]))
    scope = max((item.get("content_scope") or "pdf_text_unverified" for item in windows),
                key=lambda value: _SCOPE_SEVERITY.get(value, 0))
    covered_pages = sum(b - a + 1 for a, b in ranges)
    stored = f"{_ranges_text(ranges)} of {page_count}"
    next_pages = first_gap(ranges, page_count, window_pages)
    warnings = [line for line in [*(existing.get("warnings") or [] if same else []), *window.get("warnings", [])]
                if not line.startswith(_WINDOW_ONLY_WARNINGS)]
    warnings = list(dict.fromkeys(warnings))
    warnings.append(f"This archive record stores PDF pages {stored}"
                    + (f"; read pages {next_pages} next." if next_pages else "; every page has been read."))
    quality = dict(window.get("quality") or {})
    quality.update(
        body_usable=False if reasons else None, body_usable_reasons=reasons,
        text_page_count=len(chunks), empty_text_pages=empty,
        text_page_coverage_ratio=round(len(chunks) / max(covered_pages, 1), 6),
        coverage_basis="pages stored from every window read so far",
        coverage_status="pages_without_extracted_text" if empty or failed else "text_on_every_page_unverified",
        text_metrics=None,
        metrics_basis="per window; see pdf_windows[].text_metrics",
    )
    record = {key: value for key, value in window.items()
              if key not in {"page_window", "complete", "truncated_reason", "elapsed_ms", "next_pages",
                             "full_text", "cached", "archive"}}
    record.update(
        markdown=markdown, page_offsets=offsets, page_count=page_count,
        stored_ranges=ranges, stored_pages=stored, next_pages=next_pages,
        complete_document=next_pages is None and not failed,
        failed_pages=failed, page_text_metrics=metrics, pdf_windows=windows,
        source_sha256=source_sha256, content_scope=scope, quality=quality, warnings=warnings,
        windows_total=-(-page_count // window_pages),
    )
    if reasons:
        record["full_text"] = False
    return record


def window_view(record: dict, start: int, end: int, window_pages: int) -> dict:
    """The stored pages start..end of a record, shaped like a freshly read window."""
    page_count = int(record.get("page_count") or end)
    end = min(end, page_count)
    chunks = {number: chunk for number, chunk in page_chunks(record).items() if start <= number <= end}
    markdown, offsets = _join(chunks)
    next_pages = f"{end + 1}-{min(end + window_pages, page_count)}" if end < page_count else None
    view = {key: value for key, value in record.items()
            if key not in {"markdown", "page_offsets", "page_text_metrics", "pdf_windows", "links"}}
    view.update(
        markdown=markdown, page_offsets=offsets,
        page_window={"start": start, "end": end, "size": window_pages}, next_pages=next_pages,
        complete=True, failed_pages=[item for item in record.get("failed_pages") or []
                                     if start <= item.get("page", 0) <= end],
    )
    if not chunks:
        view["warnings"] = [*record.get("warnings", []),
                            f"No text was extracted from PDF pages {start}-{end}."]
    return view
