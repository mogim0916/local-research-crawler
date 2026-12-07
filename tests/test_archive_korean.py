"""Bounded Korean compound search over synthetic, preserved archives only."""

from contextlib import contextmanager
import hashlib
import sqlite3

import pytest

from local_crawler import archive as module
from local_crawler.archive import Archive


@pytest.fixture
def archive(tmp_path):
    return Archive(tmp_path / "synthetic.db")


def save(archive, key, text, *, title="Synthetic"):
    archive.save({"url": "https://example.test/" + key, "title": title,
                  "markdown": text, "engine": "synthetic", "published_at": None,
                  "warnings": ["Preserved warning"],
                  "quality": {"bibliographic_metadata_verified": False}}, fetched_at=123)


def snapshot(archive):
    connection = sqlite3.connect(archive.path)
    try:
        values = [connection.execute(f"SELECT * FROM {table} ORDER BY 1").fetchall()
                  for table in ("archive_pages", "archive_fts", "sqlite_master")]
        connection.execute("PRAGMA wal_checkpoint(TRUNCATE)")
    finally:
        connection.close()
    return values, hashlib.sha256(archive.path.read_bytes()).hexdigest()


def test_exact_prefix_infix_order_deduplication_and_preservation(archive):
    save(archive, "infix", "복내측전전두피질의 도덕 판단")
    save(archive, "prefix", "전전두피질의 도덕 판단")
    save(archive, "exact", "전전두피질 도덕 판단")
    before = snapshot(archive)
    results = archive.search("전전두피질")
    assert [(r["url"].rsplit("/", 1)[-1], r["match"]) for r in results] == [
        ("exact", "exact"), ("prefix", "prefix"), ("infix", "infix")]
    assert "[복내측전전두피질의]" in results[-1]["excerpt"]
    assert all(r["warnings"] == ["Preserved warning"] for r in results)
    assert all(r["quality"] == {"bibliographic_metadata_verified": False} for r in results)
    assert results[-1]["match_details"]["infix_search"]["complete"] is False
    assert snapshot(archive) == before
    assert archive.get("https://example.test/infix", 10**12)["markdown"] == "복내측전전두피질의 도덕 판단"
    assert [r["match"] for r in archive.search("전전두피질", 2)] == ["exact", "prefix"]


def test_multi_term_and_keeps_prefix_and_short_latin_constraints(archive):
    save(archive, "good", "복내측전전두피질의 도덕적 판단 ai")
    save(archive, "missing", "복내측전전두피질의 기억 ai")
    save(archive, "latin_prefix", "복내측전전두피질의 도덕적 판단 aidriven")
    assert [r["url"] for r in archive.search("전전두피질 도덕 ai")] == ["https://example.test/good"]
    assert archive.search("전전두피질 도덕 absent") == []
    assert archive.search("전전두피질 OR absent") == []


def test_multiple_compounds_can_expand_without_dropping_a_term(archive):
    save(archive, "good", "복내측전전두피질의 비공리주의적 분석")
    save(archive, "missing", "복내측전전두피질의 분석")
    results = archive.search("전전두피질 공리주의")
    assert [r["url"] for r in results] == ["https://example.test/good"]
    assert results[0]["match"] == "infix"


@pytest.mark.parametrize("query,text", [
    ("피", "전전두피질"), ("피질", "전전두피질"), ("cortex", "prefrontalcortex"),
    ("x전전두피질", "복내측x전전두피질"), ("ᄌᄌᄃ", "복내측ᄌᄌᄃ피질"),
    ("가" * 33, "나" + "가" * 33),
])
def test_short_latin_mixed_jamo_and_overlong_queries_do_not_expand(archive, query, text):
    save(archive, "unsupported", text)
    assert archive.search(query) == []


def test_decomposed_modern_hangul_query_and_punctuation_are_literal(archive):
    import unicodedata
    save(archive, "good", "복내측전전두피질의 도덕")
    assert archive.search(unicodedata.normalize("NFD", "전전두피질"))[0]["match"] == "infix"
    assert archive.search('"전전두피질"!! 도덕*')[0]["match"] == "infix"
    assert archive.search('전전두피질" OR "없는단어') == []


def test_indexed_snippet_can_find_late_body_and_title_without_prefix_scan(archive):
    save(archive, "late", "배경 " * 40000 + "복내측전전두피질의 판단")
    save(archive, "title", "본문 설명", title="복내측전전두피질의")
    results = archive.search("전전두피질")
    assert {r["url"].rsplit("/", 1)[-1] for r in results} == {"late", "title"}
    assert "[복내측전전두피질의]" in next(r for r in results if r["url"].endswith("late"))["excerpt"]


