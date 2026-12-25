"""Support a named venue's individual listings beside its selected notice."""

import re
import unicodedata

from ._korean_activity import _TIME_FIELD
from ._korean_institution import _SEPARATOR, _mentions, conflicting_publisher, parse_guide_question
from .document_formats import is_pdf_extraction
from .query_intent import (
    PreparedText, _CLOCK, _CORRECTION, _SCHEDULE_CLOSED, _SOURCE_PARTICLES, _UNCONFIRMED_LABEL,
)
from .query_language import literal_variants


_VENUE = re.compile(r"(?<!\w)([가-힣]{1,18}(?:관|실|장|홀|센터))" + _SOURCE_PARTICLES + r"(?!\w)")
_CLOSED = re.compile(r"중[단지]|폐[지쇄관장]|휴[관장무]|미운영|종료|무효|정정")
_TEMPORARY = re.compile(r"일시 *중[단지]")
_BREAK = re.compile(r"[\n\x00]|(?<=[.!?。！？])\s+")


def program_request(plan):
    # Reuse the discovery grammar, independently of the URL and search metadata.
    if (len(plan.core_terms) < 4 or plan.must_include or plan.exclude_terms or plan._context_text
            or plan.profile_aliases or plan.entity_type != "any" or plan.scope_request.kinds
            or plan.scope_request.conflicts):
        return None
    publisher, venue, activity, *_ = plan.core_terms
    request = parse_guide_question(plan.raw_query, (publisher, venue))
    if request and request.activity == activity:
        return request


def _other_venue(text, request):
    expected = {request.topic, request.institution}
    return any(m[1] not in expected for m in _VENUE.finditer(text))


def _prose(markdown):
    visible, headings = PreparedText(markdown, markdown=True).schedule_prose
    return "\n".join(line for i, line in enumerate(visible.split("\n")) if i not in headings)


def _denial(text, request):
    return any(_UNCONFIRMED_LABEL.search(part) and (request.activity in part or "운영" in part)
               for part in _BREAK.split(text))


def has_program_notice(request, plan, page, document, selected):
    """An actual, complete passage must already tie the venue to this activity."""
    if (document.get("support_level") not in {"strong", "moderate"} or document.get("denied_only_terms")
            or document.get("reason") == "decision_semantic_alignment"
            or page.get("content_kind") in {"metadata_observation", "collection_record", "plain_text"}
            or is_pdf_extraction(page) or len(page["markdown"]) > 64_000):
        return False
    title = unicodedata.normalize("NFC", str(page.get("title") or ""))
    body = page["markdown"]
    labels = {label.strip() for label in _SEPARATOR.split(title)}
    if (request.topic not in labels or _other_venue(title, request)
            or conflicting_publisher(title + "\n" + body, request.institution)):
        return False
    family = literal_variants(plan.core_terms[3])[-1]
    subject = re.compile(rf"(?<![가-힣]){request.activity} *{family}{_SOURCE_PARTICLES}(?!\w)")
    unavailable = re.compile(
        rf"(?:{request.activity}|{family}|운영|일정|시간표?)(?:[은는이가을를])? *"
        r"(?:취소|불가|없|하지 *않|되지 *않|안 *[하합해])"
    )
    if unavailable.search(unicodedata.normalize("NFC", body)):
        return False
    required = set(plan.core_terms[1:4])
    for row in selected:
        if (row["url"] != page["url"] or row["truncated"] or row["code_count"] or row["table_count"]
                or row.get("quote_eligible") is False or not required.issubset(row["matched_terms"])):
            continue
        notice = unicodedata.normalize("NFC", row["text"])
        if (not _mentions(notice, request.topic) or _other_venue(notice, request)
                or re.search(r"[\[\]<>\x60]", notice) or _CLOSED.search(_TEMPORARY.sub("", notice))):
            continue
        prose = _prose(notice)
        if not subject.search(prose) or _denial(prose, request):
            continue
        # A temporary restriction must stay visible alongside an explicit
        # affirmative alternative. Never infer a reopening from a date.
        if _TEMPORARY.search(notice):
            tail = _TEMPORARY.split(prose)[-1]
            if not any(subject.search(part) and re.search(rf"{request.activity}(?:합니다|됩니다|한다|된다)", part)
                       for part in _BREAK.split(tail)):
                continue
        start, end = row["char_range"]
        if not _CLOSED.search(unicodedata.normalize("NFC", body[:start] + "\n" + body[end:])):
            return True
    return False


def program_entry(request, section):
    """A descriptive item with its own activity-labelled clock, not just a heading."""
    if len(section.heading_path) < 2:
        return False
    path = unicodedata.normalize("NFC", "\n".join(section.heading_path))
    name = re.sub("[^a-zA-Z가-힣]", "", path.rsplit("\n", 1)[-1])
    if (not name or re.fullmatch(rf"(?:{request.activity})?{_TIME_FIELD}", name)
            or re.search(r"[\[\]<>\x60]", path) or re.search(r"[<>\x60]", section.index_text)):
        return False
    body = _prose(section.index_text)
    context = path + "\n" + body
    if _CORRECTION.search(context) or _other_venue(context, request) or _denial(body, request):
        return False
    time = re.search(
        rf"(?m)^[ \t]*{request.activity} *{_TIME_FIELD}(?:[ \t]*[:：\n][ \t]*|[ \t]+)"
        rf"{_CLOCK}(?=[\s,，|]|$)", body,
    )
    if not time or _UNCONFIRMED_LABEL.search(body, time.start()) or _SCHEDULE_CLOSED.search(body, time.start()):
        return False
    return any(part.rstrip().endswith((".", "!", "?", "。", "！", "？")) and re.search("[가-힣]{2,}", part)
               and not _UNCONFIRMED_LABEL.search(part) for part in _BREAK.split(body[:time.start()]))
