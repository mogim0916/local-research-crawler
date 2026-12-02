"""Offline accounting of known representations and coverage in a corpus snapshot."""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from datetime import datetime

from .providers.crossref import canonical_doi


_SHA256 = re.compile(r"[0-9a-f]{64}")
_CROSSREF_TYPES = {
    "is-identical-to", "is-preprint-of", "has-preprint", "is-version-of", "has-version",
}
_REPLAY_IDENTITIES = ("literal_body_sha256", "work_id", "canonical_url")


def _doi(value):
    try:
        return canonical_doi(value)
    except ValueError:
        return None


def _eligible(row):
    return (row.get("status") == "success" and row.get("fulltext_eligible") is True
            and row.get("bibliographic_identity") != "conflict")


def _capture_timestamp(row):
    stamp = row.get("fetched_at")
    if isinstance(stamp, str):
        try:
            fetched = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
            if fetched.utcoffset() is not None:
                return fetched.timestamp()
        except (ValueError, OverflowError, OSError):
            pass
    return float("-inf")


def _anchored_id(anchor, by_id):
    if not isinstance(anchor, dict):
        raise ValueError("A reviewed relationship needs a capture ID and a raw SHA-256.")
    capture_id, digest = anchor.get("capture_id"), anchor.get("raw_sha256")
    if not isinstance(capture_id, str) or not isinstance(digest, str) or not _SHA256.fullmatch(digest):
        raise ValueError("A reviewed relationship needs a capture ID and a raw SHA-256.")
    row = by_id.get(capture_id)
    if row and row.get("status") == "success" and row.get("raw_sha256") == digest:
        return capture_id
    return None


def _declared_relationships(rows, reference_relationships):
    yield from reference_relationships
    for row in rows:
        source = _doi(row.get("doi"))
        for relation in row.get("work_relationships") or []:
            # The frozen provider record or its reciprocal can supply an assertion.
            if isinstance(relation, dict) and source == _doi(relation.get("source_doi")) and source:
                yield relation | {"evidence_capture_id": row["id"]}
        if (row.get("discovery_provider") != "arxiv" or not row.get("metadata_path")
                or not source or not source.startswith("10.48550/arxiv.")):
            continue
        # arXiv's external DOI field may contain multiple identifiers. Leave
        # such records for review instead of uniting several target works.
        target = _doi(row.get("related_publication_doi"))
        if target and target != source:
            yield {"provider": "arxiv", "type": "journal-doi", "source_doi": source,
                   "target_doi": target, "evidence_capture_id": row["id"],
                   "metadata_path": row["metadata_path"]}


