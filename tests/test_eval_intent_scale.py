"""Regression and schema integrity tests for universal-intent-scale-v1."""

from collections import Counter
from copy import deepcopy
from hashlib import sha256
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
    assert sha256(SPEC_PATH.read_bytes().replace(b"\r\n", b"\n")).hexdigest() == (
        "5536208985edc266e56fa7f35b5f4fb896e40931f5248c442ebef328ae2ffa1f"
    )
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
    state = report["execution"]
    assert state["complete"]
    assert state["expected"] == state["valid"] == 80
    assert state["planned"]["docs_total"] == 320
    assert state["planned_by_condition"]["host_hint"]["cases"] == 20
    assert report["by_mode"]["offline"] == report["without_issues"] == report["overall"]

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
    assert sha256(V2_SPEC_PATH.read_bytes().replace(b"\r\n", b"\n")).hexdigest() == (
        "a77fdfba6f06642f03d85ca0e3412f5b6c6351b9c156f450bf4267f46bea2579"
    )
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
                answers.append({"type": "choice", "name": q["name"], "choice": q["choices"][0]["value"], "confidence": 0.9})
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
    assert report["execution"]["complete"], report["execution"]["failures"]
    assert report["by_mode"]["model"] == report["without_issues"] == report["overall"]
    assert dapi["transport_attempts"] == dapi["total_calls"]
    assert dapi["questions"]["received"] > dapi["total_calls"]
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
    # URL matching is independent of source validity. Supply a real bound span
    # so this test cannot reward a URL-only row with invented evidence.
    captures = [{"url": right, "markdown": "A"}]
    sections = [{"url": right, "text": "A", "char_range": [0, 1],
                 "content_sha256": harness.sha256_text("A"), "archive_saved": False}]
    pages = [{"url": right, "status": "read", "archive_saved": False}]
    score = harness.score_case(candidates, "default", {}, captures, sections, [], pages, set(), url_identity=normalize_url)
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
    spec = {"queries": [q for q in spec["queries"] if q["id"] == "SCALE2-031"]}
    path = tmp_path / "spec.json"
    harness.write_json_atomic(path, spec)
    closed = []

    class TrackedConnection(sqlite3.Connection):
        def close(self):
            super().close()
            # SQLite checks thread affinity before reporting a closed handle.
            # Exercise the original close assertion on the owning worker.
            with pytest.raises(sqlite3.ProgrammingError, match="closed database"):
                self.execute("SELECT 1")
            closed.append(self)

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


def _one_doc(harness):
    url, text = "https://probe.example.test/a", "정확한 근거"
    section = {"url": url, "text": text, "char_range": [0, len(text)],
               "content_sha256": harness.sha256_text(text), "archive_saved": False}
    return dict(candidates=[{"url": url, "label": "relevant"}], condition="default", call_args={},
                captures=[{"url": url, "markdown": text}], sections=[section], excerpts=[],
                pages=[{"url": url, "status": "read", "archive_saved": False}], archived_urls=set())


@pytest.mark.parametrize("changes", [
    {"char_range": [0, 0], "text": ""}, {"char_range": [3, 4], "text": " "},
    {"char_range": [-1, 3]}, {"char_range": [1, 3]}, {"char_range": [False, 6]},
    {"char_range": [0, 6.0]}, {"char_range": "06"}, {"char_range": []}, {"char_range": None},
    {"char_range": [0, 7]}, {"section_char_range": [1, 6]}, {"section_char_range": [0, 7]},
    {"content_sha256": "x"}, {"text_sha256": "x"}, {"raw_sha256": "x"},
    {"text": "다른 근거"}, {"final_url": "https://probe.example.test/b"},
    {"navigation_only": True}, {"quote_eligible": False}, {"semantic_truth_verified": True},
    {"table_evidence": {"context": [{"char_range": [0, 1], "text": "정", "text_sha256": "x"}]}},
])
@pytest.mark.parametrize("excerpt", [False, True])
def test_invalid_evidence_never_earns_credit(changes, excerpt):
    from local_crawler.network import normalize_url

    harness = _load_eval_module()
    case = _one_doc(harness)
    if excerpt:
        case["excerpts"], case["sections"] = case["sections"], []
    score = harness.score_case(**case, url_identity=normalize_url)
    assert score["offset_sha_errors"] == 0
    assert score["relevant_in_sections"] == int(not excerpt)
    assert score["relevant_in_unverified_only"] == int(excerpt)
    (case["excerpts"] if excerpt else case["sections"])[0].update(changes)
    score = harness.score_case(**case, url_identity=normalize_url)
    assert score["offset_sha_errors"] == 1
    assert score["relevant_in_sections"] == score["relevant_in_unverified_only"] == 0
    assert score["relevant_read"] == 1


