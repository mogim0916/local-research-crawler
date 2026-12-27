from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from datetime import UTC, datetime, timedelta
import os
from pathlib import Path
import stat
from types import SimpleNamespace

import pytest

from local_crawler import usage_ledger as ledger
from local_crawler.config import Settings


@pytest.fixture
def project(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    return Settings(db_path=tmp_path / "archive.db", bearer_token="PRIVATE" * 6, openai_api_key="PRIVATE",
                    searxng_url="https://PRIVATE/")


def _attempt(settings, **kwargs):
    fields = {"category": "search", "tool": "search_web", "outcome": "local"}
    return ledger.record(settings, **(fields | kwargs))


def _file():
    return Path.cwd() / ledger.FILENAME


def test_empty_has_no_side_effect_or_completion_claim(project):
    report = ledger.summary(project)
    assert report["days"] == 30 and report["attempts"] == 0
    assert report["local_completion_ratio"] is None
    assert set(report["outcomes"].values()) == {0}
    assert not report["fallback_reasons"] and "확인할 수 없" in report["scope"]
    assert not list(Path.cwd().iterdir())


def test_utc_period_all_outcomes_and_future(project, monkeypatch):
    today = datetime(2028, 3, 1, 1, tzinfo=UTC)
    monkeypatch.setattr(ledger, "_now", lambda: now)
    now = today - timedelta(days=1, hours=1, seconds=1)
    _attempt(project)
    now += timedelta(seconds=1)
    _attempt(project, category="monitor", tool="manage_monitors", outcome="other", reason="setup")
    _attempt(project, category="browser", tool="interact_page", outcome="firecrawl", reason="setup")
    now = today
    _attempt(project, outcome="unresolved", reason="blocked")
    _attempt(project)
    now += timedelta(seconds=1)
    _attempt(project)
    now = today
    report = ledger.summary(project, days=2)
    assert report["from_date"] == "2028-02-29" and report["zone"] == "UTC"
    assert report["attempts"] == 4 and report["local_completion_ratio"] == 0.25
    assert report["outcomes"] == {"local": 1, "other": 1, "firecrawl": 1, "unresolved": 1}
    assert report["fallback_reasons"] == {"setup": 2} and report["unresolved_reasons"] == {"blocked": 1}
    assert report["tools"]["interact_page"] == 1 and report["categories"]["search"] == 2
    assert ledger.summary(project, days=1)["attempts"] == 2
    assert ledger.summary(project, days=365)["attempts"] == 5


def test_one_ledger_beside_the_archive_wherever_the_command_runs(tmp_path, monkeypatch):
    settings = Settings(db_path=tmp_path / "state" / "archive.db")
    assert ledger.summary(settings)["attempts"] == 0 and not settings.db_path.parent.exists()
    _attempt(settings)
    other = tmp_path / "another"
    other.mkdir()
    monkeypatch.chdir(other)
    _attempt(settings, outcome="other", reason="missing")
    assert ledger.summary(settings)["local_completion_ratio"] == 0.5
    assert not list(other.iterdir()) and [p.name for p in settings.db_path.parent.iterdir()] == [ledger.FILENAME]


def test_private_fields_only(project, monkeypatch):
    monkeypatch.setattr(ledger, "_now", lambda: datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC))
    report = _attempt(project, tool="v2_search", outcome="firecrawl", reason="quality")
    path = _file()
    assert set(Path.cwd().iterdir()) == {path}
    assert path.read_bytes() == ledger._HEADER + b"2026-01-02T03:04:05+00:00\tsearch\tv2_search\tfirecrawl\tquality\n"
    assert "PRIVATE" not in str(report) + str(ledger.summary(project))
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o600


@pytest.mark.parametrize("days", [None, True, "1", -1, 0, 1.5, 366, 10**40])
def test_invalid_period(project, days):
    with pytest.raises(ledger.LedgerError):
        ledger.summary(project, days=days)
    assert not _file().exists()


@pytest.mark.parametrize("fields", [
    {"category": "홍길동"}, {"tool": "https://private.invalid/search?q=홍길동"}, {"tool": "x" * 200_000},
    {"tool": "search_web\n"}, {"outcome": "token"}, {"reason": "quality"}, {"outcome": "other"},
    {"outcome": "unresolved", "reason": "홍길동"}, {"outcome": "firecrawl", "reason": "something\telse"},
])
def test_non_enum_values_and_inconsistent_reason_not_recorded(project, fields):
    with pytest.raises(ledger.LedgerError) as error:
        _attempt(project, **fields)
    assert not _file().exists() and "홍길동" not in str(error.value)


