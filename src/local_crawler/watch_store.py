"""A separate WAL database for monitors. Only finished checks can supply a baseline."""

from __future__ import annotations

import json
import sqlite3
import threading
import time
import uuid
import zlib
from contextlib import contextmanager
from dataclasses import asdict
from datetime import datetime, timezone
from itertools import islice
from pathlib import Path

from .page_changes import PageCopy
from .page_privacy import public_url, redact_links, redact_urls, webhook_url
from .watch_schedule import parse_schedule
from .webhooks import WebhookConfig, validate_webhook_config

MAX_PAGES = 200
MAX_BYTES = 8 * 1024 * 1024
EVENTS = ("monitor.page", "monitor.check.completed")
_SCHEMA = """
CREATE TABLE monitors (
    id TEXT PRIMARY KEY, config TEXT NOT NULL, status TEXT NOT NULL, due REAL, last REAL,
    summary TEXT, created REAL NOT NULL, updated REAL NOT NULL
);
CREATE TABLE checks (
    id TEXT PRIMARY KEY, monitor TEXT REFERENCES monitors(id), owner TEXT,
    status TEXT NOT NULL, trigger TEXT NOT NULL, scheduled REAL, started REAL NOT NULL, finished REAL,
    deadline REAL, summary TEXT NOT NULL, results TEXT, error TEXT, notification TEXT, renewed REAL
);
CREATE UNIQUE INDEX running ON checks(monitor) WHERE status='running';
CREATE INDEX history ON checks(monitor, started DESC);
CREATE TABLE pages (
    id TEXT PRIMARY KEY, job TEXT REFERENCES checks(id) ON DELETE CASCADE, monitor TEXT, target TEXT,
    url TEXT, record BLOB NOT NULL, copy BLOB, depth INTEGER, gone INTEGER
);
CREATE INDEX by_job ON pages(job);
CREATE INDEX by_page ON pages(monitor,target,url) WHERE copy IS NOT NULL;
CREATE TABLE scheduler (slot INTEGER PRIMARY KEY, owner TEXT, renewed REAL, deadline REAL);
"""


class WatchStoreError(RuntimeError):
    """Safe to show without SQLite paths or page data."""


class DetailTooLarge(ValueError):
    """The requested detail or one of its pages cannot be returned intact."""


def stamp(now):
    return datetime.fromtimestamp(now, timezone.utc).isoformat().replace("+00:00", "Z") if now is not None else None


def new_id():
    return uuid.uuid4().hex


def _json(value, limit=256 * 1024):
    try:
        text = json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        if len(text.encode()) <= limit:
            return text
    except (ValueError, RecursionError, TypeError):
        pass
    raise ValueError("저장할 데이터의 형식 또는 크기 한도를 확인해 주세요.")


def _bounded_list(rows, byte_limit):
    """The SDK uses offset paging. Silently truncating a page would make it skip rows."""
    result = []
    used = 2  # brackets
    if byte_limit >= used:
        for row in rows:
            used += len(_json(row, MAX_BYTES).encode()) + bool(result)
            if used > byte_limit:
                break
            result.append(row)
        else:
            return result
    raise DetailTooLarge("목록이 응답 크기 한도를 넘었습니다. 조회 개수를 줄여 주세요.")


def _pack(data):
    return zlib.compress(_json(data, MAX_BYTES).encode(), 3)


def _unpack(blob):
    try:
        decoder = zlib.decompressobj()
        raw = decoder.decompress(blob, MAX_BYTES + 1)
        if decoder.eof and not decoder.unused_data and len(raw) <= MAX_BYTES:
            return json.loads(raw)
    except (ValueError, RecursionError, zlib.error, TypeError):
        pass
    raise WatchStoreError("저장된 페이지를 읽을 수 없습니다.")


def _target_options(data, depth=0):
    if depth > 24:
        raise ValueError("대상 옵션이 너무 깊습니다.")
    if isinstance(data, list):
        for value in data:
            _target_options(value, depth + 1)
    if isinstance(data, dict):
        for key, value in data.items():
            if key.lower().replace("_", "") in {
                "headers", "cookie", "cookies", "authorization", "password", "signin", "storagestate", "accesstoken",
                "profile", "profileid", "sessionid", "actions", "allowwrites",
            }:
                raise ValueError("모니터에는 공개 페이지 읽기 옵션만 사용할 수 있습니다.")
            _target_options(value, depth + 1)


