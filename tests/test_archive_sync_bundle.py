"""Synthetic-only immutable object codec tests."""
import copy
import io
import os
import sqlite3
import threading
from urllib.parse import unquote
import zipfile

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from local_crawler import archive_bundle as core
from local_crawler import archive_sync_bundle as sync
from local_crawler.originals import OriginalStore
from test_archive_bundle import _original_files, _raw_rows, _zip_bytes, sample as _sample

sample = _sample

SECRET = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
OTHER = "BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBA"


def _build(sample, tmp_path, **kwargs):
    output = tmp_path / "objects"
    output.mkdir(exist_ok=True)
    return sync.build_library(sample[0], output, SECRET, scratch_root=sample[1],
                              min_free_bytes=0, **kwargs)


def _packs(result):
    return {obj["object_id"]: obj["path"] for obj in result["packs"]}


def _restore(result, sample, destination, **kwargs):
    return sync.restore_library(result["snapshot"]["path"], SECRET, destination,
                                kwargs.pop("packs", _packs(result)), scratch_root=sample[1],
                                min_free_bytes=0, **kwargs)


def _encrypt(tmp_path, plaintext):
    import struct
    salt, nonce = os.urandom(16), os.urandom(12)
    header = core._json({"version": 1, "cipher": "AES-256-GCM", "kdf": "PBKDF2-SHA256",
                         "iterations": core._ITERATIONS, "salt": salt.hex(), "nonce": nonce.hex()})
    aad = core._MAGIC + struct.pack(">I", len(header)) + header
    cipher = Cipher(algorithms.AES(core._key(SECRET, salt)), modes.GCM(nonce)).encryptor()
    cipher.authenticate_additional_data(aad)
    path = tmp_path / "crafted"
    path.write_bytes(aad + cipher.update(plaintext) + cipher.finalize() + cipher.tag)
    return path


def test_exact_roundtrip_database_fts_news_raw_payload_and_captures(sample, tmp_path):
    before = _raw_rows(sample[0])
    result = _build(sample, tmp_path)
    assert result["changed"] and len(result["packs"]) == 1
    assert result["snapshot"]["kind"] == "snapshot"
    assert sync.inspect_library(result["snapshot"]["path"], SECRET, scratch_root=sample[1],
                                min_free_bytes=0) == result["manifest"]
    restored = tmp_path / "restored"
    _restore(result, sample, restored)
    assert _raw_rows(restored / "archive.db") == before == _raw_rows(sample[0])
    original_files = _original_files(sample[0].parent)
    assert len(original_files) == 7
    assert sum(".capture-" in name for name in original_files) == 3
    assert _original_files(restored) == original_files
    assert result["manifest"]["database_file"] == core._hash_file(
        restored / "archive.db", core._Budget(None, None, 60, 0))
    assert not list(sample[1].iterdir())


def test_no_change_creates_no_objects_and_new_original_only_one_new_pack(sample, tmp_path):
    first = _build(sample, tmp_path)
    names = set((tmp_path / "objects").iterdir())
    second = _build(sample, tmp_path, previous=first["manifest"])
    assert second == {"changed": False, "manifest": first["manifest"], "snapshot": None,
                      "packs": [], "pack_ids": first["pack_ids"]}
    assert set((tmp_path / "objects").iterdir()) == names
    OriginalStore(sample[0]).save(b"new original", "epub", url="https://example.org/new", fetched_at=3)
    third = _build(sample, tmp_path, previous=first["manifest"])
    assert third["changed"] and len(third["packs"]) == 1
    assert set(first["pack_ids"]) < set(third["pack_ids"])
    assert all(third["manifest"]["files"][name] == value for name, value in first["manifest"]["files"].items())
    _restore(third, sample, tmp_path / "restored", packs={**_packs(first), **_packs(third)})


def test_same_database_semantics_ignore_physical_header_changes(sample, tmp_path):
    first = _build(sample, tmp_path)
    with sqlite3.connect(sample[0]) as connection:
        connection.execute("PRAGMA user_version=123")
    second = _build(sample, tmp_path, previous=first["manifest"])
    assert not second["changed"]
    assert second["manifest"] == first["manifest"]


