"""Inspect or materialize concentration counts from hash-pinned corpus artifacts."""

from __future__ import annotations

import argparse
import hashlib
import json
from collections import Counter
from pathlib import Path
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parents[1]
FAMILY_CAP = 1400
DERIVED_FIELDS = {
    "concentration_family", "concentration_basis", "concentration_evidence",
    "concentration_over_cap",
}
COHORTS = ("retained-works", "provisional-admitted")


def digest(data):
    return hashlib.sha256(data).hexdigest()


def read_verified(path, expected):
    data = path.read_bytes()
    if digest(data) != expected.lower():
        raise ValueError(f"SHA-256 mismatch for {path}")
    return data


def _label(text):
    return " ".join(text.lower().split()) if isinstance(text, str) else ""


def _matches_domain(host, domain):
    return bool(host and (host == domain or host.endswith("." + domain)))


def _host(url):
    if not isinstance(url, str):
        return None
    try:
        parsed = urlsplit(url)
        if parsed.scheme in {"http", "https"} and parsed.username is None and parsed.password is None:
            return parsed.hostname.rstrip(".") if parsed.hostname else None
    except ValueError:
        pass
    return None


def _aliases(taxonomy):
    aliases = {}
    for rule in taxonomy["portfolio"]["exact_alias_rules"]:
        if not rule["evidence_urls"] or rule["corroboration"] not in {
            "publisher_assertion", "primary_body_or_group_host", "publisher_group_host",
        }:
            raise ValueError(f"Unsupported or undocumented alias rule {rule['id']}")
        for label in rule["labels"]:
            key = _label(label)
            if not key or key in aliases:
                raise ValueError(f"Invalid or repeated exact alias: {label!r}")
            aliases[key] = rule
    return aliases


def _classify(row, taxonomy, aliases):
    raw_publisher = row.get("publisher")
    label = _label(raw_publisher)
    source_basis = row.get("source_family_basis")
    asserted = source_basis in taxonomy["publisher_assertion_bases"]
    final_host = _host(row.get("final_url")) or _host(row.get("original_url"))
    hal = taxonomy["hal"]
    hal_host = (_matches_domain(final_host, hal["portal_host_suffix"])
                or final_host in hal["exact_legacy_hosts"])
    evidence = {
        "publisher_assertion": raw_publisher,
        "publisher_assertion_basis": source_basis,
        "legacy_family_assertion": row.get("source_family"),
        "publisher_date_assertion": row.get("published_at"),
        "date_provenance": row.get("date_provenance"),
        "publisher_legal_entity_status": "unverified",
        "ownership_on_publication_date_status": "unverified",
        "title_transfer_status": "unverified",
        "repository_context": hal["repository"] if hal_host else None,
        "observed_acquisition_host": final_host,
    }
    if not label or label in taxonomy["unknown_publisher_labels"]:
        if hal_host:
            return hal["unresolved_publisher_bucket"], "hal_repository_publisher_unknown", evidence | {
                "evidence_urls": hal["evidence_urls"],
            }
        return None, "publisher_unknown", evidence
    if not asserted:
        return None, "publisher_assertion_basis_unverified", evidence
    if rule := aliases.get(label):
        portfolio = taxonomy["portfolio"]
        group_host = any(_matches_domain(final_host, host) for host in portfolio["publisher_host_suffixes"])
        requirement = rule["corroboration"]
        supported = (requirement == "publisher_assertion" or group_host
                     or (requirement == "primary_body_or_group_host"
                         and source_basis == "primary_body_publisher_metadata"))
        evidence.update(rule_id=rule["id"], evidence_urls=rule["evidence_urls"],
                        portfolio_evidence_as_of=taxonomy["checked_at"],
                        context_required=requirement,
                        corroborating_publisher_host=final_host if group_host else None)
        if supported:
            return portfolio["family"], "evidenced_current_portfolio_of_publisher_assertion", evidence
        return None, "publisher_alias_context_unresolved", evidence | {
            "plausible_portfolio": portfolio["family"],
        }
    return f"publisher_label:{label}", "exact_publisher_label_portfolio_unreviewed", evidence


