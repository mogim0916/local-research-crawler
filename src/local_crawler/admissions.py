"""Literal admissions context observations, never an inferred final edition."""
import re
from urllib.parse import urlsplit


def admissions_context(page: dict, url: str) -> dict | None:
    host = (urlsplit(url).hostname or "").casefold()
    title = page.get("title") or ""
    if not (host.endswith(".ac.kr") or host in {"www.adiga.kr", "adiga.kr"}):
        return None
    text = page.get("markdown", "")
    if not re.search(r"학년도|입학|입시|전형|모집요강|모집안내", title + text[:1000]):
        return None
    observed = {"academic_years": [], "tracks": [], "revision_markers": []}
    patterns = {"academic_years": r"20\d{2}\s*학년도", "tracks": r"수시|정시|편입|재외국민|추가모집",
                "revision_markers": r"변경|수정|정정|최종"}
    bounded = len(text) > 8000
    for field, source in (("title", title), ("markdown", text[:8000])):
        for key, pattern in patterns.items():
            for match in re.finditer(pattern, source):
                if len(observed[key]) >= 24:
                    bounded = True
                    break
                observed[key].append({"text": match.group(), "field": field,
                                      "char_range": [match.start(), match.end()]})
    return {**observed, "scan_truncated": bounded, "edition_status": "unverified",
            "note": "Literal labels only. Multiple years/tracks or a 'final' label do not establish applicability, latest version, or prediction accuracy."}
