"""Immutable encrypted database snapshots and reusable original-document packs.

Only synthetic/local codec work belongs here; transport and active-version
selection are the caller's responsibility. Authentication precedes ZIP parsing.
"""
from __future__ import annotations

from collections.abc import Mapping
from contextlib import contextmanager
import hashlib
import os
import re
import secrets
import shutil
import sqlite3
import stat
import struct
import zipfile
import zlib

from . import archive_bundle as core
from .archive_key import archive_key_id

BundleError = core.BundleError
BundleCancelled = core.BundleCancelled
_SNAPSHOT = "local-crawler-library-snapshot"
_PACK = "local-crawler-library-pack"
_MAX_PACK = 256 * core._CHUNK
_MAX_TOTAL = core._MAX_TOTAL
_MAX_FILES = core._MAX_FILES
_MAX_MANIFEST = core._MAX_MANIFEST
_ID = re.compile(r"[0-9a-f]{32}")


def _fail():
    raise BundleError(core._FAILURE)


def _identifier(value):
    return isinstance(value, str) and bool(_ID.fullmatch(value))


def _details(value, *, packed=False):
    keys = {"size", "sha256", "pack_id"} if packed else {"size", "sha256"}
    if (not isinstance(value, dict) or set(value) != keys
            or type(value["size"]) is not int or not 0 <= value["size"] <= _MAX_TOTAL
            or not isinstance(value["sha256"], str) or not core._HEX.fullmatch(value["sha256"])
            or (packed and not _identifier(value["pack_id"]))):
        _fail()
    return {"size": value["size"], "sha256": value["sha256"]}


def _original(name, details):
    if not isinstance(name, str):
        _fail()
    match = core._ORIGINAL.fullmatch(name)
    if not match or match[1] != match[2][:2]:
        _fail()
    expected = match[4] or (match[2] if not name.endswith(".json") else None)
    if expected and details["sha256"] != expected:
        _fail()


def _report(value):
    if not isinstance(value, dict) or set(value) - {"archive_pdf_visual"} not in (
            {"archive_pages", "archive_fts"},
            {"archive_pages", "archive_fts", "news_items", "news_state", "news_checks", "sqlite_sequence"}):
        _fail()
    for details in value.values():
        if (not isinstance(details, dict) or set(details) != {"count", "sha256"}
                or type(details["count"]) is not int or details["count"] < 0
                or not isinstance(details["sha256"], str)
                or not core._HEX.fullmatch(details["sha256"])):
            _fail()


def _originals_report(value, files):
    keys = {"existing_referenced", "missing_referenced", "invalid_reference_count",
            "size_mismatched_references", "unreferenced_documents"}
    if (not isinstance(value, dict) or set(value) not in (keys, keys | {"unpublished_temporaries"})
            or type(value["invalid_reference_count"]) is not int
            or value["invalid_reference_count"] < 0):
        _fail()
    core._reported_temporaries(value)
    for field in ("existing_referenced", "unreferenced_documents"):
        values = value[field]
        if (not isinstance(values, list) or any(not isinstance(name, str) for name in values)
                or values != sorted(set(values)) or any(name not in files for name in values)):
            _fail()
    for field in ("missing_referenced", "size_mismatched_references"):
        values = value[field]
        if not isinstance(values, list):
            _fail()
        order = []
        for item in values:
            if (not isinstance(item, dict) or set(item) != {"name", "size"}
                    or type(item["size"]) is not int or item["size"] < 0):
                _fail()
            name = item["name"]
            if not isinstance(name, str) or not core._valid_name(name) or not name.startswith("originals/"):
                _fail()
            order.append((name, item["size"]))
        if order != sorted(set(order)):
            _fail()


def _manifest(value, kid, *, kind, pack_id=None):
    if not isinstance(value, dict):
        _fail()
    expected = ({"format", "version", "key_id", "database", "database_file", "originals", "files"}
                if kind == "snapshot" else {"format", "version", "key_id", "pack_id", "entries"})
    if (set(value) != expected or value["format"] != (_SNAPSHOT if kind == "snapshot" else _PACK)
            or type(value["version"]) is not int or value["version"] != 1
            or value["key_id"] != kid):
        _fail()
    if kind == "pack" and (not _identifier(value["pack_id"])
                           or (pack_id is not None and value["pack_id"] != pack_id)):
        _fail()
    entries = value["files" if kind == "snapshot" else "entries"]
    if not isinstance(entries, dict) or len(entries) > _MAX_FILES - 2:
        _fail()
    total = 0
    for name, details in entries.items():
        base = _details(details, packed=kind == "snapshot")
        _original(name, base)
        total += base["size"]
    if kind == "snapshot":
        total += _details(value["database_file"])["size"]
        _report(value["database"])
        _originals_report(value["originals"], entries)
        pack_count = len({item["pack_id"] for item in entries.values()})
        if pack_count > 4096 or len(entries) + 2 + pack_count > _MAX_FILES:
            _fail()
    elif not entries or total > _MAX_PACK:
        _fail()
    if total > _MAX_TOTAL or len(core._json(value)) > _MAX_MANIFEST:
        _fail()
    return value


