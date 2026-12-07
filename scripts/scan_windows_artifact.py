"""Audit public bundle paths, raw files and decompressed frozen code constants.

Optional known secret values arrive only through stdin and are never reported.
Run with the isolated build interpreter, which has PyInstaller's archive reader.
"""
from __future__ import annotations

import argparse
import json
import marshal
from pathlib import Path
import types


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", type=Path, required=True)
    parser.add_argument("--report", type=Path, required=True)
    parser.add_argument("--secret-stdin", action="store_true")
    args = parser.parse_args()
    if args.report.exists():
        parser.error("Preserve the previous audit; use a new report path.")
    secrets = []
    if args.secret_stdin:
        import sys
        payload = json.loads(sys.stdin.readline(65537))
        secrets = payload.get("secret_values", [])
        if not isinstance(secrets, list) or len(secrets) > 20 or any(
                not isinstance(value, str) or not 8 <= len(value) <= 4096 for value in secrets):
            parser.error("Invalid secret scan input.")
    from local_crawler.desktop.installation import EXECUTABLE, verify_bundle
    from PyInstaller.archive.readers import CArchiveReader
    bundle = args.bundle.resolve(strict=True)
    manifest = verify_bundle(bundle)
    path_strings = {str(Path.home()), str(Path.home()).replace("\\", "/")}
    patterns = [value.encode(encoding) for value in [*secrets, *path_strings]
                for encoding in ("utf-8", "utf-16-le")]
    overlap = max((len(value) for value in patterns), default=1) - 1
    hits, objects = [], 0
    def found(value, member):
        if isinstance(value, str):
            value = value.encode("utf-8", errors="replace")
        if isinstance(value, bytes) and any(pattern.lower() in value.lower() for pattern in patterns):
            hits.append(member)
    def code(value, member):
        nonlocal objects
        if isinstance(value, types.CodeType):
            objects += 1
            found(value.co_filename, member)
            for item in value.co_consts:
                code(item, member)
        elif isinstance(value, (str, bytes)):
            found(value, member)
        elif isinstance(value, (tuple, frozenset)):
            for item in value:
                code(item, member)
    for name in manifest["files"]:
        tail = b""
        with (bundle / name).open("rb") as stream:
            for chunk in iter(lambda: stream.read(1024 * 1024), b""):
                found(tail + chunk, name)
                tail = (tail + chunk)[-overlap:] if overlap else b""
    archive = CArchiveReader(str(bundle / EXECUTABLE))
    modules = 0
    for name, toc in archive.toc.items():
        kind = toc[-1]
        if kind == "z":
            pyz = archive.open_embedded_archive(name)
            for module in pyz.toc:
                modules += 1
                code(pyz.extract(module), EXECUTABLE + ":" + module)
        elif kind in {"s", "m", "M"}:
            code(marshal.loads(archive.extract(name)), EXECUTABLE + ":" + name)
    result = {"status": "passed" if not hits else "requires_review", "release_id": manifest["release_id"],
              "verified_files": len(manifest["files"]), "embedded_modules": modules,
              "code_objects": objects, "known_secrets_checked": len(secrets),
              "machine_path_patterns_checked": len(path_strings), "hits": sorted(set(hits)),
              "values_not_reported": True, "limitation": "Exact supplied secret values and current build-user paths; not universal absence proof."}
    with args.report.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
    print(json.dumps(result, ensure_ascii=False))
    raise SystemExit(0 if not hits else 1)


if __name__ == "__main__":
    main()
