"""Synthetic-only tests for portable, encrypted archive snapshots."""
import io
import json
import os
from pathlib import Path
import sqlite3
import struct
import threading
import time
import zipfile

import pytest
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from local_crawler import archive_bundle as bundle
from local_crawler.archive import Archive
from local_crawler.news_monitor import _SCHEMA
from local_crawler.originals import EXTENSIONS, OriginalStore


@pytest.fixture
def sample(tmp_path_factory):
    root = tmp_path_factory.mktemp("b")
    source = root / "source"
    source.mkdir()
    db = source / "archive.db"
    Archive(db)
    store = OriginalStore(db)
    original = store.save(b"synthetic PDF", "pdf", url="https://example.org/first", fetched_at=1)
    store.save(b"synthetic PDF", "pdf", url="https://example.org/second", fetched_at=2)
    store.save(b"unreferenced historical original", "docx", url="https://example.org/old")
    missing = {"sha256": "1" * 64, "ext": "epub", "size": 99, "stored": True}
    payload = json.dumps({"url": "file:///C:/unchanged/paper.pdf", "title": "논문 ä",
                          "markdown": "원문 private-text 123", "engine": "pypdf",
                          "original": original, "document_captures": [{"capture": {
                              "original": missing}}]}, ensure_ascii=False, indent=2)
    with sqlite3.connect(db) as connection:
        connection.execute("INSERT INTO archive_pages VALUES (?,?,?,?,?,?,?)", (
            "file:///C:/unchanged/paper.pdf", "논문 ä", "원문 private-text 123", "pypdf",
            None, payload, 1.2345678901234567))
        connection.execute("INSERT INTO archive_fts VALUES (?,?,?)", (
            "file:///C:/unchanged/paper.pdf", "논문 ä", "원문 private-text 123"))
        connection.executescript(_SCHEMA)
        connection.execute("INSERT INTO news_state VALUES (?,?,?,?,?)", ("test", 2.3, None, "ok", None))
        connection.execute("INSERT INTO news_checks(outlet_id,checked_at,status,detail) VALUES (?,?,?,?)",
                           ("test", 2.3, "ok", "private news"))
        connection.execute("INSERT INTO news_items(outlet_id,item_key,url,title,date_source,first_seen_at)"
                           " VALUES (?,?,?,?,?,?)", ("test", "one", "https://example.org/news", "뉴스", "feed", 2.3))
    scratch = root / "scratch"
    scratch.mkdir()
    return db, scratch


def _export(sample, tmp_path, **kwargs):
    db, scratch = sample
    output = tmp_path / "export.lrc-archive"
    result = bundle.export_bundle(db, output, "a test password", scratch_root=scratch,
                                  min_free_bytes=0, **kwargs)
    return output, result


def _raw_rows(db):
    with sqlite3.connect(bundle._sqlite_uri(db, "ro"), uri=True) as connection:
        return {table: connection.execute(f'SELECT * FROM "{table}" ORDER BY rowid').fetchall()
                for table in ("archive_pages", "archive_fts", "news_items", "news_checks", "news_state")}


def _zip_bytes(path, password):
    data = path.read_bytes()
    length = struct.unpack(">I", data[len(bundle._MAGIC):len(bundle._MAGIC) + 4])[0]
    offset = len(bundle._MAGIC) + 4 + length
    header = json.loads(data[len(bundle._MAGIC) + 4:offset])
    cipher = Cipher(algorithms.AES(bundle._key(password, bytes.fromhex(header["salt"]))),
                    modes.GCM(bytes.fromhex(header["nonce"]), data[-16:])).decryptor()
    cipher.authenticate_additional_data(data[:offset])
    return cipher.update(data[offset:-16]) + cipher.finalize()


def _encrypted_zip(tmp_path, content, name="malformed.lrc-archive"):
    salt, nonce = os.urandom(16), os.urandom(12)
    header = bundle._json({"version": 1, "cipher": "AES-256-GCM", "kdf": "PBKDF2-SHA256",
                           "iterations": bundle._ITERATIONS, "salt": salt.hex(), "nonce": nonce.hex()})
    aad = bundle._MAGIC + struct.pack(">I", len(header)) + header
    cipher = Cipher(algorithms.AES(bundle._key("a test password", salt)), modes.GCM(nonce)).encryptor()
    cipher.authenticate_additional_data(aad)
    target = tmp_path / name
    target.write_bytes(aad + cipher.update(content) + cipher.finalize() + cipher.tag)
    return target


