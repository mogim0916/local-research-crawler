"""Build a result from checked leaves. Paths are relative until an entry's final position is known."""

from __future__ import annotations

import json
import math
import time
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field, replace
from typing import Any

from .answer_schema import Field, pointer, read_schema
from .value_check import Grounding, Hit


@dataclass(frozen=True)
class Evidence:
    path: str
    kind: str
    text: str
    start: int | None
    end: int | None
    where: str


@dataclass(frozen=True)
class Missing:
    path: str
    reason: str
    said: Any = None


@dataclass(frozen=True)
class Extraction:
    data: Any
    evidence: tuple[Evidence, ...]
    missing: tuple[Missing, ...]
    warnings: tuple[str, ...]
    usage: dict


def evidence(hit: Hit, path: str = "") -> Evidence:
    line = hit.line
    if line.start is None:
        return Evidence(path, hit.kind, line.text[:300], None, None, line.where)
    offset = line.text.find(str(hit.value))
    center = offset if offset >= 0 else hit.offset
    begin = max(0, min(len(line.text) - 300, center - 80))
    sample = line.text[begin:begin + 300]
    start = line.start + begin
    return Evidence(path, hit.kind, sample, start, start + len(sample), line.where)


def total_usage(parts=()) -> dict:
    result = dict(model="", requests=0, input_tokens=0, cached_tokens=0, output_tokens=0, estimated_usd=0.0)
    for usage in parts:
        for name in result:
            if name == "model":
                result[name] = result[name] or usage.get(name, "")
            else:
                result[name] += usage.get(name, 0)
    return result


@dataclass
class Node:
    data: Any
    evidence: list[Evidence] = field(default_factory=list)
    missing: list[Missing] = field(default_factory=list)
    order: tuple = (2,)

    def add(self, name: str, child: Node):
        if isinstance(self.data, list):
            self.data.append(child.data)
        else:
            self.data[name] = child.data
        self.order = min(self.order, child.order)
        prefix = "/" + pointer(name)
        self.evidence.extend(replace(e, path=prefix + e.path) for e in child.evidence)
        self.missing.extend(replace(m, path=prefix + m.path) for m in child.missing)

    def children(self):
        """Index paths once, even for large lists."""
        items = self.data.items() if isinstance(self.data, dict) else enumerate(self.data)
        result = {pointer(str(k)): Node(v) for k, v in items}
        for note in (*self.evidence, *self.missing):
            head = note.path[1:].partition("/")[0]
            if head in result:
                child = result[head]
                notes = child.evidence if isinstance(note, Evidence) else child.missing
                notes.append(replace(note, path=note.path[len(head) + 1:]))
        return result


def _said(value):
    if isinstance(value, float) and not math.isfinite(value) or isinstance(value, int) and value.bit_length() > 1024:
        value = None
    if isinstance(value, str):
        value = value[:48000]
    elif value is not None and not isinstance(value, (int, float)):
        # Malformed model output must not make the whole result impossible to serialize.
        try:
            size = 0
            for piece in json.JSONEncoder(allow_nan=False, ensure_ascii=False).iterencode(value):
                size += len(piece)
                if size > 48000:
                    value = None
                    break
        except (TypeError, ValueError, RecursionError):
            value = None
    return value


def _missing(reason: str, value=None) -> Node:
    return Node(None, missing=[Missing("", reason, _said(value))])


def _list(parts: list[Node], rejected: list[Missing]) -> Node:
    node = Node([], missing=rejected)
    seen = set()
    for item in sorted(parts, key=lambda p: p.order):
        fingerprint = json.dumps(item.data, ensure_ascii=False, sort_keys=True)
        if fingerprint not in seen:
            node.add(str(len(seen)), item)
            seen.add(fingerprint)
    return node


def _leaf(raw):
    if isinstance(raw, dict):
        return raw.get("v"), raw.get("at")
    return None, None


