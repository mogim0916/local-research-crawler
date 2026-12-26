"""Copy only a verified public bundle into a new, user-local version folder.

No workspace, environment, database, activation credentials or old version is
removed or overwritten by installation. Shortcut changes are a separate step.
"""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import shutil

from .. import __version__
from .instance_lock import InstanceLock

MANIFEST = "release-manifest.json"
EXECUTABLE = "LocalResearchCrawler.exe"
MAX_BYTES = 2 * 1024**3


def _ordinary(path: Path) -> Path:
    """Keep identities/returned paths in the ordinary absolute namespace."""
    value = os.fspath(path)
    if os.name == "nt":
        if value.startswith("\\\\?\\UNC\\"):
            value = "\\\\" + value[8:]
        elif re.match(r"^\\\\\?\\[a-zA-Z]:\\", value):
            value = value[4:]
        elif value.startswith(("\\\\?\\", "\\\\.\\")):
            raise ValueError("설치 파일의 장치 경로는 사용할 수 없습니다.")
    return Path(os.path.abspath(value))


def _io(path: Path) -> Path:
    """Use extended-length Windows paths only at filesystem I/O boundaries.

    This avoids MAX_PATH for copying/verifying public files; it does not promise
    support for arbitrary path lengths in the executable, Shell or libraries.
    Manifest relative-path validation remains independent of this conversion.
    """
    path = _ordinary(path)
    if os.name != "nt":
        return path
    value = str(path)
    return Path("\\\\?\\UNC\\" + value[2:] if value.startswith("\\\\") else "\\\\?\\" + value)


def _resolved(path: Path, *, strict: bool = False) -> Path:
    return _ordinary(_io(path).resolve(strict=strict))


def _reparse(path: Path) -> bool:
    path = _io(path)
    return path.is_symlink() or (hasattr(path, "is_junction") and path.is_junction())


def _relative(value):
    if (not isinstance(value, str) or any(c in value for c in '\\:<>"|?*')
            or any(ord(c) < 32 or ord(c) == 127 for c in value)
            or not value or value.startswith("/") or len(value) > 500):
        raise ValueError("배포 파일 경로가 올바르지 않습니다.")
    parts = PurePosixPath(value).parts
    if (not parts or any(part in {".", ".."} or part.rstrip(" .") != part for part in parts)
            or any(re.fullmatch(r"(?i)(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\..*)?", part) for part in parts)
            or value != "/".join(parts)):
        raise ValueError("배포 파일 경로가 올바르지 않습니다.")
    if value != EXECUTABLE and parts[0] != "_internal":
        raise ValueError("배포 프로그램 외의 파일은 설치하지 않습니다.")
    if any(part.lower().startswith(".env") or part.lower() in {".git", ".tools", ".venv"}
           for part in parts):
        raise ValueError("개인 설정은 설치 묶음에 포함할 수 없습니다.")
    return parts


def _manifest_id(data):
    value = {key: item for key, item in data.items() if key != "release_id"}
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                     separators=(",", ":"), allow_nan=False).encode("utf-8")).hexdigest()


def release_manifest(bundle: Path) -> dict:
    path = _io(bundle / MANIFEST)
    if _reparse(path) or not path.is_file() or path.stat().st_size > 4 * 1024 * 1024:
        raise ValueError("설치 묶음의 파일 목록을 확인할 수 없습니다.")
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
        files = data["files"]
        valid = (data["schema"] == 1 and data["product"] == "local-research-crawler"
                 and data["version"] == __version__ and data["entry_point"] == EXECUTABLE
                 and isinstance(files, dict) and 1 <= len(files) <= 20000
                 and data["release_id"] == _manifest_id(data))
    except (KeyError, ValueError, TypeError):
        valid = False
    if not valid or EXECUTABLE not in files:
        raise ValueError("설치 묶음의 파일 목록이 올바르지 않습니다.")
    total = 0
    for name, row in files.items():
        _relative(name)
        if (not isinstance(row, dict) or type(row.get("size")) is not int
                or not 0 <= row["size"] <= 512 * 1024**2
                or not isinstance(row.get("sha256"), str) or not re.fullmatch(r"[0-9a-f]{64}", row["sha256"])):
            raise ValueError("설치 묶음의 파일 정보가 올바르지 않습니다.")
        total += row["size"]
    if total > MAX_BYTES:
        raise ValueError("설치 묶음 크기가 허용 범위를 넘었습니다.")
    return data


def _files(root):
    """Walk without following any unlisted symlink or directory junction."""
    root = _io(root)
    result = {}
    pending = [root]
    while pending:
        parent = pending.pop()
        for path in parent.iterdir():
            if _reparse(path):
                raise ValueError("설치 묶음의 링크·정션은 읽지 않습니다.")
            if path.is_dir():
                if parent == root and path.name != "_internal":
                    raise ValueError("설치 프로그램 외의 폴더는 읽지 않습니다.")
                pending.append(path)
            elif path.is_file():
                name = path.relative_to(root).as_posix()
                if name != MANIFEST:
                    _relative(name)
                result[name] = path
                if len(result) > 20001:
                    raise ValueError("설치 묶음의 파일 수가 허용 범위를 넘었습니다.")
            else:
                raise ValueError("설치 묶음에 일반 파일이 아닌 항목이 있습니다.")
    return result