def _member_chunks(archive, name, expected, budget):
    """Check actual DEFLATE output, including dishonest declared ZIP sizes.

    ZipExtFile truncates output to the central directory's file_size. Reading
    until its EOF alone cannot prove the DEFLATE stream really ended there.
    ZipFile.open still performs its local-header/name/overlap checks first.
    """
    info = archive.getinfo(name)
    with archive.open(name):
        pass
    handle = archive.fp
    handle.seek(info.header_offset)
    header = handle.read(30)
    if len(header) != 30 or header[:4] != b"PK\x03\x04":
        _fail()
    name_length, extra_length = struct.unpack("<2H", header[26:30])
    handle.seek(name_length + extra_length, os.SEEK_CUR)
    remaining, size, crc = info.compress_size, 0, 0
    decompressor = zlib.decompressobj(-15) if info.compress_type == zipfile.ZIP_DEFLATED else None
    while remaining:
        budget.check()
        data = handle.read(min(core._CHUNK, remaining))
        if not data:
            _fail()
        remaining -= len(data)
        while data:
            if decompressor:
                chunk = decompressor.decompress(data, min(core._CHUNK, expected - size + 1))
                data = decompressor.unconsumed_tail
                if decompressor.unused_data or (decompressor.eof and (data or remaining)):
                    _fail()
            else:
                chunk, data = data, b""
            size += len(chunk)
            if size > expected or size > _MAX_TOTAL:
                _fail()
            crc = zlib.crc32(chunk, crc)
            yield chunk
            budget.check()
    if (size != expected or crc != info.CRC
            or (decompressor and not decompressor.eof)):
        _fail()


def _extract(archive, name, details, target, budget):
    digest, size = hashlib.sha256(), 0
    core._fs(target.parent).mkdir(parents=True, exist_ok=True)
    with core._fs(target).open("xb") as outgoing:
        for chunk in _member_chunks(archive, name, details["size"], budget):
            budget.check(target.parent, phase="stage")
            size += len(chunk)
            if size > details["size"] or size > _MAX_TOTAL:
                _fail()
            digest.update(chunk)
            outgoing.write(chunk)
        outgoing.flush()
        os.fsync(outgoing.fileno())
    if {"size": size, "sha256": digest.hexdigest()} != details:
        _fail()


@contextmanager
def _authenticated(path, secret, work, budget, kind, kid, pack_id=None):
    plaintext = work / (secrets.token_hex(16) + ".zip")
    try:
        source = core._safe_path(path)
        source_size = core._fs(source).stat().st_size
        if source_size > _MAX_TOTAL or (kind == "pack" and source_size > _MAX_PACK):
            _fail()
        core._decrypt(source, plaintext, secret, budget)
        core._central_directory(plaintext)
        with zipfile.ZipFile(core._fs(plaintext)) as archive:
            infos = archive.infolist()
            total, names = 0, []
            compression = zipfile.ZIP_DEFLATED if kind == "snapshot" else zipfile.ZIP_STORED
            for info in infos:
                budget.check()
                mode = info.external_attr >> 16
                if (info.is_dir() or info.flag_bits & 1 or info.compress_type != compression
                        or stat.S_IFMT(mode) not in (0, stat.S_IFREG)
                        or info.file_size < 0 or info.compress_size < 0
                        or (kind == "pack" and info.file_size != info.compress_size)):
                    _fail()
                total += info.file_size
                names.append(info.filename)
            if (total > _MAX_TOTAL or not names or names[0] != "manifest.json"
                    or len(names) != len(set(names)) or len(names) > _MAX_FILES
                    or infos[0].file_size > _MAX_MANIFEST):
                _fail()
            # Declared size is bounded before decompression; read one extra byte
            # as well so dishonest compressed streams cannot bypass the bound.
            raw = b"".join(_member_chunks(archive, "manifest.json", infos[0].file_size, budget))
            if len(raw) != infos[0].file_size or len(raw) > _MAX_MANIFEST:
                _fail()
            manifest = _manifest(core._load_json(raw), kid, kind=kind, pack_id=pack_id)
            entries = ({"archive.db": manifest["database_file"]} if kind == "snapshot"
                       else manifest["entries"])
            if names != ["manifest.json", *sorted(entries)]:
                _fail()
            for info in infos[1:]:
                if info.file_size != entries[info.filename]["size"]:
                    _fail()
            budget.check(work, sum(item["size"] for item in entries.values()))
            yield archive, manifest, entries
    except (zipfile.BadZipFile, RuntimeError, EOFError, NotImplementedError, zlib.error,
            ValueError, TypeError, KeyError, RecursionError) as error:
        if isinstance(error, BundleError):
            raise
        raise BundleError(core._FAILURE) from None
    finally:
        core._fs(plaintext).unlink(missing_ok=True)


