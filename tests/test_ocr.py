"""The talk with the OCR process, played by a small script so that it needs no OCR package, and the refusals without one."""

import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

from local_crawler import ocr
from local_crawler.document_base import DocumentParseError
from local_crawler.ocr import Line, OcrWorker, Reading, _on_page, ocr_status, parse_image, read_pdf_pages

# Answers by the first word of the document: how a worker can behave, well and badly.
FAKE = r'''
import json, os, struct, sys, time
def send(m):
    d = json.dumps(m).encode(); sys.stdout.buffer.write(struct.pack(">I", len(d)) + d); sys.stdout.buffer.flush()
def reading(text):
    return {"width": 9, "height": 9, "angle": 0, "lines": [[text, [0, 0, 1, 1], 0.5]] if text else [],
            "markdown": text, "confidence": 0.5, "warnings": ["w"] if text else [],
            "blocks": [["paragraph", [1, 2, 3, 4], text]] if text else []}
send({"ready": True})
while head := sys.stdin.buffer.read(4):
    ask = json.loads(sys.stdin.buffer.read(struct.unpack(">I", head)[0]))
    if ask["size"] is not None: body = sys.stdin.buffer.read(ask["size"]).decode()
    if body == "crash": os._exit(3)
    if body == "hang": time.sleep(600)
    if body == "refuse": send({"code": "encrypted_document", "message": "pdf_encrypted: x"}); continue
    for n in ask.get("numbers") or ([1, 2] if body in ("two", "torn") else [1]):
        if ask["kind"] == "pdf" and n == 3: os._exit(3)
        if ask["kind"] == "pdf" and n == 7: time.sleep(600)
        if body == "torn" and n == 2: os._exit(3)
        send({"number": n, "size": [18, 9], "reading": reading("" if body == "blank" else f"{os.getpid()}")})
    send({"done": True})
'''


@pytest.fixture
def ready(monkeypatch):
    monkeypatch.setattr(ocr, "ocr_status", lambda models: {"ready": True, "reason": ""})
    monkeypatch.setattr(ocr, "_command", lambda models: [sys.executable, "-I", "-c", FAKE])


@pytest.fixture
def worker(ready, tmp_path):
    worker = OcrWorker(tmp_path)
    yield worker
    worker.close()


def test_a_reading_has_its_lines_and_blocks(worker):
    reading, = worker.read(b"a", timeout=60)
    text = reading.markdown
    assert reading == Reading(9, 9, 0, (Line(text, (0, 0, 1, 1), 0.5),), text, 0.5, ("w",), (("paragraph", (1, 2, 3, 4), text),))


@pytest.mark.parametrize("angle, size, box", [
    (0, (100, 200), (10, 20, 30, 40)),
    (90, (200, 100), (20, 70, 40, 90)),            # the page was turned to the right to stand upright
    (180, (100, 200), (70, 160, 90, 180)),
    (270, (200, 100), (160, 10, 180, 30)),
])
def test_blocks_of_a_turned_page_stand_where_they_are_on_the_page_as_shown(angle, size, box):
    upright = Reading(400, 800, angle, (), "", 1.0, (), (("paragraph", (40, 80, 120, 160), "x"),))
    assert _on_page(upright, size).blocks == (("paragraph", box, "x"),)


def test_a_hanging_picture_ends_at_its_time_limit_and_its_process_with_it(worker):
    worker.read(b"a", timeout=60)
    child = worker.process._idle[0].child
    start = time.monotonic()
    with pytest.raises(DocumentParseError) as caught:
        worker.read(b"hang", timeout=1)
    assert caught.value.code == "timeout" and time.monotonic() - start < 15
    assert child.poll() is not None
    assert worker.read(b"a", timeout=60)


def test_a_refusal_keeps_the_process(worker):
    before = worker.read(b"a", timeout=60)[0].markdown
    with pytest.raises(DocumentParseError) as caught:
        worker.read(b"refuse", timeout=60)
    assert caught.value.code == "encrypted_document"
    assert worker.read(b"a", timeout=60)[0].markdown == before


def test_the_pages_before_a_damaged_one_are_kept_and_say_so(worker):
    assert len(worker.read(b"two", timeout=60)) == 2
    readings = worker.read(b"torn", timeout=60)
    assert len(readings) == 1 and "1번째 장까지만" in readings[0].warnings[-1]


