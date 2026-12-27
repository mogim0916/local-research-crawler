"""Run real installed-entrypoint MCP smoke checks over STDIO and loopback TCP.

Uses an isolated temporary project and cached synthetic document, with no remote
website access. The HTTP token exists only in process memory and child env.
All Windows children are hidden and their process trees are reaped on exit.
"""

from __future__ import annotations

import argparse
import asyncio
import base64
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
import time
import struct
import zlib
from datetime import UTC, datetime

import httpx
from fastmcp import Client
from fastmcp.client.transports import StreamableHttpTransport

from local_crawler.archive import Archive
from local_crawler.config import Settings
from local_crawler.desktop.identity import BackendIdentity, PROOF_PATH, nonce
from local_crawler.desktop.owned_process import OwnedProcess
from local_crawler.server import TOOL_NAMES
from local_crawler.visual_source import MAX_IMAGE_WIRE_BYTES, image_inventory

FIXTURE_URL = "https://research.example/transport-fixture"
VISUAL_URL = "https://research.example/visual-fixture"
PNG = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108000000003a7e9b55"
    "0000000a49444154789c636000000002000148afa4710000000049454e44ae426082"
)
FIXTURE_TEXT = (
    "# Transport fixture\n\ntransportfixture validates archived text over real processes. 복내측전전두피질이"
)
FIXTURE_RESOURCE = "https://research.example/lecture-notes.pdf"
DOCS_QUERY = {"query": "transportfixture", "root_url": "https://research.example/",
              "urls": [FIXTURE_URL]}
RESEARCH_QUERY = {**DOCS_QUERY, "max_pages": 1, "max_sections": 2}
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
        async with asyncio.timeout(90):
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


def check_image(response: dict) -> dict:
    result = unwrap(response)
    text, image = response["content"]
    require(text["type"] == "text" and json.loads(text["text"]) == result, "Image provenance mismatch")
    require(image.get("type") == "image" and image.get("mimeType") == "image/png", "Typed PNG missing")
    require(base64.b64decode(image["data"], validate=True) == PNG, "Image bytes changed")
    wire_bytes = len(json.dumps(response, ensure_ascii=True).encode("ascii"))
    require(wire_bytes <= MAX_IMAGE_WIRE_BYTES, "Image result exceeded wire cap")
    require(result["pixels_delivered"] and result["visual_status"] == "delivered_for_review"
            and result["source_text_verified"] is False, "Image delivery status differs")
    require(result["image_sha256"] == hashlib.sha256(PNG).hexdigest(), "Image digest differs")
    return {"image_sha256": result["image_sha256"], "image_wire_bytes": wire_bytes}


def check_missing_image(response: dict, reason: str):
    result = unwrap(response)
    require(all(item["type"] == "text" for item in response["content"]), "Unavailable image leaked pixels")
    require(result["visual_status"] == "visual_unavailable" and result["reason"] == reason,
            "Image unavailability reason differs")


def seed_visual_fixture(db_path: Path) -> tuple[dict, dict]:
    from local_crawler.extraction import extract_html_page
    from local_crawler.originals import OriginalStore
    from local_crawler.visual_source import _asset_id

    def chunk(kind, data):
        return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", zlib.crc32(kind + data))

    width, height = 256, 764
    near_limit_png = (PNG[:8] + chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 0, 0, 0, 0))
                      + chunk(b"IDAT", zlib.compress(b"\0" * ((width + 1) * height), level=0))
                      + chunk(b"IEND", b""))
    limited_data = base64.b64encode(near_limit_png).decode("ascii")
    data = base64.b64encode(PNG).decode("ascii")
    raw = (f'<html><head><title>Visual fixture</title></head><body><main><div itemprop="articleBody"><h1>Visual fixture</h1>'
           f'<p>Transport smoke checks a source image in an authored public article with source text.</p>'
           f'<h2>Chart</h2><figure><img alt="One pixel" src="data:image/png;base64,{data}">'
           f'<figcaption>Declared caption</figcaption></figure>'
           f'<img alt="Wire limit fixture" src="data:image/png;base64,{limited_data}">'
           '</div></main></body></html>').encode("ascii")
    obtained = datetime.now(UTC)
    originals = OriginalStore(db_path)
    page = extract_html_page(raw, VISUAL_URL)
    original = originals.save(raw, ".bin", url=VISUAL_URL, mime="text/html", fetched_at=obtained.timestamp())
    page.update(url=VISUAL_URL, final_url=VISUAL_URL, fetched_at=obtained.isoformat(),
                original=original, representation="html-extracted",
                devdocs={"representation": "html-extracted", "response_url": VISUAL_URL,
                         "retrieved_at": obtained.isoformat(), "raw_sha256": original["sha256"],
                         "content_sha256": hashlib.sha256(page["markdown"].encode()).hexdigest(),
                         "anchors": {}, "version_label": {"kind": "unknown", "value": None, "alias": False}})
    page = Archive(db_path).save_capture(page, fetched_at=obtained.timestamp())
    inventory = image_inventory(page, originals, archive_saved=True)
    args = inventory["embedded_images"][0]["read_source_image_hint"]["arguments"]
    require(inventory["embedded_images"][1]["reason"] == "image_wire_limit", "Wire limit fixture was admitted")
    parent = {"requested_url": VISUAL_URL, "final_url": VISUAL_URL, "captured_at": obtained.isoformat(),
              "raw_sha256": original["sha256"]}
    return args, args | {"asset_id": _asset_id(parent, page["embedded_images"][1])}


