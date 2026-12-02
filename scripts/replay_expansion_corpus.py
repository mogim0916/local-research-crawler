"""Hash-anchored, offline replay into an exclusive new directory.

Inputs are explicit PATH SHA256 pairs; repeat --manifest to include the frozen
baseline. This never reads a live checkpoint or modifies historical artifacts.
The resulting reviewed view remains provisional, not a claim of 7,000 works.
"""
from __future__ import annotations

import argparse
import asyncio
from collections import Counter
from contextlib import contextmanager
from datetime import datetime, timezone
import hashlib
import importlib.util
import importlib.metadata
import json
import os
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
from unittest.mock import patch
from urllib.parse import urlsplit

from lxml import etree, html as lxml_html

from local_crawler.config import Settings
from local_crawler.archive import Archive
from local_crawler.corpus_review_overlay import (
    apply_review_decisions, attach_reviewed_extraction_findings,
)
from local_crawler.network import FetchResult, normalize_url
from local_crawler.service import CrawlerService
from local_crawler.review_registry import annotate_reviewed_page
from local_crawler.source_federal_register import select_federal_register
from local_crawler.source_public_text import extract_official_plain_text
from local_crawler.work_families import summarize_work_families

ROOT = Path(__file__).resolve().parents[1]
SHA = re.compile(r"[0-9a-f]{64}")
EVIDENCE_REPORT_BASENAME = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]*\.json")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def checked_bytes(path, expected):
    if not isinstance(expected, str) or not SHA.fullmatch(expected):
        raise ValueError(f"Missing or invalid SHA256: {path}")
    data = Path(path).read_bytes()
    if digest(data) != expected:
        raise ValueError(f"SHA256 mismatch: {path}")
    return data


def resolve_artifact(value):
    path = Path(value)
    return path.resolve() if path.is_absolute() else (ROOT / path).resolve()


def write_json(path, value):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def load_inputs(specs):
    rows, anchors, seen = [], [], set()
    for path_value, expected in specs:
        path = Path(path_value).resolve()
        data = checked_bytes(path, expected)
        if path.suffix == ".jsonl":
            records = [json.loads(line) for line in data.decode("utf-8-sig").splitlines() if line.strip()]
        else:
            payload = json.loads(data)
            records = payload["samples"] if isinstance(payload, dict) else payload
        for source in records:
            row = dict(source)
            capture_id = row.get("id")
            if not isinstance(capture_id, str) or not capture_id or capture_id in seen:
                raise ValueError(f"Invalid or duplicate capture ID: {capture_id!r}")
            seen.add(capture_id)
            row["input_manifest_sha256"] = expected
            rows.append(row)
        anchors.append({"path": str(path), "sha256": expected, "rows": len(records)})
    return rows, anchors


def prepare_baseline(inventory_spec, original_spec, output):
    """Freeze an exact ID/raw-hash join, retaining baseline ID namespaces."""
    inventory, inventory_anchors = load_inputs([inventory_spec])
    originals, original_anchors = load_inputs([original_spec])
    by_id = {row["id"]: row for row in originals}
    joined, unverified = [], []
    for baseline in inventory:
        source_id = baseline["id"].removeprefix("baseline:")
        if source_id not in by_id:
            raise ValueError(f"Baseline source capture ID absent: {source_id}")
        source = by_id[source_id]
        if baseline.get("raw_sha256") != source.get("raw_sha256"):
            raise ValueError(f"Baseline source raw SHA mismatch: {source_id}")
        verified = bool(baseline.get("raw_sha256"))
        if not verified:
            unverified.append(baseline["id"])
        row = source | baseline
        row.update(id=baseline["id"], baseline=True, source_capture_id=source_id,
                   baseline_join={"method": "exact_capture_id_and_raw_sha256" if verified else "id_only_no_raw_not_replayable",
                                  "inventory_manifest_sha256": inventory_spec[1],
                                  "original_manifest_sha256": original_spec[1],
                                  "original_capture_id": source_id, "baseline_capture_id": baseline["id"]},
                   baseline_original_record=source, baseline_inventory_record=baseline)
        page_path = baseline.get("page_path") or source.get("output_path")
        expected = source.get("output_sha256")
        actual = digest(resolve_artifact(page_path).read_bytes()) if page_path and resolve_artifact(page_path).is_file() else None
        row.update(page_path=page_path, page_sha256=actual,
                   baseline_page_snapshot={"current_frozen_sha256": actual,
                                           "original_recorded_output_sha256": expected,
                                           "historical_hash_status": "verified" if expected and expected == actual else
                                           "missing_or_changed" if expected else "historical_hash_not_recorded"})
        joined.append(row)
    output.parent.mkdir(parents=True, exist_ok=True)
    with output.open("x", encoding="utf-8", newline="\n") as stream:
        for row in joined:
            stream.write(json.dumps(row, ensure_ascii=False) + "\n")
    meta = {"input_anchors": inventory_anchors + original_anchors,
            "rows": len(joined), "raw_hash_join_verified": len(joined) - len(unverified),
            "id_only_missing_raw_capture_ids": unverified,
            "output_path": str(output.resolve()), "output_sha256": digest(output.read_bytes())}
    provenance = output.parent / (output.stem + "-inputs")
    provenance.mkdir(exist_ok=False)
    preserved = []
    for anchor in meta["input_anchors"]:
        target = provenance / anchor["sha256"]
        with target.open("xb") as stream:
            stream.write(checked_bytes(anchor["path"], anchor["sha256"]))
        preserved.append(anchor | {"preserved_path": str(target.resolve())})
    meta["preserved_input_anchors"] = preserved
    write_json(output.with_suffix(".meta.json"), meta)
    return meta


def code_inventory():
    paths = sorted((ROOT / "src/local_crawler").rglob("*.py"))
    paths += sorted((ROOT / "src/local_crawler").rglob("*.json"))
    paths += [Path(__file__).resolve(), ROOT / "scripts/collect_expansion_corpus.py"]
    return {str(path.relative_to(ROOT).as_posix()): digest(path.read_bytes()) for path in paths}


def preserve_provenance(output, code, evidence, anchors):
    """Retain exact parser/evidence/input bytes, not just their old filenames."""
    saved = []
    provenance = output / "provenance"
    provenance.mkdir()
    for source, expected in [(ROOT / name, value) for name, value in code.items()] + [
            (Path(name), value) for name, value in evidence.items()] + [
            (Path(anchor["path"]), anchor["sha256"]) for anchor in anchors]:
        target = provenance / expected
        if not target.exists():
            with target.open("xb") as stream:
                stream.write(checked_bytes(source, expected))
        saved.append({"source": str(source), "sha256": expected, "preserved_path": str(target)})
    return saved


def _parent_approval(args, anchor):
    path, expected = args.inherit_run_inputs
    parent = json.loads(checked_bytes(resolve_artifact(path), expected))
    if not parent.get("code") or digest(json.dumps(parent["code"], sort_keys=True).encode()) != parent["code_revision_sha256"]:
        raise ValueError("Inherited code inventory fingerprint is invalid")
    # These code/evidence bytes may no longer exist at their mutable original
    # paths. Verify the immutable content-addressed copies actually inherited.
    for entry in parent["preserved_provenance"]:
        checked_bytes(resolve_artifact(entry["preserved_path"]), entry["sha256"])
    covered = {(resolve_artifact(entry["source"]), entry["sha256"])
               for entry in parent["preserved_provenance"] if entry.get("source")}
    for name, code_hash in parent["code"].items():
        if (resolve_artifact(name), code_hash) not in covered:
            raise ValueError(f"Inherited code bytes are not preserved: {name}")
    completion_path, completion_sha = args.inherit_completion
    completion = json.loads(checked_bytes(resolve_artifact(completion_path), completion_sha))
    if (completion.get("manifest_sha256") != anchor["sha256"]
            or completion.get("run_inputs_sha256") != expected):
        raise ValueError("Parent completion does not bind base manifest and run-inputs")
    return parent, completion, {str(resolve_artifact(path)): expected,
                                str(resolve_artifact(completion_path)): completion_sha}


def partial_plan(args, sources, anchors):
    reuse = getattr(args, "reuse_manifest", None)
    if not reuse:
        if (getattr(args, "replay_selection", None) or getattr(args, "inherit_run_inputs", None)
                or getattr(args, "inherit_completion", None)):
            raise ValueError("Partial selection/provenance requires --reuse-manifest")
        return None, None, {}
    if (len(anchors) != 1 or not getattr(args, "replay_selection", None)
            or not getattr(args, "inherit_run_inputs", None) or not getattr(args, "inherit_completion", None)):
        raise ValueError("Partial replay requires base, selection, inherited run-inputs and completion attestation")
    if getattr(args, "limit", 0):
        raise ValueError("Partial replay must rebuild the complete base view; --limit is forbidden")
    selection_path, selection_sha = args.replay_selection
    selection = json.loads(checked_bytes(resolve_artifact(selection_path), selection_sha))
    if (selection.get("schema_version") != "expansion-partial-replay-selection-1"
            or selection.get("base_manifest_sha256") != anchors[0]["sha256"]):
        raise ValueError("Partial selection does not anchor the exact base manifest")
    by_id, selected = {r["id"]: r for r in sources}, set()
    for entry in selection["captures"]:
        capture_id = entry["capture_id"]
        if (capture_id not in by_id or capture_id in selected or not entry.get("reason")
                or not SHA.fullmatch(str(entry.get("raw_sha256", "")))
                or by_id[capture_id].get("raw_sha256") != entry["raw_sha256"]):
            raise ValueError(f"Invalid partial replay selection: {capture_id}")
        selected.add(capture_id)
    parent, _, parent_hashes = _parent_approval(args, anchors[0])
    _, selection_hashes = evidence_inventory([args.replay_selection])
    return selected, parent, selection_hashes | parent_hashes