@pytest.mark.parametrize("fault", [
    "duplicate_sections", "duplicate_pages", "duplicate_captures", "two_versions", "missing_page",
    "missing_capture", "failed_page", "other_page_version", "other_raw", "other_date",
])
def test_document_version_read_and_duplicate_integrity(fault):
    from local_crawler.network import normalize_url

    harness = _load_eval_module()
    case = _one_doc(harness)
    if fault.startswith("duplicate_"):
        rows = case[fault.removeprefix("duplicate_")]
        rows.append(deepcopy(rows[0]))
    elif fault == "two_versions":
        case["captures"].append({**case["captures"][0], "markdown": "다른 판본"})
    elif fault == "missing_page":
        case["pages"].clear()
    elif fault == "missing_capture":
        case["captures"].clear()
    elif fault == "failed_page":
        case["pages"][0]["status"] = "failed"
    elif fault == "other_page_version":
        case["pages"][0]["content_sha256"] = harness.sha256_text("다른 판본")
    elif fault == "other_raw":
        case["captures"][0]["devdocs"] = {"raw_sha256": harness.sha256_text("다른 판본")}
        case["pages"][0]["raw_sha256"] = harness.sha256_text("실제 원문")
    else:
        case["captures"][0]["devdocs"] = {"retrieved_at": "2026-12-20T00:00:00Z"}
        case["pages"][0]["retrieved_at"] = "2026-12-21T00:00:00Z"
    score = harness.score_case(**case, url_identity=normalize_url)
    assert score["offset_sha_errors"] > 0
    assert not score["relevant_in_sections"]
    assert score["relevant_read"] == int(fault == "duplicate_sections")


def test_archive_orphans_overlap_and_conditional_hard_exclusions():
    from local_crawler.network import normalize_url

    harness = _load_eval_module()
    case = _one_doc(harness)

    def score(**updates):
        return harness.score_case(**(case | updates), url_identity=normalize_url)

    url = case["pages"][0]["url"]
    assert score(archived_urls={url})["archive_truthfulness_errors"] == 2
    assert score(archived_urls={url + "/orphan"})["archive_truthfulness_errors"] == 1
    overlap = score(excerpts=case["sections"])
    assert overlap["section_excerpt_overlap_errors"] == 1
    assert not overlap["relevant_in_sections"] and not overlap["relevant_in_unverified_only"]
    case["candidates"][0].update(hard_constraint=True, hard_constraint_default=False)
    assert score()["relevant_in_sections"] == 1
    for sections, excerpts in ((case["sections"], []), ([], case["sections"])):
        result = score(condition="host_hint", sections=sections, excerpts=excerpts)
        assert result["hard_constraint_leak_errors"] == 1
        assert result["relevant_in_sections"] == result["relevant_in_unverified_only"] == 0
    with pytest.raises(ValueError, match="label"):
        score(candidates=[{"url": url, "label": "unreviewed_typo"}])