async def seed_pdf_fixture(project: Path) -> dict:
    """Produce a genuine two-page acquisition through the ordinary static parser, offline."""
    from io import BytesIO
    from pypdf import PdfWriter
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject
    from local_crawler.network import FetchResult
    from local_crawler.service import CrawlerService

    writer = PdfWriter()
    font = DictionaryObject({NameObject(key): NameObject(value) for key, value in (
        ("/Type", "/Font"), ("/Subtype", "/Type1"), ("/BaseFont", "/Helvetica"))})
    fonts = DictionaryObject({NameObject("/F1"): writer._add_object(font)})
    for number, (width, height) in enumerate(((96, 64), (64, 96)), 1):
        page = writer.add_blank_page(width=width, height=height)
        page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): fonts})
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 10 Tf 5 20 Td (Page {number}) Tj ET".encode())
        page[NameObject("/Contents")] = writer._add_object(stream)
    data = BytesIO()
    writer.write(data)

    class Offline:
        async def fetch(self, url, **kwargs):
            require(url == FIXTURE_RESOURCE, "Unexpected PDF fixture request")
            return FetchResult(url, data.getvalue(), "application/pdf", 200)

        async def aclose(self):
            pass

    cfg = Settings(db_path=project / "state/archive.db", document_root=project / "inbox",
                   decisions_api="off", openai_web_search="off", ddgs_search="off")
    service = CrawlerService(cfg, fetcher=Offline(), allow_local_files=False)
    try:
        page = await service.parse_document(FIXTURE_RESOURCE)
        args = page["read_pdf_page_hint"]["arguments"]
        require(args["capture_sha256"] == hashlib.sha256(data.getvalue()).hexdigest(),
                "PDF hint did not match the downloaded PDF")
        return args | {"page_number": 2}
    finally:
        await service.aclose()


def check_pdf(response, args):
    metadata = unwrap(response)
    text, image = response["content"]
    require(text["type"] == "text" and json.loads(text["text"]) == metadata, "PDF provenance mismatch")
    require(image["type"] == "image" and image["mimeType"] == "image/png", "Missing PDF page PNG")
    pixels = base64.b64decode(image["data"], validate=True)
    require(pixels.startswith(PNG[:8]) and metadata["image_sha256"] == hashlib.sha256(pixels).hexdigest()
            and metadata["page_number"] == 2 and metadata["height"] > metadata["width"]
            and metadata["parent"]["raw_sha256"] == args["capture_sha256"]
            and metadata["parent"]["acquisition_sha256"] == args["acquisition_sha256"]
            and metadata["pixels_delivered"] and not metadata["quote_eligible"]
            and len(json.dumps(response).encode()) <= MAX_IMAGE_WIRE_BYTES,
            "PDF page number, capture, delivery or hold changed")


