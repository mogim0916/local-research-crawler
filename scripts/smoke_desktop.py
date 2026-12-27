"""Real isolated desktop-host lifecycle; no production settings or remote requests."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import sqlite3
import subprocess
import sys
import sysconfig
import tempfile
import time
from urllib.parse import parse_qs, urlsplit

import httpx

from local_crawler.archive import Archive
import local_crawler
from local_crawler.desktop.instance import process_created
from local_crawler.server import TOOL_NAMES


def wait_file(path: Path, child: subprocess.Popen, seconds=100):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
        if child.poll() is not None:
            raise AssertionError("Desktop exited before ready")
        time.sleep(0.05)
    raise AssertionError("Desktop ready timeout")


def isolated_environment():
    env = os.environ.copy()
    for key in list(env):
        if (key.startswith("CRAWLER_") or key in {"MCP_BEARER_TOKEN", "OPENALEX_API_KEY",
                "SEMANTIC_SCHOLAR_API_KEY", "KCI_API_KEY", "SPRINGER_NATURE_API_KEY", "CORE_API_KEY",
                "OPENAI_API_KEY", "SCHOLARLY_CONTACT_EMAIL", "SEC_CONTACT_EMAIL"}):
            env.pop(key, None)
    env["PYTHONUTF8"] = "1"
    return env


def check_monitor_owner(project, expected):
    path = project / "data" / "monitors.db"
    db = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=3)
    try:
        assert db.execute("SELECT count(*) FROM scheduler").fetchone()[0] == expected
    finally:
        db.close()


def smoke(root: Path):
    project = root / "한글 project with spaces"
    project.mkdir(parents=True)
    token = secrets.token_urlsafe(40)
    (project / ".env").write_text("MCP_BEARER_TOKEN=" + token + "\nCRAWLER_UI_PORT=0\n"
                                  "CRAWLER_APP_MCP=off\n", encoding="utf-8")
    archive = Archive(project / "data/archive.db")
    archive.save({"url": "https://example.org/isolated", "title": "Isolated sentinel",
                  "markdown": "desktop sentinel body " * 40, "engine": "text",
                  "authors": [], "published_at": None, "links": [], "warnings": []})
    archive.close()  # the folder is deleted at the end
    runtime, bootstrap = root / "state", root / "bootstrap.json"
    bootstrap_code = ("import site,runpy;site.addsitedir(" + repr(sysconfig.get_paths()["purelib"])
                      + ");runpy.run_module('local_crawler.desktop',run_name='__main__')")
    interpreter = [getattr(sys, "_base_executable", sys.executable), "-X", "utf8", "-c", bootstrap_code]
    args = [*interpreter, "launch",
            "--project-dir", str(project), "--state-dir", str(runtime), "--open", "none",
            "--bootstrap-out", str(bootstrap), "--no-dialogs"]
    env = isolated_environment()
    # Preserve source imports in a source checkout and an installed wheel alike.
    package_root = Path(local_crawler.__file__).resolve().parent.parent
    env["PYTHONPATH"] = os.pathsep.join((str(package_root), sysconfig.get_paths()["purelib"]))
    output = (root / "child-output.txt").open("wb")
    child = subprocess.Popen(args, env=env, stdout=output, stderr=subprocess.STDOUT)
    checks = {}
    try:
        info = wait_file(bootstrap, child)
        owner_state = json.loads((runtime / "state.json").read_text(encoding="utf-8"))
        assert owner_state["pid"] == child.pid
        assert owner_state["process_created"] == process_created(child.pid)
        ui = f"http://127.0.0.1:{info['ui_port']}"
        backend = f"http://127.0.0.1:{info['backend_port']}"
        code = parse_qs(urlsplit(info["url"]).query)["b"][0]
        with httpx.Client(trust_env=False, follow_redirects=False, timeout=10) as client:
            origin = {"Origin": ui}
            response = client.post(ui + "/ui/api/session", json={"code": code}, headers=origin)
            assert response.status_code == 200, response.status_code
            session = response.json()["session"]
            headers = origin | {"X-LRC-Session": session}
            assert client.post(ui + "/ui/api/session", json={"code": code}, headers=origin).status_code == 401
            assert client.post(ui + "/ui/api/status", json={}).status_code == 403
            assert client.post(ui + "/ui/api/status", json={}, headers=origin).status_code == 401
            assert client.post(ui + "/ui/api/status", json={}, headers=headers | {"Origin": "null"}).status_code == 403
            assert client.get(ui + "/", headers={"Host": "evil.invalid"}).status_code == 421
            assert client.post(ui + "/ui/api/status", content=b"x" * 65537,
                               headers=headers | {"Content-Type": "application/json"}).status_code == 413
            status_response = client.post(ui + "/ui/api/status", json={}, headers=headers)
            assert status_response.status_code == 200
            assert status_response.json()["backend_mode"] == "owned_ephemeral"
            assert status_response.json()["keyed_search_providers"] == []
            deep = ui + "/ui/api/deep_research"
            # No name server knows a host under .invalid: the run ends without a page and without a search.
            question = {"query": "문헌 자료 조사", "urls": ["https://research.invalid/"], "only_urls": True}

            def investigate(**extra):
                answer = client.post(deep, json=question | extra, headers=headers)
                for _ in range(300):
                    if answer.status_code != 200 or answer.json()["status"] != "running":
                        break
                    time.sleep(0.1)
                    answer = client.post(deep, json={"run_id": answer.json()["run_id"]}, headers=headers)
                return answer

            denied_model = investigate(use_model=True)
            assert denied_model.status_code == 400 and "CRAWLER_LLM" in denied_model.text, denied_model.text
            offline = investigate()
            assert offline.status_code == 200 and offline.json()["status"] == "evidence", offline.text
            assert all(offline.json()["usage"][k] == 0 for k in ("searches", "model_requests", "usd"))
            assert not offline.json()["sources"] and not offline.json()["answer"]
            assert token not in status_response.text
            for asset in ("/", "/app.js", "/app.css", "/favicon.ico"):
                asset_response = client.get(ui + asset)
                assert asset_response.status_code == 200, asset
                assert "frame-ancestors 'none'" in asset_response.headers["content-security-policy"]
                assert token.encode() not in asset_response.content
            assert client.get(ui + "/docs").status_code == 404
            assert client.get(ui + "/openapi.json").status_code == 404
            assert client.get(backend + "/health").status_code == 401
            assert client.get(backend + "/health", headers={"Authorization": "Bearer " + token,
                              "Origin": ui}).status_code == 403
            health = client.get(backend + "/health", headers={"Authorization": "Bearer " + token})
            assert set(health.json()["tools"]) == set(TOOL_NAMES)
            profiles = client.post(ui + "/ui/api/login_list", json={}, headers=headers)
            assert profiles.status_code == 200 and profiles.json()["profiles"] == []
            assert "no-store" in profiles.headers["cache-control"] and token not in profiles.text
            # Only paused configurations. This check must never start a network read or native notification.
            endpoint = ui + "/ui/api/manage_monitors"
            config = {"name": "시험 안내", "targets": [{"type": "scrape", "url": "https://example.org/isolated"}],
                      "schedule": {"text": "평일 9시", "timezone": "Asia/Seoul"}, "status": "paused"}
            created = client.post(endpoint, json={"operation": "create", "params": {"config": config}}, headers=headers)
            assert created.status_code == 200 and created.json()["monitor"]["nextRunAt"] is None
            monitor = created.json()["monitor"]
            check_monitor_owner(project, 1)
            listed = client.post(endpoint, json={"operation": "list", "params": {}}, headers=headers)
            assert listed.json()["monitors"] == [monitor]
            removed = client.post(endpoint, json={"operation": "delete", "params": {"monitor_id": monitor["id"]}},
                                  headers=headers)
            assert removed.json()["deleted"] is True
            checks.update(local_profiles="passed", monitor_controls="passed")
            found = client.post(ui + "/ui/api/search_archive", json={"query": "sentinel"}, headers=headers)
            assert found.status_code == 200 and "Isolated sentinel" in found.text
            read = client.post(ui + "/ui/api/read_archive", json={"url": "https://example.org/isolated"},
                               headers=headers)
            assert read.status_code == 200 and "desktop sentinel body" in read.text
            assert client.post(ui + "/ui/api/parse_document", json={"url_or_path": str(project / ".env")},
                               headers=headers).status_code == 400
            second_bootstrap = root / "second-bootstrap.json"
            second_args = args.copy()
            second_args[second_args.index(str(bootstrap))] = str(second_bootstrap)
            second = subprocess.run(second_args, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                    timeout=35)
            assert second.returncode == 0, "Second launch failed"
            second_info = json.loads(second_bootstrap.read_text(encoding="utf-8"))
            assert urlsplit(second_info["url"]).netloc == urlsplit(info["url"]).netloc
            saved = json.loads((runtime / "state.json").read_text(encoding="utf-8"))
            # Windows venv executables can be redirectors. Compare the proven
            # host instance, not the PID returned for the executable shim.
            assert saved["pid"] == owner_state["pid"]
            assert saved["process_created"] == owner_state["process_created"]
            assert saved["instance_id"] == owner_state["instance_id"]
            checks.update(ui_security="passed", archive_flow="passed", single_instance="passed",
                          existing_transport_boundary="passed", tools=len(TOOL_NAMES))
            stopped = client.post(ui + "/ui/api/shutdown", json={}, headers=headers)
            assert stopped.status_code == 200
        assert child.wait(timeout=18) == 0, "Desktop host failed to shut down"
        check_monitor_owner(project, 0)
        checks["schedule_lifecycle"] = "passed"
        assert not (runtime / "control.key").exists()
        assert process_created(owner_state["pid"]) != owner_state["process_created"]
        with httpx.Client(trust_env=False, timeout=1) as client:
            for address in (ui, backend):
                try:
                    client.get(address + "/health")
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    pass
                else:
                    raise AssertionError("An owned listener remained open")
        for path in (runtime / "logs").glob("*.log*"):
            assert token.encode() not in path.read_bytes()
            assert code.encode() not in path.read_bytes()
        assert sum(p.stat().st_size for p in (runtime / "logs").glob("*.log*")) <= 8 * 1024 * 1024
        checks.update(shutdown="passed", logs_redacted="passed", status="passed")
        return checks
    finally:
        if child.poll() is None:
            stop = [*interpreter, "stop",
                    "--project-dir", str(project), "--state-dir", str(runtime),
                    "--yes", "--open", "none", "--no-dialogs"]
            try:
                subprocess.run(stop, env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=8)
                child.wait(timeout=15)
            except (subprocess.TimeoutExpired, OSError):
                # Last resort for the exact child we created, never a discovered listener.
                child.terminate()
                child.wait(timeout=10)
        output.close()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence-dir", type=Path)
    args = parser.parse_args()
    if args.evidence_dir:
        root = args.evidence_dir.resolve()
        root.mkdir(parents=True, exist_ok=True)
        result = smoke(root)
        (root / "receipt.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    else:
        with tempfile.TemporaryDirectory(prefix="crawler-desktop-") as temporary:
            result = smoke(Path(temporary))
    print(json.dumps(result))


if __name__ == "__main__":
    main()
