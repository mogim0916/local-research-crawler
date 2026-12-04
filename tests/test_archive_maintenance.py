import sqlite3
from contextlib import closing
from pathlib import Path

import pytest

from local_crawler.archive import Archive
from local_crawler.archive_maintenance import archive_lease, reindex_archive


def page(url="https://example.org/one", body="배외측전전두피질 近代中国历史 東京都市計画"):
    return {"url": url, "title": "Archive example", "engine": "text", "markdown": body}


def test_trigram_is_explicit_and_backed_up_and_can_be_removed(tmp_path):
    archive = Archive(tmp_path / "test.sqlite")
    article = page()
    archive.save(article)
    assert archive.search("전전두피질") == []
    assert reindex_archive(archive.path)["index_present"] is False
    assert list(tmp_path.glob("*.backup-*.sqlite")) == []
    applied = reindex_archive(archive.path, apply=True)
    assert applied["rows"] == 1
    with closing(sqlite3.connect(Path(applied["backup"]))) as db:
        assert db.execute("SELECT markdown FROM archive_pages").fetchone()[0] == article["markdown"]
        assert db.execute("SELECT count(*) FROM sqlite_master WHERE name='archive_trigram'").fetchone()[0] == 0
    for query in ("전전두피질", "中国历史", "都市計画"):
        hit, = archive.search(query)
        assert hit["url"] == article["url"] and hit["match"] == "trigram"
    assert archive.search("전두") == []
    archive.save(page("https://example.org/two", "전전두피질"))
    hit, = archive.search("전전두피질")
    assert hit["match"] == "exact"
    archive.save(page("https://example.org/three", "추가로배외측전전두피질을찾음"))
    matches = archive.search("측전전두")
    assert {match["url"] for match in matches} == {article["url"], "https://example.org/three"}
    assert all(match["match"] == "trigram" for match in matches)
    archive.save(page(article["url"], "Revised captured text"))
    assert archive.search("都市計画") == []
    assert reindex_archive(archive.path, apply=True, remove=True)["rows"] == 3
    assert archive.search("측전전두") == []
    assert archive.search("Revised")[0]["match"] == "exact"


def test_reindex_declines_while_a_server_lease_is_active(tmp_path):
    archive = Archive(tmp_path / "test.sqlite")
    with archive_lease(archive.path), archive_lease(archive.path):
        with pytest.raises(ValueError, match="server or maintenance is active"):
            reindex_archive(archive.path, apply=True)
    assert list(tmp_path.glob("*.backup-*.sqlite")) == []
    assert reindex_archive(archive.path, apply=True)["status"] == "applied"
