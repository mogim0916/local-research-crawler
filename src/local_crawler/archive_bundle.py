"""Password-encrypted, lossless snapshots; never merges or opens an Archive.

Callers supply a private, local scratch directory. Import publishes a new folder
only; selecting that folder for the application is a separate operation.
"""
from __future__ import annotations

from contextlib import closing, contextmanager
import ctypes
import errno
from functools import cache
import hashlib
import io
import json
import math
import os
from pathlib import Path
import re
import secrets
import shutil
import sqlite3
import stat
import struct
import tempfile
import threading
import time
from typing import Callable
from urllib.parse import quote
import zipfile

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

from .originals import EXTENSIONS

_MAGIC = b"LRCARCH\x00\x01"
_CHUNK = 1024 * 1024
_ITERATIONS = 600_000
_MAX_HEADER = 1024
_MAX_MANIFEST = 64 * _CHUNK
_MAX_FILES = 100_000
_MAX_TOTAL = 32 * 1024 ** 3
_MAX_ROW = 256 * _CHUNK
_FAILURE = "Invalid archive bundle or password."
_HEX = re.compile(r"[0-9a-f]{64}")
# Every kind that the original store writes: one that is missing here would keep
# the whole archive from being saved when the app closes.
_ORIGINAL = re.compile(
    r"originals/([0-9a-f]{2})/([0-9a-f]{64})\.(" + "|".join(sorted(EXTENSIONS)) + ")"
    r"(?:\.json|\.capture-([0-9a-f]{64})\.json)?"
)
_ORIGINAL_TEMP = re.compile(r"originals/[0-9a-f]{2}/\.original-[a-z0-9_]{8}")
_MAX_TEMPORARIES = 1024
_ORIGINAL_REPORT_KEYS = {"existing_referenced", "missing_referenced", "invalid_reference_count",
                         "size_mismatched_references", "unreferenced_documents"}
_NEWS_COLUMNS = {
    "news_items": ("outlet_id", "item_key", "url", "guid", "title", "summary",
                   "published_at", "published_ts", "date_source", "first_seen_at",
                   "feed_rank", "body_status", "body_chars", "body_checked_at"),
    "news_state": ("outlet_id", "last_checked_at", "last_ok_at", "last_status", "feed_sha256"),
    "news_checks": ("id", "outlet_id", "checked_at", "status", "http_status", "detail",
                    "feed_items", "new_items"),
}
_SCHEMA_SQL = """
CREATE TABLE archive_pages (
 url TEXT PRIMARY KEY NOT NULL, title TEXT NOT NULL, markdown TEXT NOT NULL,
 engine TEXT NOT NULL, published_at TEXT, payload TEXT NOT NULL, fetched_at REAL NOT NULL);
CREATE VIRTUAL TABLE archive_fts USING fts5(
 url UNINDEXED, title, markdown, tokenize = 'unicode61');
CREATE TABLE news_items (
 outlet_id TEXT NOT NULL, item_key TEXT NOT NULL, url TEXT NOT NULL, guid TEXT,
 title TEXT NOT NULL, summary TEXT NOT NULL DEFAULT '', published_at TEXT,
 published_ts REAL, date_source TEXT NOT NULL, first_seen_at REAL NOT NULL,
 feed_rank INTEGER NOT NULL DEFAULT 0, body_status TEXT, body_chars INTEGER,
 body_checked_at REAL, PRIMARY KEY (outlet_id, item_key));
CREATE UNIQUE INDEX news_items_outlet_url ON news_items (outlet_id, url);
CREATE INDEX news_items_seen ON news_items (outlet_id, first_seen_at);
CREATE TABLE news_state (
 outlet_id TEXT PRIMARY KEY NOT NULL, last_checked_at REAL NOT NULL, last_ok_at REAL,
 last_status TEXT NOT NULL, feed_sha256 TEXT);
CREATE TABLE news_checks (
 id INTEGER PRIMARY KEY AUTOINCREMENT, outlet_id TEXT NOT NULL,
 checked_at REAL NOT NULL, status TEXT NOT NULL, http_status INTEGER, detail TEXT,
 feed_items INTEGER NOT NULL DEFAULT 0, new_items INTEGER NOT NULL DEFAULT 0);
CREATE INDEX news_checks_outlet ON news_checks (outlet_id, id);
"""
_FTS_COMPARE = """
SELECT 1 FROM archive_fts AS f LEFT JOIN archive_pages AS p ON p.url=f.url
WHERE p.url IS NULL OR p.title IS NOT f.title OR p.markdown IS NOT f.markdown LIMIT 1
"""


class BundleError(ValueError):
    """A bundle could not be safely produced or accepted."""


class BundleDiskFull(BundleError):
    """There is insufficient space for a consistent copy."""


class BundleCancelled(BundleError):
    """The caller cancelled the operation, or its deadline expired."""


def _json(value) -> bytes:
    return json.dumps(value, ensure_ascii=False, sort_keys=True,
                      separators=(",", ":"), allow_nan=False).encode("utf-8")


def _load_json(value):
    def pairs(items):
        result = {}
        for key, item in items:
            if key in result:
                raise ValueError("Duplicate JSON key.")
            result[key] = item
        return result
    return json.loads(value, object_pairs_hook=pairs,
                      parse_constant=lambda _: (_ for _ in ()).throw(ValueError("Nonfinite JSON.")))


def _fs(path):
    """Internal I/O spelling only; callers validate ordinary paths first."""
    path = Path(path)
    return Path("\\\\?\\" + str(path.absolute())) if os.name == "nt" else path


def _normal(path):
    # tempfile/scandir return the internal extended spelling supplied to them.
    text = str(path)
    return Path(text[4:] if os.name == "nt" and text.startswith("\\\\?\\") else text)


