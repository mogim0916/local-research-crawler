"""PDF modes and OCR from the request to the answer. A stand-in parser reports OCR as the contract of the parsers says."""

import asyncio
import json
import time

import httpx
import pytest

from local_crawler import pdf_reading
from local_crawler.api_v2 import _format_stored_document, build_v2_router
from local_crawler.config import MIB, Settings
from local_crawler.crawl_contract import ReadOptions, ReadProblem
from local_crawler.document_base import EmptyPDFTextError, PdfOptions, parse_range
from local_crawler.network import SafeFetcher
from local_crawler.page_reader import ServicePageReader
from local_crawler.pdf_reading import answers, merged_reading, ocr_notice, ocr_summary, page_ranges, pdf_page_sizes
from local_crawler.server import TokenMiddleware
from local_crawler.service import CrawlerService
from pdf_factory import make_text_pdf

URL = "https://files.example/scan.pdf"
READY = {"ready": True, "reason": "", "install_command": "", "missing_packages": [], "folder": "", "models": []}
MISSING = READY | {"ready": False, "reason": "OCR 패키지가 없습니다. 설치: pip install x", "missing_packages": ["x"]}
REAL_PARSER = pdf_reading.parse_document_bytes


class StandIn:
    """Reads the text of a PDF for real; the pages in `scanned` have only a picture, and OCR has time for `room` of them."""

    def __init__(self, scanned=(), room=99):
        self.scanned, self.room, self.ready, self.calls = set(scanned), room, True, []

    def __call__(self, content, suffix, *, pdf=PdfOptions(), pages=None, **options):
        self.calls.append((pdf.mode, pages, pdf.seconds))
        page = REAL_PARSER(content, suffix, pdf=PdfOptions("fast"), pages=pages, **options)
        if suffix != ".pdf":
            return page
        total = page["page_count"]
        first, last = parse_range(pages, total)[:2] if pages else (1, total)
        window = range(first, last + 1)
        asked = [n for n in window if pdf.mode == "ocr" or pdf.mode == "auto" and n in self.scanned]
        done = asked[:self.room] if self.ready else []
        unread = [n for n in asked if n not in done]
        if set(window) <= self.scanned - set(done):
            raise EmptyPDFTextError(total)
        if asked:
            page["ocr"] = {"status": "done" if not unread else "partial" if self.ready else "unavailable", "pages": done,
                           "pages_not_read": unread, "reason": "" if not unread else "시간이 모자랐습니다." if self.ready
                           else MISSING["reason"]}
        if pdf.blocks:
            page["blocks"] = [{"page": n, "type": kind, "box": [0, 0, 306, 79.2], "markdown": text}
                              for n in window for kind, text in (("heading", f"Page body {n}"), ("footer", "nowhere"))]
        return page


@pytest.fixture
def parser(monkeypatch):
    stand_in = StandIn()
    monkeypatch.setattr(pdf_reading, "parse_document_bytes", stand_in)
    for module in ("api_v2", "pdf_reading"):
        monkeypatch.setattr(f"local_crawler.{module}.ocr_state", lambda: READY if stand_in.ready else MISSING)
    return stand_in


@pytest.fixture
async def service(tmp_path):
    fetched = []

    def site(request):
        fetched.append(request.url.path)
        if request.url.path == "/robots.txt":
            return httpx.Response(404)
        if request.url.path == "/page":
            return httpx.Response(200, html="<html><body><main><p>" + "도서관 안내입니다. " * 60 + "</p></main></body></html>")
        return httpx.Response(200, headers={"content-type": "application/pdf"},
                              content=make_text_pdf(6, lambda n: f"Page body {n}"))

    async def public(host, port):
        return ["93.184.216.34"]

    made = CrawlerService(Settings(db_path=tmp_path / "a.db", document_root=tmp_path, browser_mode="off"),
                          fetcher=SafeFetcher(transport=httpx.MockTransport(site), resolver=public, interval=0))
    made.fetched = fetched
    yield made
    await made.aclose()


# ---- Saved copies ----

def saved(**facts):
    return {"engine": "pypdf", "page_count": 4, "page_index": {str(n): [n, n + 1] for n in range(1, 5)}, **facts}


def ocr(status, pages, unread):
    return {"status": status, "pages": pages, "pages_not_read": unread, "reason": "이유"}