def materialize(rows, taxonomy, cohort):
    if taxonomy.get("schema_version") != "concentration-family-taxonomy-1" or cohort not in COHORTS:
        raise ValueError("Unsupported taxonomy or counting cohort")
    aliases = _aliases(taxonomy)
    prepared, counted_ids = [], set()
    ids = set()
    original, counts, bases = Counter(), Counter(), Counter()
    for row in rows:
        capture_id = row.get("id")
        if not isinstance(capture_id, str) or not capture_id or capture_id in ids:
            raise ValueError(f"Invalid or duplicate capture ID: {capture_id!r}")
        if DERIVED_FIELDS.intersection(row):
            raise ValueError(f"Read the original, unannotated manifest for capture {capture_id}")
        ids.add(capture_id)
        representative = row.get("retained_work_representative")
        admitted = (row.get("status") == "success" and row.get("fulltext_eligible") is True
                    and row.get("bibliographic_identity") != "conflict")
        if cohort == "retained-works" and (type(representative) is not bool or (representative and not admitted)):
            raise ValueError(f"Missing or inconsistent retained-work flag for {capture_id}")
        family, basis, evidence = _classify(row, taxonomy, aliases)
        prepared.append(row | {"concentration_family": family, "concentration_basis": basis,
                               "concentration_evidence": evidence})
        if admitted and (cohort == "provisional-admitted" or representative):
            counted_ids.add(capture_id)
            original[row.get("source_family") or "unassigned"] += 1
            if family is not None:
                counts[family] += 1
            bases[basis] += 1

    exceeded = {family: count for family, count in counts.items() if count > FAMILY_CAP}
    for row in prepared:
        family = row["concentration_family"]
        row["concentration_over_cap"] = (family in exceeded
                                         if family is not None and row["id"] in counted_ids else None)

    evidenced = bases["evidenced_current_portfolio_of_publisher_assertion"]
    report = {
        "schema_version": "concentration-family-materialization-1",
        "rows": len(prepared), "cohort": cohort, "cohort_rows": len(counted_ids),
        "family_cap": FAMILY_CAP, "observed_over_cap_buckets": dict(sorted(exceeded.items())),
        "cap_certified": None,
        "row_totals_by_concentration_basis": dict(bases.most_common()),
        "original_source_family_counts": dict(original.most_common()),
        "derived_concentration_bucket_counts": dict(counts.most_common()),
        "rows_with_no_concentration_bucket": len(counted_ids) - sum(counts.values()),
        "cohort_rows_outside_evidenced_portfolio_map": len(counted_ids) - evidenced,
        "limits": taxonomy["limits"],
    }
    return prepared, report


def run(manifest, manifest_sha, taxonomy_path, taxonomy_sha, cohort, output=None):
    manifest, taxonomy_path = Path(manifest).resolve(), Path(taxonomy_path).resolve()
    source = read_verified(manifest, manifest_sha)
    taxonomy = json.loads(read_verified(taxonomy_path, taxonomy_sha))
    upstream_anchors = {}
    for key in ("parent_evidence", "reviewed_against"):
        anchor = taxonomy[key]
        path = (ROOT / anchor["path"]).resolve()
        if not path.is_relative_to(ROOT):
            raise ValueError("Taxonomy evidence anchor is outside the project")
        read_verified(path, anchor["sha256"])
        upstream_anchors[key] = anchor
    code_path = Path(__file__).resolve()
    code_hash = digest(code_path.read_bytes())
    rows = [json.loads(line) for line in source.decode("utf-8-sig").split("\n") if line.strip()]
    derived, report = materialize(rows, taxonomy, cohort)
    if digest(code_path.read_bytes()) != code_hash:
        raise RuntimeError("Postprocessor changed during materialization")
    report.update(inputs={
        "source_manifest": {"path": str(manifest), "sha256": manifest_sha.lower()},
        "taxonomy": {"path": str(taxonomy_path), "sha256": taxonomy_sha.lower()},
        "postprocessor": {"path": str(code_path), "sha256": code_hash},
        **upstream_anchors,
    })
    if output:
        output = Path(output).resolve()
        payload = ("\n".join(json.dumps(row, ensure_ascii=False, allow_nan=False) for row in derived)
                   + ("\n" if derived else "")).encode("utf-8")
        report["output_manifest"] = {"path": str(output / "manifest.jsonl"), "sha256": digest(payload)}
        summary = json.dumps(report, ensure_ascii=False, indent=2, allow_nan=False) + "\n"
        output.mkdir(exist_ok=False)
        with (output / "manifest.jsonl").open("xb") as stream:
            stream.write(payload)
        with (output / "summary.json").open("x", encoding="utf-8", newline="\n") as stream:
            stream.write(summary)
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", nargs=2, required=True, metavar=("PATH", "SHA256"))
    parser.add_argument("--taxonomy", nargs=2, required=True, metavar=("PATH", "SHA256"))
    parser.add_argument("--cohort", choices=COHORTS, default="retained-works")
    parser.add_argument("--output", type=Path, help="New exclusive output directory; omit for a read-only preview")
    args = parser.parse_args()
    print(json.dumps(run(*args.manifest, *args.taxonomy, args.cohort, output=args.output),
                     indent=2, ensure_ascii=True))


if __name__ == "__main__":
    main()
