"""A pinned public tunnel runtime, owned as one Windows process tree.

Connection secrets enter only the new child environment. Neither an existing
daemon nor operational configuration is discovered or controlled here.
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
from pathlib import Path
import secrets
import sys
from urllib.parse import urlsplit

import httpx


def runtime_manifest():
    return json.loads((Path(__file__).parents[1] / "windows_tunnel_runtime.json").read_text(encoding="utf-8"))


def verify_runtime(directory: Path):
    directory = Path(directory).absolute()
    for current in [*reversed(directory.parents), directory]:
        if current.is_symlink() or (hasattr(current, "is_junction") and current.is_junction()):
            raise ValueError("터널 실행 파일의 설치 경로를 확인하세요.")
    for name, expected in runtime_manifest()["binaries"].items():
        path = directory / name
        if not path.is_file() or path.is_symlink():
            raise ValueError("터널 실행 파일의 무결성을 확인할 수 없습니다.")
        with path.open("rb") as stream:
            actual = hashlib.file_digest(stream, "sha256").hexdigest()
        if actual != expected:
            raise ValueError("터널 실행 파일의 무결성을 확인할 수 없습니다.")
    return directory / "tunnel-client.exe"


def bundled_runtime():
    if not getattr(sys, "frozen", False):
        raise ValueError("공유 연결은 검증된 Windows 앱 배포본에서 실행하세요.")
    return Path(sys.executable).parent / "_internal/tunnel-runtime"


def tunnel_command(directory: Path, settings, bearer_token: str, backend_port: int,
                   health_file: Path):
    executable = verify_runtime(directory)
    if type(backend_port) is not int or not 1 <= backend_port <= 65535:
        raise ValueError("앱 서버 주소를 확인하세요.")
    if not isinstance(bearer_token, str) or not 32 <= len(bearer_token) <= 4096 or any(
            not 33 <= ord(c) <= 126 for c in bearer_token):
        raise ValueError("앱 서버 인증 설정을 확인하세요.")
    keep = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "LOCALAPPDATA", "APPDATA", "USERPROFILE",
            "PROGRAMDATA", "PROGRAMFILES", "PROGRAMFILES(X86)", "COMSPEC", "PATHEXT"}
    env = {key: value for key, value in os.environ.items() if key.upper() in keep}
    env.update(CONTROL_PLANE_API_KEY=settings.tunnel_api_key,
               CRAWLER_UPSTREAM_AUTHORIZATION="Bearer " + bearer_token, NO_PROXY="127.0.0.1,localhost,::1")
    args = [str(executable), "run", "--control-plane.base-url=https://api.openai.com",
            "--control-plane.api-key=env:CONTROL_PLANE_API_KEY",
            "--control-plane.tunnel-id=" + settings.tunnel_id,
            f"--mcp.server-url=http://127.0.0.1:{backend_port}/mcp/",
            "--mcp.extra-headers=Authorization: env:CRAWLER_UPSTREAM_AUTHORIZATION",
            "--mcp.oauth-discovery=disabled", "--mcp.startup-wait-timeout=10s",
            "--mcp.max-concurrent-requests=4", "--health.listen-addr=127.0.0.1:0",
            "--health.url-file=" + str(health_file), "--allow-remote-ui=false", "--open-web-ui=false",
            "--log.level=error", "--log.format=json", "--log.http-raw-unsafe=false"]
    return args, env


def _health_origin(raw: bytes):
    if not 0 < len(raw) <= 256:
        raise ValueError
    origin = raw.decode("ascii").strip()
    url = urlsplit(origin)
    if (url.scheme != "http" or url.hostname != "127.0.0.1" or url.username or url.password
            or not url.port or url.path not in {"", "/"} or url.query or url.fragment
            or url.netloc != f"127.0.0.1:{url.port}"):
        raise ValueError
    return origin.rstrip("/")


class ManagedTunnel:
    def __init__(self, settings, folder: Path, *, runtime=None, process_factory=None, client=None):
        self.settings, self.folder = settings, folder
        self.runtime = runtime
        self.process_factory = process_factory
        self.process = None
        self.ready = False
        self._client = client
        self._health_file = None

    async def start(self, bearer_token, backend_port, *, timeout=45):
        if self.process is not None:
            raise ValueError("앱 연결은 한 번만 시작합니다.")
        from .owned_process import OwnedProcess
        factory = self.process_factory or OwnedProcess
        self.folder.mkdir(parents=True, exist_ok=True)
        self._health_file = self.folder / ("tunnel-health-" + secrets.token_hex(16) + ".url")
        if self._health_file.exists():
            raise ValueError("앱 연결의 임시 경로를 확인하세요.")
        args, env = tunnel_command(self.runtime or bundled_runtime(), self.settings, bearer_token,
                                   backend_port, self._health_file)
        self.process = factory(args, env=env, cwd=Path(args[0]).parent)
        await asyncio.to_thread(self.process.start)
        try:
            async with asyncio.timeout(timeout):
                while self.is_running():
                    if await self.check_ready():
                        return
                    await asyncio.sleep(.2)
                raise ValueError("앱의 원격 연결이 종료됐습니다. 연결 설정을 확인하세요.")
        except TimeoutError:
            raise ValueError("앱의 원격 연결 준비 시간이 초과됐습니다.") from None

    async def check_ready(self):
        try:
            if not self.is_running() or self._health_file.is_symlink():
                raise ValueError
            with self._health_file.open("rb") as stream:
                origin = _health_origin(stream.read(257))
            client = self._client or httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=2)
            try:
                async with asyncio.timeout(2), client.stream("GET", origin + "/readyz") as response:
                    self.ready = response.status_code == 200 and self.is_running()
            finally:
                if self._client is None:
                    await client.aclose()
        except (httpx.HTTPError, ValueError, OSError):
            self.ready = False
        return self.ready

    def is_running(self):
        return bool(self.process and self.process.is_root_running() and self.process.is_running())

    async def stop(self):
        self.ready = False
        if self.process is None:
            return True
        stopped = await asyncio.to_thread(self.process.stop, timeout=5)
        if stopped:
            if not self.process.close():
                return False
            if self._health_file is not None:
                self._health_file.unlink(missing_ok=True)
        return stopped is True
