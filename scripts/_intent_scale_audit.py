"""Integrity checks for the local intent-scale fixtures and optional model calls.

This benchmark labels whole documents. It supplies no passage, table, stance or
condition-specific semantic gold. Invalid source bindings never earn credit.
"""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import datetime
from hashlib import sha256
import json
import math
import re

if __package__:
    from . import _decision_inputs as inputs
    from . import _intent_scale_decisions as decisions
else:
    import _decision_inputs as inputs
    import _intent_scale_decisions as decisions

DecisionObserver = decisions.DecisionObserver
LABELS = ("relevant", "irrelevant", "ambiguous")
HINTS = ("context", "must_include", "exclude_terms", "entity_type")
OPTIONS = (*HINTS, "max_pages", "max_sections", "max_chars_per_section", "sources", "language")
CONDITIONS = ("default", "host_hint")
STAGES = decisions.STAGES
_UNRESOLVED = {
    "passage_condition_unbound", "table_condition_unbound", "work_condition_unbound",
    "decision_contradiction_unresolved", "decision_unassessed", "decision_section_unassessed",
}
_ROLES = ("source_passages", "limited_text", "structured_record", "metadata_observation", "weak_sections")


def section_probability(row):
    """Share the same projection with the optional per-section report."""
    local = row.get("intent_alignment", {})
    value = inputs.projected_number(local.get("decision_probability"))
    if value is None and "decision_probability" in local:
        return {"decision_probability": None, "invalid_probability": True}
    return {"decision_probability": value}


class InvalidFixture(ValueError):
    """Static diagnostic safe to include in the CLI report."""


def fingerprint(value) -> str:
    return sha256(json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()).hexdigest()


def query_plan(query, args):
    from local_crawler.query_intent import build_query_plan

    return build_query_plan(query, **{k: args[k] for k in HINTS if k in args}).as_dict()


def validate_queries(queries, validate_urls):
    """Check even filtered-out inputs before enabling model access."""
    ids = set()
    if not isinstance(queries, list) or not queries:
        raise InvalidFixture("empty query list")
    for query in queries:
        qid = query["id"]
        if not isinstance(qid, str) or not qid.strip() or qid != qid.strip() or qid in ids:
            raise InvalidFixture("invalid or duplicate query ID")
        ids.add(qid)
        candidates = query["candidates"]
        if not isinstance(candidates, list) or not candidates:
            raise InvalidFixture("empty candidate list")
        validate_urls(candidates, case_id=qid)
        if any(not isinstance(query.get(k), str) or not query[k].strip()
               for k in ("query", "genre", "stratum")):
            raise InvalidFixture("invalid query metadata")
        for doc in candidates:
            if doc.get("label") not in LABELS:
                raise InvalidFixture("invalid document label")
            if not isinstance(doc.get("title"), str) or not doc["title"].strip():
                raise InvalidFixture("missing document title")
            if "json_record" not in doc and (
                not isinstance(doc.get("markdown"), str) or not doc["markdown"].strip()
            ):
                raise InvalidFixture("missing fixture body")
            for key, value in doc.items():
                if key.startswith("hard_constraint") and (type(value) is not bool or key not in {
                    "hard_constraint", "hard_constraint_default", "hard_constraint_host_hint"
                }):
                    raise InvalidFixture("invalid exclusion")
        if "default_args" not in query or any(
            k.endswith("_args") and k.removesuffix("_args") not in CONDITIONS for k in query
        ):
            raise InvalidFixture("unknown or missing evaluation condition")
        for condition in CONDITIONS:
            if condition + "_args" not in query:
                continue
            args = query[condition + "_args"]
            if not isinstance(args, dict) or args.keys() - set(OPTIONS):
                raise InvalidFixture("invalid evaluation options")
            for field, lo, hi in (("max_pages", 1, 5), ("max_sections", 1, 10),
                                  ("max_chars_per_section", 500, 10000)):
                if field in args and (type(args[field]) is not int or not lo <= args[field] <= hi):
                    raise InvalidFixture("invalid evaluation limits")
            sources = args.get("sources", ["web"])
            if (not isinstance(sources, list) or not sources or len(set(sources)) != len(sources)
                    or not set(sources) <= {"web", "met", "primary_sources"}):
                raise InvalidFixture("invalid fixture sources")
            for doc in candidates:
                engine = doc.get("source_engine", "web")
                source = "primary_sources" if engine in {"internetarchive", "loc"} else engine
                if source not in sources or (engine == "met" and "objectID" not in doc.get("json_record", {})):
                    raise InvalidFixture("fixture source mismatch")
            query_plan(query["query"], args)


