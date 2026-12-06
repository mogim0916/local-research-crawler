from concurrent.futures import ThreadPoolExecutor
from hashlib import sha256
import json

import pytest

from local_crawler.originals import OriginalStore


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
