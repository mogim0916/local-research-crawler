"""Bounded callers share one strict JSON vocabulary for requests and nested browser actions."""

from __future__ import annotations

import json
import math

MAX_JSON_DEPTH = 20


def _unique(pairs):
    obj = {}
    for key, value in pairs:
        if key in obj:
            raise ValueError("JSON 항목 이름이 중복되었습니다.")
        obj[key] = value
    return obj


def _validate(value, depth):
    if depth < 0:
        raise ValueError("JSON 중첩 깊이가 허용 범위를 초과했습니다.")
    if isinstance(value, dict):
        for key, item in value.items():
            key.encode("utf-8")
            _validate(item, depth - 1)
    elif isinstance(value, list):
        for item in value:
            _validate(item, depth - 1)
    elif isinstance(value, str):
        value.encode("utf-8")
    elif isinstance(value, float) and not math.isfinite(value):
        raise ValueError("유한한 숫자만 입력해 주세요.")


def parse_json(text: str, *, depth=MAX_JSON_DEPTH):
    """Never reflect raw input or duplicate key names in a diagnostic."""
    try:
        value = json.loads(text, object_pairs_hook=_unique)
        _validate(value, depth)
    except (ValueError, RecursionError):
        raise ValueError("올바르지 않은 JSON입니다.") from None
    return value