def _range(value, length):
    return (isinstance(value, list) and len(value) == 2 and all(type(i) is int for i in value)
            and 0 <= value[0] < value[1] <= length)


def _span_matches(item, body, limit):
    span = item.get("char_range")
    outer = item.get("section_char_range", span)
    if (not _range(span, len(body)) or not _range(outer, len(body))
            or not outer[0] <= span[0] < span[1] <= outer[1] or span[1] - span[0] > limit):
        return False
    if "heading_path" in item:
        headings = {}
        for match in re.finditer(r"(?m)^(#{1,6})[ \t]+(.+)$", body):
            if match.start() > span[0]:
                break
            depth = len(match[1])
            headings = {k: v for k, v in headings.items() if k < depth}
            headings[depth] = match[2].strip()
        if item["heading_path"] != list(headings.values()):
            return False
    text = body[slice(*span)]
    # The scale fixtures provide plain prose and records only. A supplied
    # table/label is unsupported, even if its text occurs elsewhere on the page.
    return (bool(text.strip()) and item.get("text") == text
            and ("text_sha256" not in item or item["text_sha256"] == sha256(text.encode()).hexdigest())
            and "table_evidence" not in item
            and item.get("table_structure", "source_extraction") == "source_extraction")


def _source_matches(row, key, digest, raw, stamp, *, required):
    from local_crawler.network import normalize_url

    for field in ("url", "final_url", "response_url", "requested_url", "canonical_url"):
        if field in row and normalize_url(row[field]) != key:
            return False
    for field, expected in (("content_sha256", digest), ("raw_sha256", raw), ("retrieved_at", stamp)):
        if (required or field in row) and (not expected or row.get(field) != expected):
            return False
    return row.get("semantic_truth_verified", False) is False


def _eligible(row):
    return (row.get("quote_eligible", True) is True
            and row.get("navigation_only", False) is False and not row.get("quote_omission_reason")
            and row.get("intent_alignment", {}).get("navigation_only", False) is False
            and row.get("intent_alignment", {}).get("semantic_truth_verified", False) is False)


def _indexed(rows):
    from local_crawler.network import normalize_url

    grouped = defaultdict(list)
    for row in rows:
        grouped[normalize_url(row["url"])].append(row)
    return grouped


def _archive_matches(row, saved, digest, strict):
    if row.get("archive_saved") is not saved:
        return False
    hint = row.get("read_archive_hint")
    span = row.get("char_range", [0, 0])
    if hint is not None or strict and saved:
        if (not saved or not isinstance(hint, dict) or hint.get("expected_content_sha256") != digest
                or hint.get("url") != row["url"] or not isinstance(span, list) or len(span) != 2
                or type(hint.get("offset")) is not int or hint.get("offset") != span[0]
                or type(hint.get("max_chars", 12000)) is not int
                or not 100 <= hint.get("max_chars", 12000) <= 40000):
            return False
    cursor = row.get("continue") or {}
    return (cursor.get("reader") != "read_archive"
            or saved and cursor.get("url") == row["url"] and cursor.get("expected_content_sha256") == digest
            and isinstance(span, list) and len(span) == 2 and cursor.get("offset") == span[1])


def _source_check(candidate, body, captured, raw):
    """Compare with the input blocks of this fixture generator, before HTML extraction."""
    if not captured:
        return "not_read"
    if "json_record" in candidate:
        return "structured_record_unassessed"
    if "structured_metadata" not in candidate:
        return "markdown_match" if sha256(body.encode()).hexdigest() == raw else "mismatch"
    blocks = []
    for block in candidate["markdown"].split("\n\n"):
        text = block.strip()
        if text:
            blocks.append(re.sub(r"^(#{1,2}) +", r"\1 ", text))
    expected = "\n\n".join(blocks)
    # The generated prose contains no Markdown formatting. De-escape only
    # punctuation quoted by the HTML-to-Markdown representation (e.g. 4\~6).
    if body == expected or re.sub(r"\\([~*_\[\]#<>|])", r"\1", body) == expected:
        return "html_text_match"
    return "mismatch"