def _sqlite_uri(path, mode):
    if mode not in {"ro", "rw"}:
        raise BundleError("Unsupported SQLite connection mode.")
    path = _safe_path(path, local=True)
    # Encode URI metacharacters (including the internal prefix's '?') so they
    # cannot change SQLite options. Public paths and stored file URLs stay intact.
    filename = "file:" + quote(str(_fs(path)), safe=":/\\") if os.name == "nt" else path.as_uri()
    return filename + "?mode=" + mode


class _Budget:
    def __init__(self, cancel, progress, timeout, minimum):
        if not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise BundleError("timeout must be positive and finite.")
        if type(minimum) is not int or minimum < 0:
            raise BundleError("min_free_bytes must be a non-negative integer.")
        self.deadline = time.monotonic() + timeout
        self.cancel, self.progress, self.minimum = cancel, progress, minimum

    def check(self, path=None, required=0, phase=None):
        if (self.cancel is not None and self.cancel.is_set()) or time.monotonic() >= self.deadline:
            raise BundleCancelled("Archive operation cancelled or timed out.")
        if path is not None and shutil.disk_usage(_fs(path)).free < required + self.minimum:
            raise BundleDiskFull("Insufficient free disk space for archive operation.")
        if phase and self.progress:
            self.progress({"phase": phase})

    def report(self, phase, done, total):
        self.check()
        if self.progress:
            self.progress({"phase": phase, "done": done, "total": total})


def _preflight(budget, demands):
    volumes = {}
    for path, required in demands:
        volume = _fs(path).stat().st_dev
        previous = volumes.get(volume, (path, 0))
        volumes[volume] = (path, previous[1] + required)
    for path, required in volumes.values():
        budget.check(path, required)


def _safe_path(value, *, exists=True, directory=False, local=False):
    """Check lexical ancestors before resolving; reject links and reparse points."""
    supplied = Path(value)
    raw = supplied.absolute()
    if ".." in supplied.parts or (os.name == "nt" and (
            str(raw).startswith("\\\\") or ":" in str(raw)[2:]
            or not re.fullmatch(r"[A-Za-z]:", raw.drive)
            or any(part.endswith((".", " ")) or re.search(r'[<>"|?*\x00-\x1f]', part)
                   or re.fullmatch(r"(?i:CON|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])",
                                   part.split(".", 1)[0].rstrip(" "))
                   for part in raw.parts[1:]))):
        raise BundleError("Unsafe archive path.")
    for path in [*reversed(raw.parents), raw]:
        try:
            info = _fs(path).lstat()
        except FileNotFoundError:
            if path != raw or exists:
                raise BundleError("Archive path parent must already exist.") from None
            continue
        if (stat.S_ISLNK(info.st_mode)
                or getattr(info, "st_file_attributes", 0) & 0x400):
            raise BundleError("Archive paths cannot contain links or reparse points.")
        if path == raw:
            if directory and not stat.S_ISDIR(info.st_mode):
                raise BundleError("Expected an archive directory.")
            if not directory and exists and (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1):
                raise BundleError("Expected a regular archive file with one link.")
    if local and os.name == "nt":
        drive_type = ctypes.windll.kernel32.GetDriveTypeW(str(raw.anchor))
        if drive_type not in (2, 3):  # removable or fixed, never a mapped network drive
            raise BundleError("Scratch and database paths must be on a local disk.")
    if local and os.name != "nt":
        # Network mount detection is platform specific: reject known Linux mounts.
        mounts = Path("/proc/mounts")
        if mounts.exists():
            for line in mounts.read_text(encoding="utf-8").splitlines():
                parts = line.split()
                if len(parts) >= 3 and parts[2] in {"nfs", "nfs4", "cifs", "smbfs", "9p"}:
                    mount = Path(parts[1].replace("\\040", " "))
                    if raw == mount or mount in raw.parents:
                        raise BundleError("Scratch and database paths must be on a local disk.")
    return raw


@contextmanager
def _open_file(path):
    _safe_path(path)
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    descriptor = os.open(_fs(path), flags)
    try:
        info = os.fstat(descriptor)
        current = _fs(path).lstat()
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
                or (info.st_dev, info.st_ino) != (current.st_dev, current.st_ino)):
            raise BundleError("Archive file changed or is linked.")
        with os.fdopen(descriptor, "rb", closefd=False) as handle:
            yield handle
        after = os.fstat(descriptor)
        current = _fs(path).lstat()
        if ((info.st_size, info.st_mtime_ns, info.st_dev, info.st_ino)
                != (after.st_size, after.st_mtime_ns, current.st_dev, current.st_ino)):
            raise BundleError("Archive file changed during reading.")
    finally:
        os.close(descriptor)


def _private_directory(parent):
    path = _normal(tempfile.mkdtemp(prefix=".lrc-bundle-", dir=_fs(parent)))
    try:
        if os.name == "nt":
            # Protect plaintext even if the caller's parent grants other users access.
            security = ctypes.windll.advapi32
            descriptor = ctypes.c_void_p()
            convert = security.ConvertStringSecurityDescriptorToSecurityDescriptorW
            convert.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32,
                                ctypes.POINTER(ctypes.c_void_p), ctypes.c_void_p]
            if not convert("D:P(A;OICI;FA;;;OW)(A;OICI;FA;;;SY)", 1,
                           ctypes.byref(descriptor), None):
                raise OSError("Cannot create private scratch directory.")
            try:
                set_security = security.SetFileSecurityW
                set_security.argtypes = [ctypes.c_wchar_p, ctypes.c_uint32, ctypes.c_void_p]
                if not set_security(str(_fs(path)), 4 | 0x80000000, descriptor):
                    raise OSError("Cannot protect scratch directory.")
            finally:
                ctypes.windll.kernel32.LocalFree(descriptor)
        else:
            _fs(path).chmod(0o700)
        return path
    except BaseException:
        _fs(path).rmdir()
        raise


