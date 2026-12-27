"""An opt-in log of manually classified attempts, one for the whole installation, beside the archive."""

from __future__ import annotations

from collections import Counter
from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import errno
import os
from pathlib import Path
import stat
import time

from .config import Settings
from .migration import REQUIRED_TOOLS

CATEGORIES = ("scrape", "batch", "map", "crawl", "search", "research", "extract",
              "parse", "browser", "login", "monitor", "archive")
TOOLS = sorted(REQUIRED_TOOLS | {"login", "v2_scrape", "v2_batch", "v2_map", "v2_search",
                                "v2_crawl", "v2_extract", "v2_parse", "v2_browser", "v2_interact", "v2_monitor"})
OUTCOMES = ("local", "firecrawl", "other", "unresolved")
REASONS = ("setup", "unsupported", "auth", "blocked", "network", "timeout", "limit",
           "missing", "quality", "error", "other")
FILENAME = "usage-ledger.log"
MAX_BYTES = 1024 * 1024
_HEADER = b"local-crawler-usage-v1\n"
_LOCK_SECONDS = 3
_INVALID = "기록 파일의 형식이 잘못되었습니다. 파일을 다른 곳으로 옮긴 뒤 다시 시작하세요."
_UNSAFE = "기록 경로가 안전하지 않습니다. 다른 자료와 겹치거나 링크된 파일은 쓸 수 없습니다."


class LedgerError(ValueError):
    """Only fixed messages are safe for the CLI."""


def _now() -> datetime:
    return datetime.now(UTC).replace(microsecond=0)


def _valid(category, tool, outcome, reason) -> bool:
    return (category in CATEGORIES and tool in TOOLS and outcome in OUTCOMES
            and (reason is None if outcome == "local" else reason in REASONS))


def _path(settings: Settings) -> Path:
    path = settings.db_path.with_name(FILENAME)
    if path in (settings.db_path, settings.crawl_jobs_path, settings.document_root):
        raise LedgerError(_UNSAFE)
    return path


def _regular(info: os.stat_result) -> None:
    if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1
            or getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
        raise LedgerError(_UNSAFE)
    if os.name == "posix" and (info.st_uid != os.geteuid() or info.st_mode & 0o077):
        raise LedgerError("본인만 읽고 쓸 수 있는 기록 파일을 사용하세요.")


def _acquire(fd: int, deadline: float) -> None:
    # Nonblocking kernel locks are released on close, even if the writer exits early.
    while True:
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except OSError as exc:
            if exc.errno not in (errno.EACCES, errno.EAGAIN, errno.EDEADLK):
                raise
            if time.monotonic() >= deadline:
                raise LedgerError("기록 파일이 사용 중입니다. 잠시 후 다시 시도하세요.") from None
            time.sleep(0.02)


@contextmanager
def _locked(settings: Settings, *, write: bool):
    path = _path(settings)
    flags = (os.O_RDWR | os.O_APPEND if write else os.O_RDONLY) | getattr(os, "O_BINARY", 0)
    flags |= getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    deadline = time.monotonic() + _LOCK_SECONDS
    while True:
        try:
            before = path.lstat()
        except FileNotFoundError:
            if not write:
                yield None, _HEADER
                return
            before = None
            path.parent.mkdir(parents=True, exist_ok=True)
            try:
                fd = os.open(path, flags | os.O_CREAT | os.O_EXCL, 0o600)
            except FileExistsError:
                if time.monotonic() >= deadline:
                    raise LedgerError(_UNSAFE) from None
                continue
        else:
            _regular(before)
            fd = os.open(path, flags)

        with os.fdopen(fd, "r+b" if write else "rb", buffering=0) as file:
            _acquire(fd, deadline)
            current, opened = path.lstat(), os.fstat(fd)
            _regular(current)
            _regular(opened)
            if not os.path.samestat(current, opened) or (before and not os.path.samestat(before, opened)):
                raise LedgerError(_UNSAFE)
            # Another writer may have created the file but not yet locked it to write its header.
            if opened.st_size > MAX_BYTES:
                raise LedgerError(_INVALID)
            if before is None or opened.st_size:
                data = file.read(MAX_BYTES + 1)
                if len(data) != opened.st_size or (before is None and data):
                    raise LedgerError(_INVALID)
                yield file, data
                return
            if time.monotonic() >= deadline:
                raise LedgerError(_INVALID)
        time.sleep(0.02)


def _rows(data: bytes):
    if not data.startswith(_HEADER) or not data.endswith(b"\n"):
        raise LedgerError(_INVALID)
    for line in data[len(_HEADER):].split(b"\n")[:-1]:
        if len(line) > 128:
            raise LedgerError(_INVALID)
        try:
            stamp, category, tool, outcome, reason = line.decode("ascii").split("\t")
            when = datetime.fromisoformat(stamp)
            if (when.tzinfo != UTC or when.microsecond or when.isoformat() != stamp
                    or not _valid(category, tool, outcome, reason or None)):
                raise ValueError
        except ValueError:
            raise LedgerError(_INVALID) from None
        yield when, category, tool, outcome, reason


def record(settings: Settings, *, category: str, tool: str, outcome: str, reason: str | None = None) -> dict:
    if not _valid(category, tool, outcome, reason):
        raise LedgerError("정해진 분류·도구·결과를 쓰고, 로컬 완료 외에는 사유를 하나 지정하세요.")
    with _locked(settings, write=True) as (file, data):
        if data:
            # Validate every row before appending to a pre-existing file.
            for _ in _rows(data):
                pass
        stamp = _now().isoformat()
        line = "\t".join((stamp, category, tool, outcome, reason or "")) + "\n"
        payload = (b"" if data else _HEADER) + line.encode("ascii")
        if len(data) + len(payload) > MAX_BYTES:
            raise LedgerError("기록 파일이 1MiB 한도에 도달했습니다. 파일을 다른 곳으로 옮긴 뒤 다시 시작하세요.")
        if file.write(payload) != len(payload):
            raise LedgerError("기록을 모두 저장하지 못했습니다. 파일 상태를 확인하세요.")
        os.fsync(file.fileno())
    return {"ok": True, "recorded_at": stamp, "outcome": outcome, "message": "직접 입력한 시도 한 건을 기록했습니다."}


def summary(settings: Settings, *, days: int = 30) -> dict:
    if type(days) is not int or not 1 <= days <= 365:
        raise LedgerError("조회 기간은 1~365일 사이의 정수로 입력하세요.")
    with _locked(settings, write=False) as (_, data):
        now = _now()
    start = now.date() - timedelta(days=days - 1)
    counts = dict.fromkeys(OUTCOMES, 0)
    categories, tools, fallbacks, unresolved = Counter(), Counter(), Counter(), Counter()
    for when, category, tool, outcome, reason in _rows(data):
        if when.date() < start or when > now:
            continue
        counts[outcome] += 1
        categories[category] += 1
        tools[tool] += 1
        if outcome in ("firecrawl", "other"):
            fallbacks[reason] += 1
        elif outcome == "unresolved":
            unresolved[reason] += 1
    total = sum(counts.values())
    return {
        "ok": True, "days": days, "zone": "UTC", "from_date": start.isoformat(), "through": now.isoformat(),
        "attempts": total, "outcomes": counts, "categories": categories, "tools": tools,
        "fallback_reasons": fallbacks, "unresolved_reasons": unresolved,
        "local_completion_ratio": counts["local"] / total if total else None,
        "scope": "직접 기록한 시도만 집계했습니다. 기록 누락이나 실제 Firecrawl 사용 여부는 확인할 수 없습니다.",
    }
