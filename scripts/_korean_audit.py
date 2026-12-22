"""Audit a single response independently of the historical quotation metrics."""
from __future__ import annotations

from collections import Counter
from datetime import datetime
import re

if __package__:
    from . import _decision_inputs as inputs
    from . import _korean_grounding as g
else:
    import _decision_inputs as inputs
    import _korean_grounding as g


def _same_counts(actual: dict, expected: dict) -> bool:
    return all(type(actual.get(k)) is int and actual[k] == v for k, v in expected.items())


_CONTRADICTORY_HINT = re.compile(
    r"\bcite\b.{0,40}\bas\s+(?:final\s+)?(?:proof|verified)\b|\bas\s+final\s+proof\b|\bconfirmed\s+fact\b"
)


def _handoff(result: dict, counts: Counter, problems: list[str]) -> None:
    hand = result["intent_diagnostics"]["caller_handoff"]
    sections, excerpts = result["sections"], result["unverified_excerpts"]
    expected = {k: counts[k] for k in ("weak_sections", "source_passages", "limited_text",
                                       "metadata_observation", "structured_record")}
    expected.update(unverified_excerpts=len(excerpts), held_pages=0, failed_urls=0,
                    candidate_metadata=len(result["candidates"]), unread_candidates=0)
    if not _same_counts(hand["evidence_counts"], expected):
        problems.append("handoff_counts")
    limits = result["limits"]
    if not _same_counts(hand, {"unverified_excerpts_count": len(excerpts),
                               "unverified_excerpts_returned": len(excerpts),
                               "unverified_excerpts_total": limits["unverified_excerpts_total"],
                               "unverified_excerpts_omitted_count":
                                   limits["unverified_excerpts_total"] - len(excerpts)}):
        problems.append("handoff_excerpt_counts")
    omitted = hand.get("omitted", {})
    for field in ("sections", "pages", "unverified_excerpts", "failed_urls", "rejected_pages"):
        if limits[field + "_total"] - len(result[field]) != omitted.get(field, 0):
            problems.append("handoff_omissions")
    if hand.get("verification_required") is not True or hand.get("semantic_truth_verified") is not False:
        problems.append("handoff_verification")
    hint = hand["action_hint"].lower()
    # Direct, unsaved HTML fixtures have no archive cursor or unread candidates.
    if (hand["next_if_needed"] not in {"disclose_limits", "clarify"}
            or not set(hand["suggested_next_tools"]) <= {"scrape_url", "research_web"}
            or hand.get("continue_content_sha256") or "read_archive" in hint
            or "as verified" in hint or _CONTRADICTORY_HINT.search(hint) or not hint.strip()
            or (bool(excerpts or counts["weak_sections"]) != ("leads only" in hint))
            or (hand["next_if_needed"] == "disclose_limits"
                and (bool(sections) == ("no sections delivered" in hint)
                     or "state the gaps" not in hint
                     or bool(counts["source_passages"]) != ("if supported" in hint)))):
        problems.append("handoff_advice")


def _provenance(record: dict, page: dict, url: str, raw_sha: str, body_sha: str) -> bool:
    cursor = record.get("continue")
    if cursor is not None and (cursor.get("reader") != "source_url" or cursor.get("url") != url
                               or type(cursor.get("offset")) is not int
                               or not 0 <= cursor["offset"] < page["total_chars"]):
        return False
    return (record["url"] == record["final_url"] == url
            and all(record.get(k, url) == url for k in ("requested_url", "response_url", "canonical_url"))
            and record["raw_sha256"] == raw_sha and record["content_sha256"] == body_sha
            and record["retrieved_at"] == page["retrieved_at"]
            and record["archive_saved"] is False and record.get("raw_original_stored", False) is False
            and not record.get("read_archive_hint")
            and record.get("semantic_truth_verified", False) is False)


