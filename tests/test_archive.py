from concurrent.futures import ThreadPoolExecutor
import hashlib
import sqlite3

import pytest

from local_crawler.archive import Archive


@pytest.fixture
def archive(tmp_path):
    return Archive(tmp_path / "data" / "archive.db")


def page(url="https://example.com/article", text="수학 학습 자료 미분 calculus"):
    return {
        "url": url,
        "title": "공부 노트",
        "markdown": text,
        "engine": "trafilatura",
        "published_at": "2026-11-30",
        "author": "재희",
        "warnings": ["example"],
        "metadata": {"language": "ko"},
        "cached": False,
    }


def test_cache_round_trip_preserves_metadata_and_does_not_mutate_input(archive):
    original = page()
    archive.save(original)
    result = archive.get(original["url"], 3600)
    assert result == {**original, "cached": True}
    assert original["cached"] is False
    assert archive.get("https://example.com/missing", 3600) is None
    assert archive.get(original["url"], 0) is None


@pytest.mark.parametrize(("plural", "singular"), [
    ("transformers", "Transformer"), ("benches", "bench"), ("queries", "query"), ("buses", "bus"),
])
def test_archive_tries_english_plural_stems_only_without_hits(archive, plural, singular):
    archive.save(page(text=singular + " documentation"))
    fallback, = archive.search(plural + " documentation")
    assert fallback["match"] == "stem_prefix"
    archive.save(page("https://example.com/prefix", plural + "guide documentation"))
    archive.save(page("https://example.com/exact", plural + " documentation"))
    assert [row["match"] for row in archive.search(plural + " documentation")] == ["exact", "prefix"]


def test_cache_ttl_is_measured_from_save_and_expired_pages_remain_searchable(archive, monkeypatch):
    monkeypatch.setattr("local_crawler.archive.time.time", lambda: 1000.0)
    archive.save(page())
    monkeypatch.setattr("local_crawler.archive.time.time", lambda: 1060.0)
    assert archive.get(page()["url"], 61) is not None
    assert archive.get(page()["url"], 60) is None
    assert archive.search("미분")[0]["url"] == page()["url"]


def test_replay_preserves_capture_time_and_does_not_refresh_network_cache(archive, monkeypatch):
    monkeypatch.setattr("local_crawler.archive.time.time", lambda: 2000.0)
    assert archive.save(page(), fetched_at=1000, preserve_newer=True) is True
    assert archive.get(page()["url"], 999) is None
    assert archive.get(page()["url"], 1001) is not None
    assert archive.search("미분")[0]["url"] == page()["url"]


def test_replay_newer_guard_keeps_page_and_fts_atomic(archive):
    assert archive.save(page(text="Liveword"), fetched_at=2000) is True
    assert archive.save(page(text="Staleimport"), fetched_at=1000, preserve_newer=True) is False
    assert archive.search("Staleimport") == []
    assert archive.search("Liveword")
    # A new parser revision of the same capture can replace its extraction.
    assert archive.save(page(text="Correctedword"), fetched_at=2000, preserve_newer=True) is True
    assert archive.search("Liveword") == []
    assert archive.search("Correctedword")


def test_verified_previous_payload_can_replace_legacy_save_clock_only_while_unchanged(archive):
    original = page(text="Oldparsedword") | {"fetched_at": "1970-01-01T00:16:40+00:00"}
    archive.save(original, fetched_at=1000.001)
    with sqlite3.connect(archive.path) as connection:
        stored = connection.execute("SELECT payload FROM archive_pages").fetchone()[0]
    expected = hashlib.sha256(stored.encode("utf-8")).hexdigest()
    assert archive.save(page(text="Fixedword"), fetched_at=1000, preserve_newer=True,
                        expected_previous_payload_sha256=expected) is True
    assert archive.search("Oldparsedword") == []
    assert archive.search("Fixedword")
    archive.save(page(text="Newliveword"), fetched_at=1100)
    assert archive.save(page(text="Stalereplay"), fetched_at=1000, preserve_newer=True,
                        expected_previous_payload_sha256=expected) is False
    assert archive.search("Stalereplay") == []
    assert archive.search("Newliveword")


@pytest.mark.parametrize("timestamp", [-1, float("nan"), float("inf"), True, "1000"])
def test_replay_rejects_invalid_capture_timestamp_without_writes(archive, timestamp):
    with pytest.raises(ValueError, match="timestamp"):
        archive.save(page(), fetched_at=timestamp)
    assert archive.search("미분") == []