class Checker:
    def __init__(self, ground: Grounding, deadline: float, warnings: list[str]):
        self.ground, self.deadline, self.warnings = ground, deadline, warnings
        self.left = 10000

    def limited(self):
        if self.left > 0 and time.monotonic() < self.deadline:
            return False
        if self.left >= 0:
            self.warnings.append("시간 또는 항목 수 한도로 응답의 일부를 대조하지 못했습니다.")
        self.left = -1
        return True

    def check(self, f: Field, raw: Any) -> Node:
        if self.limited():
            return _missing("not_found")
        self.left -= 1
        if f.kind == "value":
            if raw is not None and not isinstance(raw, dict):
                return _missing("wrong_type", raw)
            value, at = _leaf(raw)
            hit = self.ground.check(f, value, at)
            if isinstance(hit, str):
                return _missing(hit, value)
            return Node(hit.value, [evidence(hit)], order=(hit.line.start is None, hit.line.number))
        if raw is None and (f.nullable or f.kind != "object"):
            return _missing("not_found")
        if f.kind == "list":
            if not isinstance(raw, list):
                return _missing("wrong_type", raw)
            parts, rejected = [], []
            for entry in raw:
                if self.limited():
                    break
                child = self.check(f.item, entry)
                if child.evidence:
                    parts.append(child)
                else:
                    # A removed entry has no index. Its old index may now name a verified survivor.
                    rejected.extend(replace(m, path="") for m in child.missing or [Missing("", "not_found")])
            return _list(parts, rejected)
        if raw is None:
            raw = {}
        if not isinstance(raw, dict):
            return _missing("wrong_type", raw)
        if f.kind == "union":
            selected = [(v, raw[k]) for i, v in enumerate(f.variants, 1)
                        if raw.get(k := f"shape_{i}") is not None]
            if len(selected) != 1:
                return _missing("ambiguous" if selected else "not_found")
            node = self.check(*selected[0])
            if node.data is not None and not f.accepts(node.data):
                return _missing("constraint", node.data)
            return node
        node = Node({})
        for name, child in f.children.items():
            node.add(name, self.check(child, raw.get(name)) if child else _missing("not_found"))
        if f.item:
            pairs = raw.get(f.others, [])
            if not isinstance(pairs, list):
                node.missing.append(Missing("", "wrong_type", _said(pairs)))
                return node
            grouped = {}
            for i, pair in enumerate(pairs):
                if self.limited():
                    break
                self.left -= 1
                if not isinstance(pair, dict):
                    node.missing.append(Missing(f"/{i}", "wrong_type", _said(pair)))
                    continue
                value, at = _leaf(pair.get("key"))
                key = self.ground.check(f.key, value, at, key=True)
                if not isinstance(key, Hit) or key.value in f.children:
                    reason = key if isinstance(key, str) else "ambiguous"
                    node.missing.append(Missing(f"/{i}/key", reason, _said(value)))
                    continue
                child = self.check(f.item, pair.get("value"))
                grouped.setdefault(key.value, []).append(child)
            for name, entries in grouped.items():
                node.add(name, _join(f.item, entries))
        return node


def _join(f: Field, parts: list[Node]) -> Node:
    good = [p for p in parts if p.data is not None and (p.evidence or isinstance(p.data, (dict, list)))]
    if f.kind == "object" and (good or not parts):
        node = Node({})
        groups = {}
        for page in good:
            indexed = page.children()
            node.missing.extend(m for m in page.missing if m.path[1:].partition("/")[0] not in indexed)
            for name in page.data:
                groups.setdefault(name, []).append(indexed[pointer(name)])
        for name in dict.fromkeys((*f.children, *groups)):
            child = f.children.get(name, f.item)
            node.add(name, _join(child, groups.get(name, [])) if child else _missing("not_found"))
    elif f.kind == "list" and good:
        entries, rejected = [], []
        for page in good:
            children = page.children()
            for m in page.missing:
                if m.path[1:].partition("/")[0] not in children:
                    rejected.append(m)
            for child in children.values():
                checked = _join(f.item, [child])
                if checked.evidence:
                    entries.append(checked)
                else:
                    rejected.extend(checked.missing)
        node = _list(entries, rejected)
    elif good:
        # The strongest evidence, and the first of equals: pages say what they are about before they go on to other things.
        rank = {"copied": 4, "converted": 3, "judged": 2, "written": 1}
        node = max(good, key=lambda p: max((rank[e.kind] for e in p.evidence), default=0))
    else:
        if any(p.data is not None for p in parts):
            return _missing("not_in_source")
        return next((p for p in parts if any(m.reason != "not_found" for m in p.missing)),
                    parts[0] if parts else _missing("not_found"))
    if not f.accepts(node.data):
        return _missing("constraint", node.data)
    return node


def _differing(data: Any, others: list, path: str = "") -> list[str]:
    """Fields outside lists for which some part said something else."""
    if isinstance(data, dict):
        return [p for name, value in data.items() for p in _differing(
            value, [o[name] for o in others if isinstance(o, dict) and name in o], f"{path}/{pointer(name)}")]
    if data is None or isinstance(data, list):
        return []
    return [path] if any(o is not None and o != data for o in others) else []


def combine(f: Field, nodes: list[Node], warnings: list[str], usage: dict) -> Extraction:
    node = _join(f, nodes)
    if len(nodes) > 1 and (names := _differing(node.data, [n.data for n in nodes])):
        more = f" 외 {len(names) - 5}개" if len(names) > 5 else ""
        warnings = [*warnings, f"여러 곳에서 다르게 말하는 필드는 먼저 나온 값을 썼습니다. {', '.join(names[:5])}{more}"]
    return Extraction(node.data, tuple(node.evidence), tuple(node.missing), tuple(dict.fromkeys(warnings)), usage)


def merge_pages(schema: Mapping, results: Sequence[tuple[str, Extraction]]) -> Extraction:
    nodes, warnings, usages = [], [], []
    for _, result in results:
        nodes.append(Node(result.data, list(result.evidence), list(result.missing)))
        warnings.extend(result.warnings)
        usages.append(result.usage)
    return combine(read_schema(schema).root, nodes, warnings, total_usage(usages))
