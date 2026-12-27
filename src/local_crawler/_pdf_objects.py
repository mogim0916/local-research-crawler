"""What a PDF page paints, read from PDFium as plain Python values: glyphs, ruling lines, pictures, links, tags.

Nothing is interpreted here. Coordinates are points in the user space of the page (y up); `Frame` turns them into the
direction in which the text is read. PDFium runs no script, form or link; every count is limited, and what a limit
cuts off is counted.
"""

from __future__ import annotations

import ctypes
import math
import re
import time
from bisect import bisect_right
from dataclasses import dataclass, field

import pypdfium2 as pdfium
import pypdfium2.raw as raw

from ._pdf_access import OFF
from .document_base import DocumentParseError

MAX_GLYPHS = 200_000
MAX_OBJECTS = 60_000
MAX_SEGMENTS = 4000
MAX_HOLES = 64
MANY_CORNERS = 20           # more than a frame with round corners has
MAX_FORM_DEPTH = 12
MAX_LINKS = 2000
MAX_WIDGETS = 2000
MAX_TAGS = 50_000
MAX_TAG_DEPTH = 60
MAX_CONTENT_BYTES = 64 * 1024 * 1024
LOCKED = "pdf_encrypted: 암호로 보호된 PDF입니다."
# What PDFium needs per painted object and per shown string on a slow computer; its calls cannot be interrupted.
_OBJECT_SECONDS, _STRING_SECONDS = 1e-5, 3e-5
_ANNOT_HIDDEN = 0x02 | 0x20      # Hidden, NoView
_FIELD_PASSWORD = 1 << 13

_BOLD = re.compile(r"bold|black|heavy|demi|[-,]bd|cmbx|gothicb|견고딕|헤드라인|headline|-(?:b|bi|bd|eb)$|[a-z]BT?$", re.I)
_BOLD_CASE = re.compile(r"[a-z]B$|(?:Myungjo|Gothic|Batang|Dotum|Gulim)B")
_MATH = re.compile(r"^(?:cmmi|cmsy|cmex|msam|msbm|eufm|rsfs|stix.*math|mtmi|mtsy|mtex|rmtmi|rpsyr)|math|euclid|mt-?extra|hwpeq|hancomeqn", re.I)
_MONO = re.compile(r"courier|consol|mono|typewriter|cmtt|lettergothic|menlo|inconsolata", re.I)
_DINGBAT = re.compile(r"symbol|wingding|dingbat|webding|marlett", re.I)


@dataclass(slots=True)
class Font:
    name: str
    bold: bool
    math: bool
    mono: bool
    dingbat: bool


@dataclass(slots=True)
class Run:
    """The text object a glyph belongs to: everything that is equal for all its glyphs."""

    font: Font
    size: float
    angle: float           # of the baseline, counter-clockwise in degrees
    mode: int
    mcid: int
    artifact: bool
    color: tuple | None
    off: bool              # on a layer that is switched off
    plain: bool | None = None      # surely visible; set when that is judged


@dataclass(slots=True)
class Glyph:
    text: str
    x: float               # the origin, on the baseline
    y: float
    box: tuple             # left, bottom, right, top
    run: Run
    ink: bool              # False for a space


@dataclass(slots=True)
class PageObjects:
    number: int
    box: tuple             # the visible part of the page: left, bottom, right, top
    rotation: int          # clockwise quarter turns in the viewer
    glyphs: list = field(default_factory=list)
    lines: list = field(default_factory=list)      # painted straight lines: x0, y0, x1, y1
    fills: list = field(default_factory=list)      # painted areas: left, bottom, right, top, color
    curves: list = field(default_factory=list)     # bounds of what is neither
    drawn: list = field(default_factory=list)      # bounds of painted areas with many corners, such as letters
    images: list = field(default_factory=list)
    links: list = field(default_factory=list)      # (rect, address)
    tags: dict = field(default_factory=dict)       # marked content id -> Tag
    facts: dict = field(default_factory=dict)
    skipped: str = ""


@dataclass(slots=True)
class Tag:
    order: int
    role: str              # the innermost block element: P, H1, LI, TD, Figure, …


