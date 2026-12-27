"""Local-only interfaces. These tests cannot open a listener, browser or production store."""

from __future__ import annotations

import asyncio
import io
import json
import sys
from threading import Event
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from local_crawler import server
from local_crawler.config import Settings


URL = "https://study.example.org/library"


class Terminal(io.StringIO):
    def isatty(self):
        return True


@pytest.fixture
def cli(tmp_path, monkeypatch, capsys):
    from local_crawler import monitor_tools, page_tools

    page, login, monitor = (SimpleNamespace(call=AsyncMock(), aclose=AsyncMock()) for _ in range(3))
    service = SimpleNamespace(aclose=AsyncMock())
    settings = Settings(db_path=tmp_path / "public.db")
    factory = Mock(return_value=service)
    monkeypatch.setattr(server.Settings, "from_env", lambda: settings)
    monkeypatch.setattr(server, "CrawlerService", factory)
    monkeypatch.setattr(page_tools, "pages", lambda s: page)
    monkeypatch.setattr(page_tools, "LocalPages", lambda s: login)
    monkeypatch.setattr(monitor_tools, "monitors", lambda s: monitor)

    def run(*argv, stream="", tty=False, failure=False):
        monkeypatch.setattr(sys, "argv", ["local-crawler", *argv])
        monkeypatch.setattr(sys, "stdin", (Terminal if tty else io.StringIO)(stream))
        if tty:
            monkeypatch.setattr(sys.stdout, "isatty", lambda: True)
        if failure:
            with pytest.raises(SystemExit) as error:
                server.main()
            assert error.value.code
        else:
            server.main()
        captured = capsys.readouterr()
        if failure:
            assert not captured.out and "canary" not in captured.err
            assert any("가" <= ch <= "힣" for ch in captured.err)
            return captured.err
        return [json.loads(line) for line in captured.out.splitlines() if line.strip()]

    return SimpleNamespace(run=run, page=page, login=login, monitor=monitor, service=service, factory=factory)


def test_page_read_and_compare(cli, tmp_path):
    cli.page.call.return_value = {"private": False, "markdown": "공개 본문"}
    action = {"type": "click", "selector": "#join"}
    path = tmp_path / "단계.json"
    path.write_text(json.dumps([action]), encoding="utf-8-sig")
    assert cli.run("page", "read", URL, "--actions", str(path), "--allow-writes", "--mobile", "--no-frames") == [
        {"private": False, "markdown": "공개 본문"}]
    cli.page.call.assert_awaited_once_with("read", {"url": URL, "actions": [action], "allow_writes": True,
                                                   "mobile": True, "include_frames": False})
    cli.run("page", "compare", URL, "--tag", "회차", "--mode", "git-diff")
    cli.page.call.assert_awaited_with("compare", {"url": URL, "tag": "회차", "modes": ["git-diff"]})
    assert cli.service.aclose.await_count == 2
    cli.login.call.assert_not_called()


@pytest.mark.parametrize("text", [
    '{"password":"canary"}', '[{"type":"wait","type":"canary"}]', '[NaN]', '[1e9999]',
    '["canary"' + " " * 65536 + "]", '["canary"', "[" * 1000 + "]" * 1000,
], ids=["object", "duplicate", "nan", "overflow", "too_long", "unfinished", "depth"])
def test_bad_input_never_opens_a_tab(cli, text):
    cli.run("page", "read", URL, "--actions", "-", stream=text, failure=True)
    cli.page.call.assert_not_awaited()


def test_session_resets_permission_and_closes_once(cli):
    opened = {"session_id": "one", "expires_in": 120, "closed": "", "elements": []}
    cli.page.call.side_effect = [opened, dict(opened, markdown="다음 화면"), {"closed": True}]
    data = cli.run("page", "session", URL, "--allow-writes",
                   stream='{"actions":[{"type":"click","ref":"e12"}]}\n{"close":true}\n')
    assert data[0] == opened and data[1]["markdown"] == "다음 화면"
    first, second, last = [c.args for c in cli.page.call.await_args_list]
    assert first[0] == "open" and first[1]["allow_writes"]
    assert second[0] == "act" and second[1]["session_id"] == "one"
    assert second[1]["actions"][0]["ref"] == "e12" and not second[1].get("allow_writes")
    assert last == ("close", {"session_id": "one"})
    cli.service.aclose.assert_awaited_once()


