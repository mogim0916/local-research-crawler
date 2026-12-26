"""Verified user-local frozen installation and owned, transactional Shell links.

The workspace is only created as an empty directory. No settings, runtime data,
credentials or current-version executable pointer are copied or selected here.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import subprocess

from . import winapi
from .installation import (
    EXECUTABLE, MANIFEST, MAX_BYTES, _files, _manifest_id, _relative,
    default_install_root, install_bundle, verify_bundle,
)
from .instance_lock import InstanceLock
from .shortcuts import _matches

_MARKER = "Local Research Crawler Frozen v1 "
_FIELDS = ("target", "arguments", "working_directory", "description", "icon")


def _plain(path: Path) -> Path:
    path = Path(os.path.abspath(path))
    for current in (*reversed(path.parents), path):
        if current.is_symlink() or (hasattr(current, "is_junction") and current.is_junction()):
            raise ValueError("설치·작업 폴더의 링크·정션은 변경하지 않습니다.")
        if current.exists() and not current.is_dir():
            raise ValueError("설치·작업 폴더 위치에 다른 파일이 있습니다.")
    return path


def _safe_link(path: Path, root: Path):
    current = root
    for part in path.relative_to(root).parts:
        current /= part
        if current.is_symlink() or (hasattr(current, "is_junction") and current.is_junction()):
            raise ValueError("바로가기 경로의 링크·정션은 변경하지 않습니다.")
        if current != path and current.exists() and not current.is_dir():
            raise ValueError("바로가기 폴더 위치에 다른 파일이 있습니다.")
    if path.exists() and (not path.is_file() or path.stat().st_size > 1024**2):
        raise ValueError("기존 바로가기 파일을 확인할 수 없습니다.")
    if not path.resolve().is_relative_to(root):
        raise ValueError("바로가기 경로가 지정한 사용자 폴더를 벗어납니다.")


def _workspace_id(workspace: Path) -> str:
    return hashlib.sha256(os.path.normcase(str(workspace)).encode("utf-8")).hexdigest()


def frozen_shortcut_specs(executable: Path, workspace: Path, release_id: str, *,
                          desktop_dir: Path, programs_dir: Path,
                          archive_seed: bool = False) -> list[dict]:
    """Describe frozen links; this function neither installs nor runs the EXE."""
    if not re.fullmatch(r"[0-9a-f]{64}", release_id):
        raise ValueError("배포 식별자를 확인하세요.")
    if type(archive_seed) is not bool:
        raise ValueError("시작본 PC 지정값을 확인하세요.")
    workspace = _plain(workspace)
    executable = Path(executable).absolute()
    desktop, programs = Path(desktop_dir).resolve(), Path(programs_dir).resolve()
    result = []
    for root, relative, action in (
        (desktop, "로컬 연구 크롤러.lnk", "launch"),
        (programs, "로컬 연구 크롤러/로컬 연구 크롤러.lnk", "launch"),
        (programs, "로컬 연구 크롤러/로컬 연구 크롤러 종료.lnk", "stop"),
        (programs, "로컬 연구 크롤러/크롤러 연결 설정 복구.lnk", "repair-connection"),
    ):
        path = root / relative
        _safe_link(path, root)
        result.append({"path": path, "root": root, "target": str(executable),
                       "arguments": subprocess.list2cmdline([
                           action, "--project-dir", str(workspace),
                           *(["--archive-seed"] if archive_seed and action == "launch" else [])]),
                       "working_directory": str(workspace), "icon": str(executable),
                       "description": _MARKER + _workspace_id(workspace) + " " + release_id})
    return result


def _previous_release(directory: Path, release_id: str):
    """Validate an older owned release without requiring today's package version.

    A description alone cannot authorize replacement: the exact allowlisted
    manifest and every program byte must still agree. No executable is run.
    """
    _plain(directory)
    if not directory.is_dir():
        raise ValueError("이 PC에는 기존 바로가기의 앱 버전이 없습니다. "
                         "동기화되거나 남아 있는 기존 바로가기를 다른 이름으로 보관한 뒤 다시 설치하세요.")
    paths = _files(directory)
    manifest_path = paths.get(MANIFEST)
    if manifest_path is None or manifest_path.stat().st_size > 4 * 1024**2:
        raise ValueError("기존 설치의 배포 파일 목록을 확인할 수 없습니다.")
    data = json.loads(manifest_path.read_text(encoding="utf-8"))
    files = data.get("files") if isinstance(data, dict) else None
    if (not isinstance(files, dict) or not 1 <= len(files) <= 20000
            or data.get("schema") != 1 or data.get("product") != "local-research-crawler"
            or data.get("entry_point") != EXECUTABLE
            or not isinstance(data.get("version"), str)
            or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+(?:[a-zA-Z0-9.+-]*)", data["version"])
            or data.get("release_id") != release_id or _manifest_id(data) != release_id
            or EXECUTABLE not in files or set(paths) != set(files) | {MANIFEST}):
        raise ValueError("기존 설치의 배포 신원을 확인할 수 없습니다.")
    total = 0
    for name, row in files.items():
        _relative(name)
        if (not isinstance(row, dict) or type(row.get("size")) is not int
                or not 0 <= row["size"] <= 512 * 1024**2
                or not isinstance(row.get("sha256"), str)
                or not re.fullmatch(r"[0-9a-f]{64}", row["sha256"])):
            raise ValueError("기존 설치의 파일 정보를 확인할 수 없습니다.")
        total += row["size"]
        if total > MAX_BYTES or paths[name].stat().st_size != row["size"]:
            raise ValueError("기존 설치 파일 크기가 목록과 다릅니다.")
        digest = hashlib.sha256()
        with paths[name].open("rb") as stream:
            for block in iter(lambda: stream.read(1024**2), b""):
                digest.update(block)
        if digest.hexdigest() != row["sha256"]:
            raise ValueError("기존 설치 파일 해시가 목록과 다릅니다.")


def _preflight(specs: list[dict], install_root: Path) -> list[bytes | None]:
    originals = []
    checked = set()
    for spec in specs:
        path = spec["path"]
        _safe_link(path, spec["root"])
        if not path.exists():
            originals.append(None)
            continue
        before = path.read_bytes()
        actual = winapi.load_shortcut(path)
        prefix = spec["description"].rsplit(" ", 1)[0] + " "
        marker = actual.get("description", "")
        release_id = marker[len(prefix):] if marker.startswith(prefix) else ""
        if not re.fullmatch(r"[0-9a-f]{64}", release_id):
            raise ValueError("같은 이름의 다른 바로가기가 있어 변경하지 않았습니다: " + str(path))
        directory = install_root / ("app-" + release_id[:24])
        expected = dict(spec, target=str(directory / EXECUTABLE),
                        icon=str(directory / EXECUTABLE), description=prefix + release_id)
        # Both exact launch forms belong to this installer. An owner installation
        # may add/remove the seed designation while upgrading a verified release.
        # Arbitrary additional arguments still cannot authorize replacement.
        allowed_arguments = {expected["arguments"]}
        launch_arguments = subprocess.list2cmdline([
            "launch", "--project-dir", spec["working_directory"]])
        if expected["arguments"] in {launch_arguments, launch_arguments + " --archive-seed"}:
            allowed_arguments = {launch_arguments, launch_arguments + " --archive-seed"}
        expected["arguments"] = actual.get("arguments")
        if (actual.get("arguments") not in allowed_arguments or not _matches(actual, expected)
                or actual.get("icon_index", 0) != 0):
            raise ValueError("기존 바로가기의 실행 파일·아이콘·인자가 일치하지 않습니다.")
        if release_id not in checked:
            _previous_release(directory, release_id)
            checked.add(release_id)
        if path.read_bytes() != before:
            raise ValueError("검사 중 바로가기가 변경되어 설치를 중단했습니다.")
        originals.append(before)
    return originals


def _write_shortcuts(specs: list[dict], install_root: Path):
    originals = _preflight(specs, install_root)
    staged, committed = [], []
    try:
        # Save and COM-roundtrip every new link before replacing any old link.
        for spec in specs:
            path = spec["path"]
            path.parent.mkdir(parents=True, exist_ok=True)
            _safe_link(path, spec["root"])
            temporary = path.with_name(path.stem + "." + secrets.token_hex(12) + ".lnk")
            staged.append(temporary)
            winapi.save_shortcut(temporary, **{k: spec[k] for k in _FIELDS})
            actual = winapi.load_shortcut(temporary)
            if not _matches(actual, spec) or actual.get("icon_index", 0) != 0:
                raise ValueError("바로가기의 저장 결과가 요청과 다릅니다.")
        if _preflight(specs, install_root) != originals:
            raise ValueError("검사 중 바로가기가 변경되어 설치를 중단했습니다.")
        for index, (spec, temporary) in enumerate(zip(specs, staged)):
            path = spec["path"]
            _safe_link(path, spec["root"])
            if (path.read_bytes() if path.exists() else None) != originals[index]:
                raise ValueError("검사 중 바로가기가 변경되어 설치를 중단했습니다.")
            new_bytes = temporary.read_bytes()
            # rename refuses to overwrite a newly appeared foreign link.
            if originals[index] is None:
                if os.name == "nt":
                    temporary.rename(path)
                else:
                    os.link(temporary, path)
                    temporary.unlink()
            else:
                os.replace(temporary, path)
            committed.append((index, new_bytes))
    except BaseException:
        for index, new_bytes in reversed(committed):
            spec, original = specs[index], originals[index]
            path = spec["path"]
            _safe_link(path, spec["root"])
            if not path.exists() or path.read_bytes() != new_bytes:
                raise RuntimeError("설치 중 바로가기가 외부에서 변경되어 자동 복원을 중단했습니다.")
            if original is None:
                path.unlink()
            else:
                restore = path.with_name(path.stem + "." + secrets.token_hex(12) + ".lnk")
                staged.append(restore)
                with restore.open("xb") as stream:
                    stream.write(original)
                    stream.flush()
                    os.fsync(stream.fileno())
                os.replace(restore, path)
        raise
    finally:
        for path in staged:
            path.unlink(missing_ok=True)


def prepare_install(bundle: Path, *, workspace: Path, install_root: Path | None = None,
                    desktop_dir: Path | None = None, programs_dir: Path | None = None,
                    dry_run: bool = False, archive_seed: bool = False) -> dict:
    """Install a verified bundle and launch/stop links, preserving all user data.

    The EXE target is pinned directly to this verified release; there is no
    current-version pointer or Python interpreter dependency. A failed shortcut
    operation restores prior owned links and keeps every installed version.
    """
    source = Path(bundle).resolve(strict=True)
    data = verify_bundle(source)
    install_root = _plain(install_root if install_root is not None else default_install_root())
    workspace = _plain(workspace)
    expected_directory = install_root / ("app-" + data["release_id"][:24])
    if (workspace.is_relative_to(install_root) or install_root.is_relative_to(workspace)
            or workspace.is_relative_to(source)
            or install_root.is_relative_to(source)
            or (source.is_relative_to(install_root) and source != expected_directory)):
        raise ValueError("프로그램 원본·설치 폴더·작업 폴더는 서로 분리해야 합니다.")
    executable = expected_directory / EXECUTABLE
    specs = frozen_shortcut_specs(
        executable, workspace, data["release_id"],
        desktop_dir=desktop_dir if desktop_dir is not None else winapi.known_folder("desktop"),
        programs_dir=programs_dir if programs_dir is not None else winapi.known_folder("programs"),
        archive_seed=archive_seed)
    _preflight(specs, install_root)
    if dry_run:
        installed = {"status": "would_install", "directory": str(executable.parent),
                     "executable": str(executable), "release_id": data["release_id"]}
    else:
        installed = install_bundle(source, install_root)
        lock = InstanceLock(install_root)
        if not lock.acquire():
            raise ValueError("이 컴퓨터에서 설치가 진행 중입니다. 잠시 뒤 다시 실행하세요.")
        try:
            if verify_bundle(executable.parent)["release_id"] != data["release_id"]:
                raise ValueError("설치된 프로그램의 배포 식별자가 요청과 다릅니다.")
            _preflight(specs, install_root)
            workspace.mkdir(parents=True, exist_ok=True)
            _write_shortcuts(specs, install_root)
        finally:
            lock.release()
    return {"status": "ok", "dry_run": dry_run, "installation": installed,
            "workspace": str(workspace), "shortcuts": [
                {"path": str(spec["path"]), "target": spec["target"],
                 "arguments": spec["arguments"],
                 "status": "would_install" if dry_run else "installed"} for spec in specs]}
