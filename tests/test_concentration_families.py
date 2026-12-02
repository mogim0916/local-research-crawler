import importlib.util
import json
from pathlib import Path

import pytest


ROOT = Path(__file__).resolve().parents[1]
SPEC = importlib.util.spec_from_file_location(
    "materialize_concentration_families", ROOT / "scripts/materialize_concentration_families.py",
)
postprocess = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(postprocess)
TAXONOMY = ROOT / "docs/research/expansion/optimization/concentration-family-taxonomy.json"


def row(capture_id, publisher, **updates):
    return {
        "id": capture_id, "status": "success", "fulltext_eligible": True,
        "publisher": publisher, "source_family": "historical_value",
        "source_family_basis": "provider_asserted_publisher", "retained_work_representative": True,
    } | updates


def test_exact_aliases_observed_on_snapshot_and_short_names_require_corroboration():
    rows = [
        row("npg", "Nature Publishing Group", published_at="2004-05-01"),
        row("bmc", "BMC", source_family_basis="primary_body_publisher_metadata"),
        row("imprint", "Springer International Publishing"),
        row("springer-elsewhere", "Springer", doi="10.1007/looks-like-a-typical-doi",
            final_url="https://inria.hal.science/article"),
        row("springer-direct", "Springer", final_url="https://link.springer.com/article"),
        row("bmc-elsewhere", "BMC", final_url="https://example.org/direct"),
        row("lookalike", "Springer", final_url="https://springer.com.example.org/article"),
        row("other", "Springer Branding Studios", final_url="https://link.springer.com/article"),
        row("host-only", None, final_url="https://link.springer.com/article"),
    ]
    derived, report = postprocess.materialize(rows, json.loads(TAXONOMY.read_bytes()), "retained-works")
    assert [r["concentration_family"] for r in derived] == [
        "springer_nature", "springer_nature", "springer_nature", None, "springer_nature",
        None, None, "publisher_label:springer branding studios", None,
    ]
    assert report["derived_concentration_bucket_counts"]["springer_nature"] == 4
    assert derived[0]["publisher"] == "Nature Publishing Group"
    assert derived[0]["published_at"] == "2004-05-01"
    assert derived[0]["concentration_evidence"]["ownership_on_publication_date_status"] == "unverified"
    assert derived[0]["concentration_evidence"]["title_transfer_status"] == "unverified"
    assert all(r["source_family"] == "historical_value" for r in derived)


def test_hal_missing_publisher_hosts_combine_and_preserve_known_publisher_and_host():
    rows = [
        row("hal1", None, final_url="https://inria.hal.science/a", content_host="inria.hal.science"),
        row("hal2", None, final_url="https://shs.hal.science/b", content_host="shs.hal.science"),
        row("hal3", None, final_url="https://hal-lara.archives-ouvertes.fr/c"),
        row("known", "Example University Press", final_url="https://hal.science/d"),
        row("other", None, final_url="https://hal.science.example.org/e"),
    ]
    derived, report = postprocess.materialize(rows, json.loads(TAXONOMY.read_bytes()), "retained-works")
    assert report["derived_concentration_bucket_counts"]["hal_unknown"] == 3
    assert [r["concentration_evidence"]["repository_context"] for r in derived] == [
        "hal", "hal", "hal", "hal", None,
    ]
    assert derived[3]["concentration_family"] == "publisher_label:example university press"
    assert derived[0]["content_host"] == "inria.hal.science"
    assert derived[1]["content_host"] == "shs.hal.science"
    assert report["cap_certified"] is None


def test_cap_uses_retained_work_rows_and_flags_without_removing_any_rows():
    rows = [row(f"retained-{n}", "Nature Publishing Group") for n in range(1401)]
    rows.append(row("rendition", "BMC", retained_work_representative=False))
    derived, report = postprocess.materialize(rows, json.loads(TAXONOMY.read_bytes()), "retained-works")
    assert report["cohort_rows"] == 1401
    assert report["observed_over_cap_buckets"] == {"springer_nature": 1401}
    assert sum(r["concentration_over_cap"] is True for r in derived) == 1401
    assert len(derived) == 1402
    assert derived[-1]["concentration_over_cap"] is None
    assert all(r["fulltext_eligible"] is True for r in derived)
    assert all("concentration_family" not in r for r in rows)


def test_cli_checks_input_hashes_and_writes_a_separate_reproducible_view(tmp_path, monkeypatch):
    manifest = tmp_path / "frozen.jsonl"
    manifest.write_text(json.dumps(row("record", "BMC"), ensure_ascii=False) + "\n", encoding="utf-8")
    source = manifest.read_bytes()

    # Exercise evidence integrity without depending on the private research corpus.
    monkeypatch.setattr(postprocess, "ROOT", tmp_path)
    taxonomy = json.loads(TAXONOMY.read_bytes())
    anchors = {
        "parent_evidence": ("aliases.json", b'{"scope":"synthetic test evidence"}\n'),
        "reviewed_against": ("snapshot.jsonl", source),
    }
    for key, (name, payload) in anchors.items():
        (tmp_path / name).write_bytes(payload)
        taxonomy[key] = {"path": name, "sha256": postprocess.digest(payload)}
    taxonomy["reviewed_against"]["rows"] = 1
    taxonomy_path = tmp_path / "taxonomy.json"
    taxonomy_path.write_text(json.dumps(taxonomy), encoding="utf-8")
    args = [manifest, postprocess.digest(source), taxonomy_path,
            postprocess.digest(taxonomy_path.read_bytes()),
            "retained-works"]
    output = tmp_path / "derived"
    preview = postprocess.run(*args)
    assert not output.exists() and "output_manifest" not in preview
    report = postprocess.run(*args, output=output)
    assert manifest.read_bytes() == source
    assert (output / "summary.json").exists()
    assert report["output_manifest"]["sha256"] == postprocess.digest((output / "manifest.jsonl").read_bytes())
    assert all(report["inputs"][key] == taxonomy[key] for key in anchors)
    with pytest.raises(FileExistsError):
        postprocess.run(*args, output=output)
    for name, payload in anchors.values():
        anchor_path = tmp_path / name
        anchor_path.write_bytes(payload + b" ")
        with pytest.raises(ValueError, match="SHA-256 mismatch") as error:
            postprocess.run(*args)
        assert str(anchor_path) in str(error.value)
        anchor_path.write_bytes(payload)
    manifest.write_bytes(source + b" ")
    with pytest.raises(ValueError, match="SHA-256 mismatch"):
        postprocess.run(*args)


def test_canonical_mode_requires_explicit_and_consistent_representative_flags():
    taxonomy = json.loads(TAXONOMY.read_bytes())
    absent = row("record", None)
    del absent["retained_work_representative"]
    with pytest.raises(ValueError, match="retained-work flag"):
        postprocess.materialize([absent], taxonomy, "retained-works")
    _, report = postprocess.materialize([absent], taxonomy, "provisional-admitted")
    assert report["cohort_rows"] == 1
    with pytest.raises(ValueError, match="retained-work flag"):
        postprocess.materialize([row("invalid", None, fulltext_eligible=False)], taxonomy, "retained-works")
