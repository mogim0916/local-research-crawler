"""Offline benchmark checks. Only this test provider knows the annotations."""

import asyncio
import json
import socket
import tempfile
from collections import Counter
from copy import deepcopy
from pathlib import Path

import pytest

from scripts import eval_deep_research as bench

TASKS = bench.load_tasks()
BY_QUERY = {t["query"]: t for t in TASKS}


def test_frozen_corpus_reachability_and_balance():
    (bench.ROOT / "tmp").mkdir(exist_ok=True)
    assert len(TASKS) == len(BY_QUERY) == 40
    assert Counter(t["language"] for t in TASKS) == {"ko": 20, "en": 20}
    assert sum("urls" in t for t in TASKS) == 8
    assert sum(len(t["facts"]) for t in TASKS) == 81
    assert sum(len({f["url"] for f in t["facts"]}) > 1 for t in TASKS) == 27
    assert sum(p.get("blocked", False) for t in TASKS for p in t["pages"]) == 10
    for task in TASKS:
        pages = {p["url"]: p for p in task["pages"]}
        assert task["id"].startswith(task["language"] + "-")
        assert 2 <= len(pages) == len(task["pages"]) <= bench.LIMITS["max_pages"]
        assert all(p["title"] and p["snippet"] for p in task["pages"])
        assert all(("body" in p) != p.get("blocked", False) for p in task["pages"])
        assert 0 < len(task["facts"]) <= 8
        assert len({f["name"] for f in task["facts"]}) == len(task["facts"])
        for f in task["facts"]:
            assert f["url"] in task.get("urls", pages)
            assert bench.in_domains(f["url"], task.get("domains"))
            assert f["evidence"].endswith(".")
            assert pages[f["url"]]["body"].count(f["evidence"]) == 1
    with tempfile.TemporaryDirectory(dir=bench.ROOT / "tmp") as work:
        path = Path(work) / "variant.json"
        path.write_text(bench.DATASET.read_text(encoding="utf-8") + " ", encoding="utf-8")
        with pytest.raises(ValueError, match="SHA-256"):
            bench.load_tasks(path)


async def test_search_uses_only_metadata_and_allows_followup_queries():
    search = bench.OfflineSearch(TASKS[0])
    first = await search.search(TASKS[0]["query"], language="ko", limit=1)
    assert len(first["results"]) == 1
    assert set(first["results"][0]) == {"url", "title", "snippet"}
    other = await search.search("안개 결항 기준", domains=["harbour.test"], limit=1)
    assert other["results"][0]["url"] == TASKS[0]["facts"][1]["url"]
    english = bench.OfflineSearch(TASKS[20])
    await english.search(TASKS[20]["query"])
    follow_up = await english.search("survey team sampling", limit=1)
    assert follow_up["results"][0]["url"] == TASKS[20]["facts"][1]["url"]
    assert await search.search("zxqvxyz") == {"status": "no_results", "results": []}
    assert not (await bench.OfflineSearch(TASKS[0]).search("안개", deadline=0))["results"]
    with pytest.raises(ValueError, match="모델"):
        await search.search("안개", allow_model=True)



async def test_both_modes_archive_direct_addresses_and_check_quotes():
    task = next(t for t in TASKS if t.get("urls"))
    for model in (False, True):
        row = await bench.run_case(task, model=model)
        assert row["error"] is None and not row["issues"] and row["unread_citations"] == 0
        assert row["read_urls"] == row["observed"]["served_urls"] and not row["observed"]["searches"]
        assert row["facts_found"] and row["passages_with_fact"] and bool(row["claims"]) == model
        assert bool(row["usage"]["model_requests"]) == model


