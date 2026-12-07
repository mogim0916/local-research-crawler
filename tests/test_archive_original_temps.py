"""Read-only recovery of two exact OriginalStore crash windows, synthetic only."""
import asyncio
import os
import subprocess
import threading

import pytest

from local_crawler import archive_bundle as core
from local_crawler import archive_sync_bundle as codec
from local_crawler import originals
from test_archive_bundle import _raw_rows, sample as _sample

sample = _sample
SECRET = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
PASSWORD = "a test password"


def _source_state(db):
    root = core._fs(db.parent / "originals")
    result = {}
    for path in root.rglob("*"):
        if path.is_file():
            info = path.lstat()
            result[path.relative_to(root).as_posix()] = (
                path.read_bytes(), info.st_dev, info.st_ino, info.st_nlink, info.st_size, info.st_mtime_ns)
    return result


def _artifact(sample, linked):
    source = next(core._fs(sample[0].parent / "originals").rglob("*.pdf"))
    temporary = source.parent / ".original-abcdef01"
    if linked:
        os.link(source, temporary)
    else:
        temporary.write_bytes(b"unfinished synthetic acquisition")
    return core._normal(source), core._normal(temporary)


@pytest.mark.parametrize("kind", ["bundle", "library"])
@pytest.mark.parametrize("linked", [False, True], ids=["before-link", "after-link"])
def test_crash_artifacts_roundtrip_without_source_changes(sample, tmp_path, monkeypatch, kind, linked):
    db, scratch = sample
    source, temporary = _artifact(sample, linked)
    before, rows = _source_state(db), _raw_rows(db)
    original_name = source.relative_to(db.parent).as_posix()
    temporary_name = temporary.relative_to(db.parent).as_posix()
    real_open, real_write = core.os.open, core._write_zip
    def do_not_open_temporary(path, *args, **kwargs):
        assert core._normal(path) != temporary, "Unverified temporary bytes must never be read"
        return real_open(path, *args, **kwargs)
    def check_private_copy(encrypted, entries, paths, *args, **kwargs):
        if linked and original_name in paths:
            assert paths[original_name] != source
            assert core._fs(paths[original_name]).stat().st_nlink == 1
            assert scratch in paths[original_name].parents
        assert temporary_name not in paths
        return real_write(encrypted, entries, paths, *args, **kwargs)
    monkeypatch.setattr(core.os, "open", do_not_open_temporary)
    monkeypatch.setattr(core, "_write_zip", check_private_copy)
    destination = tmp_path / "restored"
    if kind == "bundle":
        output = tmp_path / "export.lrc-archive"
        result = core.export_bundle(db, output, PASSWORD, scratch_root=scratch, min_free_bytes=0)
        restored = core.stage_bundle(output, PASSWORD, destination, scratch_root=scratch, min_free_bytes=0)
        files = result["manifest"]["entries"]
    else:
        output = tmp_path / "objects"
        output.mkdir()
        result = codec.build_library(db, output, SECRET, scratch_root=scratch, min_free_bytes=0)
        restored = codec.restore_library(result["snapshot"]["path"], SECRET, destination,
                                         {item["object_id"]: item["path"] for item in result["packs"]},
                                         scratch_root=scratch, min_free_bytes=0)
        assert codec.inspect_library(result["snapshot"]["path"], SECRET,
                                     scratch_root=scratch, min_free_bytes=0) == result["manifest"]
        unchanged = codec.build_library(db, output, SECRET, previous=result["manifest"],
                                        scratch_root=scratch, min_free_bytes=0)
        assert not unchanged["changed"] and unchanged["manifest"] == result["manifest"]
        files = result["manifest"]["files"]
    assert restored["manifest"] == result["manifest"]
    assert temporary_name not in files
    report = result["manifest"]["originals"]["unpublished_temporaries"]
    assert report == [{"name": temporary_name, "size": core._fs(temporary).stat().st_size,
                       "nlink": 2 if linked else 1}]
    assert _source_state(db) == before
    assert _raw_rows(db) == rows == _raw_rows(destination / "archive.db")
    assert core._fs(destination / original_name).read_bytes() == core._fs(source).read_bytes()
    assert core._fs(destination / original_name).stat().st_nlink == 1
    assert not core._fs(destination / temporary_name).exists()
    assert not list(scratch.iterdir())
    if linked:
        with pytest.raises(core.BundleError, match="one link"):
            with core._open_file(source):
                pytest.fail("Normal file reader must still reject the legacy source hard link")