def _original_files(root):
    # Only fixture I/O uses the Windows extended spelling. Public arguments
    # and relative names in the comparison stay ordinary paths.
    root = bundle._fs(root)
    return {path.relative_to(root).as_posix(): path.read_bytes()
            for path in (root / "originals").rglob("*") if path.is_file()}


def test_lossless_roundtrip_and_no_archive_constructor(sample, tmp_path, monkeypatch):
    db, scratch = sample
    expected = _raw_rows(db)
    files = _original_files(db.parent)
    assert len(files) == 7
    assert sum(".capture-" in name for name in files) == 3
    def forbidden(*args, **kwargs):
        raise AssertionError("Archive constructor must not be called")
    monkeypatch.setattr(Archive, "__init__", forbidden)
    output, exported = _export(sample, tmp_path)
    assert b"private-text" not in output.read_bytes()
    assert not zipfile.is_zipfile(output)
    destination = tmp_path / "restored"
    restored = bundle.stage_bundle(output, "a test password", destination,
                                   scratch_root=scratch, min_free_bytes=0)
    assert restored["manifest"] == exported["manifest"]
    assert _raw_rows(destination / "archive.db") == expected
    assert _raw_rows(db) == expected
    assert _original_files(destination) == files
    report = exported["manifest"]["originals"]
    assert len(report["existing_referenced"]) == 1
    assert len(report["missing_referenced"]) == 1
    assert len(report["unreferenced_documents"]) == 1
    assert len([name for name in files if ".capture-" in name]) == 3
    assert not list(scratch.iterdir())


def test_every_kind_of_original_survives_encrypted_bundle_roundtrip(sample, tmp_path):
    db, scratch = sample
    store, archive, raw = OriginalStore(db), Archive(db), {}
    for ext in sorted(EXTENSIONS):
        raw[ext] = f"synthetic {ext} original bytes; package parsing is tested separately".encode()
        url = "https://example.org/guide." + ext
        archive.save_capture({"url": url, "title": "입학 자료", "markdown": "2027학년도 수시", "engine": ext,
                              "original": store.save(raw[ext], ext, url=url)}, fetched_at=1)
    archive.close()
    output, exported = _export(sample, tmp_path)
    assert len(exported["manifest"]["originals"]["existing_referenced"]) == 1 + len(EXTENSIONS)
    destination = tmp_path / "restored"
    bundle.stage_bundle(output, "a test password", destination, scratch_root=scratch, min_free_bytes=0)
    restored, copies = Archive(destination / "archive.db"), OriginalStore(destination / "archive.db")
    for ext, content in raw.items():
        assert copies.read(restored.get("https://example.org/guide." + ext, 10**12)["original"]) == content