@pytest.mark.parametrize("page,mode,wanted,expected", [
    (saved(), "auto", None, True),
    (saved(), "fast", None, True),
    (saved(), "ocr", None, False),
    (saved(pdf_modes={"fast": [1, 2, 3, 4]}), "auto", None, True),
    (saved(pdf_modes={"fast": [1, 2, 3, 4]}, quality={"empty_text_pages": [3]}), "auto", None, False),
    (saved(pdf_modes={"fast": [1, 2, 3, 4]}, quality={"empty_text_pages": [3]}), "auto", [1, 2], True),
    (saved(pdf_modes={"ocr": [1, 2, 3, 4]}, ocr=ocr("done", [1, 2, 3, 4], [])), "ocr", None, True),
    (saved(pdf_modes={"ocr": [1, 2, 3, 4]}, ocr=ocr("done", [1, 2, 3, 4], [])), "auto", None, False),
    (saved(ocr=ocr("done", [2], [])), "fast", None, False),
    (saved(ocr=ocr("done", [2], [])), "fast", [1], True),
    (saved(ocr=ocr("partial", [1], [2, 3])), "auto", None, True),       # else it would begin again every time
    (saved(ocr=ocr("partial", [1], [2, 3])), "auto", [2, 3], False),
    (saved(ocr=ocr("partial", [1], [2, 3])), "auto", [1, 4], True),
    (saved(ocr=ocr("unavailable", [], [2])), "auto", None, False),      # it is installed by now
])
def test_which_saved_copy_answers(parser, page, mode, wanted, expected):
    assert answers(page, PdfOptions(mode), wanted) is expected


def test_a_copy_without_ocr_stays_while_ocr_is_missing_and_blocks_are_never_saved(parser):
    parser.ready = False
    assert answers(saved(ocr=ocr("unavailable", [], [2])), PdfOptions(), None)
    assert not answers(saved(), PdfOptions(blocks=True), None)


def test_two_windows_of_one_scan_add_up():
    first = {"ocr": ocr("partial", [1, 2], [3, 4])}
    joined = merged_reading(first, {"ocr": ocr("done", [3, 4], [])}, [3, 4])
    assert joined["ocr"] == {"status": "done", "pages": [1, 2, 3, 4], "pages_not_read": [], "reason": ""}
    assert merged_reading(first, {}, [3, 4])["ocr"]["pages"] == [1, 2]
    assert merged_reading(first, {}, [1, 2, 3, 4]) == {}
    assert merged_reading({"pdf_modes": {"ocr": [1, 2]}}, {"pdf_modes": {"fast": [2]}}, [2])["pdf_modes"] == {
        "fast": [2], "ocr": [1]}


def test_what_the_reader_is_told():
    assert page_ranges([7, 1, 2, 3, 3]) == "1-3, 7"
    page = {"ocr": ocr("partial", [1, 2], [*range(3, 700)])}
    summary = ocr_summary(page)
    assert summary["next_pages"] == "3-302" and "1-2쪽" in summary["notice"] and "틀릴 수 있" in summary["notice"]
    scattered = {"ocr": ocr("partial", [*range(1, 3000, 2)], [*range(2, 3000, 2)])}
    assert len(json.dumps(ocr_summary(scattered), ensure_ascii=False)) < 1500
    assert ocr_summary({}) is None and ocr_notice({}) == ""


def test_page_sizes_are_those_of_the_upright_page():
    assert pdf_page_sizes(make_text_pdf(2, lambda n: "x"), [1, 2, 9]).keys() == {1, 2}
    assert pdf_page_sizes(b"%PDF-1.4 broken", [1]) == {}


# ---- Tools ----

async def test_a_scan_is_read_in_steps_from_one_download(parser, service):
    parser.scanned, parser.room = {2, 3, 4, 5}, 2
    first = await service.parse_document(URL)
    assert first["ocr"]["status"] == "partial" and first["ocr"]["next_pages"] == "4-5"
    assert "pdf_modes" not in first
    again = await service.parse_document(URL)
    assert again["ocr"]["next_pages"] == "4-5" and len(parser.calls) == 1
    second = await service.parse_document(URL, pages=first["ocr"]["next_pages"])
    assert second["ocr"] == {"status": "done", "pages": "2-5", "pages_not_read": "", "reason": "", "next_pages": None,
                             "notice": second["ocr"]["notice"]}
    assert service.fetched.count("/scan.pdf") == 1 and len(parser.calls) == 2
    kept = await asyncio.to_thread(service.read_archive, URL) if not asyncio.iscoroutinefunction(
        service.read_archive) else await service.read_archive(URL)
    assert kept["ocr"]["status"] == "done"


