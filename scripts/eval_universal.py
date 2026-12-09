"""Offline, source-hashed universal-web evaluation (never a native collector).

The representative specification was selected after reconnaissance. It is not
blind, preregistered, exhaustive, or a semantic-quality benchmark. Real source
bodies stay in ignored tmp; only synthetic fixtures are embedded here.
"""
from __future__ import annotations

import argparse
import asyncio
import contextvars
import copy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import socket
import sqlite3
import subprocess
import sys
import unicodedata
from urllib.parse import parse_qsl, unquote, urlsplit

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
CAPTURES = contextvars.ContextVar("evaluation_page_captures", default=None)


def digest(raw):
    return hashlib.sha256(raw).hexdigest()


def read_json(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".new")
    temporary.write_text(json.dumps(value, ensure_ascii=False, indent=2, default=str) + "\n", encoding="utf-8")
    temporary.replace(path)


def source_identity():
    rows = []
    for path in sorted((ROOT / "src/local_crawler").rglob("*")):
        if path.is_file() and "__pycache__" not in path.parts and path.suffix not in {".pyc", ".pyo"}:
            rows.append({"path": path.relative_to(ROOT).as_posix(), "sha256": digest(path.read_bytes())})
    return {"files": rows, "bundle_sha256": digest(json.dumps(rows, sort_keys=True).encode())}


def url_key(url):
    """Compare parameter meanings; retain original requested/final URLs in evidence."""
    parts = urlsplit(url)
    return (parts.scheme.lower(), parts.netloc.lower(), unquote(parts.path),
            tuple(sorted(parse_qsl(parts.query, keep_blank_values=True))))


def plain(value):
    value = re.sub(r"\*\*|__|`+", "", str(value))
    return " ".join(unicodedata.normalize("NFC", value).split())


class ReplayGap(RuntimeError):
    """No preserved input exists; this is not an observed upstream failure."""


class NetworkGuard:
    def __init__(self):
        self.attempts, self.originals = [], []

    def __enter__(self):
        def denied(*args, **kwargs):
            self.attempts.append({"operation": "socket_or_DNS", "argument_type": type(args[0]).__name__ if args else None})
            raise RuntimeError("Evaluation prohibits network access")
        for owner, name in ((socket, "create_connection"), (socket, "getaddrinfo"),
                            (socket.socket, "connect"), (socket.socket, "connect_ex")):
            self.originals.append((owner, name, getattr(owner, name)))
            setattr(owner, name, denied)
        return self

    def __exit__(self, *_):
        for owner, name, method in reversed(self.originals):
            setattr(owner, name, method)


SYNTHETIC = {
    "mixed_korean_table": ("https://synthetic.example.test/guide.html", "text/html", """<html><head><title>합성 게임·역사 표</title></head><body><article>
<h1>합성 자료: 실제 작품 설정이 아님</h1><h2>엘든 링과 사이버펑크 2077</h2>
<p>엘든 링의 합성 피해량은 12.5%이며 효과는 중첩되지 않습니다. 사이버펑크 2077의 합성 항목은 공개 번역이 아닙니다.</p>
<h2>조선 왕조 실록</h2><p>조선 왕조 실록은 띄어쓰기 대응을 확인하는 합성 표제입니다.</p>
<table><tr><th>항목</th><th>값</th></tr><tr><td>피해량</td><td>12.5%</td></tr><tr><td>중첩</td><td>불가</td></tr></table>
</article></body></html>"""),
    "movie_metadata_only": ("https://synthetic.example.test/movie.html", "text/html", """<html><head><title>Synthetic Night</title>
<script type="application/ld+json">{"@context":"https://schema.org","@type":"Movie","name":"Synthetic Night","director":{"@type":"Person","name":"Director Literal"},"datePublished":"2001-07-20"}</script>
</head><body></body></html>"""),
}


