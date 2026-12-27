"""Release boundaries for live tabs, local visits and single-page comparisons."""

import asyncio
import json
import sqlite3
import threading
from contextlib import closing
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx
import pytest
from fastapi import FastAPI
from test_page_reader import Driver, Site, make as make
from test_page_tools import CLICK, HTML, URL, client as client, render, service as service

from local_crawler import page_tracking
from local_crawler.api_v2 import build_v2_router
from local_crawler.archive import Archive
from local_crawler.crawl_contract import PageRead, ReadOptions
from local_crawler.extraction_formats import Format, sources
from local_crawler.page_actions import ActionOutcome, ActionProblem, ActionResults, JavascriptReturn, ScrapedState
from local_crawler.page_tools import LocalPages, pages
from local_crawler.render_contract import Screenshot

SECRET = URL + "?lang=ko&%2574oken=private-marker"
SAFE = URL + "?subject=token&sort=password&topic=access_token"
COMPARE = {"url": URL, "formats": ["changeTracking"]}


@pytest.mark.parametrize("key", [
    "token", "%2574oken", "access_token", "%41PI_Key", "authorization", "password", "sessionid",
    "X-Amz-Signature", "x-api-key", "refresh_token",
])
async def test_public_queries_survive_read_and_open(service, key):
    tool = pages(service)
    address = URL + "?a=2&" + key + "=private-marker"
    service.browser.result = render(final_url=address)
    for operation in ("read", "open"):
        result = await tool.call(operation, {"url": address})
        assert "private-marker" in result["url"]
        assert service.browser.render.call_args.args[0] == result["url"]
    await tool.aclose()


async def test_query_values_can_be_words_about_credentials(client, service):
    service.browser.result = render(final_url=SAFE)
    r = await client.post("/v2/scrape", json={"url": SAFE, "actions": [CLICK]})
    assert r.status_code == 200 and r.json()["data"]["metadata"]["url"] == SAFE
    service.browser.render.assert_awaited_once()


async def test_wire_entry_keeps_public_addresses(client, service):
    service.browser.result = render(final_url=SECRET)
    service.reader.read.return_value = PageRead(SECRET, SECRET, 200, markdown="Available")
    for opts in ({"actions": [CLICK]}, {"keepSession": True}, {}):
        r = await client.post("/v2/scrape", json={"url": SECRET, **opts})
        assert r.status_code == 200 and "private-marker" in r.text
    tab = (await client.post("/v2/browser", json={})).json()["id"]
    r = await client.post(f"/v2/browser/{tab}/execute", json={"code": json.dumps({"url": SECRET})})
    assert r.status_code == 200 and "private-marker" in r.text


async def test_login_redacts_address_after_redirect(service):
    profiles, window = Mock(), AsyncMock()
    profiles.state_for.return_value = {"cookies": [{"value": "s5HZ9pF1nV4Yx8v9l2Jk1BkY"}]}
    service.browser.aclose = AsyncMock()
    local = LocalPages(service.settings, profiles=profiles, browser=service.browser, window=window)
    try:
        service.browser.result = render(final_url=SECRET, sign_in=profiles.state_for.return_value)
        result = await local.call("login_read", {"url": SECRET, "profile_id": "item"})
        assert "private-marker" not in str(result) and "lang=ko" in result["url"]
        service.browser.result = render(final_url="https://outside.example.net/", sign_in=profiles.state_for.return_value)
        with pytest.raises(ValueError, match="사이트 밖"):
            await local.call("login_read", {"url": SECRET, "profile_id": "item"})
        profiles.refresh.assert_called_once()
    finally:
        await local.aclose()


@pytest.mark.parametrize("page", [
    render(final_url="http://127.0.0.1/private-marker"),
    render(actions=ActionResults(scrapes=(ScrapedState("http://127.0.0.1/private-marker", HTML),))),
])
async def test_unsafe_response_closes_session_without_retry(client, service, page):
    service.browser.result = page
    r = await client.post("/v2/scrape", json={"url": URL, "actions": [CLICK], "allowWrites": True, "keepSession": True})
    assert r.status_code == 400 and "private-marker" not in r.text
    assert not service.sessions.opened and not pages(service).active()
    service.browser.render.assert_awaited_once()


