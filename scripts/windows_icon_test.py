"""Exercise real Shell links in isolated folders; production icons are a later gate."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import statistics
import sys
import time
from urllib.parse import parse_qs, urlsplit

import httpx

from local_crawler.desktop.shortcuts import manage_shortcuts
from local_crawler.desktop.winapi import load_shortcut


def wait_state(path, expected, *, deadline=22):
    until = time.monotonic() + deadline
    while time.monotonic() < until:
        try:
            value = json.loads(path.read_text(encoding="utf-8"))
            if value.get("state") == expected:
                return value
        except (OSError, ValueError):
            pass
        time.sleep(.05)
    raise AssertionError("Shell-link host state timeout: " + expected)


def run(root: Path):
    project = root / "한글 icon project"
    project.mkdir(parents=True)
    (project / ".env").write_text("CRAWLER_UI_PORT=0\nCRAWLER_APP_MCP=off\n", encoding="utf-8")
    runtime, bootstrap = root / "runtime", root / "bootstrap.json"
    # A test project uses the already-installed interpreter, never the operating DB.
    interpreter = Path(sys.executable).with_name("pythonw.exe")
    if not interpreter.is_file():
        raise AssertionError("Test interpreter has no pythonw.exe")
    options = {"desktop_dir": root / "desktop", "programs_dir": root / "programs",
               "interpreter": interpreter,
               "launch_options": ["--state-dir", str(runtime), "--open", "none", "--no-dialogs",
                                  "--bootstrap-out", str(bootstrap)]}
    result = manage_shortcuts(project, project / "data/archive.db", **options)
    links = [Path(item["path"]) for item in result["shortcuts"]]
    for link in links:
        verified = load_shortcut(link)
        assert str(project) in verified["arguments"]
        assert Path(verified["target"]) == interpreter
    durations = []
    hosts = []
    try:
        for _ in range(5):
            # Preserve each preceding state record; remove no evidence files.
            previous = json.loads((runtime / "state.json").read_text(encoding="utf-8")) if (runtime / "state.json").exists() else None
            start = time.monotonic()
            os.startfile(str(links[0]))
            until = time.monotonic() + 22
            while True:
                state = wait_state(runtime / "state.json", "ready")
                if previous is None or state["instance_id"] != previous["instance_id"]:
                    break
                if time.monotonic() >= until:
                    raise AssertionError("No fresh host after icon click")
                time.sleep(.05)
            durations.append(time.monotonic() - start)
            hosts.append({k: state[k] for k in ("pid", "process_created", "instance_id", "ui_port", "backend_port")})
            until = time.monotonic() + 5
            while True:
                try:
                    info = json.loads(bootstrap.read_text(encoding="utf-8"))
                    if info.get("instance_id") == state["instance_id"]:
                        break
                except (ValueError, OSError):
                    pass
                if time.monotonic() > until:
                    raise AssertionError("No bootstrap for fresh icon host")
                time.sleep(.05)
            ui = f"http://127.0.0.1:{state['ui_port']}"
            code = parse_qs(urlsplit(info["url"]).query)["b"][0]
            with httpx.Client(trust_env=False, timeout=3) as client:
                response = client.post(ui + "/ui/api/session", json={"code": code}, headers={"Origin": ui})
                assert response.status_code == 200
            os.startfile(str(links[2]))
            stopped = wait_state(runtime / "state.json", "stopped")
            assert stopped["instance_id"] == state["instance_id"]
            time.sleep(.4)
        # Five almost-simultaneous clicks must share one kernel-locked host.
        for _ in range(5):
            os.startfile(str(links[0]))
        state = wait_state(runtime / "state.json", "ready")
        time.sleep(4)
        after = json.loads((runtime / "state.json").read_text(encoding="utf-8"))
        assert after["pid"] == state["pid"] and after["instance_id"] == state["instance_id"]
        os.startfile(str(links[2]))
        wait_state(runtime / "state.json", "stopped")
        time.sleep(.4)
        host_logs = "".join(path.read_text(encoding="utf-8") for path in (runtime / "logs").glob("host.log*"))
        launcher_logs = "".join(path.read_text(encoding="utf-8") for path in (runtime / "logs").glob("launcher.log*"))
        assert host_logs.count("host_starting") == 6
        assert launcher_logs.count("existing_host_opened") == 4
        assert "desktop_failed" not in host_logs + launcher_logs
        assert statistics.median(durations) <= 8 and max(durations) <= 20
        return {"status": "passed", "real_windows_shell_links": True, "launches": 5,
                "median_ready_seconds": round(statistics.median(durations), 3),
                "max_ready_seconds": round(max(durations), 3), "five_concurrent_clicks": "passed",
                "host_instances": hosts, "browser": "headless override; visible browser gate remains",
                "production_shortcuts_changed": False, "operational_settings_or_db_accessed": False}
    finally:
        if (runtime / "state.json").exists():
            os.startfile(str(links[2]))


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence-dir", type=Path, required=True)
    args = parser.parse_args()
    if os.name != "nt":
        raise SystemExit("Windows-only Shell link test")
    root = args.evidence_dir.resolve()
    root.mkdir(parents=True, exist_ok=True)
    # Only this test process and its descendants see these overrides.
    saved = dict(os.environ)
    try:
        for key in list(os.environ):
            if key.startswith("CRAWLER_") or key == "MCP_BEARER_TOKEN":
                os.environ.pop(key)
        package_root = Path(__file__).resolve().parents[1] / "src"
        os.environ["PYTHONPATH"] = str(package_root)
        os.environ["PYTHONUTF8"] = "1"
        result = run(root)
        (root / "receipt.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
        print(json.dumps({k: v for k, v in result.items() if k != "host_instances"}))
    finally:
        os.environ.clear()
        os.environ.update(saved)


if __name__ == "__main__":
    main()
