"""A public reader and a real, isolated monitor database, with no sockets or desktop notices."""
import asyncio
import json
import threading
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest

from local_crawler import monitor_tools, webhooks
from local_crawler.config import Settings
from local_crawler.crawl_contract import PageRead, ReadProblem
from local_crawler.model_provider import ModelAnswer
from local_crawler.monitor_tools import MonitorProblem, monitors
from local_crawler.page_source import ParsedPage
from local_crawler.watch_store import WatchStore

URL = "https://example.org/guide"
TARGET = {"type": "scrape", "url": URL}
CONFIG = {"name": "모집 요강", "schedule": {"text": "평일 9시", "timezone": "Asia/Seoul"}, "targets": [TARGET]}


class Reader:
    def __init__(self):
        self.log, self.pages = [], {}

    async def read(self, url, options, *, scope):
        self.log.append((url, options, scope))
        value = self.pages.get(url, "접수 기간은 3월입니다.")
        if isinstance(value, BaseException):
            raise value
        return PageRead(url, url, 200, markdown=value) if isinstance(value, str) else value


def service(tmp_path, **options):
    return SimpleNamespace(settings=Settings(db_path=tmp_path / "archive.db", **options))


@pytest.fixture
async def pair(tmp_path):
    reader = Reader()
    controller = monitors(service(tmp_path), reader=reader)
    try:
        yield controller.call, reader
    finally:
        await controller.aclose()


async def create(call, **changes):
    return (await call("create", {"config": CONFIG | changes}))["monitor"]["id"]


async def detail(call, mid):
    check = (await call("run", {"monitor_id": mid}))["check"]
    return (await call("check", {"monitor_id": mid, "check_id": check["id"]}))["check"]


async def test_restart_and_deletion(tmp_path):
    s = service(tmp_path)
    reader = Reader()
    first = monitors(s, reader=reader)
    assert monitors(s) is first and not list(tmp_path.iterdir())
    mid = await create(first.call)
    assert (await detail(first.call, mid))["summary"]["new"] == 1
    await first.aclose()
    assert not s.settings.db_path.exists()
    other = monitors(service(tmp_path), reader=reader)
    args = {"monitor_id": mid}
    try:
        reader.pages[URL] = "접수 기간은 4월입니다."
        page = (await detail(other.call, mid))["pages"][0]
        assert page["status"] == "changed" and "4월" in page["diff"]["text"]
        assert all(o.max_age_seconds == 0 and not o.store and sc.reason(URL) is None for _, o, sc in reader.log)
        assert len((await other.call("checks", args))["checks"]) == 2
        assert (await other.call("delete", args)) == {"deleted": True}
        assert (await other.call("list", {})) == {"monitors": []}
        for op in ("get", "checks", "run"):
            with pytest.raises(ValueError, match="찾을"):
                await other.call(op, args)
    finally:
        await other.aclose()


