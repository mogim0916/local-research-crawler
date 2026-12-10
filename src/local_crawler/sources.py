"""Personalized, evidence-labelled source catalogue. Entries are not access grants."""

from __future__ import annotations

import copy
from functools import lru_cache
from importlib.resources import files
import json


@lru_cache(maxsize=1)
def _load_catalogue() -> tuple[tuple[dict, str], ...]:
    catalogue = json.loads(files("local_crawler").joinpath("sources.json").read_text(encoding="utf-8"))
    return tuple((source, json.dumps(source, ensure_ascii=False).casefold()) for source in catalogue["sources"])


def list_sources(topic: str = "", limit: int = 20, offset: int = 0) -> dict:
    """List study/research sources and their verified access status, filtered by topic.

    The catalogue separates explicit preferences, study-site catalogue evidence,
    and suggested extensions. A listed source is not necessarily a tested adapter.
    """
    if not isinstance(topic, str) or len(topic) > 300:
        raise ValueError("topic must contain at most 300 characters.")
    if type(limit) is not int or not 1 <= limit <= 30:
        raise ValueError("limit must be 1..30.")
    if type(offset) is not int or not 0 <= offset <= 10000:
        raise ValueError("offset must be an integer from 0 to 10000.")
    entries = _load_catalogue()
    words = topic.casefold().split()
    if words:
        matched = [source for source, searchable in entries if all(word in searchable for word in words)]
    else:
        matched = [source for source, _ in entries]
    end = offset + limit
    return {"sources": copy.deepcopy(matched[offset:end]), "total": len(matched), "offset": offset,
            "next_offset": end if end < len(matched) else None, "truncated": len(matched) > end,
            "note": "목록은 학습 자료의 후보입니다. 수강·방문 이력이나 모든 출처의 수집 성공을 뜻하지 않습니다."}
