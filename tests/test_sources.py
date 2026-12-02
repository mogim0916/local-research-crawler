import pytest

from local_crawler.sources import list_sources


def test_source_catalog_preserves_verification_and_personalization_boundaries():
    result = list_sources()
    assert len(result["sources"]) == 20
    by_id = {source["id"]: source for source in result["sources"]}
    assert by_id["openlearn"]["status"] == "blocked_robots_403"
    assert "quality_not_asserted" in by_id["open_yale"]["status"]
    assert by_id["mit_ocw"]["personalization"]
    assert list_sources("CMU")["total"] >= 1


def test_source_query_bounds():
    with pytest.raises(ValueError):
        list_sources(limit=100)
    assert list_sources("does-not-exist-unique-test")["sources"] == []


def test_catalogue_pages_preserve_order_without_duplicates():
    first = list_sources(limit=7)
    second = list_sources(limit=7, offset=first["next_offset"])
    combined = first["sources"] + second["sources"]
    assert combined == list_sources(limit=14)["sources"]
    assert len({row["id"] for row in combined}) == 14
    assert list_sources(offset=10000)["sources"] == []
    with pytest.raises(ValueError):
        list_sources(offset=-1)
