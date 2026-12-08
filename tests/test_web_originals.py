"""Opaque web originals preserve exact bytes and provenance, never HTML execution."""

from contextlib import closing
from hashlib import sha256
import json
import os
import sqlite3

import pytest

from local_crawler.archive import Archive
from local_crawler import archive_bundle as bundle
from local_crawler import archive_sync_bundle as sync
from local_crawler.fs_paths import path_for_io
from local_crawler.originals import OriginalStore


FORMATS = [
    (b'<!doctype html>\r\n<script>alert("never execute")</script>\xff', "text/html; charset=windows-1252"),
    ("# 원문\r\n\r\n1.25 != 12.5; NOT true\n".encode(), "text/markdown; charset=utf-8"),
    (b'{"schemaVersion":{"major":0},"abstract":[{"text":"DocC NOT 12.5"}]}', "application/json"),
    ('{"title":"공개 소장품","date":"unknown","negation":false}\n'.encode(), "application/json; charset=utf-8"),
]
SECRET = "AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"


@pytest.mark.parametrize("content,mime", FORMATS)
def test_opaque_web_bytes_and_public_provenance_remain_immutable(tmp_path, content, mime):
    store = OriginalStore(tmp_path / "archive.db")
    reference = store.save(content, ".bin", url="https://example.test/request",
                           final_url="https://example.test/final", mime=mime, fetched_at=123,
                           headers={"Content-Type": mime, "Content-Length": str(len(content)),
                                    "ETag": '"public-etag"', "Last-Modified": "yesterday",
                                    "Authorization": "private", "Set-Cookie": "private"})
    path = path_for_io(store._path(reference["sha256"], "bin"))
    assert reference == {"sha256": sha256(content).hexdigest(), "size": len(content),
                         "stored": True, "ext": "bin"}
    assert path.suffix == ".bin" and store.read(reference) == content
    first_sidecar = path.with_suffix(".bin.json").read_bytes()
    metadata = json.loads(first_sidecar)
    assert metadata == {"url": "https://example.test/request", "final_url": "https://example.test/final",
                        "mime": mime, "fetched_at": 123, "sha256": reference["sha256"], "size": len(content),
                        "headers": {"content-type": mime, "content-length": str(len(content)),
                                    "etag": '"public-etag"', "last-modified": "yesterday"}}
    assert store.save(content, "bin", url="https://example.test/reacquired", mime=mime,
                      fetched_at=456) == reference
    assert path.read_bytes() == content
    assert path.with_suffix(".bin.json").read_bytes() == first_sidecar
    captures = list(path.parent.glob("*.capture-*.json"))
    assert len(captures) == 2
    assert {json.loads(capture.read_bytes())["fetched_at"] for capture in captures} == {123, 456}
    assert all(capture.name.endswith(".capture-" + sha256(capture.read_bytes()).hexdigest() + ".json")
               for capture in captures)
    assert store.stats() == {"count": 1, "size_bytes": len(content), "automatic_deletion": False}


def test_disabled_web_originals_return_unstored_reference_without_writes(tmp_path):
    store = OriginalStore(tmp_path / "absent" / "archive.db", enabled=False)
    content = b"<script>untrusted raw bytes</script>"
    reference = store.save(content, ".bin", url="https://example.test/raw", mime="text/html")
    assert reference == {"sha256": sha256(content).hexdigest(), "size": len(content),
                         "stored": False, "ext": "bin"}
    assert not store.root.parent.exists()
    assert store.read(reference) is None


def _database_values(path):
    with closing(sqlite3.connect(bundle._sqlite_uri(path, "ro"), uri=True)) as connection:
        return {table: connection.execute(f'SELECT rowid,* FROM "{table}" ORDER BY rowid').fetchall()
                for table in ("archive_pages", "archive_fts")}


def _files(root):
    io_root = path_for_io(root)
    return {path.relative_to(io_root).as_posix(): path.read_bytes()
            for path in (io_root / "originals").rglob("*") if path.is_file()}