OFFLINE_CHECKS = {
    "deep_research": ("/api/deep-research", {"query": "가상 연구소 연구원 수", "max_searches": 0}),
    "search_web": ("/api/web/search", {"query": "가상 연구소 XR-2", "language": "ko-KR"}),
    "batch_scrape": ("/api/batch-scrape", {"urls": ["file:///unread.pdf"], "save_to_archive": False}),
    "crawl_docs": ("/api/crawl", {"start_url": FIXTURE_URL, "max_depth": 0,
                                  "exclude_paths": ["/transport-fixture"]}),
    "scrape_url": ("/api/scrape", {"url": VISUAL_URL, "fields": ["metadata", "markdown"]}),
}


def check_reading(name, data):
    if name == "deep_research":
        usage = data["usage"]
        require(data["status"] == "evidence" and data["stop_reason"] == "search_limit"
                and not (data["answer"] or data["claims"] or data["sources"] or data["passages"] or data["gaps"])
                and all(usage[key] == 0 for key in ("pages", "searches", "model_requests", "usd")),
                "Deep research exceeded a zero search budget or reported unsupported evidence")
    elif name == "search_web":
        require(data["metadata_only"] and not data["attempts"] and not data["results"]
                and data["status"] == "error" and data["effective_query"] == "가상 연구소 XR-2",
                "Search hint did not respect the disabled providers")
    elif name == "batch_scrape":
        require(data["pages"][0]["reason"] == "invalid_public_url" and not data["save_to_archive"]
                and data["limits"]["http_requests"] == 0, "Local file admitted to a batch")
    elif name == "crawl_docs":
        require(not data["path_filter"]["start_url_included"], "Crawl exclusion lost")
    elif name == "scrape_url":
        require("metadata" in data and data["archive_saved"] and "Visual fixture" in data["markdown"]
                and data["read_archive_hint"]["expected_content_sha256"] == data["content_sha256"],
                "Selected HTML fields did not retain archive identity")


async def check_page_tools(call):
    for name, key in (("interact_page", "sessions"), ("manage_monitors", "monitors")):
        result = await call(name, {"operation": "list", "params": {}})
        require(result == {key: []}, "Initial list of public operations is not empty")
        blocked = await call(name, {"operation": "list", "params": {"profile_id": "local-only"}})
        require(blocked.get("error") and "local-only" not in str(blocked), "Private input was not rejected safely")


async def stdio_check(command, outside, env, image_args, limited_args, pdf_args) -> dict:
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
        require(len(names) == 35 and {"extract_data", "interact_page", "manage_monitors", "deep_research"} <= set(names),
                "Expected thirty-five MCP tools")
        await check_page_tools(rpc.tool)
        for tool in listed["tools"]:
            if tool["name"] == "scrape_url":
                require({"wait_for_selector", "wait_ms", "scroll", "include_frames", "mobile"}
                        <= set(tool["inputSchema"]["properties"]),
                        "STDIO scrape_url render options missing")
            if tool["name"] == "capture_page":
                require({"url", "full_page", "mobile"}
                        <= set(tool["inputSchema"]["properties"]),
                        "STDIO capture_page arguments missing")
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
        visual = check_image(await rpc.request("tools/call", {"name": "read_source_image", "arguments": image_args}))
        check_pdf(await rpc.request("tools/call", {"name": "read_pdf_page", "arguments": pdf_args}), pdf_args)
        for name, (_, args) in OFFLINE_CHECKS.items():
            check_reading(name, await rpc.tool(name, args))
        check_missing_image(await rpc.request("tools/call", {"name": "read_source_image",
            "arguments": image_args | {"asset_id": "../outside.png"}}), "invalid_asset_id")
        check_missing_image(await rpc.request("tools/call", {"name": "read_source_image",
            "arguments": limited_args}), "image_wire_limit")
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
        exported = await rpc.tool("export_citations", EXPORT_QUERY)
        check_export(exported, "STDIO")
        summary = {
            "status": "passed",
            "protocol_version": initialized["protocolVersion"],
            "tool_count": len(names),
            "tools": names,
            "archive_search": True,
            "archive_read": True,
            "pdf_page_pixels": True,
            "reading_checks": list(OFFLINE_CHECKS),
            "public_operations_and_private_rejection": True,
            "cached_scrape": True,
            "source_catalogue": True,
            "resource_listing": True,
            "docs_registry": True,
            "cached_docs_query": True,
            "cached_web_research": True,
            "cached_citation_export": True,
            "stdout_jsonrpc_only": True,
            **visual,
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
    """Windows can release the socket of an ended process a moment later on a busy computer."""
    for _ in range(20):
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.5)
            if probe.connect_ex(("127.0.0.1", port)) != 0:
                return True
        time.sleep(0.25)
    return False


