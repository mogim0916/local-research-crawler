"""Immutable content-addressed original documents; no automatic removal policy."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import re
import tempfile
import time

_EXTENSIONS = {"pdf", "docx", "epub"}
_HEADERS = {"content-type", "content-length", "etag", "last-modified", "content-disposition"}


class OriginalStore:
    def __init__(self, db_path: Path, *, enabled: bool = True):
        self.root = Path(db_path).expanduser().resolve().parent / "originals"
        self.enabled = enabled

    def _path(self, sha: str, ext: str) -> Path:
        if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha) or not isinstance(ext, str) or ext not in _EXTENSIONS:
            raise ValueError("Invalid original document reference.")
        return self.root / sha[:2] / f"{sha}.{ext}"

    @staticmethod
    def _publish(path: Path, content: bytes):
        if path.is_symlink() or path.parent.is_symlink() or path.parent.parent.is_symlink():
            raise OSError("Original store symlink paths are unsupported.")
        path.parent.mkdir(parents=True, exist_ok=True)
        descriptor, temporary = tempfile.mkstemp(prefix=".original-", dir=path.parent)
        try:
            with os.fdopen(descriptor, "wb") as handle:
                handle.write(content)
                handle.flush()
                os.fsync(handle.fileno())
            if hashlib.sha256(Path(temporary).read_bytes()).digest() != hashlib.sha256(content).digest():
                raise OSError("Original write verification failed.")
            # Hard-link publication is atomic and exclusive even between processes.
            # Replacing an existing digest would violate the immutable-store contract.
            try:
                os.link(temporary, path)
            except FileExistsError:
                if path.read_bytes() != content:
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
        self._publish(path, content)
        metadata = {"url": url, "final_url": final_url or url, "mime": mime,
                    "fetched_at": time.time() if fetched_at is None else fetched_at,
                    "sha256": sha, "size": len(content),
                    "headers": {str(k).lower(): str(v) for k, v in (headers or {}).items()
                                if str(k).lower() in _HEADERS}}
        # A new acquisition may have different provenance but the bytes stay immutable.
        encoded = json.dumps(metadata, ensure_ascii=False, allow_nan=False, sort_keys=True).encode("utf-8")
        sidecar = path.with_suffix(path.suffix + ".json")
        if not sidecar.exists():
            try:
                self._publish(sidecar, encoded)
            except OSError:
                if not sidecar.exists():
                    raise
        capture = path.with_name(path.name + ".capture-" + hashlib.sha256(encoded).hexdigest() + ".json")
        self._publish(capture, encoded)
        return reference

    def read(self, original: dict) -> bytes | None:
        if not isinstance(original, dict) or original.get("stored") is not True:
            return None
        path = self._path(original.get("sha256"), original.get("ext"))
        # Never follow payload-supplied paths, suffixes, or filesystem symlinks.
        if self.root.is_symlink() or path.parent.is_symlink() or path.is_symlink():
            return None
        try:
            content = path.read_bytes()
        except FileNotFoundError:
            return None
        if type(original.get("size")) is not int or len(content) != original["size"]:
            return None
        if hashlib.sha256(content).hexdigest() != original["sha256"]:
            return None
        return content

    def stats(self) -> dict:
        files = [path for path in self.root.glob("*/*") if path.is_file() and path.suffix[1:] in _EXTENSIONS]
        return {"count": len(files), "size_bytes": sum(path.stat().st_size for path in files),
                "automatic_deletion": False}
