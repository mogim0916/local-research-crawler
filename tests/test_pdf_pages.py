"""PDFs through the one door: which reader gives each page, what is said about it, and what breaks nothing."""

import asyncio
from concurrent.futures import ThreadPoolExecutor
from io import BytesIO
import sys
import threading
import time

import pytest
from pypdf import PdfReader
from pypdf.constants import UserAccessPermissions

from local_crawler import documents, ocr, pdf_layout_worker, pdf_pages
from local_crawler._parser_workers import ParserSlot, run_parser
from local_crawler.document_base import DocumentParseError, EmptyPDFTextError, PdfOptions
from local_crawler.documents import document_index, parse_document_bytes, pdf_quotation_limits
from local_crawler.native_process import NativeWorker, command
from local_crawler.page_reader import _classify
from test_documents import make_pdf
from test_pdf_layout import PROSE, Page, build, layered

SOURCE = command("ocr_worker", "--ocr-worker")[-1]
# The real layout process, with one page (counted from 0) that does something bad.
BAD_PAGE = """
import sys; sys.path.insert(0, sys.argv[1]); import os, time
from local_crawler import pdf_layout, pdf_layout_worker
read = pdf_layout.read_page
def bad(document, index, *, deadline):
    if index == {index}: {deed}
    return read(document, index, deadline=deadline)
pdf_layout.read_page = bad
os._exit(pdf_layout_worker.main())
"""
FAKE_OCR = r"""
import json, os, struct, sys, time
def send(m):
    d = json.dumps(m).encode(); sys.stdout.buffer.write(struct.pack(">I", len(d)) + d); sys.stdout.buffer.flush()
send({"ready": True})
while head := sys.stdin.buffer.read(4):
    ask = json.loads(sys.stdin.buffer.read(struct.unpack(">I", head)[0]))
    if ask["size"] is not None: sys.stdin.buffer.read(ask["size"])
    for n in ask["numbers"]:
        if n == CRASH: os._exit(3)
        time.sleep(600 if n == STUCK else PAUSE)
        text = "" if n == BLANK else f"scan read {n}"
        send({"number": n, "size": [612, 792], "reading": {"width": 1700, "height": 2200, "angle": 0,
            "lines": [[text, [0, 0, 1, 1], 0.9]] if text else [], "markdown": text, "confidence": 0.9, "warnings": ["note"] if n == 2 else [],
            "blocks": [["paragraph", [170, 220, 340, 440], text]] if text else []}})
    send({"done": True})
"""


def scan() -> Page:
    return Page().picture(0, 0, 612, 792)


def text_page(number: int) -> Page:
    page = Page()
    page.lines(72, 100, [f"{line} {number}" for line in PROSE])
    return page


def mixed() -> bytes:
    return build(text_page(1), scan(), text_page(3), scan(), scan())


def parse(content, **options):
    pages = options.pop("pages", None)
    return parse_document_bytes(content, ".pdf", pages=pages, pdf=PdfOptions(**options))


def readers(result) -> list[tuple[int, str]]:
    return [(item["page_number"], item["reader"]) for item in result["page_text_metrics"]]


@pytest.fixture
def bad_layout(monkeypatch):
    made = []

    def make(index: int, deed: str) -> NativeWorker:
        script = BAD_PAGE.format(index=index, deed=deed)
        made.append(NativeWorker(lambda: [sys.executable, "-I", "-c", script, SOURCE]))
        monkeypatch.setattr(pdf_layout_worker, "worker", made[-1])
        return made[-1]
    yield make
    for worker in made:
        worker.close()


@pytest.fixture
def fake_ocr(monkeypatch, tmp_path):
    def make(crash: int = 0, pause: float = 0, blank: int = 0, stuck: int = 0):
        script = f"CRASH, PAUSE, BLANK, STUCK = {crash}, {pause}, {blank}, {stuck}\n" + FAKE_OCR
        monkeypatch.setenv("CRAWLER_OCR_MODELS", str(tmp_path))
        monkeypatch.setattr(ocr, "ocr_status", lambda models: {"ready": True, "reason": ""})
        monkeypatch.setattr(ocr, "_command", lambda models: [sys.executable, "-I", "-c", script])
        # The first page of a test must not pay for the start of the process.
        ocr.read_pdf_pages(b"x", [99], timeout=60)
    yield make
    ocr.shared_worker().close()


