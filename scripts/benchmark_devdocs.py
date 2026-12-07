"""Small, explicit live or preserved-input devdocs benchmark (never reads .env).

The frozen query specification is input only. Offline mode is the default and
replays only manifest-listed bytes, preserving failed/missing URLs as failures.
"""

from __future__ import annotations

import argparse
import asyncio
import hashlib
import json
from pathlib import Path
import sys
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from local_crawler.devdocs import DevDocs, RESPONSE_BYTES  # noqa: E402
from local_crawler.network import CrawlerNetworkError, FetchResult, SafeFetcher  # noqa: E402


class ReplayFetcher:
    def __init__(self, receipts):
        self.rows, self.calls = {}, []
        for receipt in receipts:
            document = json.loads(receipt.read_text(encoding="utf-8"))
            for row in document.get("captures", []):
                self.rows[row["requested"]] = row

    async def fetch(self, url, *, scope_prefix=None, respect_robots=True):
        self.calls.append(url)
        if url not in self.rows:
            raise CrawlerNetworkError("No preserved input for this URL.", status_code=404)
        row = self.rows[url]
        content = Path(row["raw"]).read_bytes()
        digest = hashlib.sha256(content).hexdigest()
        if digest != row["sha256"]:
            raise ValueError("Preserved input hash mismatch.")
        return FetchResult(row["final"], content, row["content_type"], row.get("status_code", 200), row.get("headers", {}))


async def benchmark(docs, specification, output):
    rows = []
    for mode in specification["modes"]:
        for query in specification["queries"]:
            started = time.monotonic()
            kwargs = {"site": specification["site"]}
            if mode in {"known_urls", "cached_no_network"}:
                kwargs["urls"] = specification["urls"]
            result = await docs.query_docs(query["query"], **kwargs)
            elapsed = time.monotonic() - started
            path = output / f'{mode}-{query["id"]}.json'
            encoded = json.dumps(result, ensure_ascii=False, indent=2).encode("utf-8")
            path.write_bytes(encoded)
            sections = "\n".join(section["text"] for section in result["sections"])
            markers = {marker: marker in sections for marker in query.get("markers", [])}
            size = len(json.dumps(result, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
            rows.append({"mode": mode, "query": query["id"], "status": result["status"],
                         "seconds": round(elapsed, 4), "response_bytes": size, "size_passed": size <= RESPONSE_BYTES,
                         "markers": markers, "all_markers_found": all(markers.values()) if markers else None,
                         "section_count": len(result["sections"]), "requests": result["limits"],
                         "source_information_complete": all(all(key in section for key in
                            ("url", "retrieved_at", "content_sha256", "http_etag", "http_last_modified", "version_label"))
                            for section in result["sections"]), "output": str(path)})
    return rows


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--spec", type=Path, default=Path("docs/benchmarks/devdocs-v1/queries.json"))
    parser.add_argument("--receipt", type=Path, action="append", default=[])
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--live", action="store_true", help="Explicit small live network benchmark; honors robots.")
    args = parser.parse_args()
    if not args.live and not args.receipt:
        parser.error("Offline mode requires at least one preserved-input --receipt.")
    if args.output.exists() and any(args.output.iterdir()):
        parser.error("Output directory must be empty; existing evidence is preserved.")
    args.output.mkdir(parents=True, exist_ok=True)
    spec_bytes = args.spec.read_bytes()
    specification = json.loads(spec_bytes)
    if args.live:
        async with SafeFetcher() as fetcher:
            rows = await benchmark(DevDocs(fetcher), specification, args.output)
    else:
        fetcher = ReplayFetcher(args.receipt)
        rows = await benchmark(DevDocs(fetcher), specification, args.output)
    receipt = {"mode": "live" if args.live else "offline_preserved_bytes", "spec_sha256": hashlib.sha256(spec_bytes).hexdigest(),
               "results": rows, "limits": "Offline timing excludes network. Missing captures remain missing; no discovery success is inferred.",
               "scientific_validity_assessed": False}
    (args.output / "receipt.json").write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"output": str(args.output), "cases": len(rows), "mode": receipt["mode"]}))


if __name__ == "__main__":
    asyncio.run(main())
