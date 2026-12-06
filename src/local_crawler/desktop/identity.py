"""Domain-separated instance proofs: never send a bearer to an unknown port."""
from __future__ import annotations

import base64
import asyncio
from dataclasses import asdict
from functools import lru_cache
import hashlib
import hmac
import ipaddress
import json
import os
from pathlib import Path
import re
import secrets
import sys
from urllib.parse import parse_qs

import httpx
from fastapi.responses import JSONResponse

from .. import __version__

PROOF_PATH = "/.well-known/local-research-crawler/instance"
APP = "local-research-crawler"


def ui_authority(port: int) -> str:
    # Browsers omit the default HTTP port in Host and Origin.
    return "127.0.0.1" if port == 80 else f"127.0.0.1:{port}"


def project_fingerprint(db_path: Path) -> str:
    # POSIX paths are case sensitive; Windows paths are not.
    name = os.path.normcase(str(db_path.resolve()))
    return hashlib.sha256(("lrc-project-v1\0" + name).encode()).hexdigest()


@lru_cache(maxsize=1)
def build_id() -> str:
    """Also distinguish fixes that retain the same package version and tool names."""
    root = Path(__file__).resolve().parents[1]
    if getattr(sys, "frozen", False):
        from .packaging import frozen_build_id
        return frozen_build_id(root, Path(sys.executable))
    digest = hashlib.sha256(__version__.encode())
    for path in sorted(root.rglob("*")):
        if (path.is_file() and path.name != "_build_info.json" and "__pycache__" not in path.parts
                and path.suffix in {".py", ".json", ".html", ".js", ".css", ".ico"}):
            digest.update(path.relative_to(root).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


def tool_digest(names) -> str:
    return hashlib.sha256(json.dumps(list(names), separators=(",", ":")).encode()).hexdigest()


def nonce() -> str:
    return secrets.token_urlsafe(32)


def valid_nonce(value: object) -> bool:
    if not isinstance(value, str) or not re.fullmatch(r"[A-Za-z0-9_-]{43}", value):
        return False
    try:
        return len(base64.urlsafe_b64decode(value + "=")) == 32
    except ValueError:
        return False


def sign(key: str | bytes, purpose: str, payload: dict) -> str:
    if isinstance(key, str):
        key = key.encode()
    derived = hmac.digest(key, b"lrc-" + purpose.encode() + b"-key-v1", "sha256")
    body = json.dumps(payload, sort_keys=True, separators=(",", ":"), ensure_ascii=True).encode()
    return hmac.new(derived, body, "sha256").hexdigest()


def verify(key: str | bytes, purpose: str, payload: dict, supplied: object) -> bool:
    return (isinstance(supplied, str) and len(supplied) == 64
            and supplied.isascii()
            and hmac.compare_digest(sign(key, purpose, payload), supplied))


class BackendIdentity:
    def __init__(self, token: str, db_path: Path, tools, *, settings=None):
        self.token = token
        self.project = project_fingerprint(db_path)
        self.instance = secrets.token_hex(16)
        self.tools = tool_digest(tools)
        self.build = build_id()
        configuration = asdict(settings) if settings is not None else {}
        for name in ("bearer_token", "ui_port", "app_mcp"):
            configuration.pop(name, None)
        self.configuration = sign(token, "backend-config",
                                  json.loads(json.dumps(configuration, default=str)))

    def payload(self, challenge: str, port: int, instance: str | None = None,
                listening_address: str = "127.0.0.1") -> dict:
        return {"app": APP, "proof_version": 1, "nonce": challenge, "port": port,
                "version": __version__, "tools_sha256": self.tools,
                "project_fp": self.project, "instance_id": instance or self.instance,
                "build_id": self.build, "configuration": self.configuration,
                "listening_address": listening_address}

    def matches_reply(self, data, challenge: str, port: int) -> bool:
        if (not isinstance(data, dict)
                or set(data) != {"app", "proof_version", "instance_id", "version", "tools_sha256",
                                 "build_id", "proof"}
                or not isinstance(data.get("instance_id"), str)
                or not re.fullmatch(r"[a-f0-9]{32}", data["instance_id"])):
            return False
        payload = self.payload(challenge, port, data["instance_id"])
        return (all(data.get(k) == payload[k] for k in
                    ("app", "proof_version", "version", "tools_sha256", "build_id"))
                and verify(self.token, "backend-proof", payload, data.get("proof")))

    async def respond(self, scope, receive, send):
        headers = dict(scope.get("headers", []))
        port = (scope.get("server") or ("", 0))[1]
        peer = scope.get("client")
        try:
            local_peer = bool(peer and ipaddress.ip_address(peer[0]).is_loopback)
        except ValueError:
            local_peer = False
        status = 200
        if b"origin" in headers or not local_peer:
            status = 403
        elif (sum(k == b"host" for k, _ in scope.get("headers", [])) != 1
              or headers.get(b"host", b"").decode("latin-1") not in {
                f"127.0.0.1:{port}", f"localhost:{port}"}):
            status = 421
        elif scope.get("method") != "GET" or len(scope.get("query_string", b"")) > 256:
            status = 400
        try:
            query = parse_qs(scope.get("query_string", b"").decode("ascii"),
                             strict_parsing=True, keep_blank_values=True)
        except (UnicodeError, ValueError):
            query = {}
        values = query.get("nonce", [])
        if status == 200 and (set(query) != {"nonce"} or len(values) != 1
                              or not valid_nonce(values[0])):
            status = 400
        if status != 200:
            response = {"error": "Invalid instance proof request"}
        else:
            payload = self.payload(values[0], port,
                                   listening_address=(scope.get("server") or ("", 0))[0])
            response = {k: payload[k] for k in
                        ("app", "proof_version", "instance_id", "version", "tools_sha256", "build_id")}
            response["proof"] = sign(self.token, "backend-proof", payload)
        await JSONResponse(response, status_code=status,
                           headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
                                    "Referrer-Policy": "no-referrer"})(scope, receive, send)


async def bounded_json(client, method: str, url: str, *, limit=4096, **kwargs):
    """Bound unauthenticated replies before buffering, including decompression."""
    headers = dict(kwargs.pop("headers", {}))
    headers["Accept-Encoding"] = "identity"
    async with asyncio.timeout(3):
        async with client.stream(method, url, headers=headers, **kwargs) as response:
            if response.status_code != 200:
                raise ValueError("Unexpected local response")
            if response.headers.get("content-encoding", "identity").strip().lower() != "identity":
                raise ValueError("Compressed local identity replies are unsupported")
            body = bytearray()
            async for chunk in response.aiter_bytes(chunk_size=4096):
                if len(body) + len(chunk) > limit:
                    raise ValueError("Local response too large")
                body.extend(chunk)
            return json.loads(body)


async def verify_backend(port: int, identity: BackendIdentity, *, transport=None) -> bool:
    """Only an unauthenticated challenge is sent until identity is proven."""
    challenge = nonce()
    try:
        async with httpx.AsyncClient(trust_env=False, follow_redirects=False, timeout=3,
                                     transport=transport) as client:
            data = await bounded_json(client, "GET", f"http://127.0.0.1:{port}{PROOF_PATH}",
                                      params={"nonce": challenge}, headers={"Host": f"127.0.0.1:{port}"})
        return identity.matches_reply(data, challenge, port)
    except (httpx.HTTPError, ValueError, TypeError, TimeoutError, RecursionError):
        return False
