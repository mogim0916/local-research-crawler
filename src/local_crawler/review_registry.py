"""Hash-scoped extraction findings verified against original documents.

The small packaged registry is evidence for specific saved outputs, never a
general quality certificate or permission to correct source text silently.
"""

from functools import lru_cache
from importlib.resources import files
import json

from .corpus_review_overlay import attach_reviewed_extraction_findings


@lru_cache(maxsize=1)
def _evidence() -> dict:
    return json.loads(files("local_crawler").joinpath("reviewed_extractions.json").read_text(
        encoding="utf-8"
    ))


def annotate_reviewed_page(page: dict) -> dict:
    """Preserve text and add only findings matching this URL and full text hash."""
    return attach_reviewed_extraction_findings(page, _evidence())
