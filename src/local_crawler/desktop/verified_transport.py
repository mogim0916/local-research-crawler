"""Prove the peer and send credentials on the very same TCP connection.

Use httpcore's single HTTP/1 connection, deliberately without a pool or retries.
If a server closes after its proof, the request fails instead of reconnecting to
a replacement listener. A port check followed by a pooled request has a race.
"""
from __future__ import annotations

import asyncio
import json

import httpx


class ProxyError(ValueError):
    def __init__(self, message: str, status: int = 502):
        super().__init__(message)
        self.status = status


class VerifiedBackendTransport(httpx.AsyncBaseTransport):
    def __init__(self, port, identity, connection_state=None):
        self.port, self.identity, self.connection_state = port, identity, connection_state

    async def handle_async_request(self, request):
        # Only verified requests need HTTP Core and FastAPI.
        import httpcore

        from .identity import PROOF_PATH, nonce

        base = f"http://127.0.0.1:{self.port}"
        if (request.url.scheme != "http" or request.url.host != "127.0.0.1"
                or (request.url.port or 80) != self.port):
            raise ProxyError("정해진 백엔드 주소만 사용할 수 있습니다.")
        connection = httpcore.AsyncHTTPConnection(httpcore.URL(base).origin,
                                                   http1=True, http2=False, retries=0)

        async def receive(core_request, limit):
            response = await connection.handle_async_request(core_request)
            try:
                headers = {k.lower(): v for k, v in response.headers}
                if headers.get(b"content-encoding", b"identity").lower() != b"identity":
                    raise ProxyError("백엔드의 압축 응답을 거부했습니다.")
                body = bytearray()
                async for chunk in response.aiter_stream():
                    if len(body) + len(chunk) > limit:
                        raise ProxyError("도구 응답이 표시 한도를 넘었습니다.")
                    body.extend(chunk)
                return response.status, response.headers, bytes(body)
            finally:
                await response.aclose()

        verified = False
        try:
            challenge = nonce()
            async with asyncio.timeout(3):
                code, _, body = await receive(httpcore.Request(
                    "GET", base + PROOF_PATH + "?nonce=" + challenge,
                    headers={"Host": f"127.0.0.1:{self.port}", "Accept-Encoding": "identity"},
                    extensions={"timeout": {k: 3 for k in ("connect", "read", "write", "pool")}}), 4096)
                if code != 200 or not self.identity.matches_reply(json.loads(body), challenge, self.port):
                    raise ValueError("Backend identity changed")
            verified = True
            if self.connection_state:
                self.connection_state(True)
            headers = [(k, v) for k, v in request.headers.raw if k.lower() != b"accept-encoding"]
            headers.append((b"Accept-Encoding", b"identity"))
            code, headers, body = await receive(httpcore.Request(
                request.method, str(request.url), headers=headers,
                content=await request.aread(), extensions=request.extensions), 4 * 1024 * 1024)
            return httpx.Response(code, headers=headers, content=body, request=request)
        except Exception as exc:
            if verified:
                if isinstance(exc, ProxyError):
                    raise
                if isinstance(exc, (TimeoutError, httpcore.TimeoutException)):
                    # OperationProxy maps timeouts to its standard 504 warning.
                    raise TimeoutError from None
                if self.connection_state:
                    self.connection_state(False)
                raise ProxyError("백엔드 연결에서 응답을 읽지 못했습니다. 앱 상태를 확인하세요.") from None
            if self.connection_state:
                self.connection_state(False)
            raise ProxyError("백엔드의 신원 또는 연결을 확인할 수 없습니다. 상태를 확인하고 앱을 다시 여세요.", 502) from None
        finally:
            await connection.aclose()
