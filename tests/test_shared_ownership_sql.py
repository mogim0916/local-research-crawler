"""Execute the coordinator's actual SQL with independent connections and races."""
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
from pathlib import Path
import sqlite3

ROOT = Path(__file__).resolve().parents[1] / "services/pc-lock-coordinator"
QUERIES = json.loads((ROOT / "queries.json").read_text(encoding="utf-8"))


def execute(path, action, params=()):
    with sqlite3.connect(path, timeout=10) as connection:
        connection.row_factory = sqlite3.Row
        row = connection.execute(QUERIES[action], params).fetchone()
        return dict(row) if row else None


def database(tmp_path):
    path = tmp_path / "synthetic-coordinator.db"
    with sqlite3.connect(path) as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.executescript((ROOT / "schema.sql").read_text(encoding="utf-8"))
    return path


def proof(number):
    return hashlib.sha256(f"synthetic-proof-{number}".encode()).hexdigest()


def test_concurrent_devices_get_exactly_one_owner(tmp_path):
    path = database(tmp_path)
    def claim(number):
        return number, execute(path, "claim", (f"{number:032x}", proof(number), f"PC {number}"))
    with ThreadPoolExecutor(max_workers=12) as pool:
        results = list(pool.map(claim, range(1, 13)))
    owners = [(number, result) for number, result in results if result]
    assert len(owners) == 1
    winner, row = owners[0]
    assert row["generation"] == 1
    assert execute(path, "verify", (f"{winner:032x}", proof(winner), 1))
    for number, result in results:
        if number != winner:
            assert result is None
            assert execute(path, "release", (f"{number:032x}", proof(number), 1)) is None


def test_recovered_owner_fences_old_release_and_no_clock_can_steal(tmp_path):
    path = database(tmp_path)
    owner = ("a" * 32, proof(1), "First PC")
    first = execute(path, "claim", owner)
    recovered = execute(path, "claim", owner)
    assert recovered["generation"] == first["generation"] + 1
    # A timed-out previous release can reach D1 after this restarted process.
    assert execute(path, "release", (*owner[:2], first["generation"])) is None
    assert execute(path, "verify", (*owner[:2], recovered["generation"]))
    # Even an ancient diagnostic timestamp has no takeover semantics.
    with sqlite3.connect(path) as connection:
        connection.execute("UPDATE runtime_slot SET acquired_at='1900-01-01T00:00:00Z'")
    assert execute(path, "claim", ("b" * 32, proof(2), "Second PC")) is None
    assert execute(path, "release", (owner[0], proof(2), 1)) is None
    assert execute(path, "release", (*owner[:2], 1)) is None
    assert execute(path, "release", (*owner[:2], 2))["generation"] == 2
    second = execute(path, "claim", ("b" * 32, proof(2), "Second PC"))
    assert second["generation"] == 3
    assert execute(path, "verify", (*owner[:2], 1)) is None
    assert execute(path, "release", (*owner[:2], 1)) is None
    assert execute(path, "verify", ("b" * 32, proof(2), 3))


def test_late_same_owner_claim_invalidates_epoch_but_cannot_grant_another_pc(tmp_path):
    path = database(tmp_path)
    owner = ("a" * 32, proof(1), "First PC")
    first = execute(path, "claim", owner)
    recovered = execute(path, "claim", owner)
    delayed = execute(path, "claim", owner)
    assert first["generation"] < recovered["generation"] < delayed["generation"]
    assert execute(path, "verify", (*owner[:2], recovered["generation"])) is None
    assert execute(path, "release", (*owner[:2], recovered["generation"])) is None
    assert execute(path, "claim", ("b" * 32, proof(2), "Second PC")) is None
    latest = execute(path, "claim", owner)
    assert execute(path, "release", (*owner[:2], latest["generation"]))
    second = execute(path, "claim", ("b" * 32, proof(2), "Second PC"))
    assert second["generation"] == latest["generation"] + 1
    # An old claim can never replace or rotate a different owner.
    assert execute(path, "claim", owner) is None
    assert execute(path, "verify", ("b" * 32, proof(2), second["generation"]))