def _targets(items):
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_PAGES:
        raise ValueError(f"확인할 대상을 1~{MAX_PAGES}개 지정해 주세요.")
    total, ids = 0, set()
    for target in items:
        if isinstance(target, dict) and target.get("type") == "search":
            raise ValueError("검색 대상은 지원하지 않습니다. 공개 페이지나 경로를 지정해 주세요.")
        if not isinstance(target, dict) or target.get("type") not in ("scrape", "crawl"):
            raise ValueError("단일 페이지(scrape) 또는 경로(crawl)를 지정해 주세요.")
        _target_options(target)
        key = target.setdefault("id", new_id())
        if not isinstance(key, str) or not 1 <= len(key) <= 128 or key in ids:
            raise ValueError("대상 id는 서로 다른 문자열이어야 합니다.")
        ids.add(key)
        if any(not isinstance(target.get(k, {}), dict) for k in ("scrapeOptions", "crawlOptions")):
            raise ValueError("대상 옵션은 객체여야 합니다.")
        for key, value in target.get("crawlOptions", {}).items():
            if key in ("limit", "maxDiscoveryDepth", "maxDepth"):
                low, high = (1, MAX_PAGES) if key == "limit" else (0, 10)
                if type(value) is not int or not low <= value <= high:
                    raise ValueError(f"{key} 값은 {low}~{high} 사이의 정수여야 합니다.")
        if ("url" in target) == ("urls" in target) or ("urls" in target and target["type"] == "crawl"):
            raise ValueError("경로는 url 하나, 단일 페이지는 url 또는 urls를 지정해 주세요.")
        urls = target.get("urls", [target.get("url")])
        if not isinstance(urls, list) or not urls or not all(isinstance(u, str) for u in urls):
            raise ValueError("주소 목록을 확인해 주세요.")
        try:
            clean = [public_url(u) for u in urls]
        except ValueError:
            raise ValueError("공개 페이지 주소를 확인해 주세요.") from None
        if "urls" in target:
            target["urls"] = list(dict.fromkeys(clean))
        else:
            target["url"] = clean[0]
        total += len(clean)
    if total > MAX_PAGES:
        raise ValueError(f"대상 주소는 {MAX_PAGES}개까지 지정할 수 있습니다.")


def _config(raw, old):
    if not isinstance(raw, dict):
        raise ValueError("모니터 설정은 객체여야 합니다.")
    revision = old.pop("_hookRevision", None)
    data = json.loads(_json(old | raw))
    state = data.pop("status", "active")
    if state not in ("active", "paused"):
        raise ValueError("상태는 active 또는 paused여야 합니다.")
    if "email" in data or (isinstance(data.get("notification"), dict) and "email" in data["notification"]):
        raise ValueError("이메일 알림은 지원하지 않습니다. Windows 알림이나 웹훅을 사용해 주세요.")
    if data.keys() - {"name", "schedule", "targets", "webhook", "notification", "notice",
                      "retentionDays", "goal", "judgeEnabled"}:
        raise ValueError("지원하지 않는 모니터 설정입니다.")
    if not isinstance(data.get("name"), str) or not 1 <= len(data["name"].strip()) <= 200:
        raise ValueError("모니터 이름은 1~200자로 입력해 주세요.")
    schedule = parse_schedule(data.get("schedule"))
    data["schedule"] = {"cron": schedule.cron, "timezone": schedule.timezone}
    days = data.setdefault("retentionDays", 30)
    if type(days) is not int or not 1 <= days <= 365:
        raise ValueError("보관 기간은 1~365일로 지정해 주세요.")
    goal = data.get("goal")
    if goal is not None and (not isinstance(goal, str) or len(goal) > 2000):
        raise ValueError("목표는 2,000자 이내로 입력해 주세요.")
    notice = {} if data.get("notification") is None else data["notification"]
    if not isinstance(notice, dict) or notice.keys() - {"windows"}:
        raise ValueError("Windows 알림만 지원합니다.")
    if "notification" in raw and "notice" in raw:
        raise ValueError("Windows 알림은 한 가지 방법으로만 지정해 주세요.")
    if "notification" in raw:
        data["notice"] = notice.get("windows", False)
    elif "notice" in raw and "notification" in old:
        data["notification"] = {"windows": raw["notice"]}
    if (not isinstance(data.setdefault("notice", False), bool)
            or not isinstance(data.setdefault("judgeEnabled", False), bool)):
        raise ValueError("알림과 목표 판정에는 참 또는 거짓을 지정해 주세요.")
    _targets(data.get("targets"))
    config = None
    if "webhook" in raw and (hook := data.get("webhook")) is not None:
        if not isinstance(hook, dict):
            raise ValueError("웹훅 설정은 객체여야 합니다.")
        events = hook.pop("events", list(EVENTS))
        if not isinstance(events, list) or not events or any(e not in EVENTS for e in events):
            raise ValueError("웹훅 이벤트는 monitor.page 또는 monitor.check.completed입니다.")
        try:
            config = validate_webhook_config(hook)
            if any(not isinstance(v, str) for v in (config.metadata or {}).values()):
                raise ValueError
        except ValueError:
            raise ValueError("웹훅 주소, 헤더와 메타데이터를 확인해 주세요.") from None
        webhook_url(hook["url"])
        data["webhook"] = config.safe_summary() | {"events": events}
        revision = new_id()
    if data.get("webhook"):
        data["_hookRevision"] = revision
    return data, state, schedule, config


