"""Bounded, one-process command line interfaces for public pages, private logins and monitors."""

from __future__ import annotations

import argparse
import asyncio
from contextlib import AsyncExitStack, contextmanager
import json
import os
from pathlib import Path
from queue import SimpleQueue
import sys
from threading import Thread

from .request_json import parse_json

COMMANDS = ("page", "login", "monitor")
_LIMIT = 65536


class _Usage(ValueError):
    pass


class CommandParser(argparse.ArgumentParser):
    def error(self, message):
        # An invalid argument can contain a URL, password, file name or an entire command.
        if any(name in sys.argv[1:] for name in COMMANDS):
            self.exit(2, "명령과 입력 항목을 확인해 주세요. 사용법은 --help로 볼 수 있습니다.\n")
        super().error(message)


def add_commands(commands):
    def group(name, help_text):
        parser = commands.add_parser(name, help=help_text, description=help_text)
        return parser.add_subparsers(dest="operation", required=True)

    page = group("page", "공개 페이지를 읽거나 최근 사본과 비교합니다.")
    for name, title in (("read", "한 번 읽기"), ("session", "한 줄에 하나씩 JSON 작업을 보내며 화면 이어 보기")):
        parser = page.add_parser(name, help=title, allow_abbrev=False)
        parser.add_argument("url", help="공개 웹페이지 주소")
        parser.add_argument("--actions", metavar="FILE",
                            help="UTF-8 JSON 작업 목록 파일" + (" 또는 표준 입력(-)" if name == "read" else ""))
        parser.add_argument("--allow-writes", action="store_true", help="첫 요청에서만 같은 사이트로 쓰는 요청을 허용합니다.")
        parser.add_argument("--mobile", action="store_true", help="휴대전화 화면으로 봅니다.")
        parser.add_argument("--no-frames", dest="include_frames", action="store_false", help="내장 문서를 제외합니다.")
    compare = page.add_parser("compare", help="같은 주소와 이름으로 읽은 최근 공개 사본과 비교")
    compare.add_argument("url")
    compare.add_argument("--tag", help="비교할 기록의 이름")
    compare.add_argument("--mode", choices=("git-diff", "json"), action="append", help="비교 결과 형식, 여러 번 지정 가능")

    login = group("login", "이 컴퓨터에서만 로그인하고 읽습니다. 암호는 별도 로그인 창에 직접 입력하세요.")
    login.add_parser("list", help="저장된 로그인 목록")
    create = login.add_parser("add", help="별도 창에서 직접 로그인하고 저장")
    create.add_argument("url")
    create.add_argument("--name", required=True, help="구별할 이름")
    login.add_parser("delete", help="저장된 로그인 삭제").add_argument("profile_id")
    read = login.add_parser("read", help="같은 사이트의 본문과 로그인 안내를 터미널에만 표시")
    read.add_argument("profile_id")
    read.add_argument("url")

    monitors = group("monitor", "공개 페이지 확인 일정을 관리합니다. 시간대를 생략하면 이 PC의 시간대를 씁니다. 자동 확인은 일반 서버 실행 중에 작동합니다.")
    for name, title in (("list", "목록"), ("get", "설정 보기"), ("create", "예약 추가"), ("update", "설정 변경"),
                        ("delete", "예약 삭제"), ("pause", "일시 정지"), ("resume", "다시 시작"),
                        ("run", "지금 확인"), ("checks", "확인 기록 목록"), ("check", "기록의 상세 내용")):
        parser = monitors.add_parser(name, help=title, allow_abbrev=False)
        if name not in ("list", "create"):
            parser.add_argument("monitor_id")
        if name in ("create", "update"):
            parser.add_argument("config", help="설정을 담은 UTF-8 JSON 파일 또는 표준 입력(-)")
        if name == "check":
            parser.add_argument("check_id")
            parser.add_argument("--status", choices=("new", "same", "changed", "removed", "error"))
        if name in ("list", "checks", "check"):
            parser.add_argument("--limit", type=int, help="가져올 개수")
            parser.add_argument("--offset", type=int, help="건너뛸 개수")


def _print(result):
    print(json.dumps(result, ensure_ascii=False, allow_nan=False, separators=(",", ":")), flush=True)


def _decode(data):
    if isinstance(data, str):
        data = data.encode("utf-8")
    if len(data) > _LIMIT:
        raise _Usage("입력은 64KiB까지 가능합니다.")
    return data.decode("utf-8-sig")


def _input(path, expected):
    if path == "-":
        data = getattr(sys.stdin, "buffer", sys.stdin).read(_LIMIT + 1)
    else:
        with Path(path).open("rb") as file:
            data = file.read(_LIMIT + 1)
    try:
        result = parse_json(_decode(data))
    except ValueError:
        raise _Usage("64KiB 이내의 올바른 UTF-8 JSON을 입력해 주세요.") from None
    if not isinstance(result, expected):
        raise _Usage("작업은 JSON 목록으로, 설정은 JSON 객체로 입력해 주세요.")
    return result