def _publish(source, destination):
    """Atomic no-replace rename, including directories (no racy exists check)."""
    _safe_path(destination.parent, directory=True)
    if os.name == "nt":
        os.rename(_fs(source), _fs(destination))  # Windows refuses an existing target.
        return
    libc = ctypes.CDLL(None, use_errno=True)
    rename = getattr(libc, "renameat2", None)
    if rename is not None:
        rename.argtypes = [ctypes.c_int, ctypes.c_char_p, ctypes.c_int,
                           ctypes.c_char_p, ctypes.c_uint]
        if rename(-100, os.fsencode(source), -100, os.fsencode(destination), 1) == 0:
            return
        error = ctypes.get_errno()
        if error not in (errno.ENOSYS, errno.EINVAL, errno.ENOTSUP):
            raise OSError(error, os.strerror(error), str(destination))
    if source.is_file():
        os.link(source, destination, follow_symlinks=False)
        source.unlink()
        return
    raise BundleError("Exclusive directory publication is unsupported on this platform.")


def _target(value, *, suffix=None):
    path = _safe_path(value, exists=False)
    if _fs(path).exists():
        raise FileExistsError(str(path))
    if suffix and path.suffix != suffix:
        raise BundleError(f"Archive output must have the {suffix} suffix.")
    return path


def _hash_file(path, budget):
    digest, size = hashlib.sha256(), 0
    with _open_file(path) as handle:
        while chunk := handle.read(_CHUNK):
            budget.check()
            digest.update(chunk)
            size += len(chunk)
            if size > _MAX_TOTAL:
                raise BundleError("Archive size limit exceeded.")
    return {"size": size, "sha256": digest.hexdigest()}


def _ro(path, budget):
    connection = sqlite3.connect(_sqlite_uri(path, "ro"), uri=True, timeout=0.1)
    try:
        connection.setlimit(sqlite3.SQLITE_LIMIT_LENGTH, _MAX_ROW)
        connection.execute("PRAGMA trusted_schema=OFF")
        connection.execute("PRAGMA query_only=ON")
    except BaseException:
        connection.close()
        raise
    def interrupted():
        budget.check()
        return 0
    connection.set_progress_handler(interrupted, 1000)
    return connection


def _snapshot(source, target, budget):
    with closing(_ro(source, budget)) as connection:
        connection.execute("BEGIN")
        # Pin a read transaction before backup: concurrent writers cannot restart it.
        pages = connection.execute("PRAGMA page_count").fetchone()[0]
        page_size = connection.execute("PRAGMA page_size").fetchone()[0]
        connection.execute("SELECT count(*) FROM sqlite_schema").fetchone()
        if pages * page_size > _MAX_TOTAL:
            raise BundleError("Archive database exceeds the 32 GiB limit.")
        budget.check(target.parent, pages * page_size, "snapshot")
        with closing(sqlite3.connect(_fs(target))) as destination:
            connection.backup(destination, pages=256,
                              progress=lambda *_: budget.check(target.parent), sleep=0.01)
        connection.rollback()


def _normalize_sql(sql):
    if sql is None:
        return None
    if len(sql) > 64 * 1024:
        raise BundleError("Archive schema statement exceeds the 64 KiB limit.")
    result, quote, offset = [], None, 0
    while offset < len(sql):
        char = sql[offset]
        if quote is not None:
            result.append(char)
            if char == quote:
                if offset + 1 < len(sql) and sql[offset + 1] == quote:
                    result.append(sql[offset + 1])
                    offset += 1
                else:
                    quote = None
        elif char in "'\"`[":
            quote = "]" if char == "[" else char
            result.append(char)
        elif not char.isspace():
            result.append(char)
        offset += 1
    return "".join(result)


def _schema_rows(connection):
    return {(kind, name, table): _normalize_sql(sql)
            for kind, name, table, sql in connection.execute(
                "SELECT type,name,tbl_name,sql FROM sqlite_schema")}


@cache
def _known_schema():
    with closing(sqlite3.connect(":memory:")) as connection:
        connection.executescript(_SCHEMA_SQL)
        complete = _schema_rows(connection)
        archive_only = {key: value for key, value in complete.items()
                        if key[2].startswith("archive_")}
        connection.execute("""
            CREATE TABLE archive_pdf_visual (
                url TEXT NOT NULL, fetched_at REAL NOT NULL, payload TEXT NOT NULL,
                PRIMARY KEY (url, fetched_at))
        """)
        visual = {key: value for key, value in _schema_rows(connection).items()
                  if key[2] == "archive_pdf_visual"}
    return archive_only, complete, archive_only | visual, complete | visual


def _schema(connection):
    actual = _schema_rows(connection)
    if actual not in _known_schema():
        raise BundleError("Unsupported archive database schema.")
    return {name for kind, name, _ in actual if kind == "table"}


def _fts_integrity(path, budget):
    # The FTS5 integrity command needs a writable connection. Only our private
    # snapshot/stage is passed here; no Archive or source write connection exists.
    with closing(sqlite3.connect(_sqlite_uri(path, "rw"), uri=True)) as connection:
        connection.execute("PRAGMA trusted_schema=OFF")
        connection.set_progress_handler(lambda: (budget.check() or 0), 1000)
        connection.execute("BEGIN")
        try:
            connection.execute("INSERT INTO archive_fts(archive_fts) VALUES('integrity-check')")
        finally:
            connection.rollback()


