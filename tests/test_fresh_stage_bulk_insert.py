"""Focused empty-stage archive tests for the isolated draft patch."""

import sqlite3

import pytest

from local_crawler.archive import Archive


def page(article, markdown="교육 research outcome", **overrides):
    return {
        "url": f"https://example.org/reviewed/{article}",
        "title": f"Reviewed {article}",
        "markdown": markdown,
        "engine": "jats",
        "cached": True,
        "quality": {"status": "needs_review"},
        "warnings": ["Unverified table"],
        "title_provenance": "explicit source title",
        **overrides,
    }


def stored(archive):
    with sqlite3.connect(archive.path) as connection:
        return (
            connection.execute("SELECT * FROM archive_pages ORDER BY url").fetchall(),
            connection.execute("SELECT url, title, markdown FROM archive_fts ORDER BY url").fetchall(),
        )


def test_empty_bulk_stage_matches_saved_payloads_dates_and_search(tmp_path):
    historical = Archive(tmp_path / "current.sqlite")
    stage = Archive(tmp_path / "stage.sqlite")
    inputs = [
        (page(1), 1760000000.001),
        (page(2, published_at="2025-10-10"), 1760000012.23456),
        (page(3, "research research outcome", extra={"values": [None, "β"]}), 1760000023.456),
    ]
    for item, stamp in inputs:
        assert historical.save(item, fetched_at=stamp, preserve_newer=True) is True
    assert stage.populate_empty(iter(inputs)) == 3
    assert stored(stage) == stored(historical)
    for query in ("research outcome", "교육", "research OR missing", "missing"):
        assert stage.search(query) == historical.search(query)
    # The stage remains compatible with ordinary archive writers and search.
    changed = page(1, "Replacementonly text")
    assert stage.save(changed, fetched_at=1760000034, preserve_newer=True) is True
    assert [result["url"] for result in stage.search("Replacementonly")] == [changed["url"]]
    assert changed["url"] not in [result["url"] for result in stage.search("교육")]


@pytest.mark.parametrize("nonempty_table", ["archive_pages", "archive_fts"])
def test_refuses_existing_archive_or_orphaned_fts_without_consuming_input(tmp_path, nonempty_table):
    stage = Archive(tmp_path / "stage.sqlite")
    if nonempty_table == "archive_pages":
        stage.save(page(1), fetched_at=1)
    else:
        with sqlite3.connect(stage.path) as connection:
            connection.execute("INSERT INTO archive_fts(url,title,markdown) VALUES('orphan','Orphan','orphan')")
    initial = stored(stage)

    def entries():
        pytest.fail("A nonempty archive must fail before reading any proposed page.")
        yield

    with pytest.raises(ValueError, match="requires an empty"):
        stage.populate_empty(entries())
    assert stored(stage) == initial


def test_duplicate_url_rolls_back_prior_rows_and_can_retry_same_empty_stage(tmp_path):
    stage = Archive(tmp_path / "stage.sqlite")
    with pytest.raises(sqlite3.IntegrityError):
        stage.populate_empty([(page(1), 1), (page(2), 2), (page(1, "Collision"), 3)])
    assert stored(stage) == ([], [])
    assert stage.populate_empty([(page(2), 2)]) == 1


@pytest.mark.parametrize("failure", ["invalid_metadata", "source_read", "fts_write"])
def test_failure_rolls_back_independent_page_and_fts_writes(tmp_path, failure):
    stage = Archive(tmp_path / "stage.sqlite")
    if failure == "fts_write":
        # Simulate a real FTS content write failure on the second staged row.
        with sqlite3.connect(stage.path) as connection:
            connection.execute("""
                CREATE TRIGGER simulated_fts_failure BEFORE INSERT ON archive_fts_content
                WHEN new.c0 = 'https://example.org/reviewed/2'
                BEGIN SELECT RAISE(ABORT, 'simulated write failure'); END
            """)

    def feed():
        yield page(1), 1
        if failure == "source_read":
            raise OSError("simulated source read failure")
        if failure == "invalid_metadata":
            yield page(2, unresolved={"score": float("nan")}), 2
        else:
            yield page(2), 2

    expected = {
        "invalid_metadata": ValueError,
        "source_read": OSError,
        "fts_write": sqlite3.DatabaseError,
    }[failure]
    with pytest.raises(expected):
        stage.populate_empty(feed())
    assert stored(stage) == ([], [])
