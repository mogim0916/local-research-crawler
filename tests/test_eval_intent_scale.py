"""Regression and schema integrity tests for universal-intent-scale-v1."""

from collections import Counter
import importlib.util
import json
from pathlib import Path
import sqlite3
import subprocess
import sys
from types import SimpleNamespace

import pytest

ROOT = Path(__file__).resolve().parents[1]
SPEC_PATH = ROOT / "docs/benchmarks/universal-intent-scale-v1/spec.json"
SCRIPT_PATH = ROOT / "scripts/eval_intent_scale.py"

EXPECTED_GENRES = {
    "game": 8,
    "pop_culture": 8,
    "history": 8,
    "tech_docs": 8,
    "subculture": 7,
    "art_heritage": 7,
    "korean_admissions": 7,
    "cross_domain_edge": 7,
}
EXPECTED_STRATA = {
    "complete_multi_concept": 12,
    "korean_boundaries_and_particles": 10,
    "ambiguous_bare": 8,
    "spaced_short_hangul_and_denials": 8,
    "corroborated_and_paragraph_recall": 8,
    "contextual_jeongui_and_requests": 6,
    "sparse_and_candidate_selection": 4,
    "multi_provider_fusion": 4,
}
VALID_LABELS = frozenset(("relevant", "irrelevant", "ambiguous"))