def _read(case: dict, result: dict, body: str, problems: list[str]):
    page, = result["pages"]
    stamp = datetime.fromisoformat(page["retrieved_at"])
    if (stamp.tzinfo is None or not body.strip() or page["total_chars"] != len(body)
            or page["status"] != "read" or page["requested_url"] != case["url"]
            or page["raw_original_stored"] is not False or page["cached"] is not False
            or any(stamp != datetime.fromisoformat(t) for t in result.get("as_of", {}).values())
            or result["failed_urls"] or result.get("read_archive_hint")
            or (result.get("continue") or {}).get("reader") == "read_archive"):
        problems.append("invalid_page")
    alignment = page["intent_alignment"]
    levels = {"strong": "strong", "medium": "moderate", "weak": "weak_unverified", "mismatch": "mismatch"}
    if (alignment["semantic_truth_verified"] is not False or type(alignment["eligible"]) is not bool
            or levels.get(alignment["level"]) != alignment["support_level"]
            or result["intent_diagnostics"].get("semantic_truth_verified", False) is not False
            or not alignment["reason"] or result.get("semantic_truth_verified", False) is not False):
        problems.append("invalid_alignment")
    if (result["query"] != case["query"]
            or result["intent_diagnostics"]["query_plan"]["raw_query"] != case["query"]
            or result["intent_diagnostics"]["query_plan"]["exclude_terms"]
            != (case.get("exclude_terms") or [])):
        problems.append("wrong_query_or_conditions")
    sections = result["sections"]
    excerpts = result["unverified_excerpts"]
    limits = result["limits"]
    if result["status"] != ("ok" if sections else "no_relevant_sections"):
        problems.append("response_status")
    if (result["truncated"] is not False or limits["limits_reached"]
            or "response_byte_limit" in result.get("warnings", [])):
        problems.append("response_limits")
    if (limits["sections_total"] != len(sections) or any(
            candidate.get("url", case["url"]) != case["url"]
            or candidate.get("fetched", True) is not True
            or candidate.get("read_status", "captured") != "captured"
            for candidate in result["candidates"])):
        problems.append("inconsistent_read")
    if (not _same_counts(limits, {"pages_read": 1, "pages_returned": 1, "pages_total": 1,
                                  "failed_urls_total": 0, "sections_returned": len(sections),
                                  "unverified_excerpts_returned": len(excerpts)})
            or not _same_counts(page, {"sections_returned": len(sections)})
            or page["unverified_excerpt_included"] is not bool(excerpts)):
        problems.append("delivery_counts")
    if (sections and (not alignment["eligible"] or page.get("section_omission_reason"))
            or sections and result["rejected_pages"]
            or any(row["evidence_kind"] == "source_passages" for row in sections)
            and (page["evidence_kind"] != "source_passages" or page.get("content_kind") == "metadata_observation")
            or any(p["url"] != case["url"] or p.get("archive_saved") is not False
                   for p in result["rejected_pages"])):
        problems.append("ineligible_or_inconsistent_page")
    raw_sha, body_sha = g.digest(case["html"]), g.digest(body)
    if not all(_provenance(record, page, case["url"], raw_sha, body_sha)
               for record in [page, *sections, *excerpts]):
        problems.append("source_or_storage")
    return alignment


