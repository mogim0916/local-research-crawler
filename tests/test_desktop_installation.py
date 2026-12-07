"""Install only listed public bytes; preserve old files and user workspaces."""
import json
import os
from pathlib import Path
import subprocess

import pytest

from local_crawler.desktop.installation import (
    EXECUTABLE, MANIFEST, install_bundle, make_manifest, verify_bundle,
)


def bundle(tmp_path, name="bundle", text=b"synthetic executable"):
    root = tmp_path / name
    (root / "_internal/local_crawler").mkdir(parents=True)
    (root / EXECUTABLE).write_bytes(text)
    (root / "_internal/local_crawler/static.js").write_text("original 1.25 NOT 12.5", encoding="utf-8")
    make_manifest(root, source_commit="a" * 40, source_build_id="b" * 64)
    return root


def test_repeat_and_new_version_preserve_old_program_and_workspace(tmp_path):
    root = bundle(tmp_path)
    target = tmp_path / "프로그램 설치"
    workspace = tmp_path / "보관함"
    workspace.mkdir()
    originals = {".env": b"synthetic private settings", "archive.db": b"synthetic preserved DB"}
    for name, data in originals.items():
        (workspace / name).write_bytes(data)
    first = install_bundle(root, target)
    assert first["status"] == "installed"
    assert install_bundle(root, target)["status"] == "already_installed"
    second = install_bundle(bundle(tmp_path, "next", b"new synthetic executable"), target)
    assert second["directory"] != first["directory"]
    assert verify_bundle(target / first["directory"])["release_id"] == first["release_id"]
    for name, data in originals.items():
        assert (workspace / name).read_bytes() == data


@pytest.mark.parametrize("mutation", ["changed", "extra", "missing"])
def test_corrupt_or_unlisted_input_creates_no_installation(tmp_path, mutation):
    root = bundle(tmp_path)
    if mutation == "changed":
        (root / EXECUTABLE).write_bytes(b"wrong")
    elif mutation == "extra":
        (root / ".env").write_text("not a deployment input", encoding="utf-8")
    else:
        (root / EXECUTABLE).unlink()
    target = tmp_path / "not_created"
    with pytest.raises(ValueError):
        install_bundle(root, target)
    assert not target.exists()


@pytest.mark.parametrize("name", ["../outside.exe", "_internal/../outside.exe",
                                 "\\\\?\\C:\\outside.exe", "_internal/CON", "_internal/.env"])
def test_untrusted_manifest_cannot_write_outside_stage(tmp_path, name):
    from local_crawler.desktop.installation import _manifest_id
    root = bundle(tmp_path)
    data = json.loads((root / MANIFEST).read_text(encoding="utf-8"))
    data["files"][name] = data["files"][EXECUTABLE]
    data["release_id"] = _manifest_id(data)
    (root / MANIFEST).write_text(json.dumps(data), encoding="utf-8")
    with pytest.raises(ValueError):
        install_bundle(root, tmp_path / "program")
    assert not (tmp_path / "outside.exe").exists()


def test_installer_rejects_unlisted_user_directory_without_opening_it(tmp_path, monkeypatch):
    root = bundle(tmp_path)
    private = root / "data/.env"
    private.parent.mkdir()
    private.write_bytes(b"synthetic private settings")
    from pathlib import Path
    original = Path.open
    def guarded(path, *args, **kwargs):
        if path == private:
            raise AssertionError("unlisted private file must not be opened")
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, "open", guarded)
    with pytest.raises(ValueError, match="프로그램 외의 폴더"):
        install_bundle(root, tmp_path / "program")


