"""Explicit creator/title conflicts in the opening sentence of a Korean article."""

import re
import unicodedata

from ._korean_institution import _CAUTION, _UNKNOWN_ARTIST, _WORK_DELIMITERS, _WORK_MARK

_CREDIT = re.compile(
    r"(?P<name>[가-힣]{3,4})(?: (?P<role>작가|화가|시인|소설가|저자))?의 "
    r"(?:(?P<kind>작품|그림|회화|시집|소설|소설집|수필집|저서|책) )?"
    r"(?P<left>[〈《「『])(?P<title>[^〈〉《》「」『』\n]{1,120})(?P<right>[〉》」』])"
    r"(?=[은는이가을를의에\s.])"
)
_DISPUTED = re.compile(
    r"귀속|오류|오인|오해|오기|오표기|잘못|정정|수정|추정|논란|이견|진위|위작|불일치|"
    r"본명|필명|가명|예명|개명|개제|원제|공동|공저|맞는지|여부|누구|아닐|오자|오탈자|착오|혼동|반박|부정|"
    r"(?:작가|저자)(?:인지|명|가 맞)|저작권|동명|사칭|틀린|틀렸"
)


def _credit(text):
    match = _CREDIT.match(text)
    if (match and (match["role"] or match["kind"]) and not _UNKNOWN_ARTIST.search(match["name"])
            and match["title"].strip() and _WORK_DELIMITERS[match["left"]] == match["right"]):
        return match
    return None


def work_conflict(query: str, body: str) -> str | None:
    """Require one shared identifier and a directly conflicting second one."""
    query = " ".join(unicodedata.normalize("NFC", query).split())
    if not (wanted := _credit(query)):
        return None
    tail = query[wanted.end():]
    if "인용" not in tail and "그대로" not in tail:
        return None
    if _WORK_MARK.search(tail) or _CAUTION.search(query) or _DISPUTED.search(query):
        return None

    # Ignore a Markdown heading, but never search past unrelated introductory prose.
    text = unicodedata.normalize("NFC", body).strip()
    lead = re.sub(r"^#{1,6} [^\n]*\n", "", text, count=1).lstrip()
    found = _credit(lead)
    if not found or found["kind"] != wanted["kind"] or found["role"] != wanted["role"]:
        return None
    if _CAUTION.search(text) or _DISPUTED.search(text):
        return None
    # A poem named within a collection is not a second book credit.
    if _CREDIT.search(lead, found.end()) or text.count(found["left"]) != 1:
        return None
    title = wanted["title"].replace(" ", "")
    other = found["title"].replace(" ", "")
    compact = "".join(text.split())
    # A possessive alone can identify an owner or publisher. For an artist
    # conflict both names need an explicit creator role.
    if title == other and wanted["role"] and wanted["name"] not in compact:
        return "record_artist_mismatch"
    if wanted["name"] == found["name"] and title not in compact and other not in title:
        return "record_title_mismatch"
    return None