def _exact_parent_roots(root_specs, current_specs, parent_evidence, role):
    expected = [(str(resolve_artifact(path)), sha) for path, sha in root_specs]
    current = [(str(resolve_artifact(path)), sha) for path, sha in current_specs]
    if (not expected or current[:len(expected)] != expected or len(set(current)) != len(current)
            or any(parent_evidence.get(path) != sha for path, sha in expected)):
        raise ValueError(f"Append must retain the exact ordered parent {role} evidence roots")
    return len(expected)


def append_plan(args, parent_rows, anchor, work_specs):
    if (not getattr(args, "reuse_manifest", None) or not getattr(args, "inherit_run_inputs", None)
            or not getattr(args, "inherit_completion", None) or not getattr(args, "append_parent_request", None)
            or getattr(args, "replay_selection", None) or args.limit):
        raise ValueError("Append requires the approved parent and its request, with no selection or limit")
    parent, completion, hashes = _parent_approval(args, anchor)
    request_path, request_sha = args.append_parent_request
    request_path = resolve_artifact(request_path)
    request = json.loads(checked_bytes(request_path, request_sha))
    hashes[str(request_path)] = request_sha
    prior_reviews = list(request["review"])
    if prior_parent_review := request.get("append_parent_review"):
        prior_reviews.append(prior_parent_review)
    review_count = _exact_parent_roots(prior_reviews, args.review, parent["evidence"], "review")
    work_count = _exact_parent_roots(request["work_evidence"], work_specs, parent["evidence"], "work")
    summary_path = Path(anchor["path"]).with_name("summary.json")
    summary_sha = completion.get("summary_sha256")
    summary = json.loads(checked_bytes(summary_path, summary_sha))
    hashes[str(summary_path)] = summary_sha
    if (summary.get("manifest_sha256") != anchor["sha256"]
            or summary.get("run_inputs_sha256") != args.inherit_run_inputs[1]
            or completion.get("code_revision_sha256") != parent["code_revision_sha256"]
            or summary.get("rows") != len(parent_rows)):
        raise ValueError("Parent summary does not attest the exact parent cohort")

    proposal_path, proposal_sha = args.append_cohort
    proposal_path = resolve_artifact(proposal_path)
    proposal = json.loads(checked_bytes(proposal_path, proposal_sha))
    hashes[str(proposal_path)] = proposal_sha
    if (proposal.get("schema_version") != "expansion-incremental-cohort-proposal-1"
            or proposal.get("parent_manifest_sha256") != anchor["sha256"]
            or resolve_artifact(proposal["parent_manifest_path"]) != Path(anchor["path"])
            or proposal.get("parent_ids") != len(parent_rows)):
        raise ValueError("Append cohort is not anchored to the approved parent")
    snapshots = {}
    for key in ("full_current_universe", "all_new_ids_including_failures"):
        reference = proposal["files"][key]
        path = resolve_artifact(reference["path"])
        snapshots[key], _ = load_inputs([(path, reference["sha256"])])
        if len(snapshots[key]) != reference["rows"]:
            raise ValueError(f"Append {key} does not reproduce the declared row count")
        hashes[str(path)] = reference["sha256"]
    universe = {row["id"]: row for row in snapshots["full_current_universe"]}
    delta = snapshots["all_new_ids_including_failures"]
    parent_ids = {row["id"] for row in parent_rows}
    delta_ids = {row["id"] for row in delta}
    if (not delta or parent_ids & delta_ids or universe.keys() != parent_ids | delta_ids
            or proposal.get("current_ids") != len(universe)):
        raise ValueError("Append delta has missing, unexpected or overlapping capture IDs")
    if any(row != universe[row["id"]] | {"input_manifest_sha256": row["input_manifest_sha256"]} for row in delta):
        raise ValueError("Append delta row does not reproduce the frozen universe record")
    if any(row.get("raw_sha256") != universe[row["id"]].get("raw_sha256") for row in parent_rows):
        raise ValueError("Append universe changed an approved parent capture's raw identity")
    return delta, parent, summary, (review_count, work_count), hashes, proposal


_COLLECTOR_BINDINGS = (
    "parser_revision_sha256", "configuration_sha256", "collection_revision_sha256",
    "loaded_code_sha256", "eligibility_policy_sha256",
)
_GRAPH_FUNCTION = "local_crawler.work_families.summarize_work_families"
_SCOPE_SELECTORS = ("scopes", "allowed_body_url_patterns", "body_url_prefixes",
                    "body_url_path_regex", "body_url_suffixes")


def append_execution_runs(args, proposal, sources, parent, parent_anchor, *, replay_code=None):
    if not getattr(args, "append_attestation", None):
        raise ValueError("Append requires a hash-anchored collector execution attestation")
    attest_path, attest_sha = args.append_attestation
    attest_path = resolve_artifact(attest_path)
    attestation = json.loads(checked_bytes(attest_path, attest_sha))
    anchors = {str(attest_path): attest_sha}
    runs = attestation.get("runs", {})
    required_run_ids = {row.get("run_id") for row in sources}
    if (attestation.get("schema_version") != "expansion-append-execution-attestation-1"
            or attestation.get("cohort_proposal_sha256") != args.append_cohort[1]
            or attestation.get("parent_manifest_sha256") != parent_anchor["sha256"]
            or required_run_ids != runs.keys()):
        raise ValueError("Collector attestation does not cover the exact append cohort and all its runs")

    metadata_root = resolve_artifact(proposal["run_metadata_root"])
    code_root = resolve_artifact(proposal["immutable_code_root"])
    parent_package = {name: sha for name, sha in parent["code"].items() if name.startswith("src/local_crawler/")}
    replay_package = {name: sha for name, sha in (replay_code or {}).items() if name.startswith("src/local_crawler/")}
    verified = {}
    for run_id, reference in runs.items():
        if not isinstance(run_id, str) or not re.fullmatch(r"\d{8}T\d{6}Z", run_id):
            raise ValueError(f"Invalid collector run ID: {run_id!r}")
        metadata = reference["run_metadata"]
        run_path = resolve_artifact(metadata["path"])
        if run_path != metadata_root / f"{run_id}.json":
            raise ValueError(f"Collector run metadata path is not the frozen run's path: {run_id}")
        run = json.loads(checked_bytes(run_path, metadata["sha256"]))
        anchors[str(run_path)] = metadata["sha256"]
        source_hashes = run["source_hashes"]
        loaded = run["loaded_function_hashes"]
        for field, expected in (("parser_revision_sha256", source_hashes), ("loaded_code_sha256", loaded),
                                ("configuration_sha256", run["configuration"])):
            if not expected or digest(json.dumps(expected, sort_keys=True).encode()) != run.get(field):
                raise ValueError(f"Invalid collector {field} inventory for {run_id}")
        for name, sha in source_hashes.items():
            if (not name.startswith("src/local_crawler/") or Path(name).suffix not in {".py", ".json"}
                    or ".." in Path(name).parts):
                raise ValueError(f"Invalid collector source snapshot member: {name}")
        snapshot = code_root / run_id
        for name, sha in sorted((source_hashes | {"scripts/collect_expansion_corpus.py": run["collection_revision_sha256"]}).items()):
            artifact = (snapshot / name).resolve()
            if not artifact.is_relative_to(snapshot):
                raise ValueError(f"Collector code path escaped its immutable run snapshot: {name}")
            checked_bytes(artifact, sha)
            anchors[str(artifact)] = sha

        proof_sha, uses_current_package = None, False
        if proof_ref := reference.get("reuse_proof"):
            proof_path = resolve_artifact(proof_ref["path"])
            proof_sha = proof_ref["sha256"]
            proof = json.loads(checked_bytes(proof_path, proof_sha))
            anchors[str(proof_path)] = proof_sha
            expected_functions = {name: sha for name, sha in loaded.items() if name != _GRAPH_FUNCTION}
            proof_version = proof.get("schema_version")
            uses_current_package = proof_version == "expansion-collector-execution-proof-2"
            if uses_current_package:
                collector_sha = run["collection_revision_sha256"]
                settings = Settings()
                compatible = (
                    bool(replay_package) and source_hashes == replay_package
                    and proof.get("replay_package_sha256") == run["parser_revision_sha256"]
                    and proof.get("collector_source_sha256") == collector_sha
                    and replay_code.get("scripts/collect_expansion_corpus.py") == collector_sha
                    and run["configuration"].get("profile") == settings.profile
                    and run["configuration"].get("max_input_bytes") == settings.max_download_bytes
                )
            else:
                compatible = proof_version == "expansion-collector-execution-proof-1" and source_hashes == parent_package
            if (not compatible
                    or proof.get("run_id") != run_id or proof.get("run_metadata_sha256") != metadata["sha256"]
                    or proof.get("reference_manifest_sha256") != parent_anchor["sha256"]
                    or proof.get("cold_start_no_operative_drift") is not True or not proof.get("reason")
                    or "local_crawler.service.CrawlerService._scrape" not in expected_functions
                    or proof.get("verified_operative_function_hashes") != expected_functions):
                raise ValueError(f"Collector output reuse is not proved for {run_id}")
        verified[run_id] = (run, metadata["sha256"], proof_sha, uses_current_package)

    for row in sources:
        run = verified[row["run_id"]][0]
        for key in _COLLECTOR_BINDINGS:
            observed = row.get(key)
            if (row.get("status") != "duplicate_pre_fetch" or observed is not None) and observed != run.get(key):
                raise ValueError(f"Delta capture {row['id']} does not bind to collector {key}")
    return verified, anchors