def test_interrupted_copy_never_promotes_partial_or_changes_old_version(tmp_path, monkeypatch):
    root = bundle(tmp_path)
    old = tmp_path / "program/old-user-file.txt"
    old.parent.mkdir()
    old.write_text("preserve me", encoding="utf-8")
    def fail(*args, **kwargs):
        raise OSError("synthetic disk interruption")
    monkeypatch.setattr("local_crawler.desktop.installation.shutil.copyfileobj", fail)
    with pytest.raises(OSError):
        install_bundle(root, old.parent)
    assert old.read_text(encoding="utf-8") == "preserve me"
    assert not list(old.parent.glob("app-*"))
    assert len(list(old.parent.glob(".partial-*"))) == 1


def _windows_io(path):
    return Path("\\\\?\\" + str(path.absolute()))


def _long_windows_root(base, name):
    path = base / name
    while len(str(path)) < 270:
        path /= name
    return path


@pytest.mark.skipif(os.name != "nt", reason="Windows extended-length filesystem paths")
def test_long_korean_bundle_copy_verify_repeat_and_interruption(tmp_path, monkeypatch):
    # Both the input and installed resource exceed MAX_PATH, while every single
    # component remains short. These are synthetic bytes, never a real bundle.
    source = _long_windows_root(tmp_path, "원본 한글 자료")
    resource = "_internal/lxml/isoschematron/resources/xsl/iso-schematron-xslt1/iso_schematron_skeleton_for_xslt1.xsl"
    _windows_io(source / resource).parent.mkdir(parents=True)
    _windows_io(source / resource).write_bytes(b"1.25 NOT 12.5")
    _windows_io(source / EXECUTABLE).write_bytes(b"synthetic executable")
    assert len(str(source / resource)) >= 260
    make_manifest(source, source_commit="a" * 40, source_build_id="b" * 64)
    target = _long_windows_root(tmp_path, "설치 한글 공간")
    assert len(str(target)) >= 260
    result = install_bundle(source, target)
    installed = Path(result["directory"])
    assert not result["directory"].startswith("\\\\?\\")
    assert not result["executable"].startswith("\\\\?\\")
    assert len(str(installed / resource)) >= 260
    assert _windows_io(installed / resource).read_bytes() == b"1.25 NOT 12.5"
    assert verify_bundle(installed)["release_id"] == result["release_id"]
    assert install_bundle(source, target)["status"] == "already_installed"
    assert set(json.loads(_windows_io(installed / MANIFEST).read_text(encoding="utf-8"))["files"]) == {
        EXECUTABLE, resource,
    }
    failed_target = _long_windows_root(tmp_path, "실패 한글 보존")
    def fail(*args, **kwargs):
        raise OSError("synthetic disk interruption")
    monkeypatch.setattr("local_crawler.desktop.installation.shutil.copyfileobj", fail)
    with pytest.raises(OSError, match="synthetic disk interruption"):
        install_bundle(source, failed_target)
    assert len(list(_windows_io(failed_target).glob(".partial-*"))) == 1
    assert not list(_windows_io(failed_target).glob("app-*"))


@pytest.mark.skipif(os.name != "nt", reason="Windows directory junction")
def test_extended_paths_still_reject_junction_without_traversal(tmp_path, monkeypatch):
    source = bundle(tmp_path)
    outside = tmp_path / "outside"
    outside.mkdir()
    subprocess.run(["cmd", "/c", "mklink", "/J", str(source / "_internal/junction"), str(outside)],
                   check=True, capture_output=True)
    long_source = _long_windows_root(tmp_path, "긴 한글 원본 폴더")
    _windows_io(long_source.parent).mkdir(parents=True)
    _windows_io(source).rename(_windows_io(long_source))
    junction = _windows_io(long_source / "_internal/junction")
    assert len(str(long_source / "_internal/junction")) >= 260
    original = Path.iterdir
    def guarded(path):
        if path == junction:
            raise AssertionError("junction must not be traversed")
        return original(path)
    monkeypatch.setattr(Path, "iterdir", guarded)
    with pytest.raises(ValueError, match="링크·정션"):
        install_bundle(long_source, tmp_path / "not_created")
    assert not (tmp_path / "not_created").exists()
