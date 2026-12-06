"""Synthetic settings export and fixed per-user execution boundaries."""
import json

import pytest

from local_crawler.desktop import connection
from local_crawler.desktop.profile import ConnectionSettings, import_activation
from local_crawler.desktop.proxy import ProxyError


async def test_explicit_export_contains_only_encrypted_connection_fields():
    settings = ConnectionSettings("https://coordinator.example.invalid", "s" * 40, "a" * 40,
                                  "tunnel_" + "b" * 32, "t" * 40)
    actions = connection.ConnectionActions(settings)
    result = await actions("connection_export", {"password": "synthetic-export-password"})
    assert result["filename"] == "crawler-connection.lrc-activation.json"
    assert import_activation(result["activation"].encode(), "synthetic-export-password") == settings
    encrypted = json.loads(result["activation"])
    assert set(encrypted) == {"version", "salt", "nonce", "ciphertext"}
    for secret in (settings.tunnel_api_key, settings.coordinator_service_token, settings.coordinator_api_key):
        assert secret not in result["activation"]
    with pytest.raises(ProxyError):
        await actions("connection_export", {"password": "short"})
    with pytest.raises(ProxyError):
        await actions("read_arbitrary_secret", {})


def test_shared_paths_do_not_depend_on_project_or_working_directory(tmp_path, monkeypatch):
    from local_crawler.desktop import winapi
    monkeypatch.setattr(winapi, "known_folder", lambda name: tmp_path)
    private, runtime = connection.managed_paths()
    elsewhere = tmp_path / "another project"
    elsewhere.mkdir()
    monkeypatch.chdir(elsewhere)
    assert connection.managed_paths() == (private, runtime)
    assert private == tmp_path / "LocalResearchCrawler/private"
    assert runtime == tmp_path / "LocalResearchCrawler/managed-runtime"
    assert not private.exists() and not runtime.exists()


def test_shared_mode_rejects_a_second_custom_lock_directory(tmp_path, monkeypatch):
    from local_crawler.desktop import __main__ as launcher
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(connection, "managed_paths", lambda: pytest.fail("No custom shared lock allowed"))
    assert launcher.main(["launch", "--managed", "--state-dir", str(tmp_path / "other"),
                          "--open", "none", "--no-dialogs"]) == 1
