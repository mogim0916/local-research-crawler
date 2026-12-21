"""Isolate unreadable cached images and conflicting acquisition clocks."""
from datetime import UTC, datetime, timedelta, timezone
from hashlib import sha256
import json

from pydantic_core import to_json
import pytest

from local_crawler import devdocs
from local_crawler.network import FetchResult
from pdf_factory import make_text_pdf
from scripts.generate_synthetic_epub import make_epub
from test_research_archive_metadata import FIRST, SECOND, assert_good_link, snapshot
from test_research_intent import make as make
from test_visual_source import source


ROOT = "https://intent.example.test/"
QUERY = "Image research"
TEXT = "# Image research\n\nImage research checks a source image in an authored public article."


def alter(service, update, url=FIRST):
    with service.archive._connect() as db:
        payload, = db.execute("SELECT payload FROM archive_pages WHERE url=?", (url,)).fetchone()
        page = json.loads(payload)
        update(page)
        db.execute("UPDATE archive_pages SET payload=? WHERE url=?", (json.dumps(page), url))


async def seed(make, monkeypatch, html=None):
    service = make([("one", QUERY, TEXT), ("two", QUERY, TEXT + " A second copy.")])
    if html is not None:
        service.fetcher.routes[FIRST] = FetchResult(FIRST, html, "text/html", 200, {})
    stamp = datetime.now(UTC).replace(microsecond=413224) - timedelta(minutes=15)
    with monkeypatch.context() as patch:
        patch.setattr(devdocs, "_now", lambda: stamp.isoformat())
        result = await service.research_web(QUERY, urls=[FIRST, SECOND], ttl_hours=0)
    first = result["pages"][0]
    assert first["archive_saved"] and first["retrieved_at"] == stamp.isoformat()
    assert_good_link(service, result)
    return service, first, stamp


async def assert_isolated(service, first):
    before = snapshot(service.archive)
    result = await service.research_web(QUERY, urls=[FIRST, SECOND], ttl_hours=1)
    assert result["status"] == "partial"
    failed, = result["failed_urls"]
    assert (failed["url"], failed["stage"], failed["status"]) == (FIRST, "read", "unsupported")
    assert all(row["url"] == SECOND for k in ("pages", "sections", "unverified_excerpts") for row in result[k])
    assert_good_link(service, result)
    assert "read_source_image_hint" not in str(result)
    assert len(json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()) <= 49152
    assert len(to_json(result)) <= 49152
    # A damaged automatic cache entry never changes the pinned Markdown or
    # grants permission to replace the acquisition with a fresh request.
    view = service.read_archive(**first["read_archive_hint"])
    assert view["content_sha256"] == first["content_sha256"]
    assert len(service.fetcher.calls) == 2 and snapshot(service.archive) == before


@pytest.mark.parametrize("html", [False, True])
@pytest.mark.parametrize("value", ["\ud800", "1", float("nan"), -1, True, False, 1.0, None, 2, 10**20])
async def test_invalid_image_total_is_local_to_one_cache_entry(make, monkeypatch, html, value):
    service, first, _ = await seed(make, monkeypatch, source() if html else None)
    if html:
        assert first["embedded_images"][0]["read_source_image_hint"]
    alter(service, lambda p: p.update(embedded_image_count=value))
    await assert_isolated(service, first)
    if html:
        args = first["embedded_images"][0]["read_source_image_hint"]["arguments"]
        assert (await service.read_source_image(**args)).metadata["visual_status"] == "visual_unavailable"


@pytest.mark.parametrize("change", [
    lambda p: p.update(embedded_images=None),
    lambda p: p.update(embedded_images=[None]),
    lambda p: p.update(embedded_images_omitted=True),
    lambda p: p.update(embedded_images_omitted=-1),
    lambda p: p.update(embedded_image_count=2, embedded_images_omitted=1),
    lambda p: p["quality"].update(embedded_image_count=True),
    lambda p: p.update(embedded_image_count=10**20, embedded_images_omitted=10**20 - 1),
    lambda p: p.update(embedded_image_count=0),
    lambda p: p.update(embedded_images=p["embedded_images"] * 2, embedded_image_count=2),
    lambda p: p["embedded_images"][0].update(media_type="\ud800"),
    lambda p: p["embedded_images"][0].update(declared_alt="\ud800"),
    lambda p: p["embedded_images"][0].update(size_bytes=True),
    lambda p: p["embedded_images"][0].update(source=[]),
    lambda p: p["embedded_images"][0]["source"].update(img_ordinal=float("nan")),
    lambda p: p["embedded_images"][0]["source"].pop("line"),
])
async def test_invalid_image_inventory_does_not_affect_sibling(make, monkeypatch, change):
    service, first, _ = await seed(make, monkeypatch, source())
    alter(service, change)
    await assert_isolated(service, first)


