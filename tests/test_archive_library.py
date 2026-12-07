"""Private journal/cache behavior using small synthetic files only."""
from copy import deepcopy
from contextlib import contextmanager
import hashlib
import json
import os
from pathlib import Path
import subprocess
import threading

import pytest

from local_crawler.desktop import library
from local_crawler.desktop.library import LibraryError, LibraryStore
from local_crawler.fs_paths import path_for_io

FP = "f" * 64
KEY_ID = "a" * 64
OBJECT = "1" * 32
PACK = "2" * 32


@pytest.fixture
def store(tmp_path):
    return LibraryStore(tmp_path / "library", tmp_path / "configured.db", FP)


def manifest(*, packed=False):
    file_hash = hashlib.sha256(b"synthetic-pdf").hexdigest()
    return {"format": "local-crawler-library-snapshot", "version": 1, "key_id": KEY_ID,
            "database": {name: {"count": 0, "sha256": "0" * 64}
                         for name in ("archive_pages", "archive_fts")},
            "database_file": {"size": 1, "sha256": "0" * 64},
            "originals": {"existing_referenced": [], "missing_referenced": [],
                          "invalid_reference_count": 0, "size_mismatched_references": [],
                          "unreferenced_documents": []},
            "files": {f"originals/{file_hash[:2]}/{file_hash}.pdf": {
                "size": 13, "sha256": file_hash, "pack_id": PACK}} if packed else {}}


def publication(store, *, packed=True):
    job_id, job = store.new_job()
    def descriptor(object_id, kind, name, data):
        path = job / name
        with path_for_io(path).open("xb") as stream:
            stream.write(data)
        return {"object_id": object_id, "kind": kind, "path": path,
                "size": len(data), "sha256": hashlib.sha256(data).hexdigest()}
    return job_id, {"changed": True, "manifest": manifest(packed=packed),
                    "snapshot": descriptor(OBJECT, "snapshot", "snapshot.object", b"encrypted-snapshot"),
                    "packs": [descriptor(PACK, "pack", "pack.object", b"encrypted-pack")] if packed else [],
                    "pack_ids": [PACK] if packed else []}


def pending_state(store, pending):
    state = store.load()
    return {**state, "key_id": KEY_ID, "phase": "pending", "pending": pending}


def test_missing_journal_defaults_and_no_archive_creation(store):
    expected = {"version": 1, "project_fp": FP, "active": "configured", "key_id": None,
                "base_revision": 0, "base_object": None, "phase": "clean", "pending": None, "conflict": None}
    assert store.load() == expected
    assert store.active_db(expected) == store.configured_db
    assert not store.configured_db.exists() and not (store.root / "sync.json").exists()
    assert (store.root / "scratch").is_dir()
    store.save(expected)
    assert store.load() == expected
    assert set(json.loads((store.root / "sync.json").read_bytes())) == set(expected)


@pytest.mark.parametrize("field,value", [
    ("version", True), ("version", 2), ("project_fp", "e" * 64), ("active", "../outside"),
    ("key_id", "bad"), ("base_revision", True), ("base_revision", -1),
    ("base_object", OBJECT), ("phase", "unknown"), ("phase", "publishing"),
    ("phase", "conflict"), ("pending", {}), ("conflict", {}), ("secret", "hidden"),
])
def test_invalid_state_rejected_without_write(store, field, value):
    initial = store.load()
    store.save(initial)
    prior = (store.root / "sync.json").read_bytes()
    with pytest.raises(LibraryError) as caught:
        store.save({**initial, field: value})
    assert (store.root / "sync.json").read_bytes() == prior
    assert "hidden" not in str(caught.value) and str(value) not in str(caught.value)


@pytest.mark.parametrize("raw", [b'{"version":1,"version":1}', b'{"value":NaN}',
                                  b"[" * 1100 + b"]" * 1100, b"x" * (1024 * 1024 + 1), b"{}"],
                         ids=["duplicate", "nan", "recursion", "oversized", "empty"])
def test_bad_journal_fails_closed_and_cannot_be_overwritten(store, raw):
    initial = store.load()
    (store.root / "sync.json").write_bytes(raw)
    with pytest.raises(LibraryError):
        store.load()
    with pytest.raises(LibraryError):
        store.save(initial)
    assert (store.root / "sync.json").read_bytes() == raw