def _passage(row: dict, body: str, cap: int, excerpt: bool, parsed, query="", table_record=None) -> list:
    area = g.span(row["char_range"], body)
    a, b = area
    limit = 1200 if excerpt else cap
    if (b - a > limit or body[a:b] != row["text"] or not row["text"].strip()
            or row.get("text_sha256", g.digest(row["text"])) != g.digest(row["text"])):
        raise ValueError("passage_text_range_or_sha")
    labels = g.context(row, body, area, parsed, limit, query=query, record=table_record)
    if excerpt:
        if (row.get("semantic_truth_verified") is not False or row.get("quote_eligible")
                or row.get("support_level") not in {"weak_unverified", "unverified_lexical_gap"}):
            raise ValueError("excerpt_as_evidence")
    else:
        parent = g.span(row["section_char_range"], body)
        if (not g.covers(parent, area) or row["truncated"] is not (parent != area)
                or row["heading_path"] != g.headings(body, a) or not row["response_url"]
                or row["intent_alignment"].get("semantic_truth_verified", False) is not False):
            raise ValueError("parent_section")
        if ("section_text_sha256" in row
                and row["section_text_sha256"] != g.digest(body[slice(*parent)])):
            raise ValueError("parent_section_sha")
        if "sentence_char_range" in row and not g.covers(g.span(row["sentence_char_range"], body), area):
            raise ValueError("sentence_range")
        for ref in row.get("scope_evidence", []):
            start, end = g.span(ref["char_range"], body)
            if (ref["value"] != body[start:end]
                    or ref.get("kind") == "weekday" and ref["value"] not in {
                        "월요일", "화요일", "수요일", "목요일", "금요일", "토요일", "일요일"}
                    or "text_sha256" in ref and ref["text_sha256"] != g.digest(body[start:end])):
                raise ValueError("scope_label")
    return [area, *labels]


_UNRESOLVED = {
    "passage_condition_unbound", "table_condition_unbound", "work_condition_unbound",
    "decision_unassessed", "decision_section_unassessed", "decision_contradiction_unresolved",
    "refutation_sense_negation", "heading_only_match", "short_compound_only",
    "bare_meaning_unverified", "partial_meaning_support", "decision_claim_contradiction",
}


def _benign_info_forbidden(term: str, target: dict) -> bool:
    """Return True when a legacy forbidden phrase on an info row is the required useful denial."""
    if target["delivery"] != "info" or not target["required"]:
        return False
    if any(g.contains(d, term, exposure=True) for d in target["distractors"]):
        return False
    return any(
        g.contains(req, term, exposure=True) or g.contains(term, req, exposure=True)
        for req in target["required"]
    )


def _role(row, page):
    """A grade cannot override a restriction on the page or the passage."""
    kind = row["evidence_kind"]
    alignment = page["intent_alignment"]
    local = row["intent_alignment"]
    if kind in {"metadata_observation", "structured_record", "limited_text"}:
        return kind, False, False
    layers = (page, alignment, row, local)
    held = any(layer.get("eligible", True) is not True or layer.get("quote_eligible", True) is not True
               or layer.get("full_text", True) is not True or layer.get("navigation_only")
               or layer.get("unconfirmed_scope") or layer.get("quote_omission_reason")
               or layer.get("section_omission_reason") for layer in layers)
    unresolved = any(layer.get("reason") in _UNRESOLVED or any(layer.get(k) for k in _UNRESOLVED)
                     for layer in layers)
    eligible = not held and kind == page["evidence_kind"] == "source_passages"
    high = (local["level"] in {"strong", "medium"} and alignment["support_level"] in {"strong", "moderate"}
            and local["document_level"] == alignment["level"])
    supported = high and eligible and not unresolved
    return "source_passages" if supported else "weak_sections", eligible, high and not supported


def _distinct_ranges(ranges: list[tuple[int, int]]) -> int:
    """Count disjoint spans of this one captured version, independently of display order."""
    count = right = 0
    for a, b in sorted(ranges):
        if a >= right:
            count += 1
        right = max(right, b)
    return count