@pytest.mark.parametrize("patch", [
    {"extra": "user-input"}, {"notification": {"email": {}}}, {"judgeEnabled": True},
    {"schedule": {"text": "매시", "extra": True}}, {"name": "a" * 70000},
    {"webhook": {"url": "http://127.0.0.1/h", "headers": {"X-Sample": "user-input"}}},
    *[{"targets": [TARGET | item]} for item in [
        {"type": "search"}, {"url": "http://LOCALHOST"}, {"url": "http://0x7f000001/"},
        {"url": "https://user-input@example.org/"}, {"type": "crawl", "crawlOptions": {"excludePaths": ["guide$"]}},
        {"profile_id": "user-input"}, {"queries": []}, {"crawlOptions": {}},
        {"type": "crawl", "crawlOptions": {"includePaths": ["(a+)+$"]}},
        {"type": "crawl", "crawlOptions": {"excludePaths": "x"}},
        {"type": "crawl", "crawlOptions": {"limit": True}},
        {"type": "crawl", "crawlOptions": {"maxDiscoveryDepth": 1, "maxDepth": 2}},
        {"type": "crawl", "crawlOptions": {"allowExternalLinks": True}},
        *[{"scrapeOptions": opts} for opts in [
            {"headers": {"Cookie": "user-input"}}, {"profileId": "x"}, {"actions": []}, {"maxAge": 1},
            {"formats": ["html"]}, {"formats": [{"type": "json", "prompt": "user-input"}]}, {"formats": [{"type": "json", "prompt": "user-input", "bad": "x"}]},
            {"formats": [{"type": "json", "schema": {"type": "user-input"}}]}, {"timeout": -1},
            {"formats": [{"type": "changeTracking", "modes": ["git-diff"], "prompt": "user-input"}]},
        ]],
    ]],
])
async def test_validate_before_save(pair, patch):
    call, reader = pair
    mid = await create(call)
    for op, params in [("create", {"config": CONFIG | patch}), ("update", {"monitor_id": mid, "config": patch})]:
        with pytest.raises(ValueError) as err:
            await call(op, params)
        assert "user-input" not in str(err.value)
    assert len((await call("list", {}))["monitors"]) == 1 and not reader.log
    assert (await detail(call, mid))["summary"]["new"] == 1


async def test_crawl_forbids_revisits_outside_new_filter_and_depth(pair):
    call, reader = pair
    child, deep, other = URL + "/공지", URL + "/new/d", URL + "/bad"
    from local_crawler.urls import normalize_url
    child = normalize_url(child)
    reader.pages[URL] = PageRead(URL, URL, 200, markdown="처음", links=(child, other, URL + "/new",
                                   URL + "/%252e%252e/other", "https://another.example/guide"))
    reader.pages[URL + "/new"] = PageRead(URL + "/new", URL + "/new", 200, markdown="둘째", links=(deep,))
    target = dict(TARGET, type="crawl", id="A", crawlOptions={"maxDiscoveryDepth": 2, "limit": 5})
    mid = await create(call, targets=[target])
    assert (await detail(call, mid))["summary"]["totalPages"] == 5
    assert {u for u, _, _ in reader.log} == {URL, child, deep, other, URL + "/new"}
    reader.log.clear()
    target["crawlOptions"].update(maxDiscoveryDepth=1, includePaths=["^/guide/(공지|new|bad)"], excludePaths=["/bad"])
    await call("update", {"monitor_id": mid, "config": {"targets": [target]}})
    reader.pages[URL] = "없어진 링크"
    await detail(call, mid)
    assert {u for u, _, _ in reader.log} == {URL, child, URL + "/new"}
    scope = reader.log[-1][2]
    assert scope.reason(URL + "/%62ad") and scope.reason(URL + "/other")
    reader.log.clear()
    target["crawlOptions"]["limit"] = 1
    await call("update", {"monitor_id": mid, "config": {"targets": [target]}})
    reader.pages[URL] = PageRead(URL, other, 200, markdown="잘못된 이동")
    assert (await detail(call, mid))["summary"]["error"] == 1 and len(reader.log) == 1


async def test_nofollow_and_errors_do_not_overwrite_good_pages(pair):
    call, reader = pair
    mid = await create(call, targets=[dict(TARGET, type="crawl")])
    reader.pages[URL] = PageRead(URL, URL, 200, markdown="[링크](/guide/new)", links=(URL + "/new",),
                                 robots_directives=frozenset({"nofollow"}))
    assert (await detail(call, mid))["summary"]["totalPages"] == 1
    for failed in [ReadProblem("hidden", code="robots_denied", status_code=404), TimeoutError("hidden"),
                   ReadProblem("hidden", code="challenge"), RuntimeError("hidden"), "로그인 후 이용해 주세요",
                   PageRead(URL, URL, 500, markdown="hidden"), PageRead(URL, URL, 200, markdown="hidden",
                                                                       metadata={"private": True})]:
        reader.pages[URL] = failed
        check = await detail(call, mid)
        assert check["status"] == "failed" and "hidden" not in json.dumps(check)
    reader.pages[URL] = "내용 변경"
    assert (await detail(call, mid))["summary"]["changed"] == 1
    reader.pages[URL] = ReadProblem("gone", code="http_error", status_code=410)
    before = len(reader.log)
    assert (await detail(call, mid))["summary"]["removed"] == 1 and len(reader.log) == before + 2