def _digest_rows(rows, budget):
    digest, count = hashlib.sha256(), 0
    for row in rows:
        budget.check()
        digest.update(struct.pack(">I", len(row)))
        for item in row:
            if item is None:
                digest.update(b"n")
                value = b""
            elif isinstance(item, str):
                digest.update(b"s")
                value = item
            elif isinstance(item, bytes):
                digest.update(b"b")
                value = memoryview(item)
            elif isinstance(item, float):
                digest.update(b"f")
                value = item.hex().encode("ascii")
            else:
                digest.update(b"i")
                value = str(item).encode("ascii")
            # Framed chunks avoid building large JSON or base64 copies of rows.
            width = _CHUNK // 4 if isinstance(value, str) else _CHUNK
            for offset in range(0, len(value), width):
                budget.check()
                chunk = value[offset:offset + width]
                if isinstance(chunk, str):
                    chunk = chunk.encode("utf-8")
                digest.update(struct.pack(">I", len(chunk)))
                digest.update(chunk)
            digest.update(b"\x00\x00\x00\x00")
        count += 1
    return {"count": count, "sha256": digest.hexdigest()}


def _references(payload, references, invalid):
    try:
        value = json.loads(payload)
    except (ValueError, TypeError, RecursionError):
        raise BundleError("Archive contains an invalid JSON payload.") from None
    pending = [(value, 0)]
    visited = 0
    while pending:
        value, depth = pending.pop()
        visited += 1
        if depth > 128 or visited > 1_000_000:
            raise BundleError("Archive payload nesting limit exceeded.")
        if isinstance(value, dict):
            if "sha256" in value and "ext" in value:
                sha, ext, size = value.get("sha256"), value.get("ext"), value.get("size")
                if (isinstance(sha, str) and _HEX.fullmatch(sha)
                        and ext in EXTENSIONS and type(size) is int and size >= 0):
                    if value.get("stored") is True:
                        references.add((f"originals/{sha[:2]}/{sha}.{ext}", size))
                else:
                    invalid[0] += 1
            pending.extend((item, depth + 1) for item in value.values())
        elif isinstance(value, list):
            pending.extend((item, depth + 1) for item in value)


def _database_report(path, budget):
    references, invalid = set(), [0]
    with closing(_ro(path, budget)) as connection:
        tables = _schema(connection)
        result = connection.execute("PRAGMA integrity_check").fetchall()
        if result != [("ok",)]:
            raise BundleError("Archive database integrity check failed.")
        # One FTS scan; each lookup uses the archive_pages primary-key index.
        mismatch = connection.execute(_FTS_COMPARE).fetchone()
        counts = connection.execute("SELECT (SELECT count(*) FROM archive_pages),"
                                    "(SELECT count(*) FROM archive_fts)").fetchone()
        distinct = connection.execute("SELECT count(DISTINCT url) FROM archive_fts").fetchone()[0]
        if mismatch or counts[0] != counts[1] or distinct != counts[1]:
            raise BundleError("Archive pages and full-text rows differ.")
        report = {}
        for table in ("archive_pages", "archive_fts", "archive_pdf_visual", *_NEWS_COLUMNS, "sqlite_sequence"):
            if table not in tables:
                continue
            order = "url" if table == "archive_pages" else "rowid"
            report[table] = _digest_rows(connection.execute(
                f'SELECT {"rowid," if table == "archive_fts" else ""}* FROM "{table}" ORDER BY {order}'
            ), budget)
        for table in ("archive_pages", "archive_pdf_visual"):
            if table in tables:
                for (payload,) in connection.execute(f"SELECT payload FROM {table} ORDER BY url"):
                    _references(payload, references, invalid)
    _fts_integrity(path, budget)
    return report, references, invalid[0]


def _valid_name(name):
    if name in {"archive.db", "manifest.json"}:
        return True
    match = _ORIGINAL.fullmatch(name)
    return bool(match and match[1] == match[2][:2])


def _original_entry(path):
    info = _fs(path).lstat()
    if (not stat.S_ISREG(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400
            or info.st_size > _MAX_TOTAL or info.st_nlink < 1):
        raise BundleError("Original store contains a nonregular, linked or oversized artifact.")
    return info


def _alias_identity(info):
    # Windows stat/fstat disagree on the legacy st_ctime interpretation. Device,
    # file ID, size, last-write time and total link count are comparable on both.
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_nlink)


def _copy_original_alias(path, temporary, info, work, budget):
    """Read only an exact, fully accounted two-name legacy publication inode.

    This exception is confined to export's private copy. The normal file reader
    continues to reject every multiply linked file, including the source here.
    """
    identity = _alias_identity(info)
    if info.st_nlink != 2 or not info.st_ino or path.parent != temporary.parent:
        raise BundleError("Unsupported original hard links; recovery is required.")

    def verify(opened=None):
        _safe_path(path.parent, directory=True, local=True)
        if (any(_alias_identity(_original_entry(alias)) != identity for alias in (path, temporary))
                or (opened is not None and _alias_identity(os.fstat(opened)) != identity)):
            raise BundleError("Original publication aliases changed during export.")

    verify()
    budget.check(work, info.st_size, "recover_original")
    descriptor = os.open(_fs(path), os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
                         | getattr(os, "O_BINARY", 0))
    copy = None
    try:
        verify(descriptor)
        output, filename = tempfile.mkstemp(prefix=".original-copy-", dir=_fs(work))
        copy = _normal(filename)
        digest, size = hashlib.sha256(), 0
        with os.fdopen(descriptor, "rb", closefd=False) as incoming, os.fdopen(output, "wb") as outgoing:
            while chunk := incoming.read(_CHUNK):
                budget.check(work)
                size += len(chunk)
                if size > info.st_size:
                    raise BundleError("Original publication aliases changed during export.")
                digest.update(chunk)
                outgoing.write(chunk)
            outgoing.flush()
            os.fsync(outgoing.fileno())
        verify(descriptor)
        if size != info.st_size:
            raise BundleError("Original publication aliases changed during export.")
        return copy, {"size": size, "sha256": digest.hexdigest()}
    except BaseException:
        if copy is not None:
            _fs(copy).unlink(missing_ok=True)
        raise
    finally:
        os.close(descriptor)


