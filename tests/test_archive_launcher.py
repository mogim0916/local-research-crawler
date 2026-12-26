"""Automatic archive launcher wiring with temporary paths and synthetic doubles."""
from __future__ import annotations

from dataclasses import replace
import sys
import os
from types import SimpleNamespace

import pytest
import httpx

from local_crawler.config import Settings
from local_crawler.desktop import __main__ as launcher
from local_crawler.desktop import connection, host, managed, profile, tunnel
from local_crawler.desktop.identity import build_id, nonce, project_fingerprint, sign
from local_crawler.desktop.instance_lock import InstanceLock
from local_crawler.desktop.instance import (atomic_json, control_proof_payload,
                                            native_request, process_created, write_control_key)
from local_crawler.desktop.logs import configure_logging
from local_crawler.desktop.ownership import OwnershipAuthenticationRejected


@pytest.mark.parametrize("arguments", [
    ["launch", "--archive-seed"],
    ["status", "--managed", "--archive-seed"],
    ["stop", "--managed", "--archive-seed"],
    ["repair-connection", "--archive-seed"],
])
def test_seed_flag_rejected_before_configuration_read(arguments, monkeypatch):
    monkeypatch.setattr("local_crawler.desktop.packaging.is_frozen", lambda: False)
    monkeypatch.setattr(Settings, "from_env", lambda: pytest.fail("No configuration read allowed"))
    assert launcher.main(arguments + ["--open", "none", "--no-dialogs"]) == 1


def test_seed_flag_is_opt_in_even_in_frozen_app(monkeypatch, tmp_path):
    monkeypatch.setattr("local_crawler.desktop.packaging.is_frozen", lambda: True)
    monkeypatch.setattr("local_crawler.desktop.packaging.default_workspace", lambda: tmp_path)
    args = launcher.parser().parse_args([])
    assert args.managed and not args.archive_seed


@pytest.mark.parametrize("state", ["preparing", "archive_error", "archive_pending", "stopping"])
@pytest.mark.parametrize("action", ["open", "status", "stop"])
async def test_native_controls_find_archive_ui_before_backend(tmp_path, state, action):
    configured = tmp_path / "configured/archive.db"
    fp = project_fingerprint(configured)
    key = write_control_key(tmp_path)
    saved = {"project_fp": fp, "state": state, "pid": os.getpid(),
             "process_created": process_created(os.getpid()), "instance_id": "a" * 32,
             "ui_port": 12345, "build_id": build_id()}
    atomic_json(tmp_path / "state.json", saved)
    requests = []

    def control(request):
        requests.append(request)
        if request.method == "GET":
            proof = control_proof_payload(saved, request.url.params["nonce"])
            return httpx.Response(200, json={"proof": sign(key, "control-proof", proof)})
        return httpx.Response(200, json={"url": "http://127.0.0.1:12345/?b=" + nonce(),
                                         "status": state})

    reply = await native_request(tmp_path, fp, action, wait=.1,
                                 transport=httpx.MockTransport(control))
    assert reply["status"] == state and len(requests) == 2
    # An active version path must not replace the configured project identity.
    with pytest.raises(ValueError):
        await native_request(tmp_path, project_fingerprint(tmp_path / "versions/2/archive.db"),
                             action, wait=0, transport=httpx.MockTransport(control))
    assert len(requests) == 2