@pytest.fixture
def no_ocr(monkeypatch):
    monkeypatch.setattr(ocr, "ocr_status", lambda models: {"ready": False, "reason": "설치: pip install X"})


# ---------------------------------------------------------------- the layout process

def test_the_text_comes_by_position_and_old_and_new_pages_find_their_offsets():
    result = parse(build(text_page(1), Page(), text_page(3)))
    assert result["engine"] == "pdf_layout" and "ocr" not in result and "blocks" not in result
    assert result["markdown"].startswith("## Page 1\n\n" + PROSE[0]) and readers(result) == [
        (1, "pdf_layout"), (2, "pdf_layout"), (3, "pdf_layout")]
    index = document_index(result)
    assert result["markdown"][slice(*index["3"])].endswith(PROSE[-1] + " 3") and index["2"][0] == index["2"][1]
    limits = pdf_quotation_limits(result)
    assert limits["quote_eligible"] is False and "table_structure_unverified" in limits["layout_limits"]
    assert "tables_not_reconstructed" not in limits["layout_limits"] and "no_ocr" in limits["layout_limits"]
    old = {**result, "engine": "pypdf", "page_text_metrics": [
        {key: value for key, value in item.items() if key != "reader"} for item in result["page_text_metrics"]]}
    assert document_index(old) == index and "tables_not_reconstructed" in pdf_quotation_limits(old)["layout_limits"]


@pytest.mark.parametrize("deed", ["os._exit(3)", "raise MemoryError"])
def test_a_page_that_ends_the_process_is_read_by_the_other_reader(bad_layout, deed):
    bad_layout(1, deed)
    result = parse(build(*map(text_page, range(1, 5))))
    assert readers(result) == [(1, "pdf_layout"), (2, "pypdf"), (3, "pdf_layout"), (4, "pdf_layout")]
    assert all(f"{PROSE[0]} {number}" in result["markdown"] for number in range(1, 5))
    assert any("without their layout" in warning and "(pages 2)" in warning for warning in result["warnings"])


def test_a_process_killed_in_the_middle_of_a_document(bad_layout):
    worker = bad_layout(2, "time.sleep(600)")
    parse(build(text_page(1)))                                  # the process is running
    killer = threading.Timer(3, worker._idle[0].child.kill)
    killer.start()
    result = parse(build(*map(text_page, range(1, 5))))
    killer.join()
    assert readers(result) == [(1, "pdf_layout"), (2, "pdf_layout"), (3, "pypdf"), (4, "pdf_layout")]


def test_a_page_that_hangs_is_given_up_after_its_silence(bad_layout, monkeypatch):
    bad_layout(0, "time.sleep(600)")
    monkeypatch.setattr(pdf_layout_worker, "SILENCE", 3)
    assert readers(parse(build(text_page(1), text_page(2)))) == [(1, "pypdf"), (2, "pdf_layout")]


def test_the_time_limit_in_the_middle_keeps_what_was_read_and_names_the_rest(bad_layout):
    bad_layout(1, "time.sleep(600)")
    pdf_layout_worker.read_layout(build(text_page(1)), 1, 1, seconds=60)           # the process has started
    start = time.monotonic()
    result = parse(build(*map(text_page, range(1, 4))), seconds=4)
    assert time.monotonic() - start < 25
    # The other reader had the rest of the time; what it did not reach is a gap that can be asked for.
    read = [number for number, _ in readers(result)] if result else []
    assert read and all(f"{PROSE[0]} {number}" in result["markdown"] for number in read)