class Frame:
    """User space seen in reading direction: u runs along the line, v down the page, both from the corner."""

    def __init__(self, angle: float, box: tuple):
        turn = math.radians(angle)
        self.cos, self.sin = round(math.cos(turn), 12), round(math.sin(turn), 12)
        self.u0 = self.v0 = 0.0
        us, vs = zip(*(self.point(x, y) for x in (box[0], box[2]) for y in (box[1], box[3])))
        self.u0, self.v0 = min(us), min(vs)
        self.width, self.height = max(us) - self.u0, max(vs) - self.v0

    def point(self, x: float, y: float) -> tuple[float, float]:
        return x * self.cos + y * self.sin - self.u0, x * self.sin - y * self.cos - self.v0

    def rect(self, box: tuple) -> tuple[float, float, float, float]:
        (a, b), (c, d) = self.point(box[0], box[1]), self.point(box[2], box[3])
        if self.cos and self.sin:
            (e, f), (g, h) = self.point(box[0], box[3]), self.point(box[2], box[1])
            return min(a, c, e, g), min(b, d, f, h), max(a, c, e, g), max(b, d, f, h)
        return min(a, c), min(b, d), max(a, c), max(b, d)

    def back(self, box: tuple) -> tuple[float, float, float, float]:
        """A rectangle of this frame in user space."""
        points = [((u + self.u0) * self.cos + (v + self.v0) * self.sin, (u + self.u0) * self.sin - (v + self.v0) * self.cos)
                  for u in (box[0], box[2]) for v in (box[1], box[3])]
        xs, ys = zip(*points)
        return min(xs), min(ys), max(xs), max(ys)


def _plain(function, result, *arguments):
    """A PDFium function that takes and gives handles as integers: they are compared a hundred thousand times."""
    return ctypes.cast(function, ctypes.PYFUNCTYPE(result, *arguments))


_handle, _int = ctypes.c_void_p, ctypes.c_int
_char_code = _plain(raw.FPDFText_GetUnicode, ctypes.c_uint, _handle, _int)
_char_object = _plain(raw.FPDFText_GetTextObject, _handle, _handle, _int)
_char_box = _plain(raw.FPDFText_GetLooseCharBox, _int, _handle, _int, _handle)
_char_ink = _plain(raw.FPDFText_GetCharBox, _int, _handle, _int, _handle, _handle, _handle, _handle)
_char_origin = _plain(raw.FPDFText_GetCharOrigin, _int, _handle, _int, _handle, _handle)
_char_made = _plain(raw.FPDFText_IsGenerated, _int, _handle, _int)
_char_hyphen = _plain(raw.FPDFText_IsHyphen, _int, _handle, _int)
_char_unmapped = _plain(raw.FPDFText_HasUnicodeMapError, _int, _handle, _int)


_path_kind = _plain(raw.FPDFPageObj_GetType, _int, _handle)
_path_box = _plain(raw.FPDFPageObj_GetBounds, _int, _handle, _handle, _handle, _handle, _handle)
_path_mode = _plain(raw.FPDFPath_GetDrawMode, _int, _handle, _handle, _handle)
_path_fill = _plain(raw.FPDFPageObj_GetFillColor, _int, _handle, *[_handle] * 4)
_path_stroke = _plain(raw.FPDFPageObj_GetStrokeColor, _int, _handle, *[_handle] * 4)
_mark_count = _plain(raw.FPDFPageObj_CountMarks, _int, _handle)
_mark = _plain(raw.FPDFPageObj_GetMark, _handle, _handle, ctypes.c_ulong)
_mark_name = _plain(raw.FPDFPageObjMark_GetName, _int, _handle, _handle, ctypes.c_ulong, _handle)
_mark_text = _plain(raw.FPDFPageObjMark_GetParamStringValue, _int, _handle, ctypes.c_char_p, _handle, ctypes.c_ulong,
                    _handle)
_mark_number = _plain(raw.FPDFPageObjMark_GetParamIntValue, _int, _handle, ctypes.c_char_p, _handle)
_mark_id = _plain(raw.FPDFPageObj_GetMarkedContentID, _int, _handle)
_page_item = _plain(raw.FPDFPage_GetObject, _handle, _handle, _int)
_form_item = _plain(raw.FPDFFormObj_GetObject, _handle, _handle, ctypes.c_ulong)


def _room(kind, count: int) -> tuple:
    """Values for a PDFium call to fill, and their addresses."""
    values = (kind * count)()
    start, size = ctypes.addressof(values), ctypes.sizeof(kind)
    return values, [start + i * size for i in range(count)]


_edges, _at_edges = _room(ctypes.c_float, 4)
_modes, _at_modes = _room(ctypes.c_int, 2)
_channels, _at_channels = _room(ctypes.c_uint, 4)
_length, _at_length = _room(ctypes.c_ulong, 1)
_buffer = ctypes.create_string_buffer(512)


def _wide(call, limit: int = 4096) -> str:
    """Read UTF-16 text through a PDFium call that takes a buffer and its size in bytes and returns the size it needs."""
    size = call(_buffer, len(_buffer))
    if not 2 < size <= 2 * limit:
        return ""
    if size > len(_buffer):
        buffer = ctypes.create_string_buffer(size)
        call(buffer, size)
        return buffer.raw[:size].decode("utf-16-le", "replace").split("\0", 1)[0]
    return ctypes.string_at(_buffer, size).decode("utf-16-le", "replace").split("\0", 1)[0]


