"""Synthetic search receipts only. No provider requests."""

import importlib.util
import json
from pathlib import Path

import pytest

from local_crawler.discovery import ProviderResult, WebDiscovery

_spec = importlib.util.spec_from_file_location(
    "eval_korean_search", Path(__file__).resolve().parents[1] / "scripts" / "eval_korean_search.py"
)
audit = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(audit)


@pytest.fixture
def case():
    return audit.load_suite("v1")[0]


async def receipt(case, urls, outcome="ok"):
    engine = WebDiscovery(None)

    async def dispatch(provider, query, run):
        return ProviderResult(
            outcome=outcome,
            results=[dict(title="example", url=url) for url in urls],
            metadata={"request_dispatched": True},
        )

    engine._dispatch = dispatch
    engine._health_identity = lambda provider: "test-eval-" + outcome
    return await engine.search(case["query"], limit=5)


async def test_raw_and_wrapped_receipts(tmp_path, case):
    host = case["domains"][0]
    data = await receipt(
        case,
        [
            "/relative",
            "ftp://bad.example/",
            f"https://fake{host}",
            f"https://{host}.example",
            f"https://other.example/?q={host}",
            f"https://WWW.{host}/",
            f"https://{host}",
        ],
    )
    for snapshot in (data, {"result": data, "summary": {"first_rank": 1}}):
        (tmp_path / "H01.json").write_text(json.dumps(snapshot), encoding="utf8")
        report = audit.evaluate("v1", tmp_path)
        assert report["statuses"] == {"ok": 1, "missing": 9}
        assert report["target_hits"] == report["with_candidates"] == 1
        row = report["rows"][0]
        assert row["first_rank"] == 4 and row["outcomes"] == ["ok"]
        assert row["relative_url"] == row["invalid"] == 1 and row["domain_filtered"] == 0
        assert host not in str(report) and case["query"] not in str(report)


async def test_empty_failure_and_inconsistent_records(tmp_path):
    for case, urls, outcome in zip(
        audit.load_suite("v1"),
        [[], [], ["/bad"], ["https://other.example/"]],
        ["empty", "ratelimited", "ok", "ok"],
    ):
        data = await receipt(case, urls, outcome)
        (tmp_path / (case["id"] + ".json")).write_text(json.dumps(data), encoding="utf8")
    (tmp_path / "H05.json").write_text('{"x":1,"x":2}', encoding="utf8")
    report = audit.evaluate("v1", tmp_path)
    assert report["statuses"] == {
        "no_results": 1,
        "error": 2,
        "ok": 1,
        "invalid_snapshot": 1,
        "missing": 5,
    }
    assert report["rows"][1]["outcomes"] == ["ratelimited"]
    assert report["rows"][2]["relative_url"] == 1
    assert report["target_hits"] == 0 and report["with_candidates"] == 1


@pytest.mark.parametrize(
    "mutation",
    [
        {"status": "success"},
        {"status": "error"},
        {"query": "changed"},
        {"effective_query": "changed"},
        {"requested_domains": ["example.org"]},
        {"attempts": []},
        {"limit": 6},
    ],
)
async def test_altered_receipt(case, mutation):
    data = await receipt(case, ["https://target.example/"])
    with pytest.raises(ValueError):
        audit.score_case(case, data | mutation)


@pytest.mark.parametrize(
    "url",
    [
        "/relative",
        "ftp://target.example/",
        "https://fake.example@target.example",
        "https://target.example:99999",
        "https://bad..target.example",
        "https://other.example/#dup",
    ],
)
async def test_malformed_or_duplicate_url(case, url):
    data = await receipt(case, ["https://other.example/", "https://target.example/"])
    data["results"][1]["url"] = url
    with pytest.raises(ValueError):
        audit.score_case(case, data)


def test_reject_changed_suite(tmp_path, monkeypatch):
    monkeypatch.setattr(audit, "BENCHMARKS", tmp_path)
    (tmp_path / "korean-search-v1.json").write_text("[]", encoding="utf8")
    with pytest.raises(ValueError):
        audit.load_suite("v1")


