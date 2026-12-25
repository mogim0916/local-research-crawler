"""Ruled tables in a picture: long level and upright lines, the cells between them, and the text box of every cell."""

from __future__ import annotations

from dataclasses import dataclass, replace
from math import cos, radians, sin

import cv2
import numpy as np

MAX_RULES = 200             # of one direction in one table
MAX_STRAYS = 100
_PRESENT, _ABSENT = 0.7, 0.3     # part of a cell's side that is drawn; what lies between is not certain


@dataclass(slots=True)
class Box:
    """A line of print: centre, length along the line, height and angle in degrees."""

    x: float
    y: float
    width: float
    height: float
    angle: float = 0.0
    needs: float = 0.0         # above 0: ink that the detector did not take for text; it counts from this confidence on

    def bounds(self) -> tuple[float, float, float, float]:
        c, s = abs(cos(radians(self.angle))), abs(sin(radians(self.angle)))
        w, h = (self.width * c + self.height * s) / 2, (self.width * s + self.height * c) / 2
        return self.x - w, self.y - h, self.x + w, self.y + h


@dataclass(frozen=True, slots=True)
class Place:
    """A cell: its position and spans in the table and its rectangle in pixels."""

    row: int
    column: int
    rowspan: int
    colspan: int
    left: float
    top: float
    right: float
    bottom: float

    def holds(self, x: float, y: float) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom


@dataclass(frozen=True, slots=True)
class Grid:
    left: float
    top: float
    right: float
    bottom: float
    cells: tuple[Place, ...]       # empty when the rules do not form a table that can be trusted

    def holds(self, x: float, y: float) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom


def ink(picture: np.ndarray) -> np.ndarray:
    """255 where something is printed, however uneven the light is."""
    grey = cv2.cvtColor(picture, cv2.COLOR_BGR2GRAY)
    return cv2.adaptiveThreshold(grey, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY_INV, 41, 15)


def find_grids(printed: np.ndarray, size: float) -> list[Grid]:
    """`size` is the usual height of a line box: rules are longer than any stroke of a letter."""
    level = cv2.morphologyEx(printed, cv2.MORPH_OPEN, np.ones((1, max(30, round(2.5 * size))), np.uint8))
    upright = cv2.morphologyEx(printed, cv2.MORPH_OPEN, np.ones((max(15, round(1.2 * size)), 1), np.uint8))
    joined = cv2.dilate(level | upright, np.ones((5, 5), np.uint8))
    _, _, areas, _ = cv2.connectedComponentsWithStats(joined)
    grids: list[Grid] = []
    for left, top, width, height, _ in sorted(areas[1:].tolist(), key=lambda a: -a[2] * a[3])[:100]:
        middle = left + width / 2, top + height / 2
        if width < 3 * size or height < 1.5 * size or any(g.cells and g.holds(*middle) for g in grids):
            continue
        part = slice(top, top + height), slice(left, left + width)
        found = _cells(level[part], upright[part], size)
        if found is not None:
            grids.append(Grid(left, top, left + width, top + height, tuple(
                replace(p, left=p.left + left, right=p.right + left, top=p.top + top, bottom=p.bottom + top)
                for p in found)))
    return grids


def _rules(mask: np.ndarray, size: float) -> list[float]:
    """Where the rules of one direction lie. `mask` is turned so that they are level."""
    count, _, areas, centres = cv2.connectedComponentsWithStats(mask)
    found: list[list[float]] = []
    for at in sorted(centres[1:count, 1].tolist()):
        if found and at - found[-1][-1] < max(4, 0.3 * size):
            found[-1].append(at)
        else:
            found.append([at])
    return [sum(group) / len(group) for group in found]