def _validate_temporaries(value):
    if not isinstance(value, list) or len(value) > _MAX_TEMPORARIES:
        raise BundleError(_FAILURE)
    names = []
    for item in value:
        if (not isinstance(item, dict) or set(item) != {"name", "size", "nlink"}
                or not isinstance(item["name"], str) or not _ORIGINAL_TEMP.fullmatch(item["name"])
                or type(item["size"]) is not int or not 0 <= item["size"] <= _MAX_TOTAL
                or type(item["nlink"]) is not int or not 1 <= item["nlink"] <= _MAX_FILES):
            raise BundleError(_FAILURE)
        names.append(item["name"])
    if names != sorted(set(names)):
        raise BundleError(_FAILURE)
    return value


def _reported_temporaries(report):
    if not isinstance(report, dict) or set(report) not in (
            _ORIGINAL_REPORT_KEYS, _ORIGINAL_REPORT_KEYS | {"unpublished_temporaries"}):
        raise BundleError(_FAILURE)
    if "unpublished_temporaries" in report:
        return _validate_temporaries(report["unpublished_temporaries"])
    return None


def _scan_shard(shard, budget, file_limit, temp_limit):
    """Keep a publication race local to one directory and one attempt."""
    _safe_path(shard, directory=True)
    before = _fs(shard).lstat()
    canonical, artifacts, aliases = {}, {}, {}
    with os.scandir(_fs(shard)) as entries:
        for entry in entries:
            budget.check()
            name = f"originals/{shard.name}/{entry.name}"
            temporary = _ORIGINAL_TEMP.fullmatch(name)
            if not temporary and not _valid_name(name):
                raise BundleError("Unknown data in originals; export refused without discarding it.")
            path = _normal(entry.path)
            try:
                info = _original_entry(path)
            except (FileNotFoundError, PermissionError):
                if temporary:
                    return None  # renamed or unlinked after enumeration
                raise
            if temporary:
                if temp_limit is None:
                    raise BundleError("Unpublished original artifacts require an export report.")
                if len(artifacts) >= temp_limit:
                    raise BundleError("Original temporary-artifact report limit exceeded.")
                artifacts[name] = (path, info)
            else:
                if len(canonical) >= file_limit:
                    raise BundleError("Archive file count limit exceeded.")
                canonical[name] = (path, info)
            if info.st_nlink > 1:
                aliases.setdefault((info.st_dev, info.st_ino), []).append(name)
    after = _fs(shard).lstat()
    if (before.st_dev, before.st_ino, before.st_mtime_ns) != (after.st_dev, after.st_ino, after.st_mtime_ns):
        return None
    return canonical, artifacts, aliases


def _recover_aliases(scan, work, budget, allow_copies):
    # POSIX can still unlink the temporary name after the scan. Make private
    # copies of stable legacy pairs before hashing other files in this shard.
    canonical, artifacts, aliases = scan
    recovered = {}
    for name, (path, info) in canonical.items():
        if info.st_nlink == 1:
            continue
        budget.check()
        group = aliases[(info.st_dev, info.st_ino)]
        partner = [alias for alias in group if alias in artifacts]
        try:
            if info.st_nlink != 2 or len(group) != 2 or len(partner) != 1 or not allow_copies:
                raise BundleError("Unsupported original hard links; recovery is required.")
            recovered[name] = _copy_original_alias(path, artifacts[partner[0]][0], info, work, budget)
        except BundleCancelled:
            raise
        except (FileNotFoundError, BundleError):
            current = _original_entry(path)
            if (info.st_nlink != 2 or current.st_nlink != 1
                    or _alias_identity(current)[:-1] != _alias_identity(info)[:-1]):
                raise
            for copy, _details in recovered.values():
                _fs(copy).unlink()
            return None
    return recovered


def _inventory(root, budget, *, work=None, source_copies=None, temporaries=None):
    result, total = {}, 0
    try:
        _fs(root).lstat()
    except FileNotFoundError:
        return result
    _safe_path(root, directory=True, local=True)
    with os.scandir(_fs(root)) as shards:
        for shard in shards:
            if not re.fullmatch(r"[0-9a-f]{2}", shard.name):
                raise BundleError("Unknown data in originals; export refused without discarding it.")
            limit = None if temporaries is None else _MAX_TEMPORARIES - len(temporaries)
            for attempt in range(12):
                budget.check()
                if attempt:
                    # Let a concurrent atomic rename finish without spinning on the shard.
                    delay = min(.005 * 2 ** (attempt - 1), .05)
                    time.sleep(min(delay, max(0, budget.deadline - time.monotonic())))
                    budget.check()
                scan = _scan_shard(_normal(shard.path), budget, _MAX_FILES - 2 - len(result), limit)
                if scan is None:
                    continue
                recovered = _recover_aliases(scan, work, budget, work is not None and source_copies is not None)
                if recovered is not None:
                    break
            else:
                raise BundleError("Original publication did not settle during export.")
            canonical, artifacts, _ = scan
            if temporaries is not None:
                # Never open, copy or remove unverified temporary files.
                temporaries.extend({"name": name, "size": info.st_size, "nlink": info.st_nlink}
                                   for name, (_, info) in artifacts.items())
            for name, (path, info) in canonical.items():
                budget.check()
                if name in recovered:
                    source_copies[name], details = recovered[name]
                else:
                    details = _hash_file(path, budget)
                total += details["size"]
                if total > _MAX_TOTAL:
                    raise BundleError("Original store exceeds the 32 GiB limit.")
                match = _ORIGINAL.fullmatch(name)
                expected = match[4] or (match[2] if not name.endswith(".json") else None)
                if expected and details["sha256"] != expected:
                    raise BundleError("Original document or capture content digest mismatch.")
                result[name] = details
    if temporaries is not None:
        temporaries.sort(key=lambda item: item["name"])
        _validate_temporaries(temporaries)
        budget.report("unpublished_temporaries", len(temporaries), len(temporaries))
    return result