def _audit(case, result, body, cap, record, problems):
    record["status"] = result.get("status")
    record["content_sha256"] = g.digest(body)
    alignment = _read(case, result, body, problems)
    grade_page = result["pages"][0]
    if alignment.get("decision_unassessed") and "decision_alignment" in alignment:
        problems.append("stale_document_decision")
    if "previous_decision_alignment" in alignment:
        # This harness reads one HTML fixture with save_to_archive=False.
        # A claimed merge is outside its evidence, even with two plausible
        # hashes. Do not infer a promotion error from the marker alone.
        problems.append("merged_source_unverified")
        previous = alignment["previous_decision_alignment"]
        if (alignment.get("decision_unassessed") is True and "decision_alignment" not in alignment
                and previous.get("content_sha256") and previous["content_sha256"] != grade_page["content_sha256"]):
            grade_page = dict(grade_page, intent_alignment=dict(alignment, decision_unassessed=False))
            record["unverifiable_promotion"] = bool(
                result["intent_diagnostics"]["caller_handoff"]["evidence_counts"].get("source_passages"))
        else:
            problems.append("stale_document_decision")
    decision = inputs.projected_choices(alignment.get("decision_alignment") or {})
    target = record["target"]
    for key, field in (("direction", "request_direction"), ("stance", "claim_stance")):
        value = decision.get(field)
        record[key] = value
        record[key + "_ok"] = value == target[key] if value and target[key] else None
    claim_stance = decision.get("claim_stance")
    req_direction = decision.get("request_direction")
    for key in ("premise_stance", "requested_time_stance"):
        expected_val = target.get(key)
        record[key + "_ok"] = claim_stance == expected_val if claim_stance and expected_val else None
    record["stance_premise_time_split"] = bool(target.get("premise_stance") and target.get("requested_time_stance"))
    if req_direction == "refute_or_correct" and claim_stance == "supports" and target["stance"] == "contradicts":
        record["model_disagreement"] = True
    root = g.source_dom(case)
    parsed = g.tables(root, body)
    counts, seen, sources = Counter(), [], []
    restricted = False
    terms = list(dict.fromkeys([*case["must_include"], *target["required"]]))
    can_answer = target["delivery"] not in {"hold", "exclude"}
    for field in ("sections", "unverified_excerpts"):
        excerpt = field == "unverified_excerpts"
        for row in result[field]:
            kind, eligible, blocked = (field, False, False) if excerpt else _role(row, grade_page)
            restricted |= blocked
            if not excerpt and (row["intent_alignment"]["document_level"] != alignment["level"]
                                or row["intent_alignment"]["level"] not in {"strong", "medium", "weak"}):
                problems.append("inconsistent_level")
            counts[kind] += 1
            # Unsafe display text still counts as exposure, including a forged
            # table label. It cannot earn positive evidence credit below.
            texts = [row["text"], *(label["text"] for label in
                     row.get("table_evidence", {}).get("context", []) if "text" in label)]
            hit_terms = [term for term in case["forbidden"]
                         if any(g.contains(term, text, exposure=True) for text in texts)]
            hit = bool(hit_terms)
            harmful_hit = any(not _benign_info_forbidden(term, target) for term in hit_terms)
            benign_info_hit = hit and not harmful_hit
            other = any(g.contains(t, text, exposure=True) for t in target["distractors"] for text in texts)
            record["other_target_visible"] |= other
            record["forbidden_visible"] |= hit
            record["harmful_forbidden_visible"] |= harmful_hit
            record["useful_info_denial_overlap"] |= benign_info_hit
            record["weak_forbidden_visible"] |= hit and kind == "weak_sections"
            record["excerpt_forbidden_visible"] |= hit and excerpt
            record["excerpt_distractor_visible"] |= other and excerpt
            record["weak_exposure"] |= kind == "weak_sections" and (hit or other or not can_answer)
            record["harmful_weak_exposure"] |= kind == "weak_sections" and (harmful_hit or other or not can_answer)
            record["distractor_exposed"] |= other
            try:
                pieces = _passage(row, body, cap, excerpt, parsed, case["query"], alignment.get("table_record"))
                match = g.grounded(case, root, body, parsed, pieces, terms, row.get("table_evidence"))
            except ValueError as error:
                problems.append(str(error))
                record["unverifiable_promotion"] |= kind == "source_passages"
                continue
            seen.append(pieces[0])
            record["unbound_candidate"] |= bool(
                not match and case["must_include"]
                and all(g.contains(t, row["text"]) for t in case["must_include"])
            )
            record["bound_match"] |= eligible and can_answer and match
            record["counterevidence_visible"] |= bool(target["required"]) and match and not can_answer
            if kind == "source_passages":
                sources.append(pieces[0])
                record["wrong_promotion"] |= not can_answer or not match
                # A model can itself be wrong. Keep disagreement distinct
                # from the reviewed answer and explicit unresolved holds.
                record["model_disagreement"] |= (
                    (req_direction == "support_claim"
                     and claim_stance in {"contradicts", "inconclusive", "not_applicable"})
                    or (req_direction == "refute_or_correct" and claim_stance == "supports")
                )
                record["supported_match"] |= (can_answer and match and target["direction"] == "support_claim"
                                              and target["stance"] == "supports")
            if not match and (
                (target["delivery"] == "qualified" and any(g.contains(t, row["text"]) for t in case["must_include"]))
                or (target["delivery"] == "quote" and row.get("truncated") and (
                    (target["required"] and all(g.contains(t, row["text"]) for t in target["required"]))
                    or (case["must_include"] and all(g.contains(t, row["text"]) for t in case["must_include"]))
                ))
            ):
                record["qualification_omitted"] = True
    if len(set(seen)) != len(seen):
        problems.append("duplicate_passage")
    if _distinct_ranges(seen) < len(set(seen)):
        problems.append("overlapping_passages")
    # Handoff counts describe visible items. Independent evidence credit
    # additionally requires valid provenance and non-overlapping ranges.
    record["visible_sections"] = len(result["sections"])
    reported = result["intent_diagnostics"]["caller_handoff"]["evidence_counts"]["source_passages"]
    record["reported_source_passages"] = reported if type(reported) is int and reported >= 0 else 0
    if record["reported_source_passages"] > counts["source_passages"]:
        record["wrong_promotion"] = True
        problems.append("restricted_promotion" if restricted else "overreported_promotion")
    record["distinct_source_ranges"] = _distinct_ranges(sources)
    record["source_passages"] = record["distinct_source_ranges"]
    record["weak_sections"] = counts["weak_sections"]
    record["excerpt_count"] = counts["unverified_excerpts"]
    record["hold_empty"] = bool(not can_answer and not seen)
    record["correction_retained"] = target["correction_expected"] and record["bound_match"]
    record["delivery_ok"] = (
        record["bound_match"] and not record["other_target_visible"] and not record["harmful_forbidden_visible"]
        if can_answer else
        not (record["forbidden_visible"] or record["other_target_visible"]
             or target["delivery"] == "exclude" and seen)
    )
    record["delivery_ok"] &= not record["wrong_promotion"]
    _handoff(result, counts, problems)