async def test_exclusive_check_cancel_scheduler_and_handoff(tmp_path):
    started = asyncio.Event()

    class Blocking:
        async def read(self, *args, **kwargs):
            started.set()
            await asyncio.Event().wait()

    a = monitors(service(tmp_path), reader=Blocking())
    b = monitors(service(tmp_path), reader=Reader())
    mid = await create(a.call)
    args = {"monitor_id": mid}
    task = asyncio.create_task(a.call("run", args))
    try:
        await asyncio.wait_for(started.wait(), 3)
        assert (await b.call("get", args))["monitor"]["currentCheckId"]
        assert (await b.call("run", args))["check"]["status"] == "skipped_overlap"
        await asyncio.gather(a.start(), a.start())
        await asyncio.sleep(0.05)
        with_watch = WatchStore(tmp_path / "monitors.db")
        try:
            assert not with_watch.acquire("other", 30)
            await asyncio.wait_for(asyncio.gather(a.aclose(), a.aclose()), 3)
            assert task.cancelled() and with_watch.acquire("other", 30)
        finally:
            with_watch.close()
        checks = (await b.call("checks", args))["checks"]
        assert {c["status"] for c in checks} == {"skipped_overlap", "failed"}
        assert (await detail(b.call, mid))["summary"]["new"] == 1
    finally:
        await a.aclose()
        await b.aclose()


async def test_header_is_ephemeral_and_pinned_on_each_attempt(tmp_path, monkeypatch):
    sent, lookups = [], []
    real = webhooks.WebhookDispatcher
    results = asyncio.Queue()

    async def resolve(host, port):
        lookups.append(host)
        return ["93.184.216.34" if len(lookups) == 1 else "127.0.0.1"]

    async def receive(request):
        sent.append((request.url.host, request.headers["X-Example"], request.headers["Host"]))
        return httpx.Response(200)

    def dispatcher(**options):
        return real(**options, resolver=resolve, transport=httpx.MockTransport(receive), on_result=results.put_nowait)

    monkeypatch.setattr(webhooks, "WebhookDispatcher", dispatcher)
    header = "synthetic-header-only"
    ctrl = monitors(service(tmp_path), reader=Reader())
    hook = {"url": "https://notify.example.org/receive", "headers": {"X-Example": header}}
    try:
        mid = await create(ctrl.call, webhook=hook)
        assert header not in str(await ctrl.call("get", {"monitor_id": mid}))
        assert (await detail(ctrl.call, mid))["notificationStatus"] == "queued"
        async with asyncio.timeout(5):
            await results.get()
            await results.get()
        assert sent == [("93.184.216.34", header, "notify.example.org")]
        assert lookups == ["notify.example.org"] * 2
        assert all(header.encode() not in f.read_bytes() for f in tmp_path.glob("monitors.db*"))
    finally:
        await ctrl.aclose()
    cold = monitors(service(tmp_path), reader=Reader())
    try:
        assert (await detail(cold.call, mid))["notificationStatus"] == "failed"
        assert len(lookups) == 2 and len(sent) == 1
    finally:
        await cold.aclose()


async def test_byte_boundaries_and_status_filter(tmp_path):
    ctrl = monitors(service(tmp_path), reader=Reader())
    mid = await create(ctrl.call)
    store = ctrl._runner.store
    try:
        _, check = store.start(mid, "fixture", 30, manual=True)
        cid = check["id"]
        for i in range(5):
            page = {"id": str(i), "url": URL + str(i), "targetId": "a", "status": "same" if i == 2 else "changed",
                    "diff": {"text": "변화" * 280000}}
            store.save_page(cid, "fixture", page, None)
        store.finish(cid, "fixture", dict(check["summary"], totalPages=5, changed=4, same=1), [])
        offset, seen = 0, []
        while offset is not None:
            reply = await ctrl.call("check", {"monitor_id": mid, "check_id": cid, "offset": offset,
                                               "limit": 4, "status": "changed"})
            assert len(reply["check"]["pages"]) == 1
            seen.extend(p["id"] for p in reply["check"]["pages"])
            offset = reply.get("next")
            assert len(seen) <= 4
        assert seen == ["0", "1", "3", "4"]
    finally:
        await ctrl.aclose()


