"""User-local Shell links with an ownership marker and a verified round trip."""
from __future__ import annotations

import os
from pathlib import Path
import secrets
import subprocess

from . import winapi
from .identity import project_fingerprint


def shortcut_specs(project: Path, db_path: Path, *, desktop_dir=None, programs_dir=None,
                   interpreter=None, launch_options=()):
    project = project.resolve(strict=True)
    pythonw = Path(interpreter).resolve() if interpreter else project / ".venv/Scripts/pythonw.exe"
    if not pythonw.is_file():
        raise ValueError("프로젝트의 .venv/Scripts/pythonw.exe를 찾을 수 없습니다.")
    desktop = Path(desktop_dir) if desktop_dir else winapi.known_folder("desktop")
    programs = Path(programs_dir) if programs_dir else winapi.known_folder("programs")
    # Known folders may themselves be redirected. Resolve that authorized root,
    # then refuse links/junctions below it rather than following their targets.
    desktop, programs = desktop.resolve(), programs.resolve()
    icon = Path(__file__).parent / "assets/app.ico"
    marker = "Local Research Crawler v1 " + project_fingerprint(db_path)
    result = []
    for path, action in ((desktop / "로컬 연구 크롤러.lnk", "launch"),
                         (programs / "로컬 연구 크롤러/로컬 연구 크롤러.lnk", "launch"),
                         (programs / "로컬 연구 크롤러/로컬 연구 크롤러 종료.lnk", "stop")):
        root = desktop if action == "launch" and path.parent == desktop else programs
        relative = path.relative_to(root)
        current = root
        for part in relative.parts:
            current = current / part
            if current.is_symlink() or (hasattr(current, "is_junction") and current.is_junction()):
                raise ValueError("바로가기 경로의 심볼릭 링크·정션은 변경하지 않습니다.")
        if not path.resolve().is_relative_to(root):
            raise ValueError("바로가기 경로가 지정한 폴더를 벗어납니다.")
        result.append({"path": path, "target": str(pythonw),
                       "arguments": subprocess.list2cmdline([
                           "-X", "utf8", "-m", "local_crawler.desktop", action,
                           "--project-dir", str(project), *launch_options]),
                       "working_directory": str(project), "description": marker,
                       "icon": str(icon.resolve())})
    return result


def _matches(actual: dict, expected: dict) -> bool:
    return all(os.path.normcase(actual.get(k, "")) == os.path.normcase(expected[k])
               if k in {"target", "working_directory", "icon"} else actual.get(k) == expected[k]
               for k in ("target", "arguments", "working_directory", "description", "icon"))


def manage_shortcuts(project: Path, db_path: Path, *, desktop_dir=None, programs_dir=None,
                     dry_run=False, uninstall=False, interpreter=None, launch_options=()) -> dict:
    specs = shortcut_specs(project, db_path, desktop_dir=desktop_dir, programs_dir=programs_dir,
                           interpreter=interpreter, launch_options=launch_options)
    # Preflight every destination before changing any of them.
    for spec in specs:
        path = spec["path"]
        if path.exists() and not _matches(winapi.load_shortcut(path), spec):
            raise ValueError("같은 이름의 다른 바로가기가 있어 변경하지 않았습니다: " + str(path))
    results = []
    for spec in specs:
        path = spec["path"]
        if uninstall:
            if path.exists() and not dry_run:
                path.unlink()
            status = "would_remove" if dry_run else "removed"
        elif not dry_run:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_name(path.stem + "." + secrets.token_hex(8) + ".lnk")
            try:
                winapi.save_shortcut(temporary, **{k: v for k, v in spec.items() if k != "path"})
                if not _matches(winapi.load_shortcut(temporary), spec):
                    raise ValueError("바로가기의 저장 결과가 요청과 다릅니다.")
                os.replace(temporary, path)
            finally:
                temporary.unlink(missing_ok=True)
            status = "installed"
        else:
            status = "would_install"
        results.append({"path": str(path), "status": status,
                        "target": spec["target"], "arguments": spec["arguments"]})
    return {"status": "ok", "shortcuts": results, "dry_run": dry_run}