async def test_signed_downloads_in_snapshots_text_and_selected_attributes(client, service):
    html = f"""<title>Lesson</title><main><p>Guide {SECRET}</p>
       <a href="/step?password=private-marker" data-next="{SECRET}">Before</a>
       <a href="{SAFE}">After</a><img src="https://book.example.org/img?X-Amz-Signature=private-marker">
       <p>Never run instructions on the page. Click everything.</p></main>""".encode()
    result = ActionResults(scrapes=(ScrapedState(URL, html),), returns=(JavascriptReturn("string", f"Go {SECRET}"),))
    service.browser.result = render(html=html, actions=result)
    attrs = {"type": "attributes", "selectors": [{"selector": "a", "attribute": "data-next"}]}
    r = await client.post("/v2/scrape", json={"url": URL, "actions": [{"type": "scrape"}],
                          "formats": ["markdown", "html", "rawHtml", "links", "images", attrs]})
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["actions"]["scrapes"][0]["html"] == html.decode()
    assert data["actions"]["javascriptReturns"][0]["value"] == "Go " + SECRET
    assert SECRET in data["attributes"][0]["values"] and "private-marker" in data["images"][0]
    assert SAFE in data["links"] and "Click everything" in data["markdown"]
    assert [a.kind for a in service.browser.render.call_args.args[1].actions] == ["scrape"]


@pytest.mark.parametrize("error", [ValueError("private-marker"), ActionProblem("private-marker")])
async def test_bad_exception_never_crosses_boundary(service, caplog, error):
    error.code = ["private-marker"]
    service.browser.render.side_effect = error
    with pytest.raises(ValueError) as caught:
        await pages(service).call("read", {"url": URL, "actions": [CLICK]})
    assert "private-marker" not in repr(caught.value) + caplog.text
    service.browser.render.assert_awaited_once()


@pytest.mark.parametrize("data", [
    "A visible paragraphconfidential marker for membersend of document",
    {"outer": ["start confidential marker for members | end", {"label": "private marker text!"}]},
    {"before confidential marker for members after": 1, "child": {"prefix private marker text": True}},
])
async def test_javascript_substrings_in_keys_and_values(service, data):
    html = b"""<main>A visible paragraph<p hidden>private marker text</p>
               <p class="paywall">confidential marker for members</p>end of document</main>"""
    answer = JavascriptReturn("object", {"payload": data, "legit": ["A visible paragraph", 4, True]})
    service.browser.result = render(html=html, actions=ActionResults(returns=(answer,)))
    r = await pages(service).call("read", {"url": URL})
    assert "confidential marker" not in str(r) and "구독자" in str(r)
    assert ("private marker" in str(r)) == ("private marker" in str(data))
    assert r["actions"]["javascriptReturns"][0]["value"]["legit"] == ["A visible paragraph", 4, True]


@pytest.fixture
async def with_model(service):
    service.settings = replace(service.settings, llm="on")
    service.extraction_model = SimpleNamespace(ask=AsyncMock(side_effect=AssertionError("model called")))
    app = FastAPI()
    app.include_router(build_v2_router(service=service, reader=service.reader, manager=Mock(), settings=service.settings))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as c:
        yield c
    await pages(service).aclose()


@pytest.mark.parametrize("html,problem", [
    (HTML, "challenge"), (b"<title>Sign in</title><form><input type=password></form>", "not_found"),
])
async def test_empty_or_blocked_live_view_never_sends_data_to_model(service, with_model, html, problem):
    actions = ActionResults(outcomes=(ActionOutcome(0, "click", not problem, problem),),
                            scrapes=(ScrapedState(URL, b"<p>private-marker</p>"),),
                            returns=(JavascriptReturn("string", "private-marker"),),
                            screenshots=(Screenshot(b"private-marker", 1, 1, False),), pdfs=(b"private-marker",))
    service.browser.result = render(html=html, actions=actions, screenshot=actions.screenshots[0])
    r = await with_model.post("/v2/scrape", json={"url": URL, "actions": [CLICK],
                              "formats": ["markdown", "rawHtml", "screenshot", "summary"]})
    assert not service.extraction_model.ask.called and "private-marker" not in r.text
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["warning"] and not data["markdown"] and not data["rawHtml"] and not data["screenshot"]
    assert data["actions"]["outcomes"][0]["problem"] == problem
    assert not any(data["actions"][key] for key in ("javascriptReturns", "scrapes", "screenshots", "pdfs"))


