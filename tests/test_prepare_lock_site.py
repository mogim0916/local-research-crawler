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
    result = module.prepare(checkout, "appgprj_test123")
    assert result["published"] is False
    assert result["source_files"] == len(module.SITE_FILES) + len(module.CORE_FILES)
    assert result["d1"] == "DB" and result["r2"] == "BUCKET"
    settings = json.loads((checkout / ".openai/hosting.json").read_text(encoding="utf-8"))
    assert settings == {"project_id": "appgprj_test123", "d1": "DB", "r2": "BUCKET", "capabilities": {}}
    assert (checkout / "lib/lock/core.mjs").is_file()
    assert (checkout / "lib/lock/archive.mjs").is_file()
    assert (checkout / "lib/lock/archive-queries.json").is_file()
    assert (checkout / "app/api/v2/[...path]/route.ts").is_file()
    assert (checkout / "drizzle/0001_burly_iron_lad.sql").is_file()
    assert (checkout / "drizzle/meta/0001_snapshot.json").is_file()
    assert (checkout / "db/schema.ts").is_file()
    assert not any(p.name.startswith(".env") or p.suffix == ".dpapi" for p in checkout.rglob("*"))


def source():
    return Path(__file__).parents[1] / "services/pc-lock-coordinator/site"


def test_historical_snapshot_bytes_and_old_journal_values_are_preserved(module, checkout):
    migration = checkout / "drizzle/0000_sudden_switch.sql"
    migration.parent.mkdir()
    migration.write_bytes((source() / "drizzle/0000_sudden_switch.sql").read_bytes())
    snapshot = checkout / module.HISTORICAL_SNAPSHOT
    snapshot.parent.mkdir()
    retained = json.dumps(json.loads((source() / module.HISTORICAL_SNAPSHOT).read_bytes()), separators=(",", ":")).encode()
    snapshot.write_bytes(retained)
    journal = checkout / module.JOURNAL
    history = json.loads((source() / module.JOURNAL).read_bytes())
    old_entries = history["entries"][:1]
    history["entries"] = old_entries
    journal.write_text(json.dumps(history), encoding="utf-8")
    original_migration = migration.read_bytes()
    module.prepare(checkout, "appgprj_test123")
    assert snapshot.read_bytes() == retained
    assert migration.read_bytes() == original_migration
    updated = json.loads(journal.read_bytes())
    assert updated["entries"][:1] == old_entries
    assert updated["entries"] == json.loads((source() / module.JOURNAL).read_bytes())["entries"]
    assert (checkout / "drizzle/0001_burly_iron_lad.sql").read_bytes() == (source() / "drizzle/0001_burly_iron_lad.sql").read_bytes()
    before = {path: path.read_bytes() for path in checkout.rglob("*") if path.is_file()}
    module.prepare(checkout, "appgprj_test123")
    assert {path: path.read_bytes() for path in checkout.rglob("*") if path.is_file()} == before


@pytest.mark.parametrize("difference", ["old_entry", "ahead", "dialect", "extra", "invalid", "boolean_number"])
def test_journal_conflicts_fail_before_any_source_changes(module, checkout, difference):
    journal = checkout / module.JOURNAL
    journal.parent.mkdir(parents=True)
    content = json.loads((source() / module.JOURNAL).read_bytes())
    if difference == "old_entry":
        content["entries"][0]["when"] += 1
    elif difference == "ahead":
        content["entries"].append({"idx": 2, "tag": "unreviewed"})
    elif difference == "dialect":
        content["dialect"] = "postgresql"
    elif difference == "extra":
        content["unreviewed"] = True
    elif difference == "boolean_number":
        content["entries"][0]["breakpoints"] = 1
    journal.write_bytes(b"bad JSON" if difference == "invalid" else json.dumps(content).encode())
    before = journal.read_bytes()
    hosting_before = (checkout / ".openai/hosting.json").read_bytes()
    with pytest.raises(ValueError, match="migration"):
        module.prepare(checkout, "appgprj_test123")
    assert journal.read_bytes() == before
    assert (checkout / ".openai/hosting.json").read_bytes() == hosting_before
    assert not (checkout / "app").exists()