@pytest.mark.parametrize("damage", ["password", "header", "payload", "tag", "truncated"])
def test_authentication_failure_is_generic_and_leaves_no_plaintext(sample, tmp_path, damage):
    output, _ = _export(sample, tmp_path)
    data = bytearray(output.read_bytes())
    password = "wrong password" if damage == "password" else "a test password"
    if damage in {"header", "payload", "tag"}:
        index = {"header": len(bundle._MAGIC) + 10, "payload": len(data) // 2, "tag": -1}[damage]
        data[index] ^= 1
    if damage == "truncated":
        data = data[:-17]
    output.write_bytes(data)
    destination = tmp_path / "restored"
    with pytest.raises(bundle.BundleError, match="Invalid archive bundle or password"):
        bundle.stage_bundle(output, password, destination, scratch_root=sample[1], min_free_bytes=0)
    assert not destination.exists()
    assert not list(sample[1].iterdir())


def test_header_limits_are_enforced_before_kdf(tmp_path, monkeypatch):
    scratch = tmp_path / "scratch"
    scratch.mkdir()
    incoming = tmp_path / "bad.lrc-archive"
    incoming.write_bytes(bundle._MAGIC + struct.pack(">I", 2 ** 31))
    monkeypatch.setattr(bundle, "_key", lambda *_: pytest.fail("KDF must not run"))
    with pytest.raises(bundle.BundleError, match="Invalid archive bundle or password"):
        bundle.stage_bundle(incoming, "pw", tmp_path / "restored", scratch_root=scratch,
                            min_free_bytes=0)


def test_existing_destinations_never_change(sample, tmp_path):
    output, _ = _export(sample, tmp_path)
    before = output.read_bytes()
    with pytest.raises(FileExistsError):
        bundle.export_bundle(sample[0], output, "pw", scratch_root=sample[1], min_free_bytes=0)
    assert output.read_bytes() == before
    destination = tmp_path / "restored"
    destination.mkdir()
    marker = destination / "existing.txt"
    marker.write_text("keep", encoding="utf-8")
    with pytest.raises(FileExistsError):
        bundle.stage_bundle(output, "a test password", destination,
                            scratch_root=sample[1], min_free_bytes=0)
    assert marker.read_text(encoding="utf-8") == "keep"


@pytest.mark.parametrize("kind", ["unknown", "corrupt", "capture", "hardlink"])
def test_originals_are_not_silently_discarded_or_repaired(sample, tmp_path, kind):
    db, scratch = sample
    original = next((db.parent / "originals").rglob("*.pdf"))
    if kind == "unknown":
        original.with_name("notes.txt").write_bytes(b"do not discard")
    elif kind == "corrupt":
        original.write_bytes(b"corrupt bytes")
    elif kind == "capture":
        next((db.parent / "originals").rglob("*.capture-*.json")).write_bytes(b"corrupt capture")
    else:
        try:
            os.link(original, tmp_path / "linked.pdf")
        except OSError:
            pytest.skip("Hardlinks unavailable on the synthetic temporary volume")
    before = original.read_bytes()
    with pytest.raises(bundle.BundleError):
        _export(sample, tmp_path)
    assert original.read_bytes() == before
    assert not (tmp_path / "export.lrc-archive").exists()
    assert not list(scratch.iterdir())


@pytest.mark.parametrize("kind", ["cancel", "disk", "timeout"])
def test_early_budget_failure_preserves_source(sample, tmp_path, monkeypatch, kind):
    expected = _raw_rows(sample[0])
    arguments = {}
    if kind == "cancel":
        event = threading.Event()
        event.set()
        arguments["cancel"] = event
    elif kind == "disk":
        monkeypatch.setattr(bundle.shutil, "disk_usage", lambda *_: type("Disk", (), {"free": 0})())
    else:
        arguments["timeout"] = 1e-12
    with pytest.raises(bundle.BundleError):
        _export(sample, tmp_path, **arguments)
    assert _raw_rows(sample[0]) == expected
    assert not list(sample[1].iterdir())


def test_cancel_during_staging_and_publish_race_preserve_existing(sample, tmp_path, monkeypatch):
    output, _ = _export(sample, tmp_path)
    event = threading.Event()
    destination = tmp_path / "restored"
    def progress(state):
        if state["phase"] == "stage":
            event.set()
    with pytest.raises(bundle.BundleCancelled):
        bundle.stage_bundle(output, "a test password", destination,
                            scratch_root=sample[1], cancel=event, progress=progress, min_free_bytes=0)
    assert not destination.exists()
    real_publish = bundle._publish
    def race(source, target):
        target.mkdir()
        (target / "mine").write_bytes(b"existing")
        real_publish(source, target)
    monkeypatch.setattr(bundle, "_publish", race)
    with pytest.raises(OSError):
        bundle.stage_bundle(output, "a test password", destination,
                            scratch_root=sample[1], min_free_bytes=0)
    assert (destination / "mine").read_bytes() == b"existing"
    assert not (destination / "archive.db").exists()


@pytest.mark.parametrize("kind", ["traversal", "ads", "duplicate", "case", "hash", "compression", "symlink"])
def test_authenticated_malicious_zip_is_rejected(sample, tmp_path, kind):
    output, _ = _export(sample, tmp_path)
    contents = _zip_bytes(output, "a test password")
    with zipfile.ZipFile(io.BytesIO(contents)) as incoming:
        original = [(item.filename, incoming.read(item)) for item in incoming.infolist()]
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_STORED) as archive:
        for name, data in original:
            if name == "archive.db" and kind == "hash":
                data = data[:-1] + bytes([data[-1] ^ 1])
            archive.writestr(name, data)
        if kind in {"traversal", "ads", "case"}:
            archive.writestr({"traversal": "../escape", "ads": "archive.db:stream", "case": "Archive.db"}[kind], b"bad")
        elif kind == "duplicate":
            with pytest.warns(UserWarning, match="Duplicate"):
                archive.writestr("archive.db", b"duplicate")
        elif kind == "compression":
            archive.writestr("unknown", b"compressed", compress_type=zipfile.ZIP_DEFLATED)
        elif kind == "symlink":
            info = zipfile.ZipInfo("originals/ab/" + "ab" + "1" * 62 + ".pdf")
            info.create_system = 3
            info.external_attr = 0o120777 << 16
            archive.writestr(info, b"/etc/passwd")
    damaged = _encrypted_zip(tmp_path, stream.getvalue())
    with pytest.raises(bundle.BundleError):
        bundle.stage_bundle(damaged, "a test password", tmp_path / "restored",
                            scratch_root=sample[1], min_free_bytes=0)
    assert not (tmp_path / "restored").exists()
    assert not list(sample[1].iterdir())