def _load_eval_module():
    spec = importlib.util.spec_from_file_location("eval_intent_scale", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_scale_spec_schema_integrity():
    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    assert spec["name"] == "universal-intent-scale-v1"
    assert spec["benchmark_kind"] == "synthetic_offline_development_scale"
    assert spec["blind"] is False
    assert spec["semantic_truth_certification"] is False

    queries = spec["queries"]
    assert len(queries) == 60
    assert spec["query_count"] == 60
    assert spec["document_count"] == 240
    assert spec["host_hint_query_count"] == 20

    ids = [q["id"] for q in queries]
    assert len(set(ids)) == 60
    assert sum(1 for q in queries if "host_hint_args" in q) == 20

    genre_counts = Counter(q["genre"] for q in queries)
    stratum_counts = Counter(q["stratum"] for q in queries)
    assert dict(genre_counts) == EXPECTED_GENRES
    assert dict(stratum_counts) == EXPECTED_STRATA
    assert spec["genres"] == EXPECTED_GENRES
    assert spec["strata"] == EXPECTED_STRATA

    total_docs = 0
    for q in queries:
        assert isinstance(q["query"], str) and q["query"].strip()
        assert isinstance(q["default_args"], dict)
        candidates = q["candidates"]
        assert len(candidates) == 4
        total_docs += len(candidates)
        urls = [c["url"] for c in candidates]
        assert len(set(urls)) == 4
        for cand in candidates:
            assert cand["label"] in VALID_LABELS
            assert isinstance(cand["title"], str) and cand["title"].strip()
    assert total_docs == 240


async def test_scale_eval_full_offline_regression_gates():
    harness = _load_eval_module()
    report = await harness.run_evaluation(spec_path=SPEC_PATH)

    assert report["benchmark"] == "universal-intent-scale-v1"
    assert report["blind"] is False
    assert report["semantic_truth_certification"] is False

    inv = report["invariants"]
    assert inv == {
        "network_attempts": 0,
        "offset_sha_errors": 0,
        "section_excerpt_overlap_errors": 0,
        "archive_truthfulness_errors": 0,
        "hard_constraint_leak_errors": 0,
    }
    assert report["archive_link_unavailable_cases"] == 0

    overall = report["overall"]
    assert overall["queries_evaluated"] == 80
    assert overall["docs_total"] == 320
    assert overall["relevant_total"] == 164
    assert overall["irrelevant_total"] == 111
    assert overall["ambiguous_total"] == 45
    assert overall["relevant_in_sections"] + overall["relevant_in_unverified_only"] <= overall["relevant_total"]
    assert overall["section_recall"] >= 0.90
    assert overall["relevant_in_sections"] >= 150
    assert overall["off_sense_intrusion_rate"] <= 0.03
    assert overall["irrelevant_in_sections"] <= 2
    assert overall["irrelevant_auto_archived"] <= 4
    assert overall["multi_provider_queries"] == 4
    assert overall["multi_provider_secondary_read"] == 4

    default_bucket = report["by_condition"]["default"]
    assert default_bucket["queries_evaluated"] == 60
    assert default_bucket["docs_total"] == 240
    assert default_bucket["section_recall"] >= 0.90
    assert default_bucket["off_sense_intrusion_rate"] <= 0.03
    assert default_bucket["irrelevant_auto_archived"] <= 4

    hint_bucket = report["by_condition"]["host_hint"]
    assert hint_bucket["queries_evaluated"] == 20
    assert hint_bucket["docs_total"] == 80
    assert hint_bucket["section_recall"] >= 0.95
    assert hint_bucket["off_sense_intrusion_rate"] == 0.0
    assert hint_bucket["irrelevant_auto_archived"] == 0

    by_stratum = report["by_stratum"]
    assert set(by_stratum) == set(EXPECTED_STRATA)
    assert set(report["by_genre"]) == set(EXPECTED_GENRES)
    for stratum_name in (
        "korean_boundaries_and_particles",
        "contextual_jeongui_and_requests",
        "spaced_short_hangul_and_denials",
    ):
        assert by_stratum[stratum_name]["section_recall"] == 1.0
        assert by_stratum[stratum_name]["off_sense_intrusion_rate"] == 0.0
        assert by_stratum[stratum_name]["irrelevant_auto_archived"] == 0
    assert by_stratum["multi_provider_fusion"]["multi_provider_secondary_read"] == 4


def test_scale_eval_cli_filters_and_utf8_output(tmp_path):
    out_file = tmp_path / "scale-filtered.json"
    spec = json.loads(SPEC_PATH.read_text(encoding="utf-8"))
    matching = [
        q
        for q in spec["queries"]
        if q["genre"] == "korean_admissions" and q["stratum"] == "korean_boundaries_and_particles"
    ]
    expected_evals = sum(1 + int("host_hint_args" in q) for q in matching)
    assert expected_evals > 0

    proc = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            str(SCRIPT_PATH),
            "--genre",
            "korean_admissions",
            "--stratum",
            "korean_boundaries_and_particles",
            "--out",
            str(out_file),
            "--quiet",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    assert "[universal-intent-scale-v1]" in proc.stdout
    assert out_file.is_file()

    payload = json.loads(out_file.read_text(encoding="utf-8"))
    assert payload["filters"] == {
        "genre": "korean_admissions",
        "stratum": "korean_boundaries_and_particles",
    }
    assert payload["overall"]["queries_evaluated"] == expected_evals
    assert payload["overall"]["docs_total"] == expected_evals * 4
    assert all(value == 0 for value in payload["invariants"].values())
    assert payload["overall"]["section_recall"] == 1.0
    assert payload["overall"]["off_sense_intrusion_rate"] == 0.0


V2_SPEC_PATH = ROOT / "docs/benchmarks/universal-intent-scale-v2/spec.json"
EXPECTED_V2_STRATA = {
    **EXPECTED_STRATA,
    "complete_multi_concept": 20,
    "ambiguous_bare": 12,
    "korean_boundaries_and_particles": 14,
    "spaced_short_hangul_and_denials": 12,
    "corroborated_and_paragraph_recall": 12,
    "sparse_and_candidate_selection": 7,
    "multi_provider_fusion": 7,
    "paraphrase_and_synonym_recall": 30,
    "cross_lingual_retrieval": 25,
    "four_concept_and_homonym_traps": 30,
    "subtle_negation_and_contrast": 25,
}


def test_scale_v2_spec_schema_integrity():
    spec = json.loads(V2_SPEC_PATH.read_text(encoding="utf-8"))
    assert spec["name"] == "universal-intent-scale-v2"
    assert spec["benchmark_kind"] == "synthetic_offline_development_scale_v2"
    assert spec["blind"] is False
    assert spec["semantic_truth_certification"] is False
    assert spec["query_count"] == 200
    assert spec["document_count"] == 800
    assert spec["host_hint_query_count"] >= 40

    queries = spec["queries"]
    assert len(queries) == 200
    assert len({q["id"] for q in queries}) == 200
    assert sum(1 for q in queries if "host_hint_args" in q) == spec["host_hint_query_count"]

    genre_counts = Counter(q["genre"] for q in queries)
    stratum_counts = Counter(q["stratum"] for q in queries)
    assert len(genre_counts) == 8 and all(count == 25 for count in genre_counts.values())
    assert dict(stratum_counts) == EXPECTED_V2_STRATA
    assert spec["genres"] == dict(genre_counts)
    assert spec["strata"] == EXPECTED_V2_STRATA

    all_urls = []
    all_bodies = []
    for q in queries:
        assert isinstance(q["query"], str) and q["query"].strip()
        assert isinstance(q["default_args"], dict)
        candidates = q["candidates"]
        assert len(candidates) == 4
        assert len({c["url"] for c in candidates}) == 4
        for cand in candidates:
            assert cand["label"] in VALID_LABELS
            assert isinstance(cand["title"], str) and cand["title"].strip()
            all_urls.append(cand["url"])
            all_bodies.append(cand.get("markdown") or json.dumps(cand.get("json_record"), sort_keys=True))
    assert len(all_urls) == 800
    assert len(set(all_urls)) == 800
    assert len(set(all_bodies)) == 800


def test_scale_v2_cli_stratum_offline(tmp_path):
    out_file = tmp_path / "v2-cross-lingual.json"
    proc = subprocess.run(
        [
            sys.executable,
            "-X",
            "utf8",
            str(SCRIPT_PATH),
            "--spec",
            str(V2_SPEC_PATH),
            "--stratum",
            "cross_lingual_retrieval",
            "--out",
            str(out_file),
            "--quiet",
        ],
        cwd=ROOT,
        capture_output=True,
        text=True,
        encoding="utf-8",
        check=True,
    )
    assert "[universal-intent-scale-v2]" in proc.stdout
    payload = json.loads(out_file.read_text(encoding="utf-8"))
    assert payload["overall"]["queries_evaluated"] >= 25
    assert all(value == 0 for value in payload["invariants"].values())
    assert "decision_api" not in payload


async def test_scale_v2_harness_decisions_api_telemetry_and_network_guard():
    import httpx

    harness = _load_eval_module()

    def mock_decisions(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8"))
        answers = []
        for q in body["questions"]:
            if q["type"] == "score":
                answers.append({"type": "score", "name": q["name"], "score": 2.6, "confidence": 0.9})
            elif q["type"] == "choice":
                answers.append({"type": "choice", "name": q["name"], "choice": "same_sense_relevant", "confidence": 0.9})
            elif q["type"] == "predicate":
                answers.append({"type": "predicate", "name": q["name"], "probability": 0.9})
        return httpx.Response(
            200,
            json={
                "answers": answers,
                "usage": {"input_tokens": 500, "input_tokens_details": {"cached_tokens": 200}},
            },
        )

    report = await harness.run_evaluation(
        spec_path=V2_SPEC_PATH,
        stratum="multi_provider_fusion",
        decisions_api=True,
        concurrency=2,
        max_cost_usd=1.0,
        decision_transport=mock_decisions,
        emit_sections=True,
    )
    assert all(value == 0 for value in report["invariants"].values())
    dapi = report["decision_api"]
    assert dapi["enabled"] is True
    assert dapi["total_calls"] > 0
    assert dapi["total_input_tokens"] > 0
    assert dapi["total_cached_tokens"] > 0
    assert dapi["estimated_cost_usd"] > 0
    assert dapi["cost_circuit_breaker_tripped"] is False
    assert any(
        section["decision_probability"] == 0.9
        for case in report["cases"] for section in case["section_observations"]
    )


@pytest.mark.parametrize(("left", "right", "same"), [
    ("https://univEval.example.test/a", "https://univeval.example.test/a", True),
    ("https://Example.TEST:443/a", "https://example.test/a", True),
    ("HTTPS://Example.TEST:443/a", "https://example.test/a", True),
    ("HTTP://Example.TEST:80/a", "http://example.test/a", True),
    ("https://example.test:8443/a", "https://example.test/a", False),
    ("https://example.test/A", "https://example.test/a", False),
    ("https://example.test/a%2Fb", "https://example.test/a/b", False),
    ("https://example.test/a%2Fb", "https://example.test/a%2fb", False),
    ("https://example.test/a?b=2&utm_source=test&a=1#intro", "https://example.test/a?b=2&a=1", True),
    ("https://example.test/a?b=2&a=1", "https://example.test/a?a=1&b=2", False),
    ("https://bücher.example.test/a", "https://xn--bcher-kva.example.test/a", True),
    ("https://example.test/a", "https://example.test/a/", False),
])
def test_score_url_identity_is_product_normalization(left, right, same):
    from local_crawler.network import normalize_url

    harness = _load_eval_module()
    candidates = [{"url": left, "label": "relevant"}]
    sections = [{"url": right}]
    score = harness.score_case(candidates, "default", {}, [], sections, [], [], set(), url_identity=normalize_url)
    assert score["relevant_in_sections"] == int(same)


@pytest.mark.parametrize(("tail_1", "tail_2", "error"), [
    ("/doc#first", "/doc#second", "normalized URL collision"),
    ("/doc?utm_medium=x", "/doc?fbclid=y", "normalized URL collision"),
    ("/a%2Fb", "/a/b", "legacy url_key routing collision"),
    ("/doc?a=1&b=2", "/doc?b=2&a=1", "legacy url_key routing collision"),
])
def test_fixture_fetcher_rejects_collisions(tail_1, tail_2, error):
    harness = _load_eval_module()
    candidates = [{"url": f"https://example.test{tail}"} for tail in (tail_1, tail_2)]
    with pytest.raises(ValueError, match=error):
        harness.FixtureFetcher(candidates)


@pytest.mark.parametrize(("urls", "error"), [
    (["https://username:password@example.test/doc"], "invalid fixture URL"),
    (["https://example.test/doc#first", "https://example.test/doc#last"], "normalized URL collision"),
    (["HTTPS://Example.TEST:443/doc", "https://example.test/doc"], "normalized URL collision"),
])
async def test_spec_validation_precedes_decisions_setup_even_in_filtered_case(tmp_path, monkeypatch, urls, error):
    from local_crawler.config import Settings

    harness = _load_eval_module()
    spec = tmp_path / "invalid.json"
    harness.write_json_atomic(spec, {"queries": [{
        "id": "invalid", "genre": "excluded", "candidates": [{"url": url} for url in urls],
    }]})

    def unexpected_settings():
        pytest.fail("Decisions settings read before validating the spec")

    monkeypatch.setattr(Settings, "from_env", unexpected_settings)
    with pytest.raises(ValueError, match=error) as err:
        await harness.run_evaluation(spec_path=spec, genre="filtered", decisions_api=True)
    assert "password" not in str(err.value)


async def test_scale_case_db_closed_and_observation_does_not_change_metrics(tmp_path, monkeypatch):
    harness = _load_eval_module()
    spec = harness.read_json(V2_SPEC_PATH)
    spec["queries"] = [q for q in spec["queries"] if q["id"] == "SCALE2-031"]
    path = tmp_path / "spec.json"
    harness.write_json_atomic(path, spec)
    closed = []

    class TrackedConnection(sqlite3.Connection):
        def close(self):
            closed.append(self)
            super().close()

    monkeypatch.setattr(harness, "sqlite3", SimpleNamespace(
        connect=lambda db_path: sqlite3.connect(db_path, factory=TrackedConnection),
    ))
    basic = await harness.run_evaluation(spec_path=path)
    kept = await harness.run_evaluation(spec_path=path, keep_case_dirs=tmp_path / "keep", emit_sections=True)
    assert basic["legacy_exact"] == kept["legacy_exact"]
    assert basic["normalized"] == kept["normalized"]
    assert basic["invariants"] == kept["invariants"]
    assert basic["cases"][0]["metrics"] == kept["cases"][0]["metrics"]
    assert "section_observations" not in basic["cases"][0]
    assert len(closed) == 2 * len(kept["cases"])
    for conn in closed:
        with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
            conn.execute("SELECT 1")
    for row in kept["cases"]:
        case_dir = Path(row["case_dir"])
        assert case_dir.parent == tmp_path / "keep"
        db_path = case_dir / "isolated.db"
        assert db_path.rename(db_path.with_suffix(".moved")).is_file()
        captures = harness.read_json(case_dir / "captures.json")["pages"]
        pages = {(page["url"], harness.sha256_text(page["markdown"])): page["markdown"] for page in captures}
        assert row["section_observations"]
        for section in row["section_observations"]:
            markdown = pages[section["url"], section["content_sha256"]]
            start, end = section["char_range"]
            assert section["text_sha256"] == harness.sha256_text(markdown[start:end])
            assert isinstance(section["heading_path"], list)
            assert section["level"]
            assert section["decision_probability"] is None


@pytest.mark.parametrize("retain", [False, True])
async def test_scale_case_exception_propagates_and_context_is_cleaned(tmp_path, monkeypatch, retain):
    from local_crawler.service import CrawlerService

    harness = _load_eval_module()
    query = harness.read_json(V2_SPEC_PATH)["queries"][0]
    failed = RuntimeError("synthetic research failure")
    visited = []

    async def failing_research(self, *_args, **_kwargs):
        visited.append(self.settings.db_path.parent)
        raise failed

    monkeypatch.setattr(CrawlerService, "research_web", failing_research)
    monkeypatch.setattr(harness.tempfile, "tempdir", str(tmp_path))
    with pytest.raises(RuntimeError) as exc:
        await harness.evaluate_case(query, "default", query["default_args"], keep_case_dirs=tmp_path if retain else None)
    assert exc.value is failed
    assert len(visited) == 1
    assert visited[0].exists() is retain
    if retain:
        assert (visited[0] / "captures.json").is_file()
    assert harness.CAPTURES.get() is harness.MOCK_PROVIDERS.get() is None


async def test_scale_eval_counts_archive_link_unavailable_per_case(monkeypatch):
    harness = _load_eval_module()
    spec = harness.read_json(V2_SPEC_PATH)
    target_genre = spec["queries"][0]["genre"]
    sample_warnings = [
        ["archive_link_unavailable", "archive_link_unavailable"],
        ["archive_link_unavailable"],
        [],
        None,
    ]
    idx = 0

    async def fake_eval(query, condition, *_args, **_kwargs):
        nonlocal idx
        warn = sample_warnings[idx] if idx < len(sample_warnings) else []
        idx += 1
        bucket = harness.empty_bucket()
        bucket["queries_evaluated"] = 1
        return {
            "id": query["id"],
            "genre": query["genre"],
            "stratum": query["stratum"],
            "condition": condition,
            "warnings": warn,
            "legacy_exact": dict(bucket),
            "normalized": dict(bucket),
        }

    monkeypatch.setattr(harness, "evaluate_case", fake_eval)
    report = await harness.run_evaluation(spec_path=V2_SPEC_PATH, genre=target_genre)
    assert report["archive_link_unavailable_cases"] == 2

