"""Hash-scoped extraction findings verified against original documents.

The small packaged registry is evidence for specific saved outputs, never a
general quality certificate or permission to correct source text silently.
"""

from functools import lru_cache
from importlib.resources import files
import json

from .corpus_review_overlay import attach_reviewed_extraction_findings, index_reviewed_decisions


@lru_cache(maxsize=1)
def _evidence() -> dict:
    return json.loads(files("local_crawler").joinpath("reviewed_extractions.json").read_text(
        encoding="utf-8"
    ))


_ORIGINAL_EVIDENCE = _evidence
_INDEXED_EVIDENCE: tuple[dict, dict[str, tuple[dict, ...]]] | None = None


def _decisions_index_for(evidence: dict) -> dict[str, tuple[dict, ...]] | None:
    global _INDEXED_EVIDENCE
    if _evidence is not _ORIGINAL_EVIDENCE:
        return None
    if _INDEXED_EVIDENCE is None or _INDEXED_EVIDENCE[0] is not evidence:
        _INDEXED_EVIDENCE = (evidence, index_reviewed_decisions(evidence))
    return _INDEXED_EVIDENCE[1]


def annotate_reviewed_page(page: dict) -> dict:
    """Preserve text and add only findings matching this URL and full text hash."""
    evidence = _evidence()
    return attach_reviewed_extraction_findings(
        page,
        evidence,
        decisions_by_url=_decisions_index_for(evidence),
    )