def _validate_database(path, manifest, budget):
    database, references, invalid = core._database_report(path, budget)
    if (database != manifest["database"] or core._original_report(
            manifest["files"], references, invalid,
            temporaries=core._reported_temporaries(manifest["originals"])) != manifest["originals"]):
        _fail()


def _write_object(work, output, kind, object_id, entries, paths, manifest, secret, budget):
    encrypted = work / (object_id + ".encrypted")
    core._write_zip(encrypted, entries, paths, manifest, secret, budget,
                    compression=zipfile.ZIP_DEFLATED if kind == "snapshot" else zipfile.ZIP_STORED,
                    compresslevel=6 if kind == "snapshot" else None)
    details = core._hash_file(encrypted, budget)
    if details["size"] > _MAX_TOTAL:
        raise BundleError("Encrypted archive object exceeds the 32 GiB limit.")
    if kind == "pack" and details["size"] > _MAX_PACK:
        raise BundleError("Original pack exceeds the 256 MiB limit.")
    target = output / (object_id + ".lrc-" + kind)
    budget.check(output, details["size"], "publish")
    # Copy across volumes into a new file; exclusive publication is performed
    # only after this encrypted copy is complete.
    staging = core._private_directory(output)
    try:
        temporary = staging / "object"
        with core._open_file(encrypted) as incoming, core._fs(temporary).open("xb") as outgoing:
            while chunk := incoming.read(core._CHUNK):
                budget.check(output)
                outgoing.write(chunk)
            outgoing.flush()
            os.fsync(outgoing.fileno())
        core._publish(temporary, target)
    finally:
        shutil.rmtree(core._fs(staging))
    return {"object_id": object_id, "kind": kind, "path": target, **details}


class EmptyArchive(BundleError):
    """A previously populated library would be replaced by an empty one."""


def has_content(database, files):
    return bool(database["archive_pages"]["count"] or
                any(item["size"] for name, item in files.items() if not name.endswith(".json")))


def build_library(db_path, output_dir, secret, *, scratch_root, previous=None,
                  cancel=None, progress=None, timeout=900, min_free_bytes=256 * core._CHUNK):
    """Build changed objects, reusing old pack IDs and retaining missing files."""
    budget = core._Budget(cancel, progress, timeout, min_free_bytes)
    kid = archive_key_id(secret)
    source = core._safe_path(db_path, local=True)
    output = core._safe_path(output_dir, directory=True, local=True)
    scratch = core._safe_path(scratch_root, directory=True, local=True)
    if previous is not None:
        previous = _manifest(previous, kid, kind="snapshot")
    # The DB transaction and the filesystem inventory have different lifetimes.
    # Retry a new gap or an unlink during packing, sharing one time and disk budget.
    for attempt in range(3):
        budget.check(scratch, core._fs(source).stat().st_size, "inspect")
        try:
            result = _build(source, output, scratch, budget, secret, kid, previous, retry=attempt < 2)
            if result is not None:
                return result
        except FileNotFoundError:
            if attempt == 2:
                raise
    raise BundleError("Original inventory did not settle.")


