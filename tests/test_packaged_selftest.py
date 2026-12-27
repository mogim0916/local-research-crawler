"""Run the shipped offline checks from source before freezing."""
from functools import wraps
from pathlib import Path

import pytest

from local_crawler.desktop.selftest import run_self_test
from local_crawler.service import CrawlerService


def test_wheel_and_windows_bundle_supply_the_timezone_database():
    import tomllib

    from packaging.requirements import Requirement

    root = Path(__file__).resolve().parents[1]
    project = tomllib.loads((root / "pyproject.toml").read_text(encoding="utf-8"))["project"]
    requires = {item.name: item for item in map(Requirement, project["dependencies"])}
    assert "tzdata" in requires
    tz = requires["tzdata"]
    assert tz.marker is None or tz.marker.evaluate({"sys_platform": "win32", "platform_system": "Windows"})
    lock = (root / "requirements-windows.lock").read_text(encoding="utf-8")
    version = next(line.split("==", 1)[1].strip() for line in lock.splitlines() if line.startswith("tzdata=="))
    assert version in tz.specifier


def test_shipped_selftest_uses_authored_bytes_and_no_network():
    result = run_self_test()
    assert result["status"] == "passed" and result["network_attempts"] == 0
    assert all(value == "passed" for value in result["checks"].values())
    assert result["checks"]["monitor_timezones"] == "passed"
    assert {"pdf", "pdf_page_renderer", "docx", "epub_spine", "html", "tool_catalogue"} <= result["checks"].keys()
    assert {"archive_encrypted_snapshot", "archive_database_restore", "archive_original_restore",
            "archive_unchanged_reuses_objects", "archive_v2_activation"} <= result["checks"].keys()
    assert {"research_mcp_catalogue", "research_web_optional_defaults", "research_web_body",
            "research_web_source_offsets", "research_web_literal_fidelity", "research_web_no_network",
            "source_image_unavailable"} <= result["checks"].keys()


def test_shipped_selftest_rejects_an_entry_that_returns_no_source_passages(monkeypatch):
    original = CrawlerService.research_web
    original_cwd = Path.cwd()
    calls = []

    @wraps(original)
    async def no_read(self, query, **kwargs):
        calls.append({"query": query, **kwargs})
        return {"sections": [], "failed_urls": []}

    monkeypatch.setattr(CrawlerService, "research_web", no_read)
    with pytest.raises(ValueError, match="research_web_body"):
        run_self_test()
    assert len(calls) == 1
    assert calls[0]["query"] == "Synthetic mythology"
    assert calls[0]["urls"] == ["https://example.invalid/selftest-research"]
    assert calls[0]["max_pages"] == 3 and calls[0]["ttl_hours"] == 24
    assert Path.cwd() == original_cwd
