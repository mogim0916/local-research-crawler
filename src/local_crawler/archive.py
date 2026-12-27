"""Small, transactional SQLite archive shared by the CLI, REST and MCP tools."""

from __future__ import annotations

import json
import hashlib
import math
import os
import re
import sqlite3
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from threading import Lock, get_ident
from typing import Callable, Iterable, Iterator
from urllib.parse import urlsplit
from weakref import finalize

from ._capture_io import current_write
from .crawl_contract import is_private
from .document_formats import BY_ENGINE
from .errors import CrawlerError
from .review_registry import annotate_reviewed_page, may_have_review_hold


_INSERT_PAGE = """
    INSERT INTO archive_pages
        (url, title, markdown, engine, published_at, payload, fetched_at)
    VALUES (?, ?, ?, ?, ?, ?, ?)
"""
_INSERT_FTS = "INSERT INTO archive_fts (url, title, markdown) VALUES (?, ?, ?)"
_LEGACY_NATURE_PREVIEW = re.compile(
    r"(?im)^\s*This is a preview of subscription content, "
    r"(?:access via your institution|\[access via your institution\]"
    r"\(https://wayf\.springernature\.com/[^\s]{1,4096}\))\.?\s*$")


def _legacy_nature_cache(page: dict) -> bool:
    parts = urlsplit(page.get("final_url") or page.get("url") or "")
    return ((parts.hostname or "").lower() in {"nature.com", "www.nature.com"}
            and parts.path.startswith("/articles/")
            and page.get("engine") not in {*BY_ENGINE, "jats"}
            and not page.get("scholarly_landing") and not page.get("content_scope")
            and not page.get("cache_revalidation")
            and bool(_LEGACY_NATURE_PREVIEW.search(page.get("markdown", ""))))


_HANGUL = re.compile("[\u1100-\u11ff\u3130-\u318f\ua960-\ua97f\uac00-\ud7af\ud7b0-\ud7ff]")
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_UNIT_KEY_RE = re.compile(r"[1-9][0-9]{0,3}")
_WORD_RE = re.compile(r"[^\W_]+", re.UNICODE)
_DIAERESIS_TERM_RE = re.compile(r"[A-Za-z]*[äëïöüÿÄËÏÖÜŸ][A-Za-z]*")
_WS_RE = re.compile(r"\s+")
_HAL_ID_RE = re.compile(r"\bhal\s+id\s*:")
_KOREAN_INFIX_TERM = re.compile("[가-힣]{3,32}")
_KOREAN_INFIX_TOKEN = re.compile("[가-힣]+")
_KOREAN_INFIX_VOCABULARY_LIMIT = 50_000
_KOREAN_INFIX_CHARACTER_LIMIT = 1_000_000
_KOREAN_INFIX_PER_TERM_LIMIT = 64
_KOREAN_INFIX_EXPANSION_LIMIT = 256
_KOREAN_INFIX_SECONDS = 0.35
_KOREAN_INFIX_VM_STEPS = 2_000_000
_KOREAN_INFIX_PROGRESS_INTERVAL = 1_000
_IDLE_CONNECTIONS = 8


def _allows_prefix(term: str) -> bool:
    """Short Latin words would match too broadly, but one Hangul syllable of
    stem plus a particle is already specific, so Hangul needs only 2 characters."""
    return len(term) >= (2 if _HANGUL.search(term) else 4)


def _split_diaeresis_fallback(terms: list[str]) -> tuple[str, re.Pattern] | None:
    """One narrowly observed spacing-accent form, without rewriting the archive.

    Unicode61 removes accents but tokenizes ``Schr¨ odinger`` as two words.
    NEAR supplies indexed candidates only; the literal stored form is verified
    separately because adjacency alone also matches legitimate separate words.
    """
    eligible = []
    for index, term in enumerate(terms):
        if (8 <= len(term) <= 64
                and _DIAERESIS_TERM_RE.fullmatch(term)):
            accent = next(i for i, char in enumerate(term) if not char.isascii())
            left = term[:accent]
            right = unicodedata.normalize("NFD", term[accent])[0] + term[accent + 1:]
            if len(left) >= 2 and len(right) >= 3:
                eligible.append((index, left, right))
    if len(eligible) != 1:
        return None
    index, left, right = eligible[0]
    expression = " AND ".join(
        f'NEAR("{left}" "{right}", 0)' if i == index else f'"{term}"'
        for i, term in enumerate(terms)
    )
    # Explicit ASCII case pairs keep Unicode word boundaries while avoiding
    # IGNORECASE's extra matches for dotted/dotless I, long s and Kelvin sign.
    def case_pairs(value):
        return "".join(f"[{char.lower()}{char.upper()}]" for char in value)

    pattern = re.compile(r"(?<!\w)" + case_pairs(left) + r"¨[ \t]{1,3}"
                         + case_pairs(right) + r"(?!\w)")
    return expression, pattern


def _archive_fetched_at(fetched_at: float | None) -> float:
    if fetched_at is None:
        fetched_at = time.time()
    if (isinstance(fetched_at, bool) or not isinstance(fetched_at, (int, float))
            or not math.isfinite(fetched_at) or fetched_at < 0):
        raise ValueError("fetched_at must be a finite non-negative timestamp.")
    return fetched_at


def _require_public(page: dict) -> None:
    if is_private(page):
        raise ValueError("로그인한 페이지는 보관함에 저장할 수 없습니다.")


def _archive_values(page: dict, fetched_at: float) -> tuple:
    _require_public(page)
    for field in ("url", "title", "markdown", "engine"):
        if not isinstance(page.get(field), str):
            raise ValueError(f"{field} must be a string.")
    if not page["url"].strip():
        raise ValueError("url must not be empty.")
    if not page["markdown"].strip():
        raise ValueError("Empty extracted text cannot be archived.")
    if page.get("published_at") is not None and not isinstance(page["published_at"], str):
        raise ValueError("published_at must be a string or None.")
    saved_page = dict(annotate_reviewed_page(page))
    saved_page.setdefault("published_at", None)
    saved_page["cached"] = False
    payload = json.dumps(saved_page, ensure_ascii=False, allow_nan=False)
    return (saved_page["url"], saved_page["title"], saved_page["markdown"],
            saved_page["engine"], saved_page["published_at"], payload, fetched_at)