def summarize_work_families(rows, evidence=None, *, replay_identity=False):
    """Count retained provisional work representatives without changing input rows.

    Reviewed edges carry two capture anchors. A same-work edge unites complete
    renditions/versions, while a coverage edge is directed from a whole work
    to a partial unit. Only an eligible ancestor can suppress a partial unit.
    Offline replay can include its verified literal text hashes and exact
    work/canonical identifiers, then prefer the newest eligible acquisition.
    Replay must compute literal_body_sha256 from its own unmodified text bytes.
    """
    evidence = evidence or {}
    by_id = {}
    for row in rows:
        capture_id = row["id"]
        if not isinstance(capture_id, str) or not capture_id or capture_id in by_id:
            raise ValueError(f"Invalid or duplicate manifest capture ID: {capture_id!r}")
        by_id[capture_id] = row
    candidate_ids = {key for key, row in by_id.items() if _eligible(row)}
    eligible_rows = [by_id[key] for key in sorted(candidate_ids)]
    representatives = {key: key for key in by_id}

    def root(capture_id):
        while representatives[capture_id] != capture_id:
            parent = representatives[capture_id]
            representatives[capture_id] = representatives[parent]
            capture_id = parent
        return capture_id

    matched, pending, coverage, resolved_doi_assertions = [], [], [], []
    preferred = set()

    def collapse(left, right, basis):
        left_root, right_root = sorted((root(left), root(right)))
        representatives[right_root] = left_root
        matched.append(basis | {"left_capture_id": left, "right_capture_id": right})

    for assertion in evidence.get("reviewed_relationships", []):
        relation = assertion["relationship"]
        if relation not in {"same_work", "contains"} or not assertion.get("evidence"):
            raise ValueError("A reviewed assertion needs a recognized relationship and evidence.")
        left = _anchored_id(assertion["left"], by_id)
        right = _anchored_id(assertion["right"], by_id)
        if not left or not right:
            pending.append(assertion | {"status": "capture_absent_or_raw_hash_changed"})
        elif left == right:
            raise ValueError(f"A reviewed relationship linked capture {left} to itself.")
        elif relation == "same_work":
            if assertion.get("prefer_left"):
                preferred.add(left)
            collapse(left, right, assertion)
        else:
            coverage.append((left, right, assertion))

    by_doi = defaultdict(list)
    exact_fields = ("raw_sha256",) + (_REPLAY_IDENTITIES if replay_identity else ())
    exact = {field: defaultdict(list) for field in exact_fields}
    for row in eligible_rows:
        if doi := _doi(row.get("doi")):
            by_doi[doi].append(row["id"])
        for field in exact_fields:
            value = row.get(field)
            if (isinstance(value, str) and value
                    and (not field.endswith("_sha256") or _SHA256.fullmatch(value))):
                exact[field][value].append(row["id"])
    for doi, aliases in by_doi.items():
        for alias in aliases[1:]:
            collapse(aliases[0], alias, {"relationship": "same_doi", "doi": doi})

    # A DOI-less alias may already represent a DOI through another edge.
    # Check all connected components before joining a group by weaker fields.
    component_dois = defaultdict(set)
    for doi, aliases in by_doi.items():
        component_dois[root(aliases[0])].add(doi)
    for field, indexed in exact.items():
        for value, aliases in indexed.items():
            if len(aliases) < 2:
                continue
            components = {root(alias) for alias in aliases}
            doi_values = set().union(*(component_dois[component] for component in components))
            basis = {"relationship": f"same_{field}", field: value}
            if len(doi_values) > 1:
                if len(components) == 1:
                    # Explicit reviewed same-work edges can reconcile a
                    # preprint/publication pair without rewriting either DOI.
                    # This bucket proposes no new component union.
                    resolved_doi_assertions.append(basis | {
                        "capture_ids": aliases, "doi_assertions": sorted(doi_values),
                        "status": "already_unified_by_reviewed_same_work"})
                    continue
                pending.append(basis | {"capture_ids": aliases, "doi_assertions": sorted(doi_values),
                                        "status": "conflicting_doi_assertions"})
                continue
            for alias in aliases[1:]:
                collapse(aliases[0], alias, basis)
            component_dois[root(aliases[0])] = doi_values

    seen = set()
    for assertion in _declared_relationships(eligible_rows, evidence.get("provider_relationships", [])):
        if not isinstance(assertion, dict) or not isinstance(assertion.get("type"), str):
            continue
        provider, relation = assertion.get("provider"), assertion.get("type")
        recognized = (provider == "crossref" and relation in _CROSSREF_TYPES
                      and assertion.get("asserted_by") in ("subject", "object")
                      or provider == "arxiv" and relation == "journal-doi")
        source, target = _doi(assertion.get("source_doi")), _doi(assertion.get("target_doi"))
        if not recognized or not source or not target or source == target:
            continue
        key = (provider, relation, source, target, assertion.get("asserted_by"))
        if key in seen:
            continue
        seen.add(key)
        relationship = "same_work" if relation == "is-identical-to" else "version"
        if source in by_doi and target in by_doi:
            collapse(by_doi[source][0], by_doi[target][0], assertion | {"relationship": relationship})
        else:
            pending.append(assertion | {"relationship": relationship, "status": "eligible_endpoint_absent"})

    parents = defaultdict(set)
    for left, right, assertion in coverage:
        parents[root(right)].add(root(left))
        matched.append(assertion | {"left_capture_id": left, "right_capture_id": right})

    def ancestors(member):
        found, frontier = set(), list(parents.get(member, ()))
        while frontier:
            parent = frontier.pop()
            if parent not in found:
                found.add(parent)
                frontier.extend(parents.get(parent, ()))
        if member in found:
            raise ValueError(f"Contradictory work identity/containment near capture {member}.")
        return found

    ancestor_sets = {member: ancestors(member) for member in parents}
    groups = defaultdict(list)
    for capture_id in candidate_ids:
        groups[root(capture_id)].append(capture_id)
    def representative_order(capture_id):
        if replay_identity:
            return (-_capture_timestamp(by_id[capture_id]), capture_id)
        return (capture_id not in preferred, capture_id)

    retained = {group: min(members, key=representative_order) for group, members in groups.items()}
    suppressed = {}
    for group, members in sorted(groups.items()):
        covering = ancestor_sets.get(group, set()) & retained.keys()
        # An eligible ancestor itself covered by another eligible ancestor
        # cannot represent the work in the final count.
        outermost = {parent for parent in covering
                     if covering.isdisjoint(ancestor_sets.get(parent, ()))}
        if len(outermost) > 1:
            pending.append({"relationship": "contains", "status": "ambiguous_eligible_containment",
                            "capture_ids": sorted(retained[parent] for parent in outermost),
                            "partial_capture_id": retained[group]})
        if len(outermost) == 1:
            covering_id = retained[next(iter(outermost))]
            for member in sorted(members):
                suppressed[member] = {"reason": "eligible_whole_work_covers_partial_unit",
                                      "representative_capture_id": covering_id}
        else:
            for member in sorted(set(members) - {retained[group]}):
                suppressed[member] = {"reason": "another_eligible_rendition_of_same_work",
                                      "representative_capture_id": retained[group]}

    retained_ids = sorted(candidate_ids - suppressed.keys())
    return {
        "schema_version": "expansion-work-families-1",
        "provisional_admitted_rows": sum(row.get("fulltext_eligible") is True for row in by_id.values()),
        "inconsistent_admission_capture_ids": sorted(
            key for key, row in by_id.items() if row.get("fulltext_eligible") is True and key not in candidate_ids),
        "provisional_work_count_after_known_relationships": len(retained_ids),
        "provisional_by_discovery_intent": dict(sorted(Counter(
            by_id[key].get("discipline") or "unassigned" for key in retained_ids).items())),
        "retained_works_with_confirmed_discovery_intent_mismatch": [
            key for key in retained_ids if by_id[key].get("discovery_discipline_mismatch")
        ],
        "reviewed_primary_discipline_counts_for_retained_works": dict(sorted(Counter(
            by_id[key]["reviewed_primary_discipline"] for key in retained_ids
            if by_id[key].get("reviewed_primary_discipline")).items())),
        "retained_capture_ids": retained_ids,
        "suppressed_capture_ids": suppressed,
        "matched_relationships": matched,
        "pending_relationships": pending,
        "resolved_doi_assertions": resolved_doi_assertions,
        "certified_unique_main_text_works": None,
    }
