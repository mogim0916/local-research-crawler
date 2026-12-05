"""Search-only regression for a spacing diaeresis in extracted PDF names."""

import hashlib
import sqlite3

import pytest

from local_crawler.archive import Archive, _split_diaeresis_fallback


@pytest.fixture
def archive(tmp_path):
    return Archive(tmp_path / "synthetic.db")


def save(archive, key, text):
    archive.save({"url": "https://example.test/" + key, "title": "Synthetic PDF",
                  "markdown": text, "engine": "pypdf", "published_at": None})


def snapshot(archive):
    with sqlite3.connect(archive.path) as connection:
        rows = [connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                for table in ("archive_pages", "archive_fts", "sqlite_master")]
    return hashlib.sha256(repr(rows).encode("utf-8")).hexdigest()


def test_search_matches_literal_split_after_exact_and_prefix_without_writing(archive):
    save(archive, "exact", "Schrödinger bridge")
    save(archive, "prefix", "Schrödingerian bridge")
    save(archive, "split", "Schr¨ odinger bridge")
    before = snapshot(archive)
    results = archive.search("Schrödinger")
    assert [(r["url"].rsplit("/", 1)[-1], r["match"]) for r in results] == [
        ("exact", "exact"), ("prefix", "prefix"), ("split", "split_diaeresis")]
    assert snapshot(archive) == before
    assert archive.get("https://example.test/split", 3600)["markdown"] == "Schr¨ odinger bridge"
    assert len(archive.search("Schrödinger", limit=2)) == 2


@pytest.mark.parametrize("text", [
    "Schr odinger bridge", "odinger Schr bridge", "Schr noisy odinger bridge",
    "Schr¨\nodinger bridge", "Schr¨    odinger bridge", "Schr¨ odingerian bridge",
    "Schr¨ odinger_suffix bridge", "prefixSchr¨ odinger bridge",
    "éSchr¨ odinger bridge", "Schr¨ odingeré bridge", "Schr¨ odınger bridge",
    "Schr¨ odinger has no second query term",
])
def test_near_candidates_require_literal_pattern_and_all_query_terms(archive, text):
    save(archive, "decoy", text)
    assert archive.search("Schrödinger bridge") == []


def test_case_and_decomposed_query_work_but_other_words_remain_exact(archive):
    save(archive, "split", "SCHR¨ ODINGER bridge")
    assert archive.search("Schro\u0308dinger bridge")[0]["match"] == "split_diaeresis"
    assert archive.search("Schrödinger bridges") == []
    assert archive.search("Schrödinger OR absent") == []


@pytest.mark.parametrize("terms", [
    ["naïve"], ["fürther"], ["abcdefgh"], ["Schrödïnger"], ["Schrödinger", "Schrödinger"],
    ["éSchrödinger"], ["x" * 60 + "öabcde"], ["öööööööö"],
])
def test_fallback_is_limited_to_one_long_ascii_based_latin_word(terms):
    assert _split_diaeresis_fallback(terms) is None


def test_result_limit_and_url_deduplication_apply_to_fallback(archive):
    for index in range(5):
        save(archive, str(index), "Schr¨ odinger bridge")
    results = archive.search("Schrödinger", 3)
    assert len(results) == len({r["url"] for r in results}) == 3
    assert {r["match"] for r in results} == {"split_diaeresis"}


def test_candidate_character_budget_bounds_work_and_can_miss_late_text(archive):
    save(archive, "late", "Schr odinger " + "x " * 40000 + "Schr¨ odinger")
    assert archive.search("Schrödinger") == []
    # A valid indexed candidate is inspected only up to the document prefix cap.
    # This is intentionally an incomplete search aid, not a full body scan.
    with sqlite3.connect(archive.path) as connection:
        connection.row_factory = sqlite3.Row
        sql = []
        connection.set_trace_callback(sql.append)
        expression, pattern = _split_diaeresis_fallback(["Schrödinger"])
        assert archive._split_diaeresis_candidates(connection, expression, pattern) == ()
    assert any("MATCH" in statement and "substr(p.markdown, 1, 65536)" in statement
               and "LIMIT 200" in statement for statement in sql)


def test_candidate_cursor_is_streamed_and_closed_at_total_character_budget():
    class Rows:
        visited = 0
        closed = False

        def __iter__(self):
            for index in range(200):
                self.visited += 1
                yield {"url": str(index), "title": "x" * 4096, "markdown": "x" * 65536}

        def close(self):
            self.closed = True

    class Connection:
        rows = Rows()

        def execute(self, expression, args):
            return self.rows

    connection = Connection()
    expression, pattern = _split_diaeresis_fallback(["Schrödinger"])
    assert Archive._split_diaeresis_candidates(connection, expression, pattern) == ()
    assert connection.rows.visited == 15  # 14 rows reviewed; the next would exceed 1M.
    assert connection.rows.closed is True