def open_document(content: bytes) -> pdfium.PdfDocument:
    if b"%PDF-" not in content[:1024]:
        raise DocumentParseError("pdf_invalid: input is not a PDF document.", code="unsupported")
    raw.FPDF_SetSandBoxPolicy(raw.FPDF_POLICY_MACHINETIME_ACCESS, False)
    try:
        return pdfium.PdfDocument(content)
    except pdfium.PdfiumError as exc:
        if getattr(exc, "err_code", None) in {raw.FPDF_ERR_PASSWORD, raw.FPDF_ERR_SECURITY}:
            raise DocumentParseError(LOCKED, code="encrypted_document") from exc
        raise DocumentParseError("pdf_invalid: the PDF is damaged and cannot be opened.", code="unsupported") from exc


def is_encrypted(document) -> bool:
    return raw.FPDF_GetSecurityHandlerRevision(document) != -1


class WorkEstimate:
    """How long PDFium will need for a page, told before it starts, because nothing can stop it afterwards.

    A form that draws ten forms that draw ten forms … costs hours in a few hundred bytes, so the painting operators are
    counted through the graph of forms. A cycle in that graph is endless.
    """

    _PAINT = re.compile(rb"(?<![^\s\])>])(?:[SsFfBb]\*?|Do|sh|EI)(?![^\s/\[(<])")
    _SHOW = re.compile(rb"[\])>]\s*(?:TJ|Tj|'|\")")
    _DO = re.compile(rb"/([^\s/<>\[\]()]+)\s+Do(?![^\s/\[(<])")

    def __init__(self, content: bytes, reader):
        self.forms: dict = {}
        self.reader = reader                   # of pypdf, or None if that cannot open the file
        self.has_forms = re.search(rb"/(?:F|#46)(?:o|#6[fF])(?:r|#72)(?:m|#6[dD])(?![A-Za-z])", content) is not None

    def seconds(self, index: int) -> float | None:
        """Seconds for a page; infinite when it is absurd, None when the page cannot be examined."""
        try:
            return self._cost(self._page(index), [])
        except RecursionError:
            return math.inf
        except Exception as exc:
            if "limit" in type(exc).__name__.lower():
                return math.inf
            return None if self.has_forms else 0.0

    def _page(self, index: int):
        node, left = self.reader.trailer["/Root"]["/Pages"], index
        inherited = node.get("/Resources")
        for _ in range(50):
            kids = node["/Kids"]
            if int(node.get("/Count", 0)) == len(kids):       # all kids are pages: no need to open the others
                node = kids[left].get_object()
                left = 0
            else:
                for kid in kids:
                    kid = kid.get_object()
                    count = int(kid.get("/Count", 0)) if "/Kids" in kid else 1
                    if left < count:
                        break
                    left -= count
                else:
                    raise ValueError("page tree")
                node = kid
            inherited = node.get("/Resources", inherited)
            if "/Kids" not in node:
                return {"/Resources": inherited, "/Contents": node.get("/Contents")}
        raise ValueError("page tree")

    def _cost(self, holder, path: list) -> float:
        if path:
            data = holder.get_data()
        else:
            contents = holder["/Contents"]
            contents = contents.get_object() if contents is not None else []
            parts, size = [], 0
            for part in contents if isinstance(contents, list) else [contents]:
                parts.append(part.get_object().get_data())
                size += len(parts[-1])
                if size > MAX_CONTENT_BYTES:
                    return math.inf
            data = b"\n".join(parts)
        if len(data) > MAX_CONTENT_BYTES:
            return math.inf
        cost = (len(self._PAINT.findall(data)) * _OBJECT_SECONDS + len(self._SHOW.findall(data)) * _STRING_SECONDS
                + len(data) * 2e-8)
        names = self._DO.findall(data) if b"Do" in data else ()
        if not names:
            return cost
        resources = holder.get("/Resources")
        objects = (resources.get_object().get("/XObject") if resources is not None else None) or {}
        objects = objects.get_object() if hasattr(objects, "get_object") else objects
        costs = {}
        for name in set(names):
            entry = objects.raw_get("/" + name.decode("latin-1")) if "/" + name.decode("latin-1") in objects else None
            key = getattr(entry, "idnum", id(entry))
            if entry is None:
                continue
            if key in path:                          # a form inside itself: PDFium would unfold it for hours
                return math.inf
            if key not in self.forms:
                form = entry.get_object()
                self.forms[key] = (self._cost(form, [*path, key]) if form.get("/Subtype") == "/Form"
                                   and len(path) < 40 else 0.0)
            costs[name] = self.forms[key]
        return cost + sum(costs.get(name, 0.0) for name in names)