def test_a_pdf_page_that_breaks_the_process_is_the_only_one_missing(worker):
    assert sorted(worker.read_pdf(b"pdf", [1, 2, 3, 4, 5], timeout=60)) == [1, 2, 4, 5]
    assert sorted(worker.read_pdf(b"pdf", [3, 4], timeout=60)) == [4]
    with pytest.raises(DocumentParseError):
        worker.read_pdf(b"pdf", [3], timeout=60)


def test_the_pdf_pages_read_before_the_time_limit_are_returned(worker):
    worker.read(b"a", timeout=60)
    assert sorted(worker.read_pdf(b"pdf", [1, 7, 2], timeout=3)) == [1]


def test_input_limits_hold_before_a_process_starts(worker, monkeypatch):
    monkeypatch.setattr(ocr, "MAX_INPUT_BYTES", 10)
    for content, code in ((b"", "empty"), (b"x" * 11, "parser_limit")):
        with pytest.raises(DocumentParseError) as caught:
            worker.read(content, timeout=5)
        assert caught.value.code == code
    assert worker.process._idle == []


def test_only_the_languages_of_the_models_are_accepted(tmp_path):
    with pytest.raises(ValueError):
        OcrWorker(tmp_path, languages=("ko", "ja"))


@pytest.fixture
def shared(ready, monkeypatch, tmp_path):
    monkeypatch.setenv("CRAWLER_OCR_MODELS", str(tmp_path))
    yield
    ocr.shared_worker().close()


def test_the_parser_marks_everything_as_read_from_a_picture(shared):
    page = parse_image(b"two")
    assert page["engine"] == "ocr" and page["content_scope"] == "ocr_text_unverified" and page["full_text"] is False
    assert "원본과 대조" in page["warnings"][0] and page["warnings"][1:] == ["1번째 장: w", "2번째 장: w"]
    assert page["quality"]["confidence"] == 0.5 and page["quality"]["page_count"] == 2
    assert page["quality"]["text_fidelity_verified"] is False
    json.dumps(page)


def test_a_picture_without_text_is_empty(shared):
    with pytest.raises(DocumentParseError) as caught:
        parse_image(b"blank")
    assert caught.value.code == "empty"
    assert read_pdf_pages(b"blank", [1], timeout=60)[1].lines == ()


def test_the_packaged_app_does_not_name_a_command_that_cannot_help(monkeypatch, tmp_path):
    monkeypatch.setattr(ocr, "_missing_packages", lambda: ["numpy"])
    monkeypatch.setattr(ocr.sys, "frozen", True, raising=False)
    status = ocr.ocr_status(tmp_path)
    assert not status["ready"] and "Windows 앱에 들어 있지 않습니다" in status["reason"]
    assert status["install_command"] == "" and "pip" not in status["reason"]


@pytest.mark.parametrize("missing, command", [(["onnxruntime"], 'pip install "local-crawler[ocr]"'),
                                              ([], "python -m local_crawler.ocr_models")])
def test_without_packages_or_models_the_reason_names_the_command(monkeypatch, tmp_path, missing, command):
    monkeypatch.setenv("CRAWLER_OCR_MODELS", str(tmp_path))
    monkeypatch.setattr(ocr, "_missing_packages", lambda: missing)
    status = ocr_status(tmp_path)
    assert not status["ready"] and status["install_command"] == command
    with pytest.raises(DocumentParseError) as caught:
        parse_image(b"\x89PNG\r\n\x1a\n")
    assert caught.value.code == "unsupported_format" and command in str(caught.value) and "\n" not in str(caught.value)


def test_importing_loads_no_picture_or_ocr_library():
    source = Path(ocr.__file__).resolve().parents[1]
    code = ("import sys; sys.path.insert(0, sys.argv[1]); import local_crawler.ocr; "
            "print([m for m in ('numpy', 'cv2', 'onnxruntime', 'PIL', 'pypdfium2') if m in sys.modules])")
    done = subprocess.run([sys.executable, "-I", "-c", code, str(source)], capture_output=True, text=True, timeout=120)
    assert done.stdout.strip() == "[]", done.stderr