def test_pages_that_no_reader_reached_are_a_gap_and_come_next(monkeypatch):
    monkeypatch.setattr(pdf_layout_worker, "read_layout", lambda *args, **options: {
        1: {"text_state": "text", "facts": {}, "markdown": "first", "blocks": []},
        2: {"text_state": "no_text", "facts": {"skipped": "deadline"}, "markdown": "", "blocks": []}})
    clock = iter([0.0])
    monkeypatch.setattr(pdf_pages.time, "monotonic", lambda: next(clock, 1000.0))
    result = parse(build(*map(text_page, range(1, 5))))
    monkeypatch.undo()
    assert result["markdown"] == "## Page 1\n\nfirst\n\n[Pages 2-4 not extracted]"
    assert result["next_pages"] == "2-4" and result["coverage"]["status"] == "partial" and result["full_text"] is False
    assert document_index(result) == {"1": [0, 16]} and pdf_quotation_limits(result)["coverage"]["unobserved_pages"] == 3
    assert any("could not be read (pages 2, 3, 4)" in warning for warning in result["warnings"])


def test_a_child_that_never_answers_leaves_the_document_to_the_other_reader(monkeypatch):
    monkeypatch.setattr(pdf_layout_worker, "worker", NativeWorker(lambda: [sys.executable, "-I", "-c", "import time; time.sleep(600)"]))
    start = time.monotonic()
    result = parse(build(text_page(1), text_page(2)), seconds=6)
    assert time.monotonic() - start < 25
    assert result["engine"] == "pypdf" and readers(result) == [(1, "pypdf"), (2, "pypdf")]


def test_two_documents_at_once_do_not_mix():
    contents = [build(*(text_page(100 * document + page) for page in range(1, 9))) for document in (1, 2, 3)]
    with ThreadPoolExecutor(3) as pool:
        results = list(pool.map(parse, contents))
    for document, result in enumerate(results, 1):
        assert result["engine"] == "pdf_layout"
        assert [f"{PROSE[0]} {100 * other + 1} " in result["markdown"] + " " for other in (1, 2, 3)] == [
            other == document for other in (1, 2, 3)]


async def test_a_cancelled_caller_returns_at_once_and_the_next_document_is_read(bad_layout, monkeypatch):
    bad_layout(0, "time.sleep(600)")
    monkeypatch.setattr(pdf_layout_worker, "SILENCE", 3)
    slot = ParserSlot(1)
    task = asyncio.create_task(run_parser(slot, parse, build(text_page(1))))
    await asyncio.sleep(1)
    start = time.monotonic()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert time.monotonic() - start < 1 and slot.locked()
    result = await run_parser(slot, parse, build(text_page(2), text_page(3)))
    assert readers(result) == [(1, "pypdf"), (2, "pdf_layout")]


def test_a_negation_drawn_last_stands_where_the_page_shows_it():
    page = Page().text(72, 100, "An origin server").text(222, 100, "perform the requested method.").text(156, 100, "MUST NOT", 12, "B")
    result = parse(build(page))
    text = result["markdown"].replace("*", "")
    assert "An origin server MUST NOT perform the requested method." in text
    assert pdf_quotation_limits(result)["quote_eligible"] is False


# ---------------------------------------------------------------- when to look again

def test_content_that_only_the_tolerant_reader_finds_is_still_read():
    # A content stream written into the page itself breaks the rules of the format, and PDFium shows an empty page.
    result = parse(make_pdf("Direct words", None))
    assert readers(result) == [(1, "pypdf"), (2, "pdf_layout")] and result["markdown"] == "## Page 1\n\nDirect words"
    assert result["quality"]["empty_text_pages"] == [2]


def test_text_beyond_the_page_edge_is_left_out_and_counted():
    page = text_page(1)
    page.text(72, 780, "seen").text(900, 100, "PRINTMARK")
    result = parse(build(page))
    assert "PRINTMARK" not in result["markdown"]
    assert any("outside the visible area" in warning for warning in result["warnings"])


def test_text_that_the_page_hides_does_not_come_back_through_the_other_reader():
    page = Page().text(72, 300, "SECRETINVISIBLE", mode=3)
    assert "SECRETINVISIBLE" in PdfReader(BytesIO(build(page))).pages[0].extract_text()
    with pytest.raises(EmptyPDFTextError):
        parse(build(page))
    result = parse(build(page, text_page(2)))
    assert "SECRET" not in result["markdown"] and result["quality"]["empty_text_pages"] == [1]


