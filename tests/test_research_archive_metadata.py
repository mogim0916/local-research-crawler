"""A research link must reopen its own Markdown even during archive replacement."""
from contextlib import contextmanager
import json

import pytest

from local_crawler import service as service_module, universal_research as research
from local_crawler.corpus_review_overlay import REVIEWED_EXTRACTION_HOLD
from test_research_intent import SOCIAL, make as make, url


FIRST, SECOND = url("one"), url("two")
SPEC = [("one", "사회 운동", SOCIAL), ("two", "사회 운동", SOCIAL + " 다른 사례입니다.")]
BAD_METADATA = {
    "claims": {"publication_status_claims": 123},
    "relations": {"publication_update_relations": 123},
    "dates": {"publication_dates": 123},
    "reasons": {"quality": {"body_usable_reasons": 123}},
    "findings": {"quality": {"reviewed_extraction_findings": 123}},
    "title": {"title": "\ud800"},
    "warnings": {"warnings": ["\ud800"]},
    "encoding": {"encoding": {"name": "\udfff"}},
}
CACHE_ONLY = {
    "long_title": {"title": "x" * 6000 + "\ud800"},
    "long_warning": {"warnings": ["x" * 1200 + "\ud800"]},
    "nested_quality": {"quality": {"notes": ["\ud800"]}},
    "non_finite": {"quality": {"notes": [float("nan")]}},
    "no_quality_map": {"quality": None},
}


def snapshot(archive):
    with archive._connect() as db:
        return [tuple(row) for row in db.execute(
            "SELECT url, CAST(payload AS BLOB), CAST(fetched_at AS BLOB) FROM archive_pages ORDER BY url")]


def damage(archive, fault):
    with archive._connect() as db:
        if fault in {"timestamp", "expired"}:
            stamp = "invalid" if fault == "timestamp" else -10**13
            db.execute("UPDATE archive_pages SET fetched_at=? WHERE url=?", (stamp, FIRST))
        elif fault == "binary_payload":
            db.execute("UPDATE archive_pages SET payload=CAST(x'FF' AS TEXT) WHERE url=?", (FIRST,))
        elif fault == "binary_stamp":
            db.execute("UPDATE archive_pages SET fetched_at=CAST(x'FF' AS TEXT) WHERE url=?", (FIRST,))
        else:
            payload, = db.execute("SELECT payload FROM archive_pages WHERE url=?", (FIRST,)).fetchone()
            page = json.loads(payload)
            page.update((BAD_METADATA | CACHE_ONLY)[fault])
            db.execute("UPDATE archive_pages SET payload=? WHERE url=?", (json.dumps(page), FIRST))


def assert_good_link(service, result):
    assert "read_archive" in result["intent_diagnostics"]["caller_handoff"]["suggested_next_tools"]
    rows = [row for row in result["pages"] + result["sections"] if row["url"] == SECOND]
    assert len(rows) >= 2
    for row in rows:
        assert row["archive_saved"] and "archive_issue" not in row
        view = service.read_archive(**row["read_archive_hint"])
        assert view["url"] == SECOND and view["content_sha256"] == row["content_sha256"]
        if "text" in row:
            assert view["offset"] == row["char_range"][0]
            assert view["markdown"].startswith(row["text"])


@pytest.mark.parametrize("fault", [*BAD_METADATA, "timestamp", "expired", "binary_payload", "binary_stamp"])
async def test_unreadable_row_with_same_body_withdraws_only_its_own_links(make, monkeypatch, fault):
    service = make(SPEC)
    bounded = research._bounded
    stored = []

    def corrupt_after_selection(result):
        output = bounded(result)
        damage(service.archive, fault)
        stored.extend(snapshot(service.archive))
        with pytest.raises(ValueError):
            service.read_archive(**output["pages"][0]["read_archive_hint"])
        return output

    monkeypatch.setattr(research, "_bounded", corrupt_after_selection)
    result = await service.research_web("사회 운동", urls=[FIRST, SECOND], ttl_hours=0)
    assert result["status"] == "partial" and "archive_link_unavailable" in result["warnings"]
    page = result["pages"][0]
    assert page["archive_issue"] == "archive_link_unavailable"
    assert page["archive_link_reason"] == ("expired" if fault == "expired" else "corrupt")
    assert page["archive_write_acknowledged"] and page["raw_original_stored"]
    assert any(s["url"] == FIRST and s["text"] in SOCIAL for s in result["sections"])
    for row in result["pages"] + result["sections"] + result["unverified_excerpts"]:
        if row["url"] == FIRST:
            assert not row["archive_saved"] and "read_archive_hint" not in row and not row.get("continue")
    assert_good_link(service, result)
    assert snapshot(service.archive) == stored