def _build(source, output, scratch, budget, secret, kid, previous, *, retry):
    work = core._private_directory(scratch)
    published = []
    references = ()
    try:
        db = work / "archive.db"
        core._snapshot(source, db, budget)
        database, references, invalid = core._database_report(db, budget)
        source_copies, temporaries = {}, []
        current = core._inventory(source.parent / "originals", budget, work=work,
                                  source_copies=source_copies, temporaries=temporaries)
        files = {name: dict(details) for name, details in (previous["files"].items() if previous else ())}
        if (previous and has_content(previous["database"], files) and not has_content(database, current)):
            raise EmptyArchive
        known_missing = {item["name"] for item in previous["originals"]["missing_referenced"]} if previous else set()
        for name, _ in references:
            if name not in current and name not in files:
                budget.check()
                if retry and name not in known_missing:
                    return None
                try:
                    core._fs(source.parent / name).lstat()
                except FileNotFoundError:
                    continue
                raise BundleError("A referenced original was missed during enumeration.")
        new = {}
        for name, details in sorted(current.items()):
            if name in files:
                if _details(files[name], packed=True) != details:
                    raise BundleError("Immutable original name has different bytes.")
            else:
                new[name] = details
        groups, group, size = [], {}, 0
        # Per-entry reserve bounds ZIP headers and manifest records; the fixed
        # reserve covers encryption and the outer manifest/ZIP metadata.
        for name, details in new.items():
            cost = details["size"] + 1024
            if cost > _MAX_PACK - 4096:
                raise BundleError("An original cannot fit in a 256 MiB pack.")
            if group and size + cost > _MAX_PACK - 4096:
                groups.append(group)
                group, size = {}, 0
            group[name] = details
            size += cost
        if group:
            groups.append(group)
        packs = []
        for group in groups:
            pid = secrets.token_hex(16)
            for name, details in group.items():
                files[name] = {**details, "pack_id": pid}
            packs.append((pid, group))
        files = dict(sorted(files.items()))
        manifest = {"format": _SNAPSHOT, "version": 1, "key_id": kid,
                    "database": database, "database_file": core._hash_file(db, budget),
                    "originals": core._original_report(files, references, invalid,
                                                        temporaries=temporaries or None), "files": files}
        _manifest(manifest, kid, kind="snapshot")
        pack_ids = sorted({details["pack_id"] for details in files.values()})
        # Source-only artifact diagnostics do not change the replicated archive.
        # Keep returning the verified old manifest when no data changed.
        material_originals = {key: value for key, value in manifest["originals"].items()
                              if key != "unpublished_temporaries"}
        previous_originals = {key: value for key, value in previous["originals"].items()
                              if key != "unpublished_temporaries"} if previous else None
        if (previous and all(manifest[field] == previous[field] for field in ("database", "files"))
                and material_originals == previous_originals):
            return {"changed": False, "manifest": previous, "snapshot": None,
                    "packs": [], "pack_ids": pack_ids}
        generated = manifest["database_file"]["size"] + sum(item["size"] for item in new.values())
        core._preflight(budget, [(scratch, generated + _MAX_MANIFEST),
                                 (output, generated + _MAX_MANIFEST)])
        objects = []
        for pid, entries in packs:
            pack_manifest = {"format": _PACK, "version": 1, "key_id": kid,
                             "pack_id": pid, "entries": entries}
            _manifest(pack_manifest, kid, kind="pack")
            obj = _write_object(work, output, "pack", pid, entries,
                                {name: source_copies.get(name, source.parent / name) for name in entries},
                                pack_manifest, secret, budget)
            published.append(obj["path"])
            objects.append(obj)
        obj = _write_object(work, output, "snapshot", secrets.token_hex(16),
                            {"archive.db": manifest["database_file"]}, {"archive.db": db},
                            manifest, secret, budget)
        published.append(obj["path"])
        return {"changed": True, "manifest": manifest, "snapshot": obj,
                "packs": objects, "pack_ids": pack_ids}
    except sqlite3.Error as exc:
        budget.check()
        if getattr(exc, "sqlite_errorcode", None) == sqlite3.SQLITE_FULL:
            raise core.BundleDiskFull("Insufficient free disk space for database copy.") from None
        raise BundleError("Archive database validation or snapshot failed.") from None
    except BaseException as exc:
        # Only objects created by this failed call can be removed here.
        for path in published:
            core._fs(path).unlink(missing_ok=True)
        if retry and type(exc) is BundleError:
            for name, _ in references:
                budget.check()
                if not core._fs(source.parent / name).exists():
                    return None
        raise
    finally:
        shutil.rmtree(core._fs(work))