def load_asset(definition):
    if definition["kind"] == "synthetic":
        url, mime, text = SYNTHETIC[definition["fixture"]]
        raw = text.encode("utf-8")
        return {"kind": "synthetic", "requested_url": url, "final_url": url,
                "content_type": mime, "raw_bytes": raw, "sha256": digest(raw), "status_code": 200}
    log = ROOT / definition["log"]
    rows = [json.loads(line) for line in log.read_text(encoding="utf-8-sig").splitlines() if line.strip()]
    selected = [row for row in rows if row.get("context") == definition["context"]
                and (not definition.get("url") or url_key(row.get("requested_url", "")) == url_key(definition["url"]))
                and row.get("network_call") is True]
    if len(selected) != 1:
        raise ValueError("Preserved request selector must identify exactly one native observation")
    row = copy.deepcopy(selected[0])
    row["kind"], row["capture_log"] = "native_capture", definition["log"]
    row["capture_row_sha256"] = digest(json.dumps(selected[0], sort_keys=True, ensure_ascii=False).encode())
    if definition.get("capture_row_sha256") and definition["capture_row_sha256"] != row["capture_row_sha256"]:
        raise ValueError("Preserved native request row hash mismatch")
    if row.get("raw"):
        path = (log.parent / row["raw"]).resolve()
        raw = path.read_bytes()
        if digest(raw) != row.get("sha256") or (definition.get("sha256") and digest(raw) != definition["sha256"]):
            raise ValueError("Preserved native raw SHA mismatch")
        row.update(raw_bytes=raw, raw_path=str(path.relative_to(ROOT)), raw_sha_verified=True)
    else:
        if not row.get("error_code"):
            raise ValueError("Native observation has neither raw bytes nor a preserved failure")
        row.update(raw_bytes=None, raw_sha_verified=None)
    return row


class ReplayFetcher:
    def __init__(self, assets):
        self.assets, self.calls, self.gaps = assets, [], []
        self.routes = {}
        for asset_id, asset in assets.items():
            for url in {asset["requested_url"], asset.get("final_url", asset["requested_url"])}:
                self.routes[url_key(url)] = (asset_id, asset)

    async def fetch(self, url, **options):
        from local_crawler.network import CrawlerNetworkError, FetchResult
        event = {"url": url, "options": options, "network": False}
        self.calls.append(event)
        pair = self.routes.get(url_key(url))
        if pair is None:
            self.gaps.append(url)
            event["outcome"] = "fixture_gap_not_native_failure"
            raise ReplayGap("No captured response for this exact URL/parameter meaning")
        asset_id, asset = pair
        event.update(asset=asset_id, capture_requested_url=asset["requested_url"],
                     capture_final_url=asset.get("final_url"), capture_kind=asset["kind"])
        if asset.get("raw_bytes") is None:
            event.update(outcome="preserved_native_failure", error_code=asset["error_code"])
            exc = CrawlerNetworkError(asset["error_code"], url=asset.get("final_url", url),
                                      status_code=asset.get("status_code"))
            exc.downloaded_bytes = asset.get("downloaded_bytes", 0)
            exc.download_charge_bytes = asset.get("download_charge_bytes", 0)
            raise exc
        raw = asset["raw_bytes"]
        if options.get("max_bytes") is not None and len(raw) > options["max_bytes"]:
            raise ReplayGap("Captured raw exceeds the current caller's byte cap")
        event.update(outcome="preserved_response", raw_sha256=digest(raw), bytes=len(raw))
        return FetchResult(asset.get("final_url", url), raw, asset.get("content_type") or "application/octet-stream",
                           asset.get("status_code", 200), asset.get("public_headers", {}),
                           asset.get("downloaded_bytes", len(raw)), asset.get("download_charge_bytes", len(raw)))

    def cached_sitemaps(self, _url):
        return []

    async def aclose(self):
        pass