def _original_report(entries, references, invalid, *, temporaries=None):
    existing, missing, inconsistent = [], [], []
    for name, size in sorted(references):
        if name not in entries:
            missing.append({"name": name, "size": size})
        elif entries[name]["size"] != size:
            inconsistent.append({"name": name, "size": size})
        else:
            existing.append(name)
    documents = [name for name in entries if name.startswith("originals/")
                 and not name.endswith(".json")]
    report = {"existing_referenced": existing, "missing_referenced": missing,
              "invalid_reference_count": invalid, "size_mismatched_references": inconsistent,
              "unreferenced_documents": sorted(set(documents) - {name for name, _ in references})}
    if temporaries is not None:
        report["unpublished_temporaries"] = _validate_temporaries(temporaries)
    return report


def _password_bytes(password):
    try:
        if not isinstance(password, str) or len(password) < 12:
            raise ValueError
        encoded = password.encode("utf-8")
        if len(encoded) > 4096:
            raise ValueError
        return encoded
    except (UnicodeError, ValueError):
        raise BundleError("A password of at least 12 characters and at most 4096 UTF-8 bytes is required.") from None


def _key(password, salt):
    return PBKDF2HMAC(algorithm=hashes.SHA256(), length=32,
                      salt=salt, iterations=_ITERATIONS).derive(_password_bytes(password))


class _EncryptedWriter(io.RawIOBase):
    def __init__(self, handle, cipher, budget, directory):
        self.handle, self.cipher, self.budget, self.directory = handle, cipher, budget, directory
        self.position = 0

    def writable(self):
        return True

    def tell(self):
        return self.position

    def write(self, data):
        self.budget.check(self.directory)
        if self.position + len(data) > _MAX_TOTAL:
            raise BundleError("Archive plaintext ZIP exceeds the 32 GiB limit.")
        for offset in range(0, len(data), _CHUNK):
            self.budget.check(self.directory)
            self.handle.write(self.cipher.update(memoryview(data)[offset:offset + _CHUNK]))
        self.position += len(data)
        return len(data)


def _write_zip(encrypted, entries, paths, manifest, password, budget, *,
               compression=zipfile.ZIP_STORED, compresslevel=None):
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(12)
    header = _json({"version": 1, "cipher": "AES-256-GCM", "kdf": "PBKDF2-SHA256",
                    "iterations": _ITERATIONS, "salt": salt.hex(), "nonce": nonce.hex()})
    aad = _MAGIC + struct.pack(">I", len(header)) + header
    cipher = Cipher(algorithms.AES(_key(password, salt)), modes.GCM(nonce)).encryptor()
    cipher.authenticate_additional_data(aad)
    budget.check(encrypted.parent, phase="encrypt")
    with _fs(encrypted).open("xb") as handle:
        handle.write(aad)
        writer = _EncryptedWriter(handle, cipher, budget, encrypted.parent)
        with zipfile.ZipFile(writer, "w", compression=compression,
                             compresslevel=compresslevel, allowZip64=True) as archive:
            archive.writestr("manifest.json", _json(manifest))
            for name, details in entries.items():
                digest, size = hashlib.sha256(), 0
                with _open_file(paths[name]) as source, archive.open(name, "w", force_zip64=True) as target:
                    while chunk := source.read(_CHUNK):
                        budget.check(encrypted.parent)
                        target.write(chunk)
                        digest.update(chunk)
                        size += len(chunk)
                if {"size": size, "sha256": digest.hexdigest()} != details:
                    raise BundleError("Archive source changed during export.")
        handle.write(cipher.finalize())
        handle.write(cipher.tag)
        handle.flush()
        os.fsync(handle.fileno())


def export_bundle(db_path: Path, output: Path, password: str, *, scratch_root: Path,
                  cancel: threading.Event | None = None, progress: Callable | None = None,
                  timeout: float = 900.0, min_free_bytes: int = 256 * _CHUNK) -> dict:
    """Export an exact whole-DB snapshot and all recognized immutable originals."""
    budget = _Budget(cancel, progress, timeout, min_free_bytes)
    source = _safe_path(db_path, local=True)
    target = _target(output, suffix=".lrc-archive")
    scratch_root = _safe_path(scratch_root, directory=True, local=True)
    if scratch_root == target.parent or target.parent in scratch_root.parents:
        raise BundleError("Private scratch must differ from the bundle output directory.")
    _password_bytes(password)
    budget.check(scratch_root, _fs(source).stat().st_size, "inspect")
    budget.check(target.parent)
    work = _private_directory(scratch_root)
    publication = None
    try:
        snapshot = work / "archive.db"
        _snapshot(source, snapshot, budget)
        database, references, invalid = _database_report(snapshot, budget)
        source_copies, temporaries = {}, []
        originals = _inventory(source.parent / "originals", budget, work=work,
                               source_copies=source_copies, temporaries=temporaries)
        entries = {"archive.db": _hash_file(snapshot, budget), **originals}
        total = sum(item["size"] for item in entries.values())
        if total > _MAX_TOTAL:
            raise BundleError("Archive size limit exceeded.")
        manifest = {"format": "local-crawler-archive", "version": 1,
                    "bundle_id": secrets.token_hex(16), "entries": entries,
                    "database": database, "originals": _original_report(
                        entries, references, invalid, temporaries=temporaries or None)}
        if len(_json(manifest)) > _MAX_MANIFEST:
            raise BundleError("Archive manifest size limit exceeded.")
        _preflight(budget, [(scratch_root, total + _MAX_MANIFEST),
                            (target.parent, total + _MAX_MANIFEST)])
        paths = {"archive.db": snapshot,
                 **{name: source_copies.get(name, source.parent / name) for name in originals}}
        encrypted = work / "encrypted.bundle"
        _write_zip(encrypted, entries, paths, manifest, password, budget)
        descriptor, name = tempfile.mkstemp(prefix=".lrc-encrypted-", dir=_fs(target.parent))
        publication = _normal(name)
        with os.fdopen(descriptor, "wb") as handle, _open_file(encrypted) as incoming:
            while chunk := incoming.read(_CHUNK):
                budget.check(target.parent)
                handle.write(chunk)
            handle.flush()
            os.fsync(handle.fileno())
        budget.check(target.parent, phase="publish")
        _publish(publication, target)
        publication = None
        return {"output": str(target), "manifest": manifest}
    except sqlite3.Error:
        budget.check()
        raise BundleError("Archive database validation or snapshot failed.") from None
    finally:
        if publication is not None:
            _fs(publication).unlink(missing_ok=True)
        shutil.rmtree(_fs(work))


