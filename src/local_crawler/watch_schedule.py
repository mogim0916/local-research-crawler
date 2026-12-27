"""Five-field wall-clock schedules. Only the first occurrence of a folded minute runs."""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import tzlocal

_EXAMPLE = "일정을 이해할 수 없습니다. 예를 들어 ‘매일 9시’ 또는 ‘*/30 * * * *’처럼 입력해 주세요."
_MONTHS = "jan feb mar apr may jun jul aug sep oct nov dec".split()
_DAYS = "sun mon tue wed thu fri sat".split()


def _natural(text: str) -> str:
    if text in ("hourly", "매시간"):
        return "0 * * * *"
    if m := re.fullmatch(r"every (\d{1,2}) minutes?|(\d{1,2}) *분 *마다", text):
        n = int(m[1] or m[2])
        if n and 60 % n == 0:
            return f"*/{n} * * * *" if n < 60 else "0 * * * *"
    if m := re.fullmatch(r"daily at (\d\d?):(\d\d)", text):
        return f"{int(m[2])} {int(m[1])} * * *"
    if m := re.fullmatch(r"(매일|평일|매주 *([일월화수목금토])요일) *(오전|오후)? *(\d\d?) *시(?: *(\d\d?) *분)?", text):
        period, weekday, am_pm, h, minute = m.groups()
        day = str("일월화수목금토".index(weekday)) if weekday else ("1-5" if period == "평일" else "*")
        hour = int(h)
        if am_pm:
            if not 1 <= hour <= 12:
                raise ValueError(_EXAMPLE)
            hour = hour % 12 + (12 if am_pm == "오후" else 0)
        return f"{int(minute or 0)} {hour} * * {day}"
    raise ValueError(_EXAMPLE)


def _field(text: str, lo: int, hi: int, names=()) -> set[int]:
    def number(word: str) -> int:
        if word in names:
            return names.index(word) + lo
        if re.fullmatch(r"[0-9]{1,2}", word) and lo <= int(word) <= hi:
            return int(word)
        raise ValueError(_EXAMPLE)

    values = set()
    for part in text.split(","):
        span, slash, step = part.partition("/")
        if slash and (not re.fullmatch(r"[0-9]{1,2}", step) or not 1 <= int(step) <= hi - lo + 1):
            raise ValueError(_EXAMPLE)
        start, dash, end = span.partition("-")
        if span == "*":
            first, last = lo, hi
        else:
            first = number(start)
            last = number(end) if dash else (hi if slash else first)
            if first > last:
                raise ValueError(_EXAMPLE)
        values.update(range(first, last + 1, int(step or 1)))
    return values


def _instant(day: date, minute: int, zone: ZoneInfo) -> float:
    # fold=0 gives the first instant in a fold. In a gap it round-trips to a later
    # wall time, so find the transition itself (including gaps of half a day or more).
    local = datetime(day.year, day.month, day.day, minute // 60, minute % 60)
    stamp = local.replace(tzinfo=zone).timestamp()
    if datetime.fromtimestamp(stamp, zone).replace(tzinfo=None) == local:
        return stamp
    left, right = local.replace(tzinfo=zone, fold=1).timestamp(), stamp
    while right - left > 1:
        mid = (left + right) // 2
        if datetime.fromtimestamp(mid, zone).replace(tzinfo=None) < local:
            left = mid
        else:
            right = mid
    return right


@dataclass(frozen=True)
class Schedule:
    cron: str
    timezone: str
    _times: tuple[int, ...]
    _days: frozenset[int]
    _months: frozenset[int]
    _weekdays: frozenset[int]
    _either: bool

    def _matches(self, day: date) -> bool:
        dom = day.day in self._days
        dow = day.isoweekday() % 7 in self._weekdays
        return day.month in self._months and ((dom or dow) if self._either else (dom and dow))

    def next_after(self, timestamp: float) -> float:
        """Return the next epoch second, strictly after timestamp, with no catch-up loop."""
        zone = ZoneInfo(self.timezone)
        day = datetime.fromtimestamp(timestamp, zone).date()
        # A leap day can be eight years away at a non-leap century.
        for _ in range(8 * 366 + 1):
            if self._matches(day):
                previous = None
                for minute in self._times:
                    when = _instant(day, minute, zone)
                    if previous is not None and when - previous < 300:
                        continue
                    if when > timestamp:
                        return when
                    previous = when
            day += timedelta(days=1)
        raise ValueError(_EXAMPLE)


def _local_zone() -> str:
    try:
        name = tzlocal.get_localzone_name()
        if name:
            return ZoneInfo(name).key
    except (KeyError, ValueError, OSError, RuntimeError):
        pass
    return "UTC"


def parse_schedule(raw: object, timezone: str | None = None) -> Schedule:
    """Accept a MonitorSchedule object (wire keys), a cron string or a supported phrase."""
    kind = ""
    if timezone is None and not (isinstance(raw, Mapping) and "timezone" in raw):
        timezone = _local_zone()
    if isinstance(raw, Mapping):
        keys = [k for k in ("cron", "text") if raw.get(k) is not None]
        if len(keys) != 1 or raw.keys() - {"cron", "text", "timezone"}:
            raise ValueError(_EXAMPLE)
        kind = keys[0]
        timezone = raw.get("timezone", timezone)
        raw = raw[kind]
    if not isinstance(raw, str) or not 1 <= len(raw) <= 256:
        raise ValueError(_EXAMPLE)
    try:
        if not isinstance(timezone, str) or not re.fullmatch(r"[\w+./-]{1,96}", timezone, re.ASCII):
            raise ValueError
        ZoneInfo(timezone)
    except (KeyError, ValueError, OSError):
        raise ValueError("시간대를 확인해 주세요. 예를 들어 Asia/Seoul 또는 UTC를 사용할 수 있습니다.") from None
    text = " ".join(raw.lower().split())
    if kind == "text" or (not kind and not re.match(r"[\d*][\d*/,-]* ", text)):
        text = _natural(text)
    parts = text.split()
    if len(parts) != 5:
        raise ValueError(_EXAMPLE)
    minute, hour, dom, month, dow = parts
    minutes = _field(minute, 0, 59)
    times = tuple(sorted(60 * h + m for h in _field(hour, 0, 23) for m in minutes))
    days = _field(dom, 1, 31)
    months = _field(month, 1, 12, _MONTHS)
    weekdays = {d % 7 for d in _field(dow, 0, 7, _DAYS)}
    either = not (dom.startswith("*") or dow.startswith("*"))
    schedule = Schedule(text, timezone, times, frozenset(days), frozenset(months), frozenset(weekdays), either)
    too_close = any(b - a < 5 for a, b in zip(times, times[1:]))
    if times[0] + 1440 - times[-1] < 5:
        # A tight midnight wrap only matters for schedules admitting consecutive dates.
        start = date(2000, 1, 1)
        possible = [schedule._matches(start + timedelta(days=i)) for i in range(366 * 8)]
        too_close |= any(a and b for a, b in zip(possible, possible[1:]))
    if too_close:
        raise ValueError("확인 간격은 최소 5분입니다. 예를 들어 ‘*/5 * * * *’처럼 입력해 주세요.")
    if not either and not any(d <= (31, 29, 31, 30, 31, 30, 31, 31, 30, 31, 30, 31)[m - 1]
                              for m in months for d in days):
        raise ValueError(_EXAMPLE)
    return schedule