@pytest.mark.parametrize("damage", ["outside-link", "third-link", "second-canonical", "unknown-name", "corrupt"])
def test_other_aliases_and_corruption_still_refuse_export(sample, tmp_path, damage):
    source = next(core._fs(sample[0].parent / "originals").rglob("*.pdf"))
    if damage == "outside-link":
        os.link(source, tmp_path / "outside.pdf")
    elif damage == "second-canonical":
        os.link(source, source.with_suffix(".docx"))
    elif damage == "unknown-name":
        source.with_name(".original-unrecognized").write_bytes(b"keep unknown bytes")
    else:
        os.link(source, source.parent / ".original-abcdef01")
        if damage == "third-link":
            os.link(source, tmp_path / "outside.pdf")
        else:
            source.write_bytes(b"corrupted canonical and temporary inode")
    before = _source_state(sample[0])
    with pytest.raises(core.BundleError):
        core.export_bundle(sample[0], tmp_path / "export.lrc-archive", PASSWORD,
                           scratch_root=sample[1], min_free_bytes=0)
    assert _source_state(sample[0]) == before
    assert not list(sample[1].iterdir())
    assert not (tmp_path / "export.lrc-archive").exists()


def test_unverified_temporary_hardlinked_outside_is_never_read_or_sent(sample, tmp_path, monkeypatch):
    source = next(core._fs(sample[0].parent / "originals").rglob("*.pdf"))
    outside = tmp_path / "outside"
    outside.write_bytes(b"synthetic outside secret")
    temporary = core._normal(source.parent / ".original-abcdef01")
    os.link(outside, core._fs(temporary))
    real_open = core.os.open
    def no_temporary_open(path, *args, **kwargs):
        assert core._normal(path) != temporary
        return real_open(path, *args, **kwargs)
    monkeypatch.setattr(core.os, "open", no_temporary_open)
    result = core.export_bundle(sample[0], tmp_path / "export.lrc-archive", PASSWORD,
                                scratch_root=sample[1], min_free_bytes=0)
    assert len(result["manifest"]["originals"]["unpublished_temporaries"]) == 1
    assert all(".original-" not in name for name in result["manifest"]["entries"])
    assert outside.read_bytes() == b"synthetic outside secret" and outside.stat().st_nlink == 2


def test_alias_mutation_during_copy_aborts_and_cleans_private_files(sample, tmp_path, monkeypatch):
    source, _ = _artifact(sample, True)
    real_check = core._Budget.check
    active, modified = False, False
    def mutate(self, path=None, required=0, phase=None):
        nonlocal active, modified
        real_check(self, path, required, phase)
        if phase == "recover_original":
            active = True
        elif active and not modified:
            # The source read descriptor has been opened and its first chunk read.
            core._fs(source).write_bytes(b"source changed during the read")
            modified = True
    monkeypatch.setattr(core._Budget, "check", mutate)
    with pytest.raises(core.BundleError, match="aliases changed"):
        core.export_bundle(sample[0], tmp_path / "export.lrc-archive", PASSWORD,
                           scratch_root=sample[1], min_free_bytes=0)
    assert modified
    assert not list(sample[1].iterdir())
    assert not (tmp_path / "export.lrc-archive").exists()


def test_alias_copy_cancel_preserves_source_and_unrelated_scratch(sample, tmp_path):
    _artifact(sample, True)
    before = _source_state(sample[0])
    marker = sample[1] / "other-job"
    marker.write_bytes(b"keep")
    cancel = threading.Event()
    def progress(state):
        if state["phase"] == "recover_original":
            cancel.set()
    with pytest.raises(core.BundleCancelled):
        core.export_bundle(sample[0], tmp_path / "export.lrc-archive", PASSWORD,
                           scratch_root=sample[1], min_free_bytes=0, cancel=cancel, progress=progress)
    assert _source_state(sample[0]) == before
    assert list(sample[1].iterdir()) == [marker]
    assert marker.read_bytes() == b"keep"
    assert not (tmp_path / "export.lrc-archive").exists()