def test_search_works_on_read_only_main_and_leaves_physical_database_unchanged(archive, monkeypatch):
    save(archive, "infix", "복내측전전두피질의 도덕")
    before = snapshot(archive)
    statements = []

    @contextmanager
    def read_only():
        connection = sqlite3.connect(archive.path.as_uri() + "?mode=ro", uri=True)
        connection.row_factory = sqlite3.Row
        connection.set_trace_callback(statements.append)
        try:
            yield connection
        finally:
            connection.close()

    monkeypatch.setattr(archive, "_connect", read_only)
    assert archive.search("전전두피질")[0]["match"] == "infix"
    assert snapshot(archive) == before
    assert any("temp.archive_infix_vocab" in sql for sql in statements)
    assert not any("UPDATE " in sql or "DELETE " in sql or "INSERT " in sql for sql in statements)
    assert all("MATCH" in sql for sql in statements if "JOIN archive_pages" in sql)


@pytest.mark.parametrize("cap,value,reason", [
    ("_KOREAN_INFIX_VOCABULARY_LIMIT", 0, "vocabulary_terms"),
    ("_KOREAN_INFIX_CHARACTER_LIMIT", 0, "vocabulary_characters"),
    ("_KOREAN_INFIX_PER_TERM_LIMIT", 0, "expansions_per_term"),
    ("_KOREAN_INFIX_EXPANSION_LIMIT", 0, "total_expansions"),
    ("_KOREAN_INFIX_SECONDS", 0, "deadline"),
    ("_KOREAN_INFIX_VM_STEPS", 1, "vm_steps"),
])
def test_work_budget_exhaustion_keeps_existing_exact_results(archive, monkeypatch, cap, value, reason):
    save(archive, "exact", "전전두피질")
    save(archive, "infix", "복내측전전두피질의")
    monkeypatch.setattr(module, cap, value)
    if reason == "vm_steps":
        monkeypatch.setattr(module, "_KOREAN_INFIX_PROGRESS_INTERVAL", 1)
    result = archive.search("전전두피질")
    assert [r["match"] for r in result] == ["exact"]
    assert reason in result[0]["match_details"]["infix_search"]["stopped_by"]


def test_expansion_and_result_limits_are_independent(archive, monkeypatch):
    for index, prefix in enumerate(["가", "나", "다", "라", "마"]):
        save(archive, str(index), prefix + "전전두피질의")
    monkeypatch.setattr(module, "_KOREAN_INFIX_PER_TERM_LIMIT", 2)
    results = archive.search("전전두피질", 50)
    assert len(results) == 2
    assert "expansions_per_term" in results[0]["match_details"]["infix_search"]["stopped_by"]
    assert len(archive.search("전전두피질", 1)) == 1


def test_lexicographic_cutoff_discloses_last_examined_term_and_misses_later_compound(archive, monkeypatch):
    save(archive, "filler", "가가가 가가나 가가다")
    save(archive, "early", "가전전두피질")
    save(archive, "late", "하전전두피질")
    save(archive, "exact", "전전두피질")
    save(archive, "prefix", "전전두피질의")
    monkeypatch.setattr(module, "_KOREAN_INFIX_VOCABULARY_LIMIT", 4)
    results = archive.search("전전두피질")
    assert [(r["url"].rsplit("/", 1)[-1], r["match"]) for r in results] == [
        ("exact", "exact"), ("prefix", "prefix"), ("early", "infix")]
    for result in results:
        details = result["match_details"]["infix_search"]
        assert details["vocabulary_order"] == "lexicographic"
        assert details["vocabulary_terms_examined"] == 4
        assert details["examined_through"] == "가전전두피질"
        assert details["stopped_by"] == ["vocabulary_terms"]
        assert "first 4 Hangul-leading" in details["note"]
        assert "Later terms can be missed" in details["note"]
        assert details["complete"] is False


def test_missing_vocab_module_keeps_prior_results_and_reports_unavailable(archive, monkeypatch):
    save(archive, "exact", "전전두피질")
    original_connect = archive._connect

    class MissingVocabulary:
        def __init__(self, connection):
            self.connection = connection

        def execute(self, sql, *args):
            if "CREATE VIRTUAL TABLE" in sql:
                raise sqlite3.OperationalError("no such module: fts5vocab")
            return self.connection.execute(sql, *args)

        def set_progress_handler(self, *args):
            return self.connection.set_progress_handler(*args)

    @contextmanager
    def connection_without_vocab():
        with original_connect() as connection:
            yield MissingVocabulary(connection)

    monkeypatch.setattr(archive, "_connect", connection_without_vocab)
    result = archive.search("전전두피질")
    assert result[0]["match"] == "exact"
    assert result[0]["match_details"]["infix_search"]["status"] == "unavailable"


def test_interrupt_handler_is_removed_before_reusing_connection(archive, monkeypatch):
    save(archive, "infix", "복내측전전두피질의")
    monkeypatch.setattr(module, "_KOREAN_INFIX_VM_STEPS", 1)
    monkeypatch.setattr(module, "_KOREAN_INFIX_PROGRESS_INTERVAL", 1)
    with archive._connect() as connection:
        rows, details = archive._korean_infix_rows(connection, ["전전두피질"], ['"전전두피질"'], 10, ())
        assert rows == [] and details["status"] == "interrupted"
        assert connection.execute("WITH RECURSIVE n(x) AS (VALUES(1) UNION ALL "
                                  "SELECT x+1 FROM n WHERE x<1000) SELECT sum(x) FROM n").fetchone()[0] == 500500
