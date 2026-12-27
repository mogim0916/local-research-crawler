"""A page read in the same way must meet the same rules for either kind of history."""

from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from local_crawler.config import Settings
from local_crawler.crawl_contract import PageRead
from local_crawler.monitor_tools import monitors
from local_crawler.page_tools import pages

URL = "https://search.example.org/news"
GOOD = PageRead(URL, URL, 200, markdown="접수는 7월입니다.")
CONFIG = {"name": "공고", "schedule": {"text": "평일 9시"}, "targets": [{"type": "scrape", "url": URL}]}


@pytest.fixture
async def backend(tmp_path):
    reader = SimpleNamespace(read=AsyncMock(return_value=GOOD))
    service = SimpleNamespace(settings=Settings(db_path=tmp_path / "docs.db"), reader=reader)
    public, watch = pages(service), monitors(service, reader=reader)
    try:
        yield public.call, watch.call, reader.read
    finally:
        await watch.aclose()
        await public.aclose()


@pytest.mark.parametrize("key", ["session_id", "pwd", "csrf", "X-Goog-Credential", "X-API-Token",
                                 "client-secret", "%25252525252574oken"])
async def test_query_accepted_but_omitted_from_history(backend, key):
    from local_crawler.page_privacy import public_url

    public, watch, read = backend
    url = URL + "?subject=city&" + key + "=secret-canary"
    clean = public_url(url)
    read.return_value = replace(GOOD, url=clean, final_url=clean, markdown="See " + url)
    assert "canary" not in str(await public("compare", {"url": url}))
    assert read.await_args.args[0] == clean
    config = dict(CONFIG, targets=[{"type": "scrape", "url": url}])
    mid = (await watch("create", {"config": config}))["monitor"]["id"]
    check = (await watch("run", {"monitor_id": mid}))["check"]
    assert check["summary"]["new"] == 1
    detail = await watch("check", {"monitor_id": mid, "check_id": check["id"]})
    assert "canary" not in str(detail) and read.await_args.args[0] == clean


@pytest.mark.parametrize("key", ["key", "auth", "sig", "cookie", "session"])
def test_ordinary_address_values_distinguished_from_random_tokens(key):
    from local_crawler.page_privacy import redact_urls, webhook_url

    address = URL + "?" + key + "="
    assert redact_urls(address + "1") != redact_urls(address + "2")
    assert webhook_url(address + "ko") == address + "ko"
    secret = address + "P8d3sU4Kj2Hw9Ax0VL5p41Re"
    assert redact_urls(secret) == address + "…"
    with pytest.raises(ValueError, match="headers"):
        webhook_url(secret)


@pytest.mark.parametrize("field", ["key", "sig"])
async def test_rotating_signed_downloads_in_both_histories(backend, field):
    public, watch, read = backend
    mid = (await watch("create", {"config": CONFIG}))["monitor"]["id"]
    for marker, key, status in [("first", 1, "new"), ("second", 1, "same"), ("third", 2, "changed")]:
        link = f"{URL}/file?{field}={key}&X-Amz-Signature={marker}-canary"
        read.return_value = replace(GOOD, final_url=URL + "?access_token=redirect-canary",
                                    markdown=f"[상세]({link})", title="문서 " + link, links=(link,))
        result = await public("compare", {"url": URL})
        assert result["changeTracking"]["changeStatus"] == status and "canary" not in str(result)
        check = (await watch("run", {"monitor_id": mid}))["check"]
        assert check["summary"][status] == 1
        assert "canary" not in str(await watch("check", {"monitor_id": mid, "check_id": check["id"]}))


@pytest.mark.parametrize("fields", [
    {"status_code": 202}, {"status_code": 204}, {"metadata": {"full_text": None}},
])
async def test_same_invalid_input_preserves_last_good_copy(backend, fields):
    public, watch, read = backend
    mid = (await watch("create", {"config": CONFIG}))["monitor"]["id"]
    args = {"monitor_id": mid}
    assert (await public("compare", {"url": URL}))["changeTracking"]["changeStatus"] == "new"
    assert (await watch("run", args))["check"]["summary"]["new"] == 1
    read.return_value = replace(GOOD, **fields)
    with pytest.raises(ValueError) as err:
        await public("compare", {"url": URL})
    assert "canary" not in str(err.value)
    rejected = (await watch("run", args))["check"]
    assert rejected["status"] == "failed"
    detail = await watch("check", dict(args, check_id=rejected["id"]))
    assert "canary" not in str(detail)
    read.return_value = GOOD
    assert (await public("compare", {"url": URL}))["changeTracking"]["changeStatus"] == "same"
    assert (await watch("run", args))["check"]["summary"]["same"] == 1


async def test_monitor_forwards_frame_choice_to_reader(backend):
    _, watch, read = backend
    target = dict(CONFIG["targets"][0], scrapeOptions={"includeFrames": False})
    mid = (await watch("create", {"config": dict(CONFIG, targets=[target])}))["monitor"]["id"]
    await watch("run", {"monitor_id": mid})
    assert read.await_args.args[1].include_frames is False



