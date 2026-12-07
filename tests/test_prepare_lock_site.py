"""Source handoff refuses another Site and immutable migration replacement."""
import importlib.util
import json
from pathlib import Path

import pytest


@pytest.fixture
def module():
    spec = importlib.util.spec_from_file_location("prepare_lock_site", Path(__file__).parents[1] / "scripts/prepare_lock_site.py")
    result = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(result)
    return result


@pytest.fixture
def checkout(tmp_path):
    (tmp_path / ".openai").mkdir()
    (tmp_path / ".openai/hosting.json").write_text(json.dumps({"project_id": "appgprj_test123", "d1": None,
                                                              "r2": None, "capabilities": {}}), encoding="utf-8")
    (tmp_path / "worker").mkdir()
    (tmp_path / "worker/index.ts").write_text("// synthetic starter", encoding="utf-8")
    (tmp_path / "vite.config.ts").write_text("// synthetic starter", encoding="utf-8")
    return tmp_path


def test_wrong_site_identity_cannot_rewrite_any_file(module, checkout):
    before = (checkout / ".openai/hosting.json").read_bytes()
    with pytest.raises(ValueError, match="identity"):
        module.prepare(checkout, "appgprj_other123")
    assert (checkout / ".openai/hosting.json").read_bytes() == before
    assert not (checkout / "app").exists()


def test_migration_conflict_preflight_preserves_existing_source(module, checkout):
    migration = checkout / "drizzle/0000_sudden_switch.sql"
    migration.parent.mkdir()
    migration.write_bytes(b"-- retained previous schema; do not rewrite")
    app = checkout / "app/page.tsx"
    app.parent.mkdir()
    app.write_bytes(b"// retained previous page")
    with pytest.raises(ValueError, match="migrations"):
        module.prepare(checkout, "appgprj_test123")
    assert app.read_bytes() == b"// retained previous page"
    assert migration.read_bytes().startswith(b"-- retained previous")


def test_only_allowlisted_service_source_is_copied(module, checkout):
    assert module.prepare(checkout, "appgprj_test123")["published"] is False
    settings = json.loads((checkout / ".openai/hosting.json").read_text(encoding="utf-8"))
    assert settings == {"project_id": "appgprj_test123", "d1": "DB", "r2": None, "capabilities": {}}
    assert (checkout / "lib/lock/core.mjs").is_file()
    assert (checkout / "db/schema.ts").is_file()
    assert not any(p.name.startswith(".env") or p.suffix == ".dpapi" for p in checkout.rglob("*"))