@pytest.mark.parametrize("stage", ["fsync", "replace"])
def test_failed_journal_save_keeps_previous_exact_bytes(store, monkeypatch, stage):
    initial = store.load()
    store.save(initial)
    prior = (store.root / "sync.json").read_bytes()
    def fail(*args, **kwargs):
        raise OSError("synthetic failure")
    monkeypatch.setattr(library.os, stage, fail)
    with pytest.raises(LibraryError):
        store.save({**initial, "phase": "running"})
    assert (store.root / "sync.json").read_bytes() == prior
    assert not list(store.root.glob(".pending-*"))


def test_job_and_version_ids_are_exclusively_reserved_without_overwrite(store, monkeypatch):
    first_job, job = store.new_job()
    assert len(first_job) == 32 and job.is_dir()
    marker = job / "preserved"
    marker.write_bytes(b"old-job")
    second_id = "3" * 32
    values = iter([first_job, second_id])
    monkeypatch.setattr(library.secrets, "token_hex", lambda _: next(values))
    assert store.new_job() == (second_id, store.root / "jobs" / second_id)
    assert marker.read_bytes() == b"old-job"
    monkeypatch.setattr(library.secrets, "token_hex", lambda _: "4" * 32)
    version_id, version = store.new_version()
    assert version == store.version_path(version_id) and not version.exists()
    assert (version.parent / ("." + version_id + ".reserved")).is_file()
    with pytest.raises(LibraryError):
        store.new_version()


def test_active_version_requires_existing_regular_db_and_never_changes_configured(store):
    version_id, version = store.new_version()
    state = {**store.load(), "active": version_id, "key_id": KEY_ID,
             "base_revision": 1, "base_object": OBJECT}
    with pytest.raises(LibraryError):
        store.active_db(state)
    version.mkdir()
    with pytest.raises(LibraryError):
        store.active_db(state)
    database = version / "archive.db"
    database.write_bytes(b"synthetic-db")
    assert store.active_db(state) == database
    store.save(state)
    assert store.load() == state and not store.configured_db.exists()
    alias = version / "alias"
    os.link(database, alias)
    with pytest.raises(LibraryError):
        store.active_db(state)


def test_manifest_immutable_idempotent_checksum_and_corruption_preservation(store):
    value = manifest()
    store.save_manifest(OBJECT, value)
    path = store.root / "manifests" / (OBJECT + ".json")
    before = path.read_bytes()
    store.save_manifest(OBJECT, deepcopy(value))
    assert store.load_manifest(OBJECT) == value and path.read_bytes() == before
    changed = deepcopy(value)
    changed["database_file"]["size"] = 2
    with pytest.raises(LibraryError):
        store.save_manifest(OBJECT, changed)
    assert path.read_bytes() == before
    envelope = json.loads(before)
    envelope["sha256"] = "0" * 64
    path.write_text(json.dumps(envelope), encoding="utf-8")
    corrupt = path.read_bytes()
    with pytest.raises(LibraryError):
        store.load_manifest(OBJECT)
    with pytest.raises(LibraryError):
        store.save_manifest(OBJECT, value)
    assert path.read_bytes() == corrupt


def test_manifest_rejects_duplicate_secret_and_over_budget_before_persist(store, monkeypatch):
    with pytest.raises(LibraryError):
        store.save_manifest(OBJECT, {**manifest(), "secret": "sensitive"})
    store.save_manifest(OBJECT, manifest())
    path = store.root / "manifests" / (OBJECT + ".json")
    before = path.read_bytes()
    path.write_bytes(before[:-1] + b',"version":1}')
    with pytest.raises(LibraryError):
        store.load_manifest(OBJECT)
    monkeypatch.setattr(library, "_MAX_MANIFEST", 100)
    with pytest.raises(LibraryError):
        store.save_manifest("5" * 32, manifest())
    assert not (store.root / "manifests" / ("5" * 32 + ".json")).exists()


def test_pending_roundtrip_relative_paths_separate_manifest_and_recovery(store):
    job_id, result = publication(store)
    pending = store.make_pending(result, job_id, 0)
    assert pending["snapshot"]["path"] == "snapshot.object"
    assert pending["packs"][0]["path"] == "pack.object"
    state = pending_state(store, pending)
    store.save(state)
    reopened = LibraryStore(store.root, store.configured_db, FP)
    assert reopened.load_pending(reopened.load()) == result
    journal = (store.root / "sync.json").read_bytes()
    for word in (b"manifest", b"proof", b"secret", str(store.root).encode()):
        assert word not in journal
    assert not store.configured_db.exists()


