"""Regression cases for the bounded Hangul vocabulary scan."""

import pytest

from local_crawler import archive as archive_module
from local_crawler.archive import Archive


TERM = "전전두피질"
FIRST = "가" + TERM
SECOND = "나" + TERM
THIRD = "다" + TERM


def _archive(tmp_path, documents):
    archive = Archive(tmp_path / "synthetic.db")
    for key, text in documents.items():
        archive.save({
            "url": f"https://example.test/{key}",
            "title": "Synthetic",
            "markdown": text,
            "engine": "synthetic",
        }, fetched_at=123)
    return archive


def test_mixed_query_and_hangul_token_boundaries(tmp_path, monkeypatch):
    monkeypatch.setattr(archive_module.time, "monotonic", lambda: 10.0)
    token = FIRST + "가" * (64 - len(FIRST))
    archive = _archive(tmp_path, {
        "exact": f"{TERM} model",
        "prefix": f"{TERM}의 model",
        "length-64": f"{token} model",
        "length-65": f"{token}가 model",
        "mixed-token": f"{FIRST}ai model",
        "jamo-token": f"{FIRST}ㄱ model",
        "missing-english": FIRST,
        "english-prefix": f"{FIRST} modeling",
    })

    results = archive.search(f"{TERM} model")

    assert [(row["url"].rsplit("/", 1)[-1], row["match"]) for row in results] == [
        ("exact", "exact"), ("prefix", "prefix"),
        ("length-64", "infix"), ("english-prefix", "infix"),
    ]
    details = results[0]["match_details"]["infix_search"]
    assert all(row["match_details"]["infix_search"] == details for row in results)
    assert details["expanded_term_count"] == 2
    assert details["stopped_by"] == []


@pytest.mark.parametrize("expired_after,examined_through", [
    (0, None),
    (1, FIRST),
    (2, SECOND),
    (3, THIRD),
])
def test_clock_boundary_stays_at_vocabulary_rows(tmp_path, monkeypatch, expired_after, examined_through):
    archive = _archive(tmp_path, {"one": FIRST, "two": SECOND, "three": THIRD})
    monkeypatch.setattr(archive_module, "_KOREAN_INFIX_SECONDS", 1)
    # Suppress callback invocations in this case to count just the row checks.
    monkeypatch.setattr(archive_module, "_KOREAN_INFIX_PROGRESS_INTERVAL", 100_000)
    ticks = iter([10.0, *([10.999] * expired_after), *([11.0] if expired_after < 3 else [])])
    monkeypatch.setattr(archive_module.time, "monotonic", lambda: next(ticks))

    with archive._connect() as connection:
        rows, details = archive._korean_infix_rows(connection, [TERM], [f'"{TERM}"'], 10, ())

    assert next(ticks, None) is None
    assert details["status"] == "bounded"
    assert details["vocabulary_terms_examined"] == expired_after
    assert details["examined_through"] == examined_through
    assert details["expanded_term_count"] == expired_after
    assert details["stopped_by"] == (["deadline"] if expired_after < 3 else [])
    assert len(rows) == (3 if expired_after == 3 else 0)


def test_total_saturation_keeps_distinct_terms_in_query_order(tmp_path, monkeypatch):
    other = "공리주의"
    archive = _archive(tmp_path, {
        "first": FIRST + other,
        "second": SECOND + other,
        "third": THIRD + other,
    })
    monkeypatch.setattr(archive_module.time, "monotonic", lambda: 10.0)
    monkeypatch.setattr(archive_module, "_KOREAN_INFIX_PER_TERM_LIMIT", 1)
    monkeypatch.setattr(archive_module, "_KOREAN_INFIX_EXPANSION_LIMIT", 2)

    with archive._connect() as connection:
        # Both terms match both tokens. A duplicate query term cannot spend the
        # total expansion budget early or reorder the alternatives.
        rows, details = archive._korean_infix_rows(
            connection, [TERM, TERM, other], [f'"{TERM}"', f'"{TERM}"', f'"{other}"'], 10, (),
        )

    assert [row["url"] for row in rows] == ["https://example.test/first"]
    assert details["status"] == "bounded"
    assert details["stopped_by"] == ["total_expansions"]
    assert details["expanded_term_count"] == 2
    assert details["vocabulary_terms_examined"] == 1
    assert details["examined_through"] == FIRST + other