@contextmanager
def _lines():
    """Read only on demand. A stalled terminal must not delay expiry or lock stdin at interpreter exit."""
    loop = asyncio.get_running_loop()
    requests = SimpleQueue()
    original = sys.stdin
    try:
        stream = open(os.dup(original.fileno()), "rb")
    except (AttributeError, OSError):
        stream = original  # In-memory or embedded console.

    def deliver(future, data):
        if not future.done():
            future.set_result(data)

    def reader():
        try:
            while (future := requests.get()) is not None:
                try:
                    data = stream.readline(_LIMIT + 1)
                except (OSError, ValueError):
                    data = None
                try:
                    loop.call_soon_threadsafe(deliver, future, data)
                except RuntimeError:
                    break  # The command exited while the console was waiting for a line.
        finally:
            if stream is not original:
                stream.close()

    async def receive(seconds, check=None):
        async with asyncio.timeout(seconds):
            future = loop.create_future()
            requests.put(future)
            if check:
                while not future.done():
                    await check()
                    await asyncio.wait([future], timeout=0.5)
            data = await future
            if data is None:
                raise _Usage("표준 입력을 읽을 수 없습니다.")
            return _decode(data).strip()

    thread = Thread(target=reader, daemon=True)
    thread.start()
    try:
        yield receive
    finally:
        requests.put(None)
        thread.join(timeout=0.1)


async def _session(controller, params):
    from .page_interaction import fields

    result = await controller.call("open", params)
    key = {"session_id": result["session_id"]}
    try:
        with _lines() as receive:
            while True:
                _print(result)
                if result.get("closed"):
                    return
                line = await receive(result["expires_in"])
                if not line:
                    return
                try:
                    command = parse_json(line)
                except ValueError:
                    raise _Usage("한 줄에 JSON 작업을 하나씩 입력해 주세요.") from None
                if command == {"close": True} and command["close"] is True:
                    return
                fields(command, ("actions",), ("allow_writes", "seconds"))
                result = await controller.call("act", command | key)
    finally:
        await controller.call("close", key)


async def _login(controller, args):
    if args.operation != "add":
        params = {k: getattr(args, k) for k in ("profile_id", "url") if hasattr(args, k)}
        return await controller.call("login_" + args.operation, params)

    attempt = await controller.call("login_open", {"url": args.url, "name": args.name})

    async def check():
        status = await controller.call("login_status", attempt)
        if status["state"] != "open":
            raise _Usage("로그인 창이 닫혔거나 제한 시간이 지났습니다.")

    try:
        await check()
        print("별도 창에서 로그인한 뒤 여기에 저장을 입력하세요. 다른 입력은 취소됩니다.", file=sys.stderr, flush=True)
        with _lines() as receive:
            if await receive(600, check) == "저장":
                return await controller.call("login_finish", attempt)
    except BaseException:
        await controller.call("login_cancel", attempt)
        raise
    return await controller.call("login_cancel", attempt)


async def _monitor(controller, args):
    op = args.operation
    params = {k: getattr(args, k) for k in ("monitor_id", "check_id", "status", "limit", "offset")
              if getattr(args, k, None) is not None}
    if op in ("create", "update"):
        params["config"] = _input(args.config, dict)
    if op in ("pause", "resume"):
        params["config"] = {"status": "paused" if op == "pause" else "active"}
        op = "update"
    return await controller.call(op, params)


async def _run(args, settings, service_factory):
    from .monitor_tools import monitors
    from .page_tools import LocalPages, pages

    async with AsyncExitStack() as close:
        if args.command == "login":
            if args.operation in ("add", "read") and not (sys.stdin.isatty() and sys.stdout.isatty()):
                raise _Usage("로그인과 비공개 본문 읽기는 대화형 터미널에서만 가능합니다.")
            local = LocalPages(settings)
            close.push_async_callback(local.aclose)
            _print(await _login(local, args))
            return
        service = service_factory(settings, allow_local_files=False)
        close.push_async_callback(service.aclose)
        if args.command == "monitor":
            controller = monitors(service)
            close.push_async_callback(controller.aclose)
            _print(await _monitor(controller, args))
            return
        controller = pages(service)
        params = {"url": args.url}
        if args.operation == "compare":
            if args.tag is not None:
                params["tag"] = args.tag
            if args.mode:
                params["modes"] = args.mode
        else:
            if args.operation == "session" and args.actions == "-":
                raise _Usage("이어서 작업할 때는 첫 작업 목록을 파일로 지정해 주세요.")
            params.update(mobile=args.mobile, include_frames=args.include_frames, allow_writes=args.allow_writes)
            if args.actions:
                params["actions"] = _input(args.actions, list)
            if args.operation == "session":
                await _session(controller, params)
                return
        _print(await controller.call(args.operation, params))


def run_command(args, settings, service_factory):
    from .monitor_tools import MonitorProblem
    from .page_interaction import PageProblem

    try:
        asyncio.run(_run(args, settings, service_factory))
    except KeyboardInterrupt:
        print("중단했습니다.", file=sys.stderr)
        raise SystemExit(130) from None
    except TimeoutError:
        raise _Usage("입력 시간이 지났습니다. 다시 시작해 주세요.") from None
    except (_Usage, PageProblem, MonitorProblem):
        raise
    except (UnicodeError, OSError):
        raise _Usage("파일이나 터미널에서 UTF-8 입력과 출력을 확인해 주세요.") from None
    except Exception:
        raise _Usage("작업을 마치지 못했습니다. 입력과 프로그램 설정을 확인해 주세요.") from None
