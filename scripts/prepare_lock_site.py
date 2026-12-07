"""Copy only reviewed coordinator source into its existing private Sites starter.

No credential, database, local environment or hosting audience is read or copied.
The caller still uses the native Sites source/build/publication workflow.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import secrets
import os


SITE_FILES = ("app/api/lock/[action]/route.ts", "app/api/v2/[...path]/route.ts", "app/page.tsx", "app/layout.tsx",
              "db/schema.ts", "cloudflare-env.d.ts", "drizzle/0000_sudden_switch.sql",
              "drizzle/0001_burly_iron_lad.sql", "drizzle/meta/0000_snapshot.json",
              "drizzle/meta/0001_snapshot.json", "drizzle/meta/_journal.json")
CORE_FILES = ("core.mjs", "queries.json", "archive.mjs", "archive-queries.json")
HISTORICAL_SNAPSHOT = "drizzle/meta/0000_snapshot.json"
JOURNAL = "drizzle/meta/_journal.json"


def _plain(path):
    for item in [*reversed(path.parents), path]:
        if item.is_symlink() or (hasattr(item, "is_junction") and item.is_junction()):
            raise ValueError("Use the explicitly selected plain Sites checkout")


def _same_json(left, right):
    # JSON booleans and numbers must remain distinct, even though True == 1.
    return json.dumps(left, sort_keys=True, separators=(",", ":")) == json.dumps(right, sort_keys=True, separators=(",", ":"))


def _journal_bytes(existing, reviewed):
    try:
        old = json.loads(existing)
        new = json.loads(reviewed)
        old_entries = old["entries"]
        new_entries = new["entries"]
        if (not isinstance(old_entries, list) or not isinstance(new_entries, list)
                or len(old_entries) > len(new_entries)
                or not _same_json({k: v for k, v in old.items() if k != "entries"},
                                  {k: v for k, v in new.items() if k != "entries"})
                or not _same_json(old_entries, new_entries[:len(old_entries)])):
            raise ValueError("Preserve existing migrations and journal entries; append only")
    except (KeyError, TypeError, AttributeError, json.JSONDecodeError, UnicodeDecodeError) as exc:
        raise ValueError("Preserve existing migrations; invalid migration journal") from exc
    if len(old_entries) == len(new_entries):
        return existing
    old["entries"] = old_entries + new_entries[len(old_entries):]
    return (json.dumps(old, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _target_plain(target):
    _plain(target)
    if target.exists() and not target.is_file():
        raise ValueError("Source destinations must be plain files")
    if any(item.exists() and not item.is_dir() for item in target.parents):
        raise ValueError("Source parent paths must be plain directories")


def prepare(checkout: Path, project_id: str):
    checkout = Path(checkout).absolute()
    hosting = checkout / ".openai/hosting.json"
    _plain(hosting)
    config = json.loads(hosting.read_text(encoding="utf-8"))
    if (not re.fullmatch(r"appgprj_[a-zA-Z0-9]+", project_id)
            or config.get("project_id") != project_id or config.get("d1") not in {None, "DB"}):
        raise ValueError("Site identity or database binding does not match the selected service")
    if config.get("r2") not in (None, "BUCKET"):
        raise ValueError("R2 binding does not match the selected archive service")
    if not (checkout / "vite.config.ts").is_file() or not (checkout / "worker/index.ts").is_file():
        raise ValueError("Use the supported Vinext starter with its Sites integration")
    source = Path(__file__).resolve().parents[1] / "services/pc-lock-coordinator"
    files = [(source / "site" / name, checkout / name) for name in SITE_FILES]
    files += [(source / name, checkout / "lib/lock" / name) for name in CORE_FILES]
    # Preflight every path and migration before touching any destination.
    writes = []
    allowed_history = {checkout / name for name in SITE_FILES if name.startswith("drizzle/")}
    _plain(checkout / "drizzle/meta")
    for pattern in ("drizzle/*.sql", "drizzle/meta/*_snapshot.json"):
        for target in checkout.glob(pattern):
            _plain(target)
            if target not in allowed_history:
                raise ValueError("Preserve existing migrations; unreviewed migration history")
    for origin, target in files:
        _plain(origin)
        _target_plain(target)
        content = origin.read_bytes()
        if target.exists():
            existing = target.read_bytes()
            if target == checkout / JOURNAL:
                content = _journal_bytes(existing, content)
            elif target == checkout / HISTORICAL_SNAPSHOT:
                try:
                    matches = _same_json(json.loads(existing), json.loads(content))
                except (json.JSONDecodeError, UnicodeDecodeError) as exc:
                    raise ValueError("Preserve existing migrations; invalid historical snapshot") from exc
                if not matches:
                    raise ValueError("Preserve existing migrations; historical snapshot differs")
                # The published snapshot has different whitespace. Its exact
                # historical bytes are retained; semantic equality is enough.
                content = existing
            elif target.is_relative_to(checkout / "drizzle") and existing != content:
                raise ValueError("Preserve existing migrations; append a reviewed migration instead")
            if existing == content:
                continue
        writes.append((target, content))
    changed_hosting = config.get("d1") != "DB" or config.get("r2") != "BUCKET"
    config["d1"] = "DB"
    config["r2"] = "BUCKET"
    for target, content in writes:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".pending-" + secrets.token_hex(8))
        try:
            with temporary.open("xb") as stream:
                stream.write(content)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    # Only declare bindings. Native Sites still provisions/builds/publishes them.
    # Preserve project ID, audience and every unrelated field.
    if not changed_hosting:
        return {"project_id": project_id, "source_files": len(files), "d1": "DB", "r2": "BUCKET", "published": False}
    temporary = hosting.with_name("hosting.pending-" + secrets.token_hex(8))
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(config, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, hosting)
    finally:
        temporary.unlink(missing_ok=True)
    return {"project_id": project_id, "source_files": len(files), "d1": "DB", "r2": "BUCKET", "published": False}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--project-id", required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.checkout, args.project_id)))


if __name__ == "__main__":
    main()