def test_one_page_over_a_limit_does_not_cost_the_others(monkeypatch):
    monkeypatch.setattr(pdf_layout_worker, "read_layout", lambda *args, **options: {})
    sizes = [len(PdfReader(BytesIO(build(page))).pages[0].get_contents().get_data())
             for page in (text_page(1), text_page(2))]
    content = build(text_page(1), Page().raw(b"q Q " * 1000).text(72, 100, "long"), text_page(3))
    monkeypatch.setattr(documents, "MAX_PDF_PAGE_STREAM_BYTES", max(sizes) + 100)
    result = parse(content)
    assert readers(result) == [(1, "pypdf"), (3, "pypdf")] and "[Pages 2-2 not extracted]" in result["markdown"]
    assert result["next_pages"] is None                                  # asking again would not help
    assert any("parser_limit_reached on page 2" in warning for warning in result["warnings"])


# ---------------------------------------------------------------- damaged, locked, huge

ALL, COPY = UserAccessPermissions.all(), UserAccessPermissions.EXTRACT


def protected(password: str, rights, algorithm: str) -> bytes:
    return build(text_page(1), scan(), finish=lambda writer: writer.encrypt(
        password, "owner", algorithm=algorithm, permissions_flag=rights))


@pytest.mark.parametrize("algorithm", ["RC4-40", "RC4-128", "AES-128", "AES-256"])
def test_a_file_whose_owner_allows_copying_opens_without_a_password(algorithm, fake_ocr):
    content = protected("", COPY, algorithm)
    fake_ocr()
    result = parse(content)
    assert readers(result) == [(1, "pdf_layout"), (2, "ocr")] and " ".join(PROSE)[:20] in result["markdown"]
    # The processes that read it keep refusing when nobody has decided.
    assert pdf_layout_worker.read_layout(content, 1, 1, seconds=20) == {}
    assert pdf_layout_worker.read_layout(content, 1, 1, seconds=20, unlocked=True)[1]["text_state"] == "text"


@pytest.mark.parametrize("algorithm", ["RC4-128", "AES-128", "AES-256"])
@pytest.mark.parametrize(("password", "rights", "word", "short"), [
    ("secret", ALL, "암호를 입력", "암호로 보호"), ("", ALL & ~COPY, "복사를 금지", "복사를 금지")])
def test_a_refused_file_says_whether_it_needs_a_password_or_forbids_copying(password, rights, word, short, algorithm):
    with pytest.raises(DocumentParseError, match=word) as caught:
        parse(protected(password, rights, algorithm))
    assert caught.value.code == "encrypted_document" and short in str(_classify(caught.value, []))    # the crawl's words


def test_the_reader_without_positions_gives_no_text_that_could_stand_on_a_layer_that_is_off(monkeypatch):
    monkeypatch.setattr(pdf_layout_worker, "read_layout", lambda *_, **__: {})
    assert "shown" in parse(layered("shown", off=[]))["markdown"]
    with pytest.raises(DocumentParseError, match="레이어"):
        parse(layered("shown"))


