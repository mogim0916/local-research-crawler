import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from local_crawler.archive import Archive
from local_crawler.archive_semantic import embed_archive, hybrid_search, vector_path


class Encoder:
    identity = "test:orthogonal"
    dimension = 2

    def embed(self, texts, *, query=False):
        return [[1, 0] if query or "coastal" in text else [0, 1] for text in texts]


def _page(number, text):
    return {"url": f"https://example.org/{number}", "title": f"Example {number}",
            "engine": "text", "markdown": text}


def test_hybrid_indexes_offsets_fuses_ranks_and_removes_with_backup(tmp_path, monkeypatch):
    archive = Archive(tmp_path / "synthetic.sqlite")
    lexical = _page(1, "river audit")
    shared = _page(2, "river coastal map")
    vector_only = _page(3, "z" * 1000 + "coastal records")
    for page in (lexical, shared, vector_only):
        archive.save(page)
    encoder = Encoder()
    monkeypatch.setattr("local_crawler.archive_semantic._encoder", lambda _: encoder)
    def search():
        return hybrid_search(archive, "river", 3, enabled=True, model_dir=tmp_path)

    assert embed_archive(archive.path)["index_present"] is False
    assert search()["notes"] == ["semantic_index_missing"]
    stats = embed_archive(archive.path, apply=True, encoder=encoder)
    assert stats["chunks"] == 4 and Path(stats["backups"]["archive"]).is_file()
    with closing(sqlite3.connect(vector_path(archive.path))) as vectors:
        assert [row[0] for row in vectors.execute(
            "SELECT offset FROM vectors WHERE url=? ORDER BY offset", (vector_only["url"],))] == [0, 1000]
    results = search()
    assert results["mode"] == "hybrid"
    assert results["results"][0]["url"] == shared["url"]
    semantic = next(hit for hit in results["results"] if hit["url"] == vector_only["url"])
    assert semantic["match"] == "semantic" and semantic["offset"] == 1000
    assert semantic["excerpt"] == "coastal records"
    archive.save(_page(3, "A newer unrelated document."))
    assert vector_only["url"] not in [hit["url"] for hit in search()["results"]]
    removed = embed_archive(archive.path, apply=True, remove=True)
    assert Path(removed["backups"]["vectors"]).is_file() and not vector_path(archive.path).exists()
    assert search()["mode"] == "keyword"


def test_failed_vector_rebuild_keeps_previous_index_and_disabled_mode_is_keyword(tmp_path):
    archive = Archive(tmp_path / "synthetic.sqlite")
    archive.save(_page(1, "river"))
    embed_archive(archive.path, apply=True, encoder=Encoder())
    target = vector_path(archive.path)
    previous = target.read_bytes()

    class Invalid(Encoder):
        def embed(self, texts, *, query=False):
            return [[0, 0] for _ in texts]

    with pytest.raises(ValueError, match="semantic_invalid_embedding"):
        embed_archive(archive.path, apply=True, encoder=Invalid())
    assert target.read_bytes() == previous
    result = hybrid_search(archive, "river", 10, enabled=False, model_dir=tmp_path)
    assert result == {"mode": "keyword", "results": archive.search("river"), "notes": ["semantic_disabled"]}