@pytest.mark.parametrize("html,count,retained", [
    (source(), 1, 1),
    (source(mime="image/svg+xml"), 1, 0),
    (source(container="{img}" * 102), 102, 100),
], ids=["one", "all_omitted", "over_inventory_limit"])
async def test_image_total_includes_unretained_sources(make, monkeypatch, html, count, retained):
    service, _, _ = await seed(make, monkeypatch, html)
    stored = service.archive.get_stored(FIRST, 3600)
    assert len(stored["embedded_images"]) == retained
    assert stored["embedded_image_count"] == count
    assert stored["embedded_images_omitted"] == count - retained
    before = snapshot(service.archive)
    result = await service.research_web(QUERY, urls=[FIRST, SECOND], ttl_hours=1)
    page = result["pages"][0]
    assert not result["failed_urls"] and page["cached"] and page["archive_saved"]
    assert page["embedded_image_count"] == count
    assert page["embedded_images_omitted"] + len(page["embedded_images"]) == count
    if retained:
        args = page["embedded_images"][0]["read_source_image_hint"]["arguments"]
        assert (await service.read_source_image(**args)).metadata["visual_status"] == "metadata_only"
    else:
        assert "read_source_image_hint" not in str(page)
    assert_good_link(service, result)
    assert len(service.fetcher.calls) == 2 and snapshot(service.archive) == before


async def test_late_image_damage_never_reaches_inventory_arithmetic(make, monkeypatch):
    service, _, _ = await seed(make, monkeypatch, source())
    prior = service.archive.get_for_docs
    stores = []

    def replace(url, ttl_seconds):
        page = prior(url, ttl_seconds)
        if url == FIRST:
            alter(service, lambda p: p.update(embedded_image_count="\ud800"))
            stores.append(snapshot(service.archive))
        return page

    monkeypatch.setattr(service.archive, "get_for_docs", replace)
    result = await service.research_web(QUERY, urls=[FIRST, SECOND], ttl_hours=1)
    page = result["pages"][0]
    assert page["visual_status"] == "visual_unavailable"
    assert page["visual_reason"] == "current_archive_manifest_unavailable"
    assert "read_source_image_hint" not in str(page)
    assert_good_link(service, result)
    assert snapshot(service.archive) == stores[0] and len(service.fetcher.calls) == 2


@pytest.mark.parametrize("difference", [timedelta(microseconds=1), timedelta(microseconds=-1),
                                        timedelta(minutes=10), timedelta(days=-1)])
async def test_different_profile_instant_is_not_a_fresh_citation(make, monkeypatch, difference):
    service, first, stamp = await seed(make, monkeypatch)
    alter(service, lambda p: p["devdocs"].update(retrieved_at=(stamp + difference).isoformat()))
    await assert_isolated(service, first)
    result = await service.query_docs(QUERY, root_url=ROOT, urls=[FIRST, SECOND])
    assert all(row["url"] == SECOND for row in result["sections"]) and result["sections"]
    assert len(service.fetcher.calls) == 2


@pytest.mark.parametrize("bad", ["invalid", None, "2026-12-01T12:20:59", "", False])
async def test_malformed_time_cannot_override_an_independent_url(make, monkeypatch, bad):
    service, first, _ = await seed(make, monkeypatch)
    alter(service, lambda p: p["devdocs"].update(retrieved_at=bad))
    await assert_isolated(service, first)