def test_damaged_files_end_with_an_error_of_ours_or_a_result():
    whole = build(*map(text_page, range(1, 4)))
    for content in (whole[:len(whole) // 2], whole.replace(b"endobj", b"endxxx"), whole.replace(b"/Kids", b"/Kidz"),
                    whole[:200] + b"\0" * 300 + whole[500:], b"%PDF-1.7\n" + b"garbage " * 500):
        try:
            assert parse(content, seconds=30)["markdown"]
        except DocumentParseError:
            pass


def test_pages_that_the_time_did_not_reach_are_left_to_the_next_call(monkeypatch):
    def slow(content, first, last, **_):
        read = {"text_state": "text", "facts": {}, "markdown": "| a | b |", "blocks": []}
        return {number: read if number < first + 2 else read | {"facts": {"skipped": "deadline"}, "markdown": ""}
                for number in range(first, last + 1)}
    monkeypatch.setattr(pdf_layout_worker, "read_layout", slow)
    content = build(*map(text_page, range(1, 6)))
    asked, seen = None, []
    for _ in range(3):
        result = parse(content, pages=asked)
        seen += readers(result)
        asked = result["next_pages"]
    assert seen == [(number, "pdf_layout") for number in range(1, 6)] and asked is None


def test_the_next_call_is_not_asked_to_read_pages_again(monkeypatch):
    def slow(content, first, last, **_):
        read = {"text_state": "text", "facts": {}, "markdown": "Text of the page.", "blocks": []}
        return {number: read | {"facts": {"skipped": "deadline"}} if number in {2, 3, 5} else read
                for number in range(first, last + 1)}
    monkeypatch.setattr(pdf_layout_worker, "read_layout", slow)
    assert parse(build(*map(text_page, range(1, 7))))["next_pages"] == "2-3"


def test_a_page_with_very_many_characters_ends_in_time():
    page = Page().raw(b"BT /F 5 Tf " + b"".join(
        b"1 0 0 1 %d %d Tm (abcdefghij) Tj " % (i % 580, 5 + i % 770) for i in range(60_000)) + b"ET")
    start = time.monotonic()
    try:
        parse(build(page, text_page(2)), seconds=20)
    except DocumentParseError as exc:
        assert exc.code in {"parser_limit", "timeout"}
    assert time.monotonic() - start < 60


def test_pages_by_range_are_read_with_their_numbers():
    result = parse(build(*map(text_page, range(1, 8))), pages="3-4")
    assert readers(result) == [(3, "pdf_layout"), (4, "pdf_layout")] and result["next_pages"] == "5-7"
    assert result["markdown"].startswith("[Pages 1-2 not extracted]\n\n## Page 3\n\n")


def test_blocks_only_when_asked_for():
    page = Page().text(72, 60, "Harbour Report", 20, "B")
    page.lines(72, 100, PROSE)
    result = parse(build(page, text_page(2)), blocks=True)
    assert [(block["page"], block["type"]) for block in result["blocks"]] == [(1, "heading"), (1, "paragraph"), (2, "paragraph")]
    first = result["blocks"][0]
    assert first["markdown"] == "# Harbour Report" and first["box"][0] == pytest.approx(72, abs=2) and 40 < first["box"][1] < 60


# ---------------------------------------------------------------- scanned pages

def test_auto_reads_only_the_scanned_pages_by_ocr(fake_ocr):
    fake_ocr()
    result = parse(mixed(), blocks=True)
    assert readers(result) == [(1, "pdf_layout"), (2, "ocr"), (3, "pdf_layout"), (4, "ocr"), (5, "ocr")]
    assert result["ocr"] == {"status": "done", "pages": [2, 4, 5], "pages_not_read": [], "reason": ""}
    assert "## Page 4\n\nscan read 4" in result["markdown"] and result["page_text_metrics"][1]["ocr_confidence"] == 0.9
    assert {"page": 2, "type": "paragraph", "box": [61.2, 79.2, 122.4, 158.4], "markdown": "scan read 2"} in result["blocks"]
    warnings = " ".join(result["warnings"])
    assert "(2, 4, 5쪽)" in warnings and "2쪽: note" in warnings
    limits = pdf_quotation_limits(result)
    assert limits["quote_eligible"] is False and "ocr_text_unverified" in limits["layout_limits"]
    assert "no_ocr" not in limits["layout_limits"] and result["content_scope"] == "pdf_text_unverified"


def test_fast_never_reads_by_ocr(fake_ocr):
    fake_ocr()
    result = parse(mixed(), mode="fast")
    assert "ocr" not in result and result["quality"]["empty_text_pages"] == [2, 4, 5]
    with pytest.raises(EmptyPDFTextError):
        parse(build(scan()), mode="fast")


def test_ocr_reads_every_page_from_its_picture(fake_ocr):
    fake_ocr()
    result = parse(mixed(), mode="ocr", pages="1-3")
    assert readers(result) == [(1, "ocr"), (2, "ocr"), (3, "ocr")] and PROSE[0] not in result["markdown"]


def test_the_pages_after_the_time_limit_are_named(fake_ocr):
    fake_ocr(stuck=4)
    result = parse(mixed(), seconds=6)
    assert result["ocr"]["status"] == "partial" and result["ocr"]["pages"] == [2] and result["ocr"]["pages_not_read"] == [4, 5]
    assert any("pages에 4-5을(를) 지정" in warning for warning in result["warnings"])
    assert result["next_pages"] == "4-5" and "not extracted]" in result["markdown"] and result["full_text"] is False


def test_a_page_that_ends_the_ocr_process_is_the_only_one_missing(fake_ocr):
    fake_ocr(crash=4)
    result = parse(mixed())
    assert result["ocr"]["pages"] == [2, 5] and result["ocr"]["pages_not_read"] == [4]
    assert result["ocr"]["status"] == "partial" and result["next_pages"] is None
    assert [number for number, _ in readers(result)] == [1, 2, 3, 5]


def test_a_scan_without_letters_is_an_empty_page(fake_ocr):
    fake_ocr(blank=1)
    with pytest.raises(EmptyPDFTextError):
        parse(build(scan()))
    result = parse(build(scan(), scan()))
    assert result["ocr"]["status"] == "done" and result["quality"]["empty_text_pages"] == [1]


def test_without_ocr_auto_gives_the_text_pages_and_the_reason(no_ocr):
    result = parse(mixed())
    assert result["ocr"] == {"status": "unavailable", "pages": [], "pages_not_read": [2, 4, 5], "reason": "설치: pip install X"}
    assert [number for number, _ in readers(result)] == [1, 2, 3, 4, 5] and result["quality"]["empty_text_pages"] == [2, 4, 5]
    assert any("설치: pip install X" in warning and "지정하세요" not in warning for warning in result["warnings"])
    with pytest.raises(EmptyPDFTextError):
        parse(build(scan()))
    with pytest.raises(DocumentParseError, match="설치") as caught:
        parse(mixed(), mode="ocr")
    assert caught.value.code == "unsupported_format"


def test_the_text_layer_of_a_scanner_is_text_of_the_file_and_says_so(fake_ocr):
    fake_ocr()
    page = scan()
    page.lines(72, 100, PROSE, mode=3)
    result = parse(build(page))
    assert readers(result) == [(1, "pdf_layout")] and " ".join(PROSE) in result["markdown"]
    assert any("text recognition (OCR) of the scanner" in warning for warning in result["warnings"])


def test_the_few_words_that_a_scanned_page_has_as_text_stay_exact(fake_ocr):
    fake_ocr()
    result = parse(build(scan().text(300, 700, "Plate 12: 3.25 m")), blocks=True)
    assert readers(result) == [(1, "ocr")] and "scan read 1" in result["markdown"]
    assert result["markdown"].index("scan read 1") < result["markdown"].index("Plate 12: 3.25 m")


def test_a_bad_reading_gives_way_to_the_exact_words_and_nothing_else_does():
    title = {"type": "heading", "box": [200, 480, 500, 510], "markdown": "## RMW = 25 mi., Average Size"}
    label = {"type": "figure", "box": [100, 100, 500, 400], "markdown": "Rmax=40 mi"}
    read = [("paragraph", (110, 120, 200, 130), "Perdido Key"), ("heading", (300, 380, 420, 405), "# Rmax=4O mi"),
            ("table", (0, 478, 720, 512), "| R | MVV | = 25 m | Averaoe Si |"), ("paragraph", (10, 520, 60, 530), "Page 9")]
    assert [text for _, _, text in pdf_pages._keep_text([label, title], read)] == [
        "Perdido Key", "Rmax=40 mi", "## RMW = 25 mi., Average Size", "Page 9"]


def test_a_long_scan_does_not_hold_up_a_short_one(fake_ocr):
    fake_ocr(pause=0.4)
    long, short, done = build(*[scan()] * 12), build(scan()), {}

    def read(name, content):
        parse(content)
        done[name] = time.monotonic()
    first = threading.Thread(target=read, args=("long", long))
    first.start()
    time.sleep(2)
    read("short", short)
    first.join(60)
    assert done["short"] < done["long"] - 1