async def test_public_ip_candidate_does_not_hide_a_valid_host_match(case):
    urls = [f"https://{case['domains'][0]}/", "https://1.1.1.1/", "https://[2606:4700:4700::1111]/"]
    data = await receipt(case, urls)
    row = audit.score_case(case, data)
    assert row["first_rank"] == 1 and row["candidates"] == 3
    for url in ("http://127.0.0.1/", "http://[::1]/"):
        data["results"][1]["url"] = url
        with pytest.raises(ValueError):
            audit.score_case(case, data)


async def test_opt_in_sampler_stops_if_ddgs_cannot_distinguish_a_refusal(tmp_path, monkeypatch):
    from types import SimpleNamespace
    from unittest.mock import AsyncMock
    from ddgs.http_client import HttpClient

    calls = []

    def refuse(self, method, url, **kwargs):
        calls.append(url)
        return SimpleNamespace(status_code=429, text="<html></html>")

    monkeypatch.setattr(HttpClient, "request", refuse)
    monkeypatch.setattr(audit.asyncio, "sleep", AsyncMock())
    monkeypatch.setattr(WebDiscovery, "_health_identity", lambda self, name: "ko-test-refused")
    output = tmp_path / "refused"
    await audit.collect("v1", output)
    assert calls
    assert list(output.iterdir()) == [output / "H01.json"]
    assert audit.evaluate("v1", output)["statuses"] == {"error": 1, "missing": 9}


def test_reject_link(tmp_path):
    target = tmp_path / "target"
    target.write_text("{}", encoding="utf8")
    path = tmp_path / "H01.json"
    try:
        path.symlink_to(target)
    except OSError:
        pytest.skip("No permission to create symlinks")
    with pytest.raises(ValueError):
        audit.checked_path(path)


def test_reject_hardlink(tmp_path):
    target = tmp_path / "target"
    target.write_text("{}", encoding="utf8")
    path = tmp_path / "H01.json"
    path.hardlink_to(target)
    with pytest.raises(ValueError):
        audit.checked_path(path)


async def test_inconsistent_counts_and_effective_query(case):
    data = await receipt(case, ["https://target.example/"])
    attempt = data["attempts"][0]
    for mutation in [
        {"outcome": "timeout"},
        {"effective_query": "changed"},
        {"result_count": True},
        {"candidate_counts": dict(attempt["candidate_counts"], invalid=-1)},
    ]:
        with pytest.raises(ValueError):
            audit.score_case(case, data | {"attempts": [attempt | mutation]})


@pytest.mark.parametrize("suite", ["v1", "v2", "v3", "v4"])
async def test_opt_in_sampler_pins_queries_and_stops_on_refusal(tmp_path, monkeypatch, suite):
    from unittest.mock import AsyncMock

    cases = audit.load_suite(suite)
    sleep = AsyncMock()
    calls = []

    async def fake(self, query, *, limit):
        assert limit == 5 and self._providers() == ["ddgs"] and self.fetcher is None
        case = cases[len(calls)]
        assert query == case["query"]
        calls.append(query)
        return await receipt(case, [], "empty" if len(calls) == 1 else "ratelimited")

    class Isolated(WebDiscovery):
        search = fake

    monkeypatch.setattr(audit, "WebDiscovery", Isolated)
    monkeypatch.setattr(audit.asyncio, "sleep", sleep)
    monkeypatch.setenv("SEARXNG_URL", "https://should-not-be-used.example/")
    monkeypatch.setenv("CRAWLER_OPENAI_WEB_SEARCH", "on")
    output = tmp_path / "snapshots"
    await audit.collect(suite, output)
    sleep.assert_awaited_once_with(4)
    with pytest.raises(FileExistsError):
        await audit.collect(suite, output)
    assert len(calls) == 2
    report = audit.evaluate(suite, output)
    assert report["statuses"] == {"no_results": 1, "error": 1, "missing": len(cases) - 2}
    assert report["with_candidates"] == report["target_hits"] == 0
