"""A real synthetic MCP lifespan must expose missing dynamic dependencies."""
import importlib
import builtins
import os
from pathlib import Path
import socket

import pytest

from local_crawler.desktop.selftest import run_self_test


def test_offline_selftest_starts_and_stops_mcp_without_project_files():
    original = Path.cwd()
    ipv6_before = socket.has_ipv6
    result = run_self_test()
    assert result["checks"]["mcp_backend_lifespan"]
    assert result["checks"]["mcp_backend_shutdown"]
    assert result["network_attempts"] == 0 and result["guard_scope"] == "python_socket_api"
    assert result["event_loop_internal_wakeup_allowed"] is True
    assert Path.cwd() == original
    assert socket.has_ipv6 == ipv6_before


def test_missing_dynamic_memory_backend_fails_selftest_and_restores_cwd(monkeypatch):
    original_import = importlib.import_module
    original_cwd = Path.cwd()

    def missing(name, *args, **kwargs):
        if name == "burner_redis":
            raise ModuleNotFoundError("synthetic missing burner_redis")
        return original_import(name, *args, **kwargs)

    def leaves(error):
        for child in getattr(error, "exceptions", ()):
            yield from leaves(child)
        yield error

    monkeypatch.setattr(importlib, "import_module", missing)
    with pytest.raises(Exception) as failure:
        run_self_test()
    assert any(isinstance(error, ModuleNotFoundError) and "synthetic missing burner_redis" in str(error)
               for error in leaves(failure.value))
    assert Path.cwd() == original_cwd


def test_external_fastmcp_file_and_cached_settings_are_isolated_and_restored(tmp_path, monkeypatch):
    import fastmcp
    settings_module = importlib.import_module("fastmcp.settings")
    external = tmp_path / "external-synthetic.env"
    external.write_text("FASTMCP_LOG_LEVEL=ERROR\n", encoding="utf-8")
    monkeypatch.setenv("FASTMCP_ENV_FILE", str(external))
    monkeypatch.setenv("FASTMCP_DOCKET_URL", "redis://synthetic.invalid/0")
    monkeypatch.setenv("DOCKET_NAME", "synthetic-external-setting")
    monkeypatch.setitem(settings_module.Settings.model_config, "env_file", str(external))
    original_settings = fastmcp.settings
    original_docket = original_settings.docket
    original_env = {n: v for n, v in os.environ.items() if n.startswith(("FASTMCP_", "DOCKET_"))}
    original_open = builtins.open
    reads = []

    def tracked_open(file, *args, **kwargs):
        if isinstance(file, (str, bytes, Path)) and Path(file).resolve() == external.resolve():
            reads.append(True)
        return original_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", tracked_open)
    result = run_self_test()
    assert result["status"] == "passed" and not reads
    assert fastmcp.settings is original_settings and fastmcp.settings.docket is original_docket
    assert settings_module.Settings.model_config["env_file"] == str(external)
    assert {n: v for n, v in os.environ.items() if n.startswith(("FASTMCP_", "DOCKET_"))} == original_env
