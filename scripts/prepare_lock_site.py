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


SITE_FILES = ("app/api/lock/[action]/route.ts", "app/page.tsx", "app/layout.tsx",
              "db/schema.ts", "cloudflare-env.d.ts", "drizzle/0000_sudden_switch.sql",
              "drizzle/meta/0000_snapshot.json", "drizzle/meta/_journal.json")


def _plain(path):
    for item in [*reversed(path.parents), path]:
        if item.is_symlink() or (hasattr(item, "is_junction") and item.is_junction()):
            raise ValueError("Use the explicitly selected plain Sites checkout")


def prepare(checkout: Path, project_id: str):
    checkout = Path(checkout).absolute()
    hosting = checkout / ".openai/hosting.json"
    _plain(hosting)
    config = json.loads(hosting.read_text(encoding="utf-8"))
    if (not re.fullmatch(r"appgprj_[a-zA-Z0-9]+", project_id)
            or config.get("project_id") != project_id or config.get("d1") not in {None, "DB"}):
        raise ValueError("Site identity or database binding does not match the selected service")
    if not (checkout / "vite.config.ts").is_file() or not (checkout / "worker/index.ts").is_file():
        raise ValueError("Use the supported Vinext starter with its Sites integration")
    source = Path(__file__).resolve().parents[1] / "services/pc-lock-coordinator"
    files = [(source / "site" / name, checkout / name) for name in SITE_FILES]
    files += [(source / name, checkout / "lib/lock" / name) for name in ("core.mjs", "queries.json")]
    # Preflight every path and migration before touching any destination.
    for origin, target in files:
        _plain(target)
        if (target.is_relative_to(checkout / "drizzle") and target.exists()
                and target.read_bytes() != origin.read_bytes()):
            raise ValueError("Preserve existing migrations; append a reviewed migration instead")
    config["d1"] = "DB"
    for origin, target in files:
        target.parent.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".pending-" + secrets.token_hex(8))
        try:
            with temporary.open("xb") as stream:
                stream.write(origin.read_bytes())
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, target)
        finally:
            temporary.unlink(missing_ok=True)
    # Preserve project ID and every unrelated declaration.
    temporary = hosting.with_name("hosting.pending-" + secrets.token_hex(8))
    try:
        with temporary.open("x", encoding="utf-8") as stream:
            json.dump(config, stream, ensure_ascii=False, indent=2)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, hosting)
    finally:
        temporary.unlink(missing_ok=True)
    return {"project_id": project_id, "source_files": len(files), "d1": "DB", "published": False}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--checkout", type=Path, required=True)
    parser.add_argument("--project-id", required=True)
    args = parser.parse_args()
    print(json.dumps(prepare(args.checkout, args.project_id)))


if __name__ == "__main__":
    main()
