"""Run real installed-entrypoint MCP smoke checks over STDIO and loopback TCP.

Uses an isolated temporary project and cached synthetic document, with no remote
website access. The HTTP token exists only in process memory and child env.
All Windows children are hidden and their process trees are reaped on exit.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import sysconfig
import tempfile
from datetime import UTC, datetime

import httpx
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from local_crawler.archive import Archive
from local_crawler.config import Settings
from local_crawler.desktop.identity import BackendIdentity, PROOF_PATH, nonce
from local_crawler.server import TOOL_NAMES

FIXTURE_URL = "https://research.example/transport-fixture"
FIXTURE_TEXT = (
    "# Transport fixture\n\ntransportfixture validates archived text over real processes. 복내측전전두피질이"
)
FIXTURE_RESOURCE = "https://research.example/lecture-notes.pdf"
DOCS_QUERY = {"query": "transportfixture", "root_url": "https://research.example/",
              "urls": [FIXTURE_URL]}
RESEARCH_QUERY = {**DOCS_QUERY, "max_pages": 1, "max_sections": 2}
RESEARCH_FULL_QUERY = {**RESEARCH_QUERY, "detail": "full"}
EXPORT_QUERY = {"items": [FIXTURE_URL], "format": "bibtex", "resolve": False}
ROOT = Path(__file__).resolve().parents[1]
HIDDEN = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


def require(condition: bool, message: str) -> None:
    if not condition:
        raise AssertionError(message)


async def spawn(command: list[str], cwd: Path, env: dict[str, str], *, stdio=False):
    return await asyncio.create_subprocess_exec(
        *command,
        cwd=str(cwd),
        env=env,
        stdin=asyncio.subprocess.PIPE if stdio else asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.PIPE if stdio else asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
        creationflags=HIDDEN,
        limit=1024 * 1024,
    )


async def reap(process, *, graceful_stdio=False) -> None:
    if process.returncode is not None:
        return
    if graceful_stdio and process.stdin:
        process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), 8)
            return
        except TimeoutError:
            pass
    if os.name == "nt":
        # Console-script launchers can have a Python child. Kill the known tree
        # while its parent is still alive, then wait for the tracked process.
        killer = await asyncio.create_subprocess_exec(
            "taskkill",
            "/PID",
            str(process.pid),
            "/T",
            "/F",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            creationflags=HIDDEN,
        )
        await asyncio.wait_for(killer.wait(), 10)
    else:
        process.terminate()
    try:
        await asyncio.wait_for(process.wait(), 8)
    except TimeoutError:
        process.kill()
        await asyncio.wait_for(process.wait(), 5)


def unwrap(result: dict):
    require(not result.get("isError", False), "MCP tool returned an error")
    structured = result.get("structuredContent")
    if structured is not None:
        return structured.get("result", structured)
    return json.loads(result["content"][0]["text"])


class StdioRPC:
    def __init__(self, process):
        self.process = process
        self.next_id = 0
        self.messages_received = 0

    async def request(self, method: str, params: dict) -> dict:
        self.next_id += 1
        message = {"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params}
        self.process.stdin.write((json.dumps(message) + "\n").encode("utf-8"))
        await self.process.stdin.drain()
        async with asyncio.timeout(30):
            while True:
                line = await self.process.stdout.readline()
                require(bool(line), "STDIO closed before a JSON-RPC response")
                response = json.loads(line)
                self.messages_received += 1
                if response.get("id") == self.next_id:
                    require("error" not in response, "STDIO JSON-RPC returned an error")
                    return response["result"]

    async def initialized(self):
        self.process.stdin.write(b'{"jsonrpc":"2.0","method":"notifications/initialized"}\n')
        await self.process.stdin.drain()

    async def tool(self, name: str, arguments: dict):
        return unwrap(await self.request("tools/call", {"name": name, "arguments": arguments}))


async def stdio_check(command: list[str], outside: Path, env: dict[str, str]) -> dict:
    process = await spawn(command + ["--transport", "stdio"], outside, env, stdio=True)
    try:
        rpc = StdioRPC(process)
        initialized = await rpc.request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "local-crawler-subprocess-smoke", "version": "1.0"},
            },
        )
        await rpc.initialized()
        listed = await rpc.request("tools/list", {})
        names = sorted(tool["name"] for tool in listed["tools"])
        require(names == sorted(TOOL_NAMES), "STDIO tool catalogue mismatch")
        require(len(names) == 23, "Expected twenty-three MCP tools")
        for tool in listed["tools"]:
            if tool["name"] == "research_web":
                require({"query", "urls", "root_url", "site", "domains", "sources", "max_pages",
                         "save_to_archive"} <= set(tool["inputSchema"]["properties"]),
                        "STDIO public-web research arguments missing")
            if tool["name"] == "search_primary_sources":
                require({"query", "language", "material_type", "sources"}
                        <= set(tool["inputSchema"]["properties"]), "Primary-source filters missing")
            if tool["name"] in {"search_literature", "resolve_paper", "read_paper"}:
                require("refresh" in tool["inputSchema"]["properties"],
                        "STDIO research metadata refresh parameter missing")
        hits = await rpc.tool("search_archive", {"query": "transportfixture"})
        require(hits[0]["url"] == FIXTURE_URL, "STDIO archive search failed")
        compounds = await rpc.tool("search_archive", {"query": "전전두피질"})
        require(compounds[0]["url"] == FIXTURE_URL and compounds[0]["match"] == "infix",
                "STDIO Korean compound search failed")
        page = await rpc.tool("read_archive", {"url": FIXTURE_URL})
        require(page["markdown"] == FIXTURE_TEXT, "STDIO archive read failed")
        cached = await rpc.tool("scrape_url", {"url": FIXTURE_URL})
        require(cached["cached"] is True, "STDIO did not use archive cache")
        sources = await rpc.tool("list_sources", {"limit": 2})
        require(bool(sources["sources"]), "STDIO packaged source catalogue missing")
        resources = await rpc.tool("discover_resources", {"url": FIXTURE_URL})
        require(
            resources["resources"][0]["url"] == FIXTURE_RESOURCE, "STDIO resource listing failed"
        )
        mapped = await rpc.tool("map_docs", {})
        require(bool(mapped["sites"]), "STDIO documentation registry missing")
        docs = await rpc.tool("query_docs", DOCS_QUERY)
        check_docs(docs, "STDIO")
        researched = await rpc.tool("research_web", RESEARCH_QUERY)
        check_research(researched, "STDIO")
        check_research(await rpc.tool("research_web", RESEARCH_FULL_QUERY), "STDIO full")
        exported = await rpc.tool("export_citations", EXPORT_QUERY)
        check_export(exported, "STDIO")
        summary = {
            "status": "passed",
            "protocol_version": initialized["protocolVersion"],
            "tool_count": len(names),
            "tools": names,
            "archive_search": True,
            "archive_read": True,
            "cached_scrape": True,
            "source_catalogue": True,
            "resource_listing": True,
            "docs_registry": True,
            "cached_docs_query": True,
            "cached_web_research": True,
            "cached_citation_export": True,
            "stdout_jsonrpc_only": True,
            "messages_received": rpc.messages_received,
        }
    finally:
        await reap(process, graceful_stdio=True)
    summary["subprocess_reaped"] = process.returncode is not None
    return summary


def available_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as listener:
        listener.bind(("127.0.0.1", 0))
        return listener.getsockname()[1]


def socket_closed(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.settimeout(0.5)
        return probe.connect_ex(("127.0.0.1", port)) != 0


def http_client_factory(**kwargs):
    kwargs.update(trust_env=False, follow_redirects=False)
    return httpx.AsyncClient(**kwargs)


def check_docs(result: dict, transport: str) -> None:
    require(result["status"] == "ok", f"{transport} cached docs query failed")
    require(result["sections"][0]["url"] == FIXTURE_URL, f"{transport} docs provenance missing")
    require("transportfixture" in result["sections"][0]["text"], f"{transport} docs text missing")
    require(result["limits"]["page_requests"] == 0, f"{transport} docs query used the network")


def check_research(result: dict, transport: str) -> None:
    if result.get("detail") == "compact":
        require(bool(result["findings"]), f"{transport} compact research findings missing")
        require(result["findings"][0]["source"]["url"] == FIXTURE_URL, f"{transport} compact provenance missing")
        require("transportfixture" in result["findings"][0]["text"], f"{transport} compact research text missing")
        require(not result["failures"], f"{transport} compact research reported failures")
        require(result["content_trust"] and "intent_diagnostics" not in result,
                f"{transport} compact research shape changed")
        return
    require(bool(result["sections"]), f"{transport} cached research sections missing")
    require(result["sections"][0]["url"] == FIXTURE_URL, f"{transport} research provenance missing")
    require("transportfixture" in result["sections"][0]["text"], f"{transport} research text missing")
    require(not result["failed_urls"], f"{transport} cached research reported failures")
    require(result["content_trust"], f"{transport} research source trust missing")
    require(result["limits"]["logical_fetch_calls"] == 0, f"{transport} cached research fetched a source")
    require(result["limits"]["downloaded_bytes"] == 0, f"{transport} cached research downloaded data")


def check_export(result: dict, transport: str) -> None:
    require(result["exported"] == 1, f"{transport} cached citation export failed")
    require("Transport fixture" in result["content"], f"{transport} citation title missing")


async def http_check(command: list[str], outside: Path, env: dict[str, str], token: str) -> dict:
    port = available_port()
    origin = f"http://127.0.0.1:{port}"
    headers = {"Authorization": f"Bearer {token}"}
    process = await spawn(
        command + ["--transport", "http", "--host", "127.0.0.1", "--port", str(port)],
        outside,
        env,
    )
    try:
        async with httpx.AsyncClient(base_url=origin, trust_env=False, timeout=3) as rest:
            async with asyncio.timeout(30):
                while True:
                    require(process.returncode is None, "HTTP subprocess exited during startup")
                    try:
                        ready = await rest.get("/health", headers=headers)
                        if ready.status_code == 200:
                            break
                    except httpx.ConnectError:
                        pass
                    await asyncio.sleep(0.2)
            require(len(ready.json()["tools"]) == 23, "HTTP health tool count mismatch")
            for endpoint in ("/health", "/mcp/", "/docs", "/openapi.json"):
                require(
                    (await rest.get(endpoint)).status_code == 401,
                    "HTTP authentication was bypassed",
                )
            invalid = await rest.get("/health", headers={"Authorization": "Bearer invalid"})
            require(invalid.status_code == 401, "Incorrect HTTP token accepted")
            challenge = nonce()
            proof = await rest.get(PROOF_PATH, params={"nonce": challenge})
            require(proof.status_code == 200, "HTTP instance proof unavailable")
            project = outside.parent / "fixture-project"
            settings = Settings(db_path=project / "state/archive.db", document_root=project / "inbox",
                                bearer_token=token)
            identity = BackendIdentity(token, settings.db_path, TOOL_NAMES, settings=settings)
            require(identity.matches_reply(proof.json(), challenge, port),
                    "HTTP instance proof signature invalid")
            for proof_headers, expected in (({"Host": "untrusted.example"}, 421),
                                            ({"Origin": "https://untrusted.example"}, 403)):
                rejected = await rest.get(PROOF_PATH, params={"nonce": challenge}, headers=proof_headers)
                require(rejected.status_code == expected, "HTTP instance proof boundary bypassed")
            hits = await rest.post(
                "/api/archive/search", headers=headers, json={"query": "transportfixture"}
            )
            require(hits.json()[0]["url"] == FIXTURE_URL, "REST archive search failed")
            resources = await rest.post(
                "/api/resources", headers=headers, json={"url": FIXTURE_URL}
            )
            require(
                resources.json()["resources"][0]["url"] == FIXTURE_RESOURCE,
                "REST resource listing failed",
            )
            sources = await rest.post("/api/sources", headers=headers, json={"limit": 2})
            require(bool(sources.json()["sources"]), "REST source catalogue missing")
            for endpoint in ("/api/docs/map", "/api/docs/query", "/api/citations/export", "/api/citations/explore",
                             "/api/web/research"):
                require((await rest.post(endpoint, json={})).status_code == 401,
                        "New REST endpoint authentication was bypassed")
            mapped = await rest.post("/api/docs/map", headers=headers, json={})
            require(bool(mapped.json()["sites"]), "REST documentation registry missing")
            docs = await rest.post("/api/docs/query", headers=headers, json=DOCS_QUERY)
            check_docs(docs.json(), "REST")
            researched = await rest.post("/api/web/research", headers=headers, json=RESEARCH_QUERY)
            require(researched.status_code == 200, "REST cached research request failed")
            check_research(researched.json(), "REST")
            researched = await rest.post("/api/web/research", headers=headers, json=RESEARCH_FULL_QUERY)
            check_research(researched.json(), "REST full")
            exported = await rest.post("/api/citations/export", headers=headers, json=EXPORT_QUERY)
            check_export(exported.json(), "REST")
            denied = await rest.post(
                "/api/document", headers=headers, json={"url_or_path": "private.pdf"}
            )
            require(denied.status_code == 400, "HTTP local file path was accepted")
            oversized = await rest.post("/api/scrape", headers=headers, content=b"x" * 65537)
            require(oversized.status_code == 413, "HTTP oversized body was accepted")
            browser = await rest.get(
                "/health", headers=headers | {"Origin": "https://untrusted.example"}
            )
            require(browser.status_code == 403, "HTTP browser origin was accepted")
        transport = StreamableHttpTransport(
            origin + "/mcp/",
            headers=headers,
            httpx_client_factory=http_client_factory,
        )
        async with Client(transport, timeout=15, init_timeout=15) as mcp:
            listed = await mcp.list_tools()
            require(
                sorted(tool.name for tool in listed) == sorted(TOOL_NAMES),
                "HTTP MCP catalogue mismatch",
            )
            for tool in listed:
                if tool.name == "research_web":
                    require({"query", "urls", "root_url", "site", "domains", "sources", "max_pages",
                             "save_to_archive"} <= set(tool.inputSchema["properties"]),
                            "HTTP public-web research arguments missing")
                if tool.name in {"search_literature", "resolve_paper", "read_paper"}:
                    require("refresh" in tool.inputSchema["properties"],
                            "HTTP research metadata refresh parameter missing")
            hits = await mcp.call_tool("search_archive", {"query": "transportfixture"})
            require(
                hits.structured_content["result"][0]["url"] == FIXTURE_URL,
                "HTTP MCP archive search failed",
            )
            compounds = await mcp.call_tool("search_archive", {"query": "전전두피질"})
            compound_rows = compounds.structured_content["result"]
            require(compound_rows[0]["url"] == FIXTURE_URL and compound_rows[0]["match"] == "infix",
                    "HTTP MCP Korean compound search failed")
            page = await mcp.call_tool("read_archive", {"url": FIXTURE_URL})
            require(page.data["markdown"] == FIXTURE_TEXT, "HTTP MCP archive read failed")
            resources = await mcp.call_tool("discover_resources", {"url": FIXTURE_URL})
            require(
                resources.structured_content["resources"][0]["url"] == FIXTURE_RESOURCE,
                "HTTP MCP resource listing failed",
            )
            denied = await mcp.call_tool(
                "parse_document", {"url_or_path": "private.pdf"}, raise_on_error=False
            )
            require(denied.is_error, "HTTP MCP local file boundary failed")
            mapped = await mcp.call_tool("map_docs", {})
            require(bool(mapped.data["sites"]), "HTTP MCP documentation registry missing")
            docs = await mcp.call_tool("query_docs", DOCS_QUERY)
            check_docs(docs.data, "HTTP MCP")
            researched = await mcp.call_tool("research_web", RESEARCH_QUERY)
            check_research(researched.data, "HTTP MCP")
            check_research((await mcp.call_tool("research_web", RESEARCH_FULL_QUERY)).data, "HTTP MCP full")
            exported = await mcp.call_tool("export_citations", EXPORT_QUERY)
            check_export(exported.data, "HTTP MCP")
        summary = {
            "status": "passed",
            "binding": "127.0.0.1",
            "ephemeral_port": True,
            "real_tcp_socket": True,
            "tool_count": len(listed),
            "bearer_required": True,
            "incorrect_bearer_rejected": True,
            "rest_archive_search": True,
            "rest_source_catalogue": True,
            "rest_resource_listing": True,
            "mcp_initialized": True,
            "mcp_archive_search": True,
            "mcp_archive_read": True,
            "mcp_resource_listing": True,
            "local_files_rejected_rest_and_mcp": True,
            "oversized_request_rejected": True,
            "browser_origin_rejected": True,
            "instance_proof_verified": True,
            "instance_proof_host_origin_rejected": True,
            "rest_and_mcp_docs_registry": True,
            "rest_and_mcp_cached_docs_query": True,
            "rest_and_mcp_cached_web_research": True,
            "rest_and_mcp_cached_citation_export": True,
        }
    finally:
        await reap(process)
    require(socket_closed(port), "HTTP child left the listening socket open")
    summary["subprocess_reaped"] = process.returncode is not None
    summary["port_closed_after_cleanup"] = True
    return summary


async def run() -> dict:
    entrypoint = Path(sysconfig.get_path("scripts")) / (
        "local-crawler.exe" if os.name == "nt" else "local-crawler"
    )
    require(entrypoint.is_file(), "Install the package into this interpreter environment first")
    env = {
        key: value
        for key, value in os.environ.items()
        if not key.startswith("CRAWLER_") and key not in {
            "MCP_BEARER_TOKEN", "SEARXNG_URL", "OPENALEX_API_KEY", "SEMANTIC_SCHOLAR_API_KEY",
            "KCI_API_KEY", "SPRINGER_NATURE_API_KEY", "CORE_API_KEY", "OPENAI_API_KEY",
            "SCHOLARLY_CONTACT_EMAIL", "SEC_CONTACT_EMAIL",
        }
    }
    token = secrets.token_urlsafe(48)
    env.update(PYTHONUTF8="1", MCP_BEARER_TOKEN=token)
    with tempfile.TemporaryDirectory(prefix="local-crawler-transport-smoke-") as directory:
        temp_root = Path(directory).resolve()
        require(
            temp_root.is_relative_to(Path(tempfile.gettempdir()).resolve()),
            "Unexpected temporary root",
        )
        project = temp_root / "fixture-project"
        outside = temp_root / "outside-project"
        project.mkdir()
        outside.mkdir()
        (project / "inbox").mkdir()
        (project / ".env").write_text(
            "CRAWLER_PROFILE=lite\nCRAWLER_DB_PATH=state/archive.db\n", encoding="utf-8"
        )
        Archive(project / "state/archive.db").save(
            {
                "url": FIXTURE_URL,
                "final_url": FIXTURE_URL,
                "title": "Transport fixture",
                "markdown": FIXTURE_TEXT,
                "engine": "synthetic-transport-fixture",
                "published_at": None,
                "resources": [{"url": FIXTURE_RESOURCE, "kind": "pdf", "title": "Lecture notes"}],
                "resource_count": 1,
                "warnings": [],
                "devdocs": {
                    "representation": "markdown-original",
                    "retrieved_at": datetime.now(UTC).isoformat(),
                    "http_last_modified": None,
                    "http_etag": '"synthetic-transport-fixture"',
                    "content_language": "en",
                    "content_sha256": hashlib.sha256(FIXTURE_TEXT.encode()).hexdigest(),
                    "raw_sha256": hashlib.sha256(FIXTURE_TEXT.encode()).hexdigest(),
                    "version_label": {"kind": "unknown", "value": None, "alias": False},
                    "canonical_url": FIXTURE_URL,
                    "anchors": {},
                },
            }
        )
        command = [str(entrypoint), "--project-dir", str(project)]
        doctor = await spawn(command + ["doctor"], outside, env, stdio=True)
        try:
            stdout, _ = await asyncio.wait_for(doctor.communicate(), 30)
            require(doctor.returncode == 0, "Installed CLI doctor failed")
            result = json.loads(stdout)
            require(
                Path(result["database"]) == project / "state/archive.db",
                "--project-dir did not load fixture .env",
            )
            require(result["http_token_configured"], "Child environment token not detected")
        finally:
            await reap(doctor)
        stdio_report = await stdio_check(command, outside, env)
        http_report = await http_check(command, outside, env, token)
        return {
            "status": "passed",
            "completed_at_utc": datetime.now(UTC).isoformat(),
            "python": sys.version.split()[0],
            "package_version": result["version"],
            "installed_entrypoint": entrypoint.name,
            "launched_from_outside_project": True,
            "project_dir_argument_and_dotenv": True,
            "fixture_isolated_from_user_archive": True,
            "remote_website_requests": 0,
            "token_generated_ephemerally_not_recorded": True,
            "windows_children_hidden": os.name == "nt",
            "stdio": stdio_report,
            "http": http_report,
        }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=ROOT / "docs/transport-smoke.json")
    args = parser.parse_args()
    report = asyncio.run(run())
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    print(
        json.dumps(
            {
                "status": report["status"],
                "stdio": report["stdio"]["status"],
                "http": report["http"]["status"],
                "tool_count": report["http"]["tool_count"],
            }
        )
    )


if __name__ == "__main__":
    main()