def test_historical_snapshot_semantic_difference_fails_without_overwrite(module, checkout):
    snapshot = checkout / module.HISTORICAL_SNAPSHOT
    snapshot.parent.mkdir(parents=True)
    data = json.loads((source() / module.HISTORICAL_SNAPSHOT).read_bytes())
    data["id"] = "00000000-0000-0000-0000-000000000000"
    snapshot.write_text(json.dumps(data), encoding="utf-8")
    before = snapshot.read_bytes()
    with pytest.raises(ValueError, match="snapshot"):
        module.prepare(checkout, "appgprj_test123")
    assert snapshot.read_bytes() == before
    assert not (checkout / "app").exists()


def test_new_migration_and_snapshot_are_immutable_too(module, checkout):
    for relative in ("drizzle/0001_burly_iron_lad.sql", "drizzle/meta/0001_snapshot.json"):
        target = checkout / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(b"retained unreviewed history")
        with pytest.raises(ValueError, match="migration"):
            module.prepare(checkout, "appgprj_test123")
        assert target.read_bytes() == b"retained unreviewed history"
        assert not (checkout / "app").exists()
        target.unlink()


def test_unreviewed_migration_history_is_not_silently_combined(module, checkout):
    target = checkout / "drizzle/0002_unreviewed.sql"
    target.parent.mkdir()
    target.write_bytes(b"-- unreviewed later history")
    with pytest.raises(ValueError, match="unreviewed"):
        module.prepare(checkout, "appgprj_test123")
    assert not (checkout / "app").exists()


def test_destination_directory_conflict_preflights_before_other_files(module, checkout):
    (checkout / "lib/lock/archive.mjs").mkdir(parents=True)
    with pytest.raises(ValueError, match="plain files"):
        module.prepare(checkout, "appgprj_test123")
    assert not (checkout / "app").exists()


def test_existing_r2_binding_and_unrelated_hosting_fields_are_preserved(module, checkout):
    hosting = checkout / ".openai/hosting.json"
    config = json.loads(hosting.read_bytes())
    config.update(d1="DB", r2="BUCKET", extra={"private": True})
    retained = json.dumps(config, separators=(",", ":")).encode()
    hosting.write_bytes(retained)
    result = module.prepare(checkout, "appgprj_test123")
    assert result["d1"] == "DB" and result["r2"] == "BUCKET"
    assert hosting.read_bytes() == retained


@pytest.mark.parametrize("missing", [False, True])
def test_archive_binding_is_added_when_database_binding_already_exists(module, checkout, missing):
    hosting = checkout / ".openai/hosting.json"
    config = json.loads(hosting.read_bytes())
    config.update(d1="DB", extra={"private": True})
    if missing:
        config.pop("r2")
    hosting.write_text(json.dumps(config), encoding="utf-8")
    result = module.prepare(checkout, "appgprj_test123")
    assert result["r2"] == "BUCKET" and result["published"] is False
    assert json.loads(hosting.read_bytes()) == {**config, "r2": "BUCKET"}


@pytest.mark.parametrize("foreign", ["OTHER", "", {}, [], 1, True])
def test_foreign_r2_is_rejected_read_only_with_zero_mutations(module, checkout, foreign):
    hosting = checkout / ".openai/hosting.json"
    config = json.loads(hosting.read_bytes())
    config["r2"] = foreign
    hosting.write_text(json.dumps(config), encoding="utf-8")
    page = checkout / "app/page.tsx"
    page.parent.mkdir()
    page.write_bytes(b"// retained page")
    before = {path.relative_to(checkout): path.read_bytes() if path.is_file() else None
              for path in checkout.rglob("*")}
    with pytest.raises(ValueError, match="R2 binding"):
        module.prepare(checkout, "appgprj_test123")
    after = {path.relative_to(checkout): path.read_bytes() if path.is_file() else None
             for path in checkout.rglob("*")}
    assert after == before
