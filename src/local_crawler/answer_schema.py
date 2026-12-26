"""Compile a client schema into closed model output and local validation rules."""

from __future__ import annotations

import ipaddress
import json
import re
from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from datetime import date, datetime, time
from fractions import Fraction
from functools import lru_cache
from typing import Any
from urllib.parse import unquote
from uuid import UUID

from pydantic_core import SchemaError, SchemaValidator, core_schema

MAX_BYTES, MAX_FIELDS, MAX_DEPTH, MAX_CHOICES = 65536, 500, 10, 1000
_SCALARS = ("string", "number", "integer", "boolean")
_ANNOTATIONS = {
    "title", "description", "default", "examples", "example", "deprecated", "readOnly", "writeOnly",
    "$comment", "$defs", "definitions", "$schema", "$id",
}
_STRUCTURE = {
    "type", "properties", "required", "items", "additionalProperties", "propertyNames", "nullable",
    "enum", "const", "anyOf", "oneOf",
}
_COUNTS = {"minLength", "maxLength", "minItems", "maxItems", "minProperties", "maxProperties"}
_NUMBERS = {"minimum", "maximum", "exclusiveMinimum", "exclusiveMaximum", "multipleOf"}
_RULES = _COUNTS | _NUMBERS | {"format", "pattern", "uniqueItems"}
_FORMATS = {
    "date", "date-time", "time", "email", "uri", "url", "iri", "uri-reference", "uuid", "ipv4", "ipv6", "hostname",
}


class SchemaProblem(ValueError):
    """The client's schema cannot be asked for."""


def pointer(name: str) -> str:
    return name.replace("~", "~0").replace("/", "~1")


def _kind(value: Any) -> str:
    return {bool: "boolean", int: "integer", float: "number", str: "string",
            list: "array", dict: "object"}.get(type(value), "")


def _same(a: Any, b: Any) -> bool:
    return isinstance(a, bool) == isinstance(b, bool) and a == b


def _typed(value: Any, types: tuple) -> bool:
    kind = _kind(value)
    return (kind in types or kind == "integer" and "number" in types
            or kind == "number" and "integer" in types and value.is_integer())


@dataclass(frozen=True)
class Field:
    kind: str  # value, object, list or union of different shapes
    about: str = ""
    nullable: bool = False
    types: tuple[str, ...] = ()
    choices: tuple | None = None
    rules: dict = field(default_factory=dict)
    children: dict[str, Field | None] = field(default_factory=dict)  # None ends a recursive branch
    item: Field | None = None
    key: Field | None = None
    variants: tuple[Field, ...] = ()
    exclusive: bool = False
    words: str = ""  # the field's name and description, also for the values of a list

    @property
    def others(self) -> str:
        name = "entries"
        while name in self.children:
            name += "_"
        return name

    def has_list(self) -> bool:
        return self.kind == "list" or self.item is not None or any(
            f.has_list() for f in (*self.children.values(), *self.variants) if f)

    def accepts(self, value: Any, *, constraints: bool = True) -> bool:
        """Keep each union branch's type, choices and bounds together."""
        if self.variants:
            count = sum(f.accepts(value, constraints=constraints) for f in self.variants)
            return count == 1 if constraints and self.exclusive else count > 0
        if self.kind == "object":
            if not isinstance(value, dict):
                return False
            if any(k not in value for k in self.rules.get("required", ())):
                return False
            for k, v in value.items():
                child = self.children.get(k, self.item)
                if not child and k not in self.children and self.rules.get("additionalProperties") is False:
                    return False
                if child and v is not None and not child.accepts(v, constraints=constraints):
                    return False
        elif self.kind == "list":
            if not isinstance(value, list) or any(not self.item.accepts(v, constraints=constraints) for v in value):
                return False
        elif not _typed(value, self.types):
            return False
        if self.choices is not None and not any(_same(value, v) for v in self.choices):
            return False
        return not constraints or _fits(value, self.rules)


@dataclass(frozen=True)
class Asked:
    root: Field
    answer: dict
    wrapped: bool
    recursion_cut: bool


