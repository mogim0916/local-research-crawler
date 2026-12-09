"""Frozen install checks use synthetic program bytes and temporary Shell roots."""
from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess

import pytest

from local_crawler.desktop import frozen_install as frozen
from local_crawler.desktop.installation import EXECUTABLE, MANIFEST, _manifest_id, make_manifest


def bundle_at(path, value=b"synthetic executable", version=None):
    path.mkdir()
    (path / EXECUTABLE).write_bytes(value)
    (path / "_internal").mkdir()
    (path / "_internal/public.txt").write_text("public", encoding="utf-8")
    data = make_manifest(path, source_commit="a" * 40, source_build_id="b" * 64)
    if version is not None:
        data["version"] = version
        data["release_id"] = _manifest_id(data)
        (path / MANIFEST).write_text(json.dumps(data), encoding="utf-8")
    return data


@pytest.fixture
def roots(tmp_path, monkeypatch):
    bundle = tmp_path / "배포 묶음"
    bundle_at(bundle)
    options = {"workspace": tmp_path / "나의 연구 작업",
               "install_root": tmp_path / "Local App Data/Programs/LocalResearchCrawler",
               "desktop_dir": tmp_path / "바탕 화면", "programs_dir": tmp_path / "시작 메뉴"}

    def save(path, **values):
        path.write_text(json.dumps(values), encoding="utf-8")

    def load(path):
        return dict(json.loads(path.read_text(encoding="utf-8")), icon_index=0)

    monkeypatch.setattr(frozen.winapi, "save_shortcut", save)
    monkeypatch.setattr(frozen.winapi, "load_shortcut", load)
    return bundle, options


def links(result):
    return [Path(row["path"]) for row in result["shortcuts"]]


def test_installs_program_only_and_executable_links(roots):
    bundle, options = roots
    result = frozen.prepare_install(bundle, **options)
    installed = Path(result["installation"]["directory"])
    assert result["installation"]["status"] == "installed"
    assert set(p.relative_to(installed).as_posix() for p in installed.rglob("*") if p.is_file()) == {
        EXECUTABLE, MANIFEST, "_internal/public.txt"}
    assert list(options["workspace"].iterdir()) == []
    for index, path in enumerate(links(result)):
        actual = frozen.winapi.load_shortcut(path)
        assert actual["target"] == str(installed / EXECUTABLE)
        assert actual["icon"] == actual["target"]
        assert actual["arguments"] == subprocess.list2cmdline([
            ("launch", "launch", "stop", "repair-connection")[index],
            "--project-dir", str(options["workspace"])])
        assert "-m " not in actual["arguments"]
        assert actual["description"].startswith("Local Research Crawler Frozen v1 ")


def test_dry_run_creates_nothing(roots):
    bundle, options = roots
    result = frozen.prepare_install(bundle, **options, dry_run=True)
    assert result["installation"]["status"] == "would_install"
    assert all(not path.exists() for path in options.values())


def test_owner_seed_install_changes_only_launch_arguments(roots):
    bundle, options = roots
    result = frozen.prepare_install(bundle, **options, archive_seed=True)
    for index, row in enumerate(result["shortcuts"]):
        assert ("--archive-seed" in row["arguments"]) is (index < 2)
    assert list(options["workspace"].iterdir()) == []


@pytest.mark.parametrize("first_seed,next_seed", [(False, True), (True, False), (True, True)])
def test_verified_seed_designation_can_change_without_touching_workspace(roots, first_seed, next_seed):
    bundle, options = roots
    frozen.prepare_install(bundle, **options, archive_seed=first_seed)
    sentinel = options["workspace"] / "preserved.txt"
    sentinel.write_bytes(b"synthetic preserved workspace")
    result = frozen.prepare_install(bundle, **options, archive_seed=next_seed)
    for index, row in enumerate(result["shortcuts"]):
        assert ("--archive-seed" in row["arguments"]) is (next_seed and index < 2)
    assert sentinel.read_bytes() == b"synthetic preserved workspace"