def test_review_warning_is_bound_to_exact_text_and_exposed_by_archive(archive, monkeypatch):
    original = page()
    archive.save(original)  # A document saved before a later quality review.
    decision = {"capture_id": "review-fixture", "decision": "annotate_extraction",
                "applies_to": "extraction_revision", "reason": "Table cell boundaries were lost.",
                "evidence": {"source_url": original["url"]},
                "markdown_sha256": hashlib.sha256(original["markdown"].encode()).hexdigest()}
    monkeypatch.setattr("local_crawler.review_registry._evidence", lambda: {"decisions": [decision]})
    reviewed = archive.get(original["url"], 3600)
    assert reviewed["markdown"] == original["markdown"]
    assert decision["reason"] in reviewed["warnings"]
    assert reviewed["quality"]["reviewed_extraction_findings"] == [decision]
    archive.save(original)
    assert decision["reason"] in archive.search("미분")[0]["warnings"]
    archive.save(page(text=original["markdown"] + " changed"))
    assert decision["reason"] not in archive.get(original["url"], 3600)["warnings"]


@pytest.mark.parametrize("ttl", [-1, float("nan"), float("inf")])
def test_reject_invalid_ttl(archive, ttl):
    with pytest.raises(ValueError):
        archive.get(page()["url"], ttl)


def test_replacement_removes_stale_fts_terms_and_avoids_duplicate_results(archive):
    archive.save(page(text="Oldword calculus"))
    archive.save(page(text="Newword algebra"))
    assert archive.search("Oldword") == []
    results = archive.search("Newword")
    assert len(results) == 1
    assert "[Newword]" in results[0]["excerpt"]
    assert results[0]["engine"] == "trafilatura"


def test_korean_and_literal_punctuation_queries(archive):
    archive.save(page())
    assert len(archive.search("수학 학습")) == 1
    assert len(archive.search('수학!! "학습')) == 1
    assert archive.search('" () : + - *') == []
    assert archive.search('수학 OR 모르는단어') == []
    # These are prose tokens, never unescaped FTS expressions.
    for query in ['NOT', 'NEAR(', 'title:foo', '"unterminated', "x' OR 1=1 --"]:
        assert archive.search(query) == []


def test_search_exposes_pdf_metadata_uncertainty_before_opening_document(archive):
    document = page(text="Machine learning lecture")
    document.update(engine="pypdf", title="Stale PDF title",
                    title_provenance="PDF metadata /Title",
                    quality={"bibliographic_metadata_verified": False},
                    warnings=["Document properties have not been verified against the title page."])
    archive.save(document)
    result = archive.search("machine learning")[0]
    assert result["title_provenance"] == "PDF metadata /Title"
    assert result["quality"]["bibliographic_metadata_verified"] is False
    assert result["warnings"] == document["warnings"]


def test_limits_and_ordering(archive):
    for index in range(4):
        archive.save(page(f"https://example.com/{index}", "공통 검색 자료"))
    assert len(archive.search("공통", limit=2)) == 2
    for limit in (0, 51, -1, True, 1.5):
        with pytest.raises(ValueError):
            archive.search("공통", limit)
    with pytest.raises(ValueError):
        archive.search("x" * 513)
    with pytest.raises(ValueError):
        archive.search("x " * 33)


def test_empty_or_unserializable_extraction_does_not_replace_existing_page(archive):
    archive.save(page())
    with pytest.raises(ValueError, match="Empty"):
        archive.save(page(text=" \n\t"))
    malformed = {**page(), "metadata": object()}
    with pytest.raises(TypeError):
        archive.save(malformed)
    assert len(archive.search("미분")) == 1


def test_fts_write_failure_rolls_back_page_update(archive):
    archive.save(page())
    # Force the second half of save() to fail without relying on monkeypatching
    # sqlite internals; the first half must be rolled back with it.
    with sqlite3.connect(archive.path) as connection:
        connection.execute("DROP TABLE archive_fts")
    with pytest.raises(sqlite3.OperationalError):
        archive.save(page(text="replacement should roll back"))
    assert archive.get(page()["url"], 3600)["markdown"] == page()["markdown"]