def source_text(asset):
    raw = asset.get("raw_bytes")
    if raw is None:
        return ""
    if "html" in asset.get("content_type", ""):
        from lxml import html
        tree = html.fromstring(raw.decode("utf-8", errors="replace"))
        for node in tree.xpath("//script|//style|//noscript"):
            node.drop_tree()
        return plain(tree.text_content())
    return plain(raw.decode("utf-8-sig", errors="replace"))


def pointer(value, path):
    for part in path.strip("/").split("/"):
        part = part.replace("~1", "/").replace("~0", "~")
        value = value[int(part)] if isinstance(value, list) else value[part]
    return value


def assess(result, task, assets, captures, service):
    checks, observations = [], []
    def check(name, passed, **evidence):
        checks.append({"name": name, "passed": bool(passed), **evidence})
    check("status_contract", result.get("status") in task["expected_statuses"], observed=result.get("status"))
    check("trust_boundary", result.get("content_trust") == "untrusted_external_data")
    response_bytes = len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
    check("compact_response_within_48KiB", response_bytes <= 48 * 1024, bytes=response_bytes,
          scope="Product JSON only; protocol framing is root's separate transport test")
    if task.get("expect_body_sections"):
        check("body_sections_present", any(section.get("evidence_kind") == "source_passages" for section in result.get("sections", [])))
    if task.get("no_body_evidence"):
        check("no_article_body_claim", not any(page.get("evidence_kind") == "source_passages" or page.get("full_text") is True
                                               for page in result.get("pages", [])))
    if task.get("expect_no_sections"):
        check("no_sections", not result.get("sections"))
    bodies = {(page["url"], digest(page["markdown"].encode())): page for page in captures}
    for section in result.get("sections", []):
        page = bodies.get((section.get("url"), section.get("content_sha256")))
        start, end = section.get("char_range", [-1, -1])
        good = page is not None and 0 <= start <= end <= len(page["markdown"]) and page["markdown"][start:end] == section.get("text")
        check("exact_section_char_range_and_markdown_hash", good, url=section.get("url"),
              char_range=[start, end], content_sha256=section.get("content_sha256"))
        check("section_page_hash_coupling", any(row.get("url") == section.get("url") and row.get("content_sha256") == section.get("content_sha256")
                                                for row in result.get("pages", [])))
    for page in result.get("pages", []):
        raw_hash = page.get("raw_sha256")
        check("page_raw_sha_matches_preserved_input", raw_hash in {asset.get("sha256") for asset in assets.values() if asset.get("raw_bytes") is not None},
              url=page.get("url"), raw_sha256=raw_hash, content_sha256=page.get("content_sha256"))
        captured = bodies.get((page.get("url"), page.get("content_sha256")))
        if page.get("archive_saved") and captured:
            check("archived_raw_original_stored", page.get("raw_original_stored"))
            try:
                # _page is observed before deferred persistence. Re-read the
                # completed archive without altering that original observation.
                archived = service.archive.get(captured["url"], 24 * 3600)
                archived_hash = digest(archived["markdown"].encode()) if archived else None
                observed_hash = digest(captured["markdown"].encode())
                same_capture = archived_hash == observed_hash == page.get("content_sha256")
                check("archived_markdown_hash_matches_returned_and_observed", same_capture,
                      archived_sha256=archived_hash, observed_sha256=observed_hash,
                      returned_sha256=page.get("content_sha256"))
                original = service.originals.read(archived.get("original")) if same_capture else None
                check("archived_original_bytes_exact", original is not None and digest(original) == raw_hash)
            except (OSError, ValueError, TypeError) as exc:
                check("archived_original_bytes_exact", False, error_type=type(exc).__name__)
    extracted = plain("\n".join(page["markdown"] for page in captures))
    sections = plain("\n".join(row.get("text", "") for row in result.get("sections", [])))
    for criterion in task.get("criteria", []):
        asset = assets.get(criterion.get("asset"))
        if criterion["kind"] == "phrase":
            phrase = plain(criterion["value"])
            observation = {"kind": "limited_source_phrase_comparison", "phrase": criterion["value"],
                "raw_contains": phrase in source_text(asset), "markdown_contains": phrase in extracted,
                "returned_section_contains": phrase in sections}
            targets = criterion.get("required_targets", ["raw_contains", "markdown_contains"])
            check("prespecified_source_phrase", all(observation[target] for target in targets), **observation)
            observations.append(observation)
        elif criterion["kind"] == "json_pointer":
            original = json.loads(asset["raw_bytes"])
            actual = pointer(original, criterion["pointer"])
            matches = [row for page in result.get("pages", []) for row in page.get("structured_record", {}).get("observations", [])
                       if row.get("json_pointer") == criterion["pointer"]]
            check("raw_typed_json_pointer", type(actual) is type(criterion["expected"]) and actual == criterion["expected"]
                  and any(type(row.get("value")) is type(actual) and row.get("value") == actual for row in matches),
                  json_pointer=criterion["pointer"], raw_value=actual, returned_observations=matches)
        elif criterion["kind"] == "table_cell":
            from lxml import html
            tree = html.fromstring(asset["raw_bytes"].decode("utf-8"))
            table = tree.xpath("//table")[criterion["table_index"]]
            row = table.xpath(".//tr")[criterion["row"]]
            cells = [plain(cell.text_content()) for cell in row.xpath("./th|./td")]
            value = cells[criterion["column"]]
            expected = plain(criterion["expected_contains"])
            markdown_rows = [[plain(cell) for cell in line.strip().strip("|").split("|")]
                             for page in captures for line in page["markdown"].splitlines() if "|" in line]
            html_table_rows = []
            for page in captures:
                for block in re.findall(r"<table\b.*?</table\s*>", page["markdown"], re.IGNORECASE | re.DOTALL):
                    rendered = html.fromstring(block)
                    html_table_rows.extend([[plain(cell.text_content()) for cell in item.xpath("./th|./td")]
                                            for item in rendered.xpath(".//tr")])
            projected = any(len(candidate) > criterion["column"] and cells[0] in candidate[0]
                            and expected in candidate[criterion["column"]]
                            for candidate in [*markdown_rows, *html_table_rows])
            check("prespecified_table_cell", expected in value and projected,
                  table_index=criterion["table_index"], row=criterion["row"], column=criterion["column"],
                  raw_row_cells=cells, expected_contains=expected, rendered_table_row_found=projected,
                  rendered_markdown_rows=len(markdown_rows), rendered_html_rows=len(html_table_rows))
        elif criterion["kind"] == "evidence_kind":
            check("explicit_evidence_kind", any(row.get("evidence_kind") == criterion["value"] for row in result.get("pages", [])))
    with sqlite3.connect(service.settings.db_path) as connection:
        count = connection.execute("SELECT count(*) FROM archive_pages").fetchone()[0]
    if task.get("call", {}).get("save_to_archive") is False:
        check("nonpersistent_archive_rows_zero", count == 0, rows=count)
        check("nonpersistent_original_files_zero", not service.originals.root.exists())
    return {"contract_checks": checks, "contract_checks_pass": all(row["passed"] for row in checks),
        "limited_source_observations": observations,
        "semantic_assessment": {"status": "not_assessed", "note": "Only the prespecified literal/typed source observations and mechanical contracts above were checked. HTTP200, text length and lexical selection are not semantic or historical/scientific validity."}}