def inspect_documents(candidates, condition, args, captures, sections, excerpts, pages, archived_urls,
                      *, raw_hashes=None, archive_versions=None):
    """Keep the raw URL spelling for legacy scores. Bind all evidence by product identity."""
    from local_crawler.network import normalize_url

    expected = _indexed(candidates)
    if len(expected) != len(candidates) or any(c.get("label") not in LABELS for c in candidates):
        raise ValueError("invalid label or duplicate candidate")
    if condition not in CONDITIONS:
        raise ValueError("unknown condition")
    strict = raw_hashes is not None
    cap, page = _indexed(captures), _indexed(pages)
    sec, exc = _indexed(sections), _indexed(excerpts)
    archived = {normalize_url(url): url for url in archived_urls}
    errors = Counter()
    errors["offset_sha_errors"] += len((set(cap) | set(page) | set(sec) | set(exc)) - set(expected))
    errors["archive_truthfulness_errors"] += len(set(archived) - (set(page) & set(expected)))
    errors["archive_truthfulness_errors"] += len(archived_urls) - len(archived)
    docs = []
    for key, (candidate,) in expected.items():
        problems = []
        capture = (cap[key] or [{}])[0]
        pg = (page[key] or [{}])[0]
        meta = capture.get("devdocs", {})
        body = capture.get("markdown", "")
        digest = sha256(body.encode()).hexdigest() if body else None
        raw = (raw_hashes or {}).get(key, meta.get("raw_sha256", capture.get("raw_sha256")))
        stamp = meta.get("retrieved_at", capture.get("retrieved_at"))
        saved = key in archived
        source = _source_check(candidate, body, bool(capture), raw) if strict else "not_checked"
        rows = [*page[key], *sec[key], *exc[key]]
        withdrawn = (saved and pg.get("archive_write_acknowledged") is True
                     and pg.get("archive_issue") == "archive_link_unavailable"
                     and bool(pg.get("archive_link_reason"))
                     and all(r.get("archive_saved") is False and not r.get("read_archive_hint")
                             and not r.get("continue") for r in rows))
        hard = candidate.get("hard_constraint_" + condition, candidate.get("hard_constraint", False))
        if type(hard) is not bool:
            raise ValueError("invalid exclusion")
        if hard and (sec[key] or exc[key] or saved):
            problems.append("excluded_document_exposed")
            errors["hard_constraint_leak_errors"] += 1
        if sec[key] and exc[key]:
            problems.append("section_excerpt_overlap")
            errors["section_excerpt_overlap_errors"] += 1
        if saved and archive_versions is not None and archive_versions.get(key) != (digest, raw):
            problems.append("archive_version")
            errors["archive_truthfulness_errors"] += 1
        for row in rows:
            if not _archive_matches(row, saved and not withdrawn, digest, strict):
                problems.append("archive_claim")
                errors["archive_truthfulness_errors"] += 1
        if pg.get("archive_write_acknowledged") and not withdrawn:
            problems.append("archive_claim")
            errors["archive_truthfulness_errors"] += 1

        read = False
        if cap[key] or page[key]:
            read = (len(cap[key]) == len(page[key]) == 1 and bool(body.strip())
                    and pg.get("status") in {"read", "record_read"}
                    and pg.get("total_chars", len(body)) == len(body)
                    and _source_matches(capture, key, digest, raw, stamp, required=False)
                    and _source_matches(meta, key, digest, raw, stamp, required=strict)
                    and _source_matches(pg, key, digest, raw, stamp, required=strict)
                    and pg.get("intent_alignment", {}).get("semantic_truth_verified", False) is False)
            if strict:
                read = (read and pg.get("cached") is False
                        and {"requested_url", "final_url", "total_chars"} <= pg.keys()
                        and type(pg["total_chars"]) is int
                        and pg.get("representation") == meta.get("representation")
                        and source != "mismatch"
                        and datetime.fromisoformat(stamp).tzinfo is not None)
                if (type(pg.get("sections_returned")) is not int or pg["sections_returned"] != len(sec[key])
                        or pg.get("unverified_excerpt_included") is not bool(exc[key])):
                    problems.append("passage_count")
                    errors["offset_sha_errors"] += 1
            if not read:
                problems.append("missing_duplicate_or_invalid_read")
                errors["offset_sha_errors"] += 1
        for field, rows, limit in (("section", sec[key], args.get("max_chars_per_section", 3500)),
                                   ("excerpt", exc[key], 1200)):
            seen = set()
            for row in rows:
                valid = (read and _span_matches(row, body, limit)
                         and row.get("content_sha256") == digest
                         and _source_matches(row, key, digest, raw, stamp, required=strict)
                         and _eligible(row) and _eligible(pg))
                if valid and strict:
                    valid = (row.get("final_url") == pg["final_url"]
                             and row.get("evidence_kind") == pg.get("evidence_kind"))
                    if field == "section":
                        valid = (valid and {"section_char_range", "heading_path"} <= row.keys()
                                 and pg["intent_alignment"].get("eligible") is True
                                 and row["intent_alignment"].get("eligible", True) is True
                                 and not pg.get("section_omission_reason")
                                 and row["intent_alignment"].get("level") in {"weak", "medium", "strong"}
                                 and row["intent_alignment"].get("document_level") == pg["intent_alignment"]["level"])
                    else:
                        valid = valid and row.get("semantic_truth_verified") is False
                if valid:
                    span = tuple(row["char_range"])
                    valid = span not in seen
                    seen.add(span)
                if not valid:
                    problems.append("invalid_or_duplicate_" + field)
                    errors["offset_sha_errors"] += 1

        alignment = pg.get("intent_alignment", {})
        doc = {"url": candidate["url"], "normalized_url": key, "label": candidate["label"],
               "source_check": source, "_withdrawn": withdrawn,
               "hard_constraint": hard, "raw_sha256": raw, "content_sha256": digest,
               "page_status": pg.get("status"), "problems": problems,
               "page_level": alignment.get("level"), "page_reason": alignment.get("reason"),
               "unverified_excerpt_count": len(exc[key]),
               "section_decisions": [
                   {"char_range": r.get("char_range"), **section_probability(r)}
                   for r in sec[key] if _range(r.get("char_range"), len(body))
               ],
               "section_levels": [r.get("intent_alignment", {}).get("level") for r in sec[key]]}
        if pg.get("content_sha256") and pg["content_sha256"] != digest:
            # Do not replace the captured fixture, its labels or its archive
            # checks with an unverified post-save body.
            doc["returned_content_sha256"] = pg["content_sha256"]
        if alignment.get("decision_unassessed"):
            doc["decision_unassessed"] = True
        for field, name in (("decision_alignment", "decision"),
                            ("previous_decision_alignment", "previous_decision")):
            if field in alignment:
                decision = alignment[field]
                doc[name] = inputs.projected_choices(decision) | {
                    k: inputs.projected_number(decision[k], limit)
                    for k, limit in inputs.DECISION_LIMITS.items() if k in decision
                }
                if "content_sha256" in decision:
                    doc[name]["content_sha256"] = decision["content_sha256"]
        for mode in ("normalized", "legacy_exact"):
            def present(rows):
                return any(mode == "normalized" or r["url"] == candidate["url"] for r in rows)

            doc[mode] = {
                "read": read and present(page[key]),
                "section": not problems and present(sec[key]),
                "unverified_excerpt": not problems and present(exc[key]),
                "archived": saved and (mode == "normalized" or candidate["url"] == archived[key]),
            }
        docs.append(doc)
    return docs, errors