async def test_the_mode_of_a_tool_reaches_the_parser_with_a_bounded_time(parser, service):
    for tool in (service.parse_document, service.scrape_url):
        for mode in ("fast", "ocr"):
            answer = await tool(URL, pdf_mode=mode)
            assert ("ocr" in answer) is (mode == "ocr")
            assert parser.calls[-1][0] == mode and 0 < parser.calls[-1][2] < 50
    with pytest.raises(ValueError, match="pdf_mode"):
        await service.parse_document(URL, pdf_mode="best")


async def test_an_empty_scan_says_what_helps(parser, service):
    parser.scanned, parser.ready = {1, 2, 3, 4, 5, 6}, False
    with pytest.raises(EmptyPDFTextError, match="pip install x") as caught:
        await service.parse_document(URL)
    assert caught.value.error_code == "pdf_no_extracted_text"
    with pytest.raises(EmptyPDFTextError, match="auto나 ocr"):
        await service.parse_document(URL, pdf_mode="fast")


async def test_an_inbox_file_is_known_by_its_bytes(parser, service, tmp_path):
    (tmp_path / "보고서.docx").write_bytes(make_text_pdf(2, lambda n: f"Inside {n}"))
    (tmp_path / "표#1.csv").write_text("이름,수량\n사과,3\n배,4\n", encoding="utf-8")
    (tmp_path / "그냥.bin").write_bytes(b"\x7fELF" + bytes(50))
    service.allow_local_files = True
    answer = await service.parse_document("보고서.docx", pdf_mode="ocr")
    assert answer["engine"] == "pypdf" and answer["ocr"]["pages"] == "1-2"
    assert "사과" in (await service.parse_document("표#1.csv"))["markdown"]
    with pytest.raises(ValueError):
        await service.parse_document("그냥.bin")


async def test_an_inbox_scan_is_recognised_once_until_its_bytes_change(parser, service, tmp_path):
    service.allow_local_files, parser.scanned = True, {2}
    scan = tmp_path / "scan.pdf"
    scan.write_bytes(make_text_pdf(3, lambda n: f"Page body {n}"))
    first, again = [await service.parse_document("scan.pdf") for _ in range(2)]
    assert again["ocr"] == first["ocr"] and again["markdown"] == first["markdown"] and len(parser.calls) == 1
    assert "ocr" not in await service.parse_document("scan.pdf", pdf_mode="fast") and len(parser.calls) == 2
    scan.write_bytes(make_text_pdf(3, lambda n: f"Other body {n}"))
    assert "Other body 3" in (await service.parse_document("scan.pdf"))["markdown"] and len(parser.calls) == 3


async def test_a_document_that_takes_too_long_ends_with_a_reason(monkeypatch, service):
    monkeypatch.setattr(pdf_reading, "parse_document_bytes", lambda *a, **k: time.sleep(1.5))
    monkeypatch.setattr("local_crawler.service.PDF_TOOL_SECONDS", 0.4)
    monkeypatch.setattr("local_crawler.service.LEAST_READING_SECONDS", 0.4)
    began = time.monotonic()
    with pytest.raises(ValueError, match="제한 시간") as caught:
        await service.parse_document(URL)
    assert time.monotonic() - began < 1.4 and caught.value.error_code == "timeout"


# ---- The page reader and Firecrawl's API ----

async def test_the_reader_refuses_formats_that_are_not_wanted_even_when_saved(parser, service):
    reader = ServicePageReader(service)
    assert "Page body 1" in (await reader.read(URL, ReadOptions())).markdown
    for age in (3600, 0):
        with pytest.raises(ReadProblem) as caught:
            await reader.read(URL, ReadOptions(read_pdf=False, max_age_seconds=age))
        assert caught.value.code == "unsupported" and "형식" in str(caught.value)


@pytest.fixture
async def api(service):
    from fastapi import FastAPI

    app = FastAPI()
    app.include_router(build_v2_router(service=service, manager=None, reader=ServicePageReader(service),
                                       settings=service.settings))
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://127.0.0.1") as client:
        async def scrape(options=None, url=URL, **more):
            return await client.post("/v2/scrape", json={"url": url, "parsers": [{"type": "pdf", **(options or {})}], **more})

        async def parse(content=None, name="a.pdf", mime="application/pdf", **options):
            return await client.post("/v2/parse", files={"file": (name, content or make_text_pdf(3, lambda n: f"Page body {n}"),
                                                                  mime)}, data={"options": json.dumps(options)})
        yield client, scrape, parse


