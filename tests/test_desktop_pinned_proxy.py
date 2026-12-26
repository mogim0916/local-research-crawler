import asyncio
import json
from urllib.parse import parse_qs, urlsplit

import pytest

from local_crawler.config import Settings
from local_crawler.desktop.identity import BackendIdentity, sign
from local_crawler.desktop.logs import Redactor
from local_crawler.desktop.proxy import OperationProxy
from local_crawler.desktop.verified_transport import ProxyError
from local_crawler.server import TOOL_NAMES


@pytest.mark.parametrize("mode", ["ok", "close", "oversized", "compressed", "other_address"])
async def test_credentials_stay_on_the_proven_connection(tmp_path, mode):
    settings = Settings(db_path=tmp_path / "db", bearer_token="synthetic-pinned-token-" * 3)
    identity = BackendIdentity(settings.bearer_token, settings.db_path, TOOL_NAMES, settings=settings)
    captured, tasks = [], []

    async def peer(reader, writer):
        requests = []
        captured.append(requests)
        try:
            first = await reader.readuntil(b"\r\n\r\n")
            requests.append(first.lower())
            target = first.split(b" ")[1].decode()
            challenge = parse_qs(urlsplit(target).query)["nonce"][0]
            payload = identity.payload(challenge, port, "a" * 32,
                                        listening_address="::1" if mode == "other_address" else "127.0.0.1")
            data = {k: payload[k] for k in ("app", "proof_version", "instance_id", "version",
                                          "tools_sha256", "build_id")}
            data["proof"] = sign(settings.bearer_token, "backend-proof", payload)
            body = json.dumps(data).encode() if mode != "oversized" else b"x" * 4097
            extra = b"Connection: close\r\n" if mode == "close" else b""
            if mode == "compressed":
                extra += b"Content-Encoding: gzip\r\n"
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: " + str(len(body)).encode()
                         + b"\r\n" + extra + b"\r\n" + body)
            await writer.drain()
            if mode != "ok":
                return
            second = await reader.readuntil(b"\r\n\r\n")
            requests.append(second.lower())
            size = next(int(line.partition(b":")[2]) for line in second.lower().split(b"\r\n")
                        if line.startswith(b"content-length:"))
            await reader.readexactly(size)
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n[]")
            await writer.drain()
        finally:
            writer.close()
            await writer.wait_closed()

    def accept(reader, writer):
        tasks.append(asyncio.create_task(peer(reader, writer)))

    server = await asyncio.start_server(accept, "127.0.0.1", 0)
    port = server.sockets[0].getsockname()[1]
    states = []
    proxy = OperationProxy(port, settings.bearer_token, Redactor([settings.bearer_token]),
                           identity=identity, connection_state=states.append)
    try:
        if mode == "ok":
            assert await proxy.call("search_archive", {"query": "x"}) == ([], 200)
        else:
            with pytest.raises(ProxyError) as error:
                await proxy.call("search_archive", {"query": "x"})
            assert error.value.status == 502
        assert len(captured) == 1  # No replacement TCP connection may be opened.
        assert b"authorization:" not in captured[0][0]
        assert len(captured[0]) == (2 if mode == "ok" else 1)
        if mode == "ok":
            assert b"authorization: bearer " in captured[0][1]
        assert states[-1] is (mode == "ok")
    finally:
        await proxy.aclose()
        server.close()
        await server.wait_closed()
        if tasks:
            await asyncio.gather(*tasks)