def test_live_wal_writer_snapshot_is_bounded_and_coherent(sample, tmp_path):
    db, scratch = sample
    stop, writing = threading.Event(), threading.Event()
    errors, writes = [], []
    def writer():
        try:
            with sqlite3.connect(db, timeout=2) as connection:
                index = 0
                while not stop.is_set():
                    url = f"https://example.org/{index}"
                    payload = json.dumps({"url": url, "markdown": "coherent", "index": index})
                    connection.execute("INSERT INTO archive_pages VALUES (?,?,?,?,?,?,?)",
                                       (url, "live", "coherent", "html", None, payload, float(index)))
                    connection.execute("INSERT INTO archive_fts VALUES (?,?,?)", (url, "live", "coherent"))
                    connection.commit()
                    writes.append(index)
                    writing.set()
                    index += 1
        except BaseException as exc:
            errors.append(exc)
    thread = threading.Thread(target=writer, daemon=True)
    thread.start()
    try:
        assert writing.wait(5)
        started = time.monotonic()
        output, exported = _export(sample, tmp_path, timeout=15)
        assert time.monotonic() - started < 15
        destination = tmp_path / "restored"
        bundle.stage_bundle(output, "a test password", destination,
                            scratch_root=scratch, min_free_bytes=0, timeout=15)
        assert exported["manifest"]["database"]["archive_pages"]["count"] >= 2
        assert exported["manifest"]["database"]["archive_pages"]["count"] == exported["manifest"]["database"]["archive_fts"]["count"]
        assert len(writes) > 1
    finally:
        stop.set()
        thread.join(5)
    assert not thread.is_alive()
    assert not errors


def test_plaintext_does_not_use_output_directory(sample, tmp_path):
    db, _ = sample
    with pytest.raises(bundle.BundleError, match="Private scratch"):
        bundle.export_bundle(db, tmp_path / "export.lrc-archive", "pw", scratch_root=tmp_path,
                             min_free_bytes=0)


def test_exclusive_file_publication_preserves_racing_target(tmp_path):
    source, target = tmp_path / "partial", tmp_path / "target"
    source.write_bytes(b"new")
    target.write_bytes(b"old")
    with pytest.raises(OSError):
        bundle._publish(source, target)
    assert source.read_bytes() == b"new"
    assert target.read_bytes() == b"old"


@pytest.mark.parametrize("password", ["short", "a" * 4097, "a" * 12 + "\ud800"])
def test_password_policy_fails_before_snapshot(sample, tmp_path, monkeypatch, password):
    monkeypatch.setattr(bundle, "_snapshot", lambda *_: pytest.fail("Do not snapshot an invalid password"))
    with pytest.raises(bundle.BundleError, match="at least 12 characters"):
        bundle.export_bundle(sample[0], tmp_path / "export.lrc-archive", password,
                             scratch_root=sample[1], min_free_bytes=0)
    assert not list(sample[1].iterdir())


def test_internal_fts_corruption_is_detected_without_source_changes(sample, tmp_path):
    db, scratch = sample
    with sqlite3.connect(db) as connection:
        connection.execute("DELETE FROM archive_fts_data WHERE id > 10")
        assert connection.execute(bundle._FTS_COMPARE).fetchone() is None
    before = _raw_rows(db)
    with pytest.raises(bundle.BundleError, match="database"):
        _export(sample, tmp_path)
    assert _raw_rows(db) == before
    assert not list(scratch.iterdir())


