"""Independent acceptance checks frozen before either candidate is reviewed."""
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import subprocess
import sys

import pytest
from fastapi.testclient import TestClient
from fastmcp import Client

from local_crawler.config import Settings
from local_crawler.service import CrawlerService
from local_crawler.server import build_mcp, create_http_app

TOKEN = "synthetic-acceptance-token-at-least-32-characters"
AUTH = {"Authorization": "Bearer " + TOKEN}
ORIGINAL_TOOLS = {
    "scrape_url", "crawl_docs", "search_news", "search_papers", "search_literature",
    "resolve_paper", "read_paper", "search_web", "search_filings", "search_public_documents",
    "parse_document", "search_archive", "read_archive", "list_sources", "discover_resources",
}
EMPTY = {"document_count": 0, "markdown_chars": 0, "by_engine": {}}
ROWS = [
    ("https://example.org/a", "Title A", "# 연구\n한글 🧠 e\u0301", "z-jats"),
    ("https://example.org/b", "Title B", "Physics \x00 after the NUL\n", "a-html"),
    ("https://example.org/c", "Title C", "x" * 100_003, "a-html"),
]
EXPECTED = {"document_count": 3, "markdown_chars": sum(len(r[2]) for r in ROWS),
            "by_engine": {"a-html": 2, "z-jats": 1}}


def create_db(path, rows=ROWS):
    path.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE archive_pages (
                url TEXT PRIMARY KEY NOT NULL, title TEXT NOT NULL,
                markdown TEXT NOT NULL, engine TEXT NOT NULL,
                published_at TEXT, payload TEXT NOT NULL, fetched_at REAL NOT NULL);
            CREATE VIRTUAL TABLE archive_fts USING fts5(
                url UNINDEXED, title, markdown, tokenize='unicode61');
        """)
        for url, title, markdown, engine in rows:
            payload = json.dumps(dict(url=url, title=title, markdown=markdown,
                                      engine=engine, warning="synthetic"), ensure_ascii=False)
            db.execute("INSERT INTO archive_pages VALUES (?,?,?,?,?,?,?)",
                       (url, title, markdown, engine, None, payload, 1730000000.0))
            db.execute("INSERT INTO archive_fts VALUES (?,?,?)", (url, title, markdown))
        if rows:
            db.execute("INSERT INTO archive_fts VALUES (?,?,?)", rows[0][:3])


def logical_snapshot(path):
    with sqlite3.connect(path.as_uri() + "?mode=ro", uri=True) as db:
        return (db.execute("PRAGMA journal_mode").fetchall(),
                db.execute("SELECT type,name,sql FROM sqlite_master ORDER BY name").fetchall(),
                db.execute("SELECT * FROM archive_pages ORDER BY url").fetchall(),
                db.execute("SELECT rowid,* FROM archive_fts ORDER BY rowid").fetchall())


def cli(project, cwd):
    env = {k: v for k, v in os.environ.items()
           if k not in {"MCP_BEARER_TOKEN", "OPENALEX_API_KEY", "SEARXNG_URL",
                        "SCHOLARLY_CONTACT_EMAIL", "SEC_CONTACT_EMAIL"}
           and not k.startswith("CRAWLER_")}
    env["PYTHONUTF8"] = "1"
    env["PYTHONPATH"] = str(Path(__file__).parent / "offline_guard")
    result = subprocess.run(
        [sys.executable, "-m", "local_crawler", "--project-dir", str(project), "stats"],
        cwd=cwd, env=env, capture_output=True, text=True, encoding="utf-8", timeout=30)
    assert result.returncode == 0, result.stderr
    return json.loads(result.stdout)


def assert_stats(value, expected):
    assert value == expected
    assert type(value["document_count"]) is int
    assert type(value["markdown_chars"]) is int
    assert list(value["by_engine"]) == sorted(value["by_engine"])


def test_cli_missing_is_zero_and_creates_nothing(tmp_path):
    project = tmp_path / "project"
    project.mkdir()
    (project / ".env").write_text('CRAWLER_DB_PATH="없는 자료 #/archive.db"\n', encoding="utf-8")
    before = sorted(str(p.relative_to(project)) for p in project.rglob("*"))
    assert_stats(cli(project, tmp_path), EMPTY)
    assert sorted(str(p.relative_to(project)) for p in project.rglob("*")) == before


@pytest.mark.parametrize("rows,expected", [(ROWS, EXPECTED), ([], EMPTY)])
def test_cli_existing_is_correct_and_read_only(tmp_path, rows, expected):
    project = tmp_path / "project"
    db_path = project / "자료 #" / "archive.db"
    create_db(db_path, rows)
    (project / ".env").write_text('CRAWLER_DB_PATH="자료 #/archive.db"\n', encoding="utf-8")
    before = logical_snapshot(db_path)
    digest = hashlib.sha256(db_path.read_bytes()).hexdigest()
    assert_stats(cli(project, tmp_path), expected)
    assert logical_snapshot(db_path) == before
    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == digest


class NoNetwork:
    async def fetch(self, *args, **kwargs):
        raise AssertionError("Statistics attempted external fetch")

    async def aclose(self):
        pass


@pytest.fixture
def service(tmp_path):
    db_path = tmp_path / "archive.db"
    create_db(db_path)
    service = CrawlerService(Settings(db_path=db_path, document_root=tmp_path / "inbox",
                                      bearer_token=TOKEN), fetcher=NoNetwork())
    return service


@pytest.mark.asyncio
async def test_service_correct_read_only_and_search_still_works(service):
    before = logical_snapshot(service.settings.db_path)
    assert_stats(service.archive_stats(), EXPECTED)
    assert service.search_archive("Physics")[0]["url"] == ROWS[1][0]
    assert logical_snapshot(service.settings.db_path) == before
    await service.aclose()


@pytest.mark.asyncio
async def test_mcp_real_protocol_list_and_call(service):
    before = logical_snapshot(service.settings.db_path)
    async with Client(build_mcp(service)) as client:
        names = {t.name for t in await client.list_tools()}
        assert names == ORIGINAL_TOOLS | {"archive_stats"}
        value = await client.call_tool("archive_stats", {})
        assert_stats(value.data, EXPECTED)
    assert logical_snapshot(service.settings.db_path) == before


def test_rest_correct_bearer_origin_and_schema(service):
    before = logical_snapshot(service.settings.db_path)
    with TestClient(create_http_app(service.settings, service), base_url="http://localhost") as c:
        for headers in ({}, {"Authorization": "Bearer wrong"}):
            assert c.post("/api/archive/stats", headers=headers, json={}).status_code == 401
        assert c.post("/api/archive/stats", headers={**AUTH, "Origin": "https://example.org"},
                      json={}).status_code == 403
        response = c.post("/api/archive/stats", headers=AUTH, json={})
        assert response.status_code == 200
        assert_stats(response.json(), EXPECTED)
        operation = c.get("/openapi.json", headers=AUTH).json()["paths"]["/api/archive/stats"]["post"]
        assert operation["operationId"] == "archive_stats"
        assert operation["security"]
    assert logical_snapshot(service.settings.db_path) == before
