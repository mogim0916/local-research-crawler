"""Compact archive views retain offline evidence through MCP, REST and the CLI."""

import json
import os
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client

from local_crawler.config import Settings
from local_crawler.server import build_mcp, create_http_app
from local_crawler.service import CrawlerService


URL = "https://research.example/reviewed-paper"
TOKEN = "archive-projection-test-token-longer-than-32-characters"


class OfflineFetcher:
    async def fetch(self, *_args, **_kwargs):
        raise AssertionError("Archive reads must not use the network")

    async def aclose(self):
        pass


@pytest.fixture
def saved_service(tmp_path):
    settings = Settings(db_path=tmp_path / "archive.db", document_root=tmp_path / "inbox",
                        bearer_token=TOKEN)
    service = CrawlerService(settings, fetcher=OfflineFetcher())
    service.archive.save({
        "url": URL, "title": "Reviewed paper", "engine": "jats",
        "markdown": "An archived finding. " * 50,
        "full_text": False,
        "quality": {"body_usable": False, "status": "needs_review",
                    "body_usable_reasons": ["reviewed_extraction_hold"],
                    "reviewed_extraction_findings": [{"decision": "hold_extraction",
                                                       "reason": "Check source symbols"}]},
        "warnings": ["Check source symbols"],
        "tables": [{"id": "table/1", "xml": '<table key="x">한글 ∑😀</table>' * 300}],
    }, fetched_at=1_700_000_000.0)
    return service


@pytest.mark.asyncio
async def test_mcp_compact_body_and_lossless_field_keep_archive_unchanged(saved_service):
    before = saved_service.archive.get(URL, 10**12)
    async with Client(build_mcp(saved_service)) as client:
        tools = await client.list_tools()
        schema = next(tool.inputSchema for tool in tools if tool.name == "read_archive")
        assert "field" in schema["properties"]
        response = (await client.call_tool("read_archive", {"url": URL, "max_chars": 100})).data
        assert response["markdown"] == before["markdown"][:100]
        assert response["full_text"] is False
        assert response["quality"]["body_usable"] is False
        assert response["quality"]["reviewed_extraction_hold_present"] is True
        assert "tables" not in response and "/tables" in response["metadata_fields"]
        assert len(json.dumps(response, ensure_ascii=False, separators=(",", ":")).encode()) <= 49152
        chunks, offset = [], 0
        while True:
            part = (await client.call_tool("read_archive", {
                "url": URL, "field": "/tables/0/xml", "offset": offset, "max_chars": 1500,
            })).data
            chunks.append(part["value_json"])
            if part["next_offset"] is None:
                break
            assert part["next_offset"] > offset
            offset = part["next_offset"]
        assert json.loads("".join(chunks)) == before["tables"][0]["xml"]
    assert saved_service.archive.get(URL, 10**12) == before


def test_rest_accepts_field_and_rejects_missing_pointer_without_writes(saved_service):
    before = saved_service.archive.get(URL, 10**12)
    headers = {"Authorization": f"Bearer {TOKEN}"}
    with TestClient(create_http_app(saved_service.settings, saved_service)) as client:
        response = client.post("/api/archive/read", headers=headers,
                               json={"url": URL, "field": "/tables/0/id"})
        assert response.status_code == 200
        assert json.loads(response.json()["value_json"]) == "table/1"
        invalid = client.post("/api/archive/read", headers=headers,
                              json={"url": URL, "field": "/tables/999"})
        assert invalid.status_code == 400
        assert "does not exist" in invalid.json()["error"]
    assert saved_service.archive.get(URL, 10**12) == before


def test_cli_field_matches_rest_value(saved_service, tmp_path):
    env = os.environ | {"CRAWLER_DB_PATH": str(saved_service.settings.db_path),
                        "PYTHONIOENCODING": "utf-8"}
    result = subprocess.run([
        sys.executable, "-m", "local_crawler.server", "--project-dir", str(tmp_path),
        "read", URL, "--field", "/tables/0/id",
    ], env=env, capture_output=True, text=True, encoding="utf-8", timeout=30, check=True)
    assert json.loads(json.loads(result.stdout)["value_json"]) == "table/1"
