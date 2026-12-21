"""One malformed cached document cannot corrupt another document's citations."""

import json

import pytest

from test_research_archive_metadata import FIRST, SECOND, SPEC, assert_good_link, snapshot
from test_research_intent import make as make


def _change_profile(service, key, value):
    with service.archive._connect() as db:
        payload, = db.execute("SELECT payload FROM archive_pages WHERE url=?", (FIRST,)).fetchone()
        page = json.loads(payload)
        target = page
        for field in key.split(".")[:-1]:
            target = target[field]
        field = key.split(".")[-1]
        if value is ...:
            del target[field]
        else:
            target[field] = value
        db.execute("UPDATE archive_pages SET payload=? WHERE url=?", (json.dumps(page), FIRST))


@pytest.mark.parametrize("key,value", [
    ("title", 17),
    ("warnings", 17),
    ("content_kind", []),
    ("original.stored", "false"),
    ("devdocs", []),
    ("devdocs.content_sha256", ...),
    ("devdocs.raw_sha256", []),
    ("devdocs.retrieved_at", ...),
    ("devdocs.anchors", 17),
    ("devdocs.anchors", {"사회 운동": 17}),
    ("devdocs.anchors", {"사회 운동": "\ud800"}),
    ("devdocs.version_label", 17),
    ("devdocs.version_label", {"kind": "\ud800"}),
    ("devdocs.url", SECOND),
    ("devdocs.text", "다른 본문"),
    ("devdocs.char_range", [0, 1]),
    ("devdocs.intent_alignment", 17),
])
async def test_only_the_damaged_profile_is_quarantined(make, key, value):
    body = "# 방문객 통계\n\n2024년 성인 방문객 수가 65명입니다."
    service = make([("one", "통계", body), ("two", "통계", body + " 별도 보고서입니다.")])
    query = "2024년 성인 방문객 수가 65명이라는 근거만"
    await service.research_web(query, urls=[FIRST, SECOND], ttl_hours=0)
    _change_profile(service, key, value)
    before = snapshot(service.archive)
    result = await service.research_web(query, urls=[FIRST, SECOND], ttl_hours=2)
    assert result["status"] == "partial"
    failed, = result["failed_urls"]
    assert failed["url"] == FIRST and failed["stage"] == "read"
    assert failed["status"] != "network_error"
    assert [p["url"] for p in result["pages"]] == [SECOND]
    assert result["pages"][0]["cached"]
    assert all(r["url"] == SECOND for r in result["sections"] + result["unverified_excerpts"])
    json.dumps(result, ensure_ascii=False, allow_nan=False).encode()
    assert_good_link(service, result)
    assert len(service.fetcher.calls) == 2 and snapshot(service.archive) == before


async def test_invalid_original_digest_cannot_break_the_legacy_adapter(make):
    service = make(SPEC)
    await service.research_web("사회 운동", urls=[FIRST, SECOND], ttl_hours=0)
    _change_profile(service, "devdocs", ...)
    _change_profile(service, "original.sha256", [])
    before = snapshot(service.archive)
    result = await service.research_web("사회 운동", urls=[FIRST, SECOND], ttl_hours=2)
    assert [row["url"] for row in result["failed_urls"]] == [FIRST]
    assert_good_link(service, result)
    assert snapshot(service.archive) == before and len(service.fetcher.calls) == 2


@pytest.mark.parametrize("key,value", [
    ("devdocs", ...), ("devdocs", None), ("devdocs", {}), ("devdocs.raw_sha256", ...),
])
async def test_unprofiled_legacy_capture_and_optional_raw_hash_still_reopen(make, key, value):
    service = make(SPEC)
    await service.research_web("사회 운동", urls=[FIRST, SECOND], ttl_hours=0)
    _change_profile(service, key, value)
    before = snapshot(service.archive)
    result = await service.research_web("사회 운동", urls=[FIRST, SECOND], ttl_hours=2)
    assert not result["failed_urls"] and len(result["pages"]) == 2
    assert result["pages"][0].get("legacy_cache", False) == (key == "devdocs")
    assert all(p["cached"] and p["archive_saved"] for p in result["pages"])
    assert_good_link(service, result)
    first = next(s for s in result["sections"] if s["url"] == FIRST)
    assert service.read_archive(**first["read_archive_hint"])["markdown"].startswith(first["text"])
    assert snapshot(service.archive) == before and len(service.fetcher.calls) == 2