@pytest.mark.parametrize("suffix", ["#access_token=x", "#continue?%2574oken=x", "#access_token=x?state=y"])
async def test_credential_fragments_follow_public_url_normalization(backend, suffix):
    from local_crawler.page_privacy import public_url

    public, watch, read = backend
    url = URL + suffix + "-private-marker"
    clean = public_url(url)
    read.return_value = replace(GOOD, url=clean, final_url=clean)
    monitor = await watch("create", {"config": dict(CONFIG, targets=[{"type": "scrape", "url": url}])})
    assert monitor["monitor"]["targets"][0]["url"] == clean
    assert "private-marker" not in str(await public("compare", {"url": url}))
    assert read.await_args.args[0] == clean


def test_application_hash_routes_and_ordinary_fragments_are_distinct():
    from local_crawler.page_privacy import redact_urls

    assert "private-marker" not in redact_urls(URL + "#access_token=private-marker?state=ok")
    assert "private-marker" not in redact_urls(URL + "#/route?access_token=private-marker")
    assert redact_urls(URL + "#how-to-use-a-token") == URL + "#how-to-use-a-token"


@pytest.mark.parametrize("operation,field", [("list", "monitors"), ("checks", "checks")])
async def test_local_result_size_includes_the_whole_list_and_its_envelope(backend, operation, field):
    import json

    from local_crawler.monitor_tools import MonitorProblem

    _, watch, _ = backend
    args = {}
    mid = (await watch("create", {"config": CONFIG}))["monitor"]["id"]
    if operation == "list":
        await watch("create", {"config": dict(CONFIG, name="두 번째 공고")})
    else:
        args["monitor_id"] = mid
        await watch("run", args)
        await watch("run", args)
    full = await watch(operation, args)
    assert len(full[field]) == 2
    # The same controller budget fits a compact JSON object with one "check" value.
    capacity = len(json.dumps(full, ensure_ascii=False, separators=(",", ":")).encode()) - len(b'{"check":}')
    assert await watch(operation, args, detail_bytes=capacity) == full
    with pytest.raises(MonitorProblem) as error:
        await watch(operation, args, detail_bytes=capacity - 1)
    assert error.value.status_code == 413 and "개수" in str(error.value)
    assert URL not in str(error.value)
    for offset in (0, 1):
        page = await watch(operation, dict(args, limit=1, offset=offset), detail_bytes=capacity - 1)
        assert page[field] == [full[field][offset]]


async def test_signed_child_is_rediscovered_before_each_visit(backend):
    _, watch, read = backend
    config = dict(CONFIG, targets=[{"type": "crawl", "url": URL, "crawlOptions": {"limit": 3}}])
    mid = (await watch("create", {"config": config}))["monitor"]["id"]
    for i, state in enumerate(("new", "same", "same")):
        child = URL + f"/file?token=temporary-{i}"
        read.reset_mock()
        read.side_effect = [replace(GOOD, links=(child,)), replace(GOOD, url=child, final_url=child)]
        result = (await watch("run", {"monitor_id": mid}))["check"]
        assert [c.args[0] for c in read.await_args_list] == [URL, child]
        assert result["summary"][state] == 2
        detail = await watch("check", {"monitor_id": mid, "check_id": result["id"]})
        assert "temporary-" not in str(detail)


async def test_repeat_public_read_is_fresh_unstored_and_only_after_a_change(backend, monkeypatch):
    monkeypatch.setattr("local_crawler.page_tracking._REPEAT_DELAY", 0)
    public, _, read = backend
    sample = replace(GOOD, markdown="이슬\n아침")
    read.side_effect = [GOOD, GOOD, sample, replace(GOOD, markdown="노을\n저녁"), sample]
    for status, count in (("new", 1), ("same", 2), ("same", 4), ("same", 5)):
        result = (await public("compare", {"url": URL}))["changeTracking"]
        assert result["changeStatus"] == status and read.await_count == count
        if count == 4:
            assert result["unstable"] and "읽을 때마다" in result["warning"]
            assert result["ignored"] and result["diff"]["text"] == ""
    assert all(not args.args[1].store and not args.args[1].max_age_seconds for args in read.await_args_list)


@pytest.mark.parametrize("extra", [
    replace(GOOD, final_url=URL + "/login"), replace(GOOD, title="Sign in"), replace(GOOD, private=True), TimeoutError(),
])
async def test_failed_public_repeat_leaves_first_change(backend, monkeypatch, extra):
    monkeypatch.setattr("local_crawler.page_tracking._REPEAT_DELAY", 0)
    public, _, read = backend
    read.side_effect = [GOOD, replace(GOOD, markdown="완료"), extra]
    await public("compare", {"url": URL})
    result = (await public("compare", {"url": URL}))["changeTracking"]
    assert read.await_count == 3 and result["changeStatus"] == "changed"
    assert "+완료" in result["diff"]["text"] and not result.get("unstable")


async def test_cancel_public_repeat_does_not_store_first(backend, monkeypatch):
    import asyncio

    monkeypatch.setattr("local_crawler.page_tracking._REPEAT_DELAY", 0)
    public, _, read = backend
    await public("compare", {"url": URL})
    started = asyncio.Event()

    async def read_page(*args):
        if read.await_count == 2:
            return replace(GOOD, markdown="취소할 내용")
        started.set()
        await asyncio.Future()

    read.side_effect = read_page
    task = asyncio.create_task(public("compare", {"url": URL}))
    try:
        await asyncio.wait_for(started.wait(), 5)
    finally:
        task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    read.side_effect = None
    result = (await public("compare", {"url": URL}))["changeTracking"]
    assert result["changeStatus"] == "same"
