from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import errno
import json
import os
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_crawler.originals import OriginalStore
from local_crawler import originals
from local_crawler.fs_paths import path_for_io


def test_original_immutable_content_addressed_and_provenance(tmp_path):
    store = OriginalStore(tmp_path / "archive.db")
    content = b"synthetic PDF original"
    ref = store.save(content, ".pdf", url="https://example.org/a", fetched_at=123,
                     headers={"ETag": "abc", "Authorization": "secret", "Set-Cookie": "private"})
    path = tmp_path / "originals" / ref["sha256"][:2] / (ref["sha256"] + ".pdf")
    first_sidecar = path.with_suffix(".pdf.json").read_bytes()
    assert store.read(ref) == content
    assert ref == {"sha256": sha256(content).hexdigest(), "size": len(content), "stored": True, "ext": "pdf"}
    store.save(content, "pdf", url="https://example.org/b", fetched_at=234)
    assert path.read_bytes() == content and path.with_suffix(".pdf.json").read_bytes() == first_sidecar
    metadata = json.loads(first_sidecar)
    assert metadata["headers"] == {"etag": "abc"} and metadata["fetched_at"] == 123
    assert len(list(path.parent.glob("*.capture-*.json"))) == 2
    assert store.stats() == {"count": 1, "size_bytes": len(content), "automatic_deletion": False}


def test_original_concurrent_publication_and_corruption_never_overwritten(tmp_path):
    store = OriginalStore(tmp_path / "a.db")
    with ThreadPoolExecutor(max_workers=6) as pool:
        refs = list(pool.map(lambda _: store.save(b"original", ".epub", url="https://example.org/a", fetched_at=1), range(6)))
    assert all(ref == refs[0] for ref in refs)
    path = next(store.root.glob("*/*.epub"))
    path.write_bytes(b"corrupted")
    assert store.read(refs[0]) is None
    with pytest.raises(OSError):
        store.save(b"original", ".epub", url="https://example.org/a")
    assert path.read_bytes() == b"corrupted"


@pytest.mark.parametrize("change", [{"sha256": "../escape"}, {"ext": "../../.env"}, {"ext": []}, {"sha256": "A" * 64}])
def test_original_payload_path_injection_rejected(tmp_path, change):
    store = OriginalStore(tmp_path / "a.db")
    ref = store.save(b"original", ".docx", url="file:///synthetic")
    with pytest.raises(ValueError):
        store.read(ref | change)
    assert store.read(ref | {"path": "C:/Windows/secrets"}) == b"original"
    assert store.read(ref | {"size": True}) is None


def test_original_disabled_does_not_write_and_missing_returns_none(tmp_path):
    store = OriginalStore(tmp_path / "a.db", enabled=False)
    ref = store.save(b"original", ".pdf", url="https://example.org/a")
    assert ref["stored"] is False and not store.root.exists() and store.read(ref) is None
    assert store.read(ref | {"stored": True}) is None


@pytest.mark.skipif(os.name != "nt", reason="Windows extended local-drive paths")
def test_original_store_long_service_version_path(tmp_path):
    runtime = (tmp_path / ("Runtime-" + "x" * 100) / ("archive-" + "y" * 90) /
               "versions" / ("v" * 32))
    Path("\\\\?\\" + str(runtime)).mkdir(parents=True)
    store = OriginalStore(runtime / "archive.db")
    assert len(str(store.root)) > 260
    content = b"synthetic immutable bytes"
    reference = store.save(content, "pdf", url="file:///C:/unchanged/paper.pdf", fetched_at=1)
    path = store._path(reference["sha256"], "pdf")
    io_path = Path("\\\\?\\" + str(path))
    first_sidecar = io_path.with_suffix(".pdf.json").read_bytes()
    assert store.read(reference) == content
    assert store.save(content, "pdf", url="https://example.org/reacquired", fetched_at=2) == reference
    assert io_path.read_bytes() == content
    assert io_path.with_suffix(".pdf.json").read_bytes() == first_sidecar
    assert json.loads(first_sidecar)["url"] == "file:///C:/unchanged/paper.pdf"
    captures = list(io_path.parent.glob("*.capture-*.json"))
    assert len(captures) == 2
    for capture in captures:
        assert capture.name.endswith(".capture-" + sha256(capture.read_bytes()).hexdigest() + ".json")
    with pytest.raises(OSError, match="Existing original differs"):
        store._publish(path, b"different collision bytes")
    assert io_path.read_bytes() == content
    changed = store.save(b"new original", "pdf", url="https://example.org/new", fetched_at=3)
    assert changed["sha256"] != reference["sha256"]
    assert store.read(changed) == b"new original"
    assert store.stats() == {"count": 2, "size_bytes": len(content) + len(b"new original"),
                             "automatic_deletion": False}