def test_concurrent_first_creation_and_writes(project):
    def write(n):
        _attempt(project, tool="v2_map" if n % 2 else "map_docs", category="map")
        return ledger.summary(project)["attempts"]

    with ThreadPoolExecutor(max_workers=8) as pool:
        counts = list(pool.map(write, range(40)))
    assert min(counts) >= 1 and max(counts) == 40
    assert ledger.summary(project)["tools"] == {"v2_map": 20, "map_docs": 20}


def test_busy_timeout_without_overwrite(project, monkeypatch):
    _attempt(project)
    monkeypatch.setattr(ledger, "_LOCK_SECONDS", 0)
    with ledger._locked(project, write=True):
        with pytest.raises(ledger.LedgerError, match="사용 중"):
            _attempt(project)
    assert ledger.summary(project)["attempts"] == 1


@pytest.mark.parametrize("data", [
    b"", b"SQLite format 3\0PRIVATE", ledger._HEADER + b"PRIVATE\n", ledger._HEADER + b"\xff\n",
    ledger._HEADER + b"2026-01-01T12:00:00+00:00\tsearch\tPRIVATE\tlocal\t\n",
    ledger._HEADER + b"2026-01-01T12:00:00+00:00\tsearch\tsearch_web\tlocal\t",
    ledger._HEADER + b"2026-02-30T12:00:00+00:00\tsearch\tsearch_web\tlocal\t\n",
    ledger._HEADER + b"2026-01-01T12:00:00\tsearch\tsearch_web\tlocal\t\n",
    ledger._HEADER + b"X" * ledger.MAX_BYTES + b"\n",
], ids=["empty", "foreign", "columns", "encoding", "tool", "partial", "date", "zone", "oversize"])
def test_malformed_and_colliding_files_are_preserved(project, data, monkeypatch):
    monkeypatch.setattr(ledger, "_LOCK_SECONDS", 0)
    path = _file()
    path.touch(mode=0o600)
    path.write_bytes(data)
    for action in (_attempt, ledger.summary):
        with pytest.raises(ledger.LedgerError) as error:
            action(project)
        assert "PRIVATE" not in str(error.value)
        assert path.read_bytes() == data


@pytest.mark.parametrize("field", ["db_path", "jobs_path", "document_root"])
def test_reserved_path(project, field):
    conflict = replace(project, **{field: _file()})
    for action in (_attempt, ledger.summary):
        with pytest.raises(ledger.LedgerError):
            action(conflict)
    assert not _file().exists()


def test_file_replaced_during_open(project, monkeypatch):
    _attempt(project)
    path = _file()
    original = path.read_bytes()
    incoming = Path("incoming.log")
    incoming.touch(mode=0o600)
    incoming.write_bytes(original)
    real_open = os.open

    def replace_then_open(filename, flags, *args, **kwargs):
        if filename == path:
            incoming.replace(path)
        return real_open(filename, flags, *args, **kwargs)

    monkeypatch.setattr(os, "open", replace_then_open)
    with pytest.raises(ledger.LedgerError):
        _attempt(project)
    assert path.read_bytes() == original


def test_hardlink_to_valid_ledger_refused(project):
    _attempt(project)
    second = Path("another.log")
    second.hardlink_to(_file())
    original = second.read_bytes()
    for action in (_attempt, ledger.summary):
        with pytest.raises(ledger.LedgerError):
            action(project)
    assert second.read_bytes() == original


def test_reparse_point_and_symlink_rejected(project):
    for mode, attrs in [(stat.S_IFLNK, 0), (stat.S_IFREG, stat.FILE_ATTRIBUTE_REPARSE_POINT)]:
        info = SimpleNamespace(st_mode=mode, st_file_attributes=attrs, st_nlink=1)
        with pytest.raises(ledger.LedgerError):
            ledger._regular(info)
    if os.name == "posix":
        _file().symlink_to("missing-target")
        with pytest.raises(ledger.LedgerError):
            _attempt(project)
        assert not Path("missing-target").exists()


def test_capacity_preserves_earlier_rows(project, monkeypatch):
    _attempt(project)
    before = _file().read_bytes()
    monkeypatch.setattr(ledger, "MAX_BYTES", len(before))
    with pytest.raises(ledger.LedgerError, match="한도"):
        _attempt(project)
    assert _file().read_bytes() == before and ledger.summary(project)["attempts"] == 1