def _archive_save_values(page, fetched_at, preserve_newer, expected_previous_payload_sha256):
    fetched_at = _archive_fetched_at(fetched_at)
    if not isinstance(preserve_newer, bool):
        raise ValueError("preserve_newer must be a boolean.")
    if expected_previous_payload_sha256 is not None and (
        not isinstance(expected_previous_payload_sha256, str)
        or not _SHA256_RE.fullmatch(expected_previous_payload_sha256)
    ):
        raise ValueError("expected_previous_payload_sha256 must be a SHA256 digest.")
    # Serialize before starting the transaction: unserializable metadata must
    # not leave a half-written page or its FTS record behind.
    return _archive_values(page, fetched_at)


def _document_content_changed(previous: dict, current: dict) -> bool:
    """Distinguish replaced text from added units and empty generated headings."""
    if previous.get("markdown") == current.get("markdown"):
        return False
    kind = BY_ENGINE.get(previous.get("engine"))
    if kind is None or not kind.select or previous.get("engine") != current.get("engine"):
        return True
    from .documents import document_index
    try:
        chapters = kind.select == "chapters"
        old_index = document_index(previous, chapters=chapters)
        new_index = document_index(current, chapters=chapters)
        if not old_index or not new_index or not old_index.keys() <= new_index.keys():
            return True
        for number, span in old_index.items():
            old = previous["markdown"][slice(*span)]
            new = current["markdown"][slice(*new_index[number])]
            if not chapters:
                prefix = f"## Page {number}\n\n"
                old, new = old.removeprefix(prefix), new.removeprefix(prefix)
            if old != new:
                return True
        return False
    except (KeyError, TypeError, ValueError, IndexError):
        # Without a reliable old index, preserve the earlier extraction rather
        # than assuming a changed representation added no new loss.
        return True


def _retain_document_history(previous: dict, current: dict, fetched_at: float) -> dict:
    """Carry document evidence through every save path under the writer lock."""
    old_original, new_original = previous.get("original") or {}, current.get("original") or {}
    if not (old_original or new_original or any(previous.get(key) for key in (
            "previous_originals", "document_captures", "page_revisions", "document_revisions"))):
        return current

    def union(old, new):
        result, seen = [], set()
        for item in [*(old or []), *(new or [])]:
            digest = hashlib.sha256(json.dumps(item, sort_keys=True, ensure_ascii=False,
                                               allow_nan=False).encode("utf-8")).hexdigest()
            if digest not in seen:
                result.append(item)
                seen.add(digest)
        return result

    current = dict(current)
    references = union(previous.get("previous_originals"), current.get("previous_originals"))
    captures = union(previous.get("document_captures"), current.get("document_captures"))
    same = old_original.get("sha256") == new_original.get("sha256")
    if not same:
        if old_original:
            references = union(references, [old_original])
        evidence = {key: value for key, value in previous.items() if key != "document_captures"}
        captures = union(captures, [{"capture": evidence, "fetched_at": fetched_at}])
    else:
        for key in ("page_revisions", "document_revisions"):
            history = union(previous.get(key), current.get(key))
            if history:
                current[key] = history
        if (old_original.get("sha256") and previous.get("markdown") != current.get("markdown")
                and (_document_content_changed(previous, current)
                     or (previous.get("quality") or {}).get("reviewed_extraction_findings"))):
            evidence = {key: value for key, value in previous.items()
                        if key not in {"document_revisions", "document_captures"}}
            current["document_revisions"] = union(current.get("document_revisions"), [evidence])
    if references or "previous_originals" in current:
        current["previous_originals"] = references[-10:]
    if captures:
        current["document_captures"] = captures
    return current


class _ImportFtsRows:
    """Keep actual FTS rowids from a snapshot acquired under the writer lock.

    The FTS table has no index on the address: finding one row reads them all.
    """

    def __init__(self):
        self.forget()

    def forget(self):
        self.snapshot = None
        self.rows = {}

    def for_url(self, connection, url):
        # Only commits of other connections change the version, so a snapshot
        # belongs to one connection whose own writes are entered into the map.
        snapshot = connection, connection.execute("PRAGMA data_version").fetchone()[0]
        if self.snapshot != snapshot:
            rows = {}
            for stored_url, rowid in connection.execute("SELECT url, rowid FROM archive_fts"):
                rows.setdefault(stored_url, []).append(rowid)
            self.rows = rows
            self.snapshot = snapshot
        return self.rows.get(url, ())


class NewerCapturePreserved(CrawlerError):
    """The requested acquisition did not become the current archive record."""

    code = "newer_capture_preserved"

    def __init__(self):
        super().__init__(f"{self.code}: a newer acquisition is already archived for this URL.")


def _newer_capture(prior, stamp, earlier_on_tie):
    # Only the row observed under BEGIN IMMEDIATE can confirm a clock tie.
    return prior["fetched_at"] > stamp or (earlier_on_tie and prior["fetched_at"] == stamp)


def _take_idle(idle: dict[bool, list[sqlite3.Connection]]) -> list[sqlite3.Connection]:
    taken = [connection for kept in idle.values() for connection in kept]
    for kept in idle.values():
        kept.clear()
    return taken


def _close_idle(idle):
    for connection in _take_idle(idle):
        connection.close()