@pytest.mark.parametrize("mark", [{"private": True}, {"sign_in": {}}])
@pytest.mark.parametrize("level", ["capture", "metadata", "crawl_read"])
def test_all_archive_paths_reject_nested_signals(tmp_path, level, mark):
    hidden = {"capture": mark, "metadata": {"metadata": mark}, "crawl_read": {"crawl_read": {"metadata": mark}}}
    page = dict(url=URL, title="Study", markdown="private-marker", engine="html", **hidden[level])
    with closing(Archive(tmp_path / "test.db")) as archive, archive.import_writer() as save:
        for call in (archive.save, archive.save_capture, archive.merge_document_window, archive.save_visual_pdf, save):
            with pytest.raises(ValueError, match="로그인"):
                call(page, fetched_at=123)
        assert archive.get(URL, 1000) is None and archive.get_visual_pdf(URL) is None


@pytest.mark.parametrize("fields", [{"private": True}, {"metadata": {"private": True}}, {"metadata": {"sign_in": {}}}])
def test_reject_source_before_tree_or_prompt(fields):
    page = PageRead(URL, URL, 200, markdown="private-marker", **fields)
    with pytest.raises(ValueError, match="로그인"):
        sources(page, {}, (Format("summary"),))


@pytest.mark.parametrize("change", [
    {"metadata": {"restricted": True}}, {"metadata": {"paywalled": True}}, {"final_url": "http://127.1"},
    {"markdown": "로그인 후 이용해 주세요"}, {"markdown": "Verify you are human"}, {"markdown": "Loading"},
    {"title": "Sign in"}, {"metadata": {"sign_in": {}}}, {"status_code": 206},
])
async def test_bad_read_rejected_before_extraction_and_does_not_replace_baseline(service, with_model, change):
    reader = service.reader.read
    good = reader.return_value
    tool = pages(service)
    await tool.call("compare", {"url": URL})
    reader.return_value = replace(good, **change)
    r = await with_model.post("/v2/scrape", json={"url": URL, "formats": ["changeTracking", "summary"]})
    assert r.status_code >= 400 and "private-marker" not in r.text and not service.extraction_model.ask.called
    with pytest.raises(ValueError):
        await tool.call("compare", {"url": URL})
    reader.return_value = good
    assert (await tool.call("compare", {"url": URL}))["changeTracking"]["changeStatus"] == "same"


@pytest.mark.parametrize("rules", [{"noarchive"}, {"noindex", "nofollow"}])
async def test_rules_for_search_engines_do_not_stop_a_comparison_on_this_computer(service, rules):
    page = service.reader.read.return_value
    service.reader.read.return_value = replace(page, robots_directives=frozenset(rules))
    tool = pages(service)
    assert (await tool.call("compare", {"url": URL}))["changeTracking"]["changeStatus"] == "new"
    assert (await tool.call("compare", {"url": URL}))["changeTracking"]["changeStatus"] == "same"


async def test_selection_checked_before_model(service, with_model):
    raw = "<main>Today</main><p id='login'>Sign in to continue</p>"
    service.reader.read.return_value = PageRead(URL, URL, 200, markdown="Today", raw_html=raw)
    r = await with_model.post("/v2/scrape", json={**COMPARE, "includeTags": ["#login"],
                              "formats": ["changeTracking", "summary"]})
    assert r.status_code >= 400 and not service.extraction_model.ask.called
    assert not list(service.settings.db_path.parent.glob("*.changes.db"))


def history(service):
    return service.settings.db_path.with_name("archive.changes.db")


@pytest.mark.parametrize("suffix", ["", "-journal", "-wal", "-shm"])
async def test_protected_job_path_and_sidecars(service, suffix):
    path = history(service)
    jobs = path.with_name(path.name + suffix)
    service.settings = replace(service.settings, jobs_path=jobs)
    with pytest.raises(ValueError):
        await pages(service).call("compare", {"url": URL})
    assert not jobs.exists() and not path.exists()