def read_page(document, index: int, *, deadline: float) -> PageObjects:
    """Everything a page paints. Past the deadline the rest of the page is left out and counted."""
    page = raw.FPDF_LoadPage(document, index)
    if not page:
        return PageObjects(index + 1, (0, 0, 612, 792), 0, skipped="damaged")
    try:
        bounds = raw.FS_RECTF()
        known = raw.FPDF_GetPageBoundingBox(page, bounds)
        box = (bounds.left, bounds.bottom, bounds.right, bounds.top)
        if not known or not all(map(math.isfinite, box)) or box[2] - box[0] < 1 or box[3] - box[1] < 1:
            box = (0.0, 0.0, 612.0, 792.0)
        result = PageObjects(index + 1, box, raw.FPDFPage_GetRotation(page) % 4)
        _read_tags(page, result)
        off = _read_paint(page, result, deadline)
        _read_glyphs(page, result, off, deadline)
        _read_annotations(document, page, result, deadline)
        return result
    finally:
        raw.FPDF_ClosePage(page)


def _read_glyphs(page, result: PageObjects, off: set[int], deadline: float) -> None:
    text = raw.FPDFText_LoadPage(page)
    if not text:
        return
    try:
        handle = ctypes.cast(text, _handle).value
        count = raw.FPDFText_CountChars(text)
        fonts: dict[int, Font] = {}
        runs: dict[int, Run] = {}
        rect, x, y = raw.FS_RECTF(), ctypes.c_double(), ctypes.c_double()
        ink = [ctypes.c_double() for _ in range(4)]
        at_rect, at_x, at_y = ctypes.addressof(rect), ctypes.addressof(x), ctypes.addressof(y)
        at_ink = [ctypes.addressof(value) for value in ink]
        glyphs, run, known = result.glyphs, None, None
        unmapped = sampled = high = 0
        measured, shift, isfinite = None, (0.0, 0.0), math.isfinite
        step = max(1, count // 400)
        for i in range(count):
            if len(glyphs) >= MAX_GLYPHS or (not i & 1023 and time.monotonic() > deadline):
                result.facts["characters_left_out"] = count - i
                break
            code = _char_code(handle, i)
            if 0xD800 <= code < 0xDC00 and i + 1 < count and 0xDC00 <= _char_code(handle, i + 1) < 0xE000:
                high = code
                continue
            if 0xDC00 <= code < 0xE000 and high:
                code = 0x10000 + ((high - 0xD800) << 10) + (code - 0xDC00)
            elif 0xD800 <= code < 0xE000:                            # half of a pair is no character
                code = 0xFFFD
            high = 0
            if code in (32, 13, 10) and _char_made(handle, i):       # PDFium's own guess of a gap or a line end
                continue
            owner = _char_object(handle, i)
            if owner and owner != known:
                known = owner
                run = runs.get(owner)
                if run is None:
                    run = runs[owner] = _read_run(text, i, owner, fonts, owner in off or _is_off(owner))
            if run is None or not _char_box(handle, i, at_rect):
                continue
            box = (rect.left, rect.bottom, rect.right, rect.top)
            if not isfinite(sum(box)):
                continue
            if run is not measured or run.angle not in (0.0, 90.0):
                if not _char_origin(handle, i, at_x, at_y) or not isfinite(x.value + y.value):
                    continue
                origin = (x.value, y.value)
                shift, measured = (origin[0] - box[0], origin[1] - box[1]), run
            else:                      # the glyphs of one run share their baseline: one call less for each
                origin = (box[0] + shift[0], box[1] + shift[1])
            if code == 2 or (code < 32 and _char_hyphen(handle, i)):       # PDFium's mark for a hyphen at a line end
                code = 0x2D
            if not i % step:
                sampled += 1
                unmapped += _char_unmapped(handle, i) == 1
            char = chr(code)
            blank = char.isspace() or char == "\u200b"
            if code < 32 and not blank or 0x7F <= code < 0xA0:        # a bare code of the font, no text
                char, blank = "\ufffd", False
            if (box[2] - box[0] <= 0 or box[3] - box[1] <= 0) and _char_ink(handle, i, *at_ink):
                box = (ink[0].value, ink[2].value, ink[1].value, ink[3].value)
            glyphs.append(Glyph(" " if blank else char, *origin, box, run, not blank))
        result.facts.update(characters=len(glyphs), unmapped_share=round(unmapped / sampled, 3) if sampled else 0.0)
    finally:
        raw.FPDFText_ClosePage(text)


def _read_run(text, index: int, owner: int, fonts: dict[int, Font], off: bool) -> Run:
    item = ctypes.cast(owner, raw.FPDF_PAGEOBJECT)
    matrix = raw.FS_MATRIX()
    raw.FPDFText_GetMatrix(text, index, matrix)
    size = raw.FPDFText_GetFontSize(text, index) * (math.hypot(matrix.c, matrix.d) or 1.0)
    angle = math.degrees(math.atan2(matrix.b, matrix.a)) % 360 if matrix.a or matrix.b else 0.0
    handle = raw.FPDFTextObj_GetFont(item)
    key = ctypes.cast(handle, _handle).value or 0
    font = fonts.get(key)
    if font is None:
        buffer = ctypes.create_string_buffer(256)
        length = raw.FPDFFont_GetBaseFontName(handle, buffer, 256) if handle else 0
        name = buffer.raw[:max(0, min(length, 256) - 1)]
        try:
            name = name.decode("utf-8")
        except UnicodeDecodeError:                       # Korean programs write font names in their own code page
            name = name.decode("cp949", "replace")
        name = re.sub(r"^[A-Z]{6}\+", "", name)
        flags = raw.FPDFFont_GetFlags(handle) if handle else 0
        weight = raw.FPDFFont_GetWeight(handle) if handle else 400
        bold = bool(_BOLD.search(name) or _BOLD_CASE.search(name)) or flags & (1 << 18) != 0 or 600 <= weight <= 1000
        font = fonts[key] = Font(name, bold, bool(_MATH.search(name)), bool(_MONO.search(name)) or flags & 1 == 1,
                                 bool(_DINGBAT.search(name)))
    artifact, mcid = _marks(owner)
    return Run(font, abs(size) if math.isfinite(size) else 0.0, angle, raw.FPDFTextObj_GetTextRenderMode(item),
               mcid, artifact, _color(owner, _path_fill), off)


_ARTIFACT, _FIGURE = (f"{role}\0".encode("utf-16-le") for role in ("Artifact", "Figure"))


def _marks(item: int) -> tuple[bool, int]:
    count = _mark_count(item)
    for i in range(min(count, 8)):
        mark = _mark(item, i)
        if (mark and _mark_name(mark, _buffer, len(_buffer), *_at_length)
                and ctypes.string_at(_buffer, min(_length[0], 64)) == _ARTIFACT):
            return True, -1
    return False, _mark_id(item) if count > 0 else -1


def _is_off(item: int) -> bool:
    return any((mark := _mark(item, i)) and _mark_number(mark, OFF.encode(), *_at_modes[:1])
               for i in range(min(_mark_count(item), 50)))


def _show_replaced(item: int) -> None:
    """PDFium reads the replacement text of a mark instead of what is drawn. Drop one that is blank or tells a figure:
    the labels of a chart would vanish."""
    for i in range(min(_mark_count(item), 8) - 1, -1, -1):
        mark = _mark(item, i)
        if not mark or not _mark_text(mark, b"ActualText", _buffer, len(_buffer), *_at_length) or _length[0] > len(_buffer):
            continue
        blank = not ctypes.string_at(_buffer, _length[0]).decode("utf-16-le", "replace").strip("\0 \t\r\n\u00a0")
        if blank or (_mark_name(mark, _buffer, len(_buffer), *_at_length)
                     and ctypes.string_at(_buffer, min(_length[0], 64)) == _FIGURE):
            raw.FPDFPageObj_RemoveMark(ctypes.cast(item, raw.FPDF_PAGEOBJECT), ctypes.cast(mark, raw.FPDF_PAGEOBJECTMARK))


def _color(item: int, read) -> tuple | None:
    return tuple(_channels) if read(item, *_at_channels) else None


def is_white(color: tuple | None) -> bool:
    return color is not None and min(color[:3]) >= 250


def _read_paint(page, result: PageObjects, deadline: float) -> set[int]:
    """Lines, areas and pictures, through nested forms. Returns the text objects on layers that are switched off."""
    left, hidden = MAX_OBJECTS, set()
    omitted = 0

    def walk(count, get, holder, matrix, depth, off) -> None:
        nonlocal left, omitted
        for i in range(max(0, count)):
            if left <= 0 or (not left & 255 and time.monotonic() > deadline):
                omitted += count - i
                left = 0
                return
            left -= 1
            item = get(holder, i)
            if not item:
                continue
            kind, unseen = _path_kind(item), off or _is_off(item)
            if kind == raw.FPDF_PAGEOBJ_TEXT:
                _show_replaced(item)
                if unseen:
                    hidden.add(item)
            elif unseen and kind != raw.FPDF_PAGEOBJ_FORM:
                continue
            elif kind == raw.FPDF_PAGEOBJ_PATH:
                _read_path(item, matrix, result)
            elif kind in (raw.FPDF_PAGEOBJ_IMAGE, raw.FPDF_PAGEOBJ_SHADING):
                box = _bounds(item, matrix)
                if box:
                    if kind == raw.FPDF_PAGEOBJ_IMAGE:
                        result.images.append(box)
                    else:
                        result.fills.append((*box, None))
            elif kind == raw.FPDF_PAGEOBJ_FORM:
                if depth >= MAX_FORM_DEPTH:
                    omitted += 1
                    continue
                own = raw.FS_MATRIX()
                form = ctypes.cast(item, raw.FPDF_PAGEOBJECT)
                raw.FPDFPageObj_GetMatrix(form, own)
                walk(raw.FPDFFormObj_CountObjects(form), _form_item, item, _multiply(_tuple(own), matrix), depth + 1,
                     unseen)

    walk(raw.FPDFPage_CountObjects(page), _page_item, ctypes.cast(page, _handle).value, None, 0, False)
    if omitted:
        result.facts["objects_left_out"] = omitted
    return hidden


def _tuple(m) -> tuple:
    return m.a, m.b, m.c, m.d, m.e, m.f


def _multiply(m: tuple, n: tuple | None) -> tuple:
    if n is None:
        return m
    return (m[0] * n[0] + m[1] * n[2], m[0] * n[1] + m[1] * n[3], m[2] * n[0] + m[3] * n[2], m[2] * n[1] + m[3] * n[3],
            m[4] * n[0] + m[5] * n[2] + n[4], m[4] * n[1] + m[5] * n[3] + n[5])


def _apply(m: tuple, x: float, y: float) -> tuple[float, float]:
    return x * m[0] + y * m[2] + m[4], x * m[1] + y * m[3] + m[5]


def _bounds(item, matrix) -> tuple | None:
    if not _path_box(item, *_at_edges):
        return None
    box = tuple(_edges)
    if matrix is not None:
        xs, ys = zip(*(_apply(matrix, x, y) for x in (box[0], box[2]) for y in (box[1], box[3])))
        box = (min(xs), min(ys), max(xs), max(ys))
    return box if math.isfinite(sum(box)) else None


def _thin(box: tuple) -> bool:
    width, height = box[2] - box[0], box[3] - box[1]
    return min(width, height) <= 1.2 or (min(width, height) <= 2.5 and max(width, height) > 4)


def _middle(box: tuple) -> tuple:
    """The line that a thin area draws."""
    x, y = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    return (box[0], y, box[2], y) if box[2] - box[0] > box[3] - box[1] else (x, box[1], x, box[3])


def _read_path(item, matrix, result: PageObjects) -> None:
    if not _path_mode(item, *_at_modes):
        return
    fill, stroke = _modes
    ink = _color(item, _path_stroke) if stroke else None
    paint = _color(item, _path_fill) if fill else None
    stroked = stroke and not (ink and (is_white(ink) or ink[3] == 0))
    filled = fill and not (paint and paint[3] == 0)
    if not stroked and not filled:
        return
    box = _bounds(item, matrix)
    if box and _thin(box):                          # by far the most paths are one straight line
        if stroked or not is_white(paint):
            result.lines.append(_middle(box))
        return
    item = ctypes.cast(item, raw.FPDF_PAGEOBJECT)
    count = raw.FPDFPath_CountSegments(item)
    own = raw.FS_MATRIX()
    raw.FPDFPageObj_GetMatrix(item, own)
    whole = _multiply(_tuple(own), matrix)
    if filled and box and count > MANY_CORNERS:
        result.drawn.append(box)
    x, y = ctypes.c_float(), ctypes.c_float()
    part: list = []
    parts, curved = [part], count > MAX_SEGMENTS
    for i in range(0 if curved else count):
        segment = raw.FPDFPath_GetPathSegment(item, i)
        kind = raw.FPDFPathSegment_GetType(segment)
        if kind == raw.FPDF_SEGMENT_BEZIERTO:
            curved = True
            break
        raw.FPDFPathSegment_GetPoint(segment, x, y)
        point = _apply(whole, x.value, y.value)
        if not all(map(math.isfinite, point)):
            return
        if kind == raw.FPDF_SEGMENT_MOVETO and part:
            part = []
            parts.append(part)
        part.append(point)
        if raw.FPDFPathSegment_GetClose(segment) and part[0] != point:
            part.append(part[0])
    if curved:
        if box:
            result.curves.append(box)
            if filled:
                result.fills.append((*box, None))      # its true outline is unknown
        return
    boxes = [_extent(points) for points in parts if len(points) > 1] if len(parts) <= MAX_HOLES else []
    for points in parts:
        if len(points) < 2:
            continue
        box = _extent(points)
        level = all(abs(a[0] - b[0]) < 0.3 or abs(a[1] - b[1]) < 0.3 for a, b in zip(points, points[1:]))
        if not level:
            result.curves.append(box)
        if filled:
            if level and _thin(box):
                if not is_white(paint):
                    result.lines.append(_middle(box))
                continue
            hole = next((other for other in boxes if other != box and _surrounds(box, other)), None)
            if hole and level and max(abs(a - b) for a, b in zip(box, hole)) <= 2.5:       # a frame drawn as an area
                if not is_white(paint):
                    left, bottom, right, top = box
                    result.lines += [(left, bottom, right, bottom), (left, top, right, top),
                                     (left, bottom, left, top), (right, bottom, right, top)]
                continue
            if any(_surrounds(other, box) for other in boxes if other != box):
                continue                               # the hole itself
            solid = boxes and not hole and _area(points) > 0.95 * (box[2] - box[0]) * (box[3] - box[1])
            result.fills.append((*box, paint if solid else None))
        if stroked and level:
            result.lines.extend((*a, *b) for a, b in zip(points, points[1:]) if a != b)


def _extent(points: list[tuple]) -> tuple:
    xs, ys = zip(*points)
    return min(xs), min(ys), max(xs), max(ys)


def _surrounds(outer: tuple, inner: tuple) -> bool:
    return outer[0] <= inner[0] and outer[1] <= inner[1] and outer[2] >= inner[2] and outer[3] >= inner[3]


def _area(points: list[tuple]) -> float:
    return abs(sum(a[0] * b[1] - b[0] * a[1] for a, b in zip(points, [*points[1:], points[0]]))) / 2


def _rect(value) -> tuple:
    return (min(value.left, value.right), min(value.top, value.bottom), max(value.left, value.right),
            max(value.top, value.bottom))


def _read_annotations(document, page, result: PageObjects, deadline: float) -> None:
    start, link = ctypes.c_int(0), raw.FPDF_LINK()
    while len(result.links) < MAX_LINKS and raw.FPDFLink_Enumerate(page, start, link):
        action = raw.FPDFLink_GetAction(link)
        if not action or raw.FPDFAction_GetType(action) != raw.PDFACTION_URI:
            continue
        size = raw.FPDFAction_GetURIPath(document, action, None, 0)
        if not 1 < size <= 4096:
            continue
        buffer = ctypes.create_string_buffer(size)
        raw.FPDFAction_GetURIPath(document, action, buffer, size)
        address = buffer.value.decode("utf-8", "replace").strip()
        if not re.match(r"(?:https?://|mailto:)[^\s<>]+$", address, re.I):
            result.facts["links_left_out"] = result.facts.get("links_left_out", 0) + 1
            continue
        quads = raw.FPDFLink_CountQuadPoints(link)
        for i in range(min(max(quads, 0), 50)):
            quad = raw.FS_QUADPOINTSF()
            if raw.FPDFLink_GetQuadPoints(link, i, quad):
                xs, ys = (quad.x1, quad.x2, quad.x3, quad.x4), (quad.y1, quad.y2, quad.y3, quad.y4)
                result.links.append(((min(xs), min(ys), max(xs), max(ys)), address))
        rect = raw.FS_RECTF()
        if quads <= 0 and raw.FPDFLink_GetAnnotRect(link, rect):
            result.links.append((_rect(rect), address))
    for i in range(min(raw.FPDFPage_GetAnnotCount(page), MAX_WIDGETS)):
        if time.monotonic() > deadline:
            break
        annot = raw.FPDFPage_GetAnnot(page, i)
        if not annot:
            continue
        try:
            _read_field(annot, result)
        finally:
            raw.FPDFPage_CloseAnnot(annot)


def _read_field(annot, result: PageObjects) -> None:
    """What was typed into a form field or a text box on the page. A viewer shows it, the page itself lacks it."""
    kind = raw.FPDFAnnot_GetSubtype(annot)
    if kind not in (raw.FPDF_ANNOT_WIDGET, raw.FPDF_ANNOT_FREETEXT) or raw.FPDFAnnot_GetFlags(annot) & _ANNOT_HIDDEN:
        return
    number = ctypes.c_float()
    key = b"Contents"
    if kind == raw.FPDF_ANNOT_WIDGET:
        result.facts["form_fields"] = result.facts.get("form_fields", 0) + 1
        flags = int(number.value) if raw.FPDFAnnot_GetNumberValue(annot, b"Ff", number) else 0
        if flags & _FIELD_PASSWORD or _wide(lambda b, n: raw.FPDFAnnot_GetStringValue(
                annot, b"FT", ctypes.cast(b, ctypes.POINTER(raw.FPDF_WCHAR)), n)) not in ("Tx", "Ch"):
            return
        key = b"V"
    value = _wide(lambda b, n: raw.FPDFAnnot_GetStringValue(annot, key, ctypes.cast(b, ctypes.POINTER(raw.FPDF_WCHAR)), n))
    rect = raw.FS_RECTF()
    if not value.strip() or not raw.FPDFAnnot_GetRect(annot, rect):
        return
    left, bottom, right, top = _rect(rect)
    lines = value.replace("\r\n", "\n").replace("\r", "\n").split("\n")[:200]
    size = max(1.0, min(10.0, (top - bottom) / len(lines) / 1.2, (right - left) / max(1, max(map(len, lines))) * 2))
    run = Run(Font("", False, False, False, False), size, 0.0, 0, -1, False, None, False)
    for row, line in enumerate(lines):
        y = top - (row + 1) * (top - bottom) / len(lines) + size * 0.3
        for at, char in enumerate(line):
            x = left + 1 + at * size / 2
            result.glyphs.append(Glyph(" " if char.isspace() else char, x, y, (x, y, x + size / 2, y + size), run,
                                       not char.isspace()))


def _read_tags(page, result: PageObjects) -> None:
    """The elements of the structure tree that own marked content on this page, in reading order."""
    tree = raw.FPDF_StructTree_GetForPage(page)
    if not tree:
        return
    try:
        budget = MAX_TAGS

        def walk(element, role: str, depth: int) -> None:
            nonlocal budget
            kind = _wide(lambda b, n: raw.FPDF_StructElement_GetType(element, b, n), 128)
            if kind not in ("Span", "Link", "Reference", "Quote", "Code", "Em", "Strong", "Sub", ""):
                role = kind
            for i in range(max(0, raw.FPDF_StructElement_CountChildren(element))):
                budget -= 1
                if budget <= 0:
                    return
                child = raw.FPDF_StructElement_GetChildAtIndex(element, i)
                if child:
                    if depth < MAX_TAG_DEPTH:
                        walk(child, role, depth + 1)
                    continue
                mcid = raw.FPDF_StructElement_GetChildMarkedContentID(element, i)
                if mcid >= 0 and mcid not in result.tags:
                    result.tags[mcid] = Tag(len(result.tags), role)

        for i in range(max(0, raw.FPDF_StructTree_CountChildren(tree))):
            child = raw.FPDF_StructTree_GetChildAtIndex(tree, i)
            if child and budget > 0:
                walk(child, "", 0)
    finally:
        raw.FPDF_StructTree_Close(tree)


def outline(document, *, limit: int = 1000, deadline: float = math.inf) -> list[dict]:
    """The bookmarks as level, title and page, in document order."""
    found: list[dict] = []
    stack = [(raw.FPDFBookmark_GetFirstChild(document, None), 1)]
    seen: set[int] = set()
    while stack and len(found) < limit and time.monotonic() < deadline:
        mark, level = stack.pop()
        address = ctypes.cast(mark, _handle).value if mark else None
        if address is None or address in seen:
            continue
        seen.add(address)
        stack.append((raw.FPDFBookmark_GetNextSibling(document, mark), level))
        title = " ".join(_wide(lambda b, n: raw.FPDFBookmark_GetTitle(mark, b, n)).split())
        target = raw.FPDFBookmark_GetDest(document, mark)
        page = raw.FPDFDest_GetDestPageIndex(document, target) if target else -1
        if title:
            found.append({"level": level, "title": title[:500], "page": page + 1 if page >= 0 else None})
        if level < 12:
            stack.append((raw.FPDFBookmark_GetFirstChild(document, mark), level + 1))
    return found


def covered(boxes: list, point: tuple[float, float]) -> bool:
    return any(box[0] <= point[0] <= box[2] and box[1] <= point[1] <= box[3] for box in boxes)


def area_share(boxes: list, page: tuple) -> float:
    """The share of the page that the boxes cover together, on a grid of 32 by 32."""
    steps = 32
    xs = [page[0] + (page[2] - page[0]) * (i + 0.5) / steps for i in range(steps)]
    ys = [page[1] + (page[3] - page[1]) * (i + 0.5) / steps for i in range(steps)]
    hit = set()
    for left, bottom, right, top in (box[:4] for box in boxes[:5000]):
        columns = range(bisect_right(xs, left), bisect_right(xs, right))
        rows = range(bisect_right(ys, bottom), bisect_right(ys, top))
        hit.update((c, r) for c in columns for r in rows)
        if len(hit) == steps * steps:
            break
    return len(hit) / (steps * steps)
