"""Small, transactional SQLite archive shared by the CLI, REST and MCP tools."""

from __future__ import annotations

import json
import hashlib
import math
import re
import sqlite3
import time
import unicodedata
from contextlib import contextmanager
from pathlib import Path
from typing import Callable, Iterable, Iterator

from .review_registry import annotate_reviewed_page


_INSERT_PAGE = """
    INSERT INTO archive_pages
        (url, title, markdown, engine, published_at, payload, fetched_at)
    VALUES (?, ?, ?, ?, ?, ?, ?)
"""
_INSERT_FTS = "INSERT INTO archive_fts (url, title, markdown) VALUES (?, ?, ?)"


_HANGUL = re.compile("[\u1100-\u11ff\u3130-\u318f\ua960-\ua97f\uac00-\ud7af\ud7b0-\ud7ff]")
_CJK = re.compile(r"[\u1100-\u11ff\u3130-\u318f\u3040-\u30ff\u3400-\u9fff"
                  r"\ua960-\ua97f\uac00-\ud7ff\uf900-\ufaff\uff66-\uff9f\U00020000-\U000323af]")


def _allows_prefix(term: str) -> bool:
    """Short Latin words would match too broadly, but one Hangul syllable of
    stem plus a particle is already specific, so Hangul needs only 2 characters."""
    return len(term) >= (2 if _HANGUL.search(term) else 4)


def _singular_prefix(term: str) -> str | None:
    word = term.lower()
    if (len(word) < 4 or not word.isascii() or not word.isalpha() or not word.endswith("s")
            or word.endswith(("ss", "us", "is"))):
        return None
    if word.endswith("ies") and len(word) >= 5:
        return word[:-3] + "y"
    if word.endswith(("sses", "shes", "ches", "xes", "zes", "oes")) or word == "buses":
        return word[:-2]
    return word[:-1]


def _archive_fetched_at(fetched_at: float | None) -> float:
    if fetched_at is None:
        fetched_at = time.time()
    if (isinstance(fetched_at, bool) or not isinstance(fetched_at, (int, float))
            or not math.isfinite(fetched_at) or fetched_at < 0):
        raise ValueError("fetched_at must be a finite non-negative timestamp.")
    return fetched_at


def _archive_values(page: dict, fetched_at: float) -> tuple:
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
        or not re.fullmatch(r"[0-9a-f]{64}", expected_previous_payload_sha256)
    ):
        raise ValueError("expected_previous_payload_sha256 must be a SHA256 digest.")
    # Serialize before starting the transaction: unserializable metadata must
    # not leave a half-written page or its FTS record behind.
    return _archive_values(page, fetched_at)


class _ImportFtsRows:
    """Keep actual FTS rowids from a snapshot acquired under the writer lock."""

    def __init__(self):
        self.version = None
        self.rows = {}

    def for_url(self, connection, url):
        version = connection.execute("PRAGMA data_version").fetchone()[0]
        if self.version != version:
            rows = {}
            for stored_url, rowid in connection.execute("SELECT url, rowid FROM archive_fts"):
                rows.setdefault(stored_url, []).append(rowid)
            self.rows = rows
            self.version = version
        return self.rows.get(url, ())


