"""Opt-in local vectors stored separately from the archive."""

from __future__ import annotations

import hashlib
import math
import sqlite3
import struct
from contextlib import closing
from functools import lru_cache
from itertools import islice
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Lock

from .archive_maintenance import archive_connection, archive_lease, backup_archive


MODEL_ID = "intfloat/multilingual-e5-small"
MODEL_FILE = "onnx/model.onnx"
MODEL_FILES = (MODEL_FILE, "config.json", "tokenizer.json", "tokenizer_config.json", "special_tokens_map.json")
CHUNK_CHARS = 1000
_MODEL_LOCK = Lock()


class SemanticUnavailable(ValueError):
    """The optional local installation or sidecar is unavailable."""


def _file_sha256(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


class LocalEncoder:
    def __init__(self, model_dir: Path):
        if not all((model_dir / relative).is_file() for relative in MODEL_FILES):
            raise SemanticUnavailable("semantic_model_missing: install the model files locally")
        try:
            from fastembed import TextEmbedding
            from fastembed.common.model_description import ModelSource, PoolingType
        except ImportError:
            raise SemanticUnavailable("semantic_extra_missing: install local-crawler[semantic]") from None
        self.identity = MODEL_ID + ":" + ":".join(_file_sha256(model_dir / file) for file in MODEL_FILES)
        self.dimension = 384
        with _MODEL_LOCK:
            if not any(model["model"] == MODEL_ID for model in TextEmbedding.list_supported_models()):
                TextEmbedding.add_custom_model(
                    model=MODEL_ID, pooling=PoolingType.MEAN, normalization=True,
                    sources=ModelSource(hf=MODEL_ID), dim=self.dimension, model_file=MODEL_FILE,
                )
            try:
                self.model = TextEmbedding(MODEL_ID, specific_model_path=str(model_dir),
                                           local_files_only=True, providers=["CPUExecutionProvider"])
            except Exception as exc:
                raise SemanticUnavailable(f"semantic_model_unavailable: {type(exc).__name__}") from None

    def embed(self, texts, *, query=False):
        prefix = "query: " if query else "passage: "
        try:
            return list(self.model.embed([prefix + text for text in texts], batch_size=16))
        except Exception as exc:
            raise SemanticUnavailable(f"semantic_inference_failed: {type(exc).__name__}") from None


@lru_cache(maxsize=2)
def _encoder(directory: Path):
    return LocalEncoder(directory)


def vector_path(db_path: Path) -> Path:
    return db_path.resolve().with_name("archive-vectors.sqlite")


def _require_owner(index: sqlite3.Connection, db_path: Path) -> dict:
    meta = dict(index.execute("SELECT name, value FROM metadata"))
    if meta.get("archive") != str(db_path.resolve()):
        raise SemanticUnavailable("semantic_index_archive_mismatch")
    return meta


def _hashed_body(markdown: str) -> str:
    return hashlib.sha256(markdown.encode("utf-8")).hexdigest()


def _chunks(db):
    for url, markdown in db.execute("SELECT url, markdown FROM archive_pages ORDER BY url"):
        identity = _hashed_body(markdown)
        for offset in range(0, len(markdown), CHUNK_CHARS):
            text = markdown[offset:offset + CHUNK_CHARS]
            if text.strip():
                yield (url, offset, identity, text)


def _unit(vector, dimension: int) -> tuple[float, ...]:
    values = tuple(float(x) for x in vector)
    norm = math.hypot(*values)
    if len(values) != dimension or not math.isfinite(norm) or norm == 0:
        raise SemanticUnavailable("semantic_invalid_embedding")
    return tuple(x / norm for x in values)


def _write_index(index, source, db_path: Path, encoder) -> int:
    index.execute("CREATE TABLE metadata (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
    index.executemany("INSERT INTO metadata VALUES (?, ?)", (
        ("archive", str(db_path)), ("model", encoder.identity),
        ("dimension", str(encoder.dimension)),
    ))
    index.execute("CREATE TABLE vectors (url TEXT NOT NULL, offset INTEGER NOT NULL, body_sha256 TEXT NOT NULL, "
                  "vector BLOB NOT NULL, PRIMARY KEY (url, offset)) WITHOUT ROWID")
    packer = struct.Struct(f"<{encoder.dimension}f")
    chunks, count = iter(_chunks(source)), 0
    while batch := list(islice(chunks, 16)):
        vectors = list(encoder.embed([row[3] for row in batch]))
        if len(vectors) != len(batch):
            raise SemanticUnavailable("semantic_embedding_count_mismatch")
        index.executemany("INSERT INTO vectors VALUES (?, ?, ?, ?)", (
            (url, offset, sha, packer.pack(*_unit(vector, encoder.dimension)))
            for (url, offset, sha, _), vector in zip(batch, vectors)
        ))
        count += len(batch)
    index.commit()
    return count


def embed_archive(db_path: Path, model_dir: Path | None = None, *, apply: bool = False,
                  remove: bool = False, encoder=None) -> dict:
    db_path = db_path.resolve(strict=True)
    target = vector_path(db_path)
    if target == db_path or (target.exists() and target.samefile(db_path)):
        raise ValueError("The separate vector index must not be the archive database.")
    action = "remove" if remove else "build"
    if not apply:
        with closing(archive_connection(db_path)) as source:
            count = source.execute("SELECT count(*) FROM archive_pages").fetchone()[0]
        return {"status": "dry_run", "action": action, "rows": count, "index_present": target.is_file()}
    with archive_lease(db_path, exclusive=True):
        if not remove and encoder is None:
            if model_dir is None:
                raise SemanticUnavailable("semantic_model_missing: set CRAWLER_SEMANTIC_MODEL to the local model directory")
            encoder = _encoder(model_dir.resolve())
        backups = {}
        if target.exists():
            with closing(archive_connection(target)) as previous:
                _require_owner(previous, db_path)
            backups["vectors"] = str(backup_archive(target))
        elif remove:
            return {"status": "already_absent", "action": action}
        if remove:
            target.unlink()
            return {"status": "applied", "action": action, "backups": backups}
        backups["archive"] = str(backup_archive(db_path))
        with TemporaryDirectory(prefix=".archive-vectors-", dir=target.parent) as stage:
            pending = Path(stage) / target.name
            with closing(archive_connection(db_path)) as source, closing(sqlite3.connect(pending)) as index:
                source.execute("BEGIN")
                count = _write_index(index, source, db_path, encoder)
            pending.replace(target)
    return {"status": "applied", "action": action, "chunks": count, "index": str(target), "backups": backups}


def _rank_vectors(index, query: str, encoder) -> list[tuple[str, tuple]]:
    embeddings = list(encoder.embed([query], query=True))
    if len(embeddings) != 1:
        raise SemanticUnavailable("semantic_embedding_count_mismatch")
    unit = _unit(embeddings[0], encoder.dimension)
    unpacker = struct.Struct(f"<{encoder.dimension}f")
    best = {}
    for url, offset, digest, blob in index.execute("SELECT url, offset, body_sha256, vector FROM vectors"):
        score = math.fsum(x * y for x, y in zip(unit, unpacker.unpack(blob)))
        if url not in best or score > best[url][0]:
            best[url] = score, offset, digest
    return sorted(best.items(), key=lambda item: (-item[1][0], item[0]))


def _semantic_hits(archive, query: str, limit: int, model_dir: Path) -> list[dict]:
    target = vector_path(archive.path)
    if not target.is_file():
        raise SemanticUnavailable("semantic_index_missing")
    try:
        with closing(archive_connection(target)) as index:
            meta = _require_owner(index, archive.path)
            encoder = _encoder(model_dir.resolve())
            if meta.get("model") != encoder.identity or meta.get("dimension") != str(encoder.dimension):
                raise SemanticUnavailable("semantic_index_model_mismatch")
            ranked = _rank_vectors(index, query, encoder)
    except (sqlite3.Error, struct.error) as exc:
        raise SemanticUnavailable(f"semantic_index_unavailable: {type(exc).__name__}") from None
    hits = []
    for url, (_, offset, digest) in ranked:
        page = archive.get(url, ttl_seconds=10**12)
        if not page or _hashed_body(page["markdown"]) != digest:
            continue
        hit = {key: page.get(key) for key in ("url", "title", "published_at", "engine", "title_provenance", "quality")}
        hit.update(match="semantic", excerpt=page["markdown"][offset:offset + 300],
                   offset=offset, warnings=page.get("warnings", []))
        if page.get("stored_pages") is not None:
            hit["stored_pages"] = page["stored_pages"]
        hits.append(hit)
        if len(hits) >= limit:
            break
    return hits


def _fuse(keyword: list[dict], semantic: list[dict], limit: int) -> list[dict]:
    # Equal-rank ties preserve the earlier keyword order, then vector order.
    hits, scores = {}, {}
    for ranking in (keyword, semantic):
        for rank, hit in enumerate(ranking, 1):
            url = hit["url"]
            hits.setdefault(url, hit)
            scores[url] = scores.get(url, 0.0) + 1 / (60 + rank)
    return [hits[url] for url in sorted(scores, key=scores.__getitem__, reverse=True)[:limit]]


def hybrid_search(archive, query: str, limit: int, *, enabled: bool, model_dir: Path | None) -> dict:
    keyword = archive.search(query, limit)
    result = {"mode": "keyword", "results": keyword, "notes": []}
    if not enabled or model_dir is None:
        result["notes"].append("semantic_disabled" if not enabled else "semantic_model_missing")
        return result
    if not query.strip():
        return result
    try:
        semantic = _semantic_hits(archive, query, 50, model_dir)
    except (OSError, SemanticUnavailable) as exc:
        result["notes"].append(str(exc) if isinstance(exc, SemanticUnavailable) else "semantic_model_unavailable")
        return result
    if not semantic:
        result["notes"].append("semantic_index_empty_or_stale")
        return result
    return {"mode": "hybrid", "results": _fuse(archive.search(query, 50), semantic, limit), "notes": []}
