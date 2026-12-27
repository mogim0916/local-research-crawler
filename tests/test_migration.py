"""No server, service, network or environment file is needed for these checks."""

import argparse
import json
import re
import sys
import tomllib
from pathlib import Path

import pytest

from local_crawler import migration, migration_cli
from local_crawler.config import Settings


@pytest.fixture
def parser(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    root = argparse.ArgumentParser(prog="local-crawler")
    root.add_argument("--project-dir", type=Path)
    migration_cli.register(root.add_subparsers(dest="command"))
    return root


def _installed():
    return set(migration.REQUIRED_TOOLS), set(migration.REQUIRED_ROUTES)


def _check(parser, capsys, settings, probe, *, status=0):
    args = parser.parse_args(["--project-dir", ".", "migration-check"])
    assert migration_cli.run(args, settings, probe=probe) == status
    out, err = capsys.readouterr()
    assert not err and "PRIVATE" not in out
    report = json.loads(out)
    assert report["ok"] is (status == 0)
    return report


def test_every_declared_dependency_is_looked_for():
    text = (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    declared = tomllib.loads(text)["project"]["dependencies"]
    names = {re.match(r"[\w-]+", d)[0].replace("-", "_") for d in declared if sys.platform == "win32" or "win32" not in d}
    modules = {"markdown_it_py": "markdown_it", "beautifulsoup4": "bs4", "fonttools": "fontTools", "python_dotenv": "dotenv"}
    assert {modules.get(name, name) for name in names} | {"h2"} == set(migration._CORE)


def test_optional_absence_and_no_db(parser, capsys, monkeypatch):
    monkeypatch.setattr(migration, "_found", lambda name: name in migration._CORE)
    monkeypatch.setattr(migration.metadata, "version", lambda name: None)
    settings = Settings(db_path=Path("PRIVATE.sqlite"), browser_executable="PRIVATE", ddgs_search="off",
                        bearer_token="change-me-" + "x" * 40)
    report = _check(parser, capsys, settings, _installed)
    assert report["configuration"]["http_token_ready"] is False
    assert report["configuration"]["browser_mode"] == "off"
    assert report["optional_missing_modules"]["browser"] == ["playwright"]
    assert not report["firecrawl_sdk"]["module_found"] and report["optional"]
    assert not report["fixes"] and "CRAWLER_DDGS_SEARCH" in str(report)
    assert list(Path.cwd().iterdir()) == []


def test_effective_settings_and_version_without_echo(parser, capsys, monkeypatch):
    monkeypatch.setattr(migration, "_found", lambda name: True)
    monkeypatch.setattr(migration.metadata, "version", lambda name: "4.63.0" if name == "firecrawl-py" else "PRIVATE")
    settings = Settings(profile="full", browser="auto", browser_executable="PRIVATE", searxng_url="https://PRIVATE",
                        bearer_token="PRIVATE" * 6, webhook_secret="PRIVATE", openai_api_key="PRIVATE",
                        openai_web_search="on", llm="on")
    tools, routes = _installed()
    tools.add("PRIVATE")
    routes.add(("POST", "/v2/PRIVATE"))
    report = _check(parser, capsys, settings, lambda: (tools, routes))
    config = report["configuration"]
    assert config["http_token_ready"] and config["profile"] == "full" and config["browser_mode"] == "auto"
    assert config["searxng_configured"] and config["llm_enabled"] and config["openai_web_search_enabled"]
    assert report["firecrawl_sdk"] == {"module_found": True, "versions": {"firecrawl-py": "4.63.0"}}
    assert report["v2"]["registered"] == report["v2"]["required"] == 41
    assert report["mcp"]["registered"] == report["mcp"]["required"]
    assert report["unchecked"]


def test_missing_exact_methods_paths_and_tools(parser, capsys, monkeypatch):
    monkeypatch.setattr(migration, "_found", lambda name: True)
    tools, routes = _installed()
    missing_tools = {"scrape_url", "batch_scrape", "start_crawl", "manage_monitors", "interact_page",
                     "extract_data", "map_docs", "capture_page", "parse_document", "research_web", "deep_research"}
    missing_routes = {
        ("POST", "/v2/agent"), ("GET", "/v2/agent/{jobId}"),
        ("POST", "/v2/crawl"), ("GET", "/v2/batch/scrape/{id}/errors"), ("GET", "/v2/parse/formats"),
        ("GET", "/v2/extract/{id}"), ("POST", "/v2/browser/{session_id}/execute"),
        ("DELETE", "/v2/interact/{session_id}"), ("POST", "/v2/scrape/{session_id}/interact"),
        ("GET", "/v2/monitor/{monitorId}/checks/{checkId}"), ("PATCH", "/v2/monitor/{monitorId}"),
    }
    routes -= missing_routes
    routes.update({("PUT", "/v2/monitor/{monitorId}"), ("GET", "/v2/monitor/PRIVATE"), ("PATCH", "/v2/agent")})
    report = _check(parser, capsys, Settings(), lambda: (tools - missing_tools, routes), status=1)
    assert report["mcp"]["missing"] == sorted(missing_tools)
    assert report["v2"]["missing"] == sorted(" ".join(pair) for pair in missing_routes)
    assert report["fixes"]


def test_no_registration_is_not_success(parser, capsys, monkeypatch):
    monkeypatch.setattr(migration, "_found", lambda name: True)
    report = _check(parser, capsys, Settings(), lambda: (set(), set()), status=1)
    assert report["mcp"]["registered"] == report["v2"]["registered"] == 0
    assert len([item for item in report["v2"]["missing"] if "/monitor" in item]) == 8


def test_undiscoverable_dependency(parser, capsys, monkeypatch):
    def find(name):
        if name == "fastmcp":
            raise ImportError("PRIVATE")
        return None if name == "fastapi" else object()

    monkeypatch.setattr(migration.util, "find_spec", find)
    report = _check(parser, capsys, Settings(), _installed, status=1)
    assert set(report["missing_modules"]) == {"fastmcp", "fastapi"}
    assert "pip install" in str(report["fixes"])


def test_probe_failure_distinct_from_empty_registration(parser, capsys, monkeypatch):
    def fail(*args):
        raise RuntimeError("PRIVATE / credential")

    monkeypatch.setattr(migration.metadata, "version", fail)
    report = _check(parser, capsys, Settings(), fail, status=1)
    assert report["v2"]["missing"] is None and report["mcp"]["registered"] is None
    assert report["fixes"] and not report["firecrawl_sdk"]["versions"]


def test_parse_record_and_summary(parser, capsys):
    def no_probe():
        pytest.fail("usage-ledger must not construct a server")

    def run(*args):
        parsed = parser.parse_args(["usage-ledger", *args])
        assert migration_cli.run(parsed, Settings(), probe=no_probe) == 0
        return json.loads(capsys.readouterr().out)

    record = run("record", "--category", "research", "--tool", "research_web", "--outcome", "other",
                 "--reason", "quality")
    assert "recorded_at" in record
    summary = run("summary", "--days", "7")
    assert summary["days"] == 7 and summary["fallback_reasons"] == {"quality": 1}


def test_invalid_record_has_no_side_effect(parser, capsys):
    parsed = parser.parse_args("usage-ledger record --category login --tool login --outcome unresolved".split())
    assert migration_cli.run(parsed, Settings(), probe=None) == 1
    assert "사유" in json.loads(capsys.readouterr().out)["error"]
    assert not list(Path.cwd().iterdir())


@pytest.mark.parametrize("args", [
    "migration-check PRIVATE", "usage-ledger PRIVATE", "usage-ledger record --category PRIVATE",
    "usage-ledger summary --days PRIVATE", "usage-ledger summary --file PRIVATE",
    "usage-ledger summary --days 1_0", "usage-ledger summary --days 0000001",
    "usage-ledger summary --days 2 --PRIVATE", "usage-ledger record --tool https://PRIVATE/한글",
])
def test_invalid_cli_never_echoes_input(parser, capsys, args):
    with pytest.raises(SystemExit) as error:
        parser.parse_args(args.split())
    assert error.value.code == 2
    out, err = capsys.readouterr()
    assert not out and "PRIVATE" not in err and json.loads(err)["ok"] is False


def test_sanitized_storage_error(parser, capsys, monkeypatch):
    def fail(*args, **kwargs):
        raise OSError("PRIVATE")

    monkeypatch.setattr(migration_cli.ledger, "summary", fail)
    assert migration_cli.run(parser.parse_args(["usage-ledger", "summary"]), Settings(), probe=None) == 1
    out = capsys.readouterr().out
    assert "PRIVATE" not in out and json.loads(out)["error"]
