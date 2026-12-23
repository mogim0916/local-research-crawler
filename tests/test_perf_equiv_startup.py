"""Cold entry points and runtime introspection of the deferred MCP builder."""

import json
import os
from pathlib import Path
import subprocess
import sys

import pytest

import local_crawler


@pytest.fixture
def run_cold(tmp_path):
    src = Path(local_crawler.__file__).resolve().parents[1]
    env = {name: value for name, value in os.environ.items()
           if not name.startswith(("CRAWLER_", "MCP_")) and not name.endswith("_KEY")}
    env.update(PYTHONPATH=str(src), CRAWLER_DECISIONS_API="off")

    def run(code):
        source = (
            "from pathlib import Path\n"
            "import local_crawler\n"
            f"assert Path(local_crawler.__file__).resolve().parents[1] == Path({str(src)!r})\n"
            + code
        )
        return subprocess.run(
            [sys.executable, "-B", "-X", "utf8", "-c", source],
            env=env, cwd=tmp_path, capture_output=True, encoding="utf-8", check=True, timeout=30,
        ).stdout

    return run


@pytest.mark.parametrize("command", ["--help", "doctor"])
def test_cold_cli_does_not_import_mcp(run_cold, command):
    output = run_cold(f"""
import sys
import local_crawler.server as server
assert "fastmcp" not in sys.modules
sys.argv = ["local-crawler", {command!r}]
try:
    server.main()
except SystemExit as exc:
    assert exc.code == 0
assert "fastmcp" not in sys.modules
""")
    if command == "--help":
        assert "Local research tools for models and humans" in output
    else:
        report = json.loads(output)
        assert "research_web" in report["tools"]
        assert report["decisions_api_mode"] == "off"
        assert report["openai_key_configured"] is False
        assert "network" not in report


def test_cold_server_defers_markdown_converter_until_rendering(run_cold):
    run_cold("""
import sys
import local_crawler.server
from local_crawler.extraction import extract_html_page

assert "markdownify" not in sys.modules
assert "local_crawler._html_markdown" not in sys.modules
html = (b'<main><div id="main-content"><div data-book-content="true" data-type="page"'
        b' class="chapter-content-module" id="page-section"><h2>Public source</h2>'
        b'<p>Faithful authored paragraph.</p></div></div></main>')
page = extract_html_page(html, "https://openstax.org/books/example/pages/1-introduction")
assert page["engine"] == "markdownify:openstax-textbook"
assert "Faithful authored paragraph." in page["markdown"]
assert "local_crawler._html_markdown" in sys.modules and "markdownify" not in sys.modules
""")


def test_direct_mcp_import_resolves_runtime_annotations_before_build(run_cold):
    run_cold("""
import inspect
import sys
from typing import get_type_hints

import local_crawler.server as server
from local_crawler.service import CrawlerService

assert "fastmcp" not in sys.modules
assert "build_mcp" in dir(server)
from local_crawler.server import build_mcp
from fastmcp import FastMCP
assert server.FastMCP is FastMCP
assert build_mcp is server.build_mcp
assert build_mcp.__name__ == "build_mcp"
assert tuple(inspect.signature(build_mcp).parameters) == ("service",)
assert get_type_hints(build_mcp) == {"service": CrawlerService, "return": FastMCP}
""")


def test_direct_http_factory_preloads_mcp_before_listener_setup(run_cold):
    run_cold("""
import sys
from typing import get_type_hints
from fastapi import FastAPI

import local_crawler.server
assert "fastmcp" not in sys.modules
from local_crawler.server import create_http_app
assert "fastmcp" in sys.modules
assert get_type_hints(create_http_app)["return"] is FastAPI
""")


def test_http_cli_preloads_mcp_before_reserving_listener(run_cold):
    run_cold("""
import sys

from local_crawler import server
from local_crawler.desktop import sockets

def simulated_reserve(port, host):
    assert "fastmcp" in sys.modules
    raise OSError("synthetic port failure")

sockets.reserve_socket = simulated_reserve
assert "fastmcp" not in sys.modules
sys.argv = ["local-crawler", "--transport", "http"]
try:
    server.main()
except SystemExit as exc:
    assert exc.code == 1
else:
    raise AssertionError("HTTP startup did not reach the simulated listener")
""")