def _subset(harness, path, *ids, with_hints=False):
    spec = harness.read_json(V2_SPEC_PATH)
    queries = [q for q in spec["queries"] if int(q["id"].split("-")[1]) in ids]
    if not with_hints:
        for q in queries:
            q.pop("host_hint_args", None)
    harness.write_json_atomic(path, {"queries": queries})
    return path


async def test_idna_fixture_routing_and_no_denominator_keeps_ambiguous_labels(tmp_path):
    harness = _load_eval_module()
    path = _subset(harness, tmp_path / "spec.json", 85, 86, 180, 190, with_hints=True)
    report = await harness.run_evaluation(spec_path=path)
    state = report["execution"]
    assert state["complete"], state["failures"]
    assert state["selected_queries"] == 4
    assert state["expected"] == state["attempted"] == state["valid"] == 6
    assert state["planned"]["docs_total"] == 24
    assert state["planned_by_condition"]["host_hint"]["docs_total"] == 8
    assert state["no_relevant_labels"] == [["SCALE2-180", "default"], ["SCALE2-180", "host_hint"]]
    assert all(not case["failed_urls"] for case in report["cases"])
    for case in report["cases"]:
        if case["id"] == "SCALE2-180":
            assert case["no_relevant_labels"] and case["metrics"]["ambiguous_total"] == 3
            assert case["metrics"]["relevant_total"] == 0
        if case["id"] == "SCALE2-190":
            doc = case["documents"][2]
            assert doc["normalized"]["read"] and not doc["legacy_exact"]["read"]
            assert doc["normalized_url"].startswith("https://xn--")
            assert doc["content_sha256"] and doc["raw_sha256"] and not doc["problems"]


def test_preflight_rejects_duplicate_ids_invalid_options_and_unselected_rows(tmp_path, monkeypatch):
    from local_crawler.config import Settings

    harness = _load_eval_module()
    monkeypatch.setattr(Settings, "from_env", lambda: pytest.fail("settings must not be used"))
    path = _subset(harness, tmp_path / "spec.json", 1)
    query = harness.read_json(path)["queries"][0]
    bad_label = deepcopy(query)
    bad_label["candidates"][0]["label"] = "unknown"
    for n, queries in enumerate(([query, query], [bad_label], [query | {"other_args": {}}],
                                 [query | {"default_args": {"max_pages": True}}])):
        harness.write_json_atomic(path, {"queries": queries})
        out = tmp_path / f"report-{n}.json"
        code = harness.main(["--spec", str(path), "--genre", "unknown", "--decisions-api", "--out", str(out)])
        assert code != 0
        assert not harness.read_json(out)["execution"]["complete"]


@pytest.mark.parametrize("issue", ["empty_filter", "missing_metadata_row", "exception", "bad_condition", "duplicate",
                                   "bad_denominator", "no_result", "interrupted"])
def test_cli_rejects_incomplete_runs_and_persists_partial_report(tmp_path, monkeypatch, issue):
    harness = _load_eval_module()
    path = _subset(harness, tmp_path / "spec.json", 1, 2, 3)
    if issue == "missing_metadata_row":
        harness.write_json_atomic(path, harness.read_json(path) | {"query_count": 4})
    out = tmp_path / "report.json"
    original = harness.evaluate_case

    async def evaluate(query, *args, **kwargs):
        if query["id"] != "SCALE2-002":
            return await original(query, *args, **kwargs)
        if issue == "interrupted":
            raise KeyboardInterrupt
        if issue == "exception":
            raise RuntimeError("message-must-not-be-serialized")
        if issue == "no_result":
            return None
        result = await original(query, *args, **kwargs)
        if issue == "bad_condition":
            result["condition"] = "host_hint"
        if issue == "duplicate":
            result["id"] = "SCALE2-001"
        if issue == "bad_denominator":
            result["normalized"]["relevant_total"] += 1
        return result

    monkeypatch.setattr(harness, "evaluate_case", evaluate)
    args = ["--spec", str(path), "--out", str(out), "--quiet"]
    if issue == "empty_filter":
        args.extend(["--genre", "unknown"])
    code = harness.main(args)
    assert code == (130 if issue == "interrupted" else 1)
    assert "message-must-not-be-serialized" not in out.read_text(encoding="utf-8")
    report = harness.read_json(out)
    state = report["execution"]
    assert not state["complete"] and not any(report["invariants"].values())
    assert state["rates"]["section_recall"] is None
    if issue == "duplicate":
        assert state["duplicate_results"] == [["SCALE2-001", "default"]]
    if issue == "interrupted":
        assert state["attempted"] == 2
        assert state["not_started"] == [["SCALE2-003", "default"]]
    if issue == "empty_filter":
        assert state["expected"] == 0 and "empty_selection" in state["errors"]
    elif issue == "missing_metadata_row":
        assert state["attempted"] == 0 and "mismatched_query_count" in state["errors"]
    else:
        assert state["expected"] == 3 and state["planned"]["docs_total"] == 12
        assert state["valid"] == len(report["cases"]) == (1 if issue == "interrupted" else 2)
        assert state["failures"][0]["id"] == "SCALE2-002"
        assert ["SCALE2-002", "default"] in state["missing"]


