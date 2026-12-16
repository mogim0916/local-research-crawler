"""Locate independent prose without rewriting source characters or offsets."""

import re
import unicodedata

from ._navigation_evidence import pointer_subject
from .query_intent import _comparison_query, _DOCUMENT_NON_COVERAGE, _enough, _matched
from .query_polarity import KO_NOT_PUBLISHED


_TITLE = re.compile(
    r" {0,3}#{1,6}[ \t]++[^\r\n]*+(?:\r\n?|\n|$)|"
    r"[^\r\n]+\r?\n {0,3}(?:={3,}|-{3,})[ \t]*(?:\r?\n|$)"
)
_SPACE = re.compile(r"\s*")
_END = re.compile(r"[\r\n]|[.!?。！？](?=\s|$)")
_TOPIC_DISCLAIMER = re.compile(
    r"(?:(?:이|본|해당)\s*(?:글|문서|자료|안내|보고서|페이지)(?:에서는|은|는)\s+)?"
    r"(.{1,160}?)\s*(?:관한|대한|다룬|다루는|소개하는|설명하는|관련(?:된|한)?)\s*(?:보도\s*)?"
    r"(?:글|자료|문서|안내문?|주제|내용|페이지|소식|기사|보고서|공지|게시물)[이가은는도]?"
    r"\s*(?:아니다|아닙니다|아님|아니에요)"
)
_UNRELATED = re.compile(
    r"(?:(?:이|본|해당)\s*(?:글|문서|자료|기사|페이지)(?:은|는)\s+)?"
    r"(.{1,160}?)(?:와|과|에|하고)?\s+(?:관련이?\s*없는|무관한)\s*"
    r"(?:글|문서|기사|내용|자료|페이지)(?:입니다|이다|임)?"
)
_NOT_ABOUT = re.compile(
    r"this(?:\s+(?:article|document|guide|page|report|paper|post))?\s+"
    r"(?:is\s+not|isn['’]t)\s+about\s+(?!to\b)(.{1,160})"
)
_NEGATIVE_ENDING = re.compile(r"(?:습니다|는다|아요|음|다|겠습니다)?$")
_CONTRAST = re.compile(r"[,;:]|\b(?:but|however|although|whereas|instead|yet)\b")


def _notice(sentence, plan):
    if (pointer := pointer_subject(sentence)) is not None:
        return not pointer or bool(_matched(pointer, plan.core_terms, plan, normalized=True))
    if _comparison_query(plan) or _CONTRAST.search(sentence):
        return False
    # Recognise the author's declared subject only. A negated fact or a
    # disclaimer about a different topic cannot disqualify the heading.
    if sentence.startswith((">", '"', "“", "‘", "'")):
        return False
    if "아" in sentence and (explicit := _TOPIC_DISCLAIMER.fullmatch(sentence)):
        subject = explicit[1]
    elif omission := KO_NOT_PUBLISHED.fullmatch(sentence):
        subject = omission["ko"]
    elif unrelated := _UNRELATED.fullmatch(sentence):
        subject = unrelated[1]
    elif about := _NOT_ABOUT.fullmatch(sentence):
        subject = about[1]
    elif scope := _DOCUMENT_NON_COVERAGE.match(sentence):
        if not _NEGATIVE_ENDING.fullmatch(sentence[scope.end():]):
            return False
        subject = scope["ko"] or scope["en"]
    else:
        return False
    return _enough(_matched(subject, plan.core_terms, plan, normalized=True), plan)


def prose_start(text, left, right, plan):
    """Skip a heading only when the first complete sentences redirect or deny.

    A heading can otherwise be essential to an indirect answer. The caller
    still requires a local match in the remaining, contiguous source text.
    """
    if plan.navigation_requested or not plan.core_terms:
        return left
    title = _TITLE.match(text, left, right)
    cursor = _SPACE.match(text, title.end() if title else left, right).end()
    start, previous = left, None
    while cursor < right:
        # Do not decide on a partial clause, including a very long label.
        boundary = _END.search(text, cursor, min(cursor + 512, right))
        if right - cursor > 512 and (boundary is None or boundary.end() == cursor + 512):
            break
        end = boundary.start() if boundary else right
        sample = text[cursor:end].rstrip()
        if sample != previous and not _notice(unicodedata.normalize("NFC", sample).casefold(), plan):
            break
        previous = sample
        cursor = _SPACE.match(text, boundary.end() if boundary else right, right).end()
        start = cursor
    return start
