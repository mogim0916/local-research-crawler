"""Windowed bootstrap checks; fake program bytes, no installed apps/processes."""
import ast
import importlib.util
from pathlib import Path
import subprocess
import sys
import types

import pytest


@pytest.fixture
def entry():
    path = Path(__file__).parents[1] / "packaging/windows/app_entry.py"
    spec = importlib.util.spec_from_file_location("lrc_windows_entry", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_portable_installs_then_opens_only_verified_exe_with_private_child_environment(entry, tmp_path, monkeypatch):
    from local_crawler.desktop import frozen_install, installation
    bundle = tmp_path / "unpacked release"
    bundle.mkdir()
    installed = tmp_path / "Programs/app-"  # Returned only by the fake verified installer.
    workspace = tmp_path / "나의 연구"
    workspace.mkdir()
    monkeypatch.setattr(sys, "executable", str(bundle / "LocalResearchCrawler.exe"))
    monkeypatch.setattr(installation, "verify_bundle", lambda path: {"release_id": "a" * 64})
    monkeypatch.setattr(installation, "default_install_root", lambda: tmp_path / "Programs")
    calls = []

    def prepare(path, **options):
        assert path == bundle and options["workspace"] == workspace
        return {"installation": {"executable": str(installed / "LocalResearchCrawler.exe")},
                "workspace": str(workspace)}

    monkeypatch.setattr(frozen_install, "prepare_install", prepare)
    monkeypatch.setattr(entry.subprocess, "CREATE_NO_WINDOW", 0x08000000, raising=False)
    monkeypatch.setattr(entry.subprocess, "Popen", lambda *a, **kw: calls.append((a, kw)))
    monkeypatch.setenv("OPENAI_API_KEY", "synthetic-must-not-be-inherited")
    monkeypatch.setenv("CONTROL_PLANE_API_KEY", "synthetic-must-not-be-inherited-either")
    assert entry.normal(["launch", "--project-dir", str(workspace), "--open", "none", "--no-dialogs"]) == 0
    args, options = calls[0]
    assert args[0][0] == str(installed / "LocalResearchCrawler.exe")
    assert "-m" not in args[0] and "--open" in args[0] and "none" in args[0]
    assert options["cwd"] == str(workspace) and options["close_fds"] is True
    assert options["creationflags"] == 0x08000000
    assert not {"OPENAI_API_KEY", "CONTROL_PLANE_API_KEY"} & options["env"].keys()


def test_installed_entry_reuses_desktop_lifecycle_without_reinstall(entry, tmp_path, monkeypatch):
    from local_crawler.desktop import __main__ as launcher, frozen_install, installation
    root = tmp_path / "Programs"
    directory = root / ("app-" + "a" * 24)
    directory.mkdir(parents=True)
    monkeypatch.setattr(sys, "executable", str(directory / "LocalResearchCrawler.exe"))
    monkeypatch.setattr(installation, "verify_bundle", lambda path: {"release_id": "a" * 64})
    monkeypatch.setattr(installation, "default_install_root", lambda: root)
    monkeypatch.setattr(frozen_install, "prepare_install", lambda *a, **k: pytest.fail("Already installed"))
    monkeypatch.setattr(launcher, "main", lambda argv: 17)
    assert entry.normal(["status"]) == 17


def test_bootstrap_failure_does_not_echo_exception_secrets(entry, monkeypatch, capsys):
    monkeypatch.setattr(sys, "argv", ["app.exe", "launch", "--no-dialogs"])

    def fail(_argv):
        raise ValueError("synthetic-secret-do-not-log")

    monkeypatch.setattr(entry, "normal", fail)
    assert entry.main() == 1
    assert "synthetic-secret-do-not-log" not in str(capsys.readouterr())


@pytest.mark.parametrize("switch,module", [("--ocr-worker", "ocr_worker"), ("--pdf-layout-worker", "pdf_layout_worker")])
def test_the_app_runs_its_own_workers_without_starting_the_window(entry, monkeypatch, switch, module):
    seen = []
    worker = types.ModuleType(module)
    worker.main = lambda arguments: seen.append(arguments) or 5
    monkeypatch.setitem(sys.modules, f"local_crawler.{module}", worker)
    monkeypatch.setattr(entry, "normal", lambda _argv: pytest.fail("The window was opened"))
    monkeypatch.setattr(sys, "argv", ["app.exe", switch, "C:/모델 폴더", "2"])
    assert entry.main() == 5 and seen == [["C:/모델 폴더", "2"]]


@pytest.mark.parametrize(("start", "says", "omits"), (("", "pip install", "배포본"), ("sys.frozen = True; ", "배포본", "pip install")))
def test_only_an_installation_from_packages_is_told_to_install_packages(start, says, omits):
    code = f"import sys; {start}from local_crawler.browser import INSTALL_HINT; print(ascii(INSTALL_HINT))"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60, check=True)
    hint = ast.literal_eval(done.stdout)
    assert says in hint and omits not in hint