async def test_bad_parameters_and_file_collision(tmp_path):
    ctrl = monitors(service(tmp_path), reader=Reader())
    try:
        for op, args in [("typo", {}), ("list", {"bad": 1}), ("list", {"limit": True}),
                         ("checks", {}), ("create", {"config": None}), ("check", {"monitor_id": "wrong"})]:
            with pytest.raises(ValueError):
                await ctrl.call(op, args)
        assert not list(tmp_path.iterdir())
    finally:
        await ctrl.aclose()
    with pytest.raises(ValueError):
        await ctrl.call("list", {})
    other = monitors(service(tmp_path, jobs_path=tmp_path / "monitors.db"), reader=Reader())
    try:
        with pytest.raises(ValueError):
            await other.call("list", {})
        assert not list(tmp_path.iterdir())
    finally:
        await other.aclose()


async def test_judgment_and_json_use_opt_in_and_evidence(tmp_path):
    calls = []

    class Model:
        value = "서울"

        async def ask(self, *, purpose, **kwargs):
            calls.append(purpose)
            if purpose == "monitor_judge":
                raise ValueError("user-input")
            return ModelAnswer({"city": {"v": self.value, "at": "1"}}, "fake", 1, 0, 1, 0)

    reader, model = Reader(), Model()
    s = service(tmp_path, llm="on")
    s.extraction_model = model
    controller = monitors(s, reader=reader)
    call = controller.call
    try:
        mid = await create(call, goal="접수")
        await detail(call, mid)
        reader.pages[URL] = "접수 기간은 6월입니다."
        await detail(call, mid)
        assert not calls
        await call("update", {"monitor_id": mid, "config": {"judgeEnabled": True}})
        reader.pages[URL] = "접수 기간은 7월입니다."
        page = (await detail(call, mid))["pages"][0]
        assert calls == ["monitor_judge"] and page["judgment"]["meaningful"] and "user-input" not in str(page)
        fmt = {"type": "json", "schema": {"type": "object", "properties": {"city": {"type": "string"}}}}
        mid = await create(call, targets=[dict(TARGET, scrapeOptions={"formats": [fmt]})])
        reader.pages[URL] = "도시: 서울"
        check = await detail(call, mid)
        assert check["pages"][0]["snapshot"] == {"json": {"city": "서울"}}
        model.value = "부산"
        check = await detail(call, mid)
        assert check["status"] == "failed" and "부산" not in str(check)
        before = len(calls)
        reader.pages[URL] = "Verify you are human"
        assert (await detail(call, mid))["status"] == "failed" and len(calls) == before
    finally:
        await controller.aclose()