def _decrypt(bundle, destination, password, budget):
    with _open_file(bundle) as source:
        prefix = source.read(len(_MAGIC) + 4)
        if len(prefix) != len(_MAGIC) + 4 or not prefix.startswith(_MAGIC):
            raise BundleError(_FAILURE)
        length = struct.unpack(">I", prefix[-4:])[0]
        if not 1 <= length <= _MAX_HEADER:
            raise BundleError(_FAILURE)
        header_bytes = source.read(length)
        try:
            header = _load_json(header_bytes)
            if (set(header) != {"version", "cipher", "kdf", "iterations", "salt", "nonce"}
                    or type(header["version"]) is not int or header["version"] != 1
                    or header["cipher"] != "AES-256-GCM" or header["kdf"] != "PBKDF2-SHA256"
                    or type(header["iterations"]) is not int or header["iterations"] != _ITERATIONS
                    or not isinstance(header["salt"], str)
                    or not re.fullmatch("[0-9a-f]{32}", header["salt"])
                    or not isinstance(header["nonce"], str)
                    or not re.fullmatch("[0-9a-f]{24}", header["nonce"])
                    or _json(header) != header_bytes):
                raise ValueError
            salt, nonce = bytes.fromhex(header["salt"]), bytes.fromhex(header["nonce"])
        except (ValueError, TypeError, KeyError):
            raise BundleError(_FAILURE) from None
        size = os.fstat(source.fileno()).st_size
        remaining = size - len(prefix) - length - 16
        if remaining < 22 or remaining > _MAX_TOTAL:
            raise BundleError(_FAILURE)
        budget.check(destination.parent, remaining, "decrypt")
        source.seek(-16, os.SEEK_END)
        tag = source.read(16)
        source.seek(len(prefix) + length)
        try:
            key = _key(password, salt)
        except BundleError:
            raise BundleError(_FAILURE) from None
        cipher = Cipher(algorithms.AES(key), modes.GCM(nonce, tag)).decryptor()
        cipher.authenticate_additional_data(prefix + header_bytes)
        try:
            with _fs(destination).open("xb") as target:
                while remaining:
                    budget.check(destination.parent)
                    chunk = source.read(min(_CHUNK, remaining))
                    if not chunk:
                        raise BundleError(_FAILURE)
                    target.write(cipher.update(chunk))
                    remaining -= len(chunk)
                target.write(cipher.finalize())
                target.flush()
                os.fsync(target.fileno())
        except InvalidTag:
            raise BundleError(_FAILURE) from None


def _central_directory(path):
    """Bound central-directory allocation before ZipFile parses attacker metadata."""
    with _fs(path).open("rb") as handle:
        size = handle.seek(0, os.SEEK_END)
        if size < 22:
            raise BundleError(_FAILURE)
        handle.seek(-22, os.SEEK_END)
        end = handle.read(22)
        signature, disk, central_disk, count_disk, count, length, offset, comment = struct.unpack(
            "<4s4H2IH", end)
        if signature != b"PK\x05\x06" or disk or central_disk or comment or count_disk != count:
            raise BundleError(_FAILURE)
        boundary = size - 22
        if count == 0xFFFF or length == 0xFFFFFFFF or offset == 0xFFFFFFFF:
            if size < 98:
                raise BundleError(_FAILURE)
            handle.seek(size - 42)
            locator = handle.read(20)
            sig, disk, position, disks = struct.unpack("<4sIQI", locator)
            if sig != b"PK\x06\x07" or disk or disks != 1 or position != size - 98:
                raise BundleError(_FAILURE)
            handle.seek(position)
            record = handle.read(56)
            sig, record_size, _, _, disk, central_disk, count_disk, count, length, offset = struct.unpack(
                "<4sQ2H2I4Q", record)
            if sig != b"PK\x06\x06" or record_size != 44 or disk or central_disk or count_disk != count:
                raise BundleError(_FAILURE)
            boundary = position
        if (not 2 <= count <= _MAX_FILES or length > _MAX_MANIFEST
                or offset + length != boundary or offset < 0):
            raise BundleError(_FAILURE)
        # Count records without allocating ZipInfo objects: EOCD's claimed count
        # alone does not bound the parser's actual central-directory allocation.
        handle.seek(offset)
        seen = 0
        while handle.tell() < boundary:
            fixed = handle.read(46)
            if len(fixed) != 46 or fixed[:4] != b"PK\x01\x02":
                raise BundleError(_FAILURE)
            name_length, extra_length, comment_length, start_disk = struct.unpack("<4H", fixed[28:36])
            if (not 1 <= name_length <= 256 or extra_length > 1024
                    or comment_length or start_disk
                    or handle.tell() + name_length + extra_length > boundary):
                raise BundleError(_FAILURE)
            try:
                name = handle.read(name_length).decode("ascii")
            except UnicodeError:
                raise BundleError(_FAILURE) from None
            if not _valid_name(name):
                raise BundleError(_FAILURE)
            handle.seek(extra_length, os.SEEK_CUR)
            seen += 1
            if seen > _MAX_FILES:
                raise BundleError(_FAILURE)
        if seen != count or handle.tell() != boundary:
            raise BundleError(_FAILURE)