@pytest.mark.parametrize("codec", ["password_bundle", "shared_library"])
def test_all_opaque_formats_payload_hashes_and_sidecars_roundtrip_losslessly(tmp_path, codec):
    db = tmp_path / "source" / "archive.db"
    archive = Archive(db)
    store = OriginalStore(db)
    references = []
    for index, (content, mime) in enumerate(FORMATS):
        url = f"https://example.test/raw/{index}"
        reference = store.save(content, "bin", url=url, final_url=url + "?final=1", mime=mime,
                               fetched_at=123 + index, headers={"Content-Type": mime, "ETag": str(index)})
        store.save(content, "bin", url=url, mime=mime, fetched_at=456 + index)
        archive.save_capture({"url": url, "title": "Opaque web original", "markdown": "Extracted NOT 12.5",
                              "engine": "synthetic", "original": reference,
                              "source_sha256": reference["sha256"],
                              "body_sha256": sha256(b"Extracted NOT 12.5").hexdigest(),
                              "document_captures": [{"capture": {"original": reference}}]}, fetched_at=123 + index)
        references.append(reference)
    before, files = _database_values(db), _files(db.parent)
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    destination = tmp_path / "restored"
    if codec == "password_bundle":
        (tmp_path / "exports").mkdir()
        output = tmp_path / "exports" / "opaque.lrc-archive"
        exported = bundle.export_bundle(db, output, "opaque web test password", scratch_root=scratch,
                                        min_free_bytes=0)
        report = exported["manifest"]["originals"]
        restored = bundle.stage_bundle(output, "opaque web test password", destination,
                                       scratch_root=scratch, min_free_bytes=0)
        assert restored["manifest"] == exported["manifest"]
    else:
        output = tmp_path / "objects"
        output.mkdir()
        exported = sync.build_library(db, output, SECRET, scratch_root=scratch, min_free_bytes=0)
        report = exported["manifest"]["originals"]
        sync.restore_library(exported["snapshot"]["path"], SECRET, destination,
                             {item["object_id"]: item["path"] for item in exported["packs"]},
                             scratch_root=scratch, min_free_bytes=0)
    assert report["invalid_reference_count"] == 0 and len(report["existing_referenced"]) == 4
    assert report["missing_referenced"] == report["size_mismatched_references"] == []
    assert _database_values(destination / "archive.db") == before == _database_values(db)
    assert _files(destination) == files == _files(db.parent)
    assert len(files) == 16  # Four raw files, four first sidecars, eight immutable capture sidecars.
    restored_store = OriginalStore(destination / "archive.db")
    for reference, (content, _) in zip(references, FORMATS):
        assert restored_store.read(reference) == content


@pytest.mark.parametrize("change", [{"ext": "../bin"}, {"ext": "html"}, {"ext": "json"},
                                    {"sha256": "../escape"}, {"sha256": "A" * 64}])
def test_opaque_reference_rejects_path_traversal_unknown_and_active_extensions(tmp_path, change):
    store = OriginalStore(tmp_path / "archive.db")
    reference = store.save(b"opaque", "bin", url="https://example.test/raw")
    with pytest.raises(ValueError):
        store.read(reference | change)
    assert store.read(reference) == b"opaque"


def test_opaque_size_and_raw_hash_guards_do_not_repair_tampered_bytes(tmp_path):
    store = OriginalStore(tmp_path / "archive.db")
    reference = store.save(b"opaque", "bin", url="https://example.test/raw")
    assert store.read(reference | {"size": True}) is None
    assert store.read(reference | {"size": 1}) is None
    path = path_for_io(store._path(reference["sha256"], "bin"))
    path.write_bytes(b"tamper")  # Same size, different digest.
    assert store.read(reference) is None
    with pytest.raises(OSError, match="Existing original differs"):
        store.save(b"opaque", "bin", url="https://example.test/raw")
    assert path.read_bytes() == b"tamper"


@pytest.mark.parametrize("damage", ["raw_hash", "capture_hash", "unknown_extension"])
def test_opaque_export_refuses_tampered_or_unrecognized_files_without_changing_them(tmp_path, damage):
    db = tmp_path / "source" / "archive.db"
    Archive(db)
    store = OriginalStore(db)
    reference = store.save(b"opaque", "bin", url="https://example.test/raw")
    raw = path_for_io(store._path(reference["sha256"], "bin"))
    if damage == "raw_hash":
        target = raw
    elif damage == "capture_hash":
        target = next(raw.parent.glob("*.capture-*.json"))
    else:
        target = raw.with_suffix(".html")
    target.write_bytes(b"tampered bytes must remain")
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    (tmp_path / "exports").mkdir()
    reason = "Unknown data in originals" if damage == "unknown_extension" else "content digest mismatch"
    with pytest.raises(bundle.BundleError, match=reason):
        bundle.export_bundle(db, tmp_path / "exports" / "bad.lrc-archive", "opaque web test password",
                             scratch_root=scratch, min_free_bytes=0)
    assert target.read_bytes() == b"tampered bytes must remain"


def test_opaque_store_does_not_follow_symlinked_original(tmp_path):
    store = OriginalStore(tmp_path / "archive.db")
    content = b"opaque untrusted HTML"
    path = path_for_io(store._path(sha256(content).hexdigest(), "bin"))
    path.parent.mkdir(parents=True)
    target = tmp_path / "outside.bin"
    target.write_bytes(content)
    try:
        os.symlink(target, path)
    except (OSError, NotImplementedError):
        pytest.skip("Symlink creation unavailable for this user/platform")
    reference = {"sha256": sha256(content).hexdigest(), "size": len(content), "stored": True, "ext": "bin"}
    assert store.read(reference) is None
    with pytest.raises(OSError, match="symlink"):
        store.save(content, "bin", url="https://example.test/raw")
    assert target.read_bytes() == content