def test_private_copy_fts_integrity_command_detects_postings_corruption(sample):
    db, scratch = sample
    snapshot = scratch / "private-copy.db"
    budget = bundle._Budget(None, None, 10, 0)
    bundle._snapshot(db, snapshot, budget)
    with sqlite3.connect(snapshot) as connection:
        connection.execute("DELETE FROM archive_fts_data WHERE id > 10")
    with pytest.raises(sqlite3.DatabaseError):
        bundle._fts_integrity(snapshot, budget)
    with sqlite3.connect(db) as connection:
        assert connection.execute("SELECT count(*) FROM archive_fts WHERE archive_fts MATCH 'private'").fetchone()[0] == 1


def test_fts_comparison_uses_page_primary_key_lookup(sample):
    with sqlite3.connect(sample[0]) as connection:
        plan = [row[3] for row in connection.execute("EXPLAIN QUERY PLAN " + bundle._FTS_COMPARE)]
    assert any("SCAN f VIRTUAL TABLE" in row for row in plan)
    assert any("SEARCH p USING INDEX sqlite_autoindex_archive_pages_1" in row for row in plan)
    assert not any("SCAN p" in row for row in plan)


@pytest.mark.parametrize("kind", ["expression_index", "generated_column", "trigger"])
def test_known_names_do_not_allow_unknown_ddl(sample, tmp_path, kind):
    with sqlite3.connect(sample[0]) as connection:
        if kind == "expression_index":
            connection.execute("DROP INDEX news_items_seen")
            connection.execute("CREATE INDEX news_items_seen ON news_items(length(title))")
        elif kind == "generated_column":
            connection.execute("ALTER TABLE archive_pages ADD COLUMN hidden TEXT GENERATED ALWAYS AS (title) VIRTUAL")
        else:
            connection.execute("CREATE TRIGGER unknown_trigger AFTER INSERT ON news_state BEGIN SELECT 1; END")
    with pytest.raises(bundle.BundleError, match="schema"):
        _export(sample, tmp_path)


def test_same_volume_preflight_adds_simultaneous_copies(tmp_path, monkeypatch):
    budget = bundle._Budget(None, None, 10, 10)
    monkeypatch.setattr(bundle.shutil, "disk_usage", lambda *_: type("Disk", (), {"free": 150})())
    with pytest.raises(bundle.BundleError, match="Insufficient"):
        bundle._preflight(budget, [(tmp_path, 80), (tmp_path, 80)])


def test_space_floor_during_encryption_cleans_only_own_scratch(sample, tmp_path, monkeypatch):
    marker = sample[1] / "other-job.txt"
    marker.write_text("preserve", encoding="utf-8")
    real_usage = bundle.shutil.disk_usage
    def progress(state):
        if state["phase"] == "encrypt":
            monkeypatch.setattr(bundle.shutil, "disk_usage", lambda *_: type("Disk", (), {"free": 0})())
    with pytest.raises(bundle.BundleError, match="Insufficient"):
        bundle.export_bundle(sample[0], tmp_path / "export.lrc-archive", "a test password",
                             scratch_root=sample[1], progress=progress, min_free_bytes=1)
    monkeypatch.setattr(bundle.shutil, "disk_usage", real_usage)
    assert list(sample[1].iterdir()) == [marker]
    assert not (tmp_path / "export.lrc-archive").exists()


def test_linked_scratch_ancestor_is_rejected(sample, tmp_path):
    link = tmp_path / "linked"
    try:
        link.symlink_to(sample[1], target_is_directory=True)
    except OSError:
        pytest.skip("Synthetic symlink creation requires Windows developer mode or permission")
    with pytest.raises(bundle.BundleError, match="links or reparse"):
        bundle.export_bundle(sample[0], tmp_path / "export.lrc-archive", "a test password",
                             scratch_root=link, min_free_bytes=0)


def test_fresh_salt_nonce_and_central_count_limit(sample, tmp_path, monkeypatch):
    output, _ = _export(sample, tmp_path)
    second = tmp_path / "second.lrc-archive"
    bundle.export_bundle(sample[0], second, "a test password", scratch_root=sample[1], min_free_bytes=0)
    def header(path):
        data = path.read_bytes()
        size = struct.unpack(">I", data[len(bundle._MAGIC):len(bundle._MAGIC) + 4])[0]
        return json.loads(data[len(bundle._MAGIC) + 4:len(bundle._MAGIC) + 4 + size])
    first_header, second_header = header(output), header(second)
    assert first_header["salt"] != second_header["salt"]
    assert first_header["nonce"] != second_header["nonce"]
    plaintext = bytearray(_zip_bytes(output, "a test password"))
    # Tell EOCD there are only 2 entries while leaving the central records intact.
    plaintext[-14:-10] = struct.pack("<2H", 2, 2)
    damaged = _encrypted_zip(tmp_path, plaintext)
    monkeypatch.setattr(bundle.zipfile, "ZipFile", lambda *_: pytest.fail("Central precheck must reject before ZipFile"))
    with pytest.raises(bundle.BundleError):
        bundle.stage_bundle(damaged, "a test password", tmp_path / "restored",
                            scratch_root=sample[1], min_free_bytes=0)