def _size(value: Mapping, limit: int, where: str) -> None:
    try:
        size = 0
        encoder = json.JSONEncoder(ensure_ascii=False, allow_nan=False, separators=(",", ":"))
        for piece in encoder.iterencode(value):
            size += len(piece) if len(piece) > limit else len(piece.encode())
            if size > limit:
                raise SchemaProblem(f"{where} 스키마가 너무 큽니다. 한도는 {limit:,}바이트입니다.")
    except SchemaProblem:
        raise
    except (TypeError, ValueError, RecursionError, OverflowError) as exc:
        raise SchemaProblem(f"{where} JSON으로 표현할 수 없는 값이나 순환 참조가 있습니다.") from exc


def read_schema(schema: Mapping) -> Asked:
    if not isinstance(schema, Mapping):
        raise SchemaProblem("# 스키마는 JSON 객체여야 합니다.")
    doc = dict(schema)
    _size(doc, MAX_BYTES, "#")
    reader = _Reader(doc)
    try:
        root = reader.read(doc, "#", ("#",), 1)
    except RecursionError as exc:
        raise SchemaProblem("# 스키마에 너무 많은 참조나 선택 단계가 있습니다.") from exc
    if root is None:
        raise SchemaProblem("# 자기 자신만 참조해 물을 필드가 없습니다.")
    wrapped = root.kind != "object"
    answer = _answer(root, "#" if not wrapped else "#/answer", 1 + wrapped, root=True)
    if wrapped:
        answer = _closed({"answer": answer})
    if _property_count(answer) > 5000:
        raise SchemaProblem("# 응답 스키마에 속성이 5,000개를 넘습니다.")
    _size(answer, 512 * 1024, "# 참조를 펼친 응답")
    return Asked(root, answer, wrapped, reader.cut)


def _property_count(schema):
    props = schema.get("properties", {})
    children = [*props.values(), *schema.get("anyOf", ()), *([schema["items"]] if "items" in schema else [])]
    return len(props) + sum(map(_property_count, children))


