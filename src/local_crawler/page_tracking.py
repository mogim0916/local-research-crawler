"""A short independent history of successful, fresh, public single-page reads."""

from __future__ import annotations

import asyncio
import hashlib
import json
import sqlite3
import stat
import threading
import time
from contextlib import closing
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path

from ._parser_workers import run_parser
from .config import MIB
from .crawl_contract import ReadOptions, ReadProblem, is_private
from .extraction_formats import Format, add_answers, parse_format
from .page_changes import UNSTABLE_WARNING, PageCopy, compare, invalid_page
from .page_formats import PageOptions
from .page_interaction import PageProblem, bounded, fields, url_of
from .page_privacy import check_copy, history_page, redact_links, redact_urls

_REPEAT_DELAY = 3
_MODES = ("git-diff", "json")


@dataclass(frozen=True)
class Tracking:
    tag: str
    modes: tuple[str, ...]
    extraction: Format | None


def parse_tracking(opts):
    fields(opts, (), ("type", "modes", "tag", "schema", "prompt"))
    modes = opts.get("modes", list(_MODES))
    if (not isinstance(modes, list) or not 1 <= len(modes) <= 2 or any(m not in _MODES for m in modes)
            or len(set(modes)) != len(modes)):
        raise PageProblem("changeTracking.modes에는 git-diff와 json을 중복 없이 지정해 주세요.")
    tag = opts.get("tag", "")
    if not isinstance(tag, str) or len(tag) > 128 or (tag and not tag.isprintable()):
        raise PageProblem("changeTracking.tag는 128자 이하의 문자열이어야 합니다.")
    extraction = None
    args = {k: opts[k] for k in ("schema", "prompt") if k in opts}
    if args:
        if "json" not in modes or None in args.values():
            raise PageProblem("schema나 prompt를 사용하려면 json 모드와 유효한 값을 지정해 주세요.")
        try:
            extraction = parse_format("json", args)
        except ValueError:
            raise PageProblem("changeTracking의 JSON 스키마와 추출 조건을 확인해 주세요.") from None
    return Tracking(tag, tuple(modes), extraction)


def require_public(page):
    if is_private(page):
        raise PageProblem("로그인한 페이지를 공개 요청에 사용할 수 없습니다.")


def eligible(page, text):
    require_public(page)
    check_copy(page)
    if invalid_page(PageCopy(page.final_url, text, page.title)):
        raise PageProblem("새 공개 본문을 확인하지 못해 비교 기록을 남기지 않았습니다.")


async def fresh(reader, url, read):
    url = url_of(url)
    try:
        page = await reader.read(url, replace(read, store=False, max_age_seconds=0, keep_tree=True))
    except ReadProblem as exc:
        raise ReadProblem("비교할 새 공개 페이지를 읽지 못했습니다.", code=exc.code, status_code=exc.status_code) from None
    except Exception:
        raise PageProblem("새 페이지를 읽지 못해 비교 기록을 남기지 않았습니다.") from None
    url_of(page.final_url)
    eligible(page, page.markdown)
    if page.url != url:
        raise PageProblem("요청한 페이지의 사본을 확인할 수 없습니다.")
    return await asyncio.to_thread(history_page, page)


def _result(rows, current, modes, again=None):
    previous = rows[0] if rows else None
    change = compare(previous, current, history=rows[1:], again=again)
    at = datetime.fromtimestamp(previous.taken_at, UTC).isoformat() if previous else None
    result = dict(changeStatus=change.status, previousScrapeAt=at, ignored=[asdict(i) for i in change.ignored])
    if change.unstable:
        result.update(unstable=True, warning=UNSTABLE_WARNING)
    if "git-diff" in modes:
        result["diff"] = dict(text=change.text, json=list(change.lines))
    if "json" in modes:
        result["json"] = change.fields
        result.setdefault("diff", dict(json=list(change.lines)))
    return result