@pytest.mark.skipif(os.name != "nt", reason="Windows extended local-drive paths")
def test_windows_long_scratch_capture_paths(sample, tmp_path):
    output, exported = _export(sample, tmp_path)
    # Source remains short, so this exercises the new core rather than the
    # existing OriginalStore's unrelated hard-link publication implementation.
    scratch = sample[1] / ("긴 scratch #% -" + "x" * 190)
    # Deliberately exceed MAX_PATH for the database and ZIP too. Only test setup
    # uses an explicit extended spelling; public core arguments stay ordinary.
    Path("\\\\?\\" + str(scratch)).mkdir()
    destination = scratch / "restored"
    assert len(str(scratch / (".lrc-bundle-" + "x" * 8) / "archive" /
                   next(name for name in exported["manifest"]["entries"] if ".capture-" in name))) > 260
    result = bundle.stage_bundle(output, "a test password", destination,
                                 scratch_root=scratch, min_free_bytes=0)
    assert result["manifest"] == exported["manifest"]
    assert _raw_rows(destination / "archive.db") == _raw_rows(sample[0])
    with sqlite3.connect(bundle._sqlite_uri(destination / "archive.db", "ro"), uri=True) as connection:
        connection.execute("PRAGMA query_only=OFF")
        with pytest.raises(sqlite3.OperationalError, match="readonly"):
            connection.execute("CREATE TABLE forbidden_write(value)")
    for name, details in exported["manifest"]["entries"].items():
        assert bundle._hash_file(destination / name, bundle._Budget(None, None, 10, 0)) == details
    assert _original_files(destination) == _original_files(sample[0].parent)
    assert [path.name for path in Path("\\\\?\\" + str(scratch)).iterdir()] == ["restored"]
    # Re-export exercises long-path inventory/scandir/open, then import again.
    second = scratch / "second.lrc-archive"
    exported_again = bundle.export_bundle(destination / "archive.db", second, "a test password",
                                          scratch_root=sample[1], min_free_bytes=0)
    assert exported_again["manifest"]["entries"] == exported["manifest"]["entries"]
    assert not str(exported_again["output"]).startswith("\\\\?\\")


@pytest.mark.skipif(os.name != "nt", reason="Windows path aliases")
@pytest.mark.parametrize("suffix", ["CON", "nul.txt", "COM1.log", "LPT²", "name.", "name ",
                                    "archive.db:ads", "CON .txt", "bad?name"])
def test_windows_path_aliases_rejected_before_io(tmp_path, suffix):
    with pytest.raises(bundle.BundleError, match="Unsafe archive path"):
        bundle._safe_path(tmp_path / suffix, exists=False)


@pytest.mark.skipif(os.name != "nt", reason="Windows device and UNC namespaces")
@pytest.mark.parametrize("path", [r"\\server\share\archive.db", r"\\?\C:\archive.db",
                                  r"\\.\C:\archive.db", r"\\?\GLOBALROOT\Device\archive.db"])
def test_windows_public_namespace_prefixes_rejected(path):
    with pytest.raises(bundle.BundleError, match="Unsafe archive path"):
        bundle._safe_path(path, exists=False)


def test_schema_literal_whitespace_is_preserved():
    changed = bundle._SCHEMA_SQL.replace("summary TEXT NOT NULL DEFAULT ''",
                                        "summary TEXT NOT NULL DEFAULT ' '", 1)
    with sqlite3.connect(":memory:") as connection:
        connection.executescript(changed)
        with pytest.raises(bundle.BundleError, match="schema"):
            bundle._schema(connection)
    with pytest.raises(bundle.BundleError, match="64 KiB"):
        bundle._normalize_sql(" " * (64 * 1024 + 1))