class _Reader:
    def __init__(self, document: dict):
        self.document = document
        self.fields = self.choices = self.steps = 0
        self.cut = False

    def _target(self, ref, where):
        if not isinstance(ref, str) or not (ref == "#" or ref.startswith("#/")):
            raise SchemaProblem(f"{where}/$ref 이 스키마 안의 참조만 지원합니다.")
        target = self.document
        for step in ref.split("/")[1:]:
            step = unquote(step).replace("~1", "/").replace("~0", "~")
            if isinstance(target, Mapping) and step in target:
                target = target[step]
            elif (isinstance(target, list) and len(step) < 6 and step.isascii() and step.isdigit()
                  and int(step) < len(target)):
                target = target[int(step)]
            else:
                raise SchemaProblem(f"{where}/$ref 참조한 곳이 없습니다. {ref[:80]!r}")
        return target

    def _flatten(self, schema, where, refs):
        flat = {}
        stack = [(schema, where, ())]
        while stack:
            part, path, chain = stack.pop()
            self.steps += 1
            if self.steps > 10000:
                raise SchemaProblem(f"{path} 참조와 조건을 펼친 결과가 너무 큽니다.")
            if part is True:
                continue
            if not isinstance(part, Mapping):
                raise SchemaProblem(f"{path} 스키마 조각은 객체여야 합니다.")
            part = dict(part)
            if "allOf" in part:
                parts = part.pop("allOf")
                if not isinstance(parts, list) or not parts:
                    raise SchemaProblem(f"{path}/allOf 비어 있지 않은 목록이어야 합니다.")
                stack.extend(reversed([(p, f"{path}/allOf/{i}", chain) for i, p in enumerate(parts)]))
            if "$ref" in part:
                ref = part.pop("$ref")
                target = self._target(ref, path)
                if ref in chain:
                    raise SchemaProblem(f"{where}/$ref 필드 없이 참조만 반복됩니다.")
                if refs.count(ref) >= 4:
                    self.cut = True
                    return None, refs
                refs = (*refs, ref)
                stack.append((target, ref, (*chain, ref)))
            for key, value in part.items():
                if key not in _ANNOTATIONS | _STRUCTURE | _RULES:
                    raise SchemaProblem(f"{path}/{key} 지원하지 않는 스키마 항목입니다.")
                if key == "type":
                    value = [value] if isinstance(value, str) else value
                    if not isinstance(value, list) or not value or any(
                            t not in (*_SCALARS, "object", "array", "null") for t in value):
                        raise SchemaProblem(f"{path}/type 알 수 없는 형식입니다.")
                if key == "required" and not isinstance(value, bool) and (
                        not isinstance(value, list) or any(not isinstance(k, str) for k in value)):
                    raise SchemaProblem(f"{path}/required 필드 이름의 목록이어야 합니다.")
                if key in flat:
                    value = _intersect(key, flat[key], value, path)
                flat[key] = value
        return flat, refs

    def read(self, schema, where, refs, depth) -> Field | None:
        flat, refs = self._flatten(schema, where, refs)
        if flat is None:
            return None
        if depth > MAX_DEPTH:
            raise SchemaProblem(f"{where} 최대 깊이는 {MAX_DEPTH}단계입니다.")
        if where == "#" and not flat.keys() & (_STRUCTURE | _RULES):
            raise SchemaProblem("# 스키마에 물을 필드나 형식이 없습니다.")
        about = flat.get("description") or flat.get("title", "")
        if not isinstance(about, str):
            raise SchemaProblem(f"{where}/description 설명은 문자열이어야 합니다.")
        types = tuple(t for t in flat.get("type", ()) if t != "null")
        nullable = "null" in flat.get("type", ()) or flat.get("nullable") is True
        if "type" in flat and not types:
            raise SchemaProblem(f"{where}/type null만 허용하는 필드는 물을 수 없습니다.")
        if len(types) > 1 and {"object", "array"}.intersection(types):
            if "anyOf" in flat or "oneOf" in flat:
                raise SchemaProblem(f"{where}/type 구조가 다른 선택 조건이 중복됩니다.")
            flat.pop("type")
            flat["anyOf"] = [{"type": t} for t in types]
        for key in ("anyOf", "oneOf"):
            if key in flat:
                options = flat.pop(key)
                if not isinstance(options, list) or not options:
                    raise SchemaProblem(f"{where}/{key} 비어 있지 않은 목록이어야 합니다.")
                variants = []
                truncated = False
                for i, option in enumerate(options):
                    if isinstance(option, Mapping) and (option.get("type") == "null" or option.get("const", 0) is None
                                                        or option.get("enum") == [None]):
                        nullable = True
                        continue
                    part = self.read({"allOf": [flat, option]}, f"{where}/{key}/{i}", refs, depth)
                    if part:
                        variants.append(part)
                    else:
                        truncated = True
                if not variants:
                    if truncated:
                        return None
                    raise SchemaProblem(f"{where}/{key} null만 허용하는 필드는 물을 수 없습니다.")
                if len(variants) == 1:
                    return replace(variants[0], nullable=nullable or variants[0].nullable)
                scalar = all(v.kind == "value" for v in variants)
                return Field("value" if scalar else "union", about, nullable, variants=tuple(variants),
                             exclusive=key == "oneOf")
        rules = _rules(flat, where)
        required = flat.get("required", [])
        required = required if isinstance(required, list) else []
        kind = types[0] if types else (
            "object" if required or "properties" in flat or "additionalProperties" in flat else
            "array" if "items" in flat else "")
        if kind in ("object", "array") and ("enum" in flat or "const" in flat):
            raise SchemaProblem(f"{where} 객체나 배열을 선택지로 쓸 수 없습니다.")
        if kind == "array":
            item = self.read(flat.get("items", True), where + "/items", refs, depth + 1)
            return item and Field("list", about, nullable, rules=rules, item=item)
        if kind == "object":
            props = flat.get("properties", {})
            if not isinstance(props, Mapping) or not all(isinstance(k, str) for k in props):
                raise SchemaProblem(f"{where}/properties 필드 이름이 있는 객체여야 합니다.")
            extra = flat.get("additionalProperties", not (props or required))
            if isinstance(extra, str):
                extra = {"type": extra}
            if not isinstance(extra, (Mapping, bool)):
                raise SchemaProblem(f"{where}/additionalProperties 객체나 참·거짓이어야 합니다.")
            if extra is False and any(k not in props for k in required):
                raise SchemaProblem(f"{where}/required 허용되지 않은 필드가 있습니다.")
            props = {**props, **{k: extra or True for k in required if k not in props}}
            if "propertyNames" in flat and extra is False:
                raise SchemaProblem(f"{where}/propertyNames 이름 조건은 사전 형식에서만 지원합니다.")
            self.fields += len(props)
            if self.fields > MAX_FIELDS:
                raise SchemaProblem(f"{where}/properties 필드는 최대 {MAX_FIELDS}개입니다.")
            children = {}
            for name, sub in props.items():
                child = self.read(sub, f"{where}/properties/{pointer(name)}", refs, depth + 1)
                children[name] = child and _worded(child, name)
            item = key = None
            if extra is not False:
                item = self.read(extra, where + "/additionalProperties", refs, depth + 1)
                names = {"allOf": [{"type": "string"}, flat.get("propertyNames", True)]}
                key = self.read(names, where + "/propertyNames", refs, depth + 1)
                if key is None:
                    raise SchemaProblem(f"{where}/propertyNames 필드 이름을 결정할 수 없습니다.")
            if not props and not item:
                raise SchemaProblem(f"{where} 물을 필드가 없는 객체입니다.")
            if not item and not any(children.values()):
                return None
            rules.update(required=required, additionalProperties=flat.get("additionalProperties"))
            return Field("object", about, nullable, rules=rules, children=children, item=item, key=key)
        choices = flat.get("enum")
        if "enum" in flat and (not isinstance(choices, list) or not choices):
            raise SchemaProblem(f"{where}/enum 비어 있지 않은 목록이어야 합니다.")
        if "const" in flat:
            if choices is not None and not any(_same(flat["const"], v) for v in choices):
                raise SchemaProblem(f"{where}/const 선택지에 없는 값입니다.")
            choices = [flat["const"]]
        if choices is not None:
            if any(v is not None and _kind(v) not in _SCALARS for v in choices):
                raise SchemaProblem(f"{where}/enum 글자, 숫자, 참·거짓만 고를 수 있습니다.")
            nullable |= None in choices
            choices = tuple(v for v in choices if v is not None and (not types or _typed(v, types)))
            if not choices:
                raise SchemaProblem(f"{where}/enum 형식에 맞는 선택지가 없습니다.")
            self.choices += len(choices)
            if self.choices > MAX_CHOICES:
                raise SchemaProblem(f"{where}/enum 선택지는 전체 최대 {MAX_CHOICES:,}개입니다.")
            types = types or tuple(dict.fromkeys(map(_kind, choices)))
        elif not types:
            types = (("string",) if flat.keys() & {"format", "pattern", "minLength", "maxLength"} else
                     ("number",) if flat.keys() & _NUMBERS else ("string", "number", "boolean"))
        return Field("value", about, nullable, types, choices, rules)


