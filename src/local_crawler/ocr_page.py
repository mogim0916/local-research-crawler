"""Read one picture of a page: upright it, find the lines and the ruled tables, recognise every line.

Runs only in the OCR process. The networks are PaddleOCR's (Apache-2.0) as ONNX files. Detection gives a map of "text
here"; recognition gives one character per 8 pixels of a line 48 pixels high (CTC). Two recognisers complement each
other: the Korean one knows every Hangul syllable but no Hanja and no 「」○△; the other one the reverse.
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from math import ceil, cos, radians, sin
from pathlib import Path
from statistics import median

import cv2
import numpy as np
import onnxruntime

from .ocr_grid import Box, Grid, find_grids, fit_boxes, ink
from .ocr_layout import Item, page_blocks, page_markdown, table_block

DETECT_EDGE = 1280         # longest edge the detector sees; the lines are cut from the full picture
MAX_BOXES = 3000
MAX_LINE_WIDTH = 4096      # at a height of 48 pixels
SMALL_PRINT = 24           # height of a line box in pixels; smaller print is enlarged before it is read
LOW_CONFIDENCE = 0.8
WIDER = 1.6
_CHINESE_MARKS = str.maketrans("，。：；（）！？～", ",.:;()!?~")     # the general network's way to write them
_NARROW = frozenset(".,:;'!|()[]{}‘’“”\"·iljtfrI1")
_MEAN, _STD = np.float32([0.485, 0.456, 0.406]), np.float32([0.229, 0.224, 0.225])


@dataclass(slots=True)
class Glyph:
    text: str
    confidence: float
    at: float                 # centre, in heights of the line from its left end


@dataclass(slots=True)
class _Line:
    box: Box
    text: str
    confidence: float
    unread: int
    size: float               # height of the print itself


def _session(path: Path, threads: int) -> onnxruntime.InferenceSession:
    options = onnxruntime.SessionOptions()
    options.intra_op_num_threads = threads
    options.enable_cpu_mem_arena = False      # memory goes back after every line
    options.log_severity_level = 4
    options.add_session_config_entry("session.intra_op.allow_spinning", "0")    # leave the CPU to others while waiting
    return onnxruntime.InferenceSession(str(path), options, providers=["CPUExecutionProvider"])


class Detector:
    def __init__(self, path: Path, threads: int):
        self.session = _session(path, threads)

    def __call__(self, picture: np.ndarray) -> list[Box]:
        height, width = picture.shape[:2]
        ratio = min(1.0, DETECT_EDGE / max(height, width))
        rows, columns = (max(32, round(edge * ratio / 32) * 32) for edge in (height, width))
        small = cv2.resize(picture, (columns, rows), interpolation=cv2.INTER_AREA if ratio < 1 else cv2.INTER_LINEAR)
        tensor = ((small.astype(np.float32) / 255 - _MEAN) / _STD).transpose(2, 0, 1)[None]
        found = self.session.run(None, {self.session.get_inputs()[0].name: tensor})[0][0, 0]
        mask = cv2.dilate((found > 0.3).astype(np.uint8), np.ones((2, 2), np.uint8))
        boxes = []
        for contour in cv2.findContours(mask, cv2.RETR_LIST, cv2.CHAIN_APPROX_SIMPLE)[0][:MAX_BOXES]:
            (x, y), (w, h), angle = cv2.minAreaRect(contour)
            if min(w, h) < 3:
                continue
            corners = cv2.boxPoints(((x, y), (w, h), angle))
            left, top = np.floor(corners.min(0)).astype(int).clip(0)
            right, bottom = np.ceil(corners.max(0)).astype(int) + 1
            part = found[top:bottom, left:right]
            inside = np.zeros(part.shape, np.uint8)
            cv2.fillPoly(inside, [(corners - (left, top)).astype(np.int32)], 1)
            if cv2.mean(part, inside)[0] < 0.5:
                continue
            # The network marks the core of a line; its training shrank the outline by this distance.
            grow = 1.6 * w * h / (w + h)
            if angle > 45:
                w, h, angle = h, w, angle - 90
            elif angle <= -45:
                w, h, angle = h, w, angle + 90
            boxes.append(Box(x * width / columns, y * height / rows, (w + grow) * width / columns,
                             (h + grow) * height / rows, angle))
        return boxes


class Recogniser:
    def __init__(self, path: Path):
        self.session = _session(path, 1)
        self.alphabet = ["", *self.session.get_modelmeta().custom_metadata_map["character"].splitlines(), " "]
        self.known = frozenset(self.alphabet)

    def __call__(self, line: np.ndarray) -> list[Glyph]:
        # No batches: they pad short lines to the longest one and were not faster.
        width = min(MAX_LINE_WIDTH, max(16, ceil(48 * line.shape[1] / line.shape[0])))
        tensor = (cv2.resize(line, (width, 48)).astype(np.float32) / 127.5 - 1).transpose(2, 0, 1)[None]
        if width < 320:
            tensor = np.pad(tensor, ((0, 0), (0, 0), (0, 0), (0, 320 - width)))
        scores = self.session.run(None, {self.session.get_inputs()[0].name: tensor})[0][0]
        best, sure = scores.argmax(1), scores.max(1)
        kept = np.flatnonzero((best != 0) & np.r_[True, best[1:] != best[:-1]])
        step = tensor.shape[3] / len(best) / 48
        return [Glyph(self.alphabet[best[i]], float(sure[i]), (i + 0.5) * step) for i in kept]


def confidence(glyphs: list[Glyph]) -> float:
    marks = [g.confidence for g in glyphs if g.text != " "]
    return sum(marks) / len(marks) if marks else 0.0


def plain(glyphs: list[Glyph]) -> str:
    return " ".join("".join(g.text for g in glyphs).translate(_CHINESE_MARKS).split())


def _print(line: np.ndarray) -> np.ndarray:
    """1 where a cut line is printed, dark on light or light on dark."""
    _, dark = cv2.threshold(cv2.cvtColor(line, cv2.COLOR_BGR2GRAY), 0, 1, cv2.THRESH_BINARY_INV | cv2.THRESH_OTSU)
    return 1 - dark if dark.mean() > 0.5 else dark


def _print_height(line: np.ndarray) -> float:
    """Height of the print in a cut line: the box around it is wider for a short line than for a long one."""
    amount = _print(line).sum(axis=1)
    rows = np.flatnonzero(amount > 0.1 * amount.max())       # less is a part of the lines above and below
    return float(rows[-1] - rows[0] + 1) if len(rows) else float(line.shape[0])


def _spaced(glyphs: list[Glyph], columns: np.ndarray, em: float, height: int) -> list[Glyph]:
    """Printed spaces that the Korean network swallows, next to punctuation and in coarse pictures: the white between
    two characters is measured, in widths of a syllable."""
    out = glyphs[:1]
    for last, new in zip(glyphs, glyphs[1:]):
        # Not inside a number: figures of a fixed width leave as much white around a comma or a 1.
        if " " not in (last.text, new.text) and not (last.text in ",1" and new.text.isdigit()):
            between = columns[round(last.at * height):round(new.at * height)]
            white = max((len(run) for run in "".join("x" if c else " " for c in between).split("x")), default=0)
            # Syllables such as 으 leave more white around them than a comma does.
            if white > (0.5 if _syllable(last.text) and _syllable(new.text) else 0.38) * em * height:
                out.append(Glyph(" ", 1.0, (last.at + new.at) / 2))
        out.append(new)
    return out


def _ascii(text: str) -> bool:
    return text.isascii() and text.isalnum()


def _narrow(glyphs: list[Glyph]) -> int:
    return sum(_ascii(g.text) for g in glyphs)


def _latin(text: str) -> bool:
    return text.isascii() and text.isalpha()


def _syllable(text: str) -> bool:
    return "가" <= text <= "힣"


class Reader:
    """The three networks and the way a page is read with them."""

    def __init__(self, detect: Path, korean: Path, general: Path, *, threads: int):
        self.detect = Detector(detect, threads)
        self.korean = Recogniser(korean)
        self.general = Recogniser(general)
        # Many lines at once with one thread each take half the time of one line at a time with many threads.
        self.pool = ThreadPoolExecutor(threads)

    def line(self, crop: np.ndarray) -> tuple[list[Glyph], int]:
        """The characters of one line and the number of places with print that neither network could read."""
        glyphs = self._unmerged(crop)
        if not any(_syllable(g.text) for g in glyphs):
            other = self.general(crop)
            # The Korean network is sure of the "1)" and silent about the Hanja behind it.
            hanja = sum("一" <= g.text <= "鿿" for g in other) > 1 and confidence(other) >= 0.6
            better = _narrow(other) >= _narrow(glyphs) and confidence(other) >= confidence(glyphs)
            return (other if hanja or better else glyphs), 0
        height, width = crop.shape[:2]
        margin = height // 8                    # parts of the lines above and below
        columns = _print(crop)[margin:height - margin].sum(axis=0) > height // 24
        marks = [g for g in glyphs if g.text != " "]
        pitch = [b.at - a.at for a, b in zip(marks, marks[1:]) if _syllable(a.text) and _syllable(b.text)]
        em = min(0.9, max(0.4, median(pitch))) if pitch else 0.65
        # What the Korean network does not know it leaves out (a hole), doubts, or takes for a look-alike: [ for 「, T for
        # 丁, or a syllable in the middle of Hanja.
        edges = [0.0]
        for g in marks:
            reach = em / 4 if g.text in _NARROW else em / 2
            edges += [g.at - reach, g.at + reach]
        edges.append(width / height)
        holes = []
        for start, end in zip(edges[::2], edges[1::2]):
            first = max(0, round(start * height))
            inked = np.flatnonzero(columns[first:max(first, round(end * height))])
            holes.append((first + int(inked[0]), first + int(inked[-1]) + 1) if len(inked) > 0.3 * em * height else None)
        texts = ["", *(g.text for g in marks), ""]
        doubtful = [g for g, before, after, last, following in zip(marks, holes, holes[1:], texts, texts[2:])
                    if g.text in "[]<>" or g.confidence < (0.4 if _syllable(g.text) else 0.7) or before and after
                    or _latin(g.text) and not _latin(last) and not _latin(following)]
        if not doubtful and not any(holes):
            return _spaced(glyphs, columns, em, height), 0
        whole = [g for g in self.general(crop) if g.confidence >= 0.6 and g.text not in self.korean.known]
        for old in marks:
            new = min(whole, key=lambda g: abs(g.at - old.at), default=None)
            if (new and new not in glyphs and abs(new.at - old.at) < em / 2
                    and (old in doubtful or not _syllable(old.text) and new.confidence > old.confidence)):
                glyphs.remove(old)
                glyphs.append(new)
        unread = 0
        for left, right in filter(None, holes):
            new = [g for g in whole if left <= g.at * height < right and g not in glyphs]
            expected = max(1, round((right - left) / (em * height)))
            if len(new) < expected:
                # Alone, without the Hangul around it, the general network reads the piece better.
                left = max(0, left - round(0.1 * height))
                alone = [Glyph(g.text, g.confidence, g.at + left / height)
                         for g in self.general(crop[:, left:right + round(0.1 * height)])
                         if g.confidence >= 0.6 and g.text not in self.korean.known]
                new = alone if len(alone) > len(new) else new
            unread += max(0, expected - len(new))
            glyphs += new
        return _spaced(sorted(glyphs, key=lambda g: g.at), columns, em, height), unread

    def _unmerged(self, crop: np.ndarray) -> list[Glyph]:
        """The Korean reading, for condensed print from a wider picture.

        The network needs a step of 8 pixels between two equal characters. In narrow print there is none, and 2022
        becomes 202, 100% becomes 10%. Merging only ever loses characters: the reading with more of them is right.
        """
        glyphs = self.korean(crop)
        if not any(_ascii(a.text) and _ascii(b.text) for a, b in zip(glyphs, glyphs[1:])):
            return glyphs
        wide = self.korean(cv2.resize(crop, None, fx=WIDER, fy=1, interpolation=cv2.INTER_CUBIC))
        if _narrow(wide) <= _narrow(glyphs):
            return glyphs
        return [Glyph(g.text, g.confidence, g.at / WIDER) for g in wide]

    def page(self, picture: np.ndarray) -> dict:
        """`picture` is RGB. The result holds plain values only: it leaves this process as JSON."""
        picture = picture[:, :, ::-1]           # the networks were trained on BGR
        boxes, turned = self.detect(picture), 0.0
        if boxes and median(b.height for b in boxes) < SMALL_PRINT:
            picture = cv2.resize(picture, None, fx=2, fy=2, interpolation=cv2.INTER_CUBIC)
            boxes = self.detect(picture)
        if sum(b.width - b.height for b in boxes) < 0:
            # Most print stands on its side.
            picture, turned = cv2.rotate(picture, cv2.ROTATE_90_CLOCKWISE), 90.0
            boxes = self.detect(picture)
        picture, boxes, tilt = _straightened(picture, boxes)
        lines, grids = self._read(picture, boxes)
        probe = [line for line in sorted(lines, key=lambda line: -len(line.text))[:5] if line.text]
        if probe and median(line.confidence for line in probe) < 0.75:
            over = [cv2.rotate(_cut(picture, line.box), cv2.ROTATE_180) for line in probe]
            flipped = [confidence(glyphs) for glyphs, _ in self.pool.map(self.line, over)]
            if median(flipped) > median(line.confidence for line in probe):
                picture, turned = cv2.rotate(picture, cv2.ROTATE_180), turned + 180
                lines, grids = self._read(picture, self.detect(picture))
        return _written(picture, lines, grids, (turned - tilt) % 360)

    def _read(self, picture: np.ndarray, boxes: list[Box]) -> tuple[list[_Line], list[Grid]]:
        if not boxes:
            return [], []
        size = median(box.height for box in boxes)
        printed = ink(picture)
        grids = find_grids(printed, size)
        boxes = fit_boxes(boxes, grids, printed, size)
        cuts = [_cut(picture, box) for box in boxes]
        lines = [_Line(box, plain(glyphs), confidence(glyphs), unread, _print_height(cut))
                 for box, cut, (glyphs, unread) in zip(boxes, cuts, self.pool.map(self.line, cuts))]
        return lines, grids


def _cut(picture: np.ndarray, box: Box) -> np.ndarray:
    along = np.float32([cos(radians(box.angle)), sin(radians(box.angle))])
    down = np.float32([-along[1], along[0]])
    corner = np.float32([box.x, box.y]) - along * box.width / 2 - down * box.height / 2
    width, height = max(1, round(box.width)), max(1, round(box.height))
    matrix = cv2.getAffineTransform(np.float32([corner, corner + along * box.width, corner + down * box.height]),
                                    np.float32([[0, 0], [width, 0], [0, height]]))
    line = cv2.warpAffine(picture, matrix, (width, height), flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    return cv2.rotate(line, cv2.ROTATE_90_COUNTERCLOCKWISE) if height > 2 * width else line


def _straightened(picture: np.ndarray, boxes: list[Box]) -> tuple[np.ndarray, list[Box], float]:
    """Turn a slightly tilted page so that its lines and rules are level; the boxes turn with it."""
    long = sorted((b.angle, b.width) for b in boxes if b.width > 5 * b.height)
    if not long:
        return picture, boxes, 0.0
    half, tilt = sum(width for _, width in long) / 2, 0.0
    for tilt, width in long:
        half -= width
        if half <= 0:
            break
    if abs(tilt) < 0.2:
        return picture, boxes, 0.0
    height, width = picture.shape[:2]
    c, s = abs(cos(radians(tilt))), abs(sin(radians(tilt)))
    size = ceil(width * c + height * s), ceil(width * s + height * c)
    matrix = cv2.getRotationMatrix2D((width / 2, height / 2), tilt, 1.0)
    matrix[:, 2] += (size[0] - width) / 2, (size[1] - height) / 2
    picture = cv2.warpAffine(picture, matrix, size, flags=cv2.INTER_CUBIC, borderMode=cv2.BORDER_REPLICATE)
    moved = []
    for box in boxes:
        x, y = matrix @ (box.x, box.y, 1.0)
        moved.append(Box(x, y, box.width, box.height, box.angle - tilt))
    return picture, moved, tilt


def _written(picture: np.ndarray, lines: list[_Line], grids: list[Grid], angle: float) -> dict:
    warnings, items = [], []
    smudges = sum(line.confidence < line.box.needs for line in lines)
    lines = [line for line in lines if line.confidence >= line.box.needs]
    unread = sum(line.unread or not line.text for line in lines)
    lines = [line for line in lines if line.text]
    size = median(line.box.height for line in lines) if lines else 1.0
    lines.sort(key=lambda line: (round(line.box.y / size), line.box.x))
    left = lines
    for grid in grids:
        inside = [line for line in left if grid.holds(line.box.x, line.box.y)]
        if not inside:
            continue
        texts = [[_item(line) for line in inside if place.holds(line.box.x, line.box.y)] for place in grid.cells]
        if not grid.cells or sum(map(len, texts)) != len(inside):
            warnings.append("표의 칸 구분이 확실하지 않아 표로 만들지 않고 줄 순서대로 적었습니다.")
            continue
        left = [line for line in left if line not in inside]
        block = table_block([(p.row, p.column, p.rowspan, p.colspan) for p in grid.cells], texts)
        items.append(Item("", grid.left, grid.top, grid.right, grid.bottom, block))
    items += [_item(line) for line in left]
    weak = sum(line.confidence < LOW_CONFIDENCE for line in lines)
    if weak:
        warnings.append(f"글자를 확실히 읽지 못한 줄이 {weak}개 있습니다(전체 {len(lines)}줄). 원본과 꼭 대조하세요.")
    if unread:
        warnings.append(f"읽지 못해 본문에 넣지 못한 글자나 기호가 {unread}곳 있습니다. 원본과 꼭 대조하세요.")
    if smudges:
        warnings.append(f"글자인지 확실하지 않은 자국 {smudges}곳은 본문에 넣지 않았습니다.")
    letters = sum(len(line.text) for line in lines)
    # Two characters together must be read with confidence somewhere; else it is a photo with shapes like letters.
    readable = any(line.confidence >= 0.6 and len(line.text) > 1 for line in lines)
    height, width = picture.shape[:2]
    blocks = page_blocks(items) if readable else []
    return {
        "width": width, "height": height, "angle": round(angle, 2) % 360,
        "lines": [[line.text, [round(edge, 1) for edge in line.box.bounds()], round(line.confidence, 3)]
                  for line in lines] if readable else [],
        "blocks": blocks,
        "markdown": page_markdown(blocks),
        "confidence": round(sum(line.confidence * len(line.text) for line in lines) / letters, 3) if readable else 0.0,
        "warnings": list(dict.fromkeys(warnings)) if readable else [],
    }


def _item(line: _Line) -> Item:
    return Item(line.text, *line.box.bounds(), size=line.size)