@pytest.mark.parametrize("changes", [
    {"status_code": 206}, {"url": URL + "/wrong"}, {"metadata": {"cached": True}},
    {"metadata": {"full_text": False}}, {"metadata": {"sign_in": {"id": "hidden"}}},
    {"metadata": {"sign_in": {}}}, {"metadata": {"paywalled": True}},
    {"final_url": "http://127.0.0.1/hidden"}, {"not_modified": True},
    {"metadata": {"cached": True}, "status_code": 410},
])
async def test_rejected_read_preserves_copy(tmp_path, monkeypatch, changes):
    reader, s = Reader(), service(tmp_path, llm="on")
    s.extraction_model = SimpleNamespace(ask=AsyncMock())
    ctrl = monitors(s, reader=reader)
    target = dict(TARGET, type="crawl", id="A")
    try:
        mid = await create(ctrl.call, targets=[target], goal="모집 기간", judgeEnabled=True, notice=True)
        runner = ctrl._runner
        runner.notify = Mock()
        good = PageRead(URL, URL + "/redirect", 200, markdown="모집은 3월입니다.", metadata={"full_text": True})
        reader.pages[URL] = good
        assert (await detail(ctrl.call, mid))["summary"]["new"] == 1
        before = runner.store.history(mid, "A", URL)
        runner.notify.reset_mock()
        reader.log.clear()
        reader.pages[URL] = replace(good, markdown="hidden 모집은 7월입니다.", links=(URL + "/child",), **changes)
        with monkeypatch.context() as patch:
            copies = Mock(wraps=monitor_tools.PageCopy)
            patch.setattr(monitor_tools, "PageCopy", copies)
            check = await detail(ctrl.call, mid)
            copies.assert_not_called()
        assert check["status"] == "failed" and check["summary"]["error"] == 1
        assert "hidden" not in str(check) and len(reader.log) == 1
        assert runner.store.history(mid, "A", URL) == before
        runner.notify.assert_not_called()
        s.extraction_model.ask.assert_not_awaited()
        reader.pages[URL] = good
        assert (await detail(ctrl.call, mid))["summary"]["same"] == 1
    finally:
        await ctrl.aclose()


CITY_FORMAT = {"type": "json", "schema": {"type": "object", "properties": {"city": {"type": "string"}}}}


async def test_rejected_read_skips_extraction(pair, monkeypatch):
    call, reader = pair
    mid = await create(call, targets=[dict(TARGET, scrapeOptions={"formats": [CITY_FORMAT]})])
    sources = Mock(wraps=monitor_tools.sources)
    monkeypatch.setattr(monitor_tools, "sources", sources)
    reader.pages[URL] = PageRead(URL, URL, 200, markdown="도시: 서울", metadata={"full_text": False})
    assert (await detail(call, mid))["status"] == "failed"
    sources.assert_not_called()


@pytest.mark.parametrize("key", [
    "token", "%2574oken", "access_token", "PassWord", "sessionid", "X-Amz-Signature", "X-Goog-Credential",
    "x%252Dapi%252Dkey", "refresh_token", "X-Amz-Security-Token", "%25252525252574oken",
])
async def test_webhook_secret_query_is_atomic(tmp_path, caplog, key):
    ctrl = monitors(service(tmp_path), reader=Reader())
    base = "https://notify.example.org/receive?channel=public"
    bad = {"url": base + "&" + key + "=query-hidden"}
    allowed = {"url": base, "headers": {"X-Example": "header-hidden"}}
    try:
        with pytest.raises(ValueError) as create_error:
            await create(ctrl.call, webhook=bad)
        assert await ctrl.call("list", {}) == {"monitors": []}
        mid = await create(ctrl.call, webhook=allowed)
        args = {"monitor_id": mid}
        before = await ctrl.call("get", args)
        assert before["monitor"]["webhook"]["url"] == base
        with pytest.raises(ValueError) as update_error:
            await ctrl.call("update", args | {"config": {"name": "변경", "webhook": bad}})
        assert await ctrl.call("get", args) == before
        assert dict(ctrl._runner.store.webhook(before["monitor"]).headers) == allowed["headers"]
        assert "hidden" not in str([create_error.value, update_error.value, before, caplog.text])
        assert all(b"hidden" not in path.read_bytes() for path in tmp_path.glob("monitors.db*"))
    finally:
        await ctrl.aclose()


async def test_page_deadline_cancels_ignoring_reader(pair):
    call, reader = pair
    # Long enough for the read to start on a busy computer.
    mid = await create(call, targets=[dict(TARGET, scrapeOptions={"timeout": 1500})])
    cancelled = asyncio.Event()

    async def slow(url, options, *, scope):
        try:
            await asyncio.sleep(60)
        except asyncio.CancelledError:
            cancelled.set()
            raise
        return PageRead(url, url, 200, markdown="늦은 본문")

    reader.read = slow
    check = await detail(call, mid)
    assert cancelled.is_set()
    assert check["status"] == "failed" and "시간" in check["pages"][0]["error"]