def _restricted(*layers):
    # A hold may be attached to the page, the passage or either alignment.
    return any(
        layer.get("reason") in _UNRESOLVED or any(layer.get(k) for k in _UNRESOLVED)
        or layer.get("eligible", True) is not True or layer.get("quote_eligible", True) is not True
        or layer.get("full_text", True) is not True or layer.get("navigation_only")
        or layer.get("unconfirmed_scope") or layer.get("quote_omission_reason")
        or layer.get("section_omission_reason")
        for layer in layers
    )


def _handoff(result, handoff, documents, failures):
    """Classify what the caller sees, without counting a strong page as a strong quote."""
    pages = {p["url"]: p for p in result["pages"]}
    grades = {"strong": "strong", "medium": "moderate", "weak": "weak_unverified",
              "mismatch": "mismatch"}
    expected = Counter()
    displayed = Counter()
    observed = {d["normalized_url"]: d for d in documents}
    for document in documents:
        document["section_roles"] = []
        document["restricted_sections"] = 0
    for pg in pages.values():
        a = pg["intent_alignment"]
        if (a.get("support_level") != grades.get(a.get("level"))
                or a.get("eligible") is not (a.get("level") in {"strong", "medium", "weak"})
                or a.get("semantic_truth_verified") is not False
                or a.get("decision_unassessed") and (
                    "decision_alignment" in a or a.get("reason") == "decision_semantic_alignment")):
            failures.append("page_grade")
        if pg.get("evidence_kind") == "source_passages" and (
                pg.get("full_text") is False or pg.get("content_kind") == "metadata_observation"):
            failures.append("page_role")
    for row in result["sections"]:
        pg = pages.get(row["url"], {})
        doc = pg.get("intent_alignment", {})
        local = row.get("intent_alignment", {})
        kind = row.get("evidence_kind")
        bound = observed.get(row["url"])
        unverified_revision = False
        if (bound and doc.get("decision_unassessed") is True and "decision_alignment" not in doc
                and doc.get("reason") != "decision_semantic_alignment"):
            prior = doc.get("previous_decision_alignment") or {}
            if prior:
                # Retire the previous verdict. Compare the visible handoff
                # against local grades even if the revision cannot earn credit.
                doc = dict(doc, decision_unassessed=False)
                unverified_revision = not (
                    pg.get("archive_saved") and "choice" in prior and "score" in prior
                    and decisions.verified_revision(bound.get("revision"), prior.get("content_sha256"),
                                                    pg["content_sha256"], pg["raw_sha256"]))
                if unverified_revision:
                    failures.append("merged_source_unverified")
                if "decision_unassessed" not in handoff.get("reasons", []):
                    failures.append("missing_revision_notice")
        held = kind == "source_passages" and _restricted(pg, doc, row, local)
        if not bound or (bound["problems"] and not unverified_revision) or kind != pg.get("evidence_kind"):
            kind = "invalid_sections"
        elif kind not in {"structured_record", "metadata_observation"} and (
                kind not in {"source_passages", "limited_text"} or held
                or doc.get("support_level") not in {"strong", "moderate"}
                or local.get("level") not in {"medium", "strong"}
                or local.get("document_level") not in {"medium", "strong"}
                or not _eligible(row) or not _eligible(pg)):
            kind = "weak_sections"
        displayed[kind] += 1
        if unverified_revision:
            kind = "invalid_sections"
        if bound is not None:
            bound["section_roles"].append(kind)
            bound["restricted_sections"] += int(held)
        expected[kind] += 1
    if any(r.get("quote_eligible") or r.get("support_level") not in {
        "unverified_lexical_gap", "weak_unverified",
    } for r in result["unverified_excerpts"]):
        failures.append("excerpt_grade")
    expected.update(unverified_excerpts=len(result["unverified_excerpts"]),
                    candidate_metadata=len(result["candidates"]),
                    unread_candidates=sum(not c.get("read_attempted") for c in result["candidates"]),
                    failed_urls=len(result["failed_urls"]))
    counts = handoff["evidence_counts"]
    fields = (*_ROLES, "unverified_excerpts", "candidate_metadata", "unread_candidates", "failed_urls", "held_pages")
    if any(type(counts.get(k)) is not int or counts[k] != (displayed[k] if k in _ROLES else expected[k])
           for k in fields):
        failures.append("handoff_counts")
    hint = handoff.get("action_hint", "").lower()
    if (not hint.strip() or "as proven" in hint or "as verified" in hint
            or (displayed["weak_sections"] or expected["unverified_excerpts"]) and "leads only" not in hint):
        failures.append("handoff_advice")
    source_labels = Counter(d["label"] for d in documents if "source_passages" in d["section_roles"])
    return {
        "visible_sections": len(result["sections"]),
        **{k: expected[k] for k in (*_ROLES, "invalid_sections", "unverified_excerpts")},
        "restricted_sections": sum(d["restricted_sections"] for d in documents),
        **{label + "_source_documents": source_labels[label] for label in LABELS},
    }