def _transport(kind, events):
    import httpx

    def mock(request):
        questions = json.loads(request.content)["questions"]
        events.append([q["name"] for q in questions])
        if kind == "timeout":
            raise httpx.ReadTimeout("mock timeout")
        if kind == "cooldown":
            return httpx.Response(429)
        answers = []
        for q in questions:
            name = q["name"]
            answer = {"type": q["type"], "name": name}
            if q["type"] == "score":
                answer.update(score=2.6, confidence=0.9)
            elif q["type"] == "choice":
                answer.update(choice=q["choices"][0]["value"], confidence=0.9)
            else:
                answer["probability"] = 0 if kind == "no_passages" else 0.9
            if name == "doc_choice_0":
                if kind == "missing":
                    continue
                if kind == "invalid":
                    answer["choice"] = "unreviewed_typo"
                if kind == "duplicate":
                    answers.append(answer)
                if kind == "refusal":
                    answer = {"type": "refusal", "name": name}
            answers.append(answer)
        usage = {} if kind == "missing_usage" and len(events) == 2 else {"input_tokens": 1000}
        return httpx.Response(200, json={"answers": answers, "usage": usage})

    return mock


@pytest.mark.parametrize("kind", ["no_passages", "missing", "invalid", "duplicate", "refusal", "timeout",
                                  "cooldown", "missing_usage", "missing_trace"])
