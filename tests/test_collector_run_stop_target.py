"""Exercise the acquisition threshold and the independent collector limits."""

import argparse
import ast
import asyncio
from hashlib import sha256
import inspect
import json
from types import SimpleNamespace

import pytest
import test_bounded_run_allowlist as fixture

from local_crawler import service as service_module


checkpoint = fixture.checkpoint
c = fixture.c


@pytest.mark.parametrize("bad", [0, -1, "0", "-25", "no", "7,250", "7250.5", 7250.0, True, None])
def test_invalid_target_rejects_before_opening_checkpoint(monkeypatch, bad):
    monkeypatch.setattr(c, "State", lambda **kwargs: pytest.fail("Invalid threshold opened the checkpoint."))
    with pytest.raises(argparse.ArgumentTypeError, match="positive integer"):
        asyncio.run(c.run(SimpleNamespace(stop_at_fulltexts=bad)))


@pytest.mark.parametrize(("target", "current", "expected_calls"), [
    (None, 6999, 1),
    (None, 7000, 0),
    (7250, 7249, 1),
    (7250, 7250, 0),
])
def test_scheduler_honors_effective_threshold_and_records_run_configuration(checkpoint, monkeypatch,
                                                                           target, current, expected_calls):
    data, docs = checkpoint
    allowed = "https://example.org/approved"
    outsider = "https://example.org/outside"
    with fixture.open_state() as state:
        fixture.add(state, fixture.candidate(allowed), "queued")
        fixture.add(state, fixture.candidate(outsider), "queued")
        state.db.commit()
    raw = json.dumps({"capture_ids": [fixture.capture_id(allowed)]}).encode()
    path = data / "allowlist.json"
    path.write_bytes(raw)
    arguments = {"ingest_only": False, "run_seconds": 5, "idle_seconds": 0,
                 "run_allowlist": (path, sha256(raw).hexdigest())}
    if target is not None:
        arguments["stop_at_fulltexts"] = str(target)
    observed = []
    counts = c.State.counts

    class DisposableService:
        def __init__(self, *args, **kwargs):
            pass

        async def _scrape(self, url, *args):
            observed.append(url)
            raise OSError("synthetic allowed capture failure")

        async def aclose(self):
            pass

    class NoNetwork:
        def __init__(self, *args, **kwargs):
            pass

    monkeypatch.setattr(c, "SafeFetcher", NoNetwork)
    monkeypatch.setattr(c.State, "counts", lambda self: counts(self) | {"total": current})
    monkeypatch.setattr(c.State, "baseline", lambda self: None)
    monkeypatch.setattr(service_module, "CrawlerService", DisposableService)
    asyncio.run(c.run(SimpleNamespace(**arguments)))
    assert observed == [allowed] * expected_calls
    record, = (docs / "runs").glob("*.json")
    configuration = json.loads(record.read_bytes())["configuration"]
    assert configuration["stop_at_fulltexts"] == (target or 7000)
    assert configuration["bounded_run"]["capture_id_count"] == 1
    assert json.loads((docs / "summary.json").read_bytes())["target_unique_main_text"] == 7000


@pytest.mark.parametrize("condition", ["raw_cap", "attempt_cap", "data_cap", "minimum_free", "elapsed"])
def test_headroom_cannot_suppress_an_independent_stop(condition):
    scope = {
        "counts": {"total": 7000}, "stop_at_fulltexts": 7250,
        "raw_bytes": 0, "body_attempts": 0, "disk_bytes": 0,
        "time": SimpleNamespace(monotonic=lambda: 10), "started": 9,
        "args": SimpleNamespace(run_seconds=3600),
        "DATA": object(),
        "shutil": SimpleNamespace(disk_usage=lambda path: SimpleNamespace(free=20_000_000_000)),
        "MAX_NEW_RAW_BYTES": c.MAX_NEW_RAW_BYTES, "MAX_NEW_DISK_BYTES": c.MAX_NEW_DISK_BYTES,
        "MIN_FREE_DISK_BYTES": c.MIN_FREE_DISK_BYTES,
    }
    node, = [node for node in ast.walk(ast.parse(inspect.getsource(c.run)))
             if isinstance(node, ast.Assign)
             and any(isinstance(target, ast.Name) and target.id == "stop" for target in node.targets)]
    expression = compile(ast.Expression(node.value), "<collector stop condition>", "eval")
    assert eval(expression, scope) is False
    conditions = {
        "raw_cap": {"raw_bytes": 6_000_000_000},
        "attempt_cap": {"body_attempts": 12_000},
        "data_cap": {"disk_bytes": 20_000_000_000},
        "minimum_free": {"shutil": SimpleNamespace(disk_usage=lambda path: SimpleNamespace(free=9_999_999_999))},
        "elapsed": {"args": SimpleNamespace(run_seconds=1)},
    }
    assert eval(expression, scope | conditions[condition]) is True
