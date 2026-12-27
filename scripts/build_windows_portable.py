"""Build an isolated onedir candidate from committed code, never an operating venv."""
from __future__ import annotations

import argparse
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tarfile
import tomllib
import zipfile


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--build-python", type=Path)
    parser.add_argument("--extra", action="append", default=[], choices=("browser", "ocr"),
                        help="Pack this optional part too; repeat the option for both")
    parser.add_argument("--tunnel-release", type=Path,
                        help="Verified public Windows tunnel release bin directory; never an env file")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("Build the Windows artifact on Windows.")
    if args.extra and args.build_python:
        parser.error("An existing build interpreter packs the optional parts that are installed in it.")
    root = Path(__file__).resolve().parents[1]
    source_paths = ["src", "tests", "scripts", "packaging", "services", "pyproject.toml",
                    "requirements-windows.lock", "requirements-build-windows.txt"]
    dirty = subprocess.check_output(["git", "status", "--porcelain", "--", *source_paths], cwd=root)
    if dirty:
        parser.error("Commit the build inputs first; recorder-only documentation may remain dirty.")
    output = args.output.resolve()
    if output.exists():
        parser.error("Use a new output folder; previous build evidence is preserved.")
    output.mkdir(parents=True)
    commit = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=root, text=True).strip()
    archive = subprocess.check_output(["git", "archive", "--format=tar", commit], cwd=root)
    source = output / "source"
    source.mkdir()
    with tarfile.open(fileobj=io.BytesIO(archive)) as package:
        package.extractall(source, filter="data")
    keep = {"SYSTEMROOT", "WINDIR", "TEMP", "TMP", "COMSPEC", "PATHEXT", "PATH", "USERPROFILE",
            "LOCALAPPDATA", "APPDATA", "HOMEDRIVE", "HOMEPATH", "PROGRAMFILES", "PROGRAMFILES(X86)",
            "PROGRAMDATA", "PROCESSOR_ARCHITECTURE", "NUMBER_OF_PROCESSORS"}
    env = {key: value for key, value in os.environ.items() if key.upper() in keep}
    env.update(PYTHONUTF8="1", PYTHONDONTWRITEBYTECODE="1")
    python = args.build_python.resolve(strict=True) if args.build_python else output / "build-venv/Scripts/python.exe"
    if args.build_python:
        if not python.is_relative_to(root / "tmp") or python.is_relative_to(root / ".venv"):
            parser.error("An existing build interpreter must be in an isolated project tmp folder.")
    else:
        subprocess.run([sys.executable, "-m", "venv", str(output / "build-venv")], check=True, env=env)
    checks = []
    def run(name, command):
        with (output / (name + ".txt")).open("wb") as log:
            result = subprocess.run(command, cwd=source, env=env, stdout=log, stderr=subprocess.STDOUT)
        checks.append({"name": name, "exit_code": result.returncode})
        (output / "steps.json").write_text(json.dumps(checks, indent=2), encoding="utf-8")
        if result.returncode:
            raise RuntimeError("Build step failed: " + name)
    if not args.build_python:
        project = tomllib.loads((source / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        extras = [need for name in args.extra for need in project["optional-dependencies"][name]]
        run("dependencies", [str(python), "-m", "pip", "install", "--disable-pip-version-check",
                             "-r", "requirements-windows.lock", "-r", "requirements-build-windows.txt", *extras])
    code = ("import sys,json;sys.path.insert(0,'src');from local_crawler.desktop.identity import build_id;"
            "from local_crawler import __version__;print(json.dumps({'source_build_id':build_id(),'version':__version__}))")
    provenance = json.loads(subprocess.check_output([str(python), "-X", "utf8", "-c", code], cwd=source, env=env))
    provenance.update(source_commit=commit)
    policy_code = ("import json,runpy,ssl;from pathlib import Path;"
                   "p=runpy.run_path('packaging/windows/runtime_ssl.py')['collect_runtime_ssl_policy']"
                   "(Path(ssl.__file__));"
                   "[item.pop('source_path') for item in p['policies']];print(json.dumps(p))")
    runtime_policy = json.loads(subprocess.check_output(
        [str(python), "-X", "utf8", "-c", policy_code], cwd=source, env=env))
    (output / "runtime-ssl-policy.json").write_text(json.dumps(runtime_policy, indent=2), encoding="utf-8")
    (source / "src/local_crawler/_build_info.json").write_text(json.dumps(provenance, indent=2), encoding="utf-8")
    run("project-install", [str(python), "-m", "pip", "install", "--no-build-isolation", "--no-deps", "."])
    env["LRC_BUILD_SOURCE"] = str(source)
    run("pyinstaller", [str(python), "-m", "PyInstaller", "--noconfirm",
        "--distpath", str(output / "dist"), "--workpath", str(output / "build"),
        str(source / "packaging/windows/LocalResearchCrawler.spec")])
    bundle = output / "dist/LocalResearchCrawler"
    sys.path.insert(0, str(source / "src"))
    if args.tunnel_release:
        from local_crawler.desktop.tunnel import runtime_manifest, verify_runtime
        release = args.tunnel_release.resolve(strict=True)
        verify_runtime(release)
        runtime = bundle / "_internal/tunnel-runtime"
        runtime.mkdir()
        specification = runtime_manifest()
        for name in [*specification["binaries"], *specification["notices"]]:
            item = release / name
            if not item.is_file() or item.is_symlink():
                raise ValueError("Public tunnel release is incomplete")
            shutil.copyfile(item, runtime / name)
        verify_runtime(runtime)
    from local_crawler.desktop.installation import make_manifest
    manifest = make_manifest(bundle, source_commit=commit, source_build_id=provenance["source_build_id"])
    zip_path = output / "LocalResearchCrawler-Windows-x64.zip"
    with zipfile.ZipFile(zip_path, "x", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as package:
        for path in sorted(bundle.rglob("*")):
            if path.is_file():
                package.write(path, "LocalResearchCrawler/" + path.relative_to(bundle).as_posix())
    receipt = {"source_commit": commit, "source_build_id": provenance["source_build_id"],
               "runtime_ssl_policy": runtime_policy,
               "release_id": manifest["release_id"], "files": len(manifest["files"]),
               "zip_sha256": hashlib.sha256(zip_path.read_bytes()).hexdigest(), "checks": checks,
               "artifact": str(zip_path), "status": "candidate_not_reviewed"}
    (output / "receipt.json").write_text(json.dumps(receipt, indent=2), encoding="utf-8")
    print(json.dumps(receipt))


if __name__ == "__main__":
    main()
