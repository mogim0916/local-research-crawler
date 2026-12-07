"""A real synthetic MCP lifespan must expose missing dynamic dependencies."""
import importlib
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
