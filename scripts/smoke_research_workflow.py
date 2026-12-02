"""Exercise the installed project's new research workflow through actual STDIO MCP."""

import asyncio
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sys

from smoke_transports import StdioRPC, spawn, reap, require

ROOT = Path(__file__).resolve().parents[1]
ARTIFACTS = ROOT / "data/research-expansion/mcp-smoke"
REPORT = ROOT / "docs/research/expansion/mcp-workflow-smoke.json"


async def main():
    process = await spawn([sys.executable, "-m", "local_crawler", "--project-dir", str(ROOT),
                           "--transport", "stdio"], ROOT, os.environ | {"PYTHONUTF8": "1"}, stdio=True)
    report = {"captured_at": datetime.now(timezone.utc).isoformat(),
              "transport": "actual subprocess STDIO MCP", "status": "started"}
    ARTIFACTS.mkdir(parents=True, exist_ok=True)
    try:
        rpc = StdioRPC(process)
        await rpc.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                          "clientInfo": {"name": "research-workflow-smoke", "version": "1"}})
        await rpc.initialized()
        catalogue = await rpc.request("tools/list", {})
        names = [tool["name"] for tool in catalogue["tools"]]
        require({"search_literature", "resolve_paper", "read_paper", "search_web", "search_filings"}
                <= set(names), "Expanded MCP catalogue missing")
        found = await rpc.tool("search_literature", {
            "query": "ventromedial prefrontal cortex moral judgment",
            "sources": ["crossref", "openalex"], "discipline": "psychology", "limit": 6,
        })
        require(bool(found["results"]), "Live scholarly search returned no metadata")
        resolved = await rpc.tool("resolve_paper", {
            "identifier": "10.1016/j.neuron.2010.03.003", "sources": ["openalex"],
        })
        require(bool(resolved["results"]), "Exact scholarly resolution failed")
        # An independent known OA paper checks reliable full-text acquisition;
        # this does not pretend the search result or moral judgment paper was read.
        read = await rpc.tool("read_paper", {"identifier": "PMC4383902", "ttl_hours": 0})
        require(read["status"] == "read", "Actual official PMC body could not be read")
        page = read["document"]
        require(page["full_text"] is True and page["engine"] == "jats", "Not a structured article body")
        fragments, offset = [], 0
        while True:
            chunk = await rpc.tool("read_archive", {"url": page["url"], "offset": offset, "max_chars": 12000})
            fragments.append(chunk["markdown"])
            if chunk["next_offset"] is None:
                break
            offset = chunk["next_offset"]
        reconstructed = "".join(fragments)
        require(reconstructed == page["markdown"], "Archive chunk reconstruction differs from the article")
        hits = await rpc.tool("search_archive", {"query": "Europe PMC", "limit": 50})
        require(any(hit["url"] == page["url"] for hit in hits), "Saved full text not searchable")
        paths = {}
        for name, value in (("search", found), ("resolution", resolved), ("read", read)):
            path = ARTIFACTS / (name + ".json")
            path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
            paths[name] = {"path": str(path.relative_to(ROOT)),
                           "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
        report.update(status="passed", tool_count=len(names), tools=names,
                      live_search_results=len(found["results"]), live_search_sources=found["sources"],
                      resolved_title=resolved["results"][0]["title"],
                      fulltext_title=page["title"], fulltext_url=page["url"],
                      fulltext_chars=len(reconstructed), archive_chunks=len(fragments),
                      archive_roundtrip=True, archive_search=True,
                      fulltext_is_independent_smoke_fixture=True, artifacts=paths)
    except Exception as exc:
        report.update(status="failed", error_type=type(exc).__name__, error=str(exc))
        raise
    finally:
        await reap(process, graceful_stdio=True)
        report["subprocess_reaped"] = process.returncode is not None
        REPORT.parent.mkdir(parents=True, exist_ok=True)
        REPORT.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(json.dumps({key: report.get(key) for key in
                          ("status", "tool_count", "live_search_results", "fulltext_chars", "archive_roundtrip")}),
              flush=True)


if __name__ == "__main__":
    asyncio.run(main())