async def test_model_outcomes_are_separate_from_document_presence(tmp_path, monkeypatch, kind):
    from local_crawler.config import Settings

    harness = _load_eval_module()
    monkeypatch.setattr(Settings, "from_env", lambda: pytest.fail("mock must never read credentials"))
    path = _subset(harness, tmp_path / "spec.json", 1)
    if kind == "missing_trace":
        original = harness.evaluate_case

        async def no_trace(*args, **kwargs):
            result = await original(*args, **kwargs)
            result.pop("decision_api")
            return result

        monkeypatch.setattr(harness, "evaluate_case", no_trace)
    events = []
    report = await harness.run_evaluation(
        spec_path=path, decisions_api=True, decision_transport=_transport(kind, events),
    )
    execution, api = report["execution"], report["decision_api"]
    case, = report["cases"]
    assert api["transport_attempts"] == len(events)
    assert not any(report["invariants"].values())
    assert execution["complete"] is (kind == "no_passages")
    if kind == "no_passages":
        assert case["mode"] == "model" and len(events) == 3
        assert case["section_urls"] == []
        assert report["overall"]["relevant_in_sections"] == 0
        assert report["overall"]["relevant_read"] == 2
        assert api["questions"] == {"received": sum(map(len, events))}
        assert not any("stance" in n for stage in events for n in stage)
        assert api["by_question"]["doc_stance"] == api["by_question"]["req_dir"] == {}
        assert not api["problems"]
    elif kind in {"missing", "invalid", "duplicate"}:
        assert api["questions"][kind] == 1
        assert api["problems"]["incomplete_answers"] == 1
        assert api["stage_outcomes"]["stage2_documents"] == {"incomplete": 1}
        assert api["total_calls"] == len(events) and not api["failed_dispatches"]
        assert execution["planned"]["relevant_total"] == report["overall"]["relevant_read"] == 2
        assert report["without_issues"]["relevant_total"] == 0
        if kind == "duplicate":
            # The product discards both duplicate choices and records a fallback.
            # The evaluator independently counts the malformed answer above.
            assert case["mode"] == "fallback" and api["fallbacks"] == 1
            assert api["fallback_reason_counts"] == {"duplicate_answer": 1}
            assert api["problems"]["fallback"] == 1
            assert report["by_mode"]["fallback"]["relevant_total"] == 2
            affected, = (doc for doc in case["documents"] if "doc_choice_0" in doc["model_questions"])
            assert affected["model_questions"]["doc_choice_0"] == "duplicate"
            assert "decision" not in affected
        else:
            assert case["mode"] == "api_error" and not api["fallbacks"]
    elif kind == "refusal":
        assert api["refusals"] == api["refused_cases"] == 1
        assert case["mode"] == "refused" and not api["fallbacks"]
    elif kind == "missing_trace":
        assert api["problems"]["missing_trace"] == 1
        assert api["total_calls"] == len(events)
    elif kind == "missing_usage":
        assert api["problems"]["cost_unknown"] == 1
    else:
        assert case["mode"] == "fallback" and api["fallbacks"] == 1
        assert api["failed_dispatches"] == len(events) and not api["total_calls"]
        assert report["by_mode"]["fallback"]["relevant_total"] == 2
        assert report["without_issues"]["relevant_total"] == 0
        assert api["fallback_events_observed"] == 3
        if kind == "timeout":
            assert len(events) == 3 and not api["skipped_stages"]
            assert api["fallback_reasons_returned"] == 1
            assert api["fallback_reason_counts"] == {"timeout": 1}
        else:
            assert len(events) == 1 and api["skipped_stages"] == 2
            assert api["fallback_reasons_returned"] == 2
            assert api["fallback_reason_counts"] == {"http_429": 1, "cooling_down": 1}


@pytest.mark.parametrize("count", [1, 3])
def test_cost_stop_cli_fails_even_on_last_case_and_writes_report(tmp_path, monkeypatch, count):
    harness = _load_eval_module()
    path = _subset(harness, tmp_path / "spec.json", *range(1, count + 1))
    out = tmp_path / "cost.json"
    events = []
    original = harness.run_evaluation

    async def with_mock(**kwargs):
        return await original(**kwargs, decision_transport=_transport("ok", events))

    monkeypatch.setattr(harness, "run_evaluation", with_mock)
    code = harness.main(["--spec", str(path), "--decisions-api", "--max-cost-usd", "0.000001",
                         "--concurrency", "1", "--out", str(out), "--quiet"])
    assert code == 1
    report = harness.read_json(out)
    state, api = report["execution"], report["decision_api"]
    assert not state["complete"] and "cost_limit" in state["errors"]
    assert state["expected"] == count and state["planned"]["relevant_total"] == 2 * count
    assert state["attempted"] == state["received"] == state["valid"] == len(report["cases"]) == 1
    assert len(state["missing"]) == count - 1
    assert api["cost_circuit_breaker_tripped"]
    assert api["estimated_cost_usd"] > api["max_cost_usd"]
    assert api["total_calls"] == len(events) == 3
    assert not any(report["invariants"].values())