class Archive:
    """Persist extracted pages and keep their FTS index in the same transaction.

    Connections are short-lived, so an Archive instance may be used by different
    worker threads. The database should remain on one local filesystem; clients
    on other machines should call the server rather than synchronize this file.
    """

    def __init__(self, path: Path, *, fresh_stage: bool = False):
        self.path = Path(path).expanduser().resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self._fresh_stage = fresh_stage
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

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        connection = sqlite3.connect(self.path, timeout=15.0)
        connection.row_factory = sqlite3.Row
        try:
            with connection:
                yield connection
        finally:
            connection.close()

    def get(self, url: str, ttl_seconds: float) -> dict | None:
        """Return a fresh page; zero TTL explicitly bypasses the cache."""
        if not math.isfinite(ttl_seconds) or ttl_seconds < 0:
            raise ValueError("ttl_seconds must be a finite non-negative number.")
        if ttl_seconds == 0:
            return None
        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload, fetched_at FROM archive_pages WHERE url = ?", (url,)
            ).fetchone()
        if row is None or time.time() - row["fetched_at"] >= ttl_seconds:
            return None
        page = annotate_reviewed_page(json.loads(row["payload"]))
        page["cached"] = True
        return page

    def get_record(self, url: str) -> tuple[dict, str, float] | None:
        """Return a stored page regardless of age, its payload SHA-256 and its fetch time.

        The digest is the compare-and-swap token for save_if_unchanged.
        """
        with self._connect() as connection:
            row = connection.execute(
                "SELECT payload, fetched_at FROM archive_pages WHERE url = ?", (url,)
            ).fetchone()
        if row is None:
            return None
        digest = hashlib.sha256(row["payload"].encode("utf-8")).hexdigest()
        return json.loads(row["payload"]), digest, row["fetched_at"]

    def save_if_unchanged(self, page: dict, *, fetched_at: float,
                          expected_previous_payload_sha256: str | None) -> bool:
        """Strict compare-and-swap used to append PDF page windows to one record.

        Writes only while the stored payload still has the expected digest, or while no
        record exists when the digest is None. Unlike save(), a newer fetch time never
        lets a write through. Returns False when another writer changed the record first.
        """
        values = _archive_save_values(page, fetched_at, False, expected_previous_payload_sha256)
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
            prior = connection.execute(
                "SELECT payload FROM archive_pages WHERE url = ?", (values[0],)
            ).fetchone()
            digest = hashlib.sha256(prior["payload"].encode("utf-8")).hexdigest() if prior else None
            if digest != expected_previous_payload_sha256:
                return False
            accepted, _ = self._save_values(connection, values, False, None)
        return accepted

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
        with self._connect() as connection:
            accepted, _ = self._save_values(connection, values, preserve_newer, expected_previous_payload_sha256)
        return accepted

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
                    fts.version = None
                    fts.rows.clear()
                    raise

            yield save

    @staticmethod
    def _save_values(connection, values, preserve_newer, expected_previous_payload_sha256, *, fts=None):
        url = values[0]
        prior = None
        rowids = None
        if preserve_newer:
            # Keep the equality decision and any repair under the same
            # writer lock as the freshness and compare-and-swap checks.
            connection.execute("BEGIN IMMEDIATE")
            if fts is not None:
                rowids = fts.for_url(connection, url)
            prior = connection.execute(
                """
                SELECT url, title, markdown, engine, published_at, payload, fetched_at
                FROM archive_pages WHERE url = ?
                """,
                (url,),
            ).fetchone()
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
            if not preserve_newer:
                prior = connection.execute("SELECT payload FROM archive_pages WHERE url = ?",
                                           (url,)).fetchone()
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
                raise RuntimeError("The import FTS map no longer matches the archive.")
        inserted = connection.execute(_INSERT_FTS, values[:3])
        if fts is None:
            return True, None
        rowid = inserted.lastrowid
        if connection.execute("SELECT 1 FROM archive_fts WHERE rowid = ? AND url = ?", (rowid, url)).fetchone() is None:
            raise RuntimeError("The import could not verify its new FTS row.")
        return True, rowid

    def populate_empty(self, pages: Iterable[tuple[dict, float]]) -> int:
        """Stream unique reviewed pages into an empty staging archive atomically.

        A duplicate URL, invalid page or failing input rolls back the entire
        batch. The writer lock covers the mode and empty-index checks and inserts.
        A fresh stage retains DELETE journaling when this transaction finishes.
        """
        count = 0
        with self._connect() as connection:
            connection.execute("BEGIN IMMEDIATE")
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
        """
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 50:
            raise ValueError("limit must be an integer from 1 to 50.")
        if not isinstance(query, str) or len(query) > 512:
            raise ValueError("query must be a string with at most 512 characters.")
        terms = re.findall(r"[^\W_]+", unicodedata.normalize("NFC", query), re.UNICODE)
        if not terms:
            return []
        if len(terms) > 32:
            raise ValueError("query must contain at most 32 words.")
        # Quotes neutralize FTS operators (OR, NEAR, NOT, etc.). Removing
        # punctuation before quoting also makes arbitrary user prose safe.
        quoted = ['"' + term.replace('"', '""') + '"' for term in terms]
        with self._connect() as connection:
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
            if not results:
                stems = [_singular_prefix(term) for term in terms]
                if any(stems):
                    expression = " AND ".join(f'"{stem}"*' if stem else phrase
                                              for stem, phrase in zip(stems, quoted))
                    results = self._search_rows(connection, expression, limit, (), "stem_prefix")
            if not results and all(len(term) >= 3 for term in terms) and any(_CJK.search(term) for term in terms):
                from .archive_maintenance import has_trigram

                if has_trigram(connection):
                    try:
                        results = self._search_rows(connection, " AND ".join(quoted), limit, (), "trigram")
                    except sqlite3.OperationalError as exc:
                        if "no such tokenizer: trigram" not in str(exc).lower():
                            raise
        return results

    @staticmethod
    def _search_rows(connection, expression, limit, exclude_urls, match):
        # Table identifiers and join keys come from this fixed pair of indexes.
        trigram = match == "trigram"
        table = "archive_trigram" if trigram else "archive_fts"
        key = "rowid" if trigram else "url"
        weights = "5.0, 1.0" if trigram else "0.0, 5.0, 1.0"
        body_column = 1 if trigram else 2
        exclusion = ""
        if exclude_urls:
            exclusion = f"AND p.url NOT IN ({','.join('?' * len(exclude_urls))})"
        rows = connection.execute(
            f"""
            SELECT p.url, p.title, p.published_at, p.engine,
                json_extract(p.payload, '$.title_provenance') AS title_provenance,
                json_extract(p.payload, '$.quality') AS quality_json,
                json_extract(p.payload, '$.warnings') AS warnings_json,
                json_extract(p.payload, '$.stored_pages') AS stored_pages,
                snippet({table}, {body_column}, '[', ']', '…', 32) AS excerpt
            FROM {table}
            JOIN archive_pages AS p ON p.{key} = {table}.{key}
            WHERE {table} MATCH ? {exclusion}
            ORDER BY bm25({table}, {weights}), p.url
            LIMIT ?
            """,
            (expression, *exclude_urls, limit),
        ).fetchall()
        results = []
        for row in rows:
            result = dict(row)
            result["quality"] = json.loads(result.pop("quality_json") or "null")
            result["warnings"] = json.loads(result.pop("warnings_json") or "[]")
            result["match"] = match
            if result["stored_pages"] is None:
                del result["stored_pages"]  # only page-window PDF records carry this
            results.append(result)
        return results
