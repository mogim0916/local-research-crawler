"""Offline compatibility of optional visual captures with both archive formats."""

from datetime import UTC, datetime
from unittest.mock import patch

import pytest

from local_crawler import archive_bundle as core, archive_sync_bundle as codec
from local_crawler.archive import Archive
from local_crawler.config import Settings
from local_crawler.desktop.archive_sync import ArchiveSync
from local_crawler.service import CrawlerService
from pdf_factory import make_blank_pdf
from test_archive_bundle import _raw_rows, sample as _sample
from test_archive_sync import SECRET, _files, _peer, _restart, _seed
from test_pdf_page import URL, Fetcher, args, denied

sample = _sample


def _service(db):
    settings = Settings(db_path=db, document_root=db.parent / "synthetic")
    return CrawlerService(settings, fetcher=Fetcher())


async def test_scan_only_portable_backup_keeps_repeated_acquisitions(tmp_path, monkeypatch):
    source = _service(tmp_path / "source" / "archive.db")
    db = source.archive.path
    try:
        with source.archive._connect() as connection:
            previous_schema = core._schema_rows(connection)
            assert "archive_pdf_visual" not in core._schema(connection)
        assert not ArchiveSync._has_data(db)
        raw = source.fetcher.raw = make_blank_pdf(2)
        with patch("local_crawler.service.datetime", wraps=datetime) as clock:
            clock.now.return_value = datetime(2026, 1, 2, microsecond=123456, tzinfo=UTC)
            first = await source.parse_document(URL, pages="1", allow_visual_only=True)
            clock.now.return_value = datetime(2026, 1, 2, microsecond=123457, tzinfo=UTC)
            latest = await source.parse_document(URL, pages="2", allow_visual_only=True)
        assert args(first)["acquisition_sha256"] != args(latest)["acquisition_sha256"]
        assert source.originals.stats()["size_bytes"] == len(raw)
    finally:
        await source.aclose()

    # Detect the rows independently of the separate originals directory.
    with monkeypatch.context() as previous:
        previous.setattr(ArchiveSync, "_has_originals", staticmethod(lambda *_: False))
        assert ArchiveSync._has_data(db)
    scratch, output = tmp_path / "scratch", tmp_path / "out"
    scratch.mkdir()
    output.mkdir()
    bundle = output / "scans.lrc-archive"
    destination = tmp_path / "restored"
    report = core.export_bundle(db, bundle, SECRET, scratch_root=scratch)["manifest"]
    assert report["database"]["archive_pdf_visual"]["count"] == 2
    assert all(report["database"][name]["count"] == 0 for name in ("archive_pages", "archive_fts"))
    assert len(report["originals"]["existing_referenced"]) == 1
    originals = _files(db)
    with monkeypatch.context() as previous:
        previous.setattr(core, "_known_schema", lambda: (previous_schema,))
        with pytest.raises(core.BundleError, match="Unsupported archive database schema"):
            core.stage_bundle(bundle, SECRET, destination, scratch_root=scratch)
    assert not destination.exists() and not list(scratch.iterdir())
    assert core.stage_bundle(bundle, SECRET, destination, scratch_root=scratch)["manifest"] == report
    restored = _service(destination / "archive.db")
    try:
        restored.fetcher.raw = None
        assert _files(restored.archive.path) == originals == _files(db)
        with restored.archive._connect() as connection:
            stamps = connection.execute("SELECT fetched_at FROM archive_pdf_visual ORDER BY fetched_at")
            assert [row[0] for row in stamps] == [
                datetime.fromisoformat(result["fetched_at"]).timestamp() for result in (first, latest)]
        denied(await restored.read_pdf_page(**args(first)), "acquisition_sha256_mismatch")
        page = await restored.read_pdf_page(**args(latest), pixels=True)
        assert page._png and page.metadata["parent"]["captured_at"] == latest["fetched_at"]
        assert page.metadata["page_number"] == 2 and not restored.fetcher.calls
    finally:
        await restored.aclose()


async def test_legacy_snapshot_rejection_preserves_replica_until_upgrade(sample, tmp_path, monkeypatch):
    seed, remote = await _seed(sample, tmp_path)
    assert await seed.sync.finish()
    replica = _peer(tmp_path, "b", remote=remote)
    old_db = await replica.sync.prepare()
    await replica.sync.mark_running()
    assert await replica.sync.finish()
    before, rows, files = replica.library.load(), _raw_rows(old_db), _files(old_db)
    assert "archive_pdf_visual" not in replica.library.load_manifest(before["base_object"])["database"]

    writer = _restart(seed, remote)
    db = await writer.prepare()
    await writer.mark_running()
    service = _service(db)
    try:
        service.fetcher.raw = make_blank_pdf(1)
        capture = await service.parse_document(URL, allow_visual_only=True)
    finally:
        await service.aclose()
    assert await writer.finish()
    head = await remote.library()

    # Reproduce the previous reader's strict manifest table list, without a git checkout.
    check = codec._report

    def legacy_report(report):
        if "archive_pdf_visual" in report:
            raise core.BundleError("unsupported table")
        check(report)

    with monkeypatch.context() as previous:
        previous.setattr(codec, "_report", legacy_report)
        old_reader = _restart(replica, remote)
        with pytest.raises(core.BundleError, match="unsupported table"):
            await old_reader.prepare()
        assert not await old_reader.finish() and replica.manager.release is None
    assert replica.library.load() == before and await remote.library() == head
    assert _raw_rows(old_db) == rows and _files(old_db) == files

    upgraded = _restart(replica, remote)
    restored = await upgraded.prepare()
    assert restored != old_db and _raw_rows(restored) == rows
    assert _files(restored) == _files(db) and _files(old_db) == files
    await upgraded.mark_running()
    stored = Archive(restored).get_visual_pdf(URL)
    assert stored["acquisition_sha256"] == args(capture)["acquisition_sha256"]
    assert await upgraded.finish() and await remote.library() == head
