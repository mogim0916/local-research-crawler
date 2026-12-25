"""Small writers of binary Office files for the tests: an OLE container, a Word document and a PowerPoint presentation.

They write only what the tests need, straight from the layouts in [MS-CFB], [MS-DOC], [MS-ODRAW] and [MS-PPT].
"""

from __future__ import annotations

import struct

FREE, END, FAT = 0xFFFFFFFF, 0xFFFFFFFE, 0xFFFFFFFD


def ole(streams: dict[str, bytes]) -> bytes:
    """An OLE file with 512-byte sectors; small streams go to the mini stream. "Folder/Name" makes a storage."""
    entries = [["Root Entry", 5, FREE, FREE, FREE, 0, b""]]
    folders = {"": 0}
    for path, data in streams.items():
        folder, _, name = path.rpartition("/")
        if folder not in folders:
            folders[folder] = len(entries)
            entries.append([folder, 1, FREE, FREE, FREE, 0, b""])
            _child(entries, 0, folders[folder])
        entries.append([name, 2, FREE, FREE, FREE, 0, data])
        _child(entries, folders[folder], len(entries) - 1)
    mini, mini_fat = b"", []
    for entry in entries:
        if entry[1] == 2 and len(entry[6]) < 4096:
            entry[5] = len(mini_fat)
            count = (len(entry[6]) + 63) // 64
            mini_fat += [*range(len(mini_fat) + 1, len(mini_fat) + count), END] if count else []
            mini += entry[6].ljust(64 * count, b"\0")
    fat, sectors = [], []

    def store(data: bytes) -> int:
        count = (len(data) + 511) // 512
        if not count:
            return END
        first = len(fat)
        fat.extend([*range(first + 1, first + count), END])
        sectors.append(data.ljust(512 * count, b"\0"))
        return first

    for entry in entries:
        if entry[1] == 2 and len(entry[6]) >= 4096:
            entry[5] = store(entry[6])
    entries[0][5], entries[0][6] = store(mini), mini
    mini_start = store(struct.pack(f"<{len(mini_fat)}I", *mini_fat).ljust(-(-4 * len(mini_fat) // 512) * 512, b"\xff"))
    directory = b""
    for name, kind, left, right, child, start, data in entries:
        raw = name.encode("utf-16-le") + b"\0\0"
        directory += raw.ljust(64, b"\0") + struct.pack("<H2B3I", len(raw), kind, 1, left, right, child) + bytes(36)
        directory += struct.pack("<2I", start if data else END, len(data) if kind != 1 else 0) + bytes(4)
    directory_start = store(directory)
    count = 1
    while (len(fat) + count) > 128 * count:
        count += 1
    places = range(len(fat), len(fat) + count)
    fat += [FAT] * count
    table = struct.pack(f"<{len(fat)}I", *fat).ljust(512 * count, b"\xff")
    header = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + bytes(16) + struct.pack(
        "<5H", 0x3E, 3, 0xFFFE, 9, 6) + bytes(6) + struct.pack(
        "<9I", 0, count, directory_start, 0, 4096, mini_start, (len(mini_fat) + 127) // 128, END, 0)
    header += struct.pack(f"<{count}I", *places).ljust(436, b"\xff")
    return header + b"".join(sectors) + table


def _child(entries: list[list], parent: int, child: int) -> None:
    if entries[parent][4] == FREE:
        entries[parent][4] = child
        return
    at = entries[parent][4]
    while entries[at][3] != FREE:           # a tree that only grows to the right is valid enough for a reader
        at = entries[at][3]
    entries[at][3] = child


def summary(title: str = "", author: str = "", created: int = 0, *, codepage: int = 949) -> bytes:
    encoding = {1200: "utf-16-le", 65001: "utf-8"}.get(codepage, f"cp{codepage}")
    items = [(1, struct.pack("<2I", 2, codepage))]
    for key, text in ((2, title), (4, author)):
        if text:
            raw = (text + "\0").encode(encoding)
            items.append((key, struct.pack("<2I", 30, len(raw)) + raw.ljust(-(-len(raw) // 4) * 4, b"\0")))
    if created:
        items.append((12, struct.pack("<IQ", 0x40, created)))
    table, body, at = b"", b"", 8 + 8 * len(items)
    for key, data in items:
        table += struct.pack("<2I", key, at + len(body))
        body += data
    section = struct.pack("<2I", at + len(body), len(items)) + table + body
    return struct.pack("<2HI", 0xFFFE, 0, 0) + bytes(16) + struct.pack("<I", 1) + bytes(16) + struct.pack("<I", 48) + section


def record(kind: int, data: bytes | list[bytes] = b"", instance: int = 0, version: int | None = None) -> bytes:
    """An OfficeArt or PowerPoint record; a list of records makes a container."""
    container = isinstance(data, list)
    data = b"".join(data) if container else data
    version = (0xF if container else 0) if version is None else version
    return struct.pack("<2HI", instance << 4 | version, kind, len(data)) + data


def options(values: dict[int, int | bytes]) -> bytes:
    """The property table of a shape."""
    table = b"".join(struct.pack("<HI", key | (0x8000 if isinstance(value, bytes) else 0),
                                 len(value) if isinstance(value, bytes) else value) for key, value in values.items())
    return record(0xF00B, table + b"".join(value for value in values.values() if isinstance(value, bytes)),
                  len(values), 3)


def shape(number: int, *parts: bytes, kind: int = 1, flags: int = 0xA00, values: dict | None = None) -> bytes:
    return record(0xF004, [record(0xF00A, struct.pack("<2I", number, flags), kind, 2),
                           *([options(values)] if values else []), *parts])


# -- Word ----------------------------------------------------------------------------------------------------------------

def sprm(code: int, value: int | bytes) -> bytes:
    """One property modifier; the size of its operand follows from its code."""
    size = (1, 1, 2, 4, 2, 2, 0, 3)[code >> 13]
    if isinstance(value, int):
        value = (value & (1 << 8 * size) - 1).to_bytes(size, "little")
    elif not size:
        value = (struct.pack("<H", len(value) + 1) if code == 0xD608 else bytes([len(value)])) + value
    return struct.pack("<H", code) + value


HIDDEN, DELETED, SPECIAL = sprm(0x083C, 1), sprm(0x0800, 1), sprm(0x0855, 1)
IN_TABLE = sprm(0x2416, 1)


def units(text: str) -> str:
    """The text with one character for each UTF-16 unit, as Word counts."""
    raw = text.encode("utf-16-le", "surrogatepass")
    return "".join(map(chr, struct.unpack(f"<{len(raw) // 2}H", raw)))


class P:
    """A paragraph: runs (text, or text with character modifiers), its end mark, style and modifiers."""

    def __init__(self, *runs, end: str = "\r", style: int = 0, props: bytes = b"", mark: bytes = b""):
        runs = [run if isinstance(run, tuple) else (run, b"") for run in runs] + ([(end, mark)] if end else [])
        self.runs = [(units(run), modifiers) for run, modifiers in runs]
        self.style, self.props = style, props

    @property
    def text(self) -> str:
        return "".join(text for text, _ in self.runs)


def cell(*runs, depth: int = 1, last: bool = True, props: bytes = b"") -> P:
    """A paragraph in a table cell; `last` ends the cell."""
    inner = sprm(0x6649, depth) + (sprm(0x244B, 1) if last and depth > 1 else b"")
    return P(*runs, end="\x07" if last and depth == 1 else "\r", props=IN_TABLE + inner + props)


def row_end(edges: list[int], flags: list[int] | None = None, *, depth: int = 1, extra: bytes = b"") -> P:
    count = len(edges) - 1
    cells = b"".join(struct.pack("<H", flag) + bytes(18) for flag in flags or [0] * count)
    define = sprm(0xD608, bytes([count]) + struct.pack(f"<{count + 1}h", *edges) + cells)
    ttp = sprm(0x2417, 1) if depth == 1 else sprm(0x244B, 1) + sprm(0x244C, 1)
    return P(end="\x07" if depth == 1 else "\r", props=IN_TABLE + sprm(0x6649, depth) + ttp + define + extra)


def field(instruction: str, *result, hidden: bool = True) -> list:
    """The runs of a field; without a result it has no separator."""
    middle = [("\x14", SPECIAL), *result] if result else []
    return [("\x13", SPECIAL), instruction, *middle, ("\x15", SPECIAL)]


def style(name: str = "", *, sti: int = 0xFFE, kind: int = 1, base: int = 0xFFF, para: bytes = b"", char: bytes = b"") -> bytes:
    sets = [struct.pack("<H", 0) + para, char] if kind == 1 else [char]
    data = struct.pack("<5H", sti, base << 4 | kind, len(sets), 0, 0) + struct.pack("<H", len(name))
    data += name.encode("utf-16-le") + b"\0\0"
    for item in sets:
        data += b"\0" * (len(data) & 1) + struct.pack("<H", len(item)) + item
    return struct.pack("<H", len(data)) + data + b"\0" * (len(data) & 1)


def level(text: str, number_format: int = 0, *, start: int = 1, legal: bool = False, restart: int | None = None) -> bytes:
    """A list level. "\\0" … "\\8" in the text stand for the numbers of the levels."""
    marks = bytes(index + 1 for index, char in enumerate(text) if ord(char) < 9)
    flags = (4 if legal else 0) | (8 if restart is not None else 0)
    data = struct.pack("<i2B", start, number_format, flags) + marks.ljust(9, b"\0") + bytes(9) + bytes([0, 0, restart or 0, 0])
    return data + struct.pack("<H", len(text)) + text.encode("utf-16-le")


def lists(definitions: list[list[bytes]], overrides: list[tuple[int, dict[int, int]]]) -> dict[int, bytes]:
    """The tables of list definitions and overrides (list number, {level: first number})."""
    heads = b"".join(struct.pack("<2i", index + 1, 0) + bytes(18) + bytes([len(levels) == 1, 0])
                     for index, levels in enumerate(definitions))
    texts = b"".join(b"".join(levels) for levels in definitions)
    changes = b"".join(struct.pack("<i", number + 1) + bytes(8) + bytes([len(starts), 0, 0, 0]) for number, starts in overrides)
    data = b"".join(b"\xff\xff\xff\xff" + b"".join(struct.pack("<iI", first, at | 0x10) for at, first in starts.items())
                    for _, starts in overrides)
    return {73: struct.pack("<H", len(definitions)) + heads + texts, 74: struct.pack("<I", len(overrides)) + changes + data}


def fonts(*names: str) -> bytes:
    items = [bytes(39) + name.encode("utf-16-le") + b"\0\0" for name in names]
    return struct.pack("<2H", len(names), 0) + b"".join(bytes([len(item)]) + item for item in items)


def positions(story: list[P], char: str) -> list[int]:
    text = "".join(para.text for para in story)
    return [at for at, value in enumerate(text) if value == char]


def plc(places: list[int], items: list[bytes]) -> bytes:
    return struct.pack(f"<{len(places)}I", *places) + b"".join(items)


def notes(body: list[P], story: list[P], *, first: int, char: str = "\x02", automatic: bool = True) -> dict[int, bytes]:
    """The tables of footnotes (first=2) or endnotes (first=46): one paragraph of the story for each mark in the body."""
    places = positions(body, char)
    starts = [0]
    for para in story:
        starts.append(starts[-1] + len(para.text))
    end = sum(len(para.text) for para in body)
    return {first: plc([*places, end], [struct.pack("<H", automatic)] * len(places)), first + 1: plc([*starts, starts[-1] + 1], [])}


def _pages(runs: list[tuple[int, int, bytes]], para: bool) -> list[tuple[int, int, bytes]]:
    """Formatted disk pages for neighbouring runs."""
    pages, width = [], 13 if para else 1
    while runs:
        page, tail, offsets, count = bytearray(512), 510, [], 0
        for _, _, value in runs:
            if para:
                data = (bytes([(len(value) + 1) // 2]) + value) if len(value) % 2 else bytes([0, len(value) // 2]) + value
            else:
                data = bytes([len(value)]) + value
            data += b"\0" * (len(data) & 1)
            if (count + 2) * 4 + (count + 1) * width > tail - len(data):
                break
            count += 1
            if value or para:
                tail -= len(data)
                page[tail:tail + len(data)] = data
            offsets.append(tail // 2 if value or para else 0)
        struct.pack_into(f"<{count + 1}I", page, 0, *(run[0] for run in runs[:count]), runs[count - 1][1])
        for index, offset in enumerate(offsets):
            page[4 * (count + 1) + index * width] = offset
        page[511] = count
        pages.append((runs[0][0], runs[count - 1][1], bytes(page)))
        runs = runs[count:]
    return pages


def doc(body: list[P], *, styles: list[bytes] | None = None, footnotes: list[P] = (), headers: list[P] = (),
        endnotes: list[P] = (), boxes: list[P] = (), tables: dict[int, bytes] | None = None, data: bytes = b"",
        pieces: list[tuple[int, bool, bytes]] | None = None, prcs: list[bytes] = (), flags: int = 0x0200,
        version: int = 0x00C1, extra: dict[str, bytes] | None = None) -> bytes:
    """A Word document. `pieces` lists (characters, compressed, Prm) in reading order; they are stored in reverse, as a
    fast save leaves them."""
    parts = [list(part) for part in (body, footnotes, headers, [], endnotes, boxes, [])]
    lengths = [sum(len(para.text) for para in part) for part in parts]
    paras = [para for part in parts for para in part]
    if any(lengths[1:]):
        paras.append(P())
    text = "".join(para.text for para in paras)
    pieces = pieces or [(len(text), False, b"\0\0")]
    main = bytearray(1024)
    places, start = [], 0
    for size, compressed, prm in pieces:
        places.append((start, min(start + size, len(text)), compressed, prm))
        start += size
    stored = {}
    for first, last, compressed, _ in reversed(places):
        stored[first] = len(main)
        main += text[first:last].encode(*(("cp1252",) if compressed else ("utf-16-le", "surrogatepass")))
        main += b"\0" * (len(main) & 1)

    def locate(first: int, last: int, value: bytes) -> list[tuple[int, int, bytes]]:
        found = []
        for begin, stop, compressed, _ in places:
            low, high, width = max(first, begin), min(last, stop), 1 if compressed else 2
            if low < high:
                found.append((stored[begin] + (low - begin) * width, stored[begin] + (high - begin) * width, value))
        return found

    char_runs, para_runs, at = [], [], 0
    for para in paras:
        first = at
        for run, modifiers in para.runs:
            char_runs += locate(at, at + len(run), modifiers)
            at += len(run)
        para_runs += locate(first, at, struct.pack("<H", para.style) + para.props)
    blocks = dict(tables or {})
    for index, runs, para in ((12, char_runs, False), (13, para_runs, True)):
        main += b"\0" * (-len(main) % 512)
        found = _pages(sorted(runs), para)
        numbers = [len(main) // 512 + at for at in range(len(found))]
        main += b"".join(page for _, _, page in found)
        blocks[index] = plc([found[0][0], *(page[1] for page in found)], [struct.pack("<I", number) for number in numbers])
    descriptors = b"".join(struct.pack("<HI", 0, stored[first] * 2 | 1 << 30 if compressed else stored[first]) + prm
                           for first, _, compressed, prm in places)
    piece_table = struct.pack(f"<{len(places) + 1}I", 0, *(last for _, last, _, _ in places)) + descriptors
    blocks[33] = b"".join(b"\x01" + struct.pack("<H", len(prc)) + prc for prc in prcs) + b"\x02" + struct.pack(
        "<I", len(piece_table)) + piece_table
    sheet = styles if styles is not None else [style("Normal", sti=0)]
    blocks[1] = struct.pack("<H9H", 18, len(sheet), 10, 1, 0x5B, 15, 0, 0, 0, 0) + b"".join(sheet)
    table = bytearray(16)
    struct.pack_into("<6H", main, 0, 0xA5EC, version, 0, 0x412, 0, flags)
    struct.pack_into("<2H", main, 32, 14, 0)
    struct.pack_into("<H11i", main, 62, 22, len(main), 0, 0, *lengths[:3], 0, *lengths[3:])
    struct.pack_into("<H", main, 152, 93)
    for index, block in blocks.items():
        struct.pack_into("<2I", main, 154 + 8 * index, len(table), len(block))
        table += block + b"\0" * (len(block) & 1)
    streams = {"WordDocument": bytes(main), "1Table" if flags & 0x0200 else "0Table": bytes(table), **(extra or {})}
    return ole({**streams, "Data": data} if data else streams)


# -- PowerPoint ----------------------------------------------------------------------------------------------------------

def text_records(text: str, kind: int = 4, *, paras: list[tuple[int, int, bytes]] = (), chars: list[tuple[int, bytes]] = (),
                 wide: bool = True) -> list[bytes]:
    """A text with its paragraph runs (characters, level, exception) and character runs (characters, exception)."""
    found = [record(0x0F9F, struct.pack("<I", kind)),
             record(0x0FA0, text.encode("utf-16-le")) if wide else record(0x0FA8, text.encode("latin-1"))]
    if paras:
        chars = chars or [(len(text) + 1, struct.pack("<I", 0))]
        found.append(record(0x0FA1, b"".join(struct.pack("<IH", count, at) + value for count, at, value in paras)
                            + b"".join(struct.pack("<I", count) + value for count, value in chars)))
    return found


BULLET, NO_BULLET, INHERIT = struct.pack("<IH", 1, 1), struct.pack("<IH", 1, 0), struct.pack("<I", 0)


def box(number: int, texts: list[bytes], place: tuple[int, int, int, int] = (0, 0, 100, 100), *, holder: int = 0,
        client: list[bytes] = (), child: bool = False, values: dict | None = None, kind: int = 1, flags: int = 0xA00) -> bytes:
    """A shape at (top, left, right, bottom)."""
    top, left, right, bottom = place
    anchor = record(0xF00F, struct.pack("<4i", left, top, right, bottom)) if child else record(0xF010, struct.pack("<4h", *place))
    parts = [anchor]
    if holder or client:
        atom = [record(0x0BC3, struct.pack("<I4B", 0, holder, 0, 0, 0))] if holder else []
        parts.append(record(0xF011, [*atom, *client]))
    if texts:
        parts.append(record(0xF00D, texts))
    return shape(number, *parts, values=values, kind=kind, flags=flags)


def group(number: int, shapes: list[bytes], place: tuple[int, int, int, int], *, table: bool = False) -> bytes:
    head = record(0xF004, [record(0xF009, bytes(16), 0, 1), record(0xF00A, struct.pack("<2I", number, 0x201), 0, 2),
                           *([options({0x39F: 1})] if table else []), record(0xF010, struct.pack("<4h", *place))])
    return record(0xF003, [head, *shapes])


def drawing(shapes: list[bytes]) -> bytes:
    head = record(0xF004, [record(0xF009, bytes(16), 0, 1), record(0xF00A, struct.pack("<2I", 1, 5), 0, 2)])
    return record(0xF002, [record(0xF008, bytes(8), 1), record(0xF003, [head, *shapes])])


def slide(shapes: list[bytes], *, kind: int = 0x03EE, master: int = 0, notes: int = 0, hidden: bool = False,
          extra: list[bytes] = ()) -> bytes:
    atom = record(0x03EF, struct.pack("<I8s2I2H", 0, bytes(8), master, notes, 7, 0), 0, 2)
    show = [record(0x03F9, struct.pack("<iIBBH4B", 0, 0, 0, 0, 4, 0, 0, 0, 0))] if hidden else []
    return record(kind, [atom, *show, record(0x040C, [drawing(shapes)]), *extra])


def ppt(slides: list[bytes], *, outlines: dict[int, list[bytes]] | None = None, notes: list[bytes] = (),
        masters: list[bytes] = (), document: list[bytes] = (), token: int = 0xE391C05F, first_number: int = 1,
        edits: list[dict[int, bytes]] = (), extra: dict[str, bytes] | None = None, user: bool = True,
        previous: int | None = None, folder: str = "", tail: bytes = b"") -> bytes:
    """A presentation. Slide n has the identifier 256+n, notes page n 512+n, master n 1024+n. Every item of `edits` is a
    later save that replaces the objects with the given numbers (slide n is object 2+n)."""
    def listing(objects, first: int, name: int, instance: int) -> bytes:
        items = []
        for index in range(len(objects)):
            items.append(record(0x03F3, struct.pack("<5I", first + index, 0, 0, name + index, 0)))
            items += (outlines or {}).get(index, []) if instance == 0 else []
        return record(0x0FF0, items, instance)

    objects = [b"", *slides, *notes, *masters]
    atom = record(0x03E9, struct.pack("<6i2I2H4B", 5760, 4320, 4320, 5760, 1, 2, 0, 0, first_number, 0, 0, 0, 0, 0), 0, 1)
    after = 2 + len(slides)
    objects[0] = record(0x03E8, [atom, *document, listing(masters, after + len(notes), 1024, 1), listing(slides, 2, 256, 0),
                                 listing(notes, after, 512, 2)])
    data, last = b"", 0
    for number, changed in enumerate([dict(enumerate(objects, 1)), *edits]):
        entries = b""
        for key, value in changed.items():
            entries += struct.pack("<2I", key | 1 << 20, len(data))
            data += value
        directory, data = len(data), data + record(0x1772, entries)
        before, last = last if number or previous is None else previous, len(data)
        data += record(0x0FF5, struct.pack("<7I", 256, 0, before, directory, 1, 100, 1))
    current = struct.pack("<2HI", 0, 0x0FF6, 24) + struct.pack("<3IH2B2H", 20, token, last, 0, 0, 0, 0, 0)
    streams = {folder + "PowerPoint Document": data + tail}
    return ole({**({folder + "Current User": current} if user else {}), **streams, **(extra or {})})
