"""Actual coordinator SQL, isolated SQLite files, no operating archive or keys."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sqlite3

import pytest

ROOT = Path(__file__).resolve().parents[1] / "services/pc-lock-coordinator"
LOCK = json.loads((ROOT / "queries.json").read_text(encoding="utf-8"))
SQL = json.loads((ROOT / "archive-queries.json").read_text(encoding="utf-8"))
OWNER = "a" * 32
OTHER = "b" * 32
PROOF = hashlib.sha256(b"synthetic-proof-a").hexdigest()
OTHER_PROOF = hashlib.sha256(b"synthetic-proof-b").hexdigest()
KID = "c" * 64
SHA = hashlib.sha256(b"synthetic-ciphertext").hexdigest()
FENCE = (OWNER, PROOF, 1)


def execute(path, name, args=(), *, lock=False):
    with sqlite3.connect(path, timeout=10) as conn:
        conn.row_factory = sqlite3.Row
        row = conn.execute((LOCK if lock else SQL)[name], args).fetchone()
        return dict(row) if row else None


@pytest.fixture
def db(tmp_path):
    path = tmp_path / "synthetic-service.db"
    with sqlite3.connect(path) as conn:
        conn.execute("PRAGMA journal_mode=WAL")
        conn.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    assert execute(path, "claim_v2", (OWNER, PROOF, "Synthetic PC"), lock=True)
    return path


def register(db, number=1, *, owner=FENCE, key=KID, kind="snapshot", size=3):
    object_id = f"{number:032x}"
    return execute(db, "register", (*owner, object_id, kind, key, (size + 8388607) // 8388608, size, SHA))


def sealed(db, number=1, *, owner=FENCE, key=KID, kind="snapshot"):
    object_id = f"{number:032x}"
    assert register(db, number, owner=owner, key=key, kind=kind)
    assert execute(db, "put_part", (*owner, object_id, 0, SHA, 3))
    assert execute(db, "seal", (*owner, object_id, SHA))
    return object_id


def commit(db, object_id, revision=0, *, owner=FENCE, key=KID, packs=()):
    return execute(db, "commit", (*owner, object_id, key, revision, json.dumps(packs)))


def test_initial_seed_cas_requires_zero_and_concurrent_seed_has_one_winner(db):
    ids = [sealed(db, number) for number in range(1, 13)]
    assert commit(db, ids[0], 99) is None
    with ThreadPoolExecutor(max_workers=12) as pool:
        heads = list(pool.map(lambda object_id: commit(db, object_id), ids))
    winners = [head for head in heads if head]
    assert len(winners) == 1
    assert winners[0]["head_revision"] == 1
    assert winners[0]["head_kind"] == "seed"


def test_concurrent_head_cas_does_not_lose_revision(db):
    initial = sealed(db)
    assert commit(db, initial)
    ids = [sealed(db, number) for number in range(2, 14)]
    with ThreadPoolExecutor(max_workers=12) as pool:
        heads = list(pool.map(lambda object_id: commit(db, object_id, 1), ids))
    winners = [head for head in heads if head]
    assert len(winners) == 1
    assert winners[0]["head_revision"] == 2
    assert winners[0]["head_kind"] == "final"
    assert commit(db, initial, 1) is None


def test_generation_rotation_fences_mutations_and_every_duplicate_success(db):
    object_id = sealed(db)
    assert commit(db, object_id)
    assert execute(db, "committed", (*FENCE, object_id, KID, 0, "[]"))
    assert execute(db, "claim_v2", (OWNER, PROOF, "Recovered PC"), lock=True)["generation"] == 2
    assert register(db) is None
    assert execute(db, "put_part", (*FENCE, object_id, 0, SHA, 3)) is None
    assert execute(db, "part", (*FENCE, object_id, 0)) is None
    assert execute(db, "seal", (*FENCE, object_id, SHA)) is None
    assert execute(db, "committed", (*FENCE, object_id, KID, 0, "[]")) is None
    assert commit(db, object_id, 1) is None
    assert execute(db, "owned", FENCE) is None
    assert execute(db, "object", (*FENCE, object_id)) is None
    assert execute(db, "parts", (*FENCE, object_id)) is None
    assert execute(db, "owned", (OWNER, PROOF, 2))


def test_previous_owner_cannot_mutate_or_retry_commit_but_new_owner_reuses_packs(db):
    pack_id = sealed(db, 2, kind="pack")
    object_id = sealed(db)
    assert commit(db, object_id, packs=[pack_id])
    assert execute(db, "release_v2", (*FENCE, KID, 1), lock=True)
    assert execute(db, "claim_v2", (OTHER, OTHER_PROOF, "Second PC"), lock=True)["generation"] == 2
    fence_b = (OTHER, OTHER_PROOF, 2)
    assert execute(db, "committed", (*FENCE, object_id, KID, 0, json.dumps([pack_id]))) is None
    assert execute(db, "put_part", (*fence_b, object_id, 0, SHA, 3)) is None
    assert execute(db, "seal", (*fence_b, object_id, SHA)) is None
    assert register(db, owner=fence_b) is None
    assert commit(db, object_id, 1, owner=fence_b) is None
    next_object = sealed(db, 3, owner=fence_b)
    assert commit(db, next_object, 1, owner=fence_b, packs=[pack_id])["head_revision"] == 2


def test_head_requires_sealed_snapshot_and_same_key_sealed_packs(db):
    object_id = sealed(db)
    open_pack = f"{2:032x}"
    assert register(db, 2, kind="pack")
    wrong_key_pack = sealed(db, 3, key="d" * 64, kind="pack")
    snapshot_not_pack = sealed(db, 4)
    for pack in (open_pack, wrong_key_pack, snapshot_not_pack, "f" * 32):
        assert commit(db, object_id, packs=[pack]) is None
    assert commit(db, object_id, key="d" * 64) is None
    assert commit(db, open_pack) is None
    assert commit(db, object_id)
    assert register(db, 5, key="d" * 64) is None


def test_part_metadata_sizes_and_immutable_seal_are_enforced_by_sql(db):
    assert register(db, size=8388609)
    object_id = f"{1:032x}"
    assert execute(db, "put_part", (*FENCE, object_id, 0, SHA, 1)) is None
    assert execute(db, "put_part", (*FENCE, object_id, 0, SHA, 8388608))
    assert execute(db, "put_part", (*FENCE, object_id, 0, "d" * 64, 8388608)) is None
    assert execute(db, "seal", (*FENCE, object_id, SHA)) is None
    assert execute(db, "put_part", (*FENCE, object_id, 2, SHA, 1)) is None
    assert execute(db, "put_part", (*FENCE, object_id, 1, SHA, 1))
    assert execute(db, "seal", (*FENCE, object_id, SHA))
    assert execute(db, "seal", (*FENCE, object_id, "d" * 64)) is None
    assert execute(db, "put_part", (*FENCE, object_id, 1, SHA, 1)) is None


def test_release_latest_revision_guard_and_legacy_activation(db):
    # Before activation the legacy route still rotates/releases exactly as before.
    assert execute(db, "release", FENCE, lock=True)
    assert execute(db, "claim", (OWNER, PROOF, "Old PC"), lock=True)["generation"] == 2
    fence = (OWNER, PROOF, 2)
    assert execute(db, "release_v2", (*fence, None, 0), lock=True)
    assert execute(db, "claim_v2", (OWNER, PROOF, "PC"), lock=True)["generation"] == 3
    fence = (OWNER, PROOF, 3)
    object_id = sealed(db, owner=fence)
    assert commit(db, object_id, owner=fence)
    assert execute(db, "claim", (OWNER, PROOF, "Old PC"), lock=True) is None
    assert execute(db, "release", fence, lock=True) is None
    assert execute(db, "verify", fence, lock=True)
    for key, revision in [(None, 0), (KID, 0), ("d" * 64, 1), (KID, 2)]:
        assert execute(db, "release_v2", (*fence, key, revision), lock=True) is None
    assert execute(db, "release_v2", (*fence, KID, 1), lock=True)
    assert execute(db, "claim", (OTHER, OTHER_PROOF, "Old PC"), lock=True) is None
    assert execute(db, "claim_v2", (OTHER, OTHER_PROOF, "New PC"), lock=True)


def test_failing_claim_transaction_rolls_back_generation_even_with_library(db):
    object_id = sealed(db)
    assert commit(db, object_id)
    with sqlite3.connect(db) as conn:
        with pytest.raises(sqlite3.OperationalError):
            try:
                conn.execute("BEGIN IMMEDIATE")
                assert conn.execute(LOCK["claim_v2"], (OWNER, PROOF, "Recovered PC")).fetchone()[0] == 2
                conn.execute("SELECT synthetic_injected_failure FROM archive_library").fetchone()
            except Exception:
                conn.rollback()
                raise
    assert execute(db, "owned", FENCE)


def test_generated_schema_adds_only_three_tables_and_preserves_0000(tmp_path):
    migration = ROOT / "site/drizzle"
    # Git's text=auto checks this SQL out as CRLF on Windows and LF on Linux.
    # The handoff tests separately require exact existing destination bytes.
    original_sql = (migration / "0000_sudden_switch.sql").read_bytes()
    assert hashlib.sha256(original_sql.replace(b"\r\n", b"\n")).hexdigest() == "d66e06c8630bab05451e90ad3343aa725339e8e735209984422e241b0dcae5e9"
    assert hashlib.sha256((migration / "meta/0000_snapshot.json").read_bytes()).hexdigest() == "cf7a4cd0ee84483523325e9c46e775b31a008f4b51b381c060f580737ce5910e"
    journal = json.loads((migration / "meta/_journal.json").read_text(encoding="utf-8"))
    assert journal["entries"][0] == {"idx": 0, "version": "6", "when": 1796541282746, "tag": "0000_sudden_switch", "breakpoints": True}
    with sqlite3.connect(tmp_path / "synthetic-migration.db") as conn:
        conn.executescript((migration / "0000_sudden_switch.sql").read_text(encoding="utf-8"))
        conn.execute(LOCK["claim_v2"], (OWNER, PROOF, "Unchanged PC")).fetchone()
        before = conn.execute("SELECT * FROM runtime_slot").fetchall()
        table_before = conn.execute("SELECT sql FROM sqlite_master WHERE name='runtime_slot'").fetchone()
        conn.executescript((migration / "0001_burly_iron_lad.sql").read_text(encoding="utf-8"))
        assert conn.execute("SELECT * FROM runtime_slot").fetchall() == before
        assert conn.execute("SELECT sql FROM sqlite_master WHERE name='runtime_slot'").fetchone() == table_before
        assert {row[0] for row in conn.execute("SELECT name FROM sqlite_master WHERE type='table'")} == {"runtime_slot", "archive_library", "archive_objects", "archive_parts"}