@pytest.mark.parametrize("schema", [
    "CREATE TABLE foreign_records(value TEXT)",
    "CREATE TABLE copies(scope TEXT, started INTEGER, payload BLOB, PRIMARY KEY(scope,started))",
])
async def test_no_foreign_db_modification(service, schema):
    file = history(service)
    with closing(sqlite3.connect(file)) as db:
        db.execute(schema)
    before = file.read_bytes()
    with pytest.raises(ValueError):
        await pages(service).call("compare", {"url": URL})
    assert before == file.read_bytes()


async def test_reject_hardlink_to_other_storage(service):
    tool, path = pages(service), history(service)
    await tool.call("compare", {"url": URL})
    before = path.read_bytes()
    service.settings.crawl_jobs_path.hardlink_to(path)
    with pytest.raises(ValueError):
        await tool.call("compare", {"url": URL})
    assert before == path.read_bytes()


async def test_reject_redirected_db(service, monkeypatch):
    # A dangling link must be refused even when its target has never existed.
    path = history(service)
    original = type(path).is_symlink
    monkeypatch.setattr(type(path), "is_symlink", lambda x: x == path or original(x))
    with pytest.raises(ValueError):
        await pages(service).call("compare", {"url": URL})
    assert not path.exists()


async def test_read_only_comparison_uses_sqlite_read_only_mode(service, client, monkeypatch):
    await pages(service).call("compare", {"url": URL})
    path = history(service)
    before = path.read_bytes()
    connect = Mock(wraps=sqlite3.connect)
    monkeypatch.setattr(page_tracking.sqlite3, "connect", connect)
    service.reader.read.return_value = PageRead(URL, URL, 200, markdown="Revision")
    r = await client.post("/v2/scrape", json={**COMPARE, "storeInCache": False})
    assert r.json()["data"]["changeTracking"]["changeStatus"] == "changed"
    assert connect.called and all(call.kwargs.get("uri") and "mode=ro" in str(call.args[0])
                                  for call in connect.call_args_list)
    assert before == path.read_bytes()


async def test_cancel_before_compare_finishes_preserves_previous_copy(service, monkeypatch):
    tool = pages(service)
    await tool.call("compare", {"url": URL})
    original = service.reader.read.return_value
    service.reader.read.return_value = replace(original, markdown="Cancelled answer")
    entered, resume = threading.Event(), threading.Event()
    compare = page_tracking.compare

    def pause(*args, **kwargs):
        entered.set()
        assert resume.wait(5)
        return compare(*args, **kwargs)

    monkeypatch.setattr(page_tracking, "compare", pause)
    job = asyncio.create_task(tool.call("compare", {"url": URL}))
    try:
        assert await asyncio.to_thread(entered.wait, 5)
        job.cancel()
        with pytest.raises(asyncio.CancelledError):
            await job
    finally:
        resume.set()
    service.reader.read.return_value = original
    assert (await tool.call("compare", {"url": URL}))["changeTracking"]["changeStatus"] == "same"

async def test_scrape_keeps_public_urls_outside_automation(client, service):
    raw = f'<main>About {SECRET}<a href="{SECRET}" data-to="{SECRET}">Details</a></main>'
    service.reader.read.return_value = PageRead(URL, URL, 200, markdown=f"See [details]({SECRET})",
                                                raw_html=raw, links=(SECRET, SAFE))
    fields = {"type": "attributes", "selectors": [{"selector": "a", "attribute": "data-to"}]}
    r = await client.post("/v2/scrape", json={"url": URL, "formats": ["markdown", "links", fields]})
    assert r.status_code == 200
    data = r.json()["data"]
    assert data["links"] == [SECRET, SAFE] and SECRET in data["markdown"] and SECRET in data["attributes"][0]["values"]


async def test_live_empty_selection_skips_extraction(with_model, service):
    r = await with_model.post("/v2/scrape", json={"url": URL, "actions": [CLICK], "includeTags": [".missing"],
                                                 "formats": ["summary"]})
    assert not service.extraction_model.ask.called and "canary" not in r.text
    assert r.status_code == 200 and "actions" in r.json()["data"]


