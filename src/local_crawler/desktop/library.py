"""Private, bounded synchronization journal and immutable local archive caches.

The caller holds the application's fixed OS mutex throughout store operations.
This module never generates archive keys or deletes versions, encrypted
objects, pending jobs, or recovery evidence.
"""
from __future__ import annotations

from datetime import UTC, datetime
import hashlib
import hmac
import logging
import os
from pathlib import Path, PurePosixPath
import re
import secrets
import time

from .. import archive_bundle as core
from .. import archive_sync_bundle as codec
from ..fs_paths import path_for_io
from .profile import _secure_root

_MAX_STATE = 1024 * 1024
_MAX_MANIFEST = 64 * 1024 * 1024
_MAX_REVISION = 2**53 - 1
_ID = re.compile(r"[0-9a-f]{32}")
_HASH = re.compile(r"[0-9a-f]{64}")
_WORK = re.compile(r"\.lrc-bundle-[a-z0-9_]{8}")
_COPY = re.compile(r"archive\.db(?:-wal|-shm|-journal)?")
_SCRATCH = re.compile(r"[0-9a-f]{32}\.(?:encrypted|zip)|\.original-copy-[a-z0-9_]{8}")
_OBJECT = re.compile(r"[0-9a-f]{32}\.lrc-(?:pack|snapshot)")
_LOG = logging.getLogger("local_crawler.desktop")
_ERROR = "보관함의 보호된 동기화 상태를 확인할 수 없습니다."


class LibraryError(ValueError):
    """Redacted malformed-state, unsafe-path, or persistence failure."""


def _fail():
    raise LibraryError(_ERROR)


def _exact(value, keys):
    if type(value) is not dict or set(value) != set(keys):
        _fail()


def _identifier(value):
    if type(value) is not str or not _ID.fullmatch(value):
        _fail()
    return value


def _hash(value):
    if type(value) is not str or not _HASH.fullmatch(value):
        _fail()
    return value


def _revision(value, *, minimum=0):
    if type(value) is not int or not minimum <= value <= _MAX_REVISION:
        _fail()
    return value