@pytest.mark.parametrize("route", ["scrape", "parse"])
async def test_the_pages_of_a_pdf_in_firecrawls_shape(parser, api, route):
    _, scrape, parse = api

    async def ask(**options):
        answer = await (scrape(options) if route == "scrape" else parse(parsers=[{"type": "pdf", **options}]))
        assert answer.status_code == 200, answer.text
        return answer.json()["data"]

    plain = await ask()
    assert "## Page" not in plain["markdown"] and "<!-- page" not in plain["markdown"] and "Page body 2" in plain["markdown"]
    assert not {"pages", "blocks"} & plain.keys() and not {"pdfPages", "pdfBlocks"} & plain["metadata"].keys()
    marked = await ask(pageMarkers=True, pages=True, maxPages=2)
    assert marked["markdown"].count("\n\n---\n\n<!-- page 2 -->\n\nPage body 2") == 1
    assert not marked["markdown"].startswith("<!--") and "Page body 3" not in marked["markdown"]
    assert [row["pageNumber"] for row in marked["pages"]] == [1, 2] and marked["pages"][1]["markdown"].strip() == "Page body 2"
    assert marked["metadata"]["numPages"] == 2 and marked["metadata"]["totalPages"] == (6 if route == "scrape" else 3)


@pytest.mark.parametrize("route", ["scrape", "parse"])
async def test_blocks_point_into_the_markdown(parser, api, route):
    _, scrape, parse = api
    options = {"blocks": True, "mode": "ocr", "maxPages": 2}
    answer = await (scrape(options) if route == "scrape" else parse(parsers=[{"type": "pdf", **options}]))
    data = answer.json()["data"]
    assert [page["pageNumber"] for page in data["blocks"]] == [1, 2]
    head, foot = data["blocks"][1]["items"]
    start, end = head["markdownSpan"]
    assert data["markdown"][start:end] == head["content"] == "Page body 2"
    assert (head["id"], head["type"], head["source"]) == ("p2.b0", "section_header", "layout_ocr")
    assert head["bbox"][0] == 0 and 0 < head["bbox"][2] <= 1 and data["blocks"][1]["width"] > 100
    assert foot["type"] == "page_footer" and foot["markdownSpan"] is None and foot["readingOrder"] == 1


async def test_blocks_leave_no_trace_in_the_archive(parser, api, service):
    _, scrape, _ = api
    assert (await scrape({"blocks": True})).status_code == 200
    kept = service.archive.get_stored(URL, 3600)
    assert not {"blocks", "page_sizes"} & kept.keys()


async def test_ocr_is_told_in_warning_and_metadata(parser, api):
    _, scrape, parse = api
    parser.scanned, parser.room = {2, 3}, 1
    for data in ((await scrape()).json()["data"], (await parse()).json()["data"]):
        assert data["metadata"]["ocr"]["pages"] == [2] and data["metadata"]["ocr"]["pagesNotRead"] == [3]
        assert "숫자와 글자가 틀릴 수" in data["warning"] and "시간이 모자랐습니다" in data["warning"]


async def test_the_time_of_the_request_bounds_the_parser(parser, api):
    _, scrape, parse = api
    await scrape(timeout=5000)
    await parse(timeout=4000)
    assert [seconds < limit for (_, _, seconds), limit in zip(parser.calls, (5, 4), strict=True)] == [True, True]


async def test_what_cannot_be_done_is_a_clear_error(parser, api):
    client, scrape, parse = api
    for options in ({"maxPages": 0}, {"maxPages": 301}, {"mode": "slow"}, {"blocks": 1}, {"colour": True}):
        assert (await scrape(options)).status_code == 400
    empty = await parse(parsers=[])
    assert empty.status_code == 400 and "base64" in empty.json()["error"]
    refused = await parse(parsers=["image"])
    assert refused.status_code == 400 and refused.json()["code"] == "UNSUPPORTED_FILE_TYPE"
    refused = await client.post("/v2/scrape", json={"url": URL, "parsers": ["image"]})
    assert refused.status_code == 400
    parser.ready = False
    for answer in (await scrape({"mode": "ocr"}), await parse(parsers=["image"]), await parse(parsers=[{"type": "pdf", "mode": "ocr"}])):
        assert answer.status_code == 400 and answer.json()["code"] == "OCR_UNAVAILABLE"
        assert "pip install x" in answer.json()["error"]
    parser.scanned = {1, 2, 3}
    empty = await parse()
    assert empty.json()["code"] == "EMPTY_DOCUMENT" and "pip install x" in empty.json()["error"]