async def test_early_cancellation_cannot_publish_a_monitor_read(pair):
    call, reader = pair
    mid = await create(call)

    async def cancelled(url, options, *, scope):
        asyncio.current_task().cancel()
        try:
            await asyncio.sleep(0)
        except asyncio.CancelledError:
            return PageRead(url, url, 200, markdown="취소한 페이지입니다.")

    reader.read = cancelled
    with pytest.raises(asyncio.CancelledError):
        await detail(call, mid)
    reader.read = Reader().read
    assert (await detail(call, mid))["summary"]["new"] == 1


@pytest.mark.parametrize("timer", ["page", "reader"])
async def test_reader_return_after_early_timeout_cannot_start_extraction(tmp_path, monkeypatch, timer):
    # A timer can fire up to a clock tick before its numerical deadline. Trigger it without a wall-clock race.
    reader, s = Reader(), service(tmp_path, llm="on")
    s.extraction_model = SimpleNamespace(ask=AsyncMock())
    alarms = []
    original = asyncio.timeout_at

    def remember(when):
        alarm = original(when)
        alarms.append(alarm)
        return alarm

    async def cancelled(url, options, *, scope):
        alarm = alarms[-2 if timer == "page" else -1]
        alarm.reschedule(asyncio.get_running_loop().time())
        try:
            await asyncio.sleep(1)
        except asyncio.CancelledError:
            return PageRead(url, url, 200, markdown="도시: 서울", document=object())

    from local_crawler.extraction_formats import Format

    reader.read = cancelled
    run = AsyncMock(side_effect=AssertionError("extraction after cancellation"))
    monkeypatch.setattr(Format, "run", run)
    monkeypatch.setattr(monitor_tools, "sources", lambda page, *args: {"json": page})
    monkeypatch.setattr(asyncio, "timeout_at", remember)
    ctrl = monitors(s, reader=reader)
    try:
        target = dict(TARGET, scrapeOptions={"timeout": 3000, "formats": [CITY_FORMAT]})
        mid = await create(ctrl.call, targets=[target])
        check = await detail(ctrl.call, mid)
        assert any(alarm.expired() for alarm in alarms)
        run.assert_not_awaited()
        assert check["status"] == "failed" and "시간" in check["pages"][0]["error"]
        assert "snapshot" not in check["pages"][0]
    finally:
        await ctrl.aclose()


@pytest.mark.parametrize("stage", ["reader", "selection", "json"])
async def test_page_deadline_includes_processing(tmp_path, monkeypatch, stage):
    reader, s = Reader(), service(tmp_path, llm="on")
    s.extraction_model = SimpleNamespace(ask=AsyncMock())
    page = PageRead(URL, URL, 200, markdown="도시: 서울", document=ParsedPage("<p>도시: 서울</p>".encode(), URL))
    gate = threading.Event()
    budgets = []

    async def read(url, options, *, scope):
        if stage == "reader":
            # Even an injected reader that suppresses cancellation cannot start extraction late.
            try:
                await asyncio.sleep(2.5)
            except asyncio.CancelledError:
                pass
        return page

    def select(*args):
        gate.wait(4)
        return {"markdown": page.markdown}

    async def extract(self, model, source, *, seconds):
        budgets.append(seconds)
        await asyncio.sleep(2.5)
        return SimpleNamespace(data={"city": "서울"}, evidence=["서울"], missing=[])

    from local_crawler.extraction_formats import Format

    reader.read = read
    monkeypatch.setattr(monitor_tools, "write_page", select)
    monkeypatch.setattr(monitor_tools, "sources", lambda *args: {"json": page})
    monkeypatch.setattr(Format, "run", extract)
    ctrl = monitors(s, reader=reader)
    options = {"includeTags": ["p"]} if stage == "selection" else {"formats": [CITY_FORMAT]}
    try:
        mid = await create(ctrl.call, targets=[dict(TARGET, scrapeOptions={"timeout": 1000, **options})])
        check = await detail(ctrl.call, mid)
        assert check["status"] == "failed" and "시간" in check["pages"][0]["error"]
        if stage == "json":
            assert len(budgets) == 1 and 0 < budgets[0] < 1.001     # a difference of two clock readings is rounded
        else:
            assert not budgets
        s.extraction_model.ask.assert_not_awaited()
    finally:
        gate.set()
        await ctrl.aclose()