def check_response(query, args, result, documents, fetches):
    """An intentional hold or selection limit is not a failed acquisition."""
    from local_crawler.network import normalize_url

    failures = []
    plan = query_plan(query, args)
    diagnostics = result["intent_diagnostics"]
    limits = result["limits"]
    if not all(isinstance(row.get("status"), str) for row in result["failed_urls"]):
        raise ValueError("missing read failure status")
    if (result.get("query") != query or diagnostics["query_plan"] != plan
            or result["routing"]["sources_requested"] != args.get("sources", ["web"])
            or result["routing"]["language_hint"] != args.get("language")
            or limits.get("max_pages") != args.get("max_pages", 4)
            or limits.get("max_sections") != args.get("max_sections", 6)):
        failures.append("wrong_query_or_condition")
    if (result["status"] not in {"ok", "partial", "records_read", "no_aligned_candidates",
                                 "no_relevant_sections"} or not result["pages"]
            or result["failed_urls"] or result["discovery"]["completeness"] != "complete"):
        failures.append("read_or_discovery_failure")
    if (result["status"] == "ok" and not result["sections"]
            or result["status"] == "records_read" and not any(
                p.get("evidence_kind") == "structured_record" for p in result["pages"])
            or result["status"] in {"no_aligned_candidates", "no_relevant_sections"} and result["sections"]):
        failures.append("inconsistent_status")
    stamps = [p["retrieved_at"] for p in result["pages"]]
    if stamps and result.get("as_of") != {"earliest": min(stamps), "latest": max(stamps)}:
        failures.append("wrong_capture_time")
    if (set(limits["limits_reached"]) - {"unverified_excerpt_limit", "page_selection_limit"}
            or result.get("truncated") is not bool(limits["limits_reached"])
            or "response_byte_limit" in result["warnings"]):
        failures.append("timeout_or_truncation")
    if any(p.get("archive_issue") for p in result["pages"]) or "archive_link_unavailable" in result["warnings"]:
        failures.append("archive_issue")
    if (any(limits.get(k + "_returned") != len(result[k])
            for k in ("pages", "sections", "unverified_excerpts"))
            or any(limits.get(k + "_total") != len(result[k])
                   for k in ("pages", "sections", "failed_urls", "rejected_pages"))
            or limits.get("pages_read") != len(result["pages"])
            or limits.get("candidate_reads") != len(fetches)
            or len(result["sections"]) > args.get("max_sections", 6)
            or len(result["pages"]) > args.get("max_pages", 4)):
        failures.append("delivery_counts")
    handoff = diagnostics["caller_handoff"]
    if (handoff.get("semantic_truth_verified") is not False or handoff.get("verification_required") is not True
            or result.get("semantic_truth_verified", False) is not False
            or diagnostics.get("semantic_truth_verified", False) is not False):
        failures.append("verification_claim")
    evidence = _handoff(result, handoff, documents, failures)
    candidates = _indexed(result["candidates"])
    if set(candidates) != {d["normalized_url"] for d in documents} or any(len(v) != 1 for v in candidates.values()):
        failures.append("candidate_set")
    observed = Counter(map(normalize_url, fetches))
    if observed != Counter(d["normalized_url"] for d in documents if d["normalized"]["read"]):
        failures.append("fetch_set")
    for doc in documents:
        candidate = (candidates.get(doc["normalized_url"]) or [{}])[0]
        doc["read_status"] = candidate.get("read_status")
        doc["selection_reason"] = candidate.get("selection_reason")
        alignment = candidate.get("intent_alignment", {})
        if "decision_score" in alignment:
            doc["candidate_score"] = inputs.projected_number(alignment["decision_score"], 3)
            doc["candidate_confidence"] = inputs.projected_number(alignment.get("decision_confidence"))
        if (candidate.get("fetched") is not doc["normalized"]["read"]
                or doc["normalized"]["read"] and doc["read_status"] != "captured"):
            failures.append("read_status")
    if any(d["problems"] for d in documents):
        failures.append("document_integrity")
    return list(dict.fromkeys(failures)), evidence


