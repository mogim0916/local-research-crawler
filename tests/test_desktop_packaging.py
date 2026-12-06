"""Frozen identity must bind actual code, static assets and source provenance."""
import json

import pytest

from local_crawler import __version__
from local_crawler.desktop.packaging import default_workspace, frozen_build_id


def test_frozen_build_identity_changes_with_executable_and_resources(tmp_path):
    root = tmp_path / "package"
    root.mkdir()
    info = {"version": __version__, "source_build_id": "a" * 64, "source_commit": "b" * 40}
    (root / "_build_info.json").write_text(json.dumps(info), encoding="utf-8")
    executable = tmp_path / "App.exe"
    executable.write_bytes(b"synthetic executable version one")
    first = frozen_build_id(root, executable)
    executable.write_bytes(b"synthetic executable version two")
    second = frozen_build_id(root, executable)
    assert second != first
    (root / "ui.js").write_text("source literal 1.25 NOT 12.5", encoding="utf-8")
    assert frozen_build_id(root, executable) != second


@pytest.mark.parametrize("info", [None, {}, {"version": "wrong"}, [], "bad json"])
def test_frozen_build_identity_fails_closed_without_valid_provenance(tmp_path, info):
    executable = tmp_path / "App.exe"
    executable.write_bytes(b"synthetic")
    if info is not None:
        (tmp_path / "_build_info.json").write_text(json.dumps(info), encoding="utf-8")
    with pytest.raises(ValueError, match="빌드 정보"):
        frozen_build_id(tmp_path, executable)


def test_packaged_workspace_does_not_follow_launch_directory(tmp_path, monkeypatch):
    appdata = tmp_path / "로컬 앱 데이터"
    monkeypatch.setenv("LOCALAPPDATA", str(appdata))
    monkeypatch.chdir(tmp_path)
    assert default_workspace() == appdata / "LocalResearchCrawler" / "workspace"
