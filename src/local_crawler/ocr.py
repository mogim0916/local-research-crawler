"""Text in pictures and scanned pages, read by a separate process (`ocr_worker`).

This module imports no OCR, numpy or picture library: they are the optional extra `ocr`. Without it, or without the
model files, everything else works and the reason is one Korean sentence with the command that helps.
"""

from __future__ import annotations

import atexit
from collections.abc import Iterable, Iterator, Sequence
from dataclasses import dataclass, replace
from importlib.util import find_spec
import math
import os
from pathlib import Path
import sys
import threading
import time

from ._parser_workers import only_waiting
from .document_base import DocumentParseError, Output, document_page
from .native_process import Busy, NativeWorker, Refused, command
from .ocr_models import INSTALL_COMMAND, MODELS, models_folder

PACKAGES = {"onnxruntime": "onnxruntime", "cv2": "opencv-python-headless", "numpy": "numpy", "PIL": "pillow",
            "pypdfium2": "pypdfium2"}
PACKAGE_COMMAND = 'pip install "local-crawler[ocr]"'
PICTURES_TIMEOUT = 40.0            # for the pictures inside a document: a tool answers within 50 seconds
IMAGE_TIMEOUT = 180.0              # for a whole file, a TIFF of many pages included
MAX_PAGES_PER_PROCESS = 300
MAX_INPUT_BYTES = 64 * 1024 * 1024
UNVERIFIED = "그림에서 글자 인식(OCR)으로 읽은 글입니다. 잘못 읽은 글자가 있을 수 있으니 인용하기 전에 원본과 대조하세요."


@dataclass(frozen=True, slots=True)
class Line:
    text: str
    box: tuple[float, float, float, float]      # left, top, right, bottom in pixels of the upright page
    confidence: float


@dataclass(frozen=True, slots=True)
class Reading:
    width: int
    height: int
    angle: float                                # how far the picture was turned clockwise to stand upright
    lines: tuple[Line, ...]
    markdown: str
    confidence: float
    warnings: tuple[str, ...]
    blocks: tuple[tuple[str, tuple[float, float, float, float], str], ...]      # kind, box, Markdown


def _reading(value: dict) -> Reading:
    return Reading(value["width"], value["height"], value["angle"],
                   tuple(Line(text, tuple(box), sure) for text, box, sure in value["lines"]),
                   value["markdown"], value["confidence"], tuple(value["warnings"]),
                   tuple((kind, tuple(box), text) for kind, box, text in value["blocks"]))


def _missing_packages() -> list[str]:
    return [package for module, package in PACKAGES.items() if find_spec(module) is None]


def ocr_status(models: Path) -> dict:
    missing = _missing_packages()
    files = [{"name": m.name, "purpose": m.purpose, "size": m.size, "licence": m.licence, "problem": m.problem(models)}
             for m in MODELS]
    reason = command = ""
    if missing and getattr(sys, "frozen", False):
        reason = "그림 속 글자 인식(OCR)은 Windows 앱에 들어 있지 않습니다. Python으로 설치한 크롤러에서 쓸 수 있습니다."
    elif missing:
        command = PACKAGE_COMMAND
        reason = f"그림 속 글자 인식(OCR)에 필요한 패키지({', '.join(missing)})가 없습니다. 설치: {command}"
    elif broken := [f"{file['name']}: {file['problem']}" for file in files if file["problem"]]:
        command = INSTALL_COMMAND
        reason = f"그림 속 글자 인식(OCR) 모델을 쓸 수 없습니다({'; '.join(broken)}). 설치: {command}"
    return {"ready": not reason, "reason": reason, "install_command": command, "missing_packages": missing,
            "folder": str(models), "models": files}