async def test_omitted_stage_differs_from_unrequested_stage_and_missing_projection(tmp_path, monkeypatch):
    from local_crawler.decision_rerank import DecisionReranker

    harness = _load_eval_module()
    path = _subset(harness, tmp_path / "spec.json", 1)
    original = DecisionReranker.evaluate_documents

    async def skip(*args, **kwargs):
        return {}

    async def discard(*args, **kwargs):
        await original(*args, **kwargs)
        return {}

    for impl, problem in ((skip, "decision_not_reached"), (discard, "missing_document_decision")):
        monkeypatch.setattr(DecisionReranker, "evaluate_documents", impl)
        report = await harness.run_evaluation(spec_path=path, decisions_api=True,
                                              decision_transport=_transport("ok", []))
        assert not report["execution"]["complete"]
        assert report["decision_api"]["problems"][problem] == 1
        assert not report["decision_api"]["fallbacks"]
        state = "not_reached" if impl is skip else "received"
        assert report["decision_api"]["stage_outcomes"]["stage2_documents"] == {state: 1}


async def test_unknown_usage_stops_new_requests_without_relabeling_completed_calls(tmp_path):
    harness = _load_eval_module()
    path = _subset(harness, tmp_path / "spec.json", 1, 2, 3)
    report = await harness.run_evaluation(spec_path=path, decisions_api=True, concurrency=1,
                                          decision_transport=_transport("missing_usage", []))
    api = report["decision_api"]
    state = report["execution"]
    assert not state["complete"] and "unknown_cost" in state["errors"]
    assert len(state["not_started"]) == 2 and state["attempted"] == 1
    assert api["total_calls"] == 3 and api["total_input_tokens"] == 2000
    assert api["estimated_cost_incomplete"] and not api["cost_circuit_breaker_tripped"]


async def test_real_response_binding_detects_mutations_and_keeps_read_distinct(tmp_path, monkeypatch):
    harness = _load_eval_module()
    path = _subset(harness, tmp_path / "spec.json", 1)
    original = harness.score_response
    seen = []

    def observe(*args, **kwargs):
        seen.append(args)
        return original(*args, **kwargs)

    monkeypatch.setattr(harness, "score_response", observe)
    report = await harness.run_evaluation(spec_path=path)
    assert report["execution"]["complete"]
    query, condition, args, raw, captures, fetcher, saved = seen[0]

    def rescore(result, versions=saved):
        return original(query, condition, args, result, captures, fetcher, versions)

    assert rescore(raw)["normalized"] == report["overall"]
    first = raw["sections"][0]["url"]
    other = deepcopy(raw)
    other["sections"][0]["heading_path"] = ["다른 문서"]
    assert rescore(other)["normalized"]["relevant_in_sections"] == 1
    other = deepcopy(raw)
    other["sections"].append(other["sections"][0])
    observed = rescore(other)
    assert observed["normalized"]["relevant_in_sections"] == 1
    assert observed["normalized"]["relevant_read"] == 2
    assert {"document_integrity", "delivery_counts", "handoff_counts"} <= set(observed["problems"])
    assert rescore(raw, saved | {first: ("wrong", "version")})["normalized"]["archive_truthfulness_errors"] == 1
    other = deepcopy(raw)
    other["sections"][0]["read_archive_hint"]["offset"] = 1
    assert rescore(other)["normalized"]["archive_truthfulness_errors"] == 1
    other = deepcopy(raw)
    other["intent_diagnostics"]["query_plan"]["exclude_terms"] = ["다른 조건"]
    assert "wrong_query_or_condition" in rescore(other)["problems"]
    other = deepcopy(raw)
    other["intent_diagnostics"]["caller_handoff"]["semantic_truth_verified"] = True
    assert "verification_claim" in rescore(other)["problems"]
    other = deepcopy(raw)
    other["failed_urls"].append({"url": first, "status": "read_failed"})
    assert "read_or_discovery_failure" in rescore(other)["problems"]
    other = deepcopy(raw)
    other["limits"]["limits_reached"].append("total_timeout")
    assert "timeout_or_truncation" in rescore(other)["problems"]