def test_session_finally_closes_after_bad_frame(cli, monkeypatch, capsys):
    cli.page.call.side_effect = [{"session_id": "one", "expires_in": 120}, {"closed": True}]
    monkeypatch.setattr(sys, "argv", ["local-crawler", "page", "session", URL])
    monkeypatch.setattr(sys, "stdin", io.StringIO('{"session_id":"other-canary", "actions":[]}\n'))
    with pytest.raises(SystemExit):
        server.main()
    out = capsys.readouterr()
    assert "canary" not in out.err + out.out
    cli.page.call.assert_awaited_with("close", {"session_id": "one"})
    cli.service.aclose.assert_awaited_once()


def test_add_login_waits_for_manual_confirmation(cli):
    async def call(op, args):
        await asyncio.sleep(0)
        return {"login_open": {"attempt_id": "one"}, "login_status": {"state": "open"},
                "login_finish": {"profile": {"id": "p"}}}[op]

    cli.login.call.side_effect = call
    assert cli.run("login", "add", URL, "--name", "도서관", stream="저장\n", tty=True) == [{"profile": {"id": "p"}}]
    assert cli.login.call.await_args_list[0].args == ("login_open", {"url": URL, "name": "도서관"})
    cli.login.call.assert_awaited_with("login_finish", {"attempt_id": "one"})
    cli.login.aclose.assert_awaited_once()
    cli.factory.assert_not_called()


def test_login_cancel_and_no_private_export(cli):
    cli.login.call.side_effect = lambda op, params: {
        "login_open": {"attempt_id": "one"}, "login_status": {"state": "open"}, "login_cancel": {"cancelled": True},
        "login_read": {"private": True, "markdown": "비공개 본문", "warning": "다시 로그인"},
        "login_list": {"available": True}, "login_delete": {"deleted": True},
    }[op]
    cli.run("login", "read", "p", URL, failure=True)
    cli.login.call.assert_not_called()
    cli.run("login", "add", URL, "--name", "도서관", stream="아니요\n", tty=True)
    cli.login.call.assert_awaited_with("login_cancel", {"attempt_id": "one"})
    cli.run("login", "list")
    cli.login.call.assert_awaited_with("login_list", {})
    assert cli.run("login", "read", "p", URL, tty=True) == [{"private": True, "markdown": "비공개 본문", "warning": "다시 로그인"}]
    cli.login.call.assert_awaited_with("login_read", {"profile_id": "p", "url": URL})
    cli.run("login", "delete", "p")
    cli.login.call.assert_awaited_with("login_delete", {"profile_id": "p"})
    cli.factory.assert_not_called()
    cli.page.call.assert_not_called()


def test_monitor_cli_uses_public_controller_and_releases_it(cli):
    cli.monitor.call.return_value = {"monitor": {"name": "서식"}}
    raw = '{"name":"서식","schedule":{"text":"매일 9시"}}'
    assert cli.run("monitor", "create", "-", stream=raw)[0]["monitor"]["name"] == "서식"
    cli.monitor.call.assert_awaited_with("create", {"config": json.loads(raw)})
    cli.run("monitor", "pause", "one")
    cli.monitor.call.assert_awaited_with("update", {"monitor_id": "one", "config": {"status": "paused"}})
    cli.run("monitor", "resume", "one")
    cli.monitor.call.assert_awaited_with("update", {"monitor_id": "one", "config": {"status": "active"}})
    cli.run("monitor", "check", "one", "two", "--offset", "3", "--limit", "4", "--status", "changed")
    cli.monitor.call.assert_awaited_with("check", {"monitor_id": "one", "check_id": "two",
                                                 "limit": 4, "offset": 3, "status": "changed"})
    for action in ("run", "get", "delete"):
        cli.run("monitor", action, "one")
        cli.monitor.call.assert_awaited_with(action, {"monitor_id": "one"})
    assert cli.monitor.aclose.await_count == cli.service.aclose.await_count == 7
    cli.login.call.assert_not_awaited()


@pytest.mark.parametrize("arguments", [
    ("page", "session", URL, "--actions", "-"),
    ("page", "read", URL, "--allow-writ"),
    ("login", "add", URL, "--name", "canary"),
    ("login", "add", URL, "--name", "기관", "--password", "canary"),
    ("monitor", "list", "--limit", "canary"),
    ("monitor", "create", "-"),
    ("page", "read", URL, "--actions", "missing-canary-file"),
])
def test_rejected_input_does_not_leak_or_dispatch(cli, arguments):
    cli.run(*arguments, stream="[]", failure=True)
    for controller in (cli.page, cli.login, cli.monitor):
        controller.call.assert_not_awaited()


