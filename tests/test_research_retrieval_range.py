"""The acquisition interval must agree with per-page and reopened source clocks."""
from datetime import UTC, datetime

import pytest

from test_research_archive_metadata import FIRST, SECOND, snapshot
from test_research_cached_images_and_times import QUERY, ROOT, alter, assert_isolated, seed
from test_research_intent import make as make


@pytest.mark.parametrize("first,second", [
    ("2026-12-01T10:00:00+09:00", "2026-12-01T02:00:00+00:00"),
    ("2026-12-01T01:00:00Z", "2026-11-30T22:30:00-03:30"),
    ("2026-12-01T06:45:00.000001+05:45", "2026-12-01T01:00:00.000002Z"),
])
@pytest.mark.parametrize("reverse", [False, True])
async def test_earliest_and_latest_follow_instants_and_preserve_source_spellings(make, monkeypatch, first, second, reverse):
    service, _, _ = await seed(make, monkeypatch)
    stamps = {FIRST: first, SECOND: second}
    for url, stamp in stamps.items():
        def set_clock(page):
            page["fetched_at"] = stamp
            page["devdocs"]["retrieved_at"] = datetime.fromisoformat(stamp).astimezone(UTC).isoformat()
        alter(service, set_clock, url)
    before = snapshot(service.archive)
    urls = [SECOND, FIRST] if reverse else [FIRST, SECOND]
    for result in (await service.research_web(QUERY, urls=urls, ttl_hours=1),
                   await service.query_docs(QUERY, urls=urls, root_url=ROOT, ttl_hours=1)):
        assert result["as_of"] == {"earliest": first, "latest": second}
        assert {p["url"] for p in result["pages"]} == set(urls)
        assert result["sections"]
        for row in result["pages"] + result["sections"]:
            assert row["retrieved_at"] == stamps[row["url"]]
            if "read_archive_hint" in row:
                view = service.read_archive(**row["read_archive_hint"])
                assert view["fetched_at"] == row["retrieved_at"]
                assert view["content_sha256"] == row["content_sha256"]
    assert len(service.fetcher.calls) == 2 and snapshot(service.archive) == before


async def test_a_naive_unprofiled_timestamp_cannot_break_the_remaining_page(make, monkeypatch):
    service, first, _ = await seed(make, monkeypatch)
    alter(service, lambda p: (p.pop("devdocs"), p.update(fetched_at="2026-12-01T10:00:00")))
    await assert_isolated(service, first)