def test_archive_can_be_used_from_worker_threads(archive):
    with ThreadPoolExecutor(max_workers=4) as pool:
        list(pool.map(lambda i: archive.save(page(f"https://example.com/{i}")), range(12)))
    assert len(archive.search("미분", 50)) == 12
    # A newly constructed instance sees the same persisted database.
    assert len(Archive(archive.path).search("미분", 50)) == 12


def _titled(url, title, text):
    document = page(url, text)
    document["title"] = title
    return document


def test_prefix_fallback_finds_korean_particles_and_inflections(archive):
    archive.save(_titled("https://example.com/a", "전두엽과 기억", "배경 설명"))
    archive.save(page("https://example.com/b", "연구는 전두엽이 판단을 돕는다고 본다"))
    archive.save(page("https://example.com/c", "공리주의적 접근과 도덕 판단"))
    archive.save(page("https://example.com/d", "Researchers' notes on memory"))
    for query, urls in [("전두엽", {"https://example.com/a", "https://example.com/b"}),
                        ("공리주의", {"https://example.com/c"}),
                        ("researcher", {"https://example.com/d"})]:
        results = archive.search(query)
        assert {result["url"] for result in results} == urls
        assert {result["match"] for result in results} == {"prefix"}


def test_exact_matches_come_first_and_are_not_duplicated(archive):
    archive.save(page("https://example.com/prefix", "전두엽이 활동한다"))
    archive.save(page("https://example.com/exact", "전두엽 연구"))
    results = archive.search("전두엽")
    assert [(r["url"], r["match"]) for r in results] == [
        ("https://example.com/exact", "exact"), ("https://example.com/prefix", "prefix")]
    # Exact-only results never trigger duplicates or a prefix label.
    assert [r["match"] for r in archive.search("전두엽 연구")] == ["exact"]


def test_prefix_fallback_applies_per_term_in_multi_term_and(archive):
    archive.save(page("https://example.com/a", "전두엽이 도덕 판단을 돕는다"))
    archive.save(page("https://example.com/b", "전두엽이 기억을 돕는다"))
    results = archive.search("전두엽 도덕")
    assert [(r["url"], r["match"]) for r in results] == [("https://example.com/a", "prefix")]
    # A term that does not qualify (short Latin) must still match whole words only.
    archive.save(page("https://example.com/c", "AIdriven systems and 전두엽이"))
    assert archive.search("전두엽 ai") == []


def test_limit_is_respected_across_exact_and_prefix_phases(archive):
    for index in range(3):
        archive.save(page(f"https://example.com/exact{index}", "공통 검색"))
        archive.save(page(f"https://example.com/prefix{index}", "공통의 검색"))
    results = archive.search("공통", limit=4)
    assert [r["match"] for r in results] == ["exact"] * 3 + ["prefix"]
    assert len({r["url"] for r in results}) == 4
    assert len(archive.search("공통", limit=50)) == 6
    assert [r["match"] for r in archive.search("공통", limit=3)] == ["exact"] * 3


def test_prefix_fallback_keeps_operator_like_input_neutral(archive):
    archive.save(page("https://example.com/a", "NEAR OR 전두엽이 title x"))
    # `*` and operators in user input are stripped to literal words; never a prefix wildcard.
    for query in ["NEAR OR *", '"a" OR b*', "title:x", "abcd* OR", '전두엽* NEAR(a b)', "전두엽\" OR \"x"]:
        results = archive.search(query)
        assert all(r["match"] in {"exact", "prefix"} for r in results)
    assert archive.search('"a" OR b*') == []
    assert archive.search("전두엽* OR 없는단어") == []
    assert [r["match"] for r in archive.search("title:x")] == ["exact"]
    # `ab*` is just the short word `ab`, not a wildcard for `abcdef`.
    archive.save(page("https://example.com/b", "abcdef"))
    assert archive.search("ab*") == []
    assert archive.search("ab") == []


def test_short_non_hangul_terms_do_not_use_prefix_matching(archive):
    archive.save(page("https://example.com/a", "air aircraft aisle"))
    assert archive.search("ai") == []
    assert archive.search("air") != []  # exact whole-word match is unaffected
    assert [r["match"] for r in archive.search("aircr")] == ["prefix"]
    assert archive.search("ais") == []


def test_two_character_korean_terms_qualify_for_prefix(archive):
    archive.save(page("https://example.com/a", "도덕적 판단"))
    results = archive.search("도덕")
    assert [(r["url"], r["match"]) for r in results] == [("https://example.com/a", "prefix")]
    # One Hangul character is still too broad.
    assert archive.search("도") == []