def forced_append_replays(args, sources, anchors):
    spec = getattr(args, "append_replay_selection", None)
    if not spec:
        return {}, {}
    path, sha = spec
    path = resolve_artifact(path)
    document = json.loads(checked_bytes(path, sha))
    if (document.get("schema_version") != "expansion-append-replay-selection-1"
            or document.get("parent_manifest_sha256") != anchors[0]["sha256"]
            or document.get("delta_manifest_sha256") != anchors[1]["sha256"]
            or document.get("cohort_proposal_sha256") != args.append_cohort[1]
            or not isinstance(document.get("captures"), list)):
        raise ValueError("Append replay selection does not bind the exact parent, cohort and delta")
    by_id = {row["id"]: row for row in sources}
    selected = {}
    for entry in document["captures"]:
        if not isinstance(entry, dict):
            raise ValueError("Invalid forced delta replay selection entry")
        capture_id = entry.get("capture_id")
        row = by_id.get(capture_id) if isinstance(capture_id, str) else None
        raw_hash, reason = entry.get("raw_sha256"), entry.get("reason")
        if (row is None or capture_id in selected or not isinstance(reason, str) or not reason.strip()
                or not isinstance(raw_hash, str) or not SHA.fullmatch(raw_hash)
                or row.get("raw_sha256") != raw_hash or not row.get("raw_path") or row.get("status_code") != 200):
            raise ValueError(f"Invalid forced delta replay selection: {capture_id!r}")
        selected[capture_id] = reason
    return selected, {str(path): sha}


def verify_delta_artifacts(source, *, check_replay_content=False):
    """Verify collector artifact bytes and their joined capture before any reuse."""
    result = {}
    artifacts = {}
    for key in ("raw", "page", "text"):
        path, sha = source.get(key + "_path"), source.get(key + "_sha256")
        if not path and not sha:
            result[key] = {"status": "not_recorded"}
            continue
        if not path or not sha:
            raise ValueError(f"Incomplete delta {key} artifact identity: {source['id']}")
        artifacts[key] = checked_bytes(resolve_artifact(path), sha)
        result[key] = {"status": "verified", "path": path, "recorded_sha256": sha, "current_sha256": sha}
    if "raw" in artifacts:
        raw_stamp = acquisition_epoch(source.get("fetched_at"))
        if source.get("fetched_bytes") != len(artifacts["raw"]):
            raise ValueError(f"Delta raw byte count changed: {source['id']}")
    if source["status"] != "success":
        if "page" in artifacts or "text" in artifacts:
            raise ValueError(f"Non-successful delta unexpectedly has an extraction: {source['id']}")
        return None, result
    if artifacts.keys() != {"raw", "page", "text"} or source.get("status_code") != 200:
        raise ValueError(f"Successful delta capture lacks the exact raw, page and text evidence: {source['id']}")
    page = json.loads(artifacts["page"])
    if (page["url"] != normalize_url(source["original_url"]) or page["final_url"] != source["final_url"]
            or page.get("raw_sha256", source["raw_sha256"]) != source["raw_sha256"]
            or page.get("capture_id", source["id"]) != source["id"]
            or page.get("cached") is not False
            or acquisition_epoch(page.get("fetched_at")) < raw_stamp
            or page["markdown"].encode("utf-8") != artifacts["text"]
            or source.get("literal_body_sha256") != source["text_sha256"]):
        raise ValueError(f"Delta extraction does not match its capture URL, clocks or literal text: {source['id']}")
    if check_replay_content:
        try:
            sniff_content(artifacts["raw"], source.get("content_type", ""),
                          source.get("final_url") or source["original_url"])
        except Exception:
            # The worker may reject a capture accepted by the live service.
            # Let its ordinary per-capture replay path report that outcome.
            return None, result
    return page, result


def prepare_partial_selection(base_spec, target_specs, output):
    sources, anchors = load_inputs([base_spec])
    by_id, selected, evidence = {r["id"]: r for r in sources}, {}, []
    for path, expected in target_specs:
        document = json.loads(checked_bytes(resolve_artifact(path), expected))
        targets = document.get("replay_targets", document.get("captures", document.get("selected", document.get("rows", document.get("results")))))
        declared_base = (document.get("base_manifest_sha256") or document.get("canonical_manifest_sha256")
                         or document.get("canonical_input", {}).get("sha256"))
        if declared_base and declared_base != anchors[0]["sha256"]:
            raise ValueError("Target evidence names a different canonical base manifest")
        if not isinstance(targets, list):
            raise ValueError("Target evidence needs an explicit replay_targets, captures, selected or rows list")
        evidence.append({"report": str(resolve_artifact(path)), "report_sha256": expected})
        for target in targets:
            capture_id = target.get("capture_id") or target.get("id")
            raw_hash = target.get("raw_sha256")
            if capture_id not in by_id or not SHA.fullmatch(str(raw_hash or "")) or by_id[capture_id].get("raw_sha256") != raw_hash:
                raise ValueError(f"Target evidence does not match base capture/raw SHA: {capture_id}")
            reason = (target.get("reason") or target.get("disposition")
                      or "; ".join(target.get("selection_reasons", [])) or document.get("scope"))
            if not reason:
                raise ValueError(f"Target evidence lacks a replay reason: {capture_id}")
            entry = selected.setdefault(capture_id, {"capture_id": capture_id, "raw_sha256": raw_hash,
                                                     "reasons": [], "evidence_sha256": []})
            entry["reasons"].append(reason)
            entry["evidence_sha256"].append(expected)
    for entry in selected.values():
        entry["reason"] = "; ".join(dict.fromkeys(entry["reasons"]))
    document = {"schema_version": "expansion-partial-replay-selection-1",
                "base_manifest_sha256": anchors[0]["sha256"], "target_evidence": evidence,
                "captures": [selected[key] for key in sorted(selected)]}
    output.parent.mkdir(parents=True, exist_ok=True)
    write_json(output, document)
    return {"selection_path": str(output.resolve()), "selection_sha256": digest(output.read_bytes()),
            "selected_captures": len(selected), "base_manifest_sha256": anchors[0]["sha256"]}


def inherit_provenance(output, parent):
    inherited = []
    for entry in parent["preserved_provenance"]:
        data = checked_bytes(resolve_artifact(entry["preserved_path"]), entry["sha256"])
        target = output / "provenance" / entry["sha256"]
        if target.exists():
            checked_bytes(target, entry["sha256"])
        else:
            with target.open("xb") as stream:
                stream.write(data)
        inherited.append(entry | {"inherited_from": entry["preserved_path"], "preserved_path": str(target)})
    return inherited


def verify_reused_page(source, parent, *, verify_raw=True):
    if verify_raw and source.get("raw_path"):
        checked_bytes(resolve_artifact(source["raw_path"]), source.get("raw_sha256"))
    if source.get("status") != "success":
        return None
    page = json.loads(checked_bytes(resolve_artifact(source["page_path"]), source["page_sha256"]))
    text = checked_bytes(resolve_artifact(source["text_path"]), source["text_sha256"])
    revisions = set(parent.get("extraction_revisions", [])) | {parent["code_revision_sha256"]}
    if (page.get("capture_id") != source["id"] or page.get("raw_sha256") != source.get("raw_sha256")
            or page.get("fetched_at") != source.get("fetched_at")
            or page.get("extraction_revision_sha256") != source.get("replay_parser_revision_sha256")
            or source.get("replay_parser_revision_sha256") not in revisions
            or page["markdown"].encode("utf-8") != text
            or digest(text) != source.get("literal_body_sha256")):
        raise ValueError(f"Untrusted inherited extraction identity: {source['id']}")
    return page


_VIEW_FIELDS = (
    "review_decisions", "reviewed_extraction_findings", "review_exclusion_reason",
    "pre_review_fulltext_eligible", "discovery_discipline_mismatch", "reviewed_primary_discipline",
    "duplicate_of", "pending_identity_review", "pre_identity_review_fulltext_eligible",
    "retained_work_representative", "graph_retained_work_representative",
    "extraction_reused", "record_reused", "reuse_source_manifest_sha256",
)