@pytest.mark.parametrize("operation", ["make", "load"])
@pytest.mark.parametrize("interrupt", ["pre_cancel", "stream_cancel", "stream_timeout", "invalid_timeout"])
def test_pending_hash_cancellation_and_timeout_preserve_every_file(store, monkeypatch, operation, interrupt):
    job_id, result = publication(store)
    data = b"s" * (3 * 1024 * 1024)
    result["snapshot"]["path"].write_bytes(data)
    result["snapshot"].update(size=len(data), sha256=hashlib.sha256(data).hexdigest())
    state = store.load()
    if operation == "load":
        state = pending_state(store, store.make_pending(result, job_id, 0))
    store.save(state)
    before = {p.relative_to(store.root): p.read_bytes() for p in store.root.rglob("*") if p.is_file()}
    cancel = threading.Event()
    opened, reads = [], []
    clock = [100.0]
    original_open = library.core._open_file

    @contextmanager
    def interrupting_open(path):
        opened.append(path)
        with original_open(path) as stream:
            class Reader:
                def read(self, size):
                    chunk = stream.read(size)
                    reads.append(len(chunk))
                    if interrupt == "stream_cancel":
                        cancel.set()
                    elif interrupt == "stream_timeout":
                        clock[0] += 2
                    return chunk
            yield Reader()

    monkeypatch.setattr(library.core, "_open_file", interrupting_open)
    if interrupt == "pre_cancel":
        cancel.set()
    if interrupt == "stream_timeout":
        monkeypatch.setattr(library.core.time, "monotonic", lambda: clock[0])
    timeout = 0 if interrupt == "invalid_timeout" else 1
    with pytest.raises(LibraryError) as caught:
        if operation == "make":
            store.make_pending(result, job_id, 0, cancel=cancel, timeout=timeout)
        else:
            store.load_pending(state, cancel=cancel, timeout=timeout)
    assert str(caught.value) == library._ERROR
    if interrupt in {"pre_cancel", "invalid_timeout"}:
        assert not opened and not reads
    else:
        assert opened == [result["snapshot"]["path"]]
        assert reads == [1024 * 1024]  # Do not hash the remaining two MiB or open the pack.
    after = {p.relative_to(store.root): p.read_bytes() for p in store.root.rglob("*") if p.is_file()}
    assert after == before


@pytest.mark.parametrize("mutation", ["outside", "relative", "wrong_size", "wrong_hash", "wrong_kind",
                                       "duplicate_pack", "missing_pack", "extra", "snapshot_pack_collision"])
def test_make_pending_rejects_bad_descriptors_before_manifest_cache(store, tmp_path, mutation):
    job_id, value = publication(store)
    if mutation == "outside":
        outside = tmp_path / "outside.object"
        outside.write_bytes(b"encrypted-snapshot")
        value["snapshot"]["path"] = outside
    elif mutation == "relative":
        value["snapshot"]["path"] = Path("snapshot.object")
    elif mutation == "wrong_size":
        value["snapshot"]["size"] += 1
    elif mutation == "wrong_hash":
        value["snapshot"]["sha256"] = "0" * 64
    elif mutation == "wrong_kind":
        value["snapshot"]["kind"] = "pack"
    elif mutation == "duplicate_pack":
        value["pack_ids"].append(PACK)
    elif mutation == "missing_pack":
        value["pack_ids"] = []
    elif mutation == "extra":
        value["proof"] = "sensitive"
    else:
        value["snapshot"]["object_id"] = PACK
    with pytest.raises(LibraryError):
        store.make_pending(value, job_id, 0)
    assert not list((store.root / "manifests").iterdir())


@pytest.mark.parametrize("mutation", ["traversal", "absolute", "backslash", "wrong_key", "missing", "tampered"])
def test_load_pending_rejects_unsafe_or_corrupt_references(store, mutation):
    job_id, value = publication(store)
    pending = store.make_pending(value, job_id, 0)
    state = pending_state(store, pending)
    if mutation == "traversal":
        pending["snapshot"]["path"] = "../outside.object"
    elif mutation == "absolute":
        pending["snapshot"]["path"] = "/outside.object"
    elif mutation == "backslash":
        pending["snapshot"]["path"] = "folder\\snapshot.object"
    elif mutation == "wrong_key":
        state["key_id"] = "b" * 64
    elif mutation == "missing":
        value["snapshot"]["path"].unlink()
    else:
        value["snapshot"]["path"].write_bytes(b"changed-ciphertext")
    with pytest.raises(LibraryError):
        store.load_pending(state)


