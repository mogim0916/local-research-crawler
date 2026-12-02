"""Check the configured local HTTP MCP without printing credentials or crawling.

Only literal 127.0.0.1 is contacted. The archive is opened read-only to select
an existing document; MCP then reads that same document. This does not verify
any tunnel, ChatGPT connection, or Codex Cloud connection.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
from pathlib import Path
import sqlite3

import httpx
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from local_crawler.config import Settings
from local_crawler.server import TOOL_NAMES


class ReadinessError(Exception):
    """Fixed diagnostic code, never an exception containing a request."""


def require(condition: bool, code: str) -> None:
    if not condition:
        raise ReadinessError(code)


def http_client_factory(**kwargs):
    kwargs.update(trust_env=False, follow_redirects=False)
    return httpx.AsyncClient(**kwargs)


async def check(port: int) -> dict:
    require(1 <= port <= 65535, "invalid_port")
    settings = Settings.from_env()
    try:
        token = settings.require_http_token()
    except ValueError:
        raise ReadinessError("local_bearer_not_configured") from None
    origin = f"http://127.0.0.1:{port}"
    headers = {"Authorization": f"Bearer {token}"}
    async with httpx.AsyncClient(
        base_url=origin, timeout=8, trust_env=False, follow_redirects=False
    ) as rest:
        require((await rest.get("/health")).status_code == 401, "missing_bearer_not_rejected")
        invalid = await rest.get("/health", headers={"Authorization": "Bearer invalid"})
        require(invalid.status_code == 401, "incorrect_bearer_not_rejected")
        ready = await rest.get("/health", headers=headers)
        require(ready.status_code == 200, "authenticated_health_failed")
        require(sorted(ready.json().get("tools", [])) == sorted(TOOL_NAMES), "health_tools_mismatch")

    database = Path(settings.db_path).resolve()
    require(database.is_file(), "archive_missing")
    # mode=ro prevents this readiness check from creating or migrating a DB.
    with sqlite3.connect(database.as_uri() + "?mode=ro", uri=True, timeout=5) as connection:
        row = connection.execute(
            "SELECT url, substr(markdown, 1, 1200) FROM archive_pages "
            "WHERE url LIKE 'https://%' AND length(markdown) >= 100 "
            "ORDER BY url LIMIT 1"
        ).fetchone()
    require(row is not None, "archive_has_no_public_body")
    archive_url, expected_text = row
    transport = StreamableHttpTransport(
        origin + "/mcp/", headers=headers, httpx_client_factory=http_client_factory
    )
    async with Client(transport, timeout=15, init_timeout=15) as client:
        listed = await client.list_tools()
        require(sorted(tool.name for tool in listed) == sorted(TOOL_NAMES), "mcp_tools_mismatch")
        for tool in listed:
            if tool.name in {"search_literature", "resolve_paper", "read_paper"}:
                require("refresh" in tool.inputSchema.get("properties", {}), "stale_research_schema")
        page = await client.call_tool("read_archive", {"url": archive_url, "max_chars": 1200})
        require(page.data.get("markdown") == expected_text, "archive_body_mismatch")
    return {
        "status": "ready", "upstream": origin + "/mcp/", "tool_count": len(listed),
        "bearer_required": True, "incorrect_bearer_rejected": True,
        "mcp_initialized": True, "archive_body_read": True,
        "archive_body_chars_checked": len(expected_text),
        "local_network_only": True, "cloud_connected": False,
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    # Suppress library diagnostics that might include request objects.
    logging.disable(logging.CRITICAL)
    try:
        result = asyncio.run(check(args.port))
    except Exception as exc:
        # Never serialize exception repr/str/traceback: they can retain headers.
        code = str(exc) if isinstance(exc, ReadinessError) else type(exc).__name__
        print(json.dumps({"status": "not_ready", "reason": code, "cloud_connected": False}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