def test_seed_option_does_not_authorize_other_extra_arguments(roots):
    bundle, options = roots
    first = frozen.prepare_install(bundle, **options, archive_seed=True)
    path = links(first)[0]
    actual = frozen.winapi.load_shortcut(path)
    actual.pop("icon_index")
    actual["arguments"] += " --backend-port 12345"
    frozen.winapi.save_shortcut(path, **actual)
    before = {p: p.read_bytes() for p in links(first)}
    with pytest.raises(ValueError, match="인자"):
        frozen.prepare_install(bundle, **options, archive_seed=True)
    assert all(p.read_bytes() == value for p, value in before.items())


def test_repeat_and_installed_bundle_are_supported_without_data_changes(roots):
    bundle, options = roots
    first = frozen.prepare_install(bundle, **options)
    sentinel = options["workspace"] / ".env"
    sentinel.write_bytes(b"PRIVATE=not-for-copy")
    database = options["workspace"] / "archive.sqlite3"
    database.write_bytes(b"existing database")
    source = Path(first["installation"]["directory"])
    second = frozen.prepare_install(source, **options)
    assert second["installation"]["status"] == "already_installed"
    assert sentinel.read_bytes() == b"PRIVATE=not-for-copy"
    assert database.read_bytes() == b"existing database"
    assert not (source / ".env").exists()


@pytest.mark.parametrize("collision_index", [0, 1, 2, 3])
def test_foreign_or_source_link_collision_preflights_every_destination(roots, collision_index):
    bundle, options = roots
    spec = frozen.frozen_shortcut_specs(bundle / EXECUTABLE, options["workspace"], "a" * 64,
                                       desktop_dir=options["desktop_dir"],
                                       programs_dir=options["programs_dir"])[collision_index]
    path = spec["path"]
    path.parent.mkdir(parents=True)
    foreign = {key: spec[key] for key in frozen._FIELDS}
    foreign["description"] = "Local Research Crawler v1 existing source shortcut"
    frozen.winapi.save_shortcut(path, **foreign)
    before = path.read_bytes()
    with pytest.raises(ValueError, match="다른 바로가기"):
        frozen.prepare_install(bundle, **options)
    assert path.read_bytes() == before
    assert not options["install_root"].exists()
    assert not options["workspace"].exists()
    assert list(options["desktop_dir"].rglob("*.lnk")) + list(options["programs_dir"].rglob("*.lnk")) == [path]


def test_update_previous_release_and_preserve_old_program_and_data(roots, tmp_path):
    bundle, options = roots
    first = frozen.prepare_install(bundle, **options)
    old = Path(first["installation"]["directory"])
    private = options["workspace"] / "research.log"
    private.write_bytes(b"private log")
    next_bundle = tmp_path / "new release"
    bundle_at(next_bundle, b"new public exe")
    result = frozen.prepare_install(next_bundle, **options)
    assert result["installation"]["directory"] != str(old)
    assert (old / EXECUTABLE).read_bytes() == b"synthetic executable"
    assert private.read_bytes() == b"private log"
    for path in links(result):
        assert frozen.winapi.load_shortcut(path)["target"] == result["installation"]["executable"]


def test_prior_package_version_can_be_replaced_with_verified_manifest(roots, tmp_path):
    bundle, options = roots
    previous = tmp_path / "previous"
    data = bundle_at(previous, b"old binary", version="0.3.0")
    directory = options["install_root"] / ("app-" + data["release_id"][:24])
    directory.parent.mkdir(parents=True)
    previous.rename(directory)
    specs = frozen.frozen_shortcut_specs(directory / EXECUTABLE, options["workspace"], data["release_id"],
                                        desktop_dir=options["desktop_dir"],
                                        programs_dir=options["programs_dir"])
    for spec in specs:
        spec["path"].parent.mkdir(parents=True, exist_ok=True)
        frozen.winapi.save_shortcut(spec["path"], **{k: spec[k] for k in frozen._FIELDS})
    result = frozen.prepare_install(bundle, **options)
    assert result["status"] == "ok"
    assert directory.is_dir()