def record_check(store, mid, lengths, prefix=""):
    _, check = store.start(mid, "fixture", 30, manual=True)
    for i, length in enumerate(lengths):
        page = {"id": prefix + str(i), "url": URL + str(i), "targetId": "a", "status": "changed",
                "diff": {"text": "가" * length}}
        store.save_page(check["id"], "fixture", page, None)
    store.finish(check["id"], "fixture", dict(check["summary"], totalPages=len(lengths), changed=len(lengths)), [])
    return check["id"]


def wire_size(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode())


async def test_detail_hard_limit_includes_first_result(tmp_path):
    ctrl = monitors(service(tmp_path), reader=Reader())
    try:
        mid = await create(ctrl.call)
        store = ctrl._runner.store
        cid = record_check(store, mid, [50])
        expected = store.check(mid, cid)
        size = wire_size(expected)
        for budget in (1, size - 1):
            with pytest.raises(ValueError):
                store.check(mid, cid, byte_limit=budget)
        assert store.check(mid, cid, byte_limit=size) == expected
    finally:
        await ctrl.aclose()


async def test_detail_local_large_singleton_and_unreadable_next(tmp_path):
    ctrl = monitors(service(tmp_path), reader=Reader())
    try:
        mid = await create(ctrl.call)
        store = ctrl._runner.store
        cid = record_check(store, mid, [1200000, 2])
        args = {"monitor_id": mid, "check_id": cid}
        first = await ctrl.call("check", args)
        assert wire_size(first) <= 4 * 1024 * 1024 and first["next"] == 1
        assert [p["id"] for p in first["check"]["pages"]] == ["0"]
        last = await ctrl.call("check", args | {"offset": first["next"]})
        assert "next" not in last and [p["id"] for p in last["check"]["pages"]] == ["1"]

        cid = record_check(store, mid, [1, 1500000], prefix="b")
        for offset in (1, 0):
            with pytest.raises(MonitorProblem) as error:
                await ctrl.call("check", {"monitor_id": mid, "check_id": cid, "limit": 1, "offset": offset})
            assert error.value.status_code == 413 and "가가가" not in str(error.value)
    finally:
        await ctrl.aclose()


async def test_page_deadline_is_shared_with_removal_confirmation(pair):
    call, reader = pair
    mid = await create(call, targets=[dict(TARGET, scrapeOptions={"timeout": 120})])
    assert (await detail(call, mid))["summary"]["new"] == 1

    async def gone(url, options, *, scope):
        await asyncio.sleep(0.08)
        raise ReadProblem("gone", code="http_error", status_code=404)

    reader.read = gone
    check = await detail(call, mid)
    assert check["status"] == "failed" and "시간" in check["pages"][0]["error"]
    assert not check["summary"]["removed"]


async def test_page_deadline_is_shared_with_judgment(tmp_path):
    reader, s = Reader(), service(tmp_path, llm="on")
    budgets = []

    async def judge(*, seconds, **kwargs):
        budgets.append(seconds)
        await asyncio.sleep(3)
        raise ValueError("late")

    s.extraction_model = SimpleNamespace(ask=judge)
    ctrl = monitors(s, reader=reader)
    try:
        target = dict(TARGET, scrapeOptions={"timeout": 1000})
        mid = await create(ctrl.call, targets=[target], goal="모집 기간", judgeEnabled=True)
        assert (await detail(ctrl.call, mid))["summary"]["new"] == 1
        reader.pages[URL] = "접수 기간은 4월입니다."
        check = await detail(ctrl.call, mid)
        assert len(budgets) == 1 and 0 < budgets[0] < 1.001
        assert check["status"] == "failed" and "시간" in check["pages"][0]["error"]
        assert "diff" not in check["pages"][0] and "judgment" not in check["pages"][0]
        reader.pages.clear()
        assert (await detail(ctrl.call, mid))["summary"]["same"] == 1
    finally:
        await ctrl.aclose()


