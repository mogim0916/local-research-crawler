"""Run the official Firecrawl Python SDK against a local server, changing only the address and the key.

Needs an environment that has `firecrawl-py`; the product itself does not depend on it. The server is started in an
empty temporary project with another interpreter, so nothing of an installed copy is read or changed.

    python scripts/smoke_sdk.py --server-python path/to/python

Reads two public practice sites that invite automated reading (toscrape.com), example.com and one public form in PDF,
a few pages each. Use --only extraction agent actions sessions monitor for isolated checks with synthetic pages,
a browser stand-in and a loopback model. The action-site suite separately exercises a real browser.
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


def extraction_checks(client):
    from firecrawl.v2.methods.extract import wait_extract
    from firecrawl.v2.types import ScrapeOptions
    from pydantic import BaseModel

    class City(BaseModel):
        name: str

    url = "https://books.example/start"
    schema = {"type": "object", "properties": {"name": {"type": "string"}}}
    fmt = {"type": "json", "schema": schema}
    city = {"name": "서울"}
    yield "json dict", lambda: client.scrape(url, formats=[fmt]), lambda r: r.json == city
    yield "json Pydantic", lambda: client.scrape(url, formats=[{"type": "json", "schema": City}]), (
        lambda r: r.json == city or r.json == City(**city))
    yield "summary", lambda: client.scrape(url, formats=["summary"]), lambda r: r.summary == "서울"
    yield "question", lambda: client.scrape(url, formats=[{"type": "question", "question": "도시?"}]), (
        lambda r: r.answer == "서울")
    yield "highlights", lambda: client.scrape(url, formats=[{"type": "highlights", "query": "도시"}]), (
        lambda r: "도시 서울" in r.highlights)
    yield "json batch", lambda: client.batch_scrape(
        [url, "https://books.example/second"], formats=[fmt], poll_interval=1, wait_timeout=30), (
        lambda r: r.status == "completed" and {d.json["name"] for d in r.data} == {"서울", "東京"})
    yield "json crawl", lambda: client.crawl(
        url, limit=1, sitemap="skip", scrape_options=ScrapeOptions(formats=[fmt]), poll_interval=1, timeout=30), (
        lambda r: r.status == "completed" and r.data[0].json == city)

    def start_and_wait():
        job = client.start_extract([url], schema=schema, show_sources=True)
        current = client.get_extract_status(job.id)
        return current, wait_extract(client._v2_client.http_client, job.id, poll_interval=1, timeout=30)

    yield "extract start status wait", start_and_wait, (
        lambda r: r[0].status in {"processing", "completed"} and r[1].status == "completed" and r[1].data == city
        and r[1].sources["/name"] == [url] and r[1].tokens_used and r[1].credits_used == 0 and r[1].expires_at)
    yield "extract prompt", lambda: client.extract([url], prompt="도시", poll_interval=1, timeout=30), (
        lambda r: r.status == "completed" and r.data == city)


def agent_checks(client):
    url = "https://books.example/start"
    schema = {"type": "object", "properties": {"name": {"type": "string", "description": "도시 이름"}}}
    prompt = "도시 안내에 나온 도시 이름은 무엇인가요?"
    yield "agent", lambda: client.agent(
        prompt=prompt, urls=[url], schema=schema, strict_constrain_to_urls=True, effort="low",
        max_credits=1, poll_interval=1, timeout=30), (
        lambda r: r.status == "completed" and r.data == {"name": "서울"} and r.effort == "low"
        and r.model and r.credits_used == 0 and r.expires_at)

    def cancel():
        started = client.start_agent(prompt=prompt, urls=["https://books.example/slow"], strict_constrain_to_urls=True)
        current = client.get_agent_status(started.id)
        stopped = client.cancel_agent(started.id)
        return started, current, stopped, client.get_agent_status(started.id)

    yield "agent start status cancel", cancel, (
        lambda r: r[0].status == r[1].status == "processing" and r[2] and r[3].status == "failed"
        and "취소" in r[3].error)
    yield "agent list", lambda: client.list_agents(), (
        lambda r: r.success and [a.status for a in r.agents] == ["failed", "completed"]
        and r.agents[1].options.prompt == prompt)
    yield "extract without urls", lambda: client.extract(
        urls=None, prompt=prompt, schema=schema, show_sources=True, poll_interval=1, timeout=30), (
        lambda r: r.status == "completed" and r.data == {"name": "서울"} and r.sources["/name"] == [url])



def page_checks(client):
    base = "https://books.example/"
    screen = base + "screen"
    click = {"type": "click", "selector": "#go"}

    def tracked():
        fmt = {"type": "changeTracking", "tag": "주간", "modes": ["git-diff"]}
        return [client.scrape(base + "east", formats=["markdown", fmt]).change_tracking for _ in range(2)]

    yield "actions", lambda: client.scrape(screen, actions=[click, {"type": "scrape"}]), (
        lambda r: "둘째 화면" in r.markdown and "둘째 화면" in r.actions["scrapes"][0]["markdown"]
        and [v["kind"] for v in r.actions["outcomes"] if v["ok"]] == ["click", "scrape"])
    yield "actions changeTracking", tracked, (
        lambda r: [s["changeStatus"] for s in r] == ["new", "same"] and r[1]["previousScrapeAt"])

    def session():
        session = client.browser(ttl=180, activity_ttl=90)
        try:
            first = client.browser_execute(session.id, json.dumps({"url": screen}), timeout=20)
            active = client.list_browsers(status="active").sessions
            second = client.interact(session.id, code=json.dumps([click]))
        finally:
            closed = client.delete_browser(session.id)
        return (session.success and not session.cdp_url and not session.live_view_url
                and "첫 화면" in json.loads(first.output)["markdown"]
                and [s.id for s in active] == [session.id] and not active[0].cdp_url
                and "둘째 화면" in json.loads(second.output)["markdown"] and closed.success
                and not client.list_browsers(status="active").sessions)

    yield "sessions", session, bool

    def monitor():
        urls = [base + "east", base + "west"]
        item = client.create_monitor(name="도서관", schedule={"text": "매일 9시", "timezone": "Asia/Seoul"},
                                     targets=[{"type": "scrape", "urls": urls}])
        try:
            listed = client.list_monitors(limit=1, offset=0)
            updated = client.update_monitor(item.id, name="평일 안내")
            check = client.run_monitor(item.id)
            detail = client.get_monitor_check(item.id, check.id, limit=1, status="new")
            history = client.list_monitor_checks(item.id, limit=1)
            saved = client.get_monitor(item.id)
        finally:
            deleted = client.delete_monitor(item.id)
        return (item.schedule.cron and [m.id for m in listed] == [item.id] and deleted
                and updated.name == saved.name == "평일 안내" and saved.last_run_at
                and check.status == "completed" and check.summary.new == 2 and history[0].id == check.id
                and len(detail.pages) == 2 and {p.url for p in detail.pages} == set(urls)
                and all(p.status == "new" for p in detail.pages) and detail.next is None
                and not client.list_monitors())

    yield "monitor", monitor, bool


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--server-python", default=sys.executable, help="interpreter that has local_crawler")
    parser.add_argument("--only", nargs="*", help="names of single checks")
    args = parser.parse_args()
    results = {}
    if not args.only or "extraction" in args.only:
        run(args, results, extraction_checks)
    if not args.only or "agent" in args.only:
        run(args, results, agent_checks)
    page_groups = {"actions", "sessions", "monitor"}
    if not args.only or set(args.only) & page_groups:
        run(args, results, page_checks)
    if not args.only or set(args.only) - {"extraction", "agent"} - page_groups:
        run(args, results, checks)
    passed = bool(results) and all(row["ok"] for row in results.values())
    print(json.dumps({"ok": passed, "checks": len(results)}))
    return 0 if passed else 1


def run(args, results, cases):
    from firecrawl import Firecrawl

    token, port = secrets.token_urlsafe(24), free_port()
    with tempfile.TemporaryDirectory(prefix="lc-sdk-", ignore_cleanup_errors=True) as folder:
        env = {name: value for name, value in os.environ.items()
               if not name.startswith(("CRAWLER_", "MCP_", "OPENAI_", "FIRECRAWL_"))}
        env.update(MCP_BEARER_TOKEN=token, PYTHONUTF8="1", PYTHONPATH=str(ROOT / "src"))
        with open(Path(folder) / "server.log", "wb") as log:
            if cases is checks:
                command = ["-m", "local_crawler", "--project-dir", folder, "--transport", "http", "--port", str(port)]
            else:
                command = [str(ROOT / "tests" / "extraction_server.py"), str(port)]
                if cases is agent_checks:
                    command.append("--agent")
                if cases is page_checks:
                    command.append("--pages")
            process = subprocess.Popen(
                [args.server_python, *command], cwd=folder, env=env, stdin=subprocess.DEVNULL, stdout=log, stderr=log,
                creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
            try:
                try:
                    wait_ready(port, process, seconds=100)
                except SystemExit:
                    print((Path(folder) / "server.log").read_text("utf-8", "replace")[-3000:], file=sys.stderr)
                    raise
                client = Firecrawl(api_key=token, api_url=f"http://127.0.0.1:{port}")
                for name, call, test in cases(client):
                    if cases is checks and args.only and name not in args.only:
                        continue
                    if cases is page_checks and args.only and name.split()[0] not in args.only:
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


if __name__ == "__main__":
    raise SystemExit(main())
