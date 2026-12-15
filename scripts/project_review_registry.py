"""Derive and check the packaged review registry without opening any evidence paths.

Run from a checkout containing the frozen commit. By default, check the source
resource. --write upgrades only the exact original or its first public projection.
--check FILE checks a resource copied from a wheel or portable build. Nothing is fetched.
"""

import argparse
import hashlib
import json
from pathlib import Path
import re
import subprocess
from urllib.parse import unquote

ROOT = Path(__file__).resolve().parents[1]
RESOURCE = "src/local_crawler/reviewed_extractions.json"
# The original resource is present on main before this projection.
FROZEN = "345745ce8a8ff326ddcbfd838aa2554ebddfc04c"
SOURCE_SHA256 = "fafbe90985744cac8aa3e057275a987b44d6a3669dc540bda95f0e888ab7c721"

# Scan decoded keys and values, including paths quoted inside a second string.
# A leading slash alone is insufficient: many locators are JSON pointers.
_LOCAL = re.compile(
    r"(?i)(?<![a-z])(?:[a-z]:/+|file:/+)|(?:^|[\s\"'(=])//[^/\s]+/"
    r"|(?:^|[\s\"'(=])/(?:users|home|root|tmp|var|etc|mnt|volumes|private|opt|usr|srv)/"
    r"|(?:~|%userprofile%|\$home)/"
)
_ESCAPE = re.compile(r"\\u(00(?:2f|5c|3a|22|27))", re.IGNORECASE)


def _normalize(value: str) -> str:
    value = _ESCAPE.sub(lambda match: chr(int(match[1], 16)), unquote(value))
    return value.replace("\\", "/").strip().strip("\"'").strip()


def _absolute(value: str) -> bool:
    return bool(re.match(r"(?i)^(?:[a-z]:|file:|~|%userprofile%|\$home)?/", _normalize(value)))


def check_privacy(value, key="") -> None:
    """Fail closed on unexpected locations. Never echo the offending string."""
    if isinstance(value, dict):
        for name, item in value.items():
            check_privacy(name)
            check_privacy(item, name)
    elif isinstance(value, list):
        for item in value:
            check_privacy(item, key)
    elif isinstance(value, str):
        path_field = key.endswith("_path") or key in {"artifact", "path"}
        if _LOCAL.search(_normalize(value)) or (path_field and _absolute(value)):
            raise ValueError("Local reference in review registry.")


def _digest(decision: dict) -> str:
    # Same canonical JSON as corpus_review_overlay._resolved_annotations.
    data = json.dumps(
        decision, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False
    )
    return hashlib.sha256(data.encode()).hexdigest()


def _linked_indices(registry: dict) -> list[int]:
    decisions = registry["decisions"]
    index = {_digest(item): i for i, item in enumerate(decisions)}
    if len(index) != len(decisions):
        raise ValueError("Ambiguous review decision.")
    links = []
    for resolution in registry.get("annotation_resolutions", []):
        target = index.get(resolution["annotation_sha256"])
        if target is None:
            raise ValueError("Unlinked table resolution.")
        item = decisions[target]
        if (
            item["decision"] != "annotate_extraction"
            or item["evidence"]["source_url"] != resolution["source_url"]
            or any(
                item[k] != resolution[k] for k in ("capture_id", "raw_sha256", "markdown_sha256")
            )
        ):
            raise ValueError("Mismatched table resolution.")
        links.append(target)
    return links


def _slots(item: dict):
    """Only these schema positions carry local references in the frozen input."""
    yield item, "page_path", "page_path"
    evidence = item["evidence"]
    yield evidence, "page_path", "evidence/page_path"
    yield evidence, "text_path", "evidence/text_path"
    for i, observation in enumerate(evidence.get("observations", [])):
        yield observation, "artifact", f"evidence/observations/{i}/artifact"


def _record_hashes(registry: dict, links: list[int]) -> dict[str, list[str]]:
    """Hash the complete records stored in page quality, including each history wrapper."""
    decisions = registry["decisions"]
    return {
        "reviewed_extraction_findings": [_digest(d) for d in decisions],
        "resolved_extraction_findings": [
            _digest({"annotation": decisions[i], "resolution": resolution})
            for resolution, i in zip(registry.get("annotation_resolutions", []), links, strict=True)
        ],
    }


def _encode(registry: dict) -> bytes:
    return (json.dumps(registry, indent=2, ensure_ascii=False, allow_nan=False) + "\n").encode()


def project(source: bytes) -> bytes:
    """Reuse one immutable source pointer per path in decision and _slots order."""
    registry = json.loads(source)
    links = _linked_indices(registry)
    original = _record_hashes(registry, links)
    prefix = "review-ref:sha256:" + hashlib.sha256(source).hexdigest()
    aliases = {}
    for i, item in enumerate(registry["decisions"]):
        for container, key, suffix in _slots(item):
            value = container.get(key)
            if isinstance(value, str) and _absolute(value):
                container[key] = aliases.setdefault(value, f"{prefix}#/decisions/{i}/{suffix}")

    # The table links hash the entire annotation, including its evidence metadata.
    # Preserve the target index and every raw, page, literal and table digest.
    for resolution, i in zip(registry.get("annotation_resolutions", []), links, strict=True):
        resolution["annotation_sha256"] = _digest(registry["decisions"][i])
    if aliases:
        if "legacy_review_sha256" in registry:
            raise ValueError("Cannot replace existing review references.")
        # Index by the full public record hash, never by reason, capture ID or a
        # partial path. No aliases are needed for records which did not change.
        registry["legacy_review_sha256"] = {
            field: {
                current: old
                for current, old in zip(hashes, original[field], strict=True)
                if current != old
            }
            for field, hashes in _record_hashes(registry, links).items()
        }
    check_privacy(registry)
    if _linked_indices(registry) != links:
        raise ValueError("Changed resolution target.")
    return _encode(registry)


def frozen_source() -> bytes:
    result = subprocess.run(
        ["git", "--no-lazy-fetch", "cat-file", "blob", f"{FROZEN}:{RESOURCE}"],
        cwd=ROOT,
        capture_output=True,
        check=True,
    )
    if hashlib.sha256(result.stdout).hexdigest() != SOURCE_SHA256:
        raise ValueError("Unexpected original registry.")
    return result.stdout


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--check", type=Path, metavar="FILE", default=ROOT / RESOURCE)
    group.add_argument("--write", action="store_true")
    args = parser.parse_args(argv)
    try:
        original = frozen_source()
        expected = project(original)
        current = args.check.read_bytes()
        if args.write and current != expected:
            first_projection = json.loads(expected)
            first_projection.pop("legacy_review_sha256", None)
            if current in (original, _encode(first_projection)):
                args.check.write_bytes(expected)
                current = args.check.read_bytes()
        if current != expected:
            raise ValueError("Unexpected package resource.")
    except (OSError, subprocess.CalledProcessError, ValueError, KeyError, TypeError):
        print("Review registry check failed. Verify the frozen Git object and package resource.")
        return 1
    print("Verified review registry SHA-256", hashlib.sha256(current).hexdigest())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
