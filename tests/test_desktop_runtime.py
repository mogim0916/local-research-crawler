from dataclasses import replace
import os
from pathlib import Path
import secrets

import pytest

from local_crawler.config import Settings
from local_crawler.desktop.identity import project_fingerprint
from local_crawler.desktop.instance_lock import InstanceLock
from local_crawler.desktop.instance import (atomic_json, process_created,
                                            read_state, write_control_key)
from local_crawler.desktop.logs import configure_logging
from local_crawler.desktop.session import ControlRequests
from local_crawler.desktop.identity import nonce, sign


def test_os_lock_release_and_stale_state_after_owner_death(tmp_path):
    first, second = InstanceLock(tmp_path), InstanceLock(tmp_path)
    assert first.acquire()
    assert not second.acquire()
    first.release()
    assert second.acquire()
    second.release()
    settings = Settings(db_path=tmp_path / "a.db")
    fp = project_fingerprint(settings.db_path)
    write_control_key(tmp_path)
    value = {"project_fp": fp, "state": "ready", "pid": os.getpid(),
             "process_created": process_created(os.getpid()), "instance_id": "b" * 32,
             "ui_port": 8766, "build_id": "c" * 64}
    atomic_json(tmp_path / "state.json", value)
    assert read_state(tmp_path, fp) is not None
    atomic_json(tmp_path / "state.json", value | {"process_created": "stale"})
    assert read_state(tmp_path, fp) is None
    atomic_json(tmp_path / "state.json", value | {"project_fp": "foreign"})
    assert read_state(tmp_path, fp) is None


def test_native_control_rejects_expired_and_replayed_request():
    now, key = [100.0], secrets.token_bytes(32)
    control = ControlRequests(key, clock=lambda: now[0])
    body = {"action": "open", "nonce": nonce(), "timestamp": 100,
            "instance_id": "a" * 32, "client_build": "b" * 64}
    signature = sign(key, "control-request", body)
    assert control.accept(body, signature)
    assert not control.accept(body, signature)
    now[0] = 140
    expired = body | {"nonce": nonce()}
    assert not control.accept(expired, sign(key, "control-request", expired))


def test_exited_process_is_not_live_even_with_retained_parent_handle():
    import subprocess
    import sys
    child = subprocess.Popen([getattr(sys, "_base_executable", sys.executable), "-c",
                              "import time;time.sleep(0.4)"])
    try:
        assert process_created(child.pid) is not None
        assert child.wait(timeout=5) == 0
        assert process_created(child.pid) is None
    finally:
        if child.poll() is None:
            child.terminate()
            child.wait(timeout=5)


def test_rotating_logs_redact_exception_text_and_stay_bounded(tmp_path):
    secret = "not-a-real-private-key-" + "a" * 40
    settings = replace(Settings(), bearer_token=secret, kci_api_key="fake-kci-api-value")
    logger, redactor = configure_logging(tmp_path, settings)
    redactor.add("bootstrap-secret-value")
    try:
        raise ValueError("Authorization: Bearer " + secret + " ?b=bootstrap-secret-value")
    except ValueError:
        logger.exception("synthetic exception fake-kci-api-value")
    first_content = (tmp_path / "host.log").read_bytes()
    assert secret.encode() not in first_content and b"fake-kci-api-value" not in first_content
    assert b"bootstrap-secret-value" not in first_content and b"[redacted]" in first_content
    for _ in range(2100):
        logger.info("bounded synthetic log %s", "q" * 2100)
    content = b"".join(p.read_bytes() for p in tmp_path.glob("*.log*"))
    assert secret.encode() not in content and b"fake-kci-api-value" not in content
    assert b"bootstrap-secret-value" not in content
    assert len(list(tmp_path.glob("host.log*"))) <= 4
    assert len(content) <= 4 * 1024 * 1024
    for handler in list(logger.handlers):
        logger.removeHandler(handler)
        handler.close()


