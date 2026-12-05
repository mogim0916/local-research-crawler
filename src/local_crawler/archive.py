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
from urllib.parse import urlsplit

from .review_registry import annotate_reviewed_page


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
            and page.get("engine") not in {"pypdf", "python-docx", "jats"}
            and not page.get("scholarly_landing") and not page.get("content_scope")
            and not page.get("cache_revalidation")
            and bool(_LEGACY_NATURE_PREVIEW.search(page.get("markdown", ""))))


_HANGUL = re.compile("[\u1100-\u11ff\u3130-\u318f\ua960-\ua97f\uac00-\ud7af\ud7b0-\ud7ff]")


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
                and re.fullmatch(r"[A-Za-z]*[äëïöüÿÄËÏÖÜŸ][A-Za-z]*", term)):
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

    def save_capture(self, page: dict, *, fetched_at: float) -> dict:
        """Store a fresh capture, retaining legacy evidence from the latest row.

        TTL controls reuse, never evidence retention. Read, history merge, page
        and FTS writes all share the writer lock, including concurrent refreshes.
        """
        values = _archive_save_values(page, fetched_at, False, None)
        with self._connect() as connection:
            self._save_values(connection, values, False, None, revalidate_legacy=True)
            saved = connection.execute("SELECT payload FROM archive_pages WHERE url = ?",
                                       (values[0],)).fetchone()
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
                    fts.version = None
                    fts.rows.clear()
                    raise

            yield save

    @staticmethod
    def _save_values(connection, values, preserve_newer, expected_previous_payload_sha256, *,
                     fts=None, revalidate_legacy=False):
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
            previous = json.loads(prior["payload"])
            history = previous.get("cache_revalidation")
            if not history and revalidate_legacy and _legacy_nature_cache(previous):
                history = {"reason": "legacy_nature_preview_ui", "status": "refetched_and_classified",
                           "previous_capture": previous, "previous_fetched_at": prior["fetched_at"],
                           "bibliographic_metadata_verified": False}
            if history:
                current = json.loads(values[5])
                current["cache_revalidation"] = history
                values = values[:5] + (json.dumps(current, ensure_ascii=False, allow_nan=False), values[6])
        rowids = None
        if preserve_newer:
            # Keep the equality decision and any repair under the same
            # writer lock as the freshness and compare-and-swap checks.
            if fts is not None:
                rowids = fts.for_url(connection, url)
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

        A final bounded, indexed fallback handles a single long Latin word
        whose diaeresis was extracted as a spacing accent and word break. Only
        candidates with that literal stored pattern get ``split_diaeresis``.
        This search aid does not establish character fidelity or repair text.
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
        # Infix matches inside Korean compounds (`전전두피질` within
        # `복내측전전두피질`) are intentionally out of scope: they would need a
        # trigram index and a migration of the operator's live archive.
        exclusion = ""
        if exclude_urls:
            exclusion = f"AND archive_fts.url NOT IN ({','.join('?' * len(exclude_urls))})"
        inclusion = ""
        if include_urls:
            inclusion = f"AND archive_fts.url IN ({','.join('?' * len(include_urls))})"
        rows = connection.execute(
            f"""
            SELECT p.url, p.title, p.published_at, p.engine,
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
            result["match"] = match
            results.append(result)
        return results