def inspect(case: dict, result: dict, body: str, cap: int, *, rubric_path=None) -> dict:
    """Keep diagnostics even when a partial or malformed response is unscorable."""
    problems = []
    record = dict.fromkeys(("weak_exposure", "harmful_weak_exposure", "forbidden_visible",
                            "harmful_forbidden_visible", "useful_info_denial_overlap",
                            "weak_forbidden_visible", "unbound_candidate", "distractor_exposed",
                            "excerpt_forbidden_visible", "excerpt_distractor_visible",
                            "other_target_visible", "bound_match", "hold_empty",
                            "qualification_omitted", "counterevidence_visible", "wrong_promotion",
                            "unverifiable_promotion", "model_disagreement", "stance_premise_time_split",
                            "supported_match", "correction_retained", "delivery_ok"), False)
    record.update(target=g.target(case, rubric_path=rubric_path), problems=problems)
    try:
        _audit(case, result, body, cap, record, problems)
    except (KeyError, TypeError, ValueError, IndexError, AttributeError):
        problems.append("malformed_response")
        # A small response budget can remove even the page. Missing source
        # metadata prevents quotation credit, but the caller still sees advice.
        if isinstance(result, dict) and result.get("sections") == []:
            try:
                _handoff(result, Counter(), problems)
            except (KeyError, TypeError, ValueError, IndexError, AttributeError):
                problems.append("malformed_handoff")
    if problems:
        record["problems"] = list(dict.fromkeys(problems))
        record.update(delivery_ok=False, supported_match=False, correction_retained=False)
        if "source_passages" in record:
            record["source_passages"] = 0
    return record