def empty_summary():
    return dict.fromkeys(("totalPages", "same", "new", "changed", "removed", "error"), 0)


class WatchStore:
    def __init__(self, path: Path, *, clock=time.time, lease_clock=time.monotonic, validate=None):
        self._validate = validate
        self.clock, self.lease_clock = clock, lease_clock
        self._lock = threading.RLock()
        self._hooks = {}
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        try:
            self._db = sqlite3.connect(path, timeout=3, check_same_thread=False, isolation_level=None)
            self._db.row_factory = sqlite3.Row
            self._init()
        except Exception as exc:
            if hasattr(self, "_db"):
                self.close()
            if isinstance(exc, sqlite3.Error):
                raise WatchStoreError("모니터 저장소를 열 수 없습니다.") from None
            raise

    def _init(self):
        db = self._db
        db.execute("PRAGMA trusted_schema=OFF")
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("PRAGMA synchronous=FULL")
        with self._transaction() as db:
            version = db.execute("PRAGMA user_version").fetchone()[0]
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if not version and not tables:
                for statement in _SCHEMA.split(";"):
                    if statement.strip():
                        db.execute(statement)
            elif version not in (1, 2, 3) or tables != {"monitors", "checks", "pages", "scheduler"}:
                raise WatchStoreError("모니터 전용 파일과 저장소 버전을 확인해 주세요.")
            elif version == 1:
                # Existing copies remain baselines. Unknown discovery depths confer no traversal authority.
                db.execute("ALTER TABLE pages ADD COLUMN depth INTEGER")
                db.execute("ALTER TABLE pages ADD COLUMN gone INTEGER")
            if version in (1, 2) and "renewed" not in {r[1] for r in db.execute("PRAGMA table_info(checks)")}:
                db.execute("ALTER TABLE checks ADD COLUMN renewed REAL")
                # Old rows did not record their lease start. No lease could last over an hour.
                db.execute("UPDATE checks SET renewed=deadline-3600 WHERE status='running'")
            if version < 3:
                db.execute("PRAGMA user_version=3")
        if db.execute("PRAGMA journal_mode=WAL").fetchone()[0] != "wal":
            raise WatchStoreError("모니터 저장소의 WAL 모드를 사용할 수 없습니다.")

    @contextmanager
    def _transaction(self, write=True):
        with self._lock:
            try:
                with self._db as db:
                    db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                    yield db
            except sqlite3.Error as exc:
                code = getattr(exc, "sqlite_errorcode", 0) & 0xff
                if code == sqlite3.SQLITE_FULL:
                    raise WatchStoreError("모니터를 저장할 디스크 공간이 부족합니다.") from None
                if code in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise WatchStoreError("모니터 저장소가 사용 중입니다. 잠시 뒤 다시 시도해 주세요.") from None
                raise WatchStoreError("모니터 저장소에서 작업을 완료할 수 없습니다.") from None

    def close(self):
        with self._lock:
            self._hooks.clear()
            self._db.close()

    def _monitor(self, db, row, *, internal=False):
        running = db.execute("SELECT id FROM checks WHERE monitor=? AND status='running'", (row["id"],)).fetchone()
        data = json.loads(row["config"])
        if internal:
            data.setdefault("_hookRevision", None)
        else:
            data.pop("_hookRevision", None)
        return dict(data, id=row["id"], status=row["status"], nextRunAt=stamp(row["due"]),
                    lastRunAt=stamp(row["last"]), currentCheckId=running[0] if running else None,
                    lastCheckSummary=json.loads(row["summary"]) if row["summary"] else None,
                    createdAt=stamp(row["created"]), updatedAt=stamp(row["updated"]))

    def _settings(self, raw, old):
        # Validate the effective configuration inside the PATCH transaction, before writing.
        data, state, schedule, hook = _config(raw, old)
        if self._validate is not None:
            self._validate(data, raw)
        return data, state, schedule, hook

    def create(self, raw: dict) -> dict:
        data, state, schedule, hook = self._settings(raw, {})
        mid, now = new_id(), self.clock()
        due = schedule.next_after(now) if state == "active" else None
        with self._lock:
            with self._transaction() as db:
                db.execute("INSERT INTO monitors VALUES (?,?,?,?,NULL,NULL,?,?)", (mid, _json(data), state, due, now, now))
            if hook and hook.headers:
                self._hooks[mid] = (data["_hookRevision"], hook)
        return self.get(mid)

    def update(self, mid: str, patch: dict) -> dict:
        now = self.clock()
        with self._lock:
            with self._transaction() as db:
                row = self._row(db, mid)
                old = json.loads(row["config"])
                data, state, schedule, hook = self._settings(patch, old | {"status": row["status"]})
                due = row["due"]
                if state == "paused":
                    due = None
                elif due is None or data["schedule"] != old["schedule"]:
                    due = schedule.next_after(max(now, row["last"] or now))
                db.execute("UPDATE monitors SET config=?,status=?,due=?,updated=? WHERE id=?",
                           (_json(data), state, due, now, mid))
            if "webhook" in patch:
                self._hooks.pop(mid, None)
                if hook and hook.headers:
                    self._hooks[mid] = (data["_hookRevision"], hook)
        return self.get(mid)

    def _active(self, db, monitor):
        row = db.execute("SELECT config FROM monitors WHERE id=? AND status='active'", (monitor["id"],)).fetchone()
        if not row:
            raise WatchStoreError("모니터가 비활성 상태입니다.")
        data = json.loads(row[0])
        if any(data.get(key) != monitor.get(key) for key in ("targets", "goal", "judgeEnabled")):
            raise WatchStoreError("확인 대상이나 목표가 변경되었습니다.")
        return data

    def notice_enabled(self, monitor):
        with self._transaction(False) as db:
            data = self._active(db, monitor)
            return data["notice"] and data["name"] == monitor["name"]

    def webhook(self, monitor: dict) -> WebhookConfig | None:
        with self._transaction(False) as db:
            data = self._active(db, monitor)
            raw, revision = data.get("webhook"), data.get("_hookRevision")
            mid = monitor["id"]
            cached, hook = self._hooks.get(mid, (None, None))
            if cached != revision:
                self._hooks.pop(mid, None)
                hook = None
            if raw != monitor.get("webhook") or monitor.get("_hookRevision", revision) != revision:
                raise WatchStoreError("웹훅 설정이 변경되었습니다.")
            if not raw:
                return None
            if raw.get("headerNames"):
                if hook is None:
                    raise WatchStoreError("웹훅 헤더를 다시 입력해 주세요.")
                return hook
            return validate_webhook_config({k: v for k, v in raw.items() if k != "events"})

    def delete(self, mid: str) -> bool:
        with self._lock:
            with self._transaction() as db:
                changed = db.execute("UPDATE monitors SET status='deleted',config='{}',due=NULL,updated=? "
                                     "WHERE id=? AND status!='deleted'", (self.clock(), mid)).rowcount
                db.execute("DELETE FROM checks WHERE monitor=?", (mid,))
            self._hooks.pop(mid, None)
        return bool(changed)

    def _row(self, db, mid):
        row = db.execute("SELECT * FROM monitors WHERE id=? AND status!='deleted'", (mid,)).fetchone()
        if not row:
            raise KeyError("모니터를 찾을 수 없습니다.")
        return row

    def get(self, mid: str) -> dict:
        with self._transaction(False) as db:
            return self._monitor(db, self._row(db, mid))

    def list(self, *, limit=50, offset=0, byte_limit=2 * MAX_BYTES) -> list[dict]:
        with self._transaction(False) as db:
            rows = db.execute("SELECT * FROM monitors WHERE status!='deleted' ORDER BY rowid DESC LIMIT ? OFFSET ?",
                              (min(200, max(1, limit)), offset))
            return _bounded_list((self._monitor(db, row) for row in rows), byte_limit)

    @staticmethod
    def _check(row):
        return dict(id=row["id"], monitorId=row["monitor"], trigger=row["trigger"], status=row["status"],
                    scheduledFor=stamp(row["scheduled"]), startedAt=stamp(row["started"]), error=row["error"],
                    finishedAt=stamp(row["finished"]), createdAt=stamp(row["started"]),
                    updatedAt=stamp(row["finished"] if row["finished"] is not None else row["started"]),
                    billingStatus="not_applicable", summary=json.loads(row["summary"]),
                    targetResults=json.loads(row["results"]) if row["results"] else [],
                    notificationStatus=row["notification"])

    def checks(self, mid: str, *, limit=50, offset=0, byte_limit=2 * MAX_BYTES) -> list[dict]:
        with self._transaction(False) as db:
            rows = db.execute("SELECT * FROM checks WHERE monitor=? ORDER BY rowid DESC LIMIT ? OFFSET ?",
                              (mid, min(200, max(1, limit)), offset))
            return _bounded_list((self._check(row) for row in rows), byte_limit)

    def check(self, mid: str, cid: str, *, limit=50, offset=0, status=None,
              byte_limit=2 * MAX_BYTES, batch_bytes=None) -> dict:
        """Bound the entire compact JSON result. A smaller batch target can yield one large page."""
        with self._transaction(False) as db:
            row = db.execute("SELECT * FROM checks WHERE monitor=? AND id=?", (mid, cid)).fetchone()
            if not row:
                raise KeyError("확인 기록을 찾을 수 없습니다.")
            pages = []
            result = dict(self._check(row), pages=pages)
            base = size = len(_json(result, MAX_BYTES).encode())
            if base > byte_limit:
                raise DetailTooLarge("확인 기록이 응답 크기 한도를 넘었습니다.")
            batch = byte_limit if batch_bytes is None else min(batch_bytes, byte_limit)
            rows = db.execute("SELECT record FROM pages WHERE job=? ORDER BY rowid LIMIT ? OFFSET ?",
                              (cid, MAX_PAGES, 0 if status else offset))
            records = (_unpack(row[0]) for row in rows)
            if status:
                records = islice((item for item in records if item["status"] == status), offset, None)
            for record in records:
                length = len(_json(record, MAX_BYTES).encode())
                single = base + length
                if single > byte_limit:
                    raise DetailTooLarge("한 페이지의 확인 결과가 응답 크기 한도를 넘었습니다.")
                candidate = size + length + bool(pages)  # comma between records
                split = bool(pages) and (len(pages) >= limit or candidate > batch)
                position = offset + len(pages)
                marker = len(f',"next":{position + 1}')
                # Even the next batch must be able to include its own cursor. Look further only
                # at the hard boundary, where another match forces a split or an explicit error.
                needed = single if split else candidate
                if needed + marker > byte_limit and next(records, None) is not None:
                    if single + marker > byte_limit:
                        raise DetailTooLarge("한 페이지의 확인 결과와 다음 조회 위치가 응답 크기 한도를 넘었습니다.")
                    split = True
                if split:
                    result["next"] = position
                    break
                size = candidate
                pages.append(record)
            return result

    def committed_pages(self, mid, cid):
        """One row per transaction. Never hold a cursor or lock across delivery."""
        cursor = 0
        for _ in range(MAX_PAGES):
            with self._transaction(False) as db:
                row = db.execute("SELECT p.rowid, p.record FROM pages p JOIN checks c ON p.job=c.id "
                                 "WHERE p.job=? AND c.monitor=? AND c.status IN ('completed','partial') "
                                 "AND p.rowid>? ORDER BY p.rowid LIMIT 1", (cid, mid, cursor)).fetchone()
            if not row:
                return
            cursor = row[0]
            yield _unpack(row[1])

    def traversal(self, mid, target, depth):
        """Oldest live reads first. A confirmed removal stays in history until rediscovered."""
        with self._transaction(False) as db:
            live = db.execute(
                "SELECT p.url, p.depth, p.gone, max(p.rowid) FROM pages p JOIN checks c ON p.job=c.id "
                "WHERE p.monitor=? AND p.target=? AND p.copy IS NOT NULL AND c.status IN ('completed','partial') "
                "GROUP BY p.url HAVING p.gone=0 AND p.depth BETWEEN 1 AND ? ORDER BY max(p.rowid) LIMIT ?",
                (mid, target, depth, MAX_PAGES))
            known = {r[0]: r[1] for r in live}
            runs = db.execute("SELECT count(*) FROM checks WHERE monitor=? AND status IN ('completed','partial')",
                              (mid,)).fetchone()[0]
            # Include unsuccessful attempts in scheduling, but never in comparison history.
            visits = db.execute(
                "SELECT p.url, max(p.rowid) AS last_visit FROM pages p JOIN checks c ON p.job=c.id "
                "WHERE p.monitor=? AND p.target=? AND c.status IN ('completed','partial') "
                "GROUP BY p.url ORDER BY last_visit DESC LIMIT ?", (mid, target, MAX_PAGES))
            return known, runs, dict(visits)

    def known_urls(self, mid: str, target: str) -> list[str]:
        return list(self.traversal(mid, target, 10)[0])

    def history(self, mid: str, target: str, url: str) -> list[PageCopy]:
        with self._transaction(False) as db:
            return [PageCopy(**_unpack(r[0])) for r in db.execute(
                "SELECT p.copy FROM pages p JOIN checks c ON c.id=p.job WHERE p.monitor=? AND p.target=? "
                "AND p.url=? AND p.copy IS NOT NULL AND c.status IN ('completed','partial') "
                "ORDER BY p.rowid DESC LIMIT 3", (mid, target, redact_urls(url)))]

    def acquire(self, owner: str, seconds: float) -> bool:
        """Fence all scheduled writes with the lease. A reboot can reset the monotonic clock."""
        with self._transaction() as db:
            now = self.lease_clock()
            row = db.execute("SELECT * FROM scheduler").fetchone()
            if row and row["owner"] != owner and row["renewed"] <= now < row["deadline"]:
                return False
            db.execute("INSERT OR REPLACE INTO scheduler VALUES(1,?,?,?)", (owner, now, now + seconds))
            db.execute("UPDATE checks SET status='failed',finished=?,error=? WHERE status='running' AND "
                       "((trigger='scheduled' AND owner!=?) OR deadline<=? OR renewed>?)",
                       (self.clock(), "확인 도중 실행이 중단되었습니다.", owner, now, now))
            db.execute("DELETE FROM checks WHERE id IN (SELECT c.id FROM checks c JOIN monitors m ON m.id=c.monitor "
                       "WHERE c.finished < ? - 86400*json_extract(m.config,'$.retentionDays') LIMIT 200)",
                       (self.clock(),))
            return True

    def release(self, owner):
        with self._transaction() as db:
            db.execute("DELETE FROM scheduler WHERE owner=?", (owner,))

    def due(self) -> list[str]:
        with self._transaction(False) as db:
            return [r[0] for r in db.execute("SELECT id FROM monitors WHERE due<=? ORDER BY due LIMIT 100",
                                             (self.clock(),))]

    def _lease(self, db, owner, now):
        return db.execute("SELECT 1 FROM scheduler WHERE owner=? AND renewed<=? AND deadline>?",
                          (owner, now, now)).fetchone() is not None

    def _start(self, db, row, owner, until, manual, overlap, now):
        due = None if manual else row["due"]
        # A manual read can also cover overdue work. Only a later due time overlaps this check.
        if not manual or (not overlap and row["due"] is not None and row["due"] <= now):
            schedule = parse_schedule(json.loads(row["config"])["schedule"])
            db.execute("UPDATE monitors SET due=? WHERE id=?", (schedule.next_after(now), row["id"]))
        cid = new_id()
        db.execute("INSERT INTO checks VALUES(?,?,?,?,?,?,?,?,?,?,NULL,NULL,NULL,?)",
                   (cid, row["id"], owner, "skipped_overlap" if overlap else "running",
                    "manual" if manual else "scheduled", due, now, now if overlap else None, until,
                    _json(empty_summary()), self.lease_clock()))
        return self._check(db.execute("SELECT * FROM checks WHERE id=?", (cid,)).fetchone())

    def start(self, mid, owner, seconds, *, manual=False):
        with self._transaction() as db:
            row = self._row(db, mid)
            now, lease = self.clock(), self.lease_clock()
            if not manual and (row["due"] is None or row["due"] > now or not self._lease(db, owner, lease)):
                return None
            db.execute("UPDATE checks SET status='failed',finished=?,error=? WHERE monitor=? AND "
                       "status='running' AND (deadline<=? OR renewed>?)",
                       (now, "확인 시간이 만료되었습니다.", mid, lease, lease))
            if manual:
                cutoff = now - json.loads(row["config"])["retentionDays"] * 86400
                db.execute("DELETE FROM checks WHERE monitor=? AND finished<?", (mid, cutoff))
            monitor = self._monitor(db, row, internal=True)
            result = self._start(db, row, owner, lease + seconds, manual, bool(monitor["currentCheckId"]), now)
            return monitor, result

    def _owned(self, db, cid, owner):
        now = self.lease_clock()
        row = db.execute("SELECT * FROM checks WHERE id=? AND owner=? AND status='running' AND renewed<=? AND deadline>?",
                         (cid, owner, now, now)).fetchone()
        if not row or (row["trigger"] == "scheduled" and not self._lease(db, owner, now)):
            raise WatchStoreError("확인 작업의 실행 권한이 만료되었습니다.")
        return row

    def renew(self, cid, owner, seconds):
        with self._transaction() as db:
            check = self._owned(db, cid, owner)
            now = self.lease_clock()
            if check["trigger"] == "scheduled":
                db.execute("UPDATE scheduler SET renewed=?,deadline=? WHERE owner=?", (now, now + seconds, owner))
            db.execute("UPDATE checks SET renewed=?,deadline=? WHERE id=?", (now, now + seconds, cid))

    def save_page(self, cid, owner, page, copy, *, depth=0):
        address = redact_urls(page["url"])
        if page["url"] != address:
            # A signed link must be rediscovered. A saved address with its signature removed cannot be requested.
            depth = 0
        page.update(redact_links(page))
        blob = _pack(redact_links(asdict(copy))) if copy else None
        with self._transaction() as db:
            check = self._owned(db, cid, owner)
            identity = (check["monitor"], page["targetId"], page["url"])
            previous = db.execute("SELECT p.id FROM pages p JOIN checks c ON c.id=p.job WHERE p.monitor=? "
                                  "AND p.target=? AND p.url=? AND p.copy IS NOT NULL "
                                  "AND c.status IN ('completed','partial') ORDER BY p.rowid DESC LIMIT 1",
                                  identity).fetchone()
            if previous:
                page["previousScrapeId"] = previous[0]
            db.execute("INSERT INTO pages VALUES(?,?,?,?,?,?,?,?,?)",
                       (page["id"], cid, *identity, _pack(page), blob, depth, bool(copy and copy.state == "gone")))

    def finish(self, cid, owner, summary, results, *, error=None, notification=None):
        """Commit page copies and the right to dispatch once, before any external side effects."""
        with self._transaction() as db:
            check = self._owned(db, cid, owner)
            mid, now = check["monitor"], self.clock()
            row = self._row(db, mid)
            if row["due"] is not None and row["due"] <= now:
                self._start(db, row, owner, 0, False, True, now)
            state = "completed"
            if error or not summary["totalPages"] or summary["error"] == summary["totalPages"]:
                state = "failed"
            elif summary["error"]:
                state = "partial"
            db.execute("UPDATE checks SET status=?,finished=?,summary=?,results=?,error=?,notification=? WHERE id=?",
                       (state, now, _json(summary), _json(results), error, notification, cid))
            db.execute("UPDATE monitors SET last=?,summary=?,updated=? WHERE id=?",
                       (max(row["last"] or check["started"], check["started"]), _json(summary), now, mid))
            if state != "failed":
                for target, url in db.execute("SELECT target,url FROM pages WHERE job=? AND copy IS NOT NULL", (cid,)):
                    db.execute("UPDATE pages SET copy=NULL WHERE rowid IN (SELECT p.rowid FROM pages p "
                               "JOIN checks c ON c.id=p.job WHERE p.monitor=? AND target=? AND url=? "
                               "AND copy IS NOT NULL AND c.status IN ('completed','partial') "
                               "ORDER BY p.rowid DESC LIMIT -1 OFFSET 3)", (mid, target, url))
            return self._check(db.execute("SELECT * FROM checks WHERE id=?", (cid,)).fetchone())

    def notified(self, cid, status):
        with self._transaction() as db:
            db.execute("UPDATE checks SET notification=? WHERE id=? AND notification='pending'", (status, cid))