def http_client_factory(**kwargs):
    kwargs.update(trust_env=False, follow_redirects=False)
    return httpx.AsyncClient(**kwargs)


def check_docs(result: dict, transport: str) -> None:
    require(result["status"] == "ok", f"{transport} cached docs query failed")
    require(result["sections"][0]["url"] == FIXTURE_URL, f"{transport} docs provenance missing")
    require("transportfixture" in result["sections"][0]["text"], f"{transport} docs text missing")
    require(result["limits"]["page_requests"] == 0, f"{transport} docs query used the network")


def check_research(result: dict, transport: str) -> None:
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


async def http_check(command, outside, env, token, image_args, limited_args, pdf_args) -> dict:
    port = available_port()
    origin = f"http://127.0.0.1:{port}"
    headers = {"Authorization": f"Bearer {token}"}
    argv = command + ["--transport", "http", "--host", "127.0.0.1", "--port", str(port)]
    # The Windows entry point launches a child interpreter. Own the whole tree from creation.
    if os.name == "nt":
        process = OwnedProcess(argv, cwd=outside, env=env).start()
    else:
        process = await spawn(argv, outside, env)
    try:
        async with httpx.AsyncClient(base_url=origin, trust_env=False, timeout=3) as rest:
            async with asyncio.timeout(90):
                while True:
                    running = process.is_running() if isinstance(process, OwnedProcess) else process.returncode is None
                    require(running, "HTTP subprocess exited during startup")
                    try:
                        ready = await rest.get("/health", headers=headers)
                        if ready.status_code == 200:
                            break
                    except (httpx.ConnectError, httpx.ReadTimeout):  # a busy computer answers the first call late
                        pass
                    await asyncio.sleep(0.2)
            require(sorted(ready.json()["tools"]) == sorted(TOOL_NAMES), "HTTP health tool catalogue mismatch")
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
                                bearer_token=token, ddgs_search="off", openai_web_search="off",
                                decisions_api="off")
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
                             "/api/web/research", "/api/capture-page", "/api/page", "/api/monitors", "/v2/monitor"):
                require((await rest.post(endpoint, json={})).status_code == 401,
                        "New REST endpoint authentication was bypassed")
            require((await rest.post("/api/capture-page", headers=headers | {"Origin": "https://untrusted.example"},
                                     json={"url": FIXTURE_URL})).status_code == 403,
                    "Capture REST accepted browser origin")
            for path, key in (("/api/page", "sessions"), ("/api/monitors", "monitors")):
                listing = await rest.post(path, headers=headers, json={"operation": "list", "params": {}})
                require(listing.status_code == 200 and listing.json() == {key: []}, "REST public listing failed")
                private = await rest.post(path, headers=headers, json={"operation": "login_list", "params": {}})
                require(private.status_code == 422, "REST private operation was accepted")
            monitors = await rest.get("/v2/monitor", headers=headers)
            require(monitors.json() == {"success": True, "data": []}, "Monitor wire listing failed")
            cap_denied = await rest.post("/api/capture-page", headers=headers, json={"url": FIXTURE_URL})
            require(cap_denied.status_code == 400, "Disabled browser capture_page was accepted")
            mapped = await rest.post("/api/docs/map", headers=headers, json={})
            require(bool(mapped.json()["sites"]), "REST documentation registry missing")
            docs = await rest.post("/api/docs/query", headers=headers, json=DOCS_QUERY)
            check_docs(docs.json(), "REST")
            researched = await rest.post("/api/web/research", headers=headers, json=RESEARCH_QUERY)
            require(researched.status_code == 200, "REST cached research request failed")
            check_research(researched.json(), "REST")
            exported = await rest.post("/api/citations/export", headers=headers, json=EXPORT_QUERY)
            check_export(exported.json(), "REST")
            image_route = "/api/archive/source-image"
            require((await rest.post(image_route, json=image_args)).status_code == 401, "Image REST is public")
            require((await rest.post(image_route, headers=headers | {"Origin": "https://untrusted.example"},
                                     json=image_args)).status_code == 403, "Image REST accepted browser origin")
            rpc_call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                        "params": {"name": "read_source_image", "arguments": image_args}}
            require((await rest.post("/mcp/", json=rpc_call)).status_code == 401, "Image MCP is public")
            require((await rest.post("/mcp/", headers=headers | {"Origin": "https://untrusted.example"},
                                     json=rpc_call)).status_code == 403, "Image MCP accepted browser origin")
            metadata = (await rest.post(image_route, headers=headers, json=image_args)).json()
            for name, (route, args) in OFFLINE_CHECKS.items():
                require((await rest.post(route, json=args)).status_code == 401, f"{name} accepted no bearer")
                check_reading(name, (await rest.post(route, json=args, headers=headers)).json())
            pdf_route = "/api/archive/pdf-page"
            require((await rest.post(pdf_route, json=pdf_args)).status_code == 401, "PDF REST is public")
            info = (await rest.post(pdf_route, json=pdf_args, headers=headers, timeout=20)).json()
            require(info["page_number"] == 2 and info["visual_status"] == "metadata_only"
                    and not info["pixels_delivered"] and not info["quote_eligible"] and "data" not in info,
                    "PDF REST did not preserve the metadata-only response and quote hold")
            require(metadata["pixel_delivery"] == "mcp_only" and metadata["pixels_delivered"] is False
                    and metadata["visual_status"] == "metadata_only" and "data" not in metadata,
                    "Image REST misrepresented image delivery")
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

            async def call(name, args):
                return (await mcp.call_tool(name, args)).data

            await check_page_tools(call)
            image = await mcp.call_tool("read_source_image", image_args)
            pdf = await mcp.call_tool("read_pdf_page", pdf_args)
            check_pdf({"content": [item.model_dump() for item in pdf.content],
                       "structuredContent": pdf.structured_content, "isError": pdf.is_error}, pdf_args)
            for name, (_, args) in OFFLINE_CHECKS.items():
                check_reading(name, (await mcp.call_tool(name, args)).data)
            visual = check_image({"content": [item.model_dump() for item in image.content],
                                  "structuredContent": image.structured_content, "isError": image.is_error})
            missing = await mcp.call_tool("read_source_image", image_args | {"url": "file:///private.png"})
            check_missing_image({"content": [item.model_dump() for item in missing.content],
                                 "structuredContent": missing.structured_content}, "invalid_archive_url")
            limited = await mcp.call_tool("read_source_image", limited_args)
            check_missing_image({"content": [item.model_dump() for item in limited.content],
                                 "structuredContent": limited.structured_content}, "image_wire_limit")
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
            exported = await mcp.call_tool("export_citations", EXPORT_QUERY)
            check_export(exported.data, "HTTP MCP")
        summary = {
            "status": "passed",
            "binding": "127.0.0.1",
            "ephemeral_port": True,
            "real_tcp_socket": True,
            **visual,
            "pdf_page_pixels": True,
            "reading_checks": list(OFFLINE_CHECKS),
            "public_operations_and_private_rejection": True,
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
        if isinstance(process, OwnedProcess):
            require(process.close(), "HTTP process tree did not exit")
        else:
            await reap(process)
            require(process.returncode is not None, "HTTP process did not exit")
    require(socket_closed(port), "HTTP child left the listening socket open")
    summary["subprocess_reaped"] = True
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
    env.update(PYTHONUTF8="1", MCP_BEARER_TOKEN=token, CRAWLER_DDGS_SEARCH="off",
               CRAWLER_OPENAI_WEB_SEARCH="off", CRAWLER_DECISIONS_API="off")
    # Leave room for nested capture paths during Windows temporary directory cleanup.
    prefix = "lc-" if os.name == "nt" else "local-crawler-transport-smoke-"
    with tempfile.TemporaryDirectory(prefix=prefix) as directory:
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
        image_args, limited_args = seed_visual_fixture(project / "state/archive.db")
        pdf_args = await seed_pdf_fixture(project)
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
        stdio_report = await stdio_check(command, outside, env, image_args, limited_args, pdf_args)
        http_report = await http_check(command, outside, env, token, image_args, limited_args, pdf_args)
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