async def test_tampered_source_bounds_replay_and_qualification():
    task = TASKS[0]
    async with bench.case_service(task) as (service, web):
        response = await bench.invoke(service, task["query"], **bench.LIMITS)
        baseline = bench.score(task, response, service, web, False)
        assert baseline["facts_found"] and not baseline["issues"] and baseline["unread_citations"] == 0
        for change in (
            {"char_range": [-1, 0]}, {"quote": "missing"}, {"source_id": "S99999"},
            {"read_archive_hint": {}}, {"quote": "x" * 40001},
        ):
            altered = deepcopy(response)
            altered["passages"][0].update(change)
            score = bench.score(task, altered, service, web, False)
            assert score["issues"] or score["unread_citations"]
        for change in ({"url": "https://unread.test/"}, {"title": "invented"}, {"content_sha256": "dead"}):
            altered = deepcopy(response)
            altered["sources"][0].update(change)
            score = bench.score(task, altered, service, web, False)
            assert score["issues"] or score["unread_citations"]
        altered = deepcopy(response)
        altered["usage"]["pages"] = 0
        assert bench.score(task, altered, service, web, False)["issues"]
        q = response["passages"][0]
        start = q["char_range"][0]
        q.update(quote=q["quote"][:-1], char_range=[start, q["char_range"][1] - 1])
        assert bench.score(task, response, service, web, False)["issues"]


async def test_copied_claim_requires_an_archived_quote_and_matching_answer():
    task = TASKS[0]
    async with bench.case_service(task) as (service, web):
        service.extraction_model = bench.CopyLines()
        response = await bench.invoke(service, task["query"], use_model=True, **bench.LIMITS)
        response["answer"] += " [S9999]"
        score = bench.score(task, response, service, web, True)
        assert score["issues"] and score["unread_citations"]
        response["claims"][0]["text"] = "invented"
        assert "복사한 주장과 원문 불일치" in bench.score(task, response, service, web, True)["issues"]


async def test_robots_and_socket_isolation():
    task = next(t for t in TASKS if any(p.get("blocked") for p in t["pages"]))
    blocked = next(p["url"] for p in task["pages"] if p.get("blocked"))

    async def attempts(service, query, **options):
        for attempt in (lambda: socket.getaddrinfo("unknown.test", 443), socket.socket):
            with pytest.raises(RuntimeError, match="네트워크"):
                attempt()
        with pytest.raises(ValueError):
            await service.discovery.search(query, allow_model=True)
        return await bench.invoke(service, query, **options)

    original = socket.getaddrinfo
    row = await bench.run_case(task, attempts)
    assert socket.getaddrinfo is original and row["issues"]
    assert row["observed"]["violations"] == 2 and row["observed"]["model_requested"]
    assert blocked not in row["observed"]["served_urls"] and blocked not in row["read_urls"]


async def test_failures_are_counted_without_echoing_errors():
    async def broken(*args, **kwargs):
        raise RuntimeError("private")

    async def malformed(*args, **kwargs):
        return ["private"]

    rows = [await bench.run_case(TASKS[0], f) for f in [broken, malformed]]
    total = bench.summarize(rows)
    assert total["errors"] == total["unscored"] == 2 and "private" not in str(rows)


def test_cli_records_both_modes(tmp_path, monkeypatch):
    monkeypatch.setattr(bench, "load_tasks", lambda: TASKS[:1])
    out = tmp_path / "scores.json"
    assert bench.main(["--output", str(out)]) == 0
    data = json.loads(out.read_text(encoding="utf8"))
    assert data["offline"] and data["model"]["summary"]["claims"] > 0
    assert data["evidence"]["summary"]["facts_found"] and data["sha256"] == bench.SHA256
    with pytest.raises(SystemExit):
        bench.main(["--output", str(bench.DATASET)])


async def test_timeout_cleanup_and_caller_cancellation(monkeypatch):
    paths = []

    async def wait(service, query, **options):
        paths.append(service.settings.db_path)
        await asyncio.sleep(1)

    async def cancelled(*args, **options):
        raise asyncio.CancelledError

    monkeypatch.setitem(bench.LIMITS, "timeout_seconds", 0)
    row = await bench.run_case(TASKS[0], wait)
    assert "TimeoutError" in row["error"] and not paths[0].parent.exists()
    with pytest.raises(asyncio.CancelledError):
        await bench.run_case(TASKS[0], cancelled)
