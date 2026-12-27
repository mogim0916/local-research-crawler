from datetime import datetime, timezone

import pytest

from local_crawler.watch_schedule import parse_schedule


def epoch(text):
    return datetime.fromisoformat(text).replace(tzinfo=timezone.utc).timestamp()


@pytest.mark.parametrize(("text", "cron"), [
    ("every 30 minutes", "*/30 * * * *"),
    ("hourly", "0 * * * *"),
    ("daily at 9:00", "0 9 * * *"),
    ("매일 9시", "0 9 * * *"),
    ("30분마다", "*/30 * * * *"),
    ("평일 오전 8시 30분", "30 8 * * 1-5"),
    ("매주 월요일 9시", "0 9 * * 1"),
    ("매주 일요일 오후 12시", "0 12 * * 0"),
    ("매일 오전 12시", "0 0 * * *"),
])
def test_phrase(text, cron):
    assert parse_schedule(text).cron == cron
    assert parse_schedule({"text": text, "timezone": "Asia/Seoul"}) == parse_schedule(cron, "Asia/Seoul")


@pytest.mark.parametrize("bad", [
    "every 7 minutes", "tomorrow noon", "매일 24시", "평일 29시", "* * * * *", "0,4 * * * *",
    "59,1 * * * *", "0 0 30 feb *", "5 1 * * fri-mon", "5 1 * * 8", "0-59/0 * * * *", "* " * 2000,
    {"cron": "hourly"}, {"text": "daily at 9:00", "timezone": "../Asia/Seoul"},
    {"text": "hourly", "cron": "0 * * * *"}, {"text": "hourly", "timezone": "Not/APlace"},
])
def test_reject(bad):
    with pytest.raises(ValueError):
        parse_schedule(bad)


@pytest.mark.parametrize(("cron", "zone", "start", "next_time"), [
    ("0 0 29 feb *", "UTC", "2096-02-29", "2104-02-29"),
    ("0,15-45/15 8-9 15 JAN,MAR MON-FRI", "UTC", "2026-03-14", "2026-03-15T08:00"),
    ("0 0 * * 7", "UTC", "2026-03-14", "2026-03-15"),
    ("평일 오전 8시 30분", "Asia/Seoul", "2026-03-14", "2026-03-15T23:30"),
    ("30 2 * * *", "America/New_York", "2026-03-08T05:00", "2026-03-08T07:00"),
    ("30 2 * * *", "America/New_York", "2026-03-08T07:00", "2026-03-09T06:30"),
    ("30 1 * * *", "America/New_York", "2026-11-01T04:00", "2026-11-01T05:30"),
    ("30 1 * * *", "America/New_York", "2026-11-01T05:30", "2026-11-02T06:30"),
    ("10 2 * * *", "Australia/Lord_Howe", "2026-10-03T14:30", "2026-10-03T15:30"),
])
def test_next_after(cron, zone, start, next_time):
    assert parse_schedule(cron, zone).next_after(epoch(start)) == epoch(next_time)


def test_pc_without_a_zone_uses_utc(monkeypatch):
    monkeypatch.setattr("tzlocal.get_localzone_name", lambda: None)
    assert parse_schedule("매일 9시").timezone == "UTC"
    with pytest.raises(ValueError):
        parse_schedule({"text": "매일 9시", "timezone": None})