@pytest.mark.skipif(os.name != "nt", reason="Windows COM shortcut round trip")
def test_shortcuts_unicode_roundtrip_and_foreign_link_protection(tmp_path):
    from local_crawler.desktop.shortcuts import manage_shortcuts
    from local_crawler.desktop.winapi import load_shortcut, save_shortcut
    project = tmp_path / "한글 project"
    pythonw = project / ".venv/Scripts/pythonw.exe"
    pythonw.parent.mkdir(parents=True)
    pythonw.write_bytes(b"synthetic nonexecuted target")
    desktop, programs = tmp_path / "desktop", tmp_path / "programs"
    options = {"desktop_dir": desktop, "programs_dir": programs}
    result = manage_shortcuts(project, project / "data/archive.db", **options)
    assert len(result["shortcuts"]) == 3
    first = Path(result["shortcuts"][0]["path"])
    link = load_shortcut(first)
    assert Path(link["target"]) == pythonw
    assert str(project) in link["arguments"] and "--project-dir" in link["arguments"]
    assert manage_shortcuts(project, project / "data/archive.db", **options)["status"] == "ok"
    foreign = link | {"description": "different app"}
    foreign.pop("icon_index")
    save_shortcut(first, **foreign)
    before = first.read_bytes()
    with pytest.raises(ValueError, match="다른 바로가기"):
        manage_shortcuts(project, project / "data/archive.db", **options)
    assert first.read_bytes() == before


def test_config_app_options_are_explicit_and_do_not_weaken_existing_settings():
    assert Settings(ui_port=0, app_mcp="off", keep_originals="off").ui_port == 0
    for change in ({"ui_port": -1}, {"ui_port": True}, {"app_mcp": "on"}, {"keep_originals": "all"}):
        with pytest.raises(ValueError):
            Settings(**change)
    assert Settings._ui_port_from_env("") == 8766
    for value in ("-1", "65536", "123.0", "１２３"):
        with pytest.raises(ValueError):
            Settings._ui_port_from_env(value)


def test_shortcut_refuses_redirected_leaf_before_loading_external_link(tmp_path, monkeypatch):
    from local_crawler.desktop.shortcuts import manage_shortcuts
    project = tmp_path / "project"
    interpreter = project / ".venv/Scripts/pythonw.exe"
    interpreter.parent.mkdir(parents=True)
    interpreter.write_bytes(b"synthetic")
    desktop, programs = tmp_path / "desktop", tmp_path / "programs"
    desktop.mkdir()
    original = Path.is_symlink
    monkeypatch.setattr(Path, "is_symlink", lambda path:
                        path.name == "로컬 연구 크롤러.lnk" or original(path))
    with pytest.raises(ValueError, match="심볼릭 링크"):
        manage_shortcuts(project, project / "archive.db", desktop_dir=desktop,
                         programs_dir=programs)
    assert not list(desktop.iterdir()) and not programs.exists()


def test_pythonw_status_redirects_missing_streams_to_redacted_log(tmp_path, monkeypatch):
    import sys
    from local_crawler.desktop.__main__ import main
    monkeypatch.chdir(tmp_path)
    for key in list(os.environ):
        if key.startswith("CRAWLER_") or key == "MCP_BEARER_TOKEN":
            monkeypatch.delenv(key)
    runtime = tmp_path / "runtime"
    with monkeypatch.context() as context:
        context.setattr(sys, "stdout", None)
        context.setattr(sys, "stderr", None)
        assert main(["status", "--project-dir", str(tmp_path), "--state-dir", str(runtime),
                     "--no-dialogs"]) == 0
        print("synthetic pythonw warning", file=sys.stderr)
    content = (runtime / "logs/launcher.log").read_text(encoding="utf-8")
    assert "synthetic pythonw warning" in content and '"status": "stopped"' in content


def test_pythonw_argument_error_has_a_visible_notification(monkeypatch):
    import sys
    from local_crawler.desktop import __main__ as cli
    notices = []
    monkeypatch.setattr(cli, "_notify", lambda title, text, **kwargs: notices.append((title, text, kwargs)))
    with monkeypatch.context() as context:
        context.setattr(sys, "stdout", None)
        context.setattr(sys, "stderr", None)
        assert cli.main(["--not-an-option"]) == 1
    assert notices and notices[0][2]["gui"] is True