@pytest.mark.parametrize("mode", ["offset", "utc_z", "no_profile", "profile_only", "save_clock"])
async def test_valid_profile_variants_keep_the_recorded_instant(make, monkeypatch, mode):
    service, _, stamp = await seed(make, monkeypatch)
    if mode == "no_profile":
        alter(service, lambda p: p.pop("devdocs"))
    elif mode == "profile_only":
        alter(service, lambda p: p.pop("fetched_at"))
    elif mode == "save_clock":
        with service.archive._connect() as db:
            db.execute("UPDATE archive_pages SET fetched_at=fetched_at+2 WHERE url=?", (FIRST,))
    else:
        value = (stamp.astimezone(timezone(timedelta(hours=9))).isoformat() if mode == "offset"
                 else stamp.isoformat().replace("+00:00", "Z"))
        alter(service, lambda p: p["devdocs"].update(retrieved_at=value))
    before = snapshot(service.archive)
    result = await service.research_web(QUERY, urls=[FIRST, SECOND], ttl_hours=1)
    assert not result["failed_urls"]
    assert_good_link(service, result)
    for row in result["pages"] + result["sections"]:
        assert row["retrieved_at"] == stamp.isoformat()
        reopened = service.read_archive(**row["read_archive_hint"])
        assert reopened["content_sha256"] == row["content_sha256"]
        if mode != "profile_only" or row["url"] != FIRST:
            assert reopened["fetched_at"] == row["retrieved_at"]
    assert len(service.fetcher.calls) == 2 and snapshot(service.archive) == before


@pytest.mark.parametrize("pdf", [False, True], ids=["epub", "pdf"])
@pytest.mark.parametrize("keep", [False, True])
async def test_same_original_window_uses_current_acquisition_without_relabeling_the_old_profile(
    make, monkeypatch, pdf, keep,
):
    service = make([])
    monkeypatch.setattr(service.originals, "enabled", keep)
    raw = make_text_pdf(2) if pdf else make_epub(chapters=2)
    mime = "application/pdf" if pdf else "application/epub+zip"
    query = "Synthetic" if pdf else "Chapter"
    target = ROOT + "download"
    ext = "pdf" if pdf else "epub"
    headers = {"content-disposition": f'attachment; filename="guide.{ext}"', "etag": '"earlier"'}
    service.fetcher.routes[target] = FetchResult(target, raw, mime, 200, headers)
    old = (datetime.now(UTC) - timedelta(days=2)).isoformat()
    with monkeypatch.context() as patch:
        patch.setattr(devdocs, "_now", lambda: old)
        await service.query_docs(query, root_url=ROOT, urls=[target], ttl_hours=0)
    service.fetcher.routes[target] = FetchResult(target, raw, mime, 200, headers | {"etag": '"new"'})
    await service.parse_document(target, **({"pages": "2"} if pdf else {"chapters": "2"}))
    stored = service.archive.get_stored(target, 3600)
    assert stored["devdocs"]["retrieved_at"] == old != stored["fetched_at"]
    assert stored["devdocs"]["http_etag"] == '"earlier"'
    assert stored["raw_sha256"] == sha256(raw).hexdigest()
    before = snapshot(service.archive)
    result = await service.research_web(query, urls=[target], ttl_hours=1)
    page, = result["pages"]
    assert page["cached"] and page["archive_saved"] and page["raw_original_stored"] is keep
    assert page["legacy_cache"] and page["retrieved_at"] == stored["fetched_at"]
    assert page["raw_sha256"] == stored["raw_sha256"]
    assert "earlier" not in str(result) and "같은 원본" in str(page["warnings"])
    view = service.read_archive(**page["read_archive_hint"])
    assert view["fetched_at"] == page["retrieved_at"] and view["content_sha256"] == page["content_sha256"]
    if pdf:
        assert not result["sections"] and view["quote_eligible"] is False
    else:
        assert result["sections"]
        assert all(s["retrieved_at"] == view["fetched_at"] for s in result["sections"])
    assert len(service.fetcher.calls) == 2 and snapshot(service.archive) == before

    # A window alone does not authorize a timestamp conflict. The inherited
    # profile must identify the same bytes and extraction at the same URL.
    for field, bad in (("raw_sha256", "0" * 64), ("content_sha256", "f" * 64),
                       ("response_url", ROOT + "other")):
        alter(service, lambda p: p["devdocs"].update({field: bad}), target)
        corrupted = snapshot(service.archive)
        denied = await service.research_web(query, urls=[target], ttl_hours=1)
        assert not denied["pages"] and not denied["sections"] and denied["failed_urls"][0]["url"] == target
        assert len(service.fetcher.calls) == 2 and snapshot(service.archive) == corrupted
        alter(service, lambda p: p["devdocs"].update({field: stored["devdocs"][field]}), target)