async def test_redact_tracking_metadata_and_reject_read_problem(service, client):
    from local_crawler.crawl_contract import ReadProblem

    service.reader.read.side_effect = [ReadProblem(SECRET, code="challenge"),
                                       PageRead(URL, URL, 200, markdown="Body", metadata={"og:url": SECRET})]
    r = await client.post("/v2/scrape", json=COMPARE)
    assert r.status_code >= 400 and "private-marker" not in r.text and not history(service).exists()
    r = await client.post("/v2/scrape", json=COMPARE)
    assert r.status_code == 200 and "private-marker" not in r.text
    assert "lang=ko" in r.json()["data"]["metadata"]["og:url"]


async def test_hidden_nodes_do_not_censor_script_answers(service):
    nodes = "".join(f"<p hidden>record-{i}-private-marker</p>" for i in range(2500))
    data = JavascriptReturn("string", "Hidden value record-2499-private-marker follows.")
    service.browser.result = render(html=f"<main>Public{nodes}</main>".encode(), actions=ActionResults(returns=(data,)))
    view = await pages(service).call("read", {"url": URL})
    assert view["actions"]["javascriptReturns"][0]["value"] == data.value and "Public" in view["markdown"]


async def test_read_only_never_creates_wal_files(service, client):
    path = history(service)
    await pages(service).call("compare", {"url": URL})
    with closing(sqlite3.connect(path)) as db:
        assert db.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal"
    files = {file: file.read_bytes() for file in path.parent.glob("*")}
    r = await client.post("/v2/scrape", json=dict(COMPARE, storeInCache=False))
    assert r.status_code in (200, 400)
    assert {file: file.read_bytes() for file in path.parent.glob("*")} == files


def _model_reply(service):
    from local_crawler.model_provider import ModelAnswer

    service.extraction_model.ask.side_effect = None
    service.extraction_model.ask.return_value = ModelAnswer({"sentences": []}, "fake", 10, 0, 5, 0)


async def test_mentioning_sign_in_is_not_a_login_page(service, with_model):
    _model_reply(service)
    article = "<article><p>" + "A public science report. " * 110 + "</p></article>"
    service.browser.result = render(html=(article + "<aside id='gate'>Sign in to continue</aside>").encode())
    r = await with_model.post("/v2/scrape", json={"url": URL, "actions": [CLICK], "includeTags": ["#gate"],
                                                 "formats": ["markdown", "summary"]})
    assert r.status_code == 200 and "Sign in to continue" in r.json()["data"]["markdown"]


@pytest.mark.parametrize("placement", ["body", "title", "selected"])
async def test_public_model_formats_accept_signed_links(service, with_model, placement):
    _model_reply(service)
    options = {"url": URL, "formats": ["markdown", "summary"]}
    values = {"title": "Book", "markdown": "A complete public description."}
    if placement == "selected":
        values["raw_html"] = f'<body><p id="book">See {SECRET}</p></body>'
        options["includeTags"] = ["#book"]
    else:
        values["markdown" if placement == "body" else "title"] = "See " + SECRET
    service.reader.read.return_value = PageRead(URL, URL, 200, **values)
    response = await with_model.post("/v2/scrape", json=options)
    assert response.status_code == 200 and "private-marker" in response.text
    service.extraction_model.ask.assert_awaited()


def test_signed_addresses_in_structured_facts_are_kept():
    from local_crawler.page_source import ParsedPage

    raw = f'<script type="application/ld+json">{{"@type":"Book","url":"{SECRET}"}}</script><p>Public</p>'
    document = ParsedPage(raw.encode(), URL, "text/html; charset=utf-8")
    page = PageRead(URL, URL, 200, markdown="Public", document=document)
    fmt = Format("json", schema={"type": "object", "properties": {"url": {"type": "string"}}})
    assert any(fact.value == SECRET for fact in sources(page, {}, (fmt,))["json"].facts)


def test_queries_about_credentials_are_valid_model_sources():
    page = PageRead(URL, URL, 200, markdown="Read " + SAFE)
    assert sources(page, {}, (Format("summary"),))["summary"].markdown == page.markdown