async def run_task(task, definitions, out):
    from local_crawler.config import Settings
    from local_crawler.service import CrawlerService
    assets = {name: load_asset(definitions[name]) for name in task.get("assets", [])}
    fetcher = ReplayFetcher(assets)
    folder = out / task["id"]
    folder.mkdir(parents=True, exist_ok=False)
    service = CrawlerService(Settings(db_path=folder / "isolated.db", document_root=folder / "inbox",
        app_mcp="off", browser=False), fetcher=fetcher, allow_local_files=False)
    captures, discovery_calls = [], []
    async def discovery(query, **options):
        discovery_calls.append({"query": query, "options": options, "network": False})
        if "discovery_capture" not in task:
            raise ReplayGap("No native discovery metadata was provided")
        definition = task["discovery_capture"]
        path = ROOT / definition["path"]
        raw = path.read_bytes()
        if digest(raw) != definition["sha256"]:
            raise ValueError("Discovery metadata SHA mismatch")
        return json.loads(raw)
    service.discovery.search = discovery
    token = CAPTURES.set(captures)
    result = None
    try:
        if "validation_cases" in task:
            cases = []
            for case in task["validation_cases"]:
                before = len(fetcher.calls)
                try:
                    await service.research_web(**case)
                    cases.append({"rejected": False, "fetch_calls": len(fetcher.calls) - before})
                except (ValueError, TypeError) as exc:
                    cases.append({"rejected": True, "exception_type": type(exc).__name__, "fetch_calls": len(fetcher.calls) - before})
            assessment = {"contract_checks_pass": all(c["rejected"] and not c["fetch_calls"] for c in cases),
                "validation_cases": cases, "semantic_assessment": {"status": "not_assessed"}}
        else:
            result = await service.research_web(**task["call"])
            write_json(folder / "response.json", result)
            assessment = assess(result, task, assets, captures, service)
            used = {row.get("asset") for row in fetcher.calls}
            expected_used = set(task.get("assets", []))
            usage_ok = expected_used <= used
            no_retries = all(sum(row.get("asset") == name for row in fetcher.calls) <= 1
                             for name, asset in assets.items() if asset.get("raw_bytes") is None)
            assessment["contract_checks"].extend([
                {"name": "all_declared_input_assets_exercised", "passed": usage_ok},
                {"name": "preserved_denials_not_retried", "passed": no_retries}])
            assessment["contract_checks_pass"] &= usage_ok and no_retries
        for page in captures:
            text = page["markdown"]
            target = folder / "markdown" / (digest(text.encode()) + ".md")
            target.parent.mkdir(exist_ok=True)
            target.write_text(text, encoding="utf-8", newline="")
        write_json(folder / "captured-pages.json", captures)
    except Exception as exc:
        assessment = {"contract_checks_pass": False, "runner_exception": type(exc).__name__,
            "message": str(exc)[:500], "semantic_assessment": {"status": "not_assessed"}}
    finally:
        CAPTURES.reset(token)
        await service.aclose()
    report = {"id": task["id"], "genres": task["genres"], "language": task["language"],
        "basis": task["basis"], "assessment": assessment, "fetch_calls": fetcher.calls,
        "fixture_gaps": fetcher.gaps, "fixture_gap_note": "Missing preserved inputs are not observed native failures.",
        "discovery_calls": discovery_calls,
        "inputs": {key: {k: v for k, v in asset.items() if k != "raw_bytes"} for key, asset in assets.items()}}
    write_json(folder / "assessment.json", report)
    return {"id": task["id"], "basis": task["basis"], "contract_checks_pass": assessment["contract_checks_pass"],
        "status": result.get("status") if result else None, "fixture_gaps": len(fetcher.gaps),
        "semantic_assessment": "not_assessed"}