@pytest.mark.skipif(os.name != "nt", reason="Windows filesystem spelling")
def test_path_for_io_keeps_existing_extended_unc_and_relative_spelling():
    ordinary = Path(r"C:\synthetic\archive.db")
    extended = Path(r"\\?\C:\synthetic\archive.db")
    assert path_for_io(ordinary) == extended
    assert path_for_io(extended) == extended
    for path in (Path(r"\\server\share\archive.db"), Path("relative/archive.db")):
        assert path_for_io(path) == path


def _comparison_fixture(tmp_path, monkeypatch, *, denials, error_number=errno.EACCES,
                        existing=b"original", expire=False):
    store = OriginalStore(tmp_path / "archive.db")
    path = path_for_io(store._path(sha256(b"original").hexdigest(), "epub"))
    path.parent.mkdir(parents=True)
    path.write_bytes(existing)
    before = (path.read_bytes(), path.stat().st_ino, path.stat().st_nlink)
    actual_read = Path.read_bytes
    clock, attempts, delays = [0.0], [0], []
    def read(candidate):
        if candidate == path:
            attempts[0] += 1
            if attempts[0] <= denials:
                if expire:
                    clock[0] = 0.25
                if error_number == errno.ENOENT:
                    raise FileNotFoundError(error_number, "synthetic missing comparison path")
                raise PermissionError(error_number, "synthetic comparison contention")
        return actual_read(candidate)
    def sleep(delay):
        delays.append(delay)
        clock[0] += delay
    monkeypatch.setattr(Path, "read_bytes", read)
    monkeypatch.setattr(originals.time, "monotonic", lambda: clock[0])
    monkeypatch.setattr(originals.time, "sleep", sleep)
    return store, path, before, actual_read, attempts, delays, clock


@pytest.mark.skipif(os.name != "nt", reason="Windows comparison-read contention")
@pytest.mark.parametrize("denials", [1, 2, 4])
def test_existing_comparison_retries_transient_eacces_only(tmp_path, monkeypatch, denials):
    store, path, before, read, attempts, delays, clock = _comparison_fixture(
        tmp_path, monkeypatch, denials=denials)
    store._publish(path, b"original")
    assert attempts[0] == denials + 1
    assert len(delays) == denials and clock[0] <= 0.25
    assert (read(path), path.stat().st_ino, path.stat().st_nlink) == before
    assert not list(path.parent.glob(".original-*"))


@pytest.mark.skipif(os.name != "nt", reason="Windows comparison-read contention")
@pytest.mark.parametrize("expire,expected_attempts", [(False, 5), (True, 1)])
def test_existing_comparison_permanent_eacces_is_bounded(tmp_path, monkeypatch, expire, expected_attempts):
    store, path, before, read, attempts, delays, clock = _comparison_fixture(
        tmp_path, monkeypatch, denials=100, expire=expire)
    with pytest.raises(PermissionError) as failure:
        store._publish(path, b"original")
    assert failure.value.errno == errno.EACCES
    assert attempts[0] == expected_attempts and clock[0] <= 0.25
    assert len(delays) <= 4
    assert (read(path), path.stat().st_ino, path.stat().st_nlink) == before
    assert not list(path.parent.glob(".original-*"))


@pytest.mark.parametrize("error_number", [errno.EPERM, errno.ENOENT])
def test_existing_comparison_other_errors_do_not_retry(tmp_path, monkeypatch, error_number):
    store, path, before, read, attempts, delays, _ = _comparison_fixture(
        tmp_path, monkeypatch, denials=100, error_number=error_number)
    with pytest.raises(OSError) as failure:
        store._publish(path, b"original")
    assert failure.value.errno == error_number
    assert attempts[0] == 1 and not delays
    assert (read(path), path.stat().st_ino, path.stat().st_nlink) == before


@pytest.mark.skipif(os.name != "nt", reason="Windows comparison-read contention")
def test_transient_eacces_then_corrupt_existing_bytes_still_rejects(tmp_path, monkeypatch):
    store, path, before, read, attempts, _, _ = _comparison_fixture(
        tmp_path, monkeypatch, denials=1, existing=b"preexisting corrupted bytes")
    with pytest.raises(OSError, match="Existing original differs"):
        store._publish(path, b"original")
    assert attempts[0] == 2
    assert (read(path), path.stat().st_ino, path.stat().st_nlink) == before
    assert not list(path.parent.glob(".original-*"))


def test_posix_existing_comparison_does_not_retry_permission_error(tmp_path, monkeypatch):
    _, path, before, read, attempts, delays, _ = _comparison_fixture(tmp_path, monkeypatch, denials=100)
    # Change this module's platform branch only; pathlib and actual OS stay intact.
    monkeypatch.setattr(originals, "os", SimpleNamespace(name="posix"))
    with pytest.raises(PermissionError):
        originals._read_existing_content(path)
    assert attempts[0] == 1 and not delays
    assert (read(path), path.stat().st_ino, path.stat().st_nlink) == before