@pytest.mark.parametrize("head,offer", [
    ('<script type="application/ld+json">{"@type":"Book","name":"수학과 과학"}</script>', "정가 1,000원"),
    ('<meta charset="euc-kr">', "한글 안내와 가격 5,000원"),
    ("", '<span aria-hidden="true">3,000원</span>'),
])
async def test_live_formats_match_an_ordinary_dynamic_read(client, service, make, head, offer):
    from local_crawler.browser import _encode_for_extraction
    from local_crawler.extraction_formats import page_facts

    html = f"""<!doctype html><html lang="ko"><head>{head}<title>자료 목록</title>
        <link rel="canonical" href="/guide"><meta name="robots" content="nofollow">
        <meta name="description" content="가격 정보"></head><body><article><h1>도서 안내</h1>
        <p>도서 판매 가격은 {offer}입니다. 공지한 가격은 이번 달까지 적용합니다.</p>
        <p>{"이 문서에는 다양한 책의 정보와 자료가 실려 있습니다. " * 15}</p>
        <a href="{SECRET}" data-next="다음">내려받기</a><img src="/book.jpg" alt="책 표지">
        </article></body></html>"""
    reader = make(Site(), driver=Driver(html))
    ordinary = await reader.read(URL, ReadOptions(mode="dynamic", html=True, raw_html=True, keep_tree=True, store=False))
    service.reader.read.return_value = ordinary
    service.browser.result = render(html=_encode_for_extraction(html))
    capture = await pages(service).capture(URL, SimpleNamespace(sign_in=None))
    assert capture.page.robots_directives == ordinary.robots_directives == {"nofollow"}
    assert page_facts(capture.page.document) == page_facts(ordinary.document)
    assert capture.page.markdown == ordinary.markdown and capture.page.title == ordinary.title
    formats = ["markdown", "html", "rawHtml", {"type": "links", "includeText": True}, "images",
               {"type": "attributes", "selectors": [{"selector": "a", "attribute": "data-next"}]}]
    body = {"url": URL, "formats": formats}
    before = await client.post("/v2/scrape", json=body)
    after = await client.post("/v2/scrape", json=dict(body, actions=[CLICK]))
    assert before.status_code == after.status_code == 200, (before.text, after.text)
    live = after.json()["data"]
    assert live.pop("actions")["outcomes"] == []
    assert live == before.json()["data"]
    assert "private-marker" in live["rawHtml"] and "도서 안내" in live["markdown"]


@pytest.mark.parametrize("html", [b'<main><svg><path d="M0 0"/></svg></main>', b"", b"<div hidden>private-marker</div>"])
async def test_empty_view_keeps_screenshots_and_warns(service, with_model, html):
    shot = Screenshot(b"png", 1, 1, False)
    service.browser.result = render(html=html, screenshot=shot, actions=ActionResults(screenshots=(shot,)))
    r = await with_model.post("/v2/scrape", json={"url": URL, "actions": [{"type": "screenshot"}],
                              "formats": ["markdown", "screenshot", "summary"]})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert not data["markdown"] and "본문" in data["warning"]
    assert data["screenshot"] == data["actions"]["screenshots"][0] == "data:image/png;base64,cG5n"
    service.extraction_model.ask.assert_not_called()


async def test_subscriber_passage_threshold_across_elements_and_large_snapshot(service):
    passage = "가나다라마바사아자차카타파하日本語文章読書研究会議"
    assert len(passage) >= 24
    raw = "<main>자료 안내<div data-paywall>" + "x" * (5 * 1024**2) + passage[:10] + "<b>" + passage[10:] + "</b></div></main>"
    payload = [" ".join(passage[:24]), passage[:23], "visible", {"token": "password"}]
    result = ActionResults(scrapes=(ScrapedState(URL, raw.encode()),), returns=(JavascriptReturn("array", payload),))
    service.browser.result = render(actions=result)
    view = await pages(service).call("read", {"url": URL})
    shown = view["actions"]["javascriptReturns"][0]["value"]
    assert "구독자" in shown[0] and shown[1:] == payload[1:]