async def test_uploads_of_other_formats_and_the_list_of_formats(parser, api):
    client, _, parse = api
    table = await parse("이름,수량\n사과,3\n배,4\n".encode(), "재고.csv", "text/csv")
    assert table.status_code == 200 and "사과" in table.json()["data"]["markdown"]
    assert table.json()["data"]["metadata"]["sourceFile"] == "재고.csv"
    windows = await parse("이름,수량\n사과,3\n배,4\n".encode(), "재고.csv", "application/vnd.ms-excel")
    assert windows.status_code == 200 and "사과" in windows.json()["data"]["markdown"]
    answer = await client.get("/v2/parse/formats")
    rows = {row["format"]: row for row in answer.json()["data"]["formats"]}
    assert {"pdf", "docx", "doc", "hwp", "hwpx", "pptx", "xlsx", "csv", "image", "html"} <= rows.keys()
    assert rows["pdf"] == {"format": "pdf", "kind": "document", "extensions": [".pdf"], "mimeTypes": ["application/pdf"],
                           "available": True}
    assert rows["image"]["kind"] == "image" and "max-age" in answer.headers["cache-control"]


async def test_an_uploaded_page_keeps_the_limit_of_a_page(parser, api, service):
    _, _, parse = api
    page = b"<html><body><p>" + b"text " * (service.settings.max_download_bytes // 5 + 10)
    assert len(page) < 50 * MIB
    assert (await parse(page, "a.html", "text/html")).status_code == 413


def test_the_stored_pdf_of_a_job_gets_the_same_shape():
    doc = {"markdown": "## Page 1\n\n하나\n\n## Page 2\n\n둘", "warning": "앞", "metadata": {
        "sourceURL": URL, "contentType": "application/pdf", "pdfPages": [[1, 11, 13], [2, 26, 27]],
        "pdfBlocks": {"items": [{"page": 2, "type": "list", "box": [0, 0, 1, 1], "markdown": "둘"}], "sizes": {}}}}
    plain = _format_stored_document(doc, None)
    assert plain["markdown"] == "하나\n\n둘" and plain["warning"] == "앞" and "blocks" not in plain
    assert plain["metadata"] == {"sourceURL": URL, "contentType": "application/pdf"}
    asked = _format_stored_document(doc, {"parsers": [{"type": "pdf", "pages": True, "blocks": True, "pageMarkers": True}]})
    assert asked["markdown"] == "하나\n\n---\n\n<!-- page 2 -->\n\n둘" and asked["pages"][1]["markdown"] == "둘"
    item = asked["blocks"][1]["items"][0]
    assert item["bbox"] is None and asked["markdown"][slice(*item["markdownSpan"])] == "둘"
    assert doc["metadata"]["pdfPages"]         # what is stored stays


async def test_an_upload_reaches_the_route_as_a_stream_behind_the_token():
    seen = []

    async def app(scope, receive, send):
        seen.append(await receive())

    middleware = TokenMiddleware(app, "t" * 32, body_limit=lambda path: None)
    messages = iter([{"type": "http.request", "body": b"a", "more_body": True}])

    async def receive():
        return next(messages)

    sent = []

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "path": "/v2/parse", "method": "POST", "headers": []}
    await middleware(scope, receive, send)
    assert sent[0]["status"] == 401 and not seen
    await middleware(scope | {"headers": [(b"authorization", b"Bearer " + b"t" * 32)]}, receive, send)
    assert seen == [{"type": "http.request", "body": b"a", "more_body": True}]


async def test_a_picture_without_ocr_says_how_to_install_it(parser, monkeypatch, service):
    from local_crawler import acquire, document_formats, page_reader, page_scrape

    parser.ready = False
    for module in (page_scrape, page_reader):
        monkeypatch.setattr(module, "ocr_state", lambda: MISSING)
    monkeypatch.setitem(document_formats.BY_SUFFIX, "png", document_formats.KNOWN["png"])   # as with the packages
    monkeypatch.setattr(acquire, "document_suffix", lambda *a: ".png")
    with pytest.raises(ReadProblem) as caught:
        await ServicePageReader(service).read(URL, ReadOptions())
    assert caught.value.code == "unsupported" and "pip install x" in str(caught.value)


async def test_a_slow_site_does_not_use_up_the_time_of_the_parser(parser, monkeypatch, service):
    monkeypatch.setattr("local_crawler.service.PDF_TOOL_SECONDS", 0.001)
    assert "Page body 1" in (await service.parse_document(URL))["markdown"]
    assert 15 < parser.calls[0][2] < 20