def test_missing_local_files_remain_in_canonical_map_without_reupload(sample, tmp_path):
    first = _build(sample, tmp_path)
    for name in first["manifest"]["files"]:
        (sample[0].parent / name).unlink()
    second = _build(sample, tmp_path, previous=first["manifest"])
    assert not second["changed"]
    assert second["manifest"]["originals"] == first["manifest"]["originals"]
    _restore(first, sample, tmp_path / "restored")


def test_immutable_sidecar_conflict_refuses_without_objects(sample, tmp_path):
    first = _build(sample, tmp_path)
    sidecar = next((sample[0].parent / "originals").rglob("*.pdf.json"))
    sidecar.write_bytes(b"changed sidecar")
    before = set((tmp_path / "objects").iterdir())
    with pytest.raises(core.BundleError, match="different bytes"):
        _build(sample, tmp_path, previous=first["manifest"])
    assert before == set((tmp_path / "objects").iterdir())


def test_compressed_database_size_and_identical_raw_rows(sample, tmp_path, record_property):
    text = "compressible exact original text " * 300_000
    with sqlite3.connect(sample[0]) as connection:
        connection.execute("UPDATE archive_pages SET markdown=?", (text,))
        connection.execute("UPDATE archive_fts SET markdown=?", (text,))
    first = _build(sample, tmp_path)
    raw_size = first["manifest"]["database_file"]["size"]
    size = first["snapshot"]["size"]
    assert raw_size > 8 * 1024 ** 2
    assert size < raw_size / 10
    record_property("raw_db_bytes", raw_size)
    record_property("encrypted_snapshot_bytes", size)
    _restore(first, sample, tmp_path / "restored")
    assert _raw_rows(tmp_path / "restored" / "archive.db") == _raw_rows(sample[0])