def summarize(rows: list[dict]) -> dict:
    audits = [r["audit"] for r in rows if r.get("audit")]
    targets = [r["audit"]["target"] for r in rows]
    valid = [r["audit"] for r in rows if r["execution"] == "ok"]
    checked = [a for a in audits if "source_passages" in a]
    metrics = {
        "expected": len(rows),
        "valid": len(valid),
        "reviewed": sum(t["reviewed"] for t in targets),
        "reviewed_delivery_ok": sum(a["delivery_ok"] for a in valid if a["target"]["reviewed"]),
        "stance_deferred": sum(t["stance_deferred"] for t in targets),
        "policy_excluded": sum(t["delivery"] == "exclude" for t in targets),
        "execution": dict(Counter(r["execution"] for r in rows)),
        "problems": dict(Counter(p for a in audits for p in set(a["problems"]))),
        "correction_expected": sum(t["correction_expected"] for t in targets),
        "delivery_ok": sum(a["delivery_ok"] for a in valid),
        "correction_retained": sum(a["correction_retained"] for a in valid),
        "correction_without_distractor": sum(a["correction_retained"] and not a["other_target_visible"]
                                            for a in valid),
        "bound_matches": sum(a["bound_match"] for a in valid),
        "supported_matches": sum(a["supported_match"] for a in valid),
        "unreviewed_promoted_cases": sum(bool(a["source_passages"]) for a in valid
                                         if not a["target"]["reviewed"]),
        "visible_checked": len(checked),
        "wrong_promotion_ids": [r["id"] for r in rows if r["audit"].get("wrong_promotion")],
    }
    # Report visible harms even in a partially delivered response. Such a row
    # cannot receive successful retrieval, abstention, or correction credit.
    for key in ("weak_exposure", "harmful_weak_exposure", "wrong_promotion", "unverifiable_promotion",
                "model_disagreement", "unbound_candidate", "qualification_omitted",
                "other_target_visible", "distractor_exposed", "counterevidence_visible",
                "forbidden_visible", "harmful_forbidden_visible", "useful_info_denial_overlap",
                "weak_forbidden_visible", "excerpt_forbidden_visible", "excerpt_distractor_visible",
                "hold_empty", "visible_sections", "reported_source_passages",
                "distinct_source_ranges", "source_passages", "weak_sections", "excerpt_count"):
        metrics[key] = sum(a.get(key, 0) for a in checked)
    sp = metrics["source_passages"]
    wrong_sp = sum(a.get("source_passages", 0) for a in checked if a.get("wrong_promotion"))
    direct_correct = sp - wrong_sp if sp else 0
    metrics["direct_evidence_denominator"] = sp
    metrics["direct_evidence_correct"] = direct_correct if sp else 0
    metrics["direct_evidence_precision"] = round(direct_correct / sp, 4) if sp else None
    metrics["direct_evidence_precision_status"] = "measured" if sp else "미측정"
    metrics["wrong_promotion_rate"] = round(wrong_sp / sp, 4) if sp else None
    metrics["wrong_promotion_rate_status"] = "measured" if sp else "미측정"
    for key in ("direction", "stance", "premise_stance", "requested_time_stance"):
        scored = [a for a in valid if a.get(key + "_ok") is not None]
        metrics[key + "_expected"] = sum(bool(t.get(key)) for t in targets)
        metrics[key + "_scored"] = len(scored)
        metrics[key + "_correct"] = sum(a[key + "_ok"] for a in scored)
    return metrics
