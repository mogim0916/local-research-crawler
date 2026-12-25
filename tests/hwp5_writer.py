"""A small writer of HWP 5.0 files for the tests: OLE container, record streams, paragraphs and controls."""
from __future__ import annotations

import struct
import zlib

END, FREE, FATSECT, NONE = 0xFFFFFFFE, 0xFFFFFFFF, 0xFFFFFFFD, 0xFFFFFFFF


def compound(streams: dict[str, bytes]) -> bytes:
    """A version 3 compound file with a mini stream; `streams` maps "Storage/Name" to content."""
    entries = [{"name": "Root Entry", "type": 5, "child": NONE, "right": NONE, "start": END, "size": 0}]
    children: dict[int, list[int]] = {0: []}
    storages = {"": 0}
    payload = {}
    for path, data in streams.items():
        parent = ""
        *folders, name = path.split("/")
        for folder in folders:
            here = f"{parent}/{folder}"
            if here not in storages:
                storages[here] = len(entries)
                children[storages[parent]].append(len(entries))
                children[len(entries)] = []
                entries.append({"name": folder, "type": 1, "child": NONE, "right": NONE, "start": 0, "size": 0})
            parent = here
        children[storages[parent]].append(len(entries))
        payload[len(entries)] = data
        entries.append({"name": name, "type": 2, "child": NONE, "right": NONE, "start": END, "size": len(data)})
    for parent, items in children.items():
        items.sort(key=lambda i: (len(entries[i]["name"]), entries[i]["name"].upper()))
        if items:
            entries[parent]["child"] = items[0]
            for left, right in zip(items, items[1:]):
                entries[left]["right"] = right

    sectors: list[bytes] = []
    fat: list[int] = []

    def store(data: bytes) -> int:
        if not data:
            return END
        first = len(sectors)
        count = (len(data) + 511) // 512
        for index in range(count):
            sectors.append(data[512 * index:512 * index + 512].ljust(512, b"\0"))
            fat.append(first + index + 1 if index < count - 1 else END)
        return first

    mini, minifat = bytearray(), []
    for index, data in payload.items():
        if len(data) >= 4096:
            entries[index]["start"] = store(data)
        elif data:
            first, count = len(minifat), (len(data) + 63) // 64
            entries[index]["start"] = first
            minifat.extend(first + i + 1 if i < count - 1 else END for i in range(count))
            mini += data.ljust(64 * count, b"\0")
    entries[0]["start"], entries[0]["size"] = store(bytes(mini)), len(mini)
    table = struct.pack(f"<{len(minifat)}I", *minifat)
    table += struct.pack("<I", FREE) * (-len(minifat) % 128)
    first_minifat = store(table) if minifat else END
    directory = b""
    for entry in entries:
        name = entry["name"].encode("utf-16-le")
        directory += (name.ljust(64, b"\0") + struct.pack("<HBBIII", len(name) + 2, entry["type"], 1, NONE,
                                                          entry["right"], entry["child"])
                      + b"\0" * 36 + struct.pack("<IQ", entry["start"], entry["size"]))
    first_directory = store(directory)
    fat_sectors = 1
    while fat_sectors * 128 < len(sectors) + fat_sectors:
        fat_sectors += 1
    assert fat_sectors <= 109
    positions = list(range(len(sectors), len(sectors) + fat_sectors))
    fat.extend([FATSECT] * fat_sectors)
    fat.extend([FREE] * (fat_sectors * 128 - len(fat)))
    for index in range(fat_sectors):
        sectors.append(struct.pack("<128I", *fat[128 * index:128 * index + 128]))
    header = (b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\0" * 16 + struct.pack("<HHHHH", 0x3E, 3, 0xFFFE, 9, 6)
              + b"\0" * 6 + struct.pack("<IIIIIIIII", 0, fat_sectors, first_directory, 0, 4096, first_minifat,
                                        (len(table) // 512) if minifat else 0, END, 0)
              + struct.pack("<109I", *positions, *[FREE] * (109 - fat_sectors)))
    return header + b"".join(sectors)


class R:
    """One record with its children."""

    def __init__(self, tag: int, data: bytes = b"", children: list | None = None):
        self.tag, self.data, self.children = tag, data, list(children or [])


def records(items: list[R], level: int = 0) -> bytes:
    out = bytearray()
    for item in items:
        size = len(item.data)
        out += struct.pack("<I", item.tag | level << 10 | min(size, 0xFFF) << 20)
        if size >= 0xFFF:
            out += struct.pack("<I", size)
        out += item.data
        out += records(item.children, level + 1)
    return bytes(out)


def wide(text: str) -> bytes:
    return struct.pack("<H", len(text.encode("utf-16-le")) // 2) + text.encode("utf-16-le")


class Ctrl:
    """A control of a paragraph: its character in the text and its record."""

    def __init__(self, identity: str, data: bytes = b"", children: list | None = None, *, code: int = 11):
        self.identity, self.code = identity, code
        number = int.from_bytes(identity.encode("latin-1"), "big")
        self.number = number
        self.record = R(71, struct.pack("<I", number) + data, children)


class FieldEnd:
    pass


def para(*parts, shape: int = 0, style: int = 0) -> R:
    text, controls = bytearray(), []
    for part in parts:
        if isinstance(part, str):
            for char in part:
                code = {"\n": 10, "\t": 9, "\u00a0": 30, "\u3000": 31}.get(char)
                if code == 9:
                    text += struct.pack("<H", 9) + b"\0" * 12 + struct.pack("<H", 9)
                elif code:
                    text += struct.pack("<H", code)
                else:
                    text += char.encode("utf-16-le")
        elif isinstance(part, FieldEnd):
            text += struct.pack("<H", 4) + b"\0" * 12 + struct.pack("<H", 4)
        elif isinstance(part, int):
            text += struct.pack("<H", part)
        else:
            text += struct.pack("<HI", part.code, part.number) + b"\0" * 8 + struct.pack("<H", part.code)
            controls.append(part.record)
    text += struct.pack("<H", 13)
    header = struct.pack("<IIHBBHHHI", len(text) // 2, 0, shape, style, 0, 1, 0, 0, 0)
    return R(66, header, [R(67, bytes(text)), *controls])


def listing(paragraphs: list[R], extra: bytes = b"") -> list[R]:
    """A list header with its paragraphs, which follow it as siblings."""
    return [R(72, struct.pack("<II", len(paragraphs), 0) + extra), *paragraphs]


def cell(row: int, column: int, *paragraphs: R, rowspan: int = 1, colspan: int = 1) -> list[R]:
    attributes = struct.pack("<HHHHII4HH", column, row, colspan, rowspan, 1000, 1000, 0, 0, 0, 0, 1)
    return listing(list(paragraphs) or [para()], attributes)


def table(cells: list[list[R]], *, rows: int = 1, columns: int = 1, repeat_header: bool = False,
          caption: list[R] | None = None, caption_below: bool = True) -> Ctrl:
    record = R(77, struct.pack("<IHHH4H", 4 if repeat_header else 0, rows, columns, 0, 0, 0, 0, 0)
               + b"\0\0" * rows + struct.pack("<HH", 1, 0))
    children = []
    if caption:
        children += listing(caption, struct.pack("<IIHI", 3 if caption_below else 2, 0, 0, 0))
    children.append(record)
    for item in cells:
        children += item
    return Ctrl("tbl ", b"\0" * 40, children)


def grid(*rows: list[str], **kwargs) -> Ctrl:
    return table([cell(r, c, para(value)) for r, row in enumerate(rows) for c, value in enumerate(row)],
                 rows=len(rows), columns=max(map(len, rows)), **kwargs)


def textbox(*paragraphs: R) -> Ctrl:
    component = R(76, b"\0" * 40, [*listing(list(paragraphs)), R(79, b"\0" * 9)])
    return Ctrl("gso ", b"\0" * 40, [component])


def shape_object(tag: int, data: bytes = b"\0" * 40, caption: list[R] | None = None) -> Ctrl:
    children = listing(caption, struct.pack("<IIHI", 3, 0, 0, 0)) if caption else []
    return Ctrl("gso ", b"\0" * 40, [*children, R(76, b"\0" * 40, [R(tag, data)])])


def note(identity: str, *paragraphs: R) -> Ctrl:
    return Ctrl(identity, b"\0" * 8, listing(list(paragraphs)), code=17)


def auto_number(kind: int, number: int, shape: int = 0, prefix: str = "\0", suffix: str = "\0") -> Ctrl:
    data = struct.pack("<IHH", kind | shape << 4, number, 0)
    data += (prefix.encode("utf-16-le") + suffix.encode("utf-16-le"))
    return Ctrl("atno", data, code=18)


def field(identity: str, command: str = "") -> Ctrl:
    return Ctrl(identity, struct.pack("<IB", 0, 0) + wide(command) + b"\0" * 8, code=3)


def equation(script: str) -> Ctrl:
    return Ctrl("eqed", b"\0" * 40, [R(88, struct.pack("<I", 0) + wide(script) + b"\0" * 12)])


def section_definition(outline: int = 0) -> Ctrl:
    return Ctrl("secd", struct.pack("<IHHHIH", 0, 0, 0, 0, 0, outline) + b"\0" * 10, code=2)


# DocInfo ---------------------------------------------------------------------------------------------------

def numbering(formats: list[str], shapes: list[int], starts: list[int] | None = None) -> R:
    data = b""
    for level in range(7):
        shape = shapes[level] if level < len(shapes) else 0
        data += struct.pack("<IhhI", shape << 5, 0, 0, 0) + wide(formats[level] if level < len(formats) else "")
    data += struct.pack("<H7I", 1, *(starts or [1] * 7))
    return R(23, data)


def bullet(char: str) -> R:
    return R(24, struct.pack("<IhhI", 0, 0, 0, 0) + char.encode("utf-16-le") + b"\0" * 11)


def para_shape(head: int = 0, level: int = 0, identity: int = 0) -> R:
    return R(25, struct.pack("<I6iHH", head << 23 | level << 25, 0, 0, 0, 0, 0, 0, 0, identity) + b"\0" * 22)


def style(name: str) -> R:
    return R(26, wide(name) + wide("") + b"\0" * 10)


def deflate(data: bytes) -> bytes:
    packer = zlib.compressobj(9, zlib.DEFLATED, -15)
    return packer.compress(data) + packer.flush()


def file_header(flags: int = 1, version: int = 0x05000300) -> bytes:
    return (b"HWP Document File".ljust(32, b"\0") + struct.pack("<II", version, flags)).ljust(256, b"\0")


def summary(title: str = "", author: str = "", created: int = 0, saved: int = 0) -> bytes:
    values = []
    for identity, text in ((2, title), (4, author)):
        if text:
            raw = (text + "\0").encode("utf-16-le")
            values.append((identity, struct.pack("<II", 31, len(text) + 1) + raw + b"\0" * (-len(raw) % 4)))
    for identity, ticks in ((12, created), (13, saved)):
        if ticks:
            values.append((identity, struct.pack("<IQ", 64, ticks)))
    offset, table_bytes, body = 8 + 8 * len(values), b"", b""
    for identity, value in values:
        table_bytes += struct.pack("<II", identity, offset + len(body))
        body += value
    section = struct.pack("<II", offset + len(body), len(values)) + table_bytes + body
    return struct.pack("<HHI16sI", 0xFFFE, 0, 0, b"\0" * 16, 1) + b"\0" * 16 + struct.pack("<I", 48) + section


def hwp(*sections: list[R], docinfo: list[R] | None = None, flags: int = 1, extra: dict | None = None,
        declared_sections: int | None = None, raw_sections: list[bytes] | None = None) -> bytes:
    """A whole document. A section is a list of top-level paragraphs."""
    pack = deflate if flags & 1 else bytes
    bodies = raw_sections if raw_sections is not None else [pack(records(section)) for section in sections]
    count = len(bodies) if declared_sections is None else declared_sections
    info = [R(16, struct.pack("<H", count) + b"\0" * 24), *(docinfo or [para_shape()])]
    streams = {"FileHeader": file_header(flags), "DocInfo": pack(records(info))}
    for index, body in enumerate(bodies):
        streams[f"BodyText/Section{index}"] = body
    streams.update(extra or {})
    return compound(streams)