@pytest.mark.parametrize("field,value", [
    ("target", "C:/other/evil.exe"), ("icon", "C:/other/icon.ico"),
    ("arguments", "launch --project-dir C:/another"),
    ("working_directory", "C:/another"), ("description", "foreign"),
])
def test_owned_description_does_not_authorize_modified_link(roots, field, value):
    bundle, options = roots
    first = frozen.prepare_install(bundle, **options)
    path = links(first)[1]
    actual = frozen.winapi.load_shortcut(path)
    actual.pop("icon_index")
    actual[field] = value
    frozen.winapi.save_shortcut(path, **actual)
    before = {p: p.read_bytes() for p in links(first)}
    with pytest.raises(ValueError):
        frozen.prepare_install(bundle, **options)
    assert all(p.read_bytes() == value for p, value in before.items())


def test_corrupt_prior_executable_cannot_authorize_replacement(roots, tmp_path):
    bundle, options = roots
    result = frozen.prepare_install(bundle, **options)
    Path(result["installation"]["executable"]).write_bytes(b"tamper")
    second = tmp_path / "second"
    bundle_at(second, b"new")
    before = {p: p.read_bytes() for p in links(result)}
    with pytest.raises(ValueError):
        frozen.prepare_install(second, **options)
    assert all(p.read_bytes() == value for p, value in before.items())


def test_all_com_roundtrips_finish_before_changes(roots, monkeypatch, tmp_path):
    bundle, options = roots
    first = frozen.prepare_install(bundle, **options)
    before = {p: p.read_bytes() for p in links(first)}
    second = tmp_path / "new"
    bundle_at(second, b"new")
    save = frozen.winapi.save_shortcut
    calls = []

    def failing_save(path, **values):
        calls.append(path)
        if len(calls) == 3:
            raise OSError("synthetic COM failure")
        save(path, **values)

    monkeypatch.setattr(frozen.winapi, "save_shortcut", failing_save)
    with pytest.raises(OSError, match="COM failure"):
        frozen.prepare_install(second, **options)
    assert all(p.read_bytes() == value for p, value in before.items())
    assert sorted(options["programs_dir"].rglob("*.lnk")) == sorted(links(first)[1:])


def test_failed_commit_rolls_back_all_prior_links(roots, monkeypatch, tmp_path):
    bundle, options = roots
    first = frozen.prepare_install(bundle, **options)
    before = {p: p.read_bytes() for p in links(first)}
    second = tmp_path / "new"
    bundle_at(second, b"new")
    replace = frozen.os.replace
    calls = 0

    def fail_second(source, target):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError("synthetic atomic replace failure")
        replace(source, target)

    monkeypatch.setattr(frozen.os, "replace", fail_second)
    with pytest.raises(OSError, match="atomic replace failure"):
        frozen.prepare_install(second, **options)
    assert calls == 3  # first replacement, failure, then rollback
    assert all(p.read_bytes() == value for p, value in before.items())


def test_bad_roundtrip_does_not_create_any_link(roots, monkeypatch):
    bundle, options = roots
    load = frozen.winapi.load_shortcut
    monkeypatch.setattr(frozen.winapi, "load_shortcut", lambda p: dict(load(p), icon_index=7))
    with pytest.raises(ValueError, match="저장 결과"):
        frozen.prepare_install(bundle, **options)
    assert not list(options["desktop_dir"].rglob("*.lnk"))
    assert not list(options["programs_dir"].rglob("*.lnk"))


@pytest.mark.parametrize("overlap", ["workspace_install", "workspace_bundle", "install_in_bundle"])
def test_program_and_workspace_separation(roots, overlap):
    bundle, options = roots
    if overlap == "workspace_install":
        options["workspace"] = options["install_root"] / "workspace"
    elif overlap == "workspace_bundle":
        options["workspace"] = bundle / "workspace"
    else:
        options["install_root"] = bundle / "Programs"
    with pytest.raises(ValueError, match="분리"):
        frozen.prepare_install(bundle, **options)


def test_public_bundle_may_be_downloaded_below_existing_workspace(roots, monkeypatch):
    _, options = roots
    workspace = options["workspace"]
    workspace.mkdir()
    private = workspace / ".env"
    private.write_bytes(b"synthetic retained private configuration")
    source = workspace / "downloads/public release"
    source.parent.mkdir()
    bundle_at(source)
    original_open = Path.open

    def no_private_read(path, *args, **kwargs):
        assert path != private, "Installer must not open the workspace environment"
        return original_open(path, *args, **kwargs)

    monkeypatch.setattr(Path, "open", no_private_read)
    result = frozen.prepare_install(source, **options)
    installed = Path(result["installation"]["directory"])
    assert installed != source and not (installed / ".env").exists()
    with original_open(private, "rb") as stream:
        assert stream.read() == b"synthetic retained private configuration"