def _manifest(archive, budget):
    entries, total, folded = {}, 0, set()
    for info in archive.infolist():
        budget.check()
        name = info.filename
        mode = info.external_attr >> 16
        if (not _valid_name(name) or name.casefold() in folded or info.is_dir()
                or info.compress_type != zipfile.ZIP_STORED or info.flag_bits & 1
                or (stat.S_IFMT(mode) not in (0, stat.S_IFREG))
                or info.file_size != info.compress_size or info.file_size < 0):
            raise BundleError(_FAILURE)
        folded.add(name.casefold())
        entries[name] = info
        total += info.file_size
        if total > _MAX_TOTAL:
            raise BundleError(_FAILURE)
    if "manifest.json" not in entries or "archive.db" not in entries:
        raise BundleError(_FAILURE)
    if entries["manifest.json"].file_size > _MAX_MANIFEST:
        raise BundleError(_FAILURE)
    try:
        raw = archive.read("manifest.json")
        manifest = _load_json(raw)
        if (set(manifest) != {"format", "version", "bundle_id", "entries", "database", "originals"}
                or manifest["format"] != "local-crawler-archive"
                or type(manifest["version"]) is not int or manifest["version"] != 1
                or not isinstance(manifest["bundle_id"], str)
                or not re.fullmatch("[0-9a-f]{32}", manifest["bundle_id"])
                or not isinstance(manifest["entries"], dict)
                or set(manifest["entries"]) != entries.keys() - {"manifest.json"}):
            raise ValueError
        for name, details in manifest["entries"].items():
            if (set(details) != {"size", "sha256"} or type(details["size"]) is not int
                    or details["size"] != entries[name].file_size
                    or not isinstance(details["sha256"], str)
                    or not _HEX.fullmatch(details["sha256"])):
                raise ValueError
        _reported_temporaries(manifest["originals"])
    except (ValueError, TypeError, KeyError, RecursionError):
        raise BundleError(_FAILURE) from None
    return manifest, total


def stage_bundle(bundle: Path, password: str, destination: Path, *, scratch_root: Path,
                 cancel: threading.Event | None = None, progress: Callable | None = None,
                 timeout: float = 900.0, min_free_bytes: int = 256 * _CHUNK) -> dict:
    """Authenticate and validate a bundle, then publish a brand-new archive folder.

    Scratch must share the destination volume for atomic publication. No existing
    database, application configuration, or local-file URI is rewritten.
    """
    budget = _Budget(cancel, progress, timeout, min_free_bytes)
    source = _safe_path(bundle)
    target = _target(destination)
    scratch_root = _safe_path(scratch_root, directory=True, local=True)
    _safe_path(target.parent, directory=True, local=True)
    if _fs(scratch_root).stat().st_dev != _fs(target.parent).stat().st_dev:
        raise BundleError("Scratch and new archive destination must share a local volume.")
    if target == scratch_root or target in scratch_root.parents:
        raise BundleError("Scratch cannot be inside the new archive destination.")
    # Both authenticated plaintext ZIP and extracted stage coexist in scratch.
    budget.check(scratch_root, 2 * _fs(source).stat().st_size, "inspect")
    work = _private_directory(scratch_root)
    try:
        plaintext = work / "authenticated.zip"
        _decrypt(source, plaintext, password, budget)
        budget.check(phase="validate")
        _central_directory(plaintext)
        try:
            with zipfile.ZipFile(_fs(plaintext)) as archive:
                manifest, total = _manifest(archive, budget)
                budget.check(scratch_root, total)
                stage = work / "archive"
                _fs(stage).mkdir(mode=0o700)
                for name, details in manifest["entries"].items():
                    target_file = stage / name
                    _fs(target_file.parent).mkdir(parents=True, exist_ok=True)
                    digest, size = hashlib.sha256(), 0
                    with archive.open(name) as incoming, _fs(target_file).open("xb") as outgoing:
                        while chunk := incoming.read(_CHUNK):
                            budget.check(scratch_root, phase="stage")
                            size += len(chunk)
                            if size > details["size"]:
                                raise BundleError(_FAILURE)
                            digest.update(chunk)
                            outgoing.write(chunk)
                        outgoing.flush()
                        os.fsync(outgoing.fileno())
                    if {"size": size, "sha256": digest.hexdigest()} != details:
                        raise BundleError(_FAILURE)
                    match = _ORIGINAL.fullmatch(name)
                    if match:
                        expected = match[4] or (match[2] if not name.endswith(".json") else None)
                        if expected and expected != details["sha256"]:
                            raise BundleError(_FAILURE)
        except (zipfile.BadZipFile, RuntimeError, EOFError, NotImplementedError):
            raise BundleError(_FAILURE) from None
        database, references, invalid = _database_report(stage / "archive.db", budget)
        if database != manifest["database"] or _original_report(
                manifest["entries"], references, invalid,
                temporaries=_reported_temporaries(manifest["originals"])) != manifest["originals"]:
            raise BundleError(_FAILURE)
        budget.check(scratch_root, phase="publish")
        _publish(stage, target)
        return {"destination": str(target), "manifest": manifest}
    except sqlite3.Error:
        budget.check()
        raise BundleError(_FAILURE) from None
    finally:
        shutil.rmtree(_fs(work))