def verify_bundle(bundle: Path) -> dict:
    bundle = _resolved(bundle, strict=True)
    data = release_manifest(bundle)
    files = _files(bundle)
    if set(files) != set(data["files"]) | {MANIFEST}:
        raise ValueError("설치 묶음에 목록과 다른 파일이 있습니다.")
    for name, row in data["files"].items():
        path = files[name]
        if path.stat().st_size != row["size"]:
            raise ValueError("설치 파일 크기가 목록과 다릅니다.")
        digest = hashlib.sha256()
        with path.open("rb") as stream:
            for block in iter(lambda: stream.read(1024 * 1024), b""):
                digest.update(block)
        if digest.hexdigest() != row["sha256"]:
            raise ValueError("설치 파일 해시가 목록과 다릅니다.")
    return data


def make_manifest(bundle: Path, *, source_commit: str, source_build_id: str) -> dict:
    """Build helper: public executable/resources only, never a repository copy."""
    bundle = _resolved(bundle, strict=True)
    if not re.fullmatch(r"[0-9a-f]{40}", source_commit) or not re.fullmatch(r"[0-9a-f]{64}", source_build_id):
        raise ValueError("빌드 소스 식별자를 확인하세요.")
    rows = {}
    for name, path in _files(bundle).items():
        if name == MANIFEST:
            raise ValueError("기존 배포 파일 목록은 덮어쓰지 않습니다.")
        _relative(name)
        rows[name] = {"size": path.stat().st_size, "sha256": hashlib.sha256(path.read_bytes()).hexdigest()}
    data = {"schema": 1, "product": "local-research-crawler", "version": __version__,
            "source_commit": source_commit, "source_build_id": source_build_id,
            "entry_point": EXECUTABLE, "files": rows}
    data["release_id"] = _manifest_id(data)
    with _io(bundle / MANIFEST).open("x", encoding="utf-8") as stream:
        json.dump(data, stream, ensure_ascii=False, indent=2)
    verify_bundle(bundle)
    return data


def _directory_below(root: Path, suffix: str) -> Path:
    candidate = root
    for part in PurePosixPath(suffix).parts:
        if part in {"", ".", ".."}:
            raise ValueError("설치 폴더를 확인하세요.")
        candidate = candidate / part
        if _reparse(candidate):
            raise ValueError("설치 폴더의 링크·정션은 변경하지 않습니다.")
        if _io(candidate).exists() and not _io(candidate).is_dir():
            raise ValueError("설치 폴더 위치에 다른 파일이 있습니다.")
    if not _resolved(candidate).is_relative_to(_resolved(root)):
        raise ValueError("설치 폴더가 지정한 사용자 폴더를 벗어납니다.")
    return candidate


def default_install_root() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    if not base or not _io(Path(base)).is_dir():
        raise ValueError("이 PC의 사용자 앱 폴더를 찾을 수 없습니다.")
    root = _resolved(Path(base), strict=True)
    return _directory_below(root, "Programs/LocalResearchCrawler")


def install_bundle(bundle: Path, install_root: Path) -> dict:
    source = _resolved(bundle, strict=True)
    data = verify_bundle(source)
    install_root = _ordinary(install_root)
    if _reparse(install_root):
        raise ValueError("설치 폴더의 링크·정션은 변경하지 않습니다.")
    _io(install_root).mkdir(parents=True, exist_ok=True)
    install_root = _resolved(install_root, strict=True)
    target = _directory_below(install_root, "app-" + data["release_id"][:24])
    lock = InstanceLock(_io(install_root))
    if not lock.acquire():
        raise ValueError("이 컴퓨터에서 설치가 진행 중입니다. 잠시 뒤 다시 실행하세요.")
    try:
        if _io(target).exists():
            if verify_bundle(target)["release_id"] != data["release_id"]:
                raise ValueError("설치 위치에 다른 프로그램 파일이 있습니다.")
            return {"status": "already_installed", "directory": str(target),
                    "executable": str(target / EXECUTABLE), "release_id": data["release_id"]}
        stage = install_root / (".partial-" + secrets.token_hex(12))
        _io(stage).mkdir()
        # The stage is a fresh owned folder containing public program files.
        # On any failure it stays for inspection; no workspace or old version
        # is recursively removed as an installation side effect.
        for name in [*data["files"], MANIFEST]:
            parts = (MANIFEST,) if name == MANIFEST else _relative(name)
            destination = _io(stage.joinpath(*parts))
            destination.parent.mkdir(parents=True, exist_ok=True)
            with _io(source / name).open("rb") as reader, destination.open("xb") as writer:
                shutil.copyfileobj(reader, writer, 1024 * 1024)
                writer.flush()
                os.fsync(writer.fileno())
        verify_bundle(stage)
        _io(stage).rename(_io(target))
        return {"status": "installed", "directory": str(target),
                "executable": str(target / EXECUTABLE), "release_id": data["release_id"]}
    finally:
        lock.release()