def combine_work_evidence(documents):
    works = {"reviewed_relationships": [], "provider_relationships": []}
    for document in documents:
        if document.get("schema_version") not in {"expansion-work-evidence-1", "mathematics-reviewed-work-identity-1"}:
            raise ValueError("Unsupported work-identity evidence schema")
        for key in works:
            works[key].extend(document.get(key, []))
    return works


def restore_append_parent(parent_rows, summary, reviews, works, policy, parent_sha, *, started, revision):
    """Recover the approved admission inputs from the parent metadata alone."""
    restored = []
    for source in parent_rows:
        row = {key: value for key, value in source.items() if key not in _VIEW_FIELDS}
        success = row.get("status") == "success"
        row.update(extraction_reused=success, record_reused=True, reuse_source_manifest_sha256=parent_sha,
                   view_materialized_at=started, materialization_revision_sha256=revision,
                   prior_raw_verification="inherited_attestation_not_rechecked_this_run")
        if success:
            eligible = source.get("pre_review_fulltext_eligible",
                                  source.get("pre_identity_review_fulltext_eligible", source["fulltext_eligible"]))
            reason = source["admission_reason"]
            conflict = row.get("bibliographic_identity") == "conflict"
            if type(eligible) is not bool or eligible and conflict:
                raise ValueError(f"Inconsistent approved parent admission: {source['id']}")
            row.update(fulltext_eligible=eligible, content_role=policy.role(reason),
                       full_text_eligibility=("eligible" if eligible else
                                              "needs_review" if reason.startswith("needs_review") or conflict else "ineligible"),
                       exclusion_reason=("needs_review_identity_conflict" if conflict else reason if not eligible else None))
        elif row.get("fulltext_eligible") is not False:
            raise ValueError(f"Approved failure cannot have main-text admission: {source['id']}")
        restored.append(row)
    evaluated = restored
    review_reports = []
    for review in reviews:
        evaluated, report = apply_review_decisions(evaluated, review)
        review_reports.append(report)
    evaluated, _ = historical_duplicate_gate(evaluated)
    families = summarize_work_families(evaluated, works, replay_identity=True)
    retained = sorted(row["id"] for row in parent_rows if row["retained_work_representative"] is True)
    if (review_reports != summary["reviews"] or families != summary["work_families"]
            or retained != summary["identity_review"]["promotable_work_representative_capture_ids"]):
        raise ValueError("Append did not reproduce the approved parent-only review and work graph")
    return restored


def prepare_append_parent_review(spec, parent_rows, parent, parent_sha):
    """Verify a new parent-only literal-body hold after the baseline graph check."""
    if not spec:
        return None, {}
    [document], hashes = evidence_inventory([spec], follow_sidecars=False)
    if (not isinstance(document, dict) or document.get("schema_version") != "expansion-corpus-review-decisions-1"
            or document.get("parent_manifest_sha256") != parent_sha
            or not isinstance(document.get("decisions"), list) or not document["decisions"]):
        raise ValueError("Append parent review does not bind the exact approved parent")
    by_id = {row["id"]: row for row in parent_rows}
    seen = set()
    for decision in document["decisions"]:
        if not isinstance(decision, dict):
            raise ValueError("Invalid append parent hold")
        capture_id = decision.get("capture_id")
        row = by_id.get(capture_id) if isinstance(capture_id, str) else None
        evidence = decision.get("evidence")
        url = evidence.get("source_url") if isinstance(evidence, dict) else None
        reason = decision.get("reason")
        raw_sha, markdown_sha = decision.get("raw_sha256"), decision.get("markdown_sha256")
        if (row is None or row.get("status") != "success" or capture_id in seen
                or decision.get("decision") != "hold_extraction" or decision.get("applies_to") != "literal_markdown"
                or decision.get("content_role")
                or not isinstance(reason, str) or not reason.strip()
                or not isinstance(url, str) or url not in {row.get("original_url"), row.get("final_url")}
                or not isinstance(raw_sha, str) or not SHA.fullmatch(raw_sha) or raw_sha != row.get("raw_sha256")
                or not isinstance(markdown_sha, str) or not SHA.fullmatch(markdown_sha)
                or markdown_sha != row.get("literal_body_sha256")
                or (decision.get("require_page_sha256") and decision.get("page_sha256") != row.get("page_sha256"))):
            raise ValueError(f"Invalid append parent hold: {capture_id!r}")
        if row.get("fulltext_eligible") is False and any(
            prior.get("decision") in {"exclude_main_text", "hold_extraction"}
            for prior in (row.get("review_decisions") or ())
        ):
            raise ValueError(f"Append parent capture was already excluded by an admission review: {capture_id!r}")
        page = verify_reused_page(row, parent, verify_raw=False)
        if page.get("url") != normalize_url(row["original_url"]) or url not in {page.get("url"), page.get("final_url")}:
            raise ValueError(f"Append parent hold URL disagrees with verified page: {capture_id!r}")
        acquisition_epoch(row.get("fetched_at"))
        seen.add(capture_id)
    # Reuse the shared review schema validator on a temporary view. Global
    # application waits until the union's regular review roots have run.
    _, report = apply_review_decisions(parent_rows, document)
    if report["pending_decisions"]:
        raise ValueError("Append parent hold evidence did not match the verified parent")
    return document, hashes


def evidence_inventory(specs, *, follow_sidecars=True):
    """Verify both evidence roots and every local path/hash sidecar pair."""
    documents, inventory = [], {}

    def record(path, expected=None):
        path = path.resolve()
        data = checked_bytes(path, expected) if expected else path.read_bytes()
        actual = digest(data)
        if str(path) in inventory:
            if inventory[str(path)] != actual:
                raise ValueError(f"Evidence changed while reading: {path}")
            return
        inventory[str(path)] = actual

    def walk(value, issuer=None):
        if isinstance(value, dict):
            reference, expected = value.get("path"), value.get("sha256")
            if (isinstance(reference, str) and not reference.startswith(("http:", "https:"))
                    and isinstance(expected, str) and SHA.fullmatch(expected)):
                record(resolve_artifact(reference), expected)
            for key, expected in value.items():
                if isinstance(key, str) and key.startswith("docs/") and isinstance(expected, str) and SHA.fullmatch(expected):
                    record(resolve_artifact(key), expected)
                if key.endswith("_sha256") and isinstance(expected, str):
                    stem = key[:-7]
                    reference = value.get(stem) or value.get(stem + "_path")
                    if isinstance(reference, str) and not reference.startswith(("http:", "https:")):
                        path = resolve_artifact(reference)
                        if (issuer is not None and stem == "report" and value.get("report") == reference
                                and SHA.fullmatch(expected) and EVIDENCE_REPORT_BASENAME.fullmatch(reference)
                                and not path.exists()):
                            # A bare top-level report name may refer to a
                            # SHA-anchored sibling of its evidence document.
                            path = issuer.with_name(reference).resolve()
                            if path.parent != issuer.parent:
                                raise ValueError(f"Issuer-relative report escaped its evidence directory: {reference}")
                        record(path, expected)
            for child in value.values():
                walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)
        elif isinstance(value, str) and value.startswith("docs/"):
            path = resolve_artifact(value)
            if path.is_file():
                record(path)

    for path, expected in specs:
        resolved = resolve_artifact(path)
        data = checked_bytes(resolved, expected)
        document = ([json.loads(line) for line in data.decode("utf-8-sig").splitlines() if line.strip()]
                    if resolved.suffix == ".jsonl" else json.loads(data))
        record(resolved, expected)
        # Reports are preserved as evidence bytes. Their historical capture
        # references are not instructions to treat today's live manifests as
        # those past bytes; only explicit evidence-root sidecars are followed.
        if follow_sidecars:
            walk(document, resolved)
        documents.append(document)
    return documents, inventory


def _federal_register_html_fragment(content, url):
    """Check an official fragment through the production document identity selector."""
    if not url or b"\x00" in content:
        return False
    try:
        source = urlsplit(url)
        if (source.scheme != "https" or source.hostname not in {"www.federalregister.gov", "federalregister.gov"}
                or source.port not in {None, 443} or source.username is not None or source.password is not None
                or source.query or source.fragment or not source.path.startswith("/documents/full_text/html/")):
            return False
        parser = lxml_html.HTMLParser(no_network=True, recover=True, remove_comments=True, huge_tree=False)
        root = lxml_html.document_fromstring(content.decode("utf-8"), parser=parser)
        return select_federal_register(root, url) is not None
    except (etree.ParserError, ValueError):
        return False


