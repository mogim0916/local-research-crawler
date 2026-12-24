"""Shared in-memory ZIP validation for document packages."""
from __future__ import annotations

from pathlib import PurePosixPath
import re
from zipfile import ZipFile

from .errors import CrawlerError


class UnsafeZipError(CrawlerError):
    pass


def validate_zip(archive: ZipFile, *, max_entries: int = 10_000, max_entry_bytes: int = 32 * 1024 * 1024,
                 max_expanded_bytes: int = 256 * 1024 * 1024, max_ratio: int | None = 200,
                 reject_nested: bool = True) -> set[str]:
    infos = archive.infolist()
    if len(infos) > max_entries:
        raise UnsafeZipError("Package contains too many ZIP entries.", code="parser_limit")
    names, folded, expanded = set(), set(), 0
    for info in infos:
        name = info.orig_filename
        if (not name or "\x00" in name or "\\" in name or PurePosixPath(name).is_absolute()
                or ".." in PurePosixPath(name).parts or re.match(r"^[A-Za-z]:", name)):
            raise UnsafeZipError("Package contains an invalid package path.", code="unsupported")
        normalized = str(PurePosixPath(name)).casefold()
        if normalized in folded:
            raise UnsafeZipError("Package contains duplicate ZIP entries.", code="unsupported")
        folded.add(normalized)
        names.add(name)
        if info.flag_bits & 1:
            raise UnsafeZipError("Encrypted package is unsupported.", code="encrypted_document")
        expanded += info.file_size
        if info.file_size > max_entry_bytes or expanded > max_expanded_bytes:
            raise UnsafeZipError("Package expanded ZIP content exceeds the size limit.", code="too_large")
        if max_ratio is not None and info.file_size / max(info.compress_size, 1) > max_ratio:
            raise UnsafeZipError("Package ZIP compression ratio exceeds the limit.", code="parser_limit")
        if reject_nested and name.lower().endswith((".zip", ".epub", ".docx", ".jar")):
            raise UnsafeZipError("Nested ZIP packages are unsupported.", code="unsupported")
    return names