def test_temporary_report_is_strict_bounded_and_optional(sample, tmp_path, monkeypatch):
    base = core._original_report({}, set(), 0)
    assert core._reported_temporaries(base) is None
    assert codec._originals_report(base, {}) is None
    record = {"name": "originals/ab/.original-abcdefgh", "size": 0, "nlink": 1}
    assert core._reported_temporaries(base | {"unpublished_temporaries": [record]}) == [record]
    with pytest.raises(core.BundleError):
        core._reported_temporaries(base | {"unpublished_temporaries": [record], "unknown": []})
    malformed = [None, [record, record], [record | {"path": "outside"}], [record | {"size": True}],
                 [record | {"nlink": 0}], [record | {"name": "../.original-abcdefgh"}],
                 [record] * (core._MAX_TEMPORARIES + 1)]
    for value in malformed:
        report = base | {"unpublished_temporaries": value}
        with pytest.raises(core.BundleError):
            core._reported_temporaries(report)
        with pytest.raises(core.BundleError):
            codec._originals_report(report, {})
    _artifact(sample, False)
    monkeypatch.setattr(core, "_MAX_TEMPORARIES", 0)
    with pytest.raises(core.BundleError, match="report limit"):
        core.export_bundle(sample[0], tmp_path / "export.lrc-archive", PASSWORD,
                           scratch_root=sample[1], min_free_bytes=0)
    assert not list(sample[1].iterdir())


def test_general_inventory_requires_report_and_still_refuses_legacy_links(sample):
    _, temporary = _artifact(sample, True)
    budget = core._Budget(None, None, 10, 0)
    with pytest.raises(core.BundleError):
        core._inventory(sample[0].parent / "originals", budget)
    with pytest.raises(core.BundleError, match="hard links"):
        core._inventory(sample[0].parent / "originals", budget, temporaries=[])
    assert core._fs(temporary).stat().st_nlink == 2


@pytest.mark.skipif(os.name != "nt", reason="Windows exclusive rename publication")
def test_future_windows_publication_has_no_hardlink_window(tmp_path, monkeypatch):
    def forbid_link(*args, **kwargs):
        pytest.fail("Windows OriginalStore publication must use exclusive rename")
    monkeypatch.setattr(originals.os, "link", forbid_link)
    store = originals.OriginalStore(tmp_path / "archive.db")
    ref = store.save(b"new bytes", "pdf", url="https://example.org/a", fetched_at=1)
    store.save(b"new bytes", "pdf", url="https://example.org/b", fetched_at=2)
    assert store.read(ref) == b"new bytes"
    assert all(path.stat().st_nlink == 1 and not path.name.startswith(".original-")
               for path in store.root.rglob("*") if path.is_file())


def test_temporary_symlink_is_not_ignored(sample, tmp_path):
    source = next(core._fs(sample[0].parent / "originals").rglob("*.pdf"))
    temporary = source.parent / ".original-abcdef01"
    try:
        temporary.symlink_to(source)
    except OSError:
        pytest.skip("Synthetic symlink creation requires Windows developer mode or permission")
    with pytest.raises(core.BundleError):
        core.export_bundle(sample[0], tmp_path / "export.lrc-archive", PASSWORD,
                           scratch_root=sample[1], min_free_bytes=0)


def test_restore_skips_legacy_hardlink_cache_without_reading_it(sample, tmp_path, monkeypatch):
    source, temporary = _artifact(sample, True)
    before = _source_state(sample[0])
    output = tmp_path / "objects"
    output.mkdir()
    result = codec.build_library(sample[0], output, SECRET, scratch_root=sample[1], min_free_bytes=0)
    real_open, real_hash = core._open_file, core._hash_file
    def guarded_open(path):
        assert core._normal(path) not in (source, temporary), "Legacy cache bytes must not be opened"
        return real_open(path)
    def guarded_hash(path, budget):
        assert core._normal(path) not in (source, temporary), "Legacy cache must not be hashed"
        return real_hash(path, budget)
    monkeypatch.setattr(core, "_open_file", guarded_open)
    monkeypatch.setattr(core, "_hash_file", guarded_hash)
    packs = {item["object_id"]: item["path"] for item in result["packs"]}
    for name in ("first-restored", "second-restored"):
        destination = tmp_path / name
        codec.restore_library(result["snapshot"]["path"], SECRET, destination, packs,
                              cached_roots=[sample[0].parent], scratch_root=sample[1], min_free_bytes=0)
        original_name = source.relative_to(sample[0].parent)
        assert core._fs(destination / original_name).read_bytes() == before[original_name.relative_to("originals").as_posix()][0]
        assert core._fs(destination / original_name).stat().st_nlink == 1
    assert _source_state(sample[0]) == before
    assert core._fs(temporary).stat().st_nlink == 2


