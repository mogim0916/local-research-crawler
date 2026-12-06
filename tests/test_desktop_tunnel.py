"""No official daemon is run; synthetic files, process and HTTP transport only."""
import hashlib

import httpx
import pytest

from local_crawler.desktop import tunnel
from local_crawler.desktop.profile import ConnectionSettings


@pytest.fixture
def runtime(tmp_path, monkeypatch):
    folder = tmp_path / "public runtime"
    folder.mkdir()
    binaries = {}
    for name in ("tunnel-client.exe", "cloudflared.exe"):
        data = ("synthetic " + name).encode()
        (folder / name).write_bytes(data)
        binaries[name] = hashlib.sha256(data).hexdigest()
    monkeypatch.setattr(tunnel, "runtime_manifest", lambda: {"binaries": binaries})
    return folder


@pytest.fixture
def settings():
    return ConnectionSettings("https://coordinator.example.invalid", "s" * 40, "a" * 40,
                              "tunnel_" + "b" * 32, "t" * 40)


def test_command_uses_pinned_code_and_only_child_secrets(runtime, settings, tmp_path, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-not-for-child")
    monkeypatch.setenv("MCP_SERVER_URL", "https://wrong.example.invalid")
    monkeypatch.setenv("CONTROL_PLANE_API_KEY", "synthetic-wrong-key")
    monkeypatch.setenv("LOG_HTTP_RAW_UNSAFE", "true")
    monkeypatch.setenv("HTTP_PROXY", "http://wrong.example.invalid")
    bearer = "synthetic-owned-backend-" * 3
    args, env = tunnel.tunnel_command(runtime, settings, bearer, 12345, tmp_path / "new.url")
    for secret in (settings.tunnel_api_key, bearer, settings.coordinator_api_key,
                   settings.coordinator_service_token):
        assert secret not in repr(args)
    assert env["CONTROL_PLANE_API_KEY"] == settings.tunnel_api_key
    assert env["CRAWLER_UPSTREAM_AUTHORIZATION"] == "Bearer " + bearer
    assert all(name not in env for name in ("OPENAI_API_KEY", "HTTP_PROXY", "MCP_SERVER_URL", "LOG_HTTP_RAW_UNSAFE"))
    assert "--mcp.server-url=http://127.0.0.1:12345/mcp/" in args
    (runtime / "cloudflared.exe").write_bytes(b"corrupted")
    with pytest.raises(ValueError, match="무결성"):
        tunnel.verify_runtime(runtime)


@pytest.mark.parametrize("raw", [b"https://127.0.0.1:2", b"http://localhost:2", b"http://127.0.0.1:2/?secret=1",
                                  b"http://user:secret@127.0.0.1:2", b"http://127.0.0.1:2/readyz", b"x" * 257])
def test_health_file_cannot_redirect_a_probe(raw):
    with pytest.raises(ValueError):
        tunnel._health_origin(raw)


async def test_owned_tunnel_ready_then_confirmed_tree_stop(runtime, settings, tmp_path):
    processes, probes = [], []

    class Process:
        def __init__(self, args, *, env, cwd):
            self.running = False
            self.health = next(x.split("=", 1)[1] for x in args if x.startswith("--health.url-file="))
            processes.append(self)

        def start(self):
            self.running = True
            from pathlib import Path
            Path(self.health).write_text("http://127.0.0.1:12345", encoding="ascii")

        def is_running(self):
            return self.running

        def is_root_running(self):
            return self.running

        def stop(self, timeout):
            assert timeout == 5
            self.running = False
            return True

        def close(self):
            assert not self.running
            return True

    def handler(request):
        probes.append(request)
        assert str(request.url) == "http://127.0.0.1:12345/readyz"
        assert "authorization" not in request.headers
        return httpx.Response(200)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        daemon = tunnel.ManagedTunnel(settings, tmp_path / "runtime", runtime=runtime,
                                      process_factory=Process, client=client)
        await daemon.start("synthetic-owned-backend-" * 3, 12346)
        assert daemon.ready and daemon.is_running() and len(probes) == 1
        assert await daemon.stop() is True
        assert not daemon.ready and not daemon.is_running()
        from pathlib import Path
        assert not Path(processes[0].health).exists()


async def test_uncertain_tree_stop_never_claims_disconnection(settings, tmp_path):
    class Process:
        def stop(self, timeout):
            return False

        def close(self):
            pytest.fail("Cannot close unconfirmed tree")

    daemon = tunnel.ManagedTunnel(settings, tmp_path)
    daemon.process = Process()
    daemon.ready = True
    assert await daemon.stop() is False
    assert not daemon.ready