def _encoded(value, maximum):
    try:
        raw = core._json(value)
        if not 0 < len(raw) <= maximum:
            _fail()
        return raw
    except (ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
        _fail()


def _relative(value):
    if (type(value) is not str or not 0 < len(value) <= 4096 or "\\" in value
            or any(ord(c) < 32 for c in value)):
        _fail()
    parts = PurePosixPath(value).parts
    if (not parts or PurePosixPath(value).is_absolute() or ":" in value
            or any(part in {".", ".."} for part in parts)
            or PurePosixPath(value).as_posix() != value):
        _fail()
    return value


def _descriptor(value, kind):
    _exact(value, {"object_id", "kind", "path", "size", "sha256"})
    _identifier(value["object_id"])
    _hash(value["sha256"])
    _relative(value["path"])
    maximum = 256 * 1024**2 if kind == "pack" else 32 * 1024**3
    if (value["kind"] != kind or type(value["size"]) is not int
            or not 0 < value["size"] <= maximum):
        _fail()


def _pending(value):
    _exact(value, {"job_id", "expected_revision", "snapshot", "packs", "pack_ids"})
    _identifier(value["job_id"])
    _revision(value["expected_revision"])
    _descriptor(value["snapshot"], "snapshot")
    if (type(value["packs"]) is not list or len(value["packs"]) > 4096
            or type(value["pack_ids"]) is not list or len(value["pack_ids"]) > 4096):
        _fail()
    for item in value["packs"]:
        _descriptor(item, "pack")
    for object_id in value["pack_ids"]:
        _identifier(object_id)
    ids = [item["object_id"] for item in value["packs"]]
    paths = [item["path"] for item in [value["snapshot"], *value["packs"]]]
    if (len(ids) != len(set(ids)) or len(paths) != len(set(paths))
            or len(value["pack_ids"]) != len(set(value["pack_ids"]))
            or not set(ids) <= set(value["pack_ids"])
            or value["snapshot"]["object_id"] in value["pack_ids"]):
        _fail()


class LibraryStore:
    """Use only the explicit private root and fixed, validated cache names."""

    def __init__(self, root: Path, configured_db: Path, project_fp: str):
        try:
            _hash(project_fp)
            self.root, self.configured_db = Path(root), Path(configured_db)
            self.project_fp = project_fp
            if (not self.root.is_absolute() or not self.configured_db.is_absolute()
                    or self.root == Path(self.root.anchor)):
                _fail()
            core._safe_path(self.root, exists=False, directory=True, local=True)
            path_for_io(self.root).mkdir(mode=0o700, exist_ok=True)
            core._safe_path(self.root, directory=True, local=True)
            _secure_root(path_for_io(self.root))
            # Do not create or open any configured archive path.
            self._check_configured()
            for name in ("jobs", "versions", "objects", "manifests", "scratch"):
                path = self.root / name
                core._safe_path(path, exists=False, directory=True, local=True)
                path_for_io(path).mkdir(mode=0o700, exist_ok=True)
                core._safe_path(path, directory=True, local=True)
                _secure_root(path_for_io(path))
        except (OSError, ValueError, TypeError):
            _fail()

    def _check_configured(self):
        # Profile lexical checks permit absent parents; core checks every existing
        # ancestor with long-path I/O and rejects network/reparse paths.
        from .profile import _safe_path
        _safe_path(self.configured_db)
        nearest = self.configured_db
        while not path_for_io(nearest).exists():
            if nearest == nearest.parent:
                _fail()
            nearest = nearest.parent
        core._safe_path(nearest, directory=path_for_io(nearest).is_dir(), local=True)
        if nearest == self.configured_db and path_for_io(nearest).is_dir():
            _fail()

    def _path(self, *parts):
        path = self.root.joinpath(*parts)
        core._safe_path(path, exists=False, local=True)
        if path_for_io(path).exists():
            core._safe_path(path, directory=path_for_io(path).is_dir(), local=True)
        return path

    def _read(self, path, maximum):
        with core._open_file(path) as stream:
            if os.fstat(stream.fileno()).st_size > maximum:
                _fail()
            raw = stream.read(maximum + 1)
        if not 0 < len(raw) <= maximum:
            _fail()
        return raw

    def _read_json(self, path, maximum):
        try:
            return core._load_json(self._read(path, maximum))
        except (OSError, ValueError, TypeError, UnicodeError, RecursionError, OverflowError):
            _fail()

    def _sync_directory(self, directory):
        if os.name != "nt":
            descriptor = os.open(directory, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
            try:
                os.fsync(descriptor)
            finally:
                os.close(descriptor)

    def _write(self, path, raw, *, replace):
        temporary = None
        try:
            core._safe_path(path, exists=False, local=True)
            temporary = self._path(".pending-" + secrets.token_hex(16))
            with path_for_io(temporary).open("xb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            core._safe_path(path, exists=False, local=True)
            if replace:
                # On Windows even a reader can deny replacement of sync.json.
                deadline = time.monotonic() + 2
                while True:
                    try:
                        os.replace(path_for_io(temporary), path_for_io(path))
                        break
                    except OSError as exc:
                        left = deadline - time.monotonic()
                        if getattr(exc, "winerror", None) not in (5, 32, 33) or left <= 0:
                            raise
                        time.sleep(min(.05, left))
            elif os.name == "nt":
                os.rename(path_for_io(temporary), path_for_io(path))
            else:
                os.link(temporary, path)
                temporary.unlink()
            self._sync_directory(path.parent)
        except (OSError, ValueError):
            _fail()
        finally:
            if temporary is not None:
                try:
                    path_for_io(temporary).unlink(missing_ok=True)
                except OSError:
                    pass

    def _state(self, value):
        _exact(value, {"version", "project_fp", "active", "key_id", "base_revision", "base_object",
                       "phase", "pending", "conflict"})
        if (type(value["version"]) is not int or value["version"] != 1
                or value["project_fp"] != self.project_fp):
            _fail()
        if value["active"] != "configured":
            _identifier(value["active"])
        _revision(value["base_revision"])
        if value["key_id"] is not None:
            _hash(value["key_id"])
        if value["base_revision"] == 0:
            if value["base_object"] is not None or value["active"] != "configured":
                _fail()
        else:
            _identifier(value["base_object"])
            _hash(value["key_id"])
        if (type(value["phase"]) is not str
                or value["phase"] not in {"clean", "running", "publishing", "pending", "conflict"}):
            _fail()
        if value["pending"] is not None:
            _pending(value["pending"])
            _hash(value["key_id"])
            if value["pending"]["expected_revision"] != value["base_revision"]:
                _fail()
        if (value["phase"] in {"publishing", "pending"}) != (value["pending"] is not None):
            _fail()
        conflict = value["conflict"]
        if conflict is not None:
            _exact(conflict, {"remote_revision", "remote_object", "version"})
            _revision(conflict["remote_revision"], minimum=1)
            _identifier(conflict["remote_object"])
            if conflict["version"] is not None:
                _identifier(conflict["version"])
        if (value["phase"] == "conflict") != (conflict is not None):
            _fail()
        return value

    def load(self) -> dict:
        try:
            path = self._path("sync.json")
            if not path_for_io(path).exists():
                return {"version": 1, "project_fp": self.project_fp, "active": "configured",
                        "key_id": None, "base_revision": 0, "base_object": None,
                        "phase": "clean", "pending": None, "conflict": None}
            return self._state(self._read_json(path, _MAX_STATE))
        except (OSError, ValueError, TypeError):
            _fail()

    def has_versions(self):
        """Only needed at startup when there is no journal to identify the active version."""
        budget = core._Budget(None, None, 5, 0)
        versions = self._path("versions")
        with os.scandir(path_for_io(versions)) as folders:
            for index, folder in enumerate(folders):
                budget.check()
                if index >= core._MAX_FILES or folder.is_symlink():
                    _fail()
                if folder.is_dir(follow_symlinks=False):
                    path = core._safe_path(versions / folder.name, directory=True, local=True)
                    try:
                        path_for_io(path / "archive.db").lstat()
                        return True
                    except FileNotFoundError:
                        pass
        return False

    def save(self, state) -> None:
        try:
            raw = _encoded(self._state(state), _MAX_STATE)
            self.load()  # Corrupt recovery state must never be silently replaced.
            self._write(self._path("sync.json"), raw, replace=True)
        except (OSError, ValueError, TypeError):
            _fail()

    def version_path(self, version_id: str) -> Path:
        try:
            _identifier(version_id)
            return self._path("versions", version_id)
        except (OSError, ValueError, TypeError):
            _fail()

    def active_db(self, state) -> Path:
        try:
            self._state(state)
            if state["active"] == "configured":
                self._check_configured()
                return self.configured_db
            version = self.version_path(state["active"])
            core._safe_path(version, directory=True, local=True)
            return core._safe_path(version / "archive.db", local=True)
        except (OSError, ValueError, TypeError):
            _fail()

    def _new(self, *, version):
        try:
            for _ in range(16):
                identifier = secrets.token_hex(16)
                path = self._path("versions" if version else "jobs", identifier)
                if path_for_io(path).exists():
                    continue
                if not version:
                    path_for_io(path).mkdir(mode=0o700)
                    self._sync_directory(path.parent)
                    return identifier, path
                # Reserve without creating restore_library's destination directory.
                reservation = self._path("versions", "." + identifier + ".reserved")
                try:
                    with path_for_io(reservation).open("xb") as stream:
                        stream.flush()
                        os.fsync(stream.fileno())
                except FileExistsError:
                    continue
                self._sync_directory(path.parent)
                return identifier, path
            _fail()
        except (OSError, ValueError, TypeError):
            _fail()

    def new_job(self) -> tuple[str, Path]:
        return self._new(version=False)

    def new_version(self) -> tuple[str, Path]:
        return self._new(version=True)

    def object_path(self, object_id: str) -> Path:
        try:
            path = self._path("objects", _identifier(object_id) + ".object")
            core._safe_path(path, exists=path_for_io(path).exists(), local=True)
            return path
        except (OSError, ValueError, TypeError):
            _fail()

    def record_time(self, head):
        """Keep the confirmed time in the existing manifest timestamp, outside the checksummed data."""
        try:
            when = datetime.fromisoformat(head["updated_at"])
            if when.utcoffset() is None:
                return None
            timestamp = when.timestamp()
        except (OSError, ValueError, OverflowError, TypeError, KeyError):
            return None
        try:
            path = self.root / "manifests" / (_identifier(head["head_object"]) + ".json")
            file = path_for_io(core._safe_path(path, local=True))
            os.utime(file, (file.stat().st_atime, timestamp))
        except (OSError, ValueError, OverflowError):
            pass
        return when.isoformat()

    def saved_at(self, state):
        if state["base_object"]:
            try:
                path = self._path("manifests", _identifier(state["base_object"]) + ".json")
                return datetime.fromtimestamp(path_for_io(path).stat().st_mtime, UTC).isoformat()
            except (OSError, ValueError, OverflowError):
                pass
        return None

    def cleanup(self, area, *, cancel=None):
        """Sweep disposable codec outputs under the app mutex, never arbitrary trees."""
        budget = core._Budget(cancel, None, 30, 0)
        remaining = core._MAX_FILES

        def sweep(parent, kind):
            nonlocal remaining
            core._safe_path(parent, directory=True, local=True)
            if kind not in {"scratch", "jobs"} and path_for_io(parent).resolve() in protected:
                return
            with os.scandir(path_for_io(parent)) as entries:
                empty = True
                for entry in entries:
                    budget.check()
                    remaining -= 1
                    if remaining < 0:
                        raise core.BundleCancelled("Cleanup limit reached.")
                    name = entry.name
                    path = parent / name
                    try:
                        if kind == "jobs" and _ID.fullmatch(name) and name != keep:
                            sweep(path, "job")
                        elif kind in {"scratch", "job"} and _WORK.fullmatch(name):
                            sweep(path, "work" if kind == "scratch" else "stage")
                        elif kind == "work" and name == "archive":
                            sweep(path, "restore")
                        elif kind == "restore" and name == "originals":
                            sweep(path, "originals")
                        elif kind == "originals" and re.fullmatch(r"[a-f0-9]{2}", name):
                            sweep(path, "shard")
                        elif ((kind == "job" and _OBJECT.fullmatch(name))
                              or (kind == "stage" and name == "object")
                              or (kind == "work" and _SCRATCH.fullmatch(name))
                              or (kind in {"work", "restore"} and _COPY.fullmatch(name))
                              or (kind == "shard" and core._valid_name(f"originals/{parent.name}/{name}"))):
                            core._safe_path(path, local=True)
                            path_for_io(path).unlink()
                        else:
                            empty = False
                    except core.BundleCancelled:
                        raise
                    except (OSError, ValueError) as exc:
                        empty = False
                        _LOG.warning("archive_cleanup_failed type=%s", type(exc).__name__)
            if empty and kind not in {"jobs", "scratch"}:
                core._safe_path(parent, directory=True, local=True)
                path_for_io(parent).rmdir()

        if area not in {"scratch", "jobs"}:
            raise ValueError("Unknown archive cache.")
        try:
            # Read the durable pointer even if the caller has an older in-memory view.
            state = self.load()
            # resolve() also expands Windows short names. Keep the whole enclosing job or work tree.
            self._check_configured()
            protected = {parent for db in (self.configured_db, self.active_db(state))
                         for parent in path_for_io(db).resolve().parents}
            pending = state["pending"]
            keep = pending["job_id"] if pending else None
            sweep(self.root / area, area)
        except (OSError, ValueError) as exc:
            _LOG.warning("archive_cleanup_failed type=%s", type(exc).__name__)

    def _manifest(self, manifest):
        if type(manifest) is not dict:
            _fail()
        _hash(manifest.get("key_id"))
        codec._manifest(manifest, manifest["key_id"], kind="snapshot")
        return manifest

    def save_manifest(self, object_id: str, manifest: dict) -> None:
        try:
            path = self._path("manifests", _identifier(object_id) + ".json")
            raw_manifest = _encoded(self._manifest(manifest), _MAX_MANIFEST)
            envelope = {"version": 1, "sha256": hashlib.sha256(raw_manifest).hexdigest(), "manifest": manifest}
            raw = _encoded(envelope, _MAX_MANIFEST + 256)
            if path_for_io(path).exists():
                if self.load_manifest(object_id) != manifest:
                    _fail()
                return
            self._write(path, raw, replace=False)
        except (OSError, ValueError, TypeError):
            _fail()

    def load_manifest(self, object_id: str) -> dict:
        try:
            path = self._path("manifests", _identifier(object_id) + ".json")
            value = self._read_json(path, _MAX_MANIFEST + 256)
            _exact(value, {"version", "sha256", "manifest"})
            if type(value["version"]) is not int or value["version"] != 1:
                _fail()
            raw = _encoded(self._manifest(value["manifest"]), _MAX_MANIFEST)
            if not hmac.compare_digest(_hash(value["sha256"]), hashlib.sha256(raw).hexdigest()):
                _fail()
            return value["manifest"]
        except (OSError, ValueError, TypeError):
            _fail()

    def make_pending(self, publication, job_id, expected_revision, *, cancel=None, timeout=7200) -> dict:
        try:
            budget = core._Budget(cancel, None, timeout, 0)
            budget.check()
            _exact(publication, {"changed", "manifest", "snapshot", "packs", "pack_ids"})
            if publication["changed"] is not True or type(publication["packs"]) is not list:
                _fail()
            job = self._path("jobs", _identifier(job_id))
            core._safe_path(job, directory=True, local=True)
            manifest = self._manifest(publication["manifest"])
            converted = []
            for descriptor in [publication["snapshot"], *publication["packs"]]:
                budget.check()
                _exact(descriptor, {"object_id", "kind", "path", "size", "sha256"})
                path = Path(descriptor["path"])
                if not path.is_absolute():
                    _fail()
                core._safe_path(path, local=True)
                relative = path.relative_to(job).as_posix()
                converted.append({**descriptor, "path": relative})
            pending = {"job_id": job_id, "expected_revision": expected_revision,
                       "snapshot": converted[0], "packs": converted[1:], "pack_ids": publication["pack_ids"]}
            _pending(pending)
            _encoded(pending, _MAX_STATE)
            required_packs = {item["pack_id"] for item in manifest["files"].values()}
            if required_packs != set(pending["pack_ids"]):
                _fail()
            self._publication_paths(pending, budget)  # Verify before accepting durable references.
            budget.check()
            self.save_manifest(pending["snapshot"]["object_id"], manifest)
            return pending
        except (OSError, ValueError, TypeError):
            _fail()

    def _publication_paths(self, pending, budget):
        budget.check()
        job = self._path("jobs", pending["job_id"])
        core._safe_path(job, directory=True, local=True)
        converted = []
        for descriptor in [pending["snapshot"], *pending["packs"]]:
            budget.check()
            path = job.joinpath(*PurePosixPath(descriptor["path"]).parts)
            digest, size = hashlib.sha256(), 0
            budget.check()
            with core._open_file(path) as stream:
                while True:
                    budget.check()
                    chunk = stream.read(1024 * 1024)
                    budget.check()
                    if not chunk:
                        break
                    size += len(chunk)
                    if size > descriptor["size"]:
                        _fail()
                    digest.update(chunk)
                    budget.check()
            if size != descriptor["size"] or not hmac.compare_digest(digest.hexdigest(), descriptor["sha256"]):
                _fail()
            converted.append({**descriptor, "path": path})
        budget.check()
        return converted

    def load_pending(self, state, *, cancel=None, timeout=7200) -> dict:
        try:
            budget = core._Budget(cancel, None, timeout, 0)
            budget.check()
            self._state(state)
            pending = state["pending"]
            if pending is None:
                _fail()
            converted = self._publication_paths(pending, budget)
            budget.check()
            manifest = self.load_manifest(pending["snapshot"]["object_id"])
            budget.check()
            if (manifest["key_id"] != state["key_id"]
                    or {item["pack_id"] for item in manifest["files"].values()} != set(pending["pack_ids"])):
                _fail()
            return {"changed": True, "manifest": manifest, "snapshot": converted[0],
                    "packs": converted[1:], "pack_ids": list(pending["pack_ids"])}
        except (OSError, ValueError, TypeError):
            _fail()