@pytest.mark.parametrize("seed", [False, True])
async def test_managed_launch_wires_archive_and_keeps_configured_identity(tmp_path, monkeypatch, seed):
    settings = Settings(db_path=tmp_path / "configured/archive.db")
    active_settings = replace(settings, db_path=tmp_path / "versions/00000002/archive.db")
    credentials = SimpleNamespace(coordinator_service_token="s" * 40,
                                  coordinator_api_key="a" * 40, tunnel_api_key="t" * 40)
    stored_archive = object()
    store = SimpleNamespace(load_settings=lambda: credentials,
                            load_archive_credentials=lambda: stored_archive)
    observed = {}
    monkeypatch.setattr(connection, "managed_paths", lambda: (tmp_path / "private", tmp_path))
    monkeypatch.setattr(profile, "PrivateProfileStore", lambda private: store)

    def manager_factory(actual_store, actual_connection, label, *, archive_mode=False):
        assert actual_store is store and actual_connection is credentials
        assert archive_mode is True
        observed["manager"] = SimpleNamespace(confirmed=False)
        return observed["manager"]

    def sync_factory(actual_settings, folder, actual_store, manager, actual_connection, *, seed=False):
        assert actual_settings is settings and actual_store is store
        assert actual_connection is credentials and manager is observed["manager"]
        assert folder == tmp_path / "archive"
        observed["seed"] = seed
        observed["sync"] = SimpleNamespace(active_settings=active_settings)
        return observed["sync"]

    class FakeHost:
        def __init__(self, actual_settings, _folder, _key, _logger, _redactor, **kwargs):
            assert actual_settings is settings
            assert project_fingerprint(actual_settings.db_path) != project_fingerprint(active_settings.db_path)
            assert kwargs["archive_sync"] is observed["sync"]
            assert kwargs["managed"] is observed["manager"]
            assert kwargs["connection_action"].archive_credentials_provider() is stored_archive
            observed["host"] = self

    async def run_host(actual_host, args, logger):
        assert actual_host is observed["host"]

    monkeypatch.setattr(managed, "ManagedExecution", manager_factory)
    monkeypatch.setattr(tunnel, "ManagedTunnel", lambda *args: object())
    monkeypatch.setattr(host, "DesktopHost", FakeHost)
    monkeypatch.setitem(sys.modules, "local_crawler.desktop.archive_sync", SimpleNamespace(ArchiveSync=sync_factory))
    monkeypatch.setattr(launcher, "_run_host_with_windows_shutdown", run_host)
    args = launcher.parser().parse_args(["launch", "--managed", "--open", "none"]
                                      + (["--archive-seed"] if seed else []))
    logger, redactor = configure_logging(tmp_path / "logs", settings)
    assert await launcher._launch(args, settings, tmp_path, InstanceLock(tmp_path),
                                  logger, redactor, gui=False) == 0
    assert observed["seed"] is seed
    assert not settings.db_path.exists() and not active_settings.db_path.exists()


async def test_auth_repair_after_preparing_ui_closes_before_backend(tmp_path, monkeypatch):
    """A preparing UI socket must not suppress the pre-claim repair path."""
    from local_crawler.desktop import setup_host, winapi

    settings = Settings(db_path=tmp_path / "never-opened/archive.db")
    credentials = SimpleNamespace(coordinator_service_token="s" * 40,
                                  coordinator_api_key="a" * 40, tunnel_api_key="t" * 40)
    store = SimpleNamespace(load_settings=lambda: credentials, load_archive_credentials=lambda: None)
    lock = InstanceLock(tmp_path)
    events = []
    monkeypatch.setattr(connection, "managed_paths", lambda: (tmp_path / "private", tmp_path))
    monkeypatch.setattr(profile, "PrivateProfileStore", lambda private: store)
    monkeypatch.setattr(managed, "ManagedExecution", lambda *args, **kwargs: SimpleNamespace(confirmed=False))
    monkeypatch.setattr(tunnel, "ManagedTunnel", lambda *args: object())
    monkeypatch.setitem(sys.modules, "local_crawler.desktop.archive_sync",
                        SimpleNamespace(ArchiveSync=lambda *args, **kwargs: object()))

    class FakeHost:
        def __init__(self, *args, **kwargs):
            self.owned_service = None
            self.sockets = [object()]  # UI listener existed before claim.

    class Repair:
        def __init__(self, *args, **kwargs):
            assert kwargs["repair"] is True
            assert not InstanceLock(tmp_path).acquire()
            assert events == ["ui_closed", "confirmed"]

        async def run(self):
            events.append("repaired")
            return True

    async def run_host(*args):
        if not events:
            events.append("ui_closed")
            raise OwnershipAuthenticationRejected("synthetic auth failure")
        events.append("started")

    def confirmation(*args, **kwargs):
        events.append("confirmed")
        return True

    monkeypatch.setattr(host, "DesktopHost", FakeHost)
    monkeypatch.setattr(setup_host, "SetupHost", Repair)
    monkeypatch.setattr(winapi, "message", confirmation)
    monkeypatch.setattr(launcher, "_run_host_with_windows_shutdown", run_host)
    args = launcher.parser().parse_args(["launch", "--managed", "--open", "none"])
    logger, redactor = configure_logging(tmp_path / "logs", settings)
    assert await launcher._launch(args, settings, tmp_path, lock, logger, redactor, gui=True) == 0
    assert events == ["ui_closed", "confirmed", "repaired", "started"]
    assert not settings.db_path.exists()