@pytest.mark.skipif(os.name != "nt", reason="Windows directory reparse points")
@pytest.mark.parametrize("location", ["cache-root", "originals-child", "temporary-artifact"])
def test_junctions_remain_rejected(sample, tmp_path, location):
    source = next(core._fs(sample[0].parent / "originals").rglob("*.pdf"))
    cache = tmp_path / "cache"
    if location == "cache-root":
        junction, target = cache, sample[0].parent
    elif location == "originals-child":
        cache.mkdir()
        junction, target = cache / "originals", sample[0].parent / "originals"
    else:
        junction, target = core._normal(source.parent / ".original-abcdef01"), tmp_path / "outside"
        target.mkdir()
    operation = subprocess.run(["cmd.exe", "/c", "mklink", "/J", str(junction), str(target)],
                               capture_output=True, timeout=10)
    if operation.returncode:
        pytest.skip("Synthetic junction creation unavailable on this temporary volume")
    if location == "temporary-artifact":
        with pytest.raises(core.BundleError):
            core.export_bundle(sample[0], tmp_path / "export.lrc-archive", PASSWORD,
                               scratch_root=sample[1], min_free_bytes=0)
        return
    output = tmp_path / "objects"
    output.mkdir()
    result = codec.build_library(sample[0], output, SECRET, scratch_root=sample[1], min_free_bytes=0)
    with pytest.raises(core.BundleError, match="links or reparse"):
        codec.restore_library(result["snapshot"]["path"], SECRET, tmp_path / "restored",
                              {item["object_id"]: item["path"] for item in result["packs"]},
                              cached_roots=[cache], scratch_root=sample[1], min_free_bytes=0)
    assert not (tmp_path / "restored").exists()


def test_restored_pc_diagnostic_difference_does_not_publish(sample, tmp_path):
    _artifact(sample, False)
    before = _source_state(sample[0])
    objects_a, objects_b = tmp_path / "objects-a", tmp_path / "objects-b"
    objects_a.mkdir()
    objects_b.mkdir()
    events_a, events_b = [], []
    first = codec.build_library(sample[0], objects_a, SECRET, scratch_root=sample[1],
                                min_free_bytes=0, progress=events_a.append)
    destination = tmp_path / "replica"
    codec.restore_library(first["snapshot"]["path"], SECRET, destination,
                          {item["object_id"]: item["path"] for item in first["packs"]},
                          scratch_root=sample[1], min_free_bytes=0)
    assert not list(core._fs(destination / "originals").rglob(".original-*"))
    second = codec.build_library(destination / "archive.db", objects_b, SECRET,
                                 previous=first["manifest"], scratch_root=sample[1],
                                 min_free_bytes=0, progress=events_b.append)
    assert not second["changed"] and second["snapshot"] is None and second["packs"] == []
    assert second["manifest"] == first["manifest"]
    assert "unpublished_temporaries" in second["manifest"]["originals"]
    assert not list(objects_b.iterdir())
    assert {"phase": "unpublished_temporaries", "done": 1, "total": 1} in events_a
    assert {"phase": "unpublished_temporaries", "done": 0, "total": 0} in events_b
    assert _source_state(sample[0]) == before


def test_prepare_does_not_treat_new_temporary_diagnostic_as_local_drift(sample, tmp_path):
    from test_archive_sync import _peer, _restart, _seed, _write

    async def scenario():
        a, remote = await _seed(sample, tmp_path)
        assert await a.sync.finish()
        _artifact(sample, False)
        before = _source_state(sample[0])
        b = _peer(tmp_path, "b", remote=remote)
        active = await b.sync.prepare()
        await b.sync.mark_running()
        _write(active, "new remote content")
        assert await b.sync.finish()
        assert remote.head["head_revision"] == 2
        resumed = _restart(a, remote)
        selected = await asyncio.wait_for(resumed.prepare(), timeout=30)
        assert selected != a.db
        assert _raw_rows(selected) == _raw_rows(active)
        assert a.library.load()["phase"] == "clean"
        assert a.library.load()["conflict"] is None
        assert _source_state(sample[0]) == before
    asyncio.run(scenario())