async def run_all(args, spec, out):
    from local_crawler.devdocs import DevDocs
    original = DevDocs._page
    async def observed(instance, *values, **options):
        result = await original(instance, *values, **options)
        current = CAPTURES.get()
        if current is not None:
            current.append(copy.deepcopy(result[0]))
        return result
    before = source_identity()
    spec_before = digest(Path(args.spec).read_bytes())
    runner_before = digest(Path(__file__).read_bytes())
    write_json(out / "source-before.json", before)
    tasks = [task for task in spec["tasks"] if args.mode != "synthetic" or task["basis"] == "synthetic"]
    rows = []
    DevDocs._page = observed
    try:
        # Event-loop local wakeup sockets are bootstrapped before this guard.
        with NetworkGuard() as guard:
            for task in tasks:
                row = await run_task(task, spec["assets"], out)
                rows.append(row)
                print(json.dumps(row, ensure_ascii=False), flush=True)
    finally:
        DevDocs._page = original
    after = source_identity()
    write_json(out / "source-after.json", after)
    input_inventory = {}
    for row in rows:
        report = read_json(out / row["id"] / "assessment.json")
        for key, value in report["inputs"].items():
            input_inventory[key] = {name: value.get(name) for name in
                ("kind", "capture_log", "capture_row_sha256", "raw_path", "sha256", "raw_sha_verified", "error_code")}
    receipt = {"mode": args.mode, "final_run": args.mode == "final", "freeze_commit": args.freeze_commit,
        "spec_sha256": spec_before, "spec_unchanged": spec_before == digest(Path(args.spec).read_bytes()),
        "runner_sha256": runner_before, "runner_unchanged": runner_before == digest(Path(__file__).read_bytes()),
        "started_from_project": str(ROOT), "completed_at": datetime.now(timezone.utc).isoformat(),
        "tasks": rows, "source_before_sha256": before["bundle_sha256"], "source_after_sha256": after["bundle_sha256"],
        "input_inventory": input_inventory,
        "input_counts": {"synthetic": sum(value["kind"] == "synthetic" for value in input_inventory.values()),
            "native_raw_sha_verified": sum(value.get("raw_sha_verified") is True for value in input_inventory.values()),
            "native_preserved_denials": sum(bool(value.get("error_code")) for value in input_inventory.values())},
        "source_unchanged": before == after, "socket_network_attempts": guard.attempts,
        "network_guard_scope": "Python socket connect/connect_ex/create_connection and DNS getaddrinfo during task execution; not OS/native network tracing. Event-loop local wakeup initialization occurs before the guard.",
        "new_native_requests": 0, "dotenv_loaded": False, "operating_archive_accessed": False,
        "instrumentation": "Observational DevDocs._page wrapper copies returned Markdown; callbacks and responses are not replaced. Discovery is only replayed when compact native metadata is supplied.",
        "limitations": spec["limitations"]}
    write_json(out / "receipt.json", receipt)
    return int(bool(guard.attempts) or before != after or not receipt["spec_unchanged"] or not receipt["runner_unchanged"]
               or not all(row["contract_checks_pass"] for row in rows))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, default=ROOT / "docs/benchmarks/universal-crawler-20261208/spec.json")
    parser.add_argument("--out", type=Path, required=True)
    parser.add_argument("--mode", choices=("synthetic", "development", "final"), default="synthetic")
    parser.add_argument("--freeze-commit")
    args = parser.parse_args()
    args.out = args.out.resolve()
    if not args.out.is_relative_to((ROOT / "tmp").resolve()):
        parser.error("Evaluation output must be a new directory inside this project's tmp/")
    spec = read_json(args.spec)
    if len(spec["tasks"]) != 18 or len({task["id"] for task in spec["tasks"]}) != 18:
        parser.error("The fixed representative specification must have exactly18 distinct tasks")
    if args.mode == "final":
        if not args.freeze_commit:
            parser.error("Final evaluation requires ROOTFREEZE via --freeze-commit")
        head = subprocess.check_output(["git", "rev-parse", "HEAD"], cwd=ROOT, text=True).strip()
        requested = subprocess.check_output(["git", "rev-parse", args.freeze_commit], cwd=ROOT, text=True).strip()
        dirty = subprocess.check_output(["git", "status", "--porcelain", "--", "src/local_crawler"], cwd=ROOT, text=True)
        if head != requested or dirty.strip():
            parser.error("Final source must match the requested frozen commit with clean src/local_crawler")
    args.out.mkdir(parents=True, exist_ok=True)
    if (args.out / "receipt.json").exists():
        parser.error("Preserve existing evidence; choose a new output directory")
    return asyncio.run(run_all(args, spec, args.out))


if __name__ == "__main__":
    raise SystemExit(main())