def test_bundle_containing_private_file_is_rejected_before_writes(roots):
    bundle, options = roots
    (bundle / ".env").write_bytes(b"secret")
    with pytest.raises(ValueError):
        frozen.prepare_install(bundle, **options)
    assert not options["install_root"].exists()
    assert not options["workspace"].exists()


def test_install_copy_failure_keeps_prior_links_and_workspace(roots, monkeypatch, tmp_path):
    bundle, options = roots
    result = frozen.prepare_install(bundle, **options)
    before = {p: p.read_bytes() for p in links(result)}
    private = options["workspace"] / ".env"
    private.write_bytes(b"existing private setting")
    second = tmp_path / "next bundle"
    bundle_at(second, b"new")

    def fail_copy(*args, **kwargs):
        raise OSError("synthetic disk failure")

    monkeypatch.setattr(frozen, "install_bundle", fail_copy)
    with pytest.raises(OSError, match="disk failure"):
        frozen.prepare_install(second, **options)
    assert all(p.read_bytes() == value for p, value in before.items())
    assert private.read_bytes() == b"existing private setting"
    assert Path(result["installation"]["executable"]).read_bytes() == b"synthetic executable"


def test_other_workspace_owned_link_is_still_a_collision(roots, tmp_path):
    bundle, options = roots
    result = frozen.prepare_install(bundle, **options)
    before = {p: p.read_bytes() for p in links(result)}
    options["workspace"] = tmp_path / "different workspace"
    with pytest.raises(ValueError, match="다른 바로가기"):
        frozen.prepare_install(bundle, **options)
    assert all(p.read_bytes() == value for p, value in before.items())
    assert not options["workspace"].exists()


def test_post_copy_release_identity_is_bound_to_requested_manifest(roots, monkeypatch):
    bundle, options = roots
    verify = frozen.verify_bundle
    calls = 0

    def replaced_identity(path):
        nonlocal calls
        calls += 1
        data = verify(path)
        return data if calls == 1 else dict(data, release_id="0" * 64)

    monkeypatch.setattr(frozen, "verify_bundle", replaced_identity)
    with pytest.raises(ValueError, match="배포 식별자"):
        frozen.prepare_install(bundle, **options)
    assert not options["workspace"].exists()
    assert not list(options["desktop_dir"].rglob("*.lnk"))


@pytest.mark.skipif(os.name != "nt", reason="Windows junction")
@pytest.mark.parametrize("location", ["workspace", "install", "shortcut"])
def test_junction_is_not_followed_below_authorized_roots(roots, tmp_path, location):
    bundle, options = roots
    target = tmp_path / "foreign data"
    target.mkdir()
    sentinel = target / "private.txt"
    sentinel.write_bytes(b"do not touch")
    link = tmp_path / "redirected"
    if location == "shortcut":
        options["programs_dir"].mkdir()
        link = options["programs_dir"] / "로컬 연구 크롤러"
    subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)],
                   check=True, capture_output=True)
    if location == "workspace":
        options["workspace"] = link / "workspace"
    elif location == "install":
        options["install_root"] = link / "Programs"
    with pytest.raises(ValueError, match="정션"):
        frozen.prepare_install(bundle, **options)
    assert list(target.iterdir()) == [sentinel]
    assert sentinel.read_bytes() == b"do not touch"


@pytest.mark.skipif(os.name != "nt", reason="Windows COM")
def test_real_windows_com_in_temporary_roots_only(roots, monkeypatch):
    bundle, options = roots
    monkeypatch.undo()
    result = frozen.prepare_install(bundle, **options)
    for path in links(result):
        actual = frozen.winapi.load_shortcut(path)
        assert os.path.normcase(actual["target"]) == os.path.normcase(result["installation"]["executable"])
        assert actual["icon_index"] == 0
    again = frozen.prepare_install(bundle, **options)
    assert again["installation"]["status"] == "already_installed"