def sniff_content(content, mime, url=""):
    """Reject unknown/binary/mislabeled captures before the HTML fallback."""
    mime = mime.split(";", 1)[0].strip().lower()
    prefix = content.lstrip()[:2048].lower()
    if content.startswith(b"%PDF-"):
        return "pdf"
    if content.startswith(b"PK\x03\x04") and "wordprocessingml" in mime:
        return "docx"
    if prefix.startswith(b"<") and (b"<html" in prefix or b"<!doctype html" in prefix):
        # The exact GPO plain-text rendition includes an outer HTML <pre>
        # wrapper. Its production adapter verifies the wrapper and document
        # number before any processing outside the normal MIME guard.
        if (mime == "text/plain" and url and
                (official := extract_official_plain_text(content, url)) is not None and
                official["engine"] == "text:federal-register-pre"):
            return "text"
        if mime not in {"text/html", "application/xhtml+xml", ""}:
            raise ValueError("HTML bytes conflict with captured content type")
        return "html"
    if mime == "text/html" and _federal_register_html_fragment(content, url):
        return "html"
    if prefix.startswith(b"<") and (b"<article" in prefix or b"<pmc-articleset" in prefix or b"<?xml" in prefix):
        if mime not in {"application/xml", "text/xml", "application/jats+xml"}:
            raise ValueError("XML bytes conflict with captured content type")
        return "xml"
    if mime == "text/plain" and b"\x00" not in content:
        json_payload = content
        try:
            content.decode("utf-8")
        except UnicodeDecodeError:
            # The scoped World Bank decoder records malformed BOM-anchored
            # bytes and recognizes paired surrogates in otherwise valid UTF-8.
            official = extract_official_plain_text(content, url) if url else None
            if (official is None or
                    official.get("quality", {}).get("method") not in {
                        "world_bank_bom_anchored_utf8", "world_bank_utf8_with_cesu8_pairs",
                    }):
                raise
            if official["quality"]["method"] == "world_bank_bom_anchored_utf8":
                return "text"
            json_payload = official["markdown"]
        if prefix.startswith((b"{", b"[")):
            try:
                json.loads(json_payload)
            except (ValueError, UnicodeError):
                pass
            else:
                raise ValueError("Structured JSON is not a verified plain-text main body")
        return "text"
    raise ValueError("Unknown captured content identity; manual review required")


class OfflineCapture:
    row: dict

    async def fetch(self, url, **kwargs):
        row = self.row
        if normalize_url(url) != normalize_url(row["original_url"]):
            raise ValueError("Offline replay requested an uncaptured URL")
        content = checked_bytes(resolve_artifact(row["raw_path"]), row.get("raw_sha256"))
        mime = row.get("content_type", "")
        sniff_content(content, mime, row.get("final_url") or row["original_url"])
        if row.get("status_code", 200) != 200:
            raise ValueError("Captured response was not HTTP 200")
        return FetchResult(url=row.get("final_url") or row["original_url"], content=content,
                           content_type=mime, status_code=200)

    async def aclose(self):
        pass


async def parser_worker(scratch, expected_revision):
    if digest(json.dumps(code_inventory(), sort_keys=True).encode()) != expected_revision:
        raise RuntimeError("Worker production code differs from frozen parent code")
    captured = OfflineCapture()
    service = CrawlerService(Settings(db_path=scratch), fetcher=captured)
    try:
        with network_disabled():
            for line in sys.stdin:
                try:
                    captured.row = json.loads(line)
                    page = await service._scrape(captured.row["original_url"], "static", 0)
                    response = {"ok": True, "page": page}
                except Exception as exc:
                    response = {"ok": False, "error": f"{type(exc).__name__}: {exc}"}
                print(json.dumps(response, ensure_ascii=False, allow_nan=False), flush=True)
    finally:
        await service.aclose()


class BoundedParserWorker:
    """Reusable production parser subprocess, killed on an actual file deadline."""
    def __init__(self, output, revision, timeout=45):
        self.output, self.revision, self.timeout = output, revision, timeout
        self.process = None
        self.log = None
        self.generation = 0

    def start(self):
        self.generation += 1
        self.log = (self.output / f"parser-worker-{self.generation}.stderr.log").open("xb")
        command = [sys.executable, str(Path(__file__).resolve()), "--worker",
                   str(self.output / "parser-scratch.sqlite"), self.revision]
        self.process = subprocess.Popen(command, cwd=ROOT, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                        stderr=self.log, text=True, encoding="utf-8",
                                        env=os.environ | {"PYTHONIOENCODING": "utf-8", "PYTHONUTF8": "1"},
                                        creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)

    async def scrape(self, source):
        if self.process is not None and self.process.poll() is not None:
            self.close()
        if self.process is None:
            self.start()
        try:
            self.process.stdin.write(json.dumps(source, ensure_ascii=False) + "\n")
            self.process.stdin.flush()
            response = await asyncio.wait_for(asyncio.to_thread(self.process.stdout.readline), self.timeout)
            if not response:
                self.close()
                raise RuntimeError("Parser worker exited without a response; consult preserved stderr")
            result = json.loads(response)
            if not result["ok"]:
                raise ValueError(result["error"])
            return result["page"]
        except asyncio.TimeoutError:
            self.close()
            raise TimeoutError(f"Production parser exceeded {self.timeout}s; worker terminated") from None
        except (BrokenPipeError, OSError):
            self.close()
            raise

    def close(self):
        if self.process is not None:
            self.process.terminate()
            try:
                self.process.wait(timeout=5)
            except subprocess.TimeoutExpired:
                self.process.kill()
                self.process.wait(timeout=5)
            self.process.stdin.close()
            self.process.stdout.close()
            self.process = None
        if self.log is not None:
            self.log.close()
            self.log = None


@contextmanager
def network_disabled():
    def deny(*args, **kwargs):
        raise RuntimeError("Network access forbidden during offline replay")
    with patch.object(socket.socket, "connect", deny), patch.object(socket.socket, "connect_ex", deny), \
            patch.object(socket, "create_connection", deny):
        yield


def artifact_lineage(row, incident):
    result = {}
    for kind, path_key, hash_key in (("raw", "raw_path", "raw_sha256"),
                                    ("page", "page_path", "page_sha256"),
                                    ("text", "text_path", "text_sha256")):
        value = row.get(path_key) or (row.get("output_path") if kind == "page" else None)
        expected = row.get(hash_key) or (row.get("output_sha256") if kind == "page" else None)
        if not value:
            result[kind] = {"status": "not_recorded"}
            continue
        path = resolve_artifact(value)
        actual = digest(path.read_bytes()) if path.is_file() else None
        status = "verified" if expected and actual == expected else "unanchored" if not expected and actual else "missing_or_changed"
        result[kind] = {"path": value, "recorded_sha256": expected, "current_sha256": actual, "status": status}
    # These hashes refer to lost first-event parser outputs, never lost raw bytes.
    result["original_parser_bytes"] = {
        "status": "historical_first_event_bytes_lost" if row["id"] in incident.get("duplicate_event_ids", []) else "no_documented_loss",
        "original_page_path": row.get("original_page_path"),
        "original_page_sha256": row.get("original_page_sha256"),
    }
    return result


