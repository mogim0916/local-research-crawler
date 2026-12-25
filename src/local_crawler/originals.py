"""Immutable content-addressed original documents; no automatic removal policy."""
from __future__ import annotations

import hashlib
import errno
import json
import os
from pathlib import Path
import re
import tempfile
import time

from ._capture_io import current_write
from .document_formats import KNOWN
from .fs_paths import path_for_io

# ``bin`` retains opaque web/API response bytes. It grants no parser or browser
# rendering support; the observed MIME stays in provenance, never the filename.
EXTENSIONS = frozenset({"bin", *KNOWN})
_HEADERS = {"content-type", "content-length", "etag", "last-modified", "content-disposition"}


def _is_link(path: Path) -> bool:
    path = path_for_io(path)
    if path.is_symlink():
        return True
    try:
        return bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400)
    except FileNotFoundError:
        return False


def _read_existing_content(path: Path) -> bytes:
    """Bound only Windows comparison-read contention after exclusive publish."""
    deadline = time.monotonic() + 0.25
    for attempt in range(5):
        if _is_link(path) or _is_link(path.parent) or _is_link(path.parent.parent):
            raise OSError("Original store symlink paths are unsupported.")
        try:
            return path.read_bytes()
        except PermissionError as error:
            if os.name != "nt" or error.errno != errno.EACCES or attempt == 4:
                raise
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                raise
            time.sleep(min(0.01 * 2 ** attempt, remaining))
            if time.monotonic() >= deadline:
                raise


class OriginalStore:
    def __init__(self, db_path: Path, *, enabled: bool = True):
        self.root = Path(db_path).expanduser().resolve().parent / "originals"
        self.enabled = enabled

    def _path(self, sha: str, ext: str) -> Path:
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha) or not isinstance(ext, str) or ext not in EXTENSIONS:
            raise ValueError("Invalid original document reference.")
        return self.root / sha[:2] / f"{sha}.{ext}"

    @staticmethod
    def _publish(path: Path, content: bytes):
        if _is_link(path) or _is_link(path.parent) or _is_link(path.parent.parent):
            raise OSError("Original store symlink paths are unsupported.")
        io_path = path_for_io(path)
        io_path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".original-", dir=io_path.parent)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            if hashlib.sha256(Path(temporary).read_bytes()).digest() != hashlib.sha256(content).digest():
                raise OSError("Original write verification failed.")
            if write := current_write.get():
                write.publish()
            # Both operations publish exclusively. Windows rename avoids leaving
            # a second hard-link name behind if the process exits during publish.
            try:
                if os.name == "nt":
                    os.rename(temporary, io_path)
                else:
                    os.link(temporary, io_path)
            except FileExistsError:
                if _read_existing_content(io_path) != content:
                    raise OSError("Existing original differs from its content digest.")
        finally:
            Path(temporary).unlink(missing_ok=True)

    def save(self, content: bytes, suffix: str, *, url: str, final_url: str | None = None,
             mime: str | None = None, fetched_at: float | None = None, headers: dict | None = None) -> dict:
        ext = suffix.lower().lstrip(".")
        sha = hashlib.sha256(content).hexdigest()
        path = self._path(sha, ext)
        reference = {"sha256": sha, "size": len(content), "stored": self.enabled, "ext": ext}
        if not self.enabled:
            return reference
        if write := current_write.get():
            write.remaining()
        self._publish(path, content)
        metadata = {"url": url, "final_url": final_url or url, "mime": mime,
                    "fetched_at": time.time() if fetched_at is None else fetched_at,
                    "sha256": sha, "size": len(content),
                    "headers": {str(k).lower(): str(v) for k, v in (headers or {}).items()
                                if str(k).lower() in _HEADERS}}
        # A new acquisition may have different provenance but the bytes stay immutable.
        encoded = json.dumps(metadata, ensure_ascii=False, allow_nan=False, sort_keys=True).encode("utf-8")
        sidecar = path.with_suffix(path.suffix + ".json")
        if not path_for_io(sidecar).exists():
            try:
                self._publish(sidecar, encoded)
            except OSError:
                if not path_for_io(sidecar).exists():
                    raise
        capture = path.with_name(path.name + ".capture-" + hashlib.sha256(encoded).hexdigest() + ".json")
        self._publish(capture, encoded)
        return reference

    def read(self, original: dict) -> bytes | None:
        if not isinstance(original, dict) or original.get("stored") is not True:
            return None
        path = self._path(original.get("sha256"), original.get("ext"))
        # Never follow payload-supplied paths, suffixes, or filesystem symlinks.
        if _is_link(self.root) or _is_link(path.parent) or _is_link(path):
            return None
        try:
            content = path_for_io(path).read_bytes()
        except FileNotFoundError:
            return None
        if type(original.get("size")) is not int or len(content) != original["size"]:
            return None
        if hashlib.sha256(content).hexdigest() != original["sha256"]:
            return None
        return content

    def stats(self) -> dict:
        files = [path for path in path_for_io(self.root).glob("*/*") if path.is_file() and path.suffix[1:] in EXTENSIONS]
        return {"count": len(files), "size_bytes": sum(path.stat().st_size for path in files),
                "automatic_deletion": False}