def evidence_matches(case):
    """Verify passage counts separately from the distinct documents supplying them."""
    docs, evidence = case["documents"], case["evidence"]
    roles = Counter(role for doc in docs for role in doc["section_roles"])
    if any(len(d["section_levels"]) != len(d["section_roles"]) for d in docs):
        return False
    measured = {
        "visible_sections": roles.total(),
        "unverified_excerpts": sum(d["unverified_excerpt_count"] for d in docs),
        "restricted_sections": sum(d["restricted_sections"] for d in docs),
        **{role: roles[role] for role in (*_ROLES, "invalid_sections")},
        **{label + "_source_documents": sum(d["label"] == label and "source_passages" in d["section_roles"]
                                           for d in docs) for label in LABELS},
    }
    return all(type(evidence.get(k)) is int and evidence[k] == v for k, v in measured.items())


def receipt_counts(candidates, case, mode):
    """Count distinct observed URLs against fixture labels, without using the score function."""
    from local_crawler.network import normalize_url

    key = normalize_url if mode == "normalized" else str
    labels = {label: {key(c["url"]) for c in candidates if c["label"] == label} for label in LABELS}
    invalid = {key(d["url"]) for d in case["documents"] if d["problems"]}
    read = set(map(key, case["read_urls"]))
    sections = set(map(key, case["section_urls"])) - invalid
    excerpts = set(map(key, case["unverified_excerpt_urls"])) - invalid
    stored = set(map(key, case["archived_urls"]))
    for doc in case["documents"]:
        url = key(doc["url"])
        flags = doc[mode]
        if (flags.get("read") is not (url in read) or flags.get("section") is not (url in sections)
                or flags.get("unverified_excerpt") is not (url in excerpts)
                or flags.get("archived") is not (url in stored)):
            return None
    multi = len(case["call_args"].get("sources", ["web"])) > 1
    secondary = {key(c["url"]) for c in candidates if c.get("source_engine", "web") != "web"}
    return {
        "queries_evaluated": 1, "docs_total": len(candidates),
        **{label + "_total": len(urls) for label, urls in labels.items()},
        **{label + "_in_sections": len(urls & sections) for label, urls in labels.items()},
        "relevant_read": len(labels["relevant"] & read),
        "relevant_in_unverified_only": len(labels["relevant"] & (excerpts - sections)),
        "irrelevant_in_unverified": len(labels["irrelevant"] & excerpts),
        "irrelevant_auto_archived": len(labels["irrelevant"] & stored),
        "ambiguous_auto_archived": len(labels["ambiguous"] & stored),
        "multi_provider_queries": int(multi),
        "multi_provider_secondary_read": int(multi and bool(secondary & read)),
        **case["observed_errors"],
    }


def checked_rates(counts):
    """Independently check the public aliases, including the historical empty denominator."""
    result = dict(counts)
    for label, alias in (("relevant", "section_recall"), ("irrelevant", "off_sense_intrusion_rate")):
        name = label + "_doc_condition_section_presence"
        hits, total = counts[label + "_in_sections"], counts[label + "_total"]
        result[name] = hits
        result[alias] = result[name + "_rate"] = round(hits / total, 4) if total else 0.0
    multi = counts["multi_provider_queries"]
    result["multi_provider_secondary_read_rate"] = (
        round(counts["multi_provider_secondary_read"] / multi, 4) if multi else None
    )
    return result


def number(value):
    try:
        return type(value) in (int, float) and value >= 0 and math.isfinite(value)
    except OverflowError:
        return False