def _worded(f: Field, name: str) -> Field:
    words = f"{name} {f.about}"
    return replace(f, words=words, item=f.item and replace(f.item, words=f"{words} {f.item.about}"))


def _intersect(key, a, b, path):
    if key in _ANNOTATIONS or _same(a, b):
        return a
    if key == "properties" and isinstance(a, Mapping) and isinstance(b, Mapping):
        return {**a, **{k: {"allOf": [a[k], v]} if k in a else v for k, v in b.items()}}
    if key == "required":
        return (a if isinstance(a, list) else []) + (b if isinstance(b, list) else [])
    if key == "type":
        both = [t for t in a if t in b]
        if ("integer" in a and "number" in b or "integer" in b and "number" in a) and "integer" not in both:
            both.append("integer")
        if both:
            return both
    if key == "enum" and isinstance(a, list) and isinstance(b, list):
        return [x for x in a if any(_same(x, y) for y in b)]
    if key in ("additionalProperties", "items", "propertyNames"):
        return False if a is False or b is False else {"allOf": [a, b]}
    if key in (_COUNTS | _NUMBERS) - {"multipleOf"} and all(type(v) in (float, int) for v in (a, b)):
        return max(a, b) if "min" in key.lower() else min(a, b)
    raise SchemaProblem(f"{path}/{key} 함께 적용할 수 없는 조건입니다.")


def _closed(properties: dict, about: str = "") -> dict:
    return {"type": "object", "properties": properties, "required": list(properties),
            "additionalProperties": False, **({"description": about} if about else {})}


def _scalar(f: Field) -> dict:
    if f.variants:
        return {"anyOf": [_scalar(v) for v in f.variants]}
    types = [t for t in f.types if t != "integer" or "number" not in f.types]
    options = []
    for name in types:
        choices = [v for v in f.choices or () if _typed(v, (name,))]
        if f.choices is None or choices:
            options.append({"type": name, **({"enum": choices} if choices else {})})
    value = options[0] if len(options) == 1 else {"anyOf": options}
    return {**value, "description": f.about} if f.about else value