@pytest.mark.parametrize("fault", [*BAD_METADATA, *CACHE_ONLY, "timestamp", "binary_payload", "binary_stamp"])
async def test_preexisting_cache_damage_cannot_abort_an_independent_read(make, fault):
    service = make(SPEC)
    await service.research_web("사회 운동", urls=[FIRST, SECOND], ttl_hours=0)
    damage(service.archive, fault)
    stored = snapshot(service.archive)
    result = await service.research_web("사회 운동", urls=[FIRST, SECOND], ttl_hours=1)
    assert result["status"] == "partial" and result["pages"][0]["cached"]
    assert [f["url"] for f in result["failed_urls"]] == [FIRST]
    assert all(f["status"] != "network_error" for f in result["failed_urls"])
    assert all(row["url"] == SECOND for row in result["pages"] + result["sections"])
    assert_good_link(service, result)
    assert len(service.fetcher.calls) == 2 and snapshot(service.archive) == stored


@pytest.mark.parametrize("change", [
    {"max_chars": 1}, {"max_chars": 40_001}, {"offset": False},
    {"url": SECOND}, {"field": "title"}, {"expected_content_sha256": "a" * 64},
])
async def test_broken_passage_hint_is_not_a_changed_extraction(make, monkeypatch, change):
    service = make(SPEC)
    bounded = research._bounded

    def alter_hint(result):
        output = bounded(result)
        first = next(s for s in output["sections"] if s["url"] == FIRST)
        first["read_archive_hint"].update(change)
        return output

    monkeypatch.setattr(research, "_bounded", alter_hint)
    result = await service.research_web("사회 운동", urls=[FIRST, SECOND], ttl_hours=0)
    assert result["pages"][0]["archive_link_reason"] == "invalid_hint"
    assert all("read_archive_hint" not in r for r in result["pages"] + result["sections"] if r["url"] == FIRST)
    assert service.read_archive(FIRST)["markdown"] == SOCIAL
    assert_good_link(service, result)


async def test_recheck_reads_once_per_url_and_retains_holds_without_originals(make, monkeypatch):
    service = make(SPEC)
    monkeypatch.setattr(service.originals, "enabled", False)
    seed = await service.research_web("사회 운동", urls=[FIRST, SECOND], ttl_hours=0)
    first = service.archive.get_stored(FIRST, 3600)
    first["publication_status_claims"] = [{"is_retracted": True}]
    first["quality"] = {"body_usable_reasons": [REVIEWED_EXTRACTION_HOLD]}
    service.archive.save(first)
    connect, project = service.archive._connect, service_module.project_archive_response
    bounded = research._bounded
    queries, projected = [], []

    @contextmanager
    def observed_connection():
        with connect() as db:
            db.set_trace_callback(queries.append)
            yield db

    def observe_projection(page, *args, **kwargs):
        projected.append(page["url"])
        return project(page, *args, **kwargs)

    def observe_final_check(result):
        output = bounded(result)
        monkeypatch.setattr(service.archive, "_connect", observed_connection)
        monkeypatch.setattr(service_module, "project_archive_response", observe_projection)
        return output

    monkeypatch.setattr(research, "_bounded", observe_final_check)
    result = await service.research_web("사회 운동", urls=[FIRST, SECOND], ttl_hours=1)
    assert len([q for q in queries if "FROM archive_pages" in q]) == 1
    assert sorted(projected) == [FIRST, SECOND]
    assert all(p["archive_saved"] and not p["raw_original_stored"] for p in result["pages"])
    assert all(row["url"] != FIRST for row in result["sections"] + result["unverified_excerpts"])
    held = service.read_archive(**seed["pages"][0]["read_archive_hint"])
    assert held["quote_eligible"] is False and held["quote_omission_reason"] == REVIEWED_EXTRACTION_HOLD
    assert held["publication_signals"]["retraction_claim_present"]
    assert_good_link(service, result)