def _cells(level: np.ndarray, upright: np.ndarray, size: float) -> list[Place] | None:
    """The cells of one connected net of rules; [] when it is no regular table, None when it is no table at all."""
    ys, xs = _rules(level, size), _rules(upright.T.copy(), size)
    if len(ys) < 2 or not xs:
        return None
    # Korean tables are often open at the left and the right side: the level rules end where the table ends.
    across = np.flatnonzero(level.any(axis=0))
    if xs[0] - across[0] > size:
        xs.insert(0, float(across[0]))
    if across[-1] - xs[-1] > size:
        xs.append(float(across[-1]))
    rows, columns = len(ys) - 1, len(xs) - 1
    if columns < 1 or rows * columns < 2:
        return None
    if max(rows, columns) > MAX_RULES:
        return []

    def drawn(mask, line: float, start: float, end: float) -> float:
        reach = max(3, round(0.15 * size))
        pad = min(5, (end - start) / 4)
        strip = mask[max(0, round(line) - reach):round(line) + reach + 1, round(start + pad):round(end - pad)]
        return float(strip.any(axis=0).mean()) if strip.size else 0.0

    # Cells without a rule between them are one cell.
    owner = np.arange(rows * columns).reshape(rows, columns)
    sideways = upright.T
    for row in range(rows):
        for column in range(columns):
            for mask, line, start, end, other in (
                    (sideways, xs[column], ys[row], ys[row + 1], (row, column - 1)),
                    (level, ys[row], xs[column], xs[column + 1], (row - 1, column))):
                if min(other) < 0:
                    continue
                part = drawn(mask, line, start, end)
                if _ABSENT < part < _PRESENT:
                    return []
                if part <= _ABSENT and owner[other] != owner[row, column]:
                    owner[owner == owner[row, column]] = owner[other]
    places = []
    for name in dict.fromkeys(owner.ravel().tolist()):
        at = np.argwhere(owner == name)
        (row, column), (last_row, last_column) = at.min(0).tolist(), at.max(0).tolist()
        rowspan, colspan = last_row - row + 1, last_column - column + 1
        if len(at) != rowspan * colspan:
            return []
        places.append(Place(row, column, rowspan, colspan, xs[column], ys[row], xs[last_column + 1], ys[last_row + 1]))
    return places if len(places) > 1 else None


def fit_boxes(boxes: list[Box], grids: list[Grid], printed: np.ndarray, size: float) -> list[Box]:
    """Make every text box belong to one cell: cut those that cross a rule, add print the detector left out."""
    fitted = []
    for box in boxes:
        left, _, right, _ = box.bounds()
        grid = next((g for g in grids if g.holds(box.x, box.y)), None)
        cuts = [left] if grid else []
        for place in sorted(grid.cells, key=lambda p: p.left) if grid else ():
            if place.top <= box.y < place.bottom and left + 0.4 * box.height < place.left < right - 0.4 * box.height:
                cuts.append(place.left)
        if len(cuts) < 2:
            fitted.append(box)
            continue
        for start, end in zip(cuts, [*cuts[1:], right]):
            fitted.append(Box((start + end) / 2, box.y, end - start, box.height, box.angle))
    for place in (p for grid in grids for p in grid.cells):
        if not any(place.holds(box.x, box.y) for box in fitted):
            inset = max(4, round(0.15 * size))
            top, left = round(place.top) + inset, round(place.left) + inset
            marks = cv2.findNonZero(printed[top:round(place.bottom) - inset, left:round(place.right) - inset])
            if marks is None or len(marks) < 12:
                continue
            x, y, width, height = cv2.boundingRect(marks)
            if 0.1 * size <= max(width, height) and height <= 1.5 * size:
                # As high as a line of print, so that a dash does not fill the whole picture.
                fitted.append(Box(left + x + width / 2, top + y + height / 2, width + 0.5 * size,
                                  max(height + 0.4 * size, size), needs=0.6))
    return fitted + _strays(fitted, printed, size)


def _strays(boxes: list[Box], printed: np.ndarray, size: float) -> list[Box]:
    """Print as high as a character in the row of a found line, such as the page number after a row of dots."""
    rest = printed.copy()
    for box in boxes:
        left, top, right, bottom = (max(0, round(edge)) for edge in box.bounds())
        rest[top:bottom, left:right] = 0
    joined = cv2.morphologyEx(rest, cv2.MORPH_CLOSE, np.ones((1, round(0.3 * size) | 1), np.uint8))
    _, _, areas, centres = cv2.connectedComponentsWithStats(joined)
    level = np.array([box.y for box in boxes])
    strays = []
    for (_, _, width, height, _), (x, y) in zip(areas[1:].tolist(), centres[1:].tolist()):
        if (0.3 * size <= height <= 0.9 * size and 0.1 * size <= width <= 3 * size
                and np.abs(level - y).min() < 0.25 * size):
            strays.append(Box(x, y, width + 0.5 * size, size, needs=0.9))
    return strays[:MAX_STRAYS]