def inspect_library(snapshot_path, secret, *, scratch_root, cancel=None, progress=None,
                    timeout=900, min_free_bytes=256 * core._CHUNK):
    """Authenticate and validate the manifest and exact database snapshot."""
    budget = core._Budget(cancel, progress, timeout, min_free_bytes)
    kid = archive_key_id(secret)
    scratch = core._safe_path(scratch_root, directory=True, local=True)
    budget.check(scratch, phase="inspect")
    work = core._private_directory(scratch)
    try:
        with _authenticated(snapshot_path, secret, work, budget, "snapshot", kid) as (archive, manifest, entries):
            _extract(archive, "archive.db", entries["archive.db"], work / "archive.db", budget)
        _validate_database(work / "archive.db", manifest, budget)
        return manifest
    except sqlite3.Error:
        budget.check()
        raise BundleError(core._FAILURE) from None
    finally:
        shutil.rmtree(core._fs(work))


def _cached(name, details, roots, target, budget):
    for root in roots:
        source = root / name
        if not os.path.lexists(core._fs(source)):
            continue
        core._safe_path(source.parent, directory=True, local=True)
        info = core._fs(source).lstat()
        if (stat.S_ISREG(info.st_mode) and not getattr(info, "st_file_attributes", 0) & 0x400
                and info.st_nlink != 1):
            # A cache is optional. Never read/prove a multiply linked cache
            # entry: fetch this file from its authenticated pack instead.
            continue
        if core._hash_file(source, budget) != details:
            continue
        core._fs(target.parent).mkdir(parents=True, exist_ok=True)
        digest, size = hashlib.sha256(), 0
        with core._open_file(source) as incoming, core._fs(target).open("xb") as outgoing:
            while chunk := incoming.read(core._CHUNK):
                budget.check(target.parent, phase="stage")
                size += len(chunk)
                if size > details["size"]:
                    _fail()
                digest.update(chunk)
                outgoing.write(chunk)
            outgoing.flush()
            os.fsync(outgoing.fileno())
        if {"size": size, "sha256": digest.hexdigest()} != details:
            _fail()
        return True
    return False


def restore_library(snapshot_path, secret, destination, packs, *, scratch_root,
                    cached_roots=(), cancel=None, progress=None, timeout=900,
                    min_free_bytes=256 * core._CHUNK):
    """Publish a new folder only after every referenced byte has been verified."""
    budget = core._Budget(cancel, progress, timeout, min_free_bytes)
    kid = archive_key_id(secret)
    target = core._target(destination)
    core._safe_path(target.parent, directory=True, local=True)
    scratch = core._safe_path(scratch_root, directory=True, local=True)
    if (core._fs(scratch).stat().st_dev != core._fs(target.parent).stat().st_dev
            or target == scratch or target in scratch.parents):
        raise BundleError("Scratch must share the destination volume and remain outside it.")
    if not isinstance(packs, Mapping) or any(not _identifier(pid) for pid in packs):
        _fail()
    roots = [core._safe_path(root, directory=True, local=True) for root in cached_roots]
    budget.check(scratch, phase="inspect")
    work = core._private_directory(scratch)
    try:
        stage = work / "archive"
        core._fs(stage).mkdir(mode=0o700)
        with _authenticated(snapshot_path, secret, work, budget, "snapshot", kid) as (archive, manifest, entries):
            budget.check(scratch, manifest["database_file"]["size"]
                         + sum(item["size"] for item in manifest["files"].values()))
            _extract(archive, "archive.db", entries["archive.db"], stage / "archive.db", budget)
        _validate_database(stage / "archive.db", manifest, budget)
        expected_ids = {item["pack_id"] for item in manifest["files"].values()}
        if set(packs) - expected_ids:
            _fail()
        remaining = {}
        for name, value in manifest["files"].items():
            details = _details(value, packed=True)
            if not _cached(name, details, roots, stage / name, budget):
                remaining.setdefault(value["pack_id"], set()).add(name)
        for pid, needed in sorted(remaining.items()):
            if pid not in packs:
                raise BundleError("A required original pack is missing.")
            with _authenticated(packs[pid], secret, work, budget, "pack", kid, pid) as (archive, pack, entries):
                # A reused pack may also contain originals absent in a different
                # head. Every entry remains bounded and is authenticated, while
                # all referenced entries must match this snapshot exactly.
                expected = {name: _details(value, packed=True)
                            for name, value in manifest["files"].items() if value["pack_id"] == pid}
                if entries != expected:
                    _fail()
                if not needed <= entries.keys():
                    _fail()
                for name in sorted(needed):
                    _extract(archive, name, entries[name], stage / name, budget)
        budget.check(scratch, phase="publish")
        core._publish(stage, target)
        return {"destination": str(target), "manifest": manifest}
    except sqlite3.Error:
        budget.check()
        raise BundleError(core._FAILURE) from None
    finally:
        shutil.rmtree(core._fs(work))
