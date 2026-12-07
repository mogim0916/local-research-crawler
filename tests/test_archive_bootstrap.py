"""Frozen bootstrap forwarding with synthetic installers and process doubles."""
from __future__ import annotations

import importlib.util
from pathlib import Path
from types import SimpleNamespace

import pytest

from local_crawler.desktop import __main__ as desktop, frozen_install, installation, packaging


@pytest.fixture
def bootstrap(tmp_path, monkeypatch):
    source = Path(__file__).resolve().parents[1] / "packaging/windows/app_entry.py"
    spec = importlib.util.spec_from_file_location("synthetic_archive_bootstrap", source)
    entry = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(entry)
    release = "1" * 64
    portable = tmp_path / "portable"
    installed = tmp_path / "install" / ("app-" + release[:24])
    workspace = tmp_path / "workspace"
    portable.mkdir()
    installed.mkdir(parents=True)
    observed = {"install": [], "child": [], "desktop": [], "verify": []}

    def verify(bundle):
        observed["verify"].append(bundle)
        return {"release_id": release}

    def prepare(bundle, *, workspace, archive_seed=False, **kwargs):
        observed["install"].append({"bundle": bundle, "workspace": workspace,
                                     "archive_seed": archive_seed, **kwargs})
        return {"workspace": str(workspace),
                "installation": {"executable": str(installed / "LocalResearchCrawler.exe")}}

    def popen(arguments, **kwargs):
        observed["child"].append({"arguments": arguments, **kwargs})
        return SimpleNamespace(pid=None)

    def direct(argv):
        observed["desktop"].append(desktop.parser().parse_args(argv))
        return 0

    monkeypatch.setattr(entry.sys, "executable", str(portable / "LocalResearchCrawler.exe"))
    monkeypatch.setattr(entry, "os", SimpleNamespace(environ={"LOCALAPPDATA": str(tmp_path / "local")}))
    monkeypatch.setattr(entry, "subprocess", SimpleNamespace(
        Popen=popen, DEVNULL=-3, CREATE_NO_WINDOW=0x08000000))
    monkeypatch.setattr(packaging, "is_frozen", lambda: True)
    monkeypatch.setattr(packaging, "default_workspace", lambda: workspace)
    monkeypatch.setattr(installation, "default_install_root", lambda: tmp_path / "install")
    monkeypatch.setattr(installation, "verify_bundle", verify)
    monkeypatch.setattr(frozen_install, "prepare_install", prepare)
    monkeypatch.setattr(desktop, "main", direct)
    return SimpleNamespace(entry=entry, observed=observed, workspace=workspace,
                           installed=installed, portable=portable)


@pytest.mark.parametrize("seed", [False, True])
def test_first_portable_launch_preserves_seed_for_installer_and_child(bootstrap, seed):
    args = ["launch", "--managed", "--project-dir", str(bootstrap.workspace),
            "--open", "none", "--backend-port", "12345", "--ui-port", "12346", "--no-dialogs"]
    if seed:
        args.append("--archive-seed")
    assert bootstrap.entry.normal(args) == 0
    observed = bootstrap.observed
    assert len(observed["install"]) == len(observed["child"]) == 1
    assert not observed["desktop"]
    assert observed["install"][0]["archive_seed"] is seed
    child = observed["child"][0]
    assert child["arguments"][0] == str(bootstrap.installed / "LocalResearchCrawler.exe")
    parsed = desktop.parser().parse_args(child["arguments"][1:])
    assert parsed.archive_seed is seed
    assert parsed.managed and parsed.action == "launch"
    assert parsed.project_dir == bootstrap.workspace
    assert parsed.open_mode == "none" and parsed.no_dialogs
    assert parsed.backend_port == 12345 and parsed.ui_port == 12346
    assert child["cwd"] == str(bootstrap.workspace)
    assert child["close_fds"] is True
    assert child["env"] == {"LOCALAPPDATA": str(bootstrap.workspace.parent / "local")}
    assert not bootstrap.workspace.exists()


@pytest.mark.parametrize("seed", [False, True])
def test_already_installed_launch_preserves_flags_without_install_or_child(bootstrap, monkeypatch, seed):
    monkeypatch.setattr(bootstrap.entry.sys, "executable", str(bootstrap.installed / "LocalResearchCrawler.exe"))
    args = ["launch", "--managed"] + (["--archive-seed"] if seed else [])
    assert bootstrap.entry.normal(args) == 0
    assert not bootstrap.observed["install"] and not bootstrap.observed["child"]
    assert len(bootstrap.observed["desktop"]) == 1
    assert bootstrap.observed["desktop"][0].archive_seed is seed


@pytest.mark.parametrize("arguments", [
    ["launch", "--archive-seed"],
    ["install-shortcuts", "--managed", "--archive-seed"],
    ["repair-connection", "--archive-seed"],
    ["status", "--managed", "--archive-seed"],
    ["stop", "--managed", "--archive-seed"],
])
def test_invalid_seed_use_rejected_before_bundle_verification_or_side_effects(bootstrap, monkeypatch, arguments):
    monkeypatch.setattr(packaging, "is_frozen", lambda: False)
    with pytest.raises(ValueError, match="시작본 지정"):
        bootstrap.entry.normal(arguments)
    assert bootstrap.observed == {"install": [], "child": [], "desktop": [], "verify": []}


def test_seed_dry_run_prepares_seed_links_without_starting_child(bootstrap):
    assert bootstrap.entry.normal(["launch", "--managed", "--archive-seed", "--dry-run"]) == 0
    assert len(bootstrap.observed["install"]) == 1
    assert bootstrap.observed["install"][0]["archive_seed"] is True
    assert bootstrap.observed["install"][0]["dry_run"] is True
    assert not bootstrap.observed["child"] and not bootstrap.observed["desktop"]
    assert not bootstrap.workspace.exists()
