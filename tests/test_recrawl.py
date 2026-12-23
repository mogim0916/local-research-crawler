from datetime import datetime, timezone

import pytest

from local_crawler.crawl_contract import PageRead, ReadProblem, Validators
from local_crawler.recrawl import classify_change, conditional_headers, parse_date, plan_revisit


def at(*parts):
    return datetime(*parts, tzinfo=timezone.utc).timestamp()


NOW = at(2026, 6, 15, 12)
DAY = 86400.0
URL = "https://example.com/문서"
OLD = "2026-05-01T00:00:00Z"
HTTP_OLD = "Fri, 01 May 2026 00:00:00 GMT"


def saved(age=3600.0, **values):
    return Validators(fetched_at=NOW - age, **values)


def plan(validators, listed=None, **options):
    return plan_revisit(URL, validators, now=NOW, listed_lastmod=listed, **options)


E = {"etag": '"a"'}
PLANS = [
    ("never seen", None, None, {}, "full"),
    ("no fetch time", Validators(etag='"a"'), None, {}, "full"),
    ("nan fetch time", Validators(etag='"a"', fetched_at=float("nan")), None, {}, "full"),
    ("no validators", saved(), None, {}, "full"),
    ("etag", saved(**E), None, {}, "conditional"),
    ("weak etag", saved(etag='W/"a"'), None, {}, "conditional"),
    ("last-modified", saved(last_modified=HTTP_OLD), None, {}, "conditional"),
    ("hash only", saved(content_sha256="ab"), None, {}, "full"),
    ("young enough", saved(10, **E), None, {"min_age_seconds": 60}, "skip"),
    ("young without validators", saved(10), None, {"min_age_seconds": 60}, "skip"),
    ("exactly min age", saved(60, **E), None, {"min_age_seconds": 60}, "conditional"),
    ("too old to trust", saved(31 * DAY, **E), None, {}, "full"),
    ("custom trust", saved(2 * DAY, **E), None, {"max_trust_seconds": DAY}, "full"),
    ("nan trust", saved(**E), None, {"max_trust_seconds": float("nan")}, "full"),
    ("nan min age", saved(**E), None, {"min_age_seconds": float("nan")}, "conditional"),
    ("copy from far future", saved(-DAY, **E), None, {"min_age_seconds": 9e9}, "conditional"),
    ("small skew", saved(-100, **E), None, {"min_age_seconds": 60}, "skip"),
    ("recent and unchanged", saved(sitemap_lastmod=OLD), OLD, {}, "skip"),
    ("same instant other zone", saved(sitemap_lastmod=OLD), "2026-05-01T09:00:00+09:00", {}, "skip"),
    ("unchanged, old, no record", saved(2 * DAY, sitemap_lastmod=OLD, **E), OLD, {}, "conditional"),
    ("unchanged, old, record", saved(2 * DAY, sitemap_lastmod=OLD, last_modified=HTTP_OLD), OLD, {}, "skip"),
    ("record but disagreeing", saved(2 * DAY, sitemap_lastmod=OLD, last_modified="Sun, 03 May 2026 00:00:00 GMT"),
     OLD, {}, "conditional"),
    ("record but beyond trust", saved(40 * DAY, sitemap_lastmod=OLD, last_modified=HTTP_OLD), OLD, {}, "full"),
    ("first sight of lastmod", saved(**E), OLD, {}, "conditional"),
    ("lastmod newer than copy", saved(**E), "2026-06-15T11:30:00Z", {"min_age_seconds": 9e9}, "conditional"),
    ("lastmod changed", saved(sitemap_lastmod=OLD, **E), "2026-06-01", {"min_age_seconds": 9e9}, "conditional"),
    ("lastmod went back", saved(sitemap_lastmod=OLD, **E), "2026-04-01", {}, "conditional"),
    ("changed, no validators", saved(sitemap_lastmod=OLD), "2026-06-01", {}, "full"),
    ("date only on read day", saved(sitemap_lastmod="2026-06-15", **E), "2026-06-15", {}, "conditional"),
    ("date only day before may be zone", saved(sitemap_lastmod="2026-06-14", **E), "2026-06-14", {}, "conditional"),
    ("date only long before", saved(sitemap_lastmod="2026-05-01"), "2026-05-01", {}, "skip"),
    ("year only current", saved(sitemap_lastmod="2026", **E), "2026", {}, "conditional"),
    ("naive time near copy", saved(sitemap_lastmod="2026-06-15T01:00", **E), "2026-06-15T01:00", {}, "conditional"),
    ("future lastmod same", saved(sitemap_lastmod="2030-01-01", **E), "2030-01-01", {}, "conditional"),
    ("future lastmod first sight", saved(10, **E), "2030-01-01", {"min_age_seconds": 60}, "skip"),
    ("garbage lastmod", saved(sitemap_lastmod=OLD, **E), "yesterday", {}, "conditional"),
    ("empty lastmod", saved(sitemap_lastmod=OLD, **E), "", {}, "conditional"),
    ("korean lastmod", saved(sitemap_lastmod=OLD, **E), "2026년 5월 1일", {}, "conditional"),
    ("impossible date", saved(sitemap_lastmod=OLD, **E), "2026-02-30", {}, "conditional"),
    ("huge lastmod", saved(sitemap_lastmod=OLD, **E), "2" * 100_000, {}, "conditional"),
    ("epoch placeholder", saved(sitemap_lastmod="1970-01-01"), "1970-01-01", {}, "full"),
]