def _answer(f: Field, path: str, depth: int, root: bool = False) -> dict:
    # Every model object costs at least one level, including a leaf's v/at pair.
    if depth > MAX_DEPTH:
        raise SchemaProblem(f"{path} 응답 스키마가 최대 깊이 {MAX_DEPTH}단계를 넘습니다.")
    if f.kind == "value":
        value = _scalar(f)
        if "anyOf" in value:
            value["anyOf"].append({"type": "null"})
        elif "enum" in value:
            value = {"anyOf": [value, {"type": "null"}]}
        else:
            value["type"] = [value["type"], "null"]
        hint = f.rules.get("format", "")
        return _closed({"v": value, "at": {"type": ["string", "null"]}}, hint)
    if f.kind == "union":
        props = {f"shape_{i}": {"anyOf": [_answer(part, path, depth + 1, True), {"type": "null"}]}
                 for i, part in enumerate(f.variants, 1)}
        return _closed(props, f"{f.about} Fill one shape, null for the others.".strip())
    if f.kind == "list":
        result = {"type": "array", "items": _answer(f.item, path + "/items", depth + 1)}
        if f.about:
            result["description"] = f.about
    else:
        props = {name: _answer(part, f"{path}/properties/{pointer(name)}", depth + 1)
                 for name, part in f.children.items() if part}
        if f.item:
            pair = _closed({"key": _answer(f.key, path + "/propertyNames", depth + 3),
                            "value": _answer(f.item, path + "/additionalProperties", depth + 3)})
            props[f.others] = {"type": "array", "items": pair, "description": "Entries keyed by names on the page."}
        result = _closed(props, f.about)
    return {"anyOf": [result, {"type": "null"}]} if f.nullable and not root else result


@lru_cache(maxsize=64)
def _pattern(pattern: str) -> SchemaValidator:
    # Rust's regex engine bounds the work for a client-supplied expression.
    return SchemaValidator(core_schema.str_schema(pattern=pattern))


def _rules(flat, path):
    rules = {k: flat[k] for k in flat.keys() & _RULES}
    for key, v in rules.items():
        if key in _COUNTS:
            good = type(v) is int and v >= 0
        elif key in _NUMBERS:
            good = type(v) in (int, float) and (key != "multipleOf" or v > 0)
        elif key == "uniqueItems":
            good = isinstance(v, bool)
        elif key == "format":
            good = isinstance(v, str) and v in _FORMATS
        else:
            good = isinstance(v, str)
            if good:
                try:
                    _pattern(v)
                except SchemaError as exc:
                    raise SchemaProblem(f"{path}/pattern 지원하지 않는 정규식입니다.") from exc
        if not good:
            raise SchemaProblem(f"{path}/{key} 지원하지 않는 조건입니다.")
    return rules


def _fits(value: Any, rules: Mapping) -> bool:
    if not rules or isinstance(value, bool):
        return True
    if isinstance(value, (str, dict, list)):
        suffix = {str: "Length", dict: "Properties", list: "Items"}[type(value)]
        if not rules.get("min" + suffix, 0) <= len(value) <= rules.get("max" + suffix, len(value)):
            return False
        if not isinstance(value, str):
            return True
        if "pattern" in rules and not _pattern(rules["pattern"]).isinstance_python(value):
            return False
        fmt = rules.get("format")
        try:
            if fmt == "date":
                return bool(re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value) and date.fromisoformat(value))
            if fmt == "date-time":
                return bool("T" in value and datetime.fromisoformat(value))
            if fmt == "time":
                return bool(time.fromisoformat(value))
            if fmt == "email":
                return bool(re.fullmatch(r"[^\s@]+@[^\s@]+\.[^\s@.]+", value))
            if fmt == "uuid":
                return bool(UUID(value))
            if fmt in ("ipv4", "ipv6"):
                return ipaddress.ip_address(value).version == int(fmt[-1])
            if fmt == "hostname":
                return len(value) <= 253 and all(re.fullmatch(r"(?!-)[a-zA-Z0-9-]{1,63}(?<!-)", s)
                                                 for s in value.split("."))
        except ValueError:
            return False
        return True
    return (("minimum" not in rules or value >= rules["minimum"])
            and ("maximum" not in rules or value <= rules["maximum"])
            and ("exclusiveMinimum" not in rules or value > rules["exclusiveMinimum"])
            and ("exclusiveMaximum" not in rules or value < rules["exclusiveMaximum"])
            and ("multipleOf" not in rules or Fraction(str(value)) % Fraction(str(rules["multipleOf"])) == 0))