@pytest.mark.parametrize("damage", ["wrongkey", "tamper", "truncate"])
def test_authentication_precedes_zip_parsing(sample, tmp_path, monkeypatch, damage):
    first = _build(sample, tmp_path)
    path = first["snapshot"]["path"]
    data = bytearray(path.read_bytes())
    if damage == "tamper":
        data[len(data) // 2] ^= 1
    if damage == "truncate":
        data = data[:-16]
    path.write_bytes(data)
    monkeypatch.setattr(core, "_central_directory", lambda *_: pytest.fail("ZIP parsed before authentication"))
    with pytest.raises(core.BundleError):
        sync.inspect_library(path, OTHER if damage == "wrongkey" else SECRET,
                             scratch_root=sample[1], min_free_bytes=0)
    assert not list(sample[1].iterdir())


@pytest.mark.parametrize("damage", ["missing", "id", "packmap", "hash", "path", "kid"])
def test_invalid_previous_and_pack_map_fail_safely(sample, tmp_path, damage):
    first = _build(sample, tmp_path)
    previous = copy.deepcopy(first["manifest"])
    name = next(iter(previous["files"]))
    if damage in {"missing", "id", "packmap"}:
        packs = {} if damage == "missing" else _packs(first)
        if damage == "id":
            packs = {"../invalid": next(iter(packs.values()))}
        if damage == "packmap":
            packs = {"1" * 32: next(iter(packs.values()))}
        with pytest.raises(core.BundleError):
            _restore(first, sample, tmp_path / "restored", packs=packs)
    else:
        if damage == "hash":
            previous["files"][name]["sha256"] = "x" * 64
        if damage == "path":
            previous["files"]["../unsafe"] = previous["files"].pop(name)
        if damage == "kid":
            previous["key_id"] = "0" * 64
        with pytest.raises(core.BundleError):
            _build(sample, tmp_path, previous=previous)
    assert not (tmp_path / "restored").exists()


@pytest.mark.parametrize("damage", ["path", "duplicate", "order", "bound", "size", "database_hash", "key_id"])
def test_authenticated_malformed_snapshot_is_rejected(sample, tmp_path, monkeypatch, damage):
    first = _build(sample, tmp_path)
    with zipfile.ZipFile(io.BytesIO(_zip_bytes(first["snapshot"]["path"], SECRET))) as incoming:
        manifest, db = core._load_json(incoming.read("manifest.json")), incoming.read("archive.db")
    if damage == "database_hash":
        manifest["database_file"]["sha256"] = "0" * 64
    if damage == "key_id":
        manifest["key_id"] = "0" * 64
    if damage == "size":
        manifest["database_file"]["size"] -= 1
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        if damage == "order":
            archive.writestr("archive.db", db)
        archive.writestr("manifest.json", core._json(manifest))
        if damage == "duplicate":
            archive.writestr("manifest.json", core._json(manifest))
        archive.writestr("../archive.db" if damage == "path" else "archive.db", db)
    if damage == "bound":
        monkeypatch.setattr(sync, "_MAX_TOTAL", len(db) - 1)
    path = _encrypt(tmp_path, stream.getvalue())
    with pytest.raises(core.BundleError):
        sync.inspect_library(path, SECRET, scratch_root=sample[1], min_free_bytes=0)
    assert not list(sample[1].iterdir())


def test_cache_copy_no_hardlinks_and_no_pack_download_required(sample, tmp_path):
    first = _build(sample, tmp_path)
    destination = tmp_path / "restored"
    _restore(first, sample, destination, packs={}, cached_roots=(sample[0].parent,))
    assert _original_files(destination) == _original_files(sample[0].parent)
    for name in first["manifest"]["files"]:
        original, restored = core._fs(sample[0].parent / name), core._fs(destination / name)
        assert restored.read_bytes() == original.read_bytes()
        assert restored.stat().st_ino != original.stat().st_ino
        assert restored.stat().st_nlink == original.stat().st_nlink == 1


@pytest.mark.parametrize("failure", ["cancel", "disk", "existing", "duringstage"])
def test_budget_and_destination_failures_preserve_existing_data(sample, tmp_path, monkeypatch, failure):
    first = _build(sample, tmp_path)
    before = _raw_rows(sample[0])
    target = tmp_path / "restored"
    arguments = {}
    if failure == "cancel":
        event = threading.Event()
        event.set()
        arguments["cancel"] = event
    elif failure == "disk":
        monkeypatch.setattr(core.shutil, "disk_usage", lambda *_: type("Disk", (), {"free": 0})())
    elif failure == "existing":
        target.mkdir()
        (target / "keep").write_bytes(b"existing")
    else:
        event = threading.Event()
        arguments.update(cancel=event, progress=lambda state: event.set() if state["phase"] == "stage" else None)
    with pytest.raises((core.BundleError, FileExistsError)):
        _restore(first, sample, target, **arguments)
    assert _raw_rows(sample[0]) == before
    if failure == "existing":
        assert (target / "keep").read_bytes() == b"existing"
    else:
        assert not target.exists()
    assert not list(sample[1].iterdir())


def test_read_only_source_preserved_exact_and_never_opened_writable(sample, tmp_path, monkeypatch):
    expected = _raw_rows(sample[0])
    source = sample[0]
    real = sqlite3.connect
    def connect(path, *args, **kwargs):
        if str(source) in unquote(str(path)):
            assert "mode=ro" in str(path)
        return real(path, *args, **kwargs)
    monkeypatch.setattr(core.sqlite3, "connect", connect)
    mode = source.stat().st_mode
    try:
        source.chmod(0o444)
        _build(sample, tmp_path)
    finally:
        source.chmod(mode)
    monkeypatch.undo()
    assert _raw_rows(source) == expected


@pytest.mark.skipif(os.name != "nt", reason="Windows extended paths")
def test_windows_long_database_capture_and_scratch_paths(sample, tmp_path):
    first = _build(sample, tmp_path)
    long = tmp_path / ("긴 경로 " + "x" * 180)
    core._fs(long).mkdir()
    destination = long / "version"
    sync.restore_library(first["snapshot"]["path"], SECRET, destination, _packs(first),
                         scratch_root=long, min_free_bytes=0)
    db = destination / "archive.db"
    out = long / "output"
    core._fs(out).mkdir()
    second = sync.build_library(db, out, SECRET, scratch_root=long, min_free_bytes=0)
    assert second["manifest"]["database"] == first["manifest"]["database"]
    captures = [destination / name for name in first["manifest"]["files"] if ".capture-" in name]
    assert any(len(str(path)) > 260 for path in captures)
    assert all(core._fs(path).is_file() for path in captures)
    assert _original_files(destination) == _original_files(sample[0].parent)


def test_small_pack_cap_splits_objects_with_ciphertext_cap(sample, tmp_path, monkeypatch):
    # Lower only the pack limit, keeping real encrypted ZIP/header overhead.
    monkeypatch.setattr(sync, "_MAX_PACK", 8192)
    first = _build(sample, tmp_path)
    assert len(first["packs"]) >= 2
    assert all(obj["size"] <= 8192 for obj in first["packs"])
    _restore(first, sample, tmp_path / "restored")


@pytest.mark.parametrize("damage", ["ciphertext", "manifest_id", "entry_hash", "entry_extra"])
def test_pack_authentication_and_manifest_mapping(sample, tmp_path, damage):
    first = _build(sample, tmp_path)
    obj = first["packs"][0]
    if damage == "ciphertext":
        data = bytearray(obj["path"].read_bytes())
        data[-1] ^= 1
        obj["path"].write_bytes(data)
    else:
        with zipfile.ZipFile(io.BytesIO(_zip_bytes(obj["path"], SECRET))) as archive:
            manifest = core._load_json(archive.read("manifest.json"))
            contents = {name: archive.read(name) for name in manifest["entries"]}
        name = next(iter(manifest["entries"]))
        if damage == "manifest_id":
            manifest["pack_id"] = "1" * 32
        elif damage == "entry_hash":
            sidecar = next(name for name in manifest["entries"] if name.endswith(".pdf.json"))
            manifest["entries"][sidecar]["sha256"] = "0" * 64
        else:
            manifest["entries"].pop(name)
            contents.pop(name)
        stream = io.BytesIO()
        with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as archive:
            archive.writestr("manifest.json", core._json(manifest))
            for name, content in sorted(contents.items()):
                archive.writestr(name, content)
        obj["path"].write_bytes(_encrypt(tmp_path, stream.getvalue()).read_bytes())
    with pytest.raises(core.BundleError):
        _restore(first, sample, tmp_path / "restored")
    assert not (tmp_path / "restored").exists()


def test_original_payload_limit_preserves_output_and_source(sample, tmp_path, monkeypatch):
    before = _raw_rows(sample[0])
    monkeypatch.setattr(sync, "_MAX_TOTAL", 4096)
    with pytest.raises(core.BundleError):
        _build(sample, tmp_path)
    assert not list((tmp_path / "objects").iterdir())
    assert _raw_rows(sample[0]) == before


def test_actual_deflate_output_cannot_hide_behind_small_declared_size(sample, tmp_path, monkeypatch):
    import hashlib
    import struct
    import zlib
    first = _build(sample, tmp_path)
    with zipfile.ZipFile(io.BytesIO(_zip_bytes(first["snapshot"]["path"], SECRET))) as archive:
        manifest = core._load_json(archive.read("manifest.json"))
        db = archive.read("archive.db")
    manifest["database_file"] = {"size": 1, "sha256": hashlib.sha256(db[:1]).hexdigest()}
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("manifest.json", core._json(manifest))
        archive.writestr("archive.db", db)
    data = bytearray(stream.getvalue())
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        offset = archive.getinfo("archive.db").header_offset
    crc = zlib.crc32(db[:1])
    data[offset + 14:offset + 18] = struct.pack("<I", crc)
    data[offset + 22:offset + 26] = struct.pack("<I", 1)
    position = data.index(b"PK\x01\x02")
    while data[position:position + 4] == b"PK\x01\x02":
        length, extra, comment = struct.unpack("<3H", data[position + 28:position + 34])
        if data[position + 46:position + 46 + length] == b"archive.db":
            data[position + 16:position + 20] = struct.pack("<I", crc)
            data[position + 24:position + 28] = struct.pack("<I", 1)
            break
        position += 46 + length + extra + comment
    monkeypatch.setattr(core, "_database_report", lambda *_: pytest.fail("Hidden DEFLATE output reached SQLite"))
    with pytest.raises(core.BundleError):
        sync.inspect_library(_encrypt(tmp_path, bytes(data)), SECRET,
                             scratch_root=sample[1], min_free_bytes=0)