def test_failed_login_request_is_cancelled(cli):
    responses = {"login_open": {"attempt_id": "k"}, "login_status": {"state": "timed_out"},
                 "login_cancel": {"cancelled": False}}
    cli.login.call.side_effect = lambda op, p: responses[op]
    cli.run("login", "add", URL, "--name", "기관", tty=True, stream="저장\n", failure=True)
    cli.login.call.assert_awaited_with("login_cancel", {"attempt_id": "k"})
    cli.login.aclose.assert_awaited_once()


async def test_blocked_console_does_not_hold_session_after_expiration(monkeypatch):
    from local_crawler.page_cli import _session

    release = Event()

    class Console:
        @staticmethod
        def readline(limit):
            release.wait(5)
            return ""

    monkeypatch.setattr(sys, "stdin", Console())
    mock = AsyncMock(side_effect=[{"session_id": "x", "expires_in": 0.03}, {"closed": True}])
    try:
        started = asyncio.get_running_loop().time()
        with pytest.raises(TimeoutError):
            await _session(SimpleNamespace(call=mock), {"url": URL})
        assert asyncio.get_running_loop().time() - started < 2
        mock.assert_awaited_with("close", {"session_id": "x"})
    finally:
        release.set()


async def test_utf8_lines_keep_the_second_command(tmp_path, monkeypatch):
    from local_crawler.page_cli import _lines

    path = tmp_path / "입력"
    path.write_bytes("첫째\r\n둘째\n".encode())
    with path.open(encoding="utf-8") as source:
        monkeypatch.setattr(sys, "stdin", source)
        with _lines() as receive:
            assert await receive(3) == "첫째"
            assert await receive(3) == "둘째"
            assert await receive(3) == ""
        assert not source.closed


def test_cli_shares_configuration_and_compares_synthetic_reads(tmp_path, monkeypatch, capsys):
    from extraction_server import synthetic_service
    from page_fixture import install_browser_fixture

    settings = Settings(db_path=tmp_path / "archive.db", document_root=tmp_path)
    source = SimpleNamespace(url="http://127.0.0.1:1/v1", pages={}, visits=[])
    created = []

    def service_factory(config, *, allow_local_files):
        assert config is settings and allow_local_files is False
        service = synthetic_service(tmp_path, source, enabled=False)
        service.allow_local_files = False
        install_browser_fixture(service)
        created.append(service)
        return service

    monkeypatch.setattr(server.Settings, "from_env", lambda: settings)
    monkeypatch.setattr(server, "CrawlerService", service_factory)

    def invoke(*args, stdin=""):
        monkeypatch.setattr(sys, "argv", ["local-crawler", *args])
        monkeypatch.setattr(sys, "stdin", io.StringIO(stdin))
        server.main()
        assert created[-1]._pages.closed
        return [json.loads(line) for line in capsys.readouterr().out.splitlines()]

    first, second = invoke("page", "session", "https://books.example/screen",
                            stdin='{"actions":[{"type":"click","ref":"e2"}]}\n{"close":true}\n')
    assert first["session_id"] == second["session_id"]
    assert "첫 화면" in first["markdown"] and "둘째 화면" in second["markdown"]

    source.pages["/library"] = "<main><h1>도서관</h1><p>" + "화요일에 엽니다. " * 50 + "</p></main>"
    for status in ("new", "same"):
        (result,) = invoke("page", "compare", URL)
        assert result["changeTracking"]["changeStatus"] == status

    config = {"name": "이번 주", "targets": [{"type": "scrape", "url": URL}],
              "schedule": {"text": "매일 9시", "timezone": "Asia/Seoul"}}
    (saved,) = invoke("monitor", "create", "-", stdin=json.dumps(config))
    mid = saved["monitor"]["id"]
    (first_check,) = invoke("monitor", "run", mid)
    assert first_check["check"]["summary"]["new"] == 1
    (detail,) = invoke("monitor", "check", mid, first_check["check"]["id"])
    assert detail["check"]["pages"][0]["url"] == URL
    (deleted,) = invoke("monitor", "delete", mid)
    assert deleted["deleted"]
    assert all(s._monitor_controller.closed for s in created if hasattr(s, "_monitor_controller"))
    assert source.visits == ["/library"] * 3