async def test_rejected_read_skips_page_webhook_on_partial_check(tmp_path):
    reader = Reader()
    private_url = URL + "/private"
    page = PageRead(private_url, private_url, 200, markdown="not-for-delivery")
    object.__setattr__(page, "private", True)  # Also exercise readers with an explicit privacy flag.
    reader.pages[private_url] = page
    ctrl = monitors(service(tmp_path), reader=reader)
    try:
        target = {"type": "scrape", "urls": [URL, private_url]}
        hook = {"url": "https://notify.example.org/hook", "events": ["monitor.page"]}
        mid = await create(ctrl.call, targets=[target], webhook=hook)
        ctrl._runner._event = Mock(return_value=True)
        check = await detail(ctrl.call, mid)
        assert check["status"] == "partial" and check["summary"]["error"] == 1
        assert "not-for-delivery" not in str(check)
        assert [call.args[3]["url"] for call in ctrl._runner._event.call_args_list] == [URL]
    finally:
        await ctrl.aclose()


async def test_detail_cursor_also_fits_or_no_next_is_advertised(tmp_path):
    ctrl = monitors(service(tmp_path), reader=Reader())
    try:
        mid = await create(ctrl.call)
        store = ctrl._runner.store
        cid = record_check(store, mid, [1, 80, 1])
        second = store.check(mid, cid, offset=1, limit=1)
        assert second["next"] == 2
        # The middle page fits alone only if its required next offset is omitted.
        budget = wire_size(second) - 1
        for offset in (0, 1):
            with pytest.raises(ValueError):
                store.check(mid, cid, offset=offset, limit=1, byte_limit=budget)
        for budget in (wire_size(second), wire_size(store.check(mid, cid, limit=2)) - 1):
            offset, ids = 0, []
            while offset is not None:
                part = store.check(mid, cid, offset=offset, byte_limit=budget)
                assert wire_size(part) <= budget
                ids.extend(page["id"] for page in part["pages"])
                offset = part.get("next")
                assert len(ids) <= 3
            assert ids == ["0", "1", "2"]
    finally:
        await ctrl.aclose()


async def test_json_monitor_repeats_text_without_running_model_twice(tmp_path, monkeypatch):
    monkeypatch.setattr("local_crawler.watch_runner._REPEAT_DELAY", 0)
    reader, s = Reader(), service(tmp_path, llm="on")
    city = "서울"

    async def ask(**kwargs):
        return ModelAnswer({"city": {"v": city, "at": "1"}}, "fake", 1, 0, 1, 0)

    s.extraction_model = SimpleNamespace(ask=AsyncMock(side_effect=ask))
    controller = monitors(s, reader=reader)
    try:
        fmt = {"type": "json", "schema": {"type": "object", "properties": {"city": {"type": "string"}}}}
        mid = await create(controller.call, targets=[dict(TARGET, scrapeOptions={"formats": ["markdown", fmt]})])
        reader.pages[URL] = "도시: 서울"
        assert (await detail(controller.call, mid))["summary"]["new"] == 1
        city = "부산"
        reader.pages[URL] = "도시: 부산"
        page = (await detail(controller.call, mid))["pages"][0]
        assert page["diff"]["json"]["/city"] == {"previous": "서울", "current": "부산"}
        assert "+도시: 부산" in page["diff"]["text"]
        assert len(reader.log) == 3 and s.extraction_model.ask.await_count == 2
    finally:
        await controller.aclose()