def _command(models: Path) -> list[str]:
    return command("ocr_worker", "--ocr-worker", str(models), str(max(1, min(8, (os.cpu_count() or 2) // 2))))


class OcrWorker:
    """Reads pictures one after the other in one process, for all callers in turn."""

    def __init__(self, models: Path, *, languages: Sequence[str] = ("ko", "en"), idle_seconds: float = 120):
        if not set(languages) <= {"ko", "en"}:
            raise ValueError("The installed models read Korean and English.")
        self.models = models
        self.process = NativeWorker(self._start, idle_seconds=idle_seconds, most_answers=MAX_PAGES_PER_PROCESS)

    def _start(self) -> list[str]:
        status = ocr_status(self.models)
        if not status["ready"]:
            raise DocumentParseError("ocr_unavailable: " + status["reason"], code="unsupported_format")
        return _command(self.models)

    def read(self, picture: bytes, *, timeout: float) -> list[Reading]:
        """One reading per page of a TIFF, one for any other picture. A page without text has no lines."""
        read: list[Reading] = []
        try:
            for message in self._answers({"kind": "picture"}, picture, time.monotonic() + timeout):
                read.append(_reading(message["reading"]))
        except DocumentParseError:
            if not read:
                raise
            read[-1] = replace(read[-1], warnings=(
                *read[-1].warnings, f"{len(read)}번째 장까지만 읽었습니다. 그 뒤는 손상되었거나 시간이 모자랐습니다."))
        return read

    def read_pdf(self, content: bytes, numbers: Sequence[int], *, timeout: float,
                 unlocked: bool = False) -> dict[int, Reading]:
        """The readings of the pages that could be read; a page that failed, or that time ran out for, is missing.

        Every page is a request of its own: another document that waits gets its turn after it, and a page that breaks
        the process costs only itself.
        """
        deadline, read, broken = time.monotonic() + timeout, {}, None
        for number in dict.fromkeys(numbers):
            try:
                for message in self._answers({"kind": "pdf", "numbers": [number], "unlocked": unlocked}, content, deadline):
                    read[number] = _on_page(_reading(message["reading"]), message["size"])
            except DocumentParseError as exc:
                broken = exc
                if exc.code != "parser_limit":
                    break
        if broken and not read:
            raise broken
        return read

    def close(self) -> None:
        self.process.close()

    def _answers(self, request: dict, content: bytes, deadline: float) -> Iterator[dict]:
        if not content or len(content) > MAX_INPUT_BYTES:
            raise DocumentParseError("ocr_input_limit: 글자를 읽을 자료가 비었거나 64 MiB를 넘습니다.",
                                     code="parser_limit" if content else "empty")
        try:
            yield from self.process.talk(request, content, deadline=deadline)
        except Refused as exc:
            raise DocumentParseError(exc.args[1], code=exc.args[0]) from None
        except Busy:
            raise DocumentParseError("ocr_timeout: 다른 그림을 읽는 중이라 제한 시간 안에 시작하지 못했습니다.", code="timeout") from None
        except TimeoutError:
            raise DocumentParseError("ocr_timeout: 제한 시간 안에 글자를 다 읽지 못했습니다.", code="timeout") from None
        except EOFError:
            raise DocumentParseError("ocr_crashed: 글자 인식 프로세스가 이 자료를 읽다가 멈췄습니다.", code="parser_limit") from None


def _on_page(reading: Reading, size: Sequence[float]) -> Reading:
    """The boxes of the blocks in points of the page as it is shown; those of the lines stay in pixels.

    The picture was drawn at some scale, turned upright about its centre and widened by the turn.
    """
    turn = math.radians(reading.angle)
    c, s = math.cos(turn), math.sin(turn)
    scale = reading.width / (size[0] * abs(c) + size[1] * abs(s))

    def place(box):
        points = [((x - reading.width / 2) / scale, (y - reading.height / 2) / scale) for x in box[::2] for y in box[1::2]]
        xs, ys = zip(*((x * c + y * s + size[0] / 2, y * c - x * s + size[1] / 2) for x, y in points))
        return tuple(round(min(max(value, 0.0), edge), 1) for value, edge in
                     zip((min(xs), min(ys), max(xs), max(ys)), (*size, *size)))

    return replace(reading, blocks=tuple((kind, place(box), text) for kind, box, text in reading.blocks))


_shared: OcrWorker | None = None
_shared_lock = threading.Lock()


def shared_worker() -> OcrWorker:
    """The one worker of this process, for the models in `models_folder()`."""
    global _shared
    with _shared_lock:
        folder = models_folder()
        if _shared is None or _shared.models != folder:
            if _shared:
                _shared.close()
            else:
                atexit.register(lambda: _shared.close())
            _shared = OcrWorker(folder)
        return _shared


def parse_image(content: bytes) -> dict:
    """Parser of every picture format (see `document_base`)."""
    only_waiting()
    return _picture_page(shared_worker().read(content, timeout=IMAGE_TIMEOUT))


def parse_pictures(pictures: Iterable[bytes], count: int) -> dict:
    """A document of another format that has no text, only pictures: as a rule the scanned pages of a paper."""
    status = ocr_status(models_folder())
    if not status["ready"]:
        raise DocumentParseError(f"only_pictures: 글자 정보가 없고 그림 {count}장만 있는 문서입니다. {status['reason']}", code="empty")
    only_waiting()
    ends, readings, seen = time.monotonic() + PICTURES_TIMEOUT, [], 0
    for picture in pictures:
        if (left := ends - time.monotonic()) < 1:
            break
        try:
            readings += shared_worker().read(picture, timeout=left)
        except DocumentParseError as exc:
            if time.monotonic() >= ends:
                break
            readings.append(Reading(0, 0, 0.0, (), "", 0.0, (f"읽지 못했습니다. {exc}",), ()))
        seen += 1
    return _picture_page(readings, *([f"그림 {count}장 가운데 {seen}장만 읽었습니다. 제한 시간이 모자랐습니다."] if seen < count else ()))


def _picture_page(readings: Sequence[Reading], *notes: str) -> dict:
    out = Output()
    warnings = [UNVERIFIED, *notes]
    for number, reading in enumerate(readings, 1):
        out.add(reading.markdown)
        prefix = f"{number}번째 장: " if len(readings) > 1 else ""
        warnings += [prefix + warning for warning in reading.warnings]
    lines = [line for reading in readings for line in reading.lines]
    if not lines:
        raise DocumentParseError("ocr_no_text: 그림에서 글자를 찾지 못했습니다.", code="empty")
    letters = sum(len(line.text) for line in lines)
    page = document_page(out.text(), engine="ocr", warnings=warnings, content_scope="ocr_text_unverified", full_text=False)
    page["quality"] |= {"confidence": round(sum(line.confidence * len(line.text) for line in lines) / letters, 3),
                        "line_count": len(lines), "page_count": len(readings),
                        "pages_without_text": sum(not reading.lines for reading in readings)}
    return page


def read_pdf_pages(content: bytes, numbers: Sequence[int], *, timeout: float, unlocked: bool = False) -> dict[int, Reading]:
    """Draw the given pages (from 1) and read them. Pages that could not be read in time are missing in the answer."""
    return shared_worker().read_pdf(content, numbers, timeout=timeout, unlocked=unlocked)