_TABLE = "CREATE TABLE copies (scope TEXT, started INTEGER, payload BLOB NOT NULL, PRIMARY KEY(scope, started))"
_APP = 0x4C524350  # LRCP
_INIT = threading.Lock()
_NOT_HISTORY = "변경 기록 전용 파일과 저장소 버전을 확인해 주세요."


def _history_path(settings):
    archive = Path(settings.db_path)
    path = settings.local_path(archive.stem + ".changes.db")
    reserved = {p.resolve() for p in (archive, settings.crawl_jobs_path, settings.model_usage_path,
                                       settings.crawl_jobs_path.with_name("webhooks.db"))}
    for suffix in ("", "-journal", "-wal", "-shm"):
        file = path.with_name(path.name + suffix)
        if file.is_symlink() or file.resolve() in reserved:
            raise PageProblem(_NOT_HISTORY)
        try:
            attrs = file.lstat()
        except FileNotFoundError:
            continue
        if (not stat.S_ISREG(attrs.st_mode) or attrs.st_nlink != 1
                or getattr(attrs, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT):
            raise PageProblem(_NOT_HISTORY)
    return path.absolute()


def _check(db):
    db.execute("PRAGMA trusted_schema=OFF")
    if (db.execute("PRAGMA application_id").fetchone()[0] != _APP
            or db.execute("PRAGMA user_version").fetchone()[0] != 1
            or db.execute("SELECT sql FROM sqlite_master WHERE sql IS NOT NULL LIMIT 2").fetchall() != [(_TABLE,)]):
        raise PageProblem(_NOT_HISTORY)


def _history(settings, store):
    # Inspect an existing file without triggering recovery or creating a foreign DB's sidecars.
    with _INIT:
        path = _history_path(settings)
        uri = path.as_uri()
        if path.exists():
            # SQLite file header offsets 18 and 19. Even a read-only WAL connection can create -shm and -wal.
            with path.open("rb") as file:
                file.seek(18)
                if file.read(2) != b"\x01\x01":
                    raise PageProblem(_NOT_HISTORY)
            with closing(sqlite3.connect(uri + "?mode=ro&immutable=1", uri=True)) as db:
                _check(db)
        elif store:
            path.parent.mkdir(exist_ok=True, parents=True)
            with closing(sqlite3.connect(path, timeout=4)) as db, db:
                db.execute("BEGIN IMMEDIATE")
                if db.execute("SELECT 1 FROM sqlite_master LIMIT 1").fetchone():
                    _check(db)
                else:
                    db.execute(_TABLE)
                    db.execute(f"PRAGMA application_id={_APP}")
                    db.execute("PRAGMA user_version=1")
        else:
            return None
        return uri + ("?mode=rw" if store else "?mode=ro")


def _record(settings, key, started, current, modes, store, cancelled, deadline, response, *, confirm, again=None):
    if cancelled.is_set() or time.monotonic() >= deadline:
        raise TimeoutError
    uri = _history(settings, store)
    if uri is None:
        return _result([], current, modes)
    with closing(sqlite3.connect(uri, uri=True, timeout=4)) as db, db:
        db.execute("BEGIN IMMEDIATE" if store else "BEGIN")
        _check(db)
        rows = db.execute("SELECT payload FROM copies WHERE scope=? AND started<? ORDER BY started DESC LIMIT 4",
                          (key, started))
        result = _result([PageCopy(**json.loads(r[0])) for r in rows], current, modes, again)
        # Release SQLite before waiting for the network. Recheck the baseline when committing.
        if confirm and result["changeStatus"] == "changed" and deadline - time.monotonic() >= 8:
            return None
        bounded({"success": True, "data": {**response, "changeTracking": result}})
        if not store or db.execute("SELECT 1 FROM copies WHERE scope=? AND started>=?", (key, started)).fetchone():
            return result
        payload = json.dumps(asdict(current), allow_nan=False, ensure_ascii=False).encode()
        if len(payload) > 4 * MIB:
            raise PageProblem("비교할 사본이 4MiB를 넘습니다.")
        db.execute("INSERT INTO copies VALUES(?,?,?)", (key, started, payload))
        db.execute("""DELETE FROM copies WHERE scope=? AND started NOT IN (
                      SELECT started FROM copies WHERE scope=? ORDER BY started DESC LIMIT 4)""", (key, key))
        db.execute("""DELETE FROM copies WHERE rowid IN (SELECT id FROM (
            SELECT rowid AS id, row_number() OVER w AS n, sum(length(payload)) OVER w AS size
            FROM copies WINDOW w AS (ORDER BY started DESC, rowid DESC)
            ) WHERE n>256 OR size>?)""", (64 * MIB,))
        if cancelled.is_set() or time.monotonic() >= deadline:
            raise TimeoutError
        return result


async def track(settings, page, tracking, started, deadline, *, parsers, read, options=PageOptions(), links=True,
                store=True, markdown=None, model=None, response=None, reread=None):
    text = page.markdown if markdown is None else markdown
    eligible(page, text)
    data = None
    if fmt := tracking.extraction:
        if settings.llm != "on" or model is None:
            raise PageProblem("구조화 변경 비교에는 언어 모델을 명시적으로 켜야 합니다.")
        selection = dict(onlyMainContent=options.only_main, includeTags=options.include, excludeTags=options.exclude,
                         includeFrames=options.frames)
        answer = {"metadata": {}}
        await add_answers(answer, page, selection, (fmt,), model, deadline)
        if not answer["metadata"].get("evidence") or answer["metadata"].get("missing"):
            raise PageProblem("추출한 값의 근거를 모두 확인하지 못해 비교 기록을 남기지 않았습니다.")
        data = redact_links(answer["json"])
    scope = [page.url, tracking.tag, asdict(options), links, read.mode, read.mobile, read.wait_for_selector, read.wait_ms,
             read.pdf_mode, read.pdf_max_pages, asdict(tracking.extraction) if tracking.extraction else None]
    key = hashlib.sha256(json.dumps(scope, sort_keys=True).encode()).hexdigest()
    current = PageCopy(page.url, redact_urls(text), page.title, started / 1e9, data=data)
    cancelled = threading.Event()

    async def record(confirm, again=None):
        return await run_parser(parsers, _record, settings, key, started, current, tracking.modes, store, cancelled,
                                deadline, response or {}, confirm=confirm, again=again)

    try:
        result = await record(reread is not None)
        if result is not None:
            return result
        again = None
        try:
            async with asyncio.timeout(deadline - time.monotonic() - 2):
                await asyncio.sleep(_REPEAT_DELAY)
                repeat, body = await reread()
                if repeat.final_url == page.final_url:
                    eligible(repeat, body)
                    again = PageCopy(page.url, redact_urls(body), repeat.title, time.time())
        except Exception:
            pass
        return await record(False, again)
    except (sqlite3.Error, OSError, ValueError) as exc:
        if isinstance(exc, PageProblem):
            raise
        raise PageProblem("페이지 변경 기록을 처리하지 못했습니다.") from None
    finally:
        cancelled.set()


async def compare_url(settings, reader, params, parsers):
    url = url_of(params["url"])
    tracking = parse_tracking({k: v for k, v in params.items() if k != "url"})
    read = ReadOptions()
    deadline, started = time.monotonic() + read.timeout_seconds, time.time_ns()
    async with asyncio.timeout(read.timeout_seconds):
        async def read_text():
            page = await fresh(reader, url, read)
            return page, page.markdown

        page, _ = await read_text()
        changes = await track(settings, page, tracking, started, deadline, parsers=parsers, read=read, reread=read_text)
        return bounded(dict(url=page.url, changeTracking=redact_links(changes)))
