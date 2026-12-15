"""Offline registry checks also work in a source export without Git history."""

from copy import deepcopy
import hashlib
from importlib.resources import files
import json
import re
from urllib.parse import quote

import pytest

from local_crawler import review_registry
from local_crawler.corpus_review_overlay import (
    _canonical_json_sha256,
    attach_reviewed_extraction_findings,
)
from scripts import project_review_registry
from scripts.project_review_registry import SOURCE_SHA256, check_privacy, project


def test_packaged_evidence_matches_frozen_records_and_resolution_targets():
    raw = files("local_crawler").joinpath("reviewed_extractions.json").read_bytes()
    registry = json.loads(raw)
    check_privacy(registry)
    assert project(raw) == raw
    assert _canonical_json_sha256(review_registry._evidence()) == _canonical_json_sha256(registry)

    # The compatibility index is additive. Pin the first projection byte for
    # byte as well as the new package, including its legacy record hashes.
    references = registry.pop("legacy_review_sha256")
    first_projection = (json.dumps(registry, indent=2, ensure_ascii=False) + "\n").encode()
    assert hashlib.sha256(first_projection).hexdigest() == (
        "1646b01288f7c54b82f15ef3485df2b6726d085a8656ddc8f0c1d9a35fffda72"
    )
    assert hashlib.sha256(raw).hexdigest() == (
        "9bbf72f51a78b5431b50fb878a6469aed5266606a2e9fede39ed4ce8dff44a4d"
    )

    # Independently computed from the frozen blob: replace the 58 absolute
    # reference values by null and the 2 annotation hashes by the linked indices.
    # This covers every remaining key, value, number, URL, hash and array order.
    decisions = registry["decisions"]
    targets = {_canonical_json_sha256(d): i for i, d in enumerate(decisions)}
    assert len(targets) == len(decisions) == 289
    linked = set()
    for resolution in registry["annotation_resolutions"]:
        i = targets[resolution["annotation_sha256"]]
        linked.add(_canonical_json_sha256({"annotation": decisions[i], "resolution": resolution}))
        resolution["annotation_sha256"] = i
    assert set(references["resolved_extraction_findings"]) == linked
    assert len(linked) == 2

    prefix = f"review-ref:sha256:{SOURCE_SHA256}#"
    aliases = set()
    changed = set()
    count = 0
    for i, decision in enumerate(decisions):
        evidence = decision["evidence"]
        slots = [
            (decision, "page_path", "page_path"),
            (evidence, "page_path", "evidence/page_path"),
            (evidence, "text_path", "evidence/text_path"),
        ]
        for j, observation in enumerate(evidence.get("observations", [])):
            slots.append((observation, "artifact", f"evidence/observations/{j}/artifact"))
        for owner, key, suffix in slots:
            ref = owner.get(key)
            if isinstance(ref, str) and ref.startswith(prefix):
                changed.add(i)
                if ref not in aliases:
                    assert ref == f"{prefix}/decisions/{i}/{suffix}"
                aliases.add(ref)
                owner[key] = None
                count += 1
    assert (count, len(aliases)) == (58, 54)
    assert {targets[h] for h in references["reviewed_extraction_findings"]} == changed
    assert len(changed) == 35
    for pairs in references.values():
        assert len(pairs) == len(set(pairs.values()))
        assert all(re.fullmatch("[0-9a-f]{64}", old) and old != new for new, old in pairs.items())
    assert _canonical_json_sha256(registry) == (
        "55fc0f50189dc33e86ffa2d20e09c1f162c9ffd08bb117a66247925ef999eb8d"
    )


def _local():
    return "\\".join(("Q:", "Users", "synthetic", "private item"))


def test_private_strings_are_checked_after_json_decoding_including_quoted_values_and_keys():
    path = _local()
    for value in (
        path,
        path.replace("\\", "/"),
        json.dumps(path),
        json.dumps(json.dumps(path)),
        path.replace("\\", r"\u005c"),
        path.replace("\\", r"\u002f").replace(":", r"\u003a"),
        quote(path, safe=""),
        "file:///" + path.replace("\\", "/"),
        "\\\\" + "\\".join(("host", "share", "file")),
        "/".join(("", "home", "synthetic", "file")),
        "/".join(("", "Users", "synthetic", "file")),
    ):
        for nested in ({value: 1}, {"reason": [{"quoted": f'example "{value}"'}]}):
            encoded = json.dumps(nested, ensure_ascii=True).replace("/", r"\/")
            with pytest.raises(ValueError, match="^Local reference in review registry\\.$"):
                check_privacy(json.loads(encoded))
    check_privacy(
        {
            "source_url": "https://example.invalid/users/public",
            "locator": "/observations/2",
            "raw_path": "fixtures/source.pdf",
        }
    )


