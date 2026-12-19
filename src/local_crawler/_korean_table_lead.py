"""Prefer a single related table over an institution's homepage as an unread lead."""

import re
from unicodedata import normalize
from urllib.parse import unquote, urlsplit

from ._korean_institution import _CAUTION, _GENERIC, _SEPARATOR, _SOURCE, _mentions
from ._query_scope import scope_labels
from .query_formulation import _KOREAN_REQUEST, _QUOTES


_MEASUREMENT_PREFIX = re.compile(
    r"([가-힣]+) 자료에서 ([가-힣]{2,20})의 ([가-힣]{2,20}) ([가-힣]{2,20})[은는이가]"
)


def _labels(row):
    return [part.strip() for part in _SEPARATOR.split(normalize("NFC", row.get("title") or ""))]


def _conflicting_title(text, name):
    return (_CAUTION.search(text) or _QUOTES.search(text)
            or any((other := _SOURCE.match(w)) and other[1] != name for w in re.findall("[가-힣]+", text)))


def _weak_measurement(result):
    diagnostics = result["intent_diagnostics"]
    handoff = diagnostics["caller_handoff"]
    if (handoff["evidence_counts"]["weak_sections"] != 1 or len(result["sections"]) != 1
            or len(result["pages"]) != 1 or handoff.get("omitted") or handoff.get("recovery")
            or set(handoff.get("reasons", ())) - {"partial_term_coverage"}
            or result.get("warnings") or result.get("rejected_pages") or result.get("unverified_excerpts")
            or result["limits"].get("limits_reached") != ["page_selection_limit"]):
        return None
    # Explicit context, constraints, source scopes and quotes change plan
    # clarity. Category filters also change the provider's effective query.
    plan = diagnostics.get("query_plan", {})
    route = result["routing"]
    discovery = result["discovery"]
    attempts = discovery.get("attempts", [])
    query = _KOREAN_REQUEST.sub("", result["query"]).strip()
    if (plan.get("clarity") != "multi_term" or plan.get("profile_aliases") or result.get("decision_api")
            or route["mode"] != "web_discovery" or route["sources_requested"] != ["web"] or route["scope"]
            or (route["language_hint"] or "ko").lower() not in {"ko", "ko-kr"}
            or discovery.get("completeness") != "complete" or len(attempts) != 1
            or attempts[0].get("outcome") != "ok" or attempts[0].get("retry_after_s")
            or attempts[0].get("effective_query") != query):
        return None
    query = normalize("NFC", query)
    from ._preserved_table import MEASUREMENT_QUESTION

    measurement = MEASUREMENT_QUESTION.fullmatch(query)
    request = measurement and _MEASUREMENT_PREFIX.fullmatch(measurement[1])
    if (not request or not _SOURCE.fullmatch(request[1]) or _CAUTION.search(query)
            or any(scope_labels(query)) or any(_SOURCE.match(w) for w in request.groups()[1:])):
        return None
    return request.groups()


def _related_table(row, origin, labels, text):
    url = urlsplit(row["url"])
    if (url.scheme != origin.scheme or url.netloc != origin.netloc or url.query
            or url.path in ("/", origin.path) or "//" in unquote(url.path)):
        return False
    heading, *trail = _labels(row)
    caption = normalize("NFC", row["snippet"])
    shared = set(trail) & labels
    # A common site footer is insufficient. A shared category must reappear
    # in the caption and the group being tabulated in both heading and prose.
    if (len(shared) < 2 or not shared.intersection(caption.split())
            or not heading.endswith(("량", "값", "수치", "측정치", "통계", "지표", "제원"))):
        return False
    groups = set(re.findall(r"(?<!\w)([가-힣]{2,20}) +표[Ⅰ-Ⅻ0-9]*(?!\w)", caption))
    if len(groups) != 1:
        return False
    group, = groups
    return (group not in _GENERIC and group not in shared and _mentions(text, group)
            and re.search(rf"(?<!\w){group}(?:들)?의?(?!\w)", heading))


def table_lead_index(result, home):
    """Only replace a homepage suggestion after one weak, unscoped web read."""
    if not (request := _weak_measurement(result)):
        return None
    name, subject, topic, field = request
    page, section = result["pages"][0], result["sections"][0]
    origin = urlsplit(page["url"])
    if any(f["status"] != "http_404" or urlsplit(f["url"]).netloc == origin.netloc
           for f in result["failed_urls"]):
        return None
    # The exact homepage name and institutional namespace constrain the lead.
    # They do not certify ownership, and sibling hosts cannot supply the table.
    domain = re.fullmatch(r"(?:[a-z0-9-]+\.)?([a-z0-9-]+\.(?:go|ac|re)\.kr)", origin.netloc)
    if (not domain or origin.scheme != "https" or page["requested_url"] != page["url"]
            or page["url"] != page["final_url"]
            or home["url"] not in {f"https://{domain[1]}/", f"https://www.{domain[1]}/"}
            or set(_labels(home)) not in ({name}, {name, domain[1].split(".")[0].upper()})
            or not _mentions(normalize("NFC", home["snippet"]), name)):
        return None
    text = normalize("NFC", section["text"])
    heading, *trail = _labels(page)
    labels = set(trail) - _GENERIC - {""}
    if (subject not in labels or not _mentions(heading, subject) or _conflicting_title(" ".join([heading, *trail]), name)
            or section["evidence_kind"] != "source_passages"
            or section.get("quote_omission_reason") or section.get("unconfirmed_scope") or section.get("truncated")
            or not {subject + "의", topic} <= set(page["intent_alignment"].get("positive_body_terms", ()))
            or not re.search(rf"(?<!\w){subject}의 (?:[^.!?\n]{{1,100}} )?{topic} ?{field}[은는이가과와라]?(?!\w)", text)):
        return None
    found = [i for i, row in enumerate(result["candidates"])
             if not row.get("read_attempted") and _related_table(row, origin, labels, text)]
    if len(found) != 1:
        return None
    for row in (home, result["candidates"][found[0]]):
        meta = normalize("NFC", row["title"] + "\n" + row["snippet"])
        alignment = row["intent_alignment"]
        if (row.get("title_generated") or row["source_engine"] not in {"ddgs", "searxng"}
                or _conflicting_title(meta, name)
                or not alignment["eligible"] or alignment["denied_only_terms"] or alignment["contrastive_mention"]):
            return None
    return found[0]