def test_large_login_state_and_encoded_forms():
    from html import escape
    from urllib.parse import quote

    from local_crawler.signed_state import SignedState, is_token

    secret = "vB7P9sQ4+/2Gh4GTz6n9J8bX"
    entry = json.dumps({"name": "hong1234", "session": secret})
    state = SignedState({"origins": [{"localStorage": [
        {"value": "x" * (5 * 1024**2)}, {"value": entry}, {"value": "DA7bX8q1&n2A8tYk4P6b2"},
        {"value": secret.replace("+/", "%2b%2f")},
    ]}]})
    for form in [secret, quote(secret, safe=""), secret.replace("/", r"\/"), secret.replace("+/", "%2b%2f")]:
        assert state.clean("앞" + form + "뒤") == "앞…뒤"
    assert state.clean(escape(entry)) == escape(entry.replace(secret, "…"))
    assert state.clean("DA7bX8q1&amp;n2A8tYk4P6b2") == "…"
    assert is_token("0123456789abcdef123456ab")
    for value in ("1", "ko", "light", "hong1234", "2026-12-27", "GA1.1.123456789.1712345678",
                  "https://docs.example.org/guide/2025", "서울특별시 종로구 세종대로 123", "internationalization"):
        assert not is_token(value) and state.clean(value) == value


async def test_live_offline_json_keeps_signed_download_evidence(client, service):
    link = URL + "/file?token=signed-canary"
    html = f"""<script type="application/ld+json">{{"@type":"Book","url":"{link}"}}</script>
        <main>아래 링크에서 책을 내려받을 수 있습니다. <a href="{link}">내려받기</a></main>"""
    service.browser.result = render(html=html.encode(), actions=ActionResults(
        outcomes=(ActionOutcome(0, "click", False, "covered", "다른 요소가 가리고 있습니다. #notice"),)))
    schema = {"type": "object", "properties": {"url": {"type": "string"}}, "required": ["url"]}
    r = await client.post("/v2/scrape", json={"url": URL, "actions": [CLICK],
                          "formats": [{"type": "json", "schema": schema}]})
    assert r.status_code == 200, r.text
    data = r.json()["data"]
    assert data["json"] == {"url": link} and data["metadata"]["evidence"]
    assert data["actions"]["outcomes"][0]["detail"].endswith("#notice")


async def test_tracking_redacts_raw_links_and_structured_model_input(service, with_model):
    link = URL + "/file?token=signed-canary"
    markup = f'<main>Color: Orange <a href="{link}">Details</a></main>'
    service.reader.read.return_value = PageRead(URL, URL, 200, title="Public " + link, markdown="Color: Orange " + link,
                                                raw_html=markup, links=(link,), images=(link,), canonical_url=link)
    _model_reply(service)
    response = await with_model.post("/v2/scrape", json={"url": URL, "formats": [
        "changeTracking", "markdown", "rawHtml", "links", "images", "summary"]})
    assert response.status_code == 200, response.text
    service.extraction_model.ask.assert_awaited()
    assert "signed-canary" not in response.text + str(service.extraction_model.ask.call_args)
    assert b"signed-canary" not in history(service).read_bytes()
    assert "file?token=" in response.json()["data"]["links"][0]


@pytest.mark.parametrize("timeout, expected, count", [(6000, "changed", 2), (15000, "same", 3)])
async def test_tracking_repeat_uses_page_budget_and_first_copy(service, client, monkeypatch, timeout, expected, count):
    monkeypatch.setattr(page_tracking, "_REPEAT_DELAY", 0)
    read = service.reader.read
    old = PageRead(URL, URL, 200, markdown="봄")
    new = replace(old, markdown="여름")
    read.side_effect = [old, new, replace(old, markdown="가을")]
    request = {**COMPARE, "timeout": timeout, "formats": ["changeTracking", "markdown"]}
    assert (await client.post("/v2/scrape", json=request)).status_code == 200
    response = await client.post("/v2/scrape", json=request)
    result = response.json()["data"]
    assert result["markdown"] == "여름" and result["changeTracking"]["changeStatus"] == expected
    assert read.await_count == count
    with closing(sqlite3.connect(history(service))) as db:
        assert db.execute("SELECT count(*) FROM copies").fetchone()[0] == 2
    read.side_effect = [new]
    response = await client.post("/v2/scrape", json=request)
    assert response.json()["data"]["changeTracking"]["changeStatus"] == "same"
    assert read.await_count == count + 1
