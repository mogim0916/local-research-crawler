"""Runtime paths and actual executable identity for a Windows frozen bundle."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import sys

from .. import __version__


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def default_workspace() -> Path:
    base = os.environ.get("LOCALAPPDATA")
    if not base:
        raise ValueError("이 PC의 사용자 앱 폴더를 찾을 수 없습니다.")
    return Path(base) / "LocalResearchCrawler" / "workspace"


def frozen_build_id(root: Path, executable: Path) -> str:
    """Source provenance alone cannot identify code actually inside an EXE."""
    info = root / "_build_info.json"
    if not info.is_file() or info.stat().st_size > 16384:
        raise ValueError("설치 파일의 빌드 정보를 확인할 수 없습니다.")
    try:
        data = json.loads(info.read_text(encoding="utf-8"))
        valid = (data.get("version") == __version__
                 and isinstance(data.get("source_build_id"), str)
                 and re.fullmatch(r"[0-9a-f]{64}", data["source_build_id"])
                 and isinstance(data.get("source_commit"), str)
                 and re.fullmatch(r"[0-9a-f]{40}", data["source_commit"]))
    except (ValueError, TypeError, AttributeError):
        valid = False
    if not valid or not executable.is_file():
        raise ValueError("설치 파일의 빌드 정보가 올바르지 않습니다.")
    # Finding the workspace needs no installer.
    from .installation import release_manifest

    release = release_manifest(executable.parent)
    if release.get("source_commit") != data["source_commit"] or release.get("source_build_id") != data["source_build_id"]:
        raise ValueError("설치 파일과 배포 목록의 빌드 정보가 다릅니다.")
    digest = hashlib.sha256(b"lrc-frozen-build-v1\0")
    digest.update(data["source_build_id"].encode("ascii"))
    digest.update(release["release_id"].encode("ascii"))
    with executable.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    for path in sorted(root.rglob("*")):
        if (path.is_file() and "__pycache__" not in path.parts
                and path.suffix in {".json", ".html", ".js", ".css", ".ico"}):
            digest.update(path.relative_to(root).as_posix().encode("utf-8") + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()