def test_conflict_state_preserves_both_pointers_and_has_strict_fields(store):
    initial = store.load()
    conflict = {"remote_revision": 3, "remote_object": OBJECT, "version": None}
    state = {**initial, "phase": "conflict", "conflict": conflict}
    store.save(state)
    assert store.load() == state and store.active_db(state) == store.configured_db
    for change in ({"remote_revision": 0}, {"remote_object": "../bad"}, {"version": "../bad"}, {"proof": "secret"}):
        with pytest.raises(LibraryError):
            store.save({**state, "conflict": {**conflict, **change}})


def test_pending_requires_bound_key_and_expected_revision(store):
    job_id, value = publication(store)
    pending = store.make_pending(value, job_id, 0)
    state = pending_state(store, pending)
    for change in ({"key_id": None}, {"base_revision": 1, "base_object": OBJECT}):
        with pytest.raises(LibraryError):
            store.save({**state, **change})


def test_symlink_root_and_pending_file_rejected(tmp_path):
    actual = tmp_path / "actual"
    actual.mkdir()
    alias = tmp_path / "alias"
    try:
        alias.symlink_to(actual, target_is_directory=True)
    except OSError:
        pytest.skip("Directory symlink permission unavailable")
    with pytest.raises(LibraryError):
        LibraryStore(alias, tmp_path / "configured.db", FP)
    store = LibraryStore(actual / "library", tmp_path / "configured.db", FP)
    job_id, value = publication(store, packed=False)
    source = value["snapshot"]["path"]
    outside = tmp_path / "outside.object"
    source.rename(outside)
    source.symlink_to(outside)
    with pytest.raises(LibraryError):
        store.make_pending(value, job_id, 0)


@pytest.mark.skipif(os.name != "nt", reason="Windows junction safety")
def test_windows_junction_root_or_fixed_cache_directory_rejected(tmp_path):
    actual, alias = tmp_path / "actual", tmp_path / "alias"
    actual.mkdir()
    subprocess.run(["cmd", "/c", "mklink", "/J", str(alias), str(actual)],
                   check=True, capture_output=True)
    for root in (alias, alias / "library"):
        with pytest.raises(LibraryError):
            LibraryStore(root, tmp_path / "configured.db", FP)
    real_root = tmp_path / "library"
    real_root.mkdir()
    subprocess.run(["cmd", "/c", "mklink", "/J", str(real_root / "scratch"), str(actual)],
                   check=True, capture_output=True)
    with pytest.raises(LibraryError):
        LibraryStore(real_root, tmp_path / "configured.db", FP)


def test_hardlinked_journal_and_cached_object_rejected(store, tmp_path):
    store.save(store.load())
    os.link(store.root / "sync.json", tmp_path / "alias")
    with pytest.raises(LibraryError):
        store.load()
    with pytest.raises(LibraryError):
        store.save({"invalid": True})
    path = store.object_path(OBJECT)
    path.write_bytes(b"cached-object")
    os.link(path, tmp_path / "object-alias")
    with pytest.raises(LibraryError):
        store.object_path(OBJECT)


@pytest.mark.parametrize("value", ["../x", "A" * 32, "a" * 31, "a" * 33, None])
def test_cache_and_version_names_are_strict(store, value):
    for call in (store.version_path, store.object_path, store.load_manifest):
        with pytest.raises(LibraryError):
            call(value)


def test_long_windows_paths_keep_public_spelling_and_roundtrip(tmp_path):
    parent = tmp_path
    while len(str(parent)) < 275:
        parent = parent / ("p" * 25)
        path_for_io(parent).mkdir()
    store = LibraryStore(parent / "library", parent / "configured.db", FP)
    job_id, value = publication(store)
    pending = store.make_pending(value, job_id, 0)
    state = pending_state(store, pending)
    store.save(state)
    assert store.load_pending(store.load()) == value
    assert not str(store.active_db(state)).startswith("\\\\?\\")
    version_id, version = store.new_version()
    path_for_io(version).mkdir()
    path_for_io(version / "archive.db").write_bytes(b"db")
    updated = {**state, "active": version_id, "base_revision": 1, "base_object": OBJECT,
               "phase": "clean", "pending": None}
    store.save(updated)
    assert store.active_db(store.load()) == version / "archive.db"
