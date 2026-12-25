"""Run the official Firecrawl Python SDK against a local server, changing only the address and the key.

Needs an environment that has `firecrawl-py`; the product itself does not depend on it. The server is started in an
empty temporary project with another interpreter, so nothing of an installed copy is read or changed.

    python scripts/smoke_sdk.py --server-python path/to/python

Reads two public practice sites that invite automated reading (toscrape.com), example.com and one public form in PDF,
a few pages each.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request

ROOT = Path(__file__).resolve().parents[1]
PDF = "https://www.irs.gov/pub/irs-pdf/fw9.pdf"       # a public form of several pages
QUOTES, BOOKS, PLAIN = "https://quotes.toscrape.com/", "https://books.toscrape.com/", "https://example.com/"


def free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def wait_ready(port: int, process: subprocess.Popen, seconds: float = 60) -> None:
    limit = time.monotonic() + seconds
    while time.monotonic() < limit:
        if process.poll() is not None:
            raise SystemExit(f"The server ended with exit code {process.returncode}.")
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/health", timeout=2)
            return
        except urllib.error.HTTPError:
            return                      # it answers; the token is checked by the calls below
        except OSError:
            time.sleep(0.3)
    raise SystemExit("The server did not start in time.")


def small_pdf(pages: int) -> bytes:
    """A PDF whose pages say "Uploaded page N"."""
    kids = " ".join(f"{4 + 2 * at} 0 R" for at in range(pages))
    objects = ["<</Type/Catalog/Pages 2 0 R>>", f"<</Type/Pages/Count {pages}/Kids[{kids}]>>",
               "<</Type/Font/Subtype/Type1/BaseFont/Helvetica>>"]
    for at in range(pages):
        text = f"BT /F1 12 Tf 72 720 Td (Uploaded page {at + 1}) Tj ET"
        objects += [f"<</Type/Page/Parent 2 0 R/MediaBox[0 0 612 792]/Resources<</Font<</F1 3 0 R>>>>/Contents {5 + 2 * at} 0 R>>",
                    f"<</Length {len(text)}>>stream\n{text}\nendstream"]
    body, places = "%PDF-1.4\n", ["0000000000 65535 f \n"]
    for number, value in enumerate(objects, 1):
        places.append(f"{len(body):010} 00000 n \n")
        body += f"{number} 0 obj\n{value}\nendobj\n"
    return (f"{body}xref\n0 {len(places)}\n{''.join(places)}trailer<</Size {len(places)}/Root 1 0 R>>\n"
            f"startxref\n{len(body)}\n%%EOF").encode()


def checks(client):
    """(name, call, test of the answer). Every call is one a program written for Firecrawl makes."""
    from firecrawl.v2.types import ParseOptions, PDFParser, ScrapeOptions

    def page(doc):
        return bool(doc.markdown) and bool(doc.metadata) and doc.metadata.status_code == 200

    yield "scrape markdown", lambda: client.scrape(QUOTES, formats=["markdown", "links", "html"]), (
        lambda r: page(r) and "Einstein" in r.markdown and len(r.links) > 20 and "<" in r.html)
    yield "scrape options", lambda: client.scrape(
        QUOTES, formats=["markdown"], only_main_content=False, include_tags=[".quote"], exclude_tags=[".tags"]), (
        lambda r: page(r) and "Einstein" in r.markdown and "Top Ten tags" not in r.markdown)
    yield "scrape missing page", lambda: client.scrape(QUOTES + "no-such-page-404"), None
    yield "map", lambda: client.map(QUOTES, limit=50), lambda r: len(r.links) >= 10
    yield "crawl", lambda: client.crawl(QUOTES, limit=8, max_discovery_depth=2, poll_interval=1, timeout=180), (
        lambda r: r.status == "completed" and len(r.data) == 8 and all(page(doc) for doc in r.data))
    yield "crawl paths and options", lambda: client.crawl(
        BOOKS, limit=5, include_paths=["^/catalogue/page-"], max_discovery_depth=5, poll_interval=1, timeout=180,
        scrape_options=ScrapeOptions(formats=["markdown", "links"])), (
        lambda r: r.status == "completed" and r.data
        and all("/catalogue/page-" in doc.metadata.source_url or doc.metadata.source_url == BOOKS for doc in r.data))

    def started():
        job = client.start_crawl(QUOTES, limit=30)
        first = client.get_crawl_status(job.id)
        running = [item.id for item in client.active_crawls().crawls]
        stopped = client.cancel_crawl(job.id)
        return job, first, running, stopped, client.get_crawl_status(job.id)
    yield "start, status, active, cancel", started, (
        lambda r: r[0].id and r[1].status in {"scraping", "completed"} and r[0].id in r[2] and r[3]
        and r[4].status == "cancelled")
    yield "crawl errors", lambda: client.get_crawl_errors(client.start_crawl(PLAIN, limit=1).id), (
        lambda r: r.errors == [] and r.robots_blocked == [])
    yield "batch scrape", lambda: client.batch_scrape(
        [PLAIN, QUOTES, QUOTES + "page/2/"], formats=["markdown"], poll_interval=1, wait_timeout=180), (
        lambda r: r.status == "completed" and len(r.data) == 3 and all(page(doc) for doc in r.data))

    def upload(name, content, **options):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder) / name
            path.write_bytes(content)
            return client.parse(str(path), options=ParseOptions(**options)) if options else client.parse(str(path))
    note = ("<html><head><title>Note</title></head><body><article><h1>Note</h1><p>"
            + "The uploaded paragraph is read locally. " * 12 + "</p></article></body></html>").encode()
    yield "parse an upload", lambda: upload("note.html", note), lambda r: "uploaded paragraph" in r.markdown
    yield "parse a table", lambda: upload("stock.csv", "이름,수량\n사과,3\n배,4\n".encode()), lambda r: "사과" in r.markdown
    yield "parse a pdf with options", lambda: upload("a.pdf", small_pdf(3), formats=["markdown"], timeout=60_000, parsers=[
        PDFParser(mode="fast", max_pages=2, pages=True, page_markers=True)]), (
        lambda r: r.markdown.startswith("Uploaded page 1") and "<!-- page 2 -->" in r.markdown and "page 3" not in r.markdown
        and [(item.page_number, item.markdown) for item in r.pages] == [(1, "Uploaded page 1"), (2, "Uploaded page 2")]
        and r.metadata.num_pages == 2)
    yield "parse a pdf with blocks", lambda: upload("a.pdf", small_pdf(1), parsers=[PDFParser(blocks=True)]), (
        lambda r: [item.page_number for item in r.blocks] == [1])
    yield "parse an unknown file", lambda: upload("a.exe", b"MZ" + bytes(500)), None
    yield "parse formats", lambda: client.get_parse_formats(), lambda r: "hwp" in repr(r) and "docx" in repr(r)
    yield "scrape a pdf with options", lambda: client.scrape(PDF, formats=["markdown"], timeout=120_000, parsers=[
        PDFParser(mode="auto", max_pages=2, pages=True, blocks=True, page_markers=True)]), (
        lambda r: page(r) and "Taxpayer" in r.markdown and "<!-- page 2 -->" in r.markdown and len(r.pages) == 2
        and len(r.blocks) == 2 and r.metadata.num_pages == 2)
    yield "scrape a pdf without the parser", lambda: client.scrape(PDF, formats=["markdown"], parsers=["image"]), None
    yield "search", lambda: client.search("python programming language", limit=3), (
        lambda r: bool(r.web) and all(item.url.startswith("http") for item in r.web))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--server-python", default=sys.executable, help="interpreter that has local_crawler")
    parser.add_argument("--only", nargs="*", help="names of single checks")
    args = parser.parse_args()
    from firecrawl import Firecrawl

    token, port = secrets.token_urlsafe(24), free_port()
    results = {}
    with tempfile.TemporaryDirectory(prefix="lc-sdk-", ignore_cleanup_errors=True) as folder:
        env = {name: value for name, value in os.environ.items()
               if not name.startswith(("CRAWLER_", "MCP_", "OPENAI_", "FIRECRAWL_"))}
        env.update(MCP_BEARER_TOKEN=token, PYTHONUTF8="1", PYTHONPATH=str(ROOT / "src"))
        with open(Path(folder) / "server.log", "wb") as log:
            process = subprocess.Popen(
                [args.server_python, "-m", "local_crawler", "--project-dir", folder, "--transport", "http",
                 "--port", str(port)], cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            try:
                wait_ready(port, process)
                client = Firecrawl(api_key=token, api_url=f"http://127.0.0.1:{port}")
                for name, call, test in checks(client):
                    if args.only and name not in args.only:
                        continue
                    began = time.monotonic()
                    try:
                        answer = call()
                        problem = "an error was expected" if test is None else None if test(answer) else (
                            "unexpected answer: " + repr(answer)[:600])
                    except Exception as exc:
                        problem = None if test is None else f"{type(exc).__name__}: {exc}"[:600]
                    results[name] = {"ok": problem is None, "seconds": round(time.monotonic() - began, 1),
                                     **({"problem": problem} if problem else {})}
                    print(json.dumps({name: results[name]}, ensure_ascii=False), flush=True)
            finally:
                process.terminate()
                try:
                    process.wait(15)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(15)
        if not all(row["ok"] for row in results.values()):
            print((Path(folder) / "server.log").read_text("utf-8", "replace")[-3000:], file=sys.stderr)
    passed = bool(results) and all(row["ok"] for row in results.values())
    print(json.dumps({"ok": passed, "checks": len(results)}))
    return 0 if passed else 1


if __name__ == "__main__":
    raise SystemExit(main())
