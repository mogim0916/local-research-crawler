"""Build an offline, evidence-bound report of possible metadata corrections."""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from contextlib import closing
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

from .archive_maintenance import archive_connection
from .documents import MAX_INPUT_BYTES, parse_document_bytes
from .extraction import extract_html_page


_SHA256 = re.compile(r"[0-9a-f]{64}")


def _file_title(page: dict) -> bool:
    title = str(page.get("title") or "").strip().casefold()
    for field in ("url", "final_url"):
        filename = PurePosixPath(unquote(urlsplit(page.get(field) or "").path)).name.casefold()
        if filename.endswith((".pdf", ".docx", ".epub")) and title == filename:
            return True
    return False


def _has_spurious_author(authors: list) -> bool:
    return any(isinstance(name, str) and name.strip().casefold() == "authority-control" for name in authors)


def _raw_metadata(root: Path, relative: str, expected_sha: str, file_format: str, url: str) -> dict:
    requested = Path(relative)
    source = (root / requested).resolve(strict=True)
    if requested.is_absolute() or not source.is_relative_to(root):
        raise ValueError("Capture path is outside the raw directory.")
    with source.open("rb") as stream:
        content = stream.read(MAX_INPUT_BYTES + 1)
    if len(content) > MAX_INPUT_BYTES or hashlib.sha256(content).hexdigest() != expected_sha:
        raise ValueError("Capture bytes are oversized or do not match their SHA-256.")
    if file_format in {"html", "htm"}:
        return extract_html_page(content, url)
    if file_format not in {"pdf", "docx", "epub"}:
        raise ValueError("Unrecognized capture format.")
    return parse_document_bytes(content, "." + file_format, pages="1" if file_format == "pdf" else None)


def metadata_report(db_path: Path, manifest: Path, raw_root: Path, *,
                    apply: bool = False, output: Path | None = None) -> dict:
    if apply and output is None:
        raise ValueError("Use --output for the new report file.")
    source = json.loads(manifest.read_text(encoding="utf-8"))
    captures = source.get("captures") if isinstance(source, dict) else None
    if not isinstance(captures, list):
        raise ValueError("The manifest must contain a captures list.")
    root = raw_root.resolve(strict=True)
    report = {"status": "written" if apply else "dry_run", "changes": [], "unverified": []}
    counts = Counter()
    seen = set()
    with closing(archive_connection(db_path)) as db:
        db.execute("BEGIN")
        for capture in captures:
            if not isinstance(capture, dict):
                raise ValueError("Each capture must be an object.")
            url, relative, expected_sha = (capture.get(key) for key in ("url", "raw_path", "raw_sha256"))
            if not all(isinstance(value, str) and value for value in (url, relative, expected_sha)) \
                    or not _SHA256.fullmatch(expected_sha) or url in seen:
                raise ValueError("Captures require a unique URL, raw_path and lowercase SHA-256.")
            seen.add(url)
            row = db.execute("SELECT payload FROM archive_pages WHERE url = ?", (url,)).fetchone()
            if row is None:
                counts["not_in_archive"] += 1
                continue
            page = json.loads(row[0])
            authors = page.get("authors") or []
            suspicious_title = _file_title(page)
            suspicious_authors = isinstance(authors, list) and _has_spurious_author(authors)
            if not suspicious_authors and not suspicious_title:
                counts["not_a_candidate"] += 1
                continue
            evidence = {"url": url, "raw_path": relative, "raw_sha256": expected_sha}
            if page.get("raw_sha256") != expected_sha:
                report["unverified"].append(evidence | {"reason": "archive_capture_hash_missing_or_different"})
                continue
            file_format = str(capture.get("format") or Path(relative).suffix).lstrip(".").lower()
            try:
                extracted = _raw_metadata(root, relative, expected_sha, file_format, page.get("final_url") or url)
            except (ValueError, OSError) as exc:
                report["unverified"].append(evidence | {"reason": "capture_not_usable", "error": type(exc).__name__})
                continue
            changes = {}
            title = extracted.get("title")
            if (suspicious_title and title and title not in {url, page.get("final_url"), page.get("title")}
                    and not _file_title(page | {"title": title})):
                changes["title"] = {"before": page["title"], "after": title,
                                    "reason": "filename_title", "source": extracted.get("title_provenance")}
            if suspicious_authors:
                known = [name for name in authors if not _has_spurious_author([name])]
                observed = extracted.get("authors") or []
                if not _has_spurious_author(observed):
                    changes["authors"] = {"before": authors, "after": known or observed,
                                          "reason": "authority_control", "source": extracted.get("author_provenance")}
            if changes:
                report["changes"].append(evidence | {"fields": changes})
            else:
                counts["no_verified_change"] += 1
    report["counts"] = dict(counts, changed=len(report["changes"]), unverified=len(report["unverified"]))
    if apply:
        with output.open("x", encoding="utf-8", newline="\n") as stream:
            json.dump(report, stream, ensure_ascii=False, indent=2)
            stream.write("\n")
    return report