def load_policy():
    path = ROOT / "scripts/collect_expansion_corpus.py"
    spec = importlib.util.spec_from_file_location("replay_collection_policy", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def acquisition_epoch(value):
    if not isinstance(value, str):
        raise ValueError("Original acquisition timestamp must be explicit ISO8601")
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("Original acquisition timestamp needs a timezone")
    stamp = parsed.timestamp()
    if stamp < 0:
        raise ValueError("Acquisition timestamp must be non-negative")
    return stamp


def _append_inherited_page(row, append_parent):
    if not append_parent or row.get("reuse_source_manifest_sha256") != append_parent["manifest_sha256"]:
        return None
    page = verify_reused_page(row, append_parent["run_inputs"], verify_raw=False)
    if (not isinstance(row.get("raw_sha256"), str) or not SHA.fullmatch(row["raw_sha256"])
            or page.get("url") != normalize_url(row["original_url"])):
        raise ValueError(f"Untrusted inherited acquisition identity: {row['id']}")
    acquisition_epoch(row.get("fetched_at"))
    return page


def promotion_candidates(rows, *, append_parent=None):
    for row in rows:
        if (row.get("status") == "success" and row.get("fulltext_eligible") is True
                and row.get("retained_work_representative") is True
                and not row.get("pending_identity_review")
                and row.get("bibliographic_identity") != "conflict"):
            page = _append_inherited_page(row, append_parent)
            inherited = page is not None
            if not inherited:
                page = json.loads(checked_bytes(resolve_artifact(row["page_path"]), row["page_sha256"]))
            for field in ("url", "title", "markdown", "engine"):
                if not isinstance(page.get(field), str):
                    raise ValueError(f"Reviewed page {field} must be a string")
            if not page["url"].strip() or not page["markdown"].strip():
                raise ValueError("Reviewed URL and body must be nonempty")
            if page.get("published_at") is not None and not isinstance(page["published_at"], str):
                raise ValueError("Reviewed publication date must be string or None")
            if not inherited:
                checked_bytes(resolve_artifact(row["text_path"]), row["text_sha256"])
                checked_bytes(resolve_artifact(row["raw_path"]), row["raw_sha256"])
            if digest(page["markdown"].encode()) != row["text_sha256"]:
                raise ValueError("Parsed page text differs from reviewed text")
            if page.get("capture_id") != row["id"] or page.get("raw_sha256") != row["raw_sha256"]:
                raise ValueError("Reviewed page capture identity differs")
            page = attach_reviewed_extraction_findings(page, {
                "decisions": row.get("reviewed_extraction_findings", [])},
                raw_sha256=row["raw_sha256"], page_sha256=row["page_sha256"])
            yield row, page, acquisition_epoch(row["fetched_at"])


def historical_duplicate_gate(rows):
    """Keep unresolved historical exclusions; leave graph merging to the ledger."""
    present = {row["id"] for row in rows}
    by_id = {row["id"]: row for row in rows}
    unverified = {}
    alternatives = []
    conservative = []
    for row in rows:
        historical = row.get("original_extraction_lineage", {})
        target = historical.get("duplicate_of")
        if (historical.get("exclusion_reason") in {"duplicate_main_text", "historical_duplicate_not_revalidated"} and target
                and target not in present and row.get("fulltext_eligible") is True):
            unverified[row["id"]] = target
            row = row | {"fulltext_eligible": False, "full_text_eligibility": "needs_review",
                         "exclusion_reason": "historical_duplicate_not_revalidated", "duplicate_of": target}
        elif (historical.get("exclusion_reason") == "duplicate_main_text" and target in present
              and row.get("fulltext_eligible") is True
              and not (by_id[target].get("status") == "success" and by_id[target].get("fulltext_eligible") is True)):
            alternatives.append({"capture_id": row["id"], "raw_sha256": row.get("raw_sha256"),
                                 "historical_duplicate_of": target, "target_status": by_id[target].get("status"),
                                 "target_raw_sha256": by_id[target].get("raw_sha256"),
                                 "reason": "historical_target_present_but_unavailable_or_ineligible_current_alternative_passes_admission"})
        conservative.append(row)
    return conservative, {"historical_duplicates_not_revalidated": unverified,
                          "eligible_fallback_relationships": alternatives,
                          "note": "Current duplicate identities and coverage are resolved together by the work ledger."}


def promotion_identity_gate(rows, families, *, append_parent=None):
    """Withhold unresolved graph components and URL-key collisions from import."""
    adjacency, blocked, reasons = {}, set(), []
    for relation in families["matched_relationships"]:
        if relation.get("relationship") == "contains":
            continue
        left, right = relation.get("left_capture_id"), relation.get("right_capture_id")
        if left and right:
            adjacency.setdefault(left, set()).add(right)
            adjacency.setdefault(right, set()).add(left)
    for pending in families["pending_relationships"]:
        if pending.get("status") in {"conflicting_doi_assertions", "ambiguous_eligible_containment"}:
            ids = set(pending.get("capture_ids", []))
            if pending.get("partial_capture_id"):
                ids.add(pending["partial_capture_id"])
            blocked.update(ids)
            reasons.append(pending)
    frontier = list(blocked)
    while frontier:
        for neighbor in adjacency.get(frontier.pop(), set()) - blocked:
            blocked.add(neighbor)
            frontier.append(neighbor)
    retained = set(families["retained_capture_ids"])
    by_url = {}
    for row in rows:
        if row["id"] in retained:
            page = _append_inherited_page(row, append_parent)
            if page is None:
                page = json.loads(checked_bytes(resolve_artifact(row["page_path"]), row["page_sha256"]))
            by_url.setdefault(page["url"], []).append(row["id"])
    for url, ids in by_url.items():
        if len(ids) > 1:
            blocked.update(ids)
            reasons.append({"status": "url_key_collision", "url": url, "capture_ids": ids})
    derived = []
    for row in rows:
        updates = {"graph_retained_work_representative": row["id"] in retained,
                   "retained_work_representative": row["id"] in retained and row["id"] not in blocked}
        if row["id"] in blocked:
            updates.update(pending_identity_review=True, pre_identity_review_fulltext_eligible=row.get("fulltext_eligible"),
                           fulltext_eligible=False, full_text_eligibility="needs_review",
                           exclusion_reason="pending_identity_review")
        derived.append(row | updates)
    return derived, {"pending_capture_ids": sorted(blocked), "reasons": reasons,
                     "promotable_work_representative_capture_ids": sorted(retained - blocked),
                     "promotable_work_representative_count": len(retained - blocked)}


def import_reviewed(manifest, expected, archive_path, *, apply=False, approved=None):
    """Dry-run by default; caller must supply the exact reviewed hash to apply.

    Archive's atomic timestamp guard resolves races after this dry-run. Backup
    uses SQLite's online backup API rather than copying an active WAL database.
    """
    rows, _ = load_inputs([(manifest, expected)])
    candidates = list(promotion_candidates(rows))  # Validate all before mutation.
    result = {"manifest_sha256": expected, "eligible_candidates": len(candidates),
              "archive_path": str(archive_path.resolve()), "applied": False}
    existing = {}
    if archive_path.exists():
        with sqlite3.connect(f"{archive_path.resolve().as_uri()}?mode=ro", uri=True) as connection:
            existing = {url: (stamp, payload) for url, stamp, payload in connection.execute(
                "SELECT url, fetched_at, payload FROM archive_pages")}
    same_capture, cas_hashes, newer = [], {}, []
    for row, page, stamp in candidates:
        stored = existing.get(page["url"])
        if not stored or stored[0] <= stamp:
            continue
        payload = json.loads(stored[1])
        historical_page = row.get("historical_artifacts", {}).get("page", {})
        same = False
        if (payload.get("fetched_at") == row.get("fetched_at")
                and historical_page.get("status") == "verified"):
            old = json.loads(checked_bytes(resolve_artifact(historical_page["path"]),
                                           historical_page["recorded_sha256"]))
            raw_agrees = not payload.get("raw_sha256") or payload["raw_sha256"] == row["raw_sha256"]
            same = old.get("markdown") == payload.get("markdown") and raw_agrees
        if same:
            same_capture.append(row["id"])
            cas_hashes[row["id"]] = digest(stored[1].encode("utf-8"))
        else:
            newer.append(row["id"])
    result["newer_live_capture_ids_skipped"] = newer
    result["capture_same_legacy_save_clock"] = same_capture
    if not apply:
        return result
    if approved != expected:
        raise ValueError("Apply requires the exact approved manifest SHA256")
    backup = None
    if archive_path.exists():
        suffix = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        backup = archive_path.with_name(archive_path.name + f".pre-replay-{suffix}.sqlite")
        with backup.open("xb"):
            pass
        with sqlite3.connect(f"{archive_path.resolve().as_uri()}?mode=ro", uri=True) as source:
            with sqlite3.connect(backup) as destination:
                source.backup(destination)
    archive = Archive(archive_path)
    saved, skipped = [], []
    with archive.import_writer() as save:
        for row, page, stamp in candidates:
            accepted = save(page, fetched_at=stamp, expected_previous_payload_sha256=cas_hashes.get(row["id"]))
            (saved if accepted else skipped).append(row["id"])
    return result | {"applied": True, "backup_path": str(backup) if backup else None,
                     "saved_capture_ids": saved, "atomic_newer_skips": skipped}


async def replay(args):
    sources, anchors = load_inputs([args.reuse_manifest] if getattr(args, "reuse_manifest", None) else args.manifest)
    work_specs = args.work_evidence if isinstance(args.work_evidence[0], (list, tuple)) else [args.work_evidence]
    append = getattr(args, "append_cohort", None)
    parent_sources, append_state, parent_review = [], None, None
    if append:
        parent_sources = sources
        sources, parent, parent_summary, root_counts, partial_hashes, proposal = append_plan(
            args, parent_sources, anchors[0], work_specs)
        delta_anchor = proposal["files"]["all_new_ids_including_failures"]
        anchors.append(delta_anchor | {"path": str(resolve_artifact(delta_anchor["path"]))})
        selected = None
    else:
        if any(getattr(args, field, None) for field in
               ("append_parent_request", "append_attestation", "append_replay_selection", "append_parent_review")):
            raise ValueError("Append request and attestation require an append cohort")
        selected, parent, partial_hashes = partial_plan(args, sources, anchors)
    if append:
        inherited_review_count = root_counts[0]
        inherited_reviews, inherited_review_hashes = evidence_inventory(
            args.review[:inherited_review_count], follow_sidecars=False)
        delta_reviews, delta_review_hashes = evidence_inventory(args.review[inherited_review_count:])
        reviews = inherited_reviews + delta_reviews
        review_hashes = inherited_review_hashes | delta_review_hashes
    else:
        reviews, review_hashes = evidence_inventory(args.review)
    work_documents, work_hashes = evidence_inventory(work_specs)
    works = combine_work_evidence(work_documents)
    incidents, incident_hashes = evidence_inventory([args.incident])
    _, extra_evidence_hashes = evidence_inventory(getattr(args, "evidence", []) or [], follow_sidecars=False)
    before = code_inventory()
    policy = load_policy()
    started = datetime.now(timezone.utc).isoformat()
    revision = digest(json.dumps(before, sort_keys=True).encode())
    rows = []
    if append:
        parent_review_count, parent_work_count = root_counts
        delta_ids = {row["id"] for row in sources}
        if any(d["capture_id"] not in delta_ids for review in reviews[parent_review_count:]
               for d in review.get("decisions", [])):
            raise ValueError("Append review additions must address delta captures")
        rows = restore_append_parent(parent_sources, parent_summary, reviews[:parent_review_count],
                                     combine_work_evidence(work_documents[:parent_work_count]), policy,
                                     anchors[0]["sha256"], started=started, revision=revision)
        append_state = {"parent_manifest_sha256": anchors[0]["sha256"], "parent_rows": len(parent_sources),
                        "parent_graph_verified": True, "delta_manifest_sha256": anchors[1]["sha256"],
                        "delta_rows": len(sources), "prior_raw_verification": "inherited_attestation_not_rechecked_this_run",
                        "inherited_review_sidecars": "inherited_attestation_not_rechecked_this_run"}
        parent_review, parent_review_hashes = prepare_append_parent_review(
            getattr(args, "append_parent_review", None), parent_sources, parent, anchors[0]["sha256"])
        if parent_review:
            append_state["post_baseline_parent_hold_capture_ids"] = sorted(
                d["capture_id"] for d in parent_review["decisions"])
        append_runs, execution_hashes = append_execution_runs(
            args, proposal, sources, parent, anchors[0], replay_code=before)
        forced_replays, selection_hashes = forced_append_replays(args, sources, anchors)
        append_state["forced_delta_replay_capture_ids"] = sorted(forced_replays)
        partial_hashes.update(execution_hashes | selection_hashes | parent_review_hashes)
        dispositions = Counter()
    output = args.output.resolve()
    output.mkdir(parents=True, exist_ok=False)
    (output / "pages").mkdir()
    (output / "text").mkdir()
    evidence_hashes = review_hashes | work_hashes | incident_hashes | extra_evidence_hashes | partial_hashes
    preserved = preserve_provenance(output, before, evidence_hashes, anchors)
    if parent:
        preserved.extend(inherit_provenance(output, parent))
    extraction_revisions = {revision}
    if parent:
        extraction_revisions.update(r["replay_parser_revision_sha256"] for r in (parent_sources or sources)
                                    if r.get("replay_parser_revision_sha256"))
    if append:
        extraction_revisions.update(proof for _, _, proof, _ in append_runs.values() if proof)
    write_json(output / "run-inputs.json", {"manifests": anchors, "code": before,
               "evidence": evidence_hashes, "started_at": started,
               "limit": args.limit, "code_revision_sha256": revision, "preserved_provenance": preserved,
               "extraction_revisions": sorted(extraction_revisions),
               "partial_replay": {"enabled": parent is not None and not append, "selected_capture_ids": sorted(selected or []),
                                  "inherited_run_inputs": getattr(args, "inherit_run_inputs", None),
                                  "parent_completion_attestation": getattr(args, "inherit_completion", None)},
               **({"append_replay": append_state} if append else {}),
               "per_file_parser_timeout_seconds": getattr(args, "parse_timeout", 45),
               "python": sys.version, "dependencies": sorted(
                   {f"{d.metadata['Name']}=={d.version}" for d in importlib.metadata.distributions()}),
               "configuration": {"profile": "lite", "network": "disabled", "cache_ttl_hours": 0,
                                 "max_download_bytes": Settings().max_download_bytes}})
    worker = BoundedParserWorker(output, revision, getattr(args, "parse_timeout", 45))
    try:
        with network_disabled():
            for number, source in enumerate(sources[:args.limit or None], 1):
                row = dict(source)
                for derived_field in (*_VIEW_FIELDS, "exclusion_reason"):
                    row.pop(derived_field, None)
                collector_page, collection_proof = None, None
                if append:
                    _, metadata_sha, collection_proof, uses_current_package = append_runs[source["run_id"]]
                    force_reason = forced_replays.get(source["id"])
                    collector_page, artifacts = verify_delta_artifacts(
                        source, check_replay_content=uses_current_package and not force_reason)
                    if not source.get("raw_path") or source.get("status_code") != 200:
                        dispositions["preserve_acquisition_outcome"] += 1
                        rows.append(row | {"historical_artifacts": artifacts,
                                           "original_extraction_lineage": source,
                                           "reparse_status": "preserved_collection_acquisition_outcome",
                                           "fulltext_eligible": False,
                                           "exclusion_reason": source.get("exclusion_reason"),
                                           "append_disposition": "preserve_acquisition_outcome"})
                        continue
                    if force_reason:
                        row["forced_delta_replay_reason"] = force_reason
                    if force_reason or collector_page is None:
                        collection_proof = None
                else:
                    artifacts = artifact_lineage(source, incidents[0])
                row.update(original_capture_id=source.get("original_capture_id") or source["id"],
                           historical_artifacts=artifacts,
                           original_extraction_lineage=source, reprocessed_at=started,
                           materialization_revision_sha256=revision, view_materialized_at=started,
                           replay_parser_revision_sha256=revision, fulltext_eligible=False,
                           page_path=None, text_path=None, page_sha256=None, text_sha256=None)
                try:
                    reuse = parent is not None and not append and source["id"] not in selected
                    if reuse:
                        page = verify_reused_page(source, parent)
                        row.update(replay_parser_revision_sha256=source.get("replay_parser_revision_sha256"),
                                   reprocessed_at=source.get("reprocessed_at"), extraction_reused=page is not None,
                                   record_reused=True,
                                   reuse_source_manifest_sha256=anchors[0]["sha256"])
                        if page is None:
                            row.update(status=source["status"], reparse_status="reused_prior_failure",
                                       error=source.get("error"), error_type=source.get("error_type"))
                            rows.append(row)
                            continue
                    if not source.get("raw_path"):
                        raise ValueError("No captured raw bytes")
                    if collection_proof:
                        page = collector_page
                        row.pop("reprocessed_at")
                        provenance = {"run_id": source["run_id"], "collector_run_metadata_sha256": metadata_sha,
                                      "collector_execution_attestation_sha256": collection_proof,
                                      "original_page_path": source["page_path"], "original_page_sha256": source["page_sha256"],
                                      "original_page_fetched_at": page["fetched_at"],
                                      "collector_parser_revision_sha256": source["parser_revision_sha256"]}
                        page.update(fetched_at=source["fetched_at"], view_materialized_at=started,
                                    capture_id=source["id"], raw_sha256=source["raw_sha256"],
                                    extraction_revision_sha256=collection_proof,
                                    extraction_revision_kind="collector_execution_attestation",
                                    collection_extraction_provenance=provenance)
                        row.update(extraction_reused=True, replay_parser_revision_sha256=collection_proof,
                                   extraction_revision_kind="collector_execution_attestation",
                                   collection_extraction_provenance=provenance,
                                   append_disposition="reuse_attested_collection_output")
                        dispositions["reuse_attested_collection_output"] += 1
                    elif not reuse:
                        if append:
                            row["append_disposition"] = "replay_raw"
                            dispositions["replay_raw"] += 1
                        page = await worker.scrape(source)
                    fetched_at = source.get("fetched_at")
                    if not fetched_at:
                        raise ValueError("No original fetch timestamp; cannot invent acquisition time")
                    if not reuse:
                        if not collection_proof:
                            page.update(fetched_at=fetched_at, reprocessed_at=started, capture_id=source["id"],
                                        extraction_revision_sha256=revision, raw_sha256=source["raw_sha256"])
                        for review in reviews:
                            page = attach_reviewed_extraction_findings(page, review, raw_sha256=source["raw_sha256"])
                    # A reused immutable output may have acquired a reviewed
                    # exact-body hold since it was written. Apply that metadata
                    # in memory before global admission; never rewrite its file.
                    page = annotate_reviewed_page(page)
                    actual_doi = policy.normalize_doi(page.get("doi") or page.get("identifiers", {}).get("doi"))
                    conflict = (bool(actual_doi and source.get("doi") and actual_doi != source["doi"])
                                or bool(append and source.get("bibliographic_identity") == "conflict"))
                    candidate = dict(source)
                    if source.get("content_role") in {"metadata", "abstract"}:
                        candidate.setdefault("candidate_kind", source["content_role"])
                    if parent is not None:
                        selectors = source.get("scope_policy") or {}
                        candidate.update({key: selectors[key] for key in _SCOPE_SELECTORS if key in selectors})
                    if parent is not None and (source.get("discovery_only") is True or source.get("count_as_main_text") is False):
                        eligible, reason = False, "source_declared_discovery_index"
                    else:
                        eligible, reason = policy.admission(page, page["final_url"], source.get("content_type", ""), candidate)
                    row.update(status="success", reparse_status=("reused_attested_collection_extraction" if collection_proof else "success"),
                               doi=actual_doi or source.get("doi"),
                               bibliographic_identity="conflict" if conflict else "primary_record_verified" if actual_doi else "provider_asserted",
                               fulltext_eligible=eligible and not conflict, admission_reason=reason,
                               exclusion_reason="needs_review_identity_conflict" if conflict else reason if not eligible else None,
                               full_text_eligibility="eligible" if eligible and not conflict else "needs_review" if reason.startswith("needs_review") or conflict else "ineligible",
                               content_role=policy.role(reason), title=page["title"], engine=page["engine"],
                               source_identifiers=page.get("identifiers", {}), warnings=page.get("warnings", []),
                               authors=page.get("authors", []), published_at=page.get("published_at"),
                               date_provenance=page.get("date_provenance"), error=None, error_type=None,
                               canonical_url=normalize_url(page.get("canonical_url") or page["final_url"]),
                               literal_body_sha256=digest(page["markdown"].encode("utf-8")),
                               literal_body_hash_algorithm="sha256_exact_utf8_markdown_v1",
                               chars=len(page["markdown"]), normalized_body_sha256=(
                                   page.get("body_hash") or policy.body_digest(page["markdown"]))
                               if page.get("engine") == "jats" else policy.body_digest(page["markdown"]))
                    if page.get("publisher"):
                        row.update(publisher=page["publisher"], source_family=policy.publisher_family(page["publisher"]),
                                   source_family_basis="primary_body_publisher_metadata")
                    if reuse:
                        row.update(reparse_status="reused_verified_extraction",
                                   **{key: source[key] for key in ("page_path", "page_sha256", "text_path", "text_sha256")})
                        rows.append(row)
                        continue
                    # Hash IDs to prevent paths from capture IDs escaping the exclusive run.
                    stem = digest(source["id"].encode())
                    page_path, text_path = output / "pages" / f"{stem}.json", output / "text" / f"{stem}.md"
                    write_json(page_path, page)
                    with text_path.open("xb") as stream:
                        stream.write(page["markdown"].encode())
                    row.update(page_path=str(page_path), text_path=str(text_path),
                               page_sha256=digest(page_path.read_bytes()), text_sha256=digest(text_path.read_bytes()))
                except Exception as exc:
                    if parent is not None and not append and source["id"] not in selected:
                        raise ValueError(f"Cannot inherit unverified capture {source['id']}: {exc}") from exc
                    if collection_proof:
                        raise ValueError(f"Cannot materialize attested collector capture {source['id']}: {exc}") from exc
                    row.update(status="failed", reparse_status="rejected", fulltext_eligible=False,
                               full_text_eligibility="needs_review", error=f"{type(exc).__name__}: {exc}")
                rows.append(row)
                if number % 50 == 0:
                    print(json.dumps({"processed": number, "status": dict(Counter(r["status"] for r in rows))}), flush=True)
    finally:
        worker.close()
    if before != code_inventory():
        raise RuntimeError("Production/helper code changed during replay; run is not canonical")
    review_summaries = []
    for review in reviews:
        rows, summary = apply_review_decisions(rows, review)
        review_summaries.append(summary)
    if parent_review:
        rows, summary = apply_review_decisions(rows, parent_review)
        if summary["pending_decisions"]:
            raise ValueError("A verified post-baseline parent hold became stale before union")
        review_summaries.append(summary)
    rows, duplicates = historical_duplicate_gate(rows)
    families = summarize_work_families(rows, works, replay_identity=True)
    append_parent = {"manifest_sha256": anchors[0]["sha256"], "run_inputs": parent} if append else None
    rows, identity_review = promotion_identity_gate(rows, families, append_parent=append_parent)
    # Only materialized reviewed representatives reach the retrievable staging
    # archive. _scrape's unreviewed internal writes stay in parser-scratch.sqlite.
    archive = Archive(output / "reviewed-archive.sqlite", fresh_stage=True)
    archive.populate_empty(
        (page, stamp) for _, page, stamp in promotion_candidates(rows, append_parent=append_parent)
    )
    if before != code_inventory():
        raise RuntimeError("Production/helper code changed during materialization; run is not canonical")
    with (output / "manifest.jsonl").open("x", encoding="utf-8", newline="\n") as stream:
        for row in rows:
            stream.write(json.dumps(row, ensure_ascii=False, allow_nan=False) + "\n")
    write_json(output / "summary.json", {"rows": len(rows), "status": dict(Counter(r["status"] for r in rows)),
               "partial_replay": {"enabled": parent is not None and not append, "selected": len(selected or []),
                                  "unchanged_extractions": sum(r.get("extraction_reused") is True for r in rows),
                                  "unchanged_records": sum(r.get("record_reused") is True for r in rows)},
               **({"append_replay": append_state | {"delta_dispositions": dict(dispositions)}} if append else {}),
               "reviews": review_summaries, "strong_duplicates": duplicates, "work_families": families,
               "identity_review": identity_review,
               "manifest_sha256": digest((output / "manifest.jsonl").read_bytes()),
               "run_inputs_sha256": digest((output / "run-inputs.json").read_bytes()),
               "note": "Provisional offline replay; main archive untouched. Parser scratch is not the reviewed archive."})
    return output


def main():
    if len(sys.argv) > 1 and sys.argv[1] == "--worker":
        asyncio.run(parser_worker(Path(sys.argv[2]), sys.argv[3]))
        return
    if len(sys.argv) > 1 and sys.argv[1] == "prepare-baseline":
        parser = argparse.ArgumentParser(description="Freeze exact baseline capture-ID/raw-SHA join")
        parser.add_argument("--inventory", nargs=2, required=True, metavar=("PATH", "SHA256"))
        parser.add_argument("--original", nargs=2, required=True, metavar=("PATH", "SHA256"))
        parser.add_argument("--output", type=Path, required=True)
        args = parser.parse_args(sys.argv[2:])
        print(json.dumps(prepare_baseline(args.inventory, args.original, args.output), ensure_ascii=False, indent=2))
        return
    if len(sys.argv) > 1 and sys.argv[1] == "prepare-selection":
        parser = argparse.ArgumentParser(description="Join explicit affected ID/raw anchors against an immutable base")
        parser.add_argument("--base", nargs=2, required=True, metavar=("PATH", "SHA256"))
        parser.add_argument("--targets", nargs=2, action="append", required=True, metavar=("PATH", "SHA256"))
        parser.add_argument("--output", type=Path, required=True)
        args = parser.parse_args(sys.argv[2:])
        print(json.dumps(prepare_partial_selection(args.base, args.targets, args.output), ensure_ascii=False, indent=2))
        return
    if len(sys.argv) > 1 and sys.argv[1] == "import":
        parser = argparse.ArgumentParser(description="Promote a hash-reviewed offline replay; dry-run by default")
        parser.add_argument("--manifest", type=Path, required=True)
        parser.add_argument("--manifest-sha256", required=True)
        parser.add_argument("--archive", type=Path, required=True)
        parser.add_argument("--apply", action="store_true")
        parser.add_argument("--approved-manifest-sha256")
        args = parser.parse_args(sys.argv[2:])
        print(json.dumps(import_reviewed(args.manifest, args.manifest_sha256, args.archive,
                         apply=args.apply, approved=args.approved_manifest_sha256), ensure_ascii=False, indent=2))
        return
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", nargs=2, action="append", metavar=("PATH", "SHA256"))
    parser.add_argument("--reuse-manifest", nargs=2, metavar=("PATH", "SHA256"))
    parser.add_argument("--replay-selection", nargs=2, metavar=("PATH", "SHA256"))
    parser.add_argument("--inherit-run-inputs", nargs=2, metavar=("PATH", "SHA256"))
    parser.add_argument("--inherit-completion", nargs=2, metavar=("PATH", "SHA256"))
    parser.add_argument("--append-cohort", nargs=2, metavar=("PATH", "SHA256"))
    parser.add_argument("--append-parent-request", nargs=2, metavar=("PATH", "SHA256"))
    parser.add_argument("--append-attestation", nargs=2, metavar=("PATH", "SHA256"))
    parser.add_argument("--append-replay-selection", nargs=2, metavar=("PATH", "SHA256"))
    parser.add_argument("--append-parent-review", nargs=2, metavar=("PATH", "SHA256"),
                        help="Post-baseline literal body holds for exact approved parent captures")
    parser.add_argument("--review", nargs=2, action="append", required=True, metavar=("PATH", "SHA256"))
    parser.add_argument("--work-evidence", nargs=2, action="append", required=True, metavar=("PATH", "SHA256"))
    parser.add_argument("--incident", nargs=2, required=True, metavar=("PATH", "SHA256"))
    parser.add_argument("--evidence", nargs=2, action="append", default=[], metavar=("PATH", "SHA256"),
                        help="Additional hash-anchored audit JSON/JSONL (not admission decisions)")
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=0)
    parser.add_argument("--parse-timeout", type=float, default=45,
                        help="Hard per-file parser deadline; expired worker is terminated")
    args = parser.parse_args()
    if bool(args.manifest) == bool(args.reuse_manifest):
        parser.error("Choose --manifest input(s) or one --reuse-manifest")
    if args.reuse_manifest and args.limit:
        parser.error("Partial replay must rebuild the complete base view; --limit is forbidden")
    if args.limit < 0:
        parser.error("--limit must be non-negative")
    if not 0 < args.parse_timeout <= 300:
        parser.error("--parse-timeout must be in (0, 300]")
    print(asyncio.run(replay(args)))


if __name__ == "__main__":
    main()