@pytest.mark.parametrize("validators,listed,options,expected", [p[1:] for p in PLANS], ids=[p[0] for p in PLANS])
def test_plan(validators, listed, options, expected):
    assert plan(validators, listed, **options) == expected


def test_non_finite_now_reads_in_full():
    assert plan_revisit(URL, saved(**E), now=float("inf")) == "full"


@pytest.mark.parametrize("text", [
    "2026-05-01", "2026-05", "2026", "2026-05-01T10:20Z", "2026-05-01T10:20:30.123456789+09:00",
    "2026-05-01 10:20:30+0900", "2026-05-01T10:20:30-05", "2026-05-01t10:20:30z", " 2026-05-01 ",
    HTTP_OLD, "Friday, 01-May-26 00:00:00 GMT", "Fri May  1 00:00:00 2026", "Fri, 01 May 2026 09:00:00 +0900",
])
def test_dates_read(text):
    span = parse_date(text)
    assert span and span.start <= at(2026, 5, 2) and span.end >= at(2026, 1, 1)


@pytest.mark.parametrize("text", [
    None, "", "   ", "soon", "2026-13-01", "2026-05-01T25:00Z", "9999-12-31", "0001-01-01",
    "2026-05-01\r\nX: y", "２０２６-05-01", "20260501T1000", 5, "Fri, 99 May 2026 00:00:00 GMT",
])
def test_dates_refused(text):
    assert parse_date(text) is None


def test_zone_and_precision():
    assert parse_date("2026-05-01T09:00:00+09:00") == parse_date(HTTP_OLD)
    assert parse_date("2026-05-01").end - parse_date("2026-05-01").start == DAY + 28 * 3600
    assert parse_date("2026-05-01T00:00:00").start == at(2026, 5, 1) - 14 * 3600


def test_headers_prefer_etag():
    assert conditional_headers(saved(etag=' W/"v1" ', last_modified=HTTP_OLD)) == {"If-None-Match": 'W/"v1"'}
    assert conditional_headers(saved(last_modified=HTTP_OLD)) == {"If-Modified-Since": HTTP_OLD}
    assert conditional_headers(None) == {}


@pytest.mark.parametrize("etag", [
    '"a"\r\nHost: evil', '"a\n"', 'abc', '"a b"', '"한글"', '"a\x00"', '"a","b"', '"' + "x" * 2000 + '"', "", 'w/"a"',
])
def test_bad_etag_is_not_sent(etag):
    assert conditional_headers(saved(etag=etag)) == {}
    assert conditional_headers(saved(etag=etag, last_modified=HTTP_OLD)) == {"If-Modified-Since": HTTP_OLD}


@pytest.mark.parametrize("value", [
    HTTP_OLD + "\r\nX: 1", "2026-05-01", "junk", "Fri, 01 May 2099 00:00:00 GMT", "금, 01 May 2026 00:00:00 GMT",
])
def test_bad_or_future_last_modified_is_not_sent(value):
    assert conditional_headers(saved(last_modified=value)) == {}


def page(**values):
    return PageRead(url=URL, final_url=URL, **{"status_code": 200, **values})


def test_classify():
    before = Validators(content_sha256="AB")
    assert classify_change(None, page(content_sha256="ab")) == "new"
    assert classify_change(before, page(content_sha256="ab")) == "same"
    assert classify_change(before, page(validators=Validators(content_sha256="ab"))) == "same"
    assert classify_change(before, page(content_sha256="cd")) == "changed"
    assert classify_change(before, page(status_code=304, not_modified=True)) == "same"
    assert classify_change(Validators(), page()) == "changed"
    assert classify_change(page(content_sha256="ab"), Validators(content_sha256="ab")) == "same"
    assert classify_change(before, None) == "removed"
    for status in (404, 410):
        assert classify_change(before, ReadProblem("x", code="http_error", status_code=status)) == "removed"
        assert classify_change(before, page(status_code=status)) == "removed"


@pytest.mark.parametrize("status", [None, 403, 429, 500, 503])
def test_failures_are_not_changes(status):
    with pytest.raises(ValueError, match="판단할 수 없"):
        classify_change(Validators(), ReadProblem("x", code="timeout", status_code=status))