class Archive:
    """Persist extracted pages and keep their FTS index in the same transaction.

    An instance may be used by any number of threads: each call has a connection
    to itself, and a few stay open for the next calls. An open connection keeps
    Windows from moving or deleting the file, so release them with close().
    The database should remain on one local filesystem; clients on other
    machines should call the server rather than synchronize this file.
    """

    def __init__(self, path: Path, *, fresh_stage: bool = False):
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fresh_stage = fresh_stage
        self._writer = Lock()
        self._pool = Lock()
        self._writing = None  # the thread that has the writer lock
        self._fts = _ImportFtsRows()
        # The writing connection is lent to nobody else: its map must see every commit.
        self._idle: dict[bool, list[sqlite3.Connection]] = {True: [], False: []}
        # A connection refers to itself, so without this it would outlive the archive.
        finalize(self, _close_idle, self._idle)
        self._file_state = None  # the file that the idle connections were opened on
        # A stage is handed over as a file: nothing may hold it between calls.
        self._keep = 0 if fresh_stage else _IDLE_CONNECTIONS
        if fresh_stage:
            # Reserve a new artifact without opening or changing any existing DB.
            with self.path.open("xb"):
                pass
        with self._connect() as connection:
            if fresh_stage:
                mode = connection.execute("PRAGMA journal_mode = DELETE").fetchone()[0]
                if mode != "delete":
                    raise RuntimeError("Fresh stage requires DELETE journal mode.")
            else:
                connection.execute("PRAGMA journal_mode = WAL")
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS archive_pages (
                    url TEXT PRIMARY KEY NOT NULL,
                    title TEXT NOT NULL,
                    markdown TEXT NOT NULL,
                    engine TEXT NOT NULL,
                    published_at TEXT,
                    payload TEXT NOT NULL,
                    fetched_at REAL NOT NULL
                );
                CREATE VIRTUAL TABLE IF NOT EXISTS archive_fts USING fts5(
                    url UNINDEXED,
                    title,
                    markdown,
                    tokenize = 'unicode61'
                );
                """
            )

    def close(self) -> None:
        """Release the file. A running call closes its own connection when it ends.

        A later call still works, but it leaves nothing open.
        """
        with self._pool:
            self._keep = 0
            _close_idle(self._idle)

    def _stat(self) -> tuple | None:
        # SQLite cannot see that the file under an open connection was replaced
        # or overwritten by something else.
        try:
            stat = os.stat(self.path)
        except OSError:
            return None
        return stat.st_dev, stat.st_ino, stat.st_size, stat.st_mtime_ns

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        """Lend one connection to one call, as a transaction if the call begins one."""
        write = current_write.get()
        # Only interactive captures have a short busy wait for another process.
        timeout = min(0.25, write.remaining()) if write else 15.0
        writing = self._writing == get_ident()
        kept, state, stale = self._idle[writing], self._stat(), []
        with self._pool:
            if state != self._file_state:
                stale, self._file_state = _take_idle(self._idle), state
            connection = kept.pop() if kept else None
        for old in stale:
            old.close()
        connection = connection or sqlite3.connect(self.path, check_same_thread=False)
        try:
            connection.row_factory, connection.text_factory = sqlite3.Row, str
            connection.execute(f"PRAGMA busy_timeout = {int(timeout * 1000)}")
            with connection:
                yield connection
                if write and connection.in_transaction:
                    write.publish()  # raising here rolls back both page and FTS
            # After any error the connection is closed instead: it may be damaged
            # or have an unfinished cursor that pins an old snapshot.
            with self._pool:
                if writing:  # a commit may have moved the log into the file
                    self._file_state = state = self._stat()
                if state == self._file_state and len(kept) < self._keep:
                    kept.append(connection)
                    connection = None
        finally:
            if connection is not None:
                connection.close()

    @contextmanager
    def _write(self) -> Iterator[sqlite3.Connection]:
        """One writing transaction at a time.

        SQLite only polls for its writer lock, so among many threads one could
        lose every try. They queue here, an interactive capture for as long as
        it may take at all, and SQLite decides between processes only.
        """
        write = current_write.get()
        if not self._writer.acquire(timeout=write.remaining() if write else 15.0):
            error = sqlite3.OperationalError("database is locked")
            error.sqlite_errorcode, error.sqlite_errorname = sqlite3.SQLITE_BUSY, "SQLITE_BUSY"
            raise error
        try:
            self._writing = get_ident()
            with self._connect() as connection:
                connection.execute("BEGIN IMMEDIATE")
                yield connection
        except BaseException:
            self._fts.forget()  # it may hold rows that were rolled back
            raise
        finally:
            self._writing = None
            self._writer.release()

    def _store(self, connection, values, preserve_newer, expected_previous_payload_sha256=None, **options) -> bool:
        """Save inside _write(), which forgets the map if the commit fails."""
        accepted, rowid = self._save_values(connection, values, preserve_newer, expected_previous_payload_sha256,
                                            fts=self._fts, **options)
        if rowid is not None:
            self._fts.rows[values[0]] = [rowid]
        return accepted

    def get(self, url: str, ttl_seconds: float) -> dict | None:
        """Return a fresh page; zero TTL explicitly bypasses the cache."""
        if not math.isfinite(ttl_seconds) or ttl_seconds < 0:
            raise ValueError("ttl_seconds must be a finite non-negative number.")
        if ttl_seconds == 0:
            return None
        with self._connect() as connection:
            connection.text_factory = self._archive_text
            row = connection.execute(
                "SELECT payload, fetched_at FROM archive_pages WHERE url = ?", (url,)
            ).fetchone()
        return self._page_from_row(row, ttl_seconds)

    @staticmethod
    def _archive_text(raw: bytes) -> str | None:
        # SQLite normally aborts the entire cursor on invalid UTF-8. Reject
        # malformed payloads or timestamps individually, including batch reads.
        try:
            return raw.decode("utf-8")
        except UnicodeDecodeError:
            return None

    @staticmethod
    def _page_from_row(row: sqlite3.Row | None, ttl_seconds: float) -> dict | None:
        """Apply the same freshness check and review overlay to an existing snapshot."""
        if row is None:
            return None
        stamp = row["fetched_at"]
        if not isinstance(stamp, (int, float)) or not math.isfinite(stamp):
            raise ValueError("Invalid archive timestamp.")
        if time.time() - stamp >= ttl_seconds:
            return None
        if row["payload"] is None:
            raise ValueError("Invalid archive payload.")
        page = json.loads(row["payload"])
        if not isinstance(page, dict) or not isinstance(page.get("markdown"), str):
            raise ValueError("Invalid archived Markdown.")
        page = annotate_reviewed_page(page)
        page["cached"] = True
        return page

    def save_visual_pdf(self, capture: dict, *, fetched_at: float) -> None:
        """Record a raw acquisition without creating or changing an extracted page."""
        _require_public(capture)
        stamp = _archive_fetched_at(fetched_at)
        payload = json.dumps(capture, ensure_ascii=False, allow_nan=False)
        with self._write() as connection:
            url = capture["url"]
            if connection.execute("SELECT 1 FROM archive_pages WHERE url=?", (url,)).fetchone():
                raise ValueError("An archived extraction already exists for this URL.")
            # Optional and append-only. Do not migrate existing installations on startup.
            connection.execute("""
                CREATE TABLE IF NOT EXISTS archive_pdf_visual (
                    url TEXT NOT NULL, fetched_at REAL NOT NULL, payload TEXT NOT NULL,
                    PRIMARY KEY (url, fetched_at))
            """)
            connection.execute("INSERT INTO archive_pdf_visual VALUES (?,?,?)", (url, stamp, payload))

    def get_visual_pdf(self, url: str) -> dict | None:
        """Only the latest raw-only acquisition is eligible, until a body exists."""
        with self._connect() as connection:
            if not connection.execute(
                    "SELECT 1 FROM sqlite_schema WHERE type='table' AND name='archive_pdf_visual'").fetchone():
                return None
            row = connection.execute("""
                SELECT payload FROM archive_pdf_visual WHERE url=?
                AND NOT EXISTS (SELECT 1 FROM archive_pages WHERE url=?)
                ORDER BY fetched_at DESC LIMIT 1
            """, (url, url)).fetchone()
        return json.loads(row["payload"]) if row else None

    def save(self, page: dict, *, fetched_at: float | None = None,
             preserve_newer: bool = False,
             expected_previous_payload_sha256: str | None = None) -> bool:
        """Save text and FTS atomically; replay can preserve original fetch time.

        Set preserve_newer for imports to leave a newer live capture untouched.
        A caller that verified an old extraction belongs to the same capture
        can supply its stored payload digest for an atomic compare-and-swap.
        An import of the exact stored page and matching index entry is a no-op.
        True confirms the record is stored. False means the newer guard kept
        the existing capture.
        """
        values = _archive_save_values(page, fetched_at, preserve_newer, expected_previous_payload_sha256)
        with self._write() as connection:
            return self._store(connection, values, preserve_newer, expected_previous_payload_sha256)

    def save_capture(self, page: dict, *, fetched_at: float, require_current: bool = False,
                     earlier_on_tie: bool = False) -> dict:
        """Store a fresh capture, retaining legacy evidence from the latest row.

        TTL controls reuse, never evidence retention. Read, history merge, page
        and FTS writes all share the writer lock, including concurrent refreshes.
        Return the current row. Acquisition-specific callers use require_current
        to avoid attributing a newer row to an older response.
        """
        values = _archive_save_values(page, fetched_at, True, None)
        with self._write() as connection:
            accepted = self._store(connection, values, True, revalidate_legacy=True, earlier_on_tie=earlier_on_tie)
            if not accepted and require_current:
                raise NewerCapturePreserved()
            saved = connection.execute("SELECT payload FROM archive_pages WHERE url = ?",
                                       (values[0],)).fetchone()
            return json.loads(saved["payload"])

    def merge_document_window(self, page: dict, *, fetched_at: float | None = None,
                              require_current: bool = False, earlier_on_tie: bool = False) -> dict:
        """Merge one same-original extraction under the archive writer lock.

        The existing acquisition timestamp survives a cache-only extraction.
        Changed originals start independent captures; previous evidence remains.
        A late window from identical bytes may add missing units, but cannot
        replace existing units or take ownership of acquisition metadata.
        """
        from .document_base import first_run
        from .documents import (DocumentParseError, indexed_blocks, document_index,
                                _pdf_quality_signals, _pdf_math_glyph_diagnostic,
                                _pdf_statistical_glyph_diagnostic, _pdf_text_metrics)
        from .pdf_reading import merged_reading

        _require_public(page)
        original = page.get("original") or {}
        digest = original.get("sha256")
        if not isinstance(digest, str) or not _SHA256_RE.fullmatch(digest):
            raise ValueError("Document window requires a valid original SHA256.")
        index_key = "page_index" if "page_index" in page else "chapter_index"
        count_key = "page_count" if index_key == "page_index" else "chapter_count"
        kind = "Page" if index_key == "page_index" else "Chapter"
        total = page.get(count_key)
        if type(total) is not int or not 1 <= total <= 3000:
            raise ValueError("Document window requires a valid unit count.")

        def blocks_from(payload):
            index = document_index(payload, chapters=kind == "Chapter")
            text = payload.get("markdown")
            if not isinstance(index, dict) or not index or not isinstance(text, str):
                raise ValueError("Document window requires indexed Markdown.")
            blocks = {}
            for key, span in index.items():
                if (not isinstance(key, str) or not _UNIT_KEY_RE.fullmatch(key)
                        or not 1 <= int(key) <= total or not isinstance(span, list) or len(span) != 2
                        or any(type(value) is not int for value in span)
                        or not 0 <= span[0] <= span[1] <= len(text)):
                    raise ValueError("Invalid document block index.")
                blocks[key] = text[span[0]:span[1]] or f"## {kind} {int(key)}\n\n"
            return blocks

        incoming, reading = blocks_from(page), page
        with self._write() as connection:
            prior = connection.execute("SELECT payload, fetched_at FROM archive_pages WHERE url = ?",
                                       (page.get("url"),)).fetchone()
            previous = json.loads(prior["payload"]) if prior else None
            same = bool(previous and (previous.get("original") or {}).get("sha256") == digest)
            if previous and not same and fetched_at is None:
                raise DocumentParseError(
                    "original_capture_changed: cached extraction cannot replace a newer original; retry the read.", code="unsupported")
            timestamp = _archive_fetched_at(prior["fetched_at"] if same and fetched_at is None else fetched_at)
            delayed = prior is not None and _newer_capture(prior, timestamp, earlier_on_tie)
            revisions = list(previous.get("page_revisions", [])) if same else []
            blocks = {}
            if same:
                if previous.get(count_key) != total:
                    raise DocumentParseError("original_structure_conflict: same original has a changed unit count.",
                        code="unsupported")
                blocks = blocks_from(previous)
            if delayed:
                incoming = {key: value for key, value in incoming.items() if key not in blocks}
                if not same or not incoming:
                    if require_current:
                        raise NewerCapturePreserved()
                    return previous
                timestamp = prior["fetched_at"]
                records_key, unit_key = (("page_text_metrics", "page_number") if kind == "Page"
                                         else ("chapters", "number"))
                page = previous | {
                    "windows": page.get("windows", []),
                    records_key: [item for item in page.get(records_key, []) if str(item[unit_key]) in incoming],
                }
            merged = dict(previous) | page if same else dict(page)
            # What another window says about its own pages stays true.
            merged = {key: value for key, value in merged.items() if key not in {"ocr", "pdf_modes"}} | merged_reading(
                previous if same else None, reading, map(int, incoming))
            if same:
                for number, block in incoming.items():
                    if number in blocks and blocks[number] != block:
                        revisions.append({"unit": kind.lower(), "number": int(number),
                                          "previous_markdown": blocks[number],
                                          "previous_sha256": hashlib.sha256(blocks[number].encode("utf-8")).hexdigest(),
                                          "replacement_sha256": hashlib.sha256(block.encode("utf-8")).hexdigest(),
                                          "reprocessed_at": time.time()})
            blocks.update(incoming)
            merged["markdown"], merged[index_key] = indexed_blocks(blocks, total, kind=kind)
            merged["page_revisions"] = revisions
            merged["windows"] = list(dict.fromkeys([*(previous.get("windows", []) if same else []),
                                                    *page.get("windows", [])]))
            complete = len(blocks) == total
            merged["coverage"] = {"status": "complete" if complete else "partial", "extracted": len(blocks),
                                  "total": total, "ratio": round(len(blocks) / total, 6)}
            missing = [number for number in range(1, total + 1) if str(number) not in blocks]
            next_key = "next_pages" if kind == "Page" else "next_chapters"
            if missing:
                merged[next_key] = first_run(missing)
                merged["full_text"] = False
            else:
                merged[next_key] = None
                # Complete coverage does not establish body or character fidelity.
                if merged.get("full_text") is False and not (merged.get("quality") or {}).get("body_usable_reasons"):
                    merged.pop("full_text", None)
            if kind == "Page":
                metrics = {item["page_number"]: item for item in (previous.get("page_text_metrics", []) if same else [])}
                metrics.update({item["page_number"]: item for item in page.get("page_text_metrics", [])})
                for key, block in blocks.items():
                    number = int(key)
                    if number not in metrics or (key in incoming and not any(
                            item.get("page_number") == number for item in page.get("page_text_metrics", []))):
                        prefix = f"## Page {number}\n\n"
                        text = block[len(prefix):] if block.startswith(prefix) else block
                        item = _pdf_text_metrics(text)
                        item.update(page_number=number, signal_codes=_pdf_quality_signals(item, per_page=True))
                        metrics[number] = item
                merged["page_text_metrics"] = [metrics[key] for key in sorted(metrics)]
                quality = dict(page.get("quality") or {})
                if merged["markdown"] != page["markdown"]:
                    findings = quality.pop("reviewed_extraction_findings", [])
                    quality.pop("resolved_extraction_findings", None)
                    reviewed_reasons = {item.get("reason") for item in findings if isinstance(item, dict)}
                    merged["warnings"] = [warning for warning in merged.get("warnings", []) if warning not in reviewed_reasons]
                sums = {}
                for item in metrics.values():
                    for key, value in item.items():
                        if key != "page_number" and type(value) is int:
                            sums[key] = sums.get(key, 0) + value
                for key in ("replacement_characters", "control_characters", "glyph_name_characters",
                            "dingbat_characters", "mixed_dingbat_run_characters"):
                    sums[key.removesuffix("s") + "_ratio"] = round(sums.get(key, 0) / max(sums.get("text_characters", 0), 1), 6)
                reasons = _pdf_quality_signals(sums, per_page=False)
                for item in metrics.values():
                    reasons.extend(reason for reason in item.get("signal_codes", []) if reason not in reasons)
                empty = [number for number, item in metrics.items() if not item.get("text_characters")]
                cover = _WS_RE.sub(" ", blocks.get("1", "")).casefold()
                cover_only = (len(metrics) > 1 and len(metrics) - len(empty) == 1
                              and "to cite this version" in cover and _HAL_ID_RE.search(cover))
                if cover_only:
                    reasons.insert(0, "cover_metadata_only")
                for key, diagnostic in (("math_glyph_name_diagnostic", _pdf_math_glyph_diagnostic),
                                        ("statistical_glyph_name_diagnostic", _pdf_statistical_glyph_diagnostic)):
                    quality.pop(key, None)
                    value = diagnostic(list(metrics.values()))
                    if value:
                        quality[key] = value
                quality.pop("legacy_font_encoding_diagnostic", None)
                legacy = [number for number, item in metrics.items()
                          if "repeated_legacy_font_encoding" in item.get("signal_codes", [])]
                if legacy:
                    quality["legacy_font_encoding_diagnostic"] = {"pages": sorted(legacy), "repair_applied": False}
                quality.pop("split_diaeresis_diagnostic", None)
                split = [number for number, item in metrics.items() if item.get("split_diaeresis_words")]
                if split:
                    quality["split_diaeresis_diagnostic"] = {"pages": sorted(split), "repair_applied": False}
                quality.update(text_metrics=sums, body_usable=False if reasons else None,
                               body_usable_reasons=reasons, empty_text_pages=sorted(empty),
                               text_page_count=len(metrics) - len(empty),
                               text_page_coverage_ratio=round((len(metrics) - len(empty)) / max(len(metrics), 1), 6),
                               document_coverage_ratio=round(len(blocks) / total, 6))
                merged["quality"] = quality
                merged["content_scope"] = ("cover_metadata_only" if cover_only else
                                           "suspect_text_extraction" if reasons else "pdf_text_unverified")
                if reasons:
                    merged["full_text"] = False
                    warning = "One or more extracted pages have text-quality signals; compare the original before using this as full text."
                    merged["warnings"] = list(dict.fromkeys([*merged.get("warnings", []), warning]))
            if kind == "Chapter":
                records = {item["number"]: item for item in (previous.get("chapters", []) if same else [])}
                records.update({item["number"]: item for item in page.get("chapters", [])})
                merged["chapters"] = [records[number] for number in sorted(records)]
            # New units retain their evidence in the merged blocks themselves.
            # Snapshot only replaced content or a prior hash-bound review that
            # no longer applies; ordinary additive windows must remain linear.
            history = list(previous.get("document_revisions", [])) if same else []
            changed_units = same and len(revisions) > len(previous.get("page_revisions", []))
            retired_review = same and (previous.get("quality") or {}).get("reviewed_extraction_findings") and not (
                merged.get("quality") or {}).get("reviewed_extraction_findings")
            if same and previous["markdown"] != merged["markdown"] and (changed_units or retired_review):
                history.append({key: value for key, value in previous.items()
                                if key not in {"document_revisions", "document_captures"}})
            if history:
                merged["document_revisions"] = history
            merged["capture_id"] = (previous.get("capture_id") if same else None) or hashlib.sha256(
                (digest + ":" + str(timestamp)).encode("ascii")).hexdigest()
            merged["raw_sha256"] = digest
            merged["extraction_revision_sha256"] = hashlib.sha256(merged["markdown"].encode("utf-8")).hexdigest()
            if isinstance(merged.get("devdocs"), dict):
                merged["devdocs"] = dict(merged["devdocs"])
                merged["devdocs"]["content_sha256"] = merged["extraction_revision_sha256"]
            if same:
                merged["reprocessed_at"] = time.time()
                if fetched_at is None and "fetched_at" in previous:
                    merged["fetched_at"] = previous["fetched_at"]
            values = _archive_save_values(merged, timestamp, True, None)
            self._store(connection, values, True, revalidate_legacy=True)
            saved = connection.execute("SELECT payload FROM archive_pages WHERE url = ?", (page["url"],)).fetchone()
        # Commit any additive units first. The older acquisition still cannot
        # claim the current title, timestamp, redirect or archive hints.
        if delayed and require_current:
            raise NewerCapturePreserved()
        return json.loads(saved["payload"])

    @contextmanager
    def import_writer(self) -> Iterator[Callable[..., bool]]:
        """Reuse a connection during one reviewed import, with a commit per page.

        The standard archive schema has no custom triggers that change FTS
        entries from this connection outside the shared save path.
        """
        with self._connect() as connection:
            fts = _ImportFtsRows()

            def save(page, *, fetched_at, expected_previous_payload_sha256=None):
                try:
                    values = _archive_save_values(page, fetched_at, True, expected_previous_payload_sha256)
                    with connection:
                        accepted, rowid = self._save_values(
                            connection, values, True, expected_previous_payload_sha256, fts=fts,
                        )
                    if rowid is not None:
                        fts.rows[values[0]] = [rowid]
                    return accepted
                except BaseException:
                    # A commit may already be durable even though Python did
                    # not publish its rowid. Own commits do not change data_version.
                    fts.forget()
                    raise

            yield save

    @staticmethod
    def _save_values(connection, values, preserve_newer, expected_previous_payload_sha256, *,
                     fts=None, revalidate_legacy=False, earlier_on_tie=False):
        url = values[0]
        # Ordinary saves and imports must retain an already preserved capture
        # just as fresh network reads do. Never merge a stale pre-lock snapshot.
        if not connection.in_transaction:
            connection.execute("BEGIN IMMEDIATE")
        prior = connection.execute(
            """SELECT url, title, markdown, engine, published_at, payload, fetched_at
               FROM archive_pages WHERE url = ?""", (url,),
        ).fetchone()
        if prior is not None:
            if preserve_newer and not expected_previous_payload_sha256 and _newer_capture(prior, values[6], earlier_on_tie):
                return False, None
            previous = json.loads(prior["payload"])
            decoded_current = json.loads(values[5])
            current = _retain_document_history(previous, decoded_current, prior["fetched_at"])
            history = previous.get("cache_revalidation")
            if not history and revalidate_legacy and _legacy_nature_cache(previous):
                history = {"reason": "legacy_nature_preview_ui", "status": "refetched_and_classified",
                           "previous_capture": previous, "previous_fetched_at": prior["fetched_at"],
                           "bibliographic_metadata_verified": False}
            if history:
                current = dict(current) if current is decoded_current else current
                current["cache_revalidation"] = history
            if current is not decoded_current or history:
                values = values[:5] + (json.dumps(current, ensure_ascii=False, allow_nan=False), values[6])
        rowids = None if fts is None else fts.for_url(connection, url)
        if preserve_newer:
            # Keep the equality decision and any repair under the same
            # writer lock as the freshness and compare-and-swap checks.
            if prior is not None and tuple(prior) == values:
                if rowids is None:
                    entries = connection.execute(
                        "SELECT url, title, markdown FROM archive_fts WHERE url = ? LIMIT 2",
                        (url,),
                    ).fetchall()
                elif len(rowids) == 1:
                    entries = connection.execute(
                        "SELECT url, title, markdown FROM archive_fts WHERE rowid = ?",
                        (rowids[0],),
                    ).fetchall()
                else:
                    entries = ()
                if len(entries) == 1 and tuple(entries[0]) == values[:3]:
                    return True, None
        expected_payload = None
        if expected_previous_payload_sha256:
            if prior and hashlib.sha256(prior["payload"].encode("utf-8")).hexdigest() == expected_previous_payload_sha256:
                expected_payload = prior["payload"]
        written = connection.execute(
            _INSERT_PAGE + """
            ON CONFLICT(url) DO UPDATE SET
                title = excluded.title,
                markdown = excluded.markdown,
                engine = excluded.engine,
                published_at = excluded.published_at,
                payload = excluded.payload,
                fetched_at = excluded.fetched_at
            WHERE ? = 0 OR archive_pages.fetched_at <= excluded.fetched_at
                OR (? IS NOT NULL AND archive_pages.payload = ?)
            """,
            values + (int(preserve_newer), expected_payload, expected_payload),
        )
        if not written.rowcount:
            return False, None
        if rowids is None:
            connection.execute("DELETE FROM archive_fts WHERE url = ?", (url,))
        elif rowids:
            deleted = connection.executemany(
                "DELETE FROM archive_fts WHERE rowid = ? AND url = ?", ((rowid, url) for rowid in rowids),
            )
            if deleted.rowcount != len(rowids):
                raise RuntimeError("The FTS map no longer matches the archive.")
        inserted = connection.execute(_INSERT_FTS, values[:3])
        if fts is None:
            return True, None
        rowid = inserted.lastrowid
        if connection.execute("SELECT 1 FROM archive_fts WHERE rowid = ? AND url = ?", (rowid, url)).fetchone() is None:
            raise RuntimeError("The archive could not verify its new FTS row.")
        return True, rowid

    def populate_empty(self, pages: Iterable[tuple[dict, float]]) -> int:
        """Stream unique reviewed pages into an empty staging archive atomically.

        A duplicate URL, invalid page or failing input rolls back the entire
        batch. The writer lock covers the mode and empty-index checks and inserts.
        A fresh stage retains DELETE journaling when this transaction finishes.
        """
        count = 0
        with self._write() as connection:
            if self._fresh_stage and connection.execute("PRAGMA journal_mode").fetchone()[0] != "delete":
                raise RuntimeError("Fresh stage journal mode changed before materialization.")
            if (connection.execute("SELECT 1 FROM archive_pages LIMIT 1").fetchone() is not None
                    or connection.execute("SELECT 1 FROM archive_fts LIMIT 1").fetchone() is not None):
                raise ValueError("Bulk staging requires an empty page table and FTS index.")
            for page, fetched_at in pages:
                values = _archive_values(page, _archive_fetched_at(fetched_at))
                connection.execute(_INSERT_PAGE, values)
                connection.execute(_INSERT_FTS, values[:3])
                count += 1
        return count

    def search(self, query: str, limit: int = 10) -> list[dict]:
        """Search literal words with AND semantics, never raw FTS query syntax.

        The index keeps Korean particles and endings attached to words (the
        `unicode61` tokenizer does not split them), so a search runs in two
        phases. Phase 1 matches whole words and tags results `"match": "exact"`.
        If that leaves room under `limit`, phase 2 retries with prefix matching
        for terms that are long enough (any Hangul term of 2+ characters,
        otherwise 4+ characters) so `전두엽` finds `전두엽이` and `researcher`
        finds `Researchers`. Those extra results come after all exact ones,
        never repeat a URL, and are tagged `"match": "prefix"`.

        A bounded Korean compound fallback expands modern Hangul terms of
        3--32 syllables using only the first 50,000 Hangul-leading terms of the
        existing FTS vocabulary in lexicographic order. Later vocabulary can be
        missed, and other work budgets can stop this ordered scan sooner.
        It adds ``infix`` results after exact/prefix results, preserving every
        query term. This aid is incomplete and reports its limits per hit; it
        does not scan document bodies or create a persistent index.

        A final bounded, indexed fallback handles a single long Latin word
        whose diaeresis was extracted as a spacing accent and word break. Only
        candidates with that literal stored pattern get ``split_diaeresis``.
        This search aid does not establish character fidelity or repair text.
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            raise ValueError("limit must be an integer from 1 to 50.")
        if not isinstance(query, str) or len(query) > 512:
            raise ValueError("query must be a string with at most 512 characters.")
        terms = _WORD_RE.findall(unicodedata.normalize("NFC", query))
        if not terms:
            return []
        if len(terms) > 32:
            raise ValueError("query must contain at most 32 words.")
        # Quotes neutralize FTS operators (OR, NEAR, NOT, etc.). Removing
        # punctuation before quoting also makes arbitrary user prose safe.
        quoted = ['"' + term.replace('"', '""') + '"' for term in terms]
        with self._connect() as connection:
            # Keep snippets and any later review lookup on the same revision.
            connection.execute("BEGIN")
            results = self._search_rows(connection, " AND ".join(quoted), limit, (), "exact")
            if len(results) < limit and any(_allows_prefix(term) for term in terms):
                # The star is appended by code outside the quotes, so user input
                # can never contribute a `*` or any other FTS operator.
                expression = " AND ".join(
                    f"{phrase}*" if _allows_prefix(term) else phrase
                    for term, phrase in zip(terms, quoted)
                )
                results += self._search_rows(
                    connection, expression, limit - len(results),
                    tuple(result["url"] for result in results), "prefix",
                )
            if len(results) < limit and any(_KOREAN_INFIX_TERM.fullmatch(term) for term in terms):
                extra, details = self._korean_infix_rows(
                    connection, terms, quoted, limit - len(results),
                    tuple(result["url"] for result in results),
                )
                results += extra
                for result in results:
                    result["match_details"] = {"infix_search": details}
            fallback = _split_diaeresis_fallback(terms)
            if len(results) < limit and fallback is not None:
                expression, pattern = fallback
                urls = self._split_diaeresis_candidates(connection, expression, pattern)
                if urls:
                    results += self._search_rows(
                        connection, expression, limit - len(results),
                        tuple(result["url"] for result in results), "split_diaeresis",
                        include_urls=urls,
                    )
        return results

    @classmethod
    def _korean_infix_rows(cls, connection, terms, quoted, limit, exclude_urls):
        """Expand indexed vocabulary only, with independent work budgets.

        The TEMP virtual table references main's existing unicode61 index. Its
        creation works on a read-only main DB and never migrates archive data.
        Alphabetic bounds skip non-Hangul-leading vocabulary; mixed-script
        tokens and compounds over 64 syllables are deliberately unsupported.
        The deadline/progress handler is cooperative, not a hard realtime bound.
        """
        eligible = list(dict.fromkeys(term for term in terms if _KOREAN_INFIX_TERM.fullmatch(term)))
        expanded = {term: [] for term in eligible}
        details = {
            "status": "bounded", "bounded": True, "complete": False,
            "vocabulary_order": "lexicographic", "examined_through": None,
            "note": (f"Only the first {_KOREAN_INFIX_VOCABULARY_LIMIT:,} Hangul-leading "
                     "indexed vocabulary terms in lexicographic order are examined; "
                     "other work budgets can stop earlier. Later terms can be missed."),
            "vocabulary_terms_examined": 0, "expanded_term_count": 0,
            "stopped_by": [],
            "limits": {"vocabulary_terms": _KOREAN_INFIX_VOCABULARY_LIMIT,
                       "vocabulary_characters": _KOREAN_INFIX_CHARACTER_LIMIT,
                       "expansions_per_term": _KOREAN_INFIX_PER_TERM_LIMIT,
                       "total_expansions": _KOREAN_INFIX_EXPANSION_LIMIT,
                       "seconds": _KOREAN_INFIX_SECONDS,
                       "vm_steps": _KOREAN_INFIX_VM_STEPS},
        }
        deadline = time.monotonic() + _KOREAN_INFIX_SECONDS
        vm_steps = 0

        def stopped(reason):
            if reason not in details["stopped_by"]:
                details["stopped_by"].append(reason)

        def progress():
            nonlocal vm_steps
            vm_steps += _KOREAN_INFIX_PROGRESS_INTERVAL
            if vm_steps >= _KOREAN_INFIX_VM_STEPS:
                stopped("vm_steps")
                return 1
            if time.monotonic() >= deadline:
                stopped("deadline")
                return 1
            return 0

        connection.set_progress_handler(progress, _KOREAN_INFIX_PROGRESS_INTERVAL)
        try:
            try:
                connection.execute(
                    "CREATE VIRTUAL TABLE IF NOT EXISTS temp.archive_infix_vocab "
                    "USING fts5vocab(main, archive_fts, 'row')"
                )
            except sqlite3.OperationalError as error:
                if "no such module: fts5vocab" not in str(error).lower():
                    raise
                details["status"] = "unavailable"
                return [], details
            cursor = connection.execute(
                "SELECT term FROM temp.archive_infix_vocab "
                "WHERE term >= ? AND term < ? ORDER BY term LIMIT ?",
                ("가", "힤", _KOREAN_INFIX_VOCABULARY_LIMIT + 1),
            )
            characters = 0
            match_token = _KOREAN_INFIX_TOKEN.fullmatch
            expansions_by_term = expanded.items()
            try:
                for row in cursor:
                    if time.monotonic() >= deadline:
                        stopped("deadline")
                        break
                    if details["vocabulary_terms_examined"] >= _KOREAN_INFIX_VOCABULARY_LIMIT:
                        stopped("vocabulary_terms")
                        break
                    token = row[0]
                    token_length = len(token)
                    if characters + token_length > _KOREAN_INFIX_CHARACTER_LIMIT:
                        stopped("vocabulary_characters")
                        break
                    details["vocabulary_terms_examined"] += 1
                    details["examined_through"] = token
                    characters += token_length
                    if not 3 <= token_length <= 64 or not match_token(token):
                        continue
                    for term, alternatives in expansions_by_term:
                        if token.find(term) <= 0:
                            continue
                        if len(alternatives) >= _KOREAN_INFIX_PER_TERM_LIMIT:
                            stopped("expansions_per_term")
                            continue
                        if details["expanded_term_count"] >= _KOREAN_INFIX_EXPANSION_LIMIT:
                            stopped("total_expansions")
                            break
                        alternatives.append(token)
                        details["expanded_term_count"] += 1
                    if details["expanded_term_count"] >= _KOREAN_INFIX_EXPANSION_LIMIT:
                        stopped("total_expansions")
                        break
            finally:
                cursor.close()
            if not details["expanded_term_count"] or "deadline" in details["stopped_by"]:
                return [], details
            groups = []
            for term, phrase in zip(terms, quoted):
                alternatives = [f"{phrase}*" if _allows_prefix(term) else phrase]
                alternatives += ['"' + token.replace('"', '""') + '"'
                                 for token in expanded.get(term, ())]
                groups.append("(" + " OR ".join(alternatives) + ")")
            rows = cls._search_rows(connection, " AND ".join(groups), limit, exclude_urls, "infix")
            return rows, details
        except sqlite3.OperationalError as error:
            if getattr(error, "sqlite_errorcode", None) != sqlite3.SQLITE_INTERRUPT or not details["stopped_by"]:
                raise
            details["status"] = "interrupted"
            return [], details
        finally:
            connection.set_progress_handler(None, 0)

    @staticmethod
    def _split_diaeresis_candidates(connection, expression, pattern):
        # Stream at most 200 indexed candidates, reviewing at most 1M characters
        # total and 64K body/4K title characters per row. A late match can be
        # missed; never scan every archived document or materialize 200 bodies.
        rows = connection.execute(
            """SELECT p.url, substr(p.title, 1, 4096) AS title,
                substr(p.markdown, 1, 65536) AS markdown
            FROM archive_fts JOIN archive_pages AS p ON p.url = archive_fts.url
            WHERE archive_fts MATCH ?
            ORDER BY bm25(archive_fts, 0.0, 5.0, 1.0), p.url LIMIT 200""",
            (expression,),
        )
        urls = []
        remaining = 1_000_000
        try:
            for row in rows:
                size = len(row["title"]) + len(row["markdown"])
                if size > remaining:
                    break
                remaining -= size
                if pattern.search(row["title"]) or pattern.search(row["markdown"]):
                    urls.append(row["url"])
        finally:
            rows.close()
        return tuple(urls)

    @staticmethod
    def _search_rows(connection, expression, limit, exclude_urls, match, *, include_urls=()):
        exclusion = ""
        if exclude_urls:
            exclusion = f"AND archive_fts.url NOT IN ({','.join('?' * len(exclude_urls))})"
        inclusion = ""
        if include_urls:
            inclusion = f"AND archive_fts.url IN ({','.join('?' * len(include_urls))})"
        rows = connection.execute(
            f"""
            SELECT p.url, p.title, p.published_at, p.engine,
                json_extract(p.payload, '$.final_url') AS final_url,
                json_extract(p.payload, '$.title_provenance') AS title_provenance,
                json_extract(p.payload, '$.quality') AS quality_json,
                json_extract(p.payload, '$.warnings') AS warnings_json,
                snippet(archive_fts, 2, '[', ']', '…', 32) AS excerpt
            FROM archive_fts
            JOIN archive_pages AS p ON p.url = archive_fts.url
            WHERE archive_fts MATCH ? {exclusion} {inclusion}
            ORDER BY bm25(archive_fts, 0.0, 5.0, 1.0), p.url
            LIMIT ?
            """,
            (expression, *exclude_urls, *include_urls, limit),
        ).fetchall()
        results = []
        for row in rows:
            result = dict(row)
            result["quality"] = json.loads(result.pop("quality_json") or "null")
            result["warnings"] = json.loads(result.pop("warnings_json") or "[]")
            # A review can postdate the archive. Load the full text only for
            # hits at registered addresses, without modifying the FTS index.
            if may_have_review_hold(result["url"], result.pop("final_url")):
                stored = connection.execute("SELECT payload FROM archive_pages WHERE url = ?",
                                            (result["url"],)).fetchone()
                page = annotate_reviewed_page(json.loads(stored["payload"]))
                result.update(quality=page.get("quality"), warnings=page.get("warnings", []))
            result["match"] = match
            results.append(result)
        return results
