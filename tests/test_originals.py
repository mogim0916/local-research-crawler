from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json
import os
from pathlib import Path

import pytest

from local_crawler.originals import OriginalStore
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
