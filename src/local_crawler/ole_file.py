"""OLE compound files ([MS-CFB]): the container of .hwp, .doc, .ppt, .xls and of Office documents with a password.

Every number in such a file is a claim. A sector chain ends where it leaves the file or comes back to itself, and no
memory is asked for before the bytes are known to be there.
"""

from __future__ import annotations

import struct

from .document_base import DocumentParseError

MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
MAX_ENTRIES = 100_000
_END = 0xFFFFFFFA                # this number and the ones above mark a free, closing or special sector
_NONE = 0xFFFFFFFF
_STORAGE, _STREAM, _ROOT = 1, 2, 5
# The names at the top of the file that tell which program it belongs to; an earlier line wins.
_KINDS = (("encryptedpackage", "encrypted"), ("worddocument", "doc"), ("powerpoint document", "ppt"),
          ("pp97_dualstorage", "ppt"), ("pp40", "ppt95"), ("workbook", "xls"), ("book", "xls"),
          ("fileheader", "hwp"), ("__properties_version1.0", "msg"))


class OleFile:
    """The named streams of one file. `label` starts the messages of its errors, for example "doc"."""

    def __init__(self, content: bytes, label: str = "ole"):
        self.label, self._content = label, content
        if not content.startswith(MAGIC) or len(content) < 1536:
            raise self._damaged("the header is missing or cut off")
        shift, mini_shift = struct.unpack_from("<2H", content, 30)
        if shift not in {9, 12} or mini_shift != 6:
            raise self._damaged("the header names an impossible sector size")
        self._sector = 1 << shift
        fat_count, directory, _, self._cutoff, self._mini_start, mini_count, difat, difat_count = struct.unpack_from(
            "<8I", content, 44)
        sectors = len(content) // self._sector + 1
        # Writers keep some spare tables, but never more of them than the file has sectors.
        if max(fat_count, mini_count, difat_count) > sectors:
            raise self._damaged("the header declares more sectors than the file has")
        listed = list(struct.unpack_from("<109I", content, 76))
        for _ in range(difat_count):
            if difat >= _END:
                break
            *more, difat = self._numbers(self._read_sector(difat).ljust(self._sector, b"\xff"))
            listed += more
        fat = b"".join(self._read_sector(number).ljust(self._sector, b"\xff")
                       for number in listed[:fat_count] if number < _END)
        self._fat = self._numbers(fat)
        self._mini: tuple | None = None
        self._folders: dict[int, dict[str, int]] = {}
        data = self._chain(directory, self._fat, MAX_ENTRIES * 128)
        self._entries = [data[at:at + 128] for at in range(0, len(data) - 127, 128)]
        if not self._entries or self._entries[0][66] != _ROOT:
            raise self._damaged("the directory has no root")
        self.names = tuple(self._folder(0))
        self.kind = next((kind for name, kind in _KINDS if name in self.names), "ole")

    def exists(self, path: str) -> bool:
        return self._find(path) is not None

    def size(self, path: str) -> int:
        """The declared size of a stream; 0 when there is no such stream."""
        found = self._find(path)
        return self._place(found)[1] if found is not None else 0

    def read(self, path: str) -> bytes | None:
        """The bytes of a stream, fewer than `size` when the file is cut off; None when there is no such stream."""
        found = self._find(path)
        if found is None or self._entries[found][66] != _STREAM:
            return None
        start, size = self._place(found)
        if size > len(self._content):
            raise self._damaged("a stream is longer than the file")
        if size >= self._cutoff:
            return self._chain(start, self._fat, size)
        if self._mini is None:
            root, length = self._place(0)
            table = self._chain(self._mini_start, self._fat, len(self._content))
            self._mini = (self._numbers(table), self._chain(root, self._fat, min(length, len(self._content))))
        table, stream = self._mini
        return self._chain(start, table, size, stream)

    def _damaged(self, what: str) -> DocumentParseError:
        return DocumentParseError(f"{self.label}_invalid_container: {what}.", code="unsupported_format")

    @staticmethod
    def _numbers(data: bytes) -> tuple[int, ...]:
        return struct.unpack(f"<{len(data) // 4}I", data[:len(data) // 4 * 4])

    def _read_sector(self, number: int) -> bytes:
        start = (number + 1) * self._sector
        return self._content[start:start + self._sector]

    def _chain(self, number: int, table: tuple[int, ...], size: int, stream: bytes | None = None) -> bytes:
        """The first `size` bytes of a chain of sectors, or of small sectors inside `stream`."""
        unit = self._sector if stream is None else 64
        source, shift = (self._content, 1) if stream is None else (stream, 0)
        parts, seen, left = [], bytearray(len(table)), size
        while number < _END and left > 0:
            if number >= len(table):
                break                                  # the table is cut off, or a number is wrong
            if seen[number]:
                raise self._damaged("a sector chain comes back to itself")
            seen[number] = 1
            part = source[(number + shift) * unit:(number + shift) * unit + min(unit, left)]
            parts.append(part)
            left -= unit
            number = table[number]
        return b"".join(parts)

    def _place(self, index: int) -> tuple[int, int]:
        start, low, high = struct.unpack_from("<3I", self._entries[index], 116)
        # Old writers leave noise in the upper half; files with small sectors cannot be that large.
        return start, low if self._sector == 512 else low | high << 32

    def _folder(self, index: int) -> dict[str, int]:
        """The entries of one storage by lower-case name."""
        if index not in self._folders:
            found, waiting, seen = {}, [struct.unpack_from("<I", self._entries[index], 76)[0]], set()
            while waiting:
                number = waiting.pop()
                if number == _NONE or number >= len(self._entries) or number in seen:
                    continue
                seen.add(number)
                entry = self._entries[number]
                length, kind = struct.unpack_from("<HB", entry, 64)
                left, right = struct.unpack_from("<2I", entry, 68)
                waiting += (left, right)
                if kind in {_STORAGE, _STREAM}:
                    found.setdefault(entry[:max(0, min(length, 64) - 2)].decode("utf-16-le", "replace").lower(), number)
            self._folders[index] = found
        return self._folders[index]

    def _find(self, path: str) -> int | None:
        index = 0
        for name in path.lower().split("/"):
            if index and self._entries[index][66] != _STORAGE:
                return None
            found = self._folder(index).get(name)
            if found is None:
                return None
            index = found
        return index