def _synthetic_review():
    page = {
        "url": "https://example.invalid/articles/3",
        "markdown": "x ≠ 3, not 1.25",
        "tables": [{"alt": "β²"}],
        "full_text": True,
    }
    identity = {
        "capture_id": "fixture",
        "raw_sha256": "a" * 64,
        "markdown_sha256": hashlib.sha256(page["markdown"].encode()).hexdigest(),
    }
    annotation = identity | {
        "decision": "annotate_extraction",
        "reason": "Table alt missing.",
        "applies_to": "literal_markdown",
        "page_path": _local(),
        "page_sha256": "b" * 64,
        "evidence": {
            "page_path": _local(),
            "text_path": json.dumps(_local() + ".txt"),
            "source_url": page["url"],
            "observations": [{"artifact": _local() + ".png"}],
        },
    }
    resolution = identity | {
        "source_url": page["url"],
        "field": "tables",
        "field_sha256": _canonical_json_sha256(page["tables"]),
        "annotation_sha256": _canonical_json_sha256(annotation),
    }
    hold = annotation | {"decision": "hold_extraction", "reason": "Formula missing."}
    return page, {"decisions": [annotation, hold], "annotation_resolutions": [resolution]}


def test_projection_retains_review_matching_holds_and_exact_table_repair(monkeypatch):
    page, source = _synthetic_review()
    raw = json.dumps(source, ensure_ascii=True).replace("\\\\", r"\u005c").encode()
    projected = json.loads(project(raw))
    annotation, hold = projected["decisions"]
    (resolution,) = projected["annotation_resolutions"]
    assert annotation["page_path"] == annotation["evidence"]["page_path"]
    assert "synthetic" not in json.dumps(projected)
    assert (
        resolution["annotation_sha256"] != source["annotation_resolutions"][0]["annotation_sha256"]
    )
    assert resolution["annotation_sha256"] == _canonical_json_sha256(annotation)
    monkeypatch.setattr(review_registry, "_evidence", lambda: projected)
    result = review_registry.annotate_reviewed_page(page)
    assert result["quality"]["resolved_extraction_findings"] == [
        {"annotation": annotation, "resolution": resolution}
    ]
    assert result["quality"]["reviewed_extraction_findings"] == [hold]
    assert result["warnings"] == [hold["reason"]]
    assert not result["full_text"] and not result["quality"]["body_usable"]
    assert result["markdown"] == page["markdown"]
    assert review_registry.annotate_reviewed_page(result) == result
    for changed in (page | {"url": page["url"] + "1"}, page | {"markdown": page["markdown"] + " "}):
        assert review_registry.annotate_reviewed_page(changed) == changed
    assert attach_reviewed_extraction_findings(page, projected, raw_sha256="c" * 64) == page
    changed = review_registry.annotate_reviewed_page(page | {"tables": []})
    assert changed["quality"]["reviewed_extraction_findings"] == [annotation, hold]


def test_project_rejects_unknown_private_prose_and_stale_links_without_echoing_them():
    _, original = _synthetic_review()
    broken = deepcopy(original)
    broken["decisions"][0]["reason"] = "Changed."
    with pytest.raises(ValueError, match="Unlinked table resolution"):
        project(json.dumps(broken).encode())
    original["decisions"][1]["reason"] = "Review at " + _local()
    with pytest.raises(ValueError, match=re.escape("Local reference in review registry.")):
        project(json.dumps(original).encode())


def test_cli_rejects_drift_and_never_overwrites_other_edits(tmp_path, monkeypatch, capsys):
    _, source = _synthetic_review()
    original = json.dumps(source).encode()
    resource = tmp_path / "registry.json"
    resource.write_bytes(original)
    monkeypatch.setattr(project_review_registry, "ROOT", tmp_path)
    monkeypatch.setattr(project_review_registry, "RESOURCE", resource.name)
    monkeypatch.setattr(project_review_registry, "frozen_source", lambda: original)
    main = project_review_registry.main
    assert main([]) == 1
    assert main(["--write"]) == main(["--write"]) == 0
    assert main(["--check", str(resource)]) == 0
    edited = json.loads(resource.read_bytes())
    edited.pop("legacy_review_sha256")
    resource.write_bytes(json.dumps(edited, ensure_ascii=False, indent=2).encode() + b"\n")
    assert main([]) == 1
    assert main(["--write"]) == 0
    assert resource.read_bytes() == project(original)
    edited["decisions"][1]["reason"] = "Extra review."
    changed = json.dumps(edited, ensure_ascii=False, indent=2).encode() + b"\n"
    resource.write_bytes(changed)
    assert main([]) == main(["--write"]) == 1
    assert resource.read_bytes() == changed
    stdout, stderr = capsys.readouterr()
    assert "synthetic" not in stdout and "Extra review." not in stdout and stderr == ""
