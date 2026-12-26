"""In-memory checks for desktop control availability and verified replies."""
import asyncio
from unittest.mock import AsyncMock, Mock

import httpcore
import httpx
import pytest

from local_crawler.desktop.logs import Redactor
from local_crawler.desktop.proxy import OperationProxy
from local_crawler.desktop.verified_transport import ProxyError
from local_crawler.desktop.session import Sessions
from local_crawler.desktop.ui_app import create_ui_app


@pytest.mark.parametrize("tabs", [1, 2])
async def test_controls_while_work_slots_full(tabs):
    sessions = Sessions()
    tokens = [sessions.consume(sessions.issue()) for _ in range(tabs + 1)]
    entered = asyncio.Queue()
    release = asyncio.Event()

    async def block(operation, body):
        entered.put_nowait(operation)
        await release.wait()
        return {}, 200

    shutdown = Mock()
    app = create_ui_app(port=8766, state={"backend_mode": "owned_8765"}, control_key=b"x" * 32,
                        sessions=sessions, proxy=Mock(call=block), shutdown=shutdown,
                        get_status=lambda: {"status": "busy"})
    origin = "http://127.0.0.1:8766"
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url=origin) as client:
        async def post(name, token=tokens[0], source=origin, **body):
            return await client.post("/ui/api/" + name, json=body,
                                     headers={"Origin": source, "X-LRC-Session": token})

        tasks = [asyncio.create_task(post("search_archive", token)) for token in tokens[:tabs]
                 for _ in range(3)]
        try:
            async with asyncio.timeout(3):
                for _ in tasks:
                    await entered.get()
                assert (await post("search_archive")).status_code == 429
                if tabs == 2:
                    assert (await post("search_archive", tokens[-1])).status_code == 429
                assert (await post("shutdown", "expired")).status_code == 401
                assert (await post("shutdown", source="https://example.org")).status_code == 403
                status = await post("status")
                stop = await post("shutdown", confirm_remote_disconnect=True)
                assert (status.status_code, stop.status_code) == (200, 200)
                assert status.json() == {"status": "busy"}
                shutdown.assert_called_once_with()
                assert (await post("status", extra=True)).status_code == 422
                assert (await post("shutdown")).status_code == 409
                shutdown.assert_called_once_with()
                assert entered.empty()
        finally:
            release.set()
            await asyncio.gather(*tasks)


@pytest.mark.parametrize("mode,code,message", [
    ("timeout", 504, "계속될 수"),
    ("oversize", 502, "표시 한도"),
    ("compressed", 502, "압축"),
    ("proof_timeout", 502, "신원"),
    ("proof_oversize", 502, "신원"),
    ("invalid", 502, "신원"),
    ("closed", 502, "연결"),
])
async def test_desktop_reply_failures(monkeypatch, mode, code, message):
    proof = {
        "proof_timeout": httpcore.ReadTimeout("private"),
        "proof_oversize": httpcore.Response(200, content=b"x" * 4097),
    }.get(mode, httpcore.Response(200, content=b"{}"))
    rejected = mode in {"invalid", "proof_timeout", "proof_oversize"}
    reply = {
        "timeout": httpcore.ReadTimeout("private"),
        "oversize": httpcore.Response(200, content=b"x" * (4 * 1024 * 1024 + 1)),
        "compressed": httpcore.Response(200, headers={"Content-Encoding": "gzip"}),
        "closed": httpcore.ConnectionNotAvailable(),
    }.get(mode)
    peer = AsyncMock()
    peer.handle_async_request.side_effect = [proof, reply]
    factory = Mock(return_value=peer)
    monkeypatch.setattr(httpcore, "AsyncHTTPConnection", factory)
    states = []
    identity = Mock()
    identity.matches_reply.return_value = mode != "invalid"
    proxy = OperationProxy(8765, "synthetic", Redactor([]), identity=identity,
                           connection_state=states.append)
    try:
        with pytest.raises(ProxyError) as error:
            await proxy.call("search_archive", {"query": "x"})
        assert error.value.status == code
        assert message in str(error.value) and "private" not in str(error.value)
        expected = [False] if rejected else [True]
        if mode == "closed":
            expected.append(False)
        assert states == expected
        factory.assert_called_once()
        peer.aclose.assert_awaited_once()
        assert peer.handle_async_request.await_count == (1 if rejected else 2)
    finally:
        await proxy.aclose()
