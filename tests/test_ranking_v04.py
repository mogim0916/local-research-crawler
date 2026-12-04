"""v0.4 Wave 3 ranking rules (W3-1 numbers, W3-2 non-paper records, W3-3 book reviews).

The ranking-changing parts run only with CRAWLER_RANKING_V04=on until the blind measurement
gate passes; book-review annotation is metadata and is always present.
"""

import pytest
from test_scholarly import Provider, engine, work

from local_crawler.book_reviews import annotate_book_reviews, page_span
from local_crawler.config import Settings
from local_crawler.ranking import Query, compact_record, score_records
from local_crawler.scholarly import _versions_of_one_work


def rec(title, *, abstract="", cited=None, work_type="journal-article", authors=("A Author",), **extra):
    record = {"title": title, "abstract": abstract, "year": 1990, "work_type": work_type,
              "work_types": [work_type] if work_type else [], "identifiers": {}, "sources": ["openalex"],
              "authors": list(authors)}
    if cited is not None:
        record["cited_by"] = cited
    record.update(extra)
    return record


# ------------------------------------------------------------------ W3-1 numbers


def test_digit_only_terms_leave_coverage_only_with_the_flag():
    plain = Query("1919 五四运动 鲁迅")
    assert ("w", "1919") in plain.terms
    flagged = Query("1919 五四运动 鲁迅", ignore_numbers=True)
    assert flagged.terms == [("c", "五四运动"), ("c", "鲁迅")] and flagged.numbers == ["1919"]
    # Mixed tokens are words, not numbers.
    assert ("w", "covid19") in Query("covid19 2x", ignore_numbers=True).terms


def test_a_year_alone_no_longer_passes_the_topic_gate():
    pool = [rec("Food prices in Britain, 1919", cited=500), rec("鲁迅与五四运动", cited=3)]
    off = {e["record"]["title"]: e["on_topic"] for e in score_records(pool, "鲁迅 1919")}
    on = {e["record"]["title"]: e["on_topic"] for e in score_records(pool, "鲁迅 1919", v04=True)}
    assert off == {"Food prices in Britain, 1919": True, "鲁迅与五四运动": True}
    assert on == {"Food prices in Britain, 1919": False, "鲁迅与五四运动": True}


def test_number_only_query_keeps_every_record_on_topic():
    pool = [rec("Anything"), rec("Something else")]
    assert all(e["on_topic"] for e in score_records(pool, "1919", v04=True))


async def test_numbers_are_still_sent_to_sources_and_the_routing_says_so():
    provider = Provider([work("鲁迅与五四运动", doi="10.1234/a"), work("Food prices 1919", doi="10.1234/b")])
    result = await engine({"openalex": provider}, ranking_v04=True).search("鲁迅 1919", sources=["openalex"])
    assert provider.calls[0][1] == "鲁迅 1919"
    assert "number-only query terms (1919)" in result["routing"]["ranking"]
    assert [r["title"] for r in result["results"]][0] == "鲁迅与五四运动"
    off = await engine({"openalex": provider}).search("鲁迅 1919", sources=["openalex"])
    assert "number-only" not in off["routing"]["ranking"]


def test_setting_defaults_off_and_reads_the_environment(monkeypatch, tmp_path):
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv("CRAWLER_RANKING_V04", raising=False)
    assert Settings.from_env().ranking_v04 is False
    monkeypatch.setenv("CRAWLER_RANKING_V04", "on")
    assert Settings.from_env().ranking_v04 is True
    monkeypatch.setenv("CRAWLER_RANKING_V04", "maybe")
    with pytest.raises(ValueError, match="CRAWLER_RANKING_V04 must be off or on"):
        Settings.from_env()


# ------------------------------------------------------------------ W3-2 non-paper records


def non_papers():
    issue = work("Journal of Asian Studies, Volume 12, Issue 3", doi="10.1234/issue", kind="journal-issue")
    front = work("Front Matter", doi="10.1234/front", kind="journal-article")
    toc = work("Table of Contents.", doi="10.1234/toc", kind="journal-article")
    keep = work("Contents of Consciousness", doi="10.1234/consciousness", kind="journal-article",
                abstract="Asian studies of consciousness.")
    paper = work("Asian studies after 1945", doi="10.1234/paper", kind="journal-article")
    return [issue, front, toc, keep, paper]


async def test_containers_and_exact_front_matter_titles_are_excluded_with_reasons():
    result = await engine({"crossref": Provider(non_papers())}, ranking_v04=True).search(
        "asian studies", sources=["crossref"])
    kept = {r["title"] for r in result["results"]}
    assert kept == {"Contents of Consciousness", "Asian studies after 1945"}
    assert result["excluded_by_reason"] == {"container": 1, "front_matter_title": 2}
    assert result["excluded_component_count"] == 3 and result["filtered_count"] == 3
    reasons = {entry["doi"]: entry["reason"] for entry in result["excluded_components"]}
    assert "container" in reasons["10.1234/issue"] and "front/back-matter" in reasons["10.1234/front"]
    assert any("Excluded 3 non-paper record(s) (1 journal/issue/volume container, 2 front/back-matter"
               in warning for warning in result["warnings"])


async def test_without_the_flag_only_components_are_excluded_as_before():
    result = await engine({"crossref": Provider(non_papers())}).search("asian studies", sources=["crossref"])
    assert len(result["results"]) == 5
    assert result["excluded_by_reason"] == {} and result["excluded_component_count"] == 0


@pytest.mark.parametrize("title", ["Index of suspicion in sepsis", "Cover crops and soil", "Contents",
                                   "Masthead", "Editorial Board", "Back matter"])
async def test_title_rule_needs_the_whole_title(title):
    record = work(title, doi="10.1234/x", kind="journal-article")
    result = await engine({"crossref": Provider([record])}, ranking_v04=True).search("x", sources=["crossref"])
    excluded = title.casefold() in {"contents", "masthead", "editorial board", "back matter"}
    assert (result["excluded_by_reason"] == {"front_matter_title": 1}) is excluded


# ------------------------------------------------------------------ W3-3 book reviews


def test_review_carrying_the_book_title_is_flagged_but_the_book_is_not():
    book = rec("Imagined Communities: Reflections on the Origin and Spread of Nationalism",
               work_type="book", authors=("Benedict Anderson",), cited=60000)
    review = rec("Imagined communities: reflections on the origin and spread of nationalism",
                 authors=("Anthony Reid",), cited=6628, page_range="105-106", venue="Journal of Asian Studies")
    flagged = annotate_book_reviews([review, book])
    assert flagged == 1
    assert review["likely_book_review"] is True
    assert review["review_signals"] == ["same_title_book", "short_journal_item", "no_abstract"]
    assert book["likely_book_review"] is False and "review_signals" not in book


@pytest.mark.parametrize(("record", "signals"), [
    (rec("Book Review: The Making of the English Working Class", authors=("Neil Smelser",)),
     ["title_marker", "no_abstract"]),
    (rec("The Mediterranean and the Mediterranean World in the Age of Philip II", page_range="230-232",
         abstract="Paris: Armand Colin, 1949. Pp. xv, 1160. $12.50 cloth."), ["bibliographic_abstract",
                                                                              "short_journal_item"]),
    (rec("The Atlantic Slave Trade: A Census", abstract="Reviewed by Peter Duignan. A careful count."),
     None),
    (rec("書評：魯迅の文学", work_type="journal-article"), ["title_marker", "no_abstract"]),
    (rec("Anything at all", work_type="book-review", abstract="A long abstract about method."),
     ["provider_type"]),
])
def test_review_signals(record, signals):
    annotate_book_reviews([record])
    if signals is None:  # one strong signal and nothing else is not enough
        assert record["likely_book_review"] is False
    else:
        assert record["likely_book_review"] is True and record["review_signals"] == signals


@pytest.mark.parametrize("record", [
    rec("Rapid decline of a coral reef", page_range="680-682", venue="Nature"),  # short letter, no abstract
    rec("A review of working memory training", abstract="This paper reviews 87 trials (pp. 12)."),
    rec("Imagined Communities", authors=("Benedict Anderson",)),  # the author's own article version
    rec("Notes on cloth prices", abstract="Cloth sold at $3 a yard in pp. tables", work_type="book"),
])
def test_genuine_papers_and_books_are_not_flagged(record):
    pool = [record, rec("Imagined Communities", work_type="book", authors=("Benedict Anderson",))]
    annotate_book_reviews(pool)
    assert record["likely_book_review"] is False


def test_reviews_typed_as_articles_are_caught_by_a_repeated_title():
    """Shapes of a real OpenAlex search (2026-12-04): reviews typed "article", book author as co-author."""
    title = "The Making of the English Working Class"
    pool = [
        rec(title + ".", authors=("Neil J. Smelser", "E. P. Thompson"), page_range="213-213",
            abstract="Mr. Thompson has written a long book about the working class."),
        rec(title, work_type="book-review", authors=("Bernard Semmel", "E. A. Thompson.")),
        rec(title + ".", authors=("Reinhard Bendix", "E. P. Thompson"), page_range="605-605"),
        rec(title + "?", authors=("Raymond F. Currie", "R. M. Hartwell"), page_range="633-643",
            abstract="A long critical essay with its own argument."),
        rec("The re-making of the English working class?", authors=("Marc W. Steinberg",),
            page_range="173-197"),
        rec(title, work_type="book", authors=("E. P. Thompson",)),
    ]
    annotate_book_reviews(pool)
    flags = [(r["authors"][0], r["likely_book_review"]) for r in pool]
    # Currie and Hartwell's 11-page essay is a review essay of the book: two strong title signals.
    assert flags == [("Neil J. Smelser", True), ("Bernard Semmel", True), ("Reinhard Bendix", True),
                     ("Raymond F. Currie", True), ("Marc W. Steinberg", False), ("E. P. Thompson", False)]
    assert pool[0]["review_signals"] == ["same_title_book", "same_title_elsewhere", "short_journal_item"]
    assert pool[3]["review_signals"] == ["same_title_book", "same_title_elsewhere"]


def test_a_repeated_short_generic_title_is_not_a_review_signal():
    pool = [rec("Deep learning", authors=(name,), page_range="1-2") for name in ("A One", "B Two", "C Three")]
    annotate_book_reviews(pool)
    assert not any(r["likely_book_review"] for r in pool)


@pytest.mark.parametrize(("pages", "span"), [("680-685", 6), ("12", 1), ("e1234", None), ("x-ii", None),
                                             ("90-80", None), (None, None), ("105–106", 2)])
def test_page_span(pages, span):
    assert page_span(pages) == span


async def test_review_is_never_merged_with_the_reviewed_work_and_is_flagged_in_compact_output():
    preprint = work("Review of Imagined Communities", doi="10.48550/arXiv.2001.00001", year=1984,
                    authors=("Anthony Reid",), abstract="Review of a book. London: Verso, 1983. Pp. 160. $7.50.")
    preprint["work_type"] = "posted-content"
    article = work("Review of Imagined Communities", doi="10.2307/2055596", year=1984,
                   authors=("Reid, Anthony",), kind="journal-article")
    result = await engine({"openalex": Provider([preprint]), "crossref": Provider([article])}).search(
        "imagined communities", sources=["openalex", "crossref"], detail="full")
    assert len(result["results"]) == 2 and all(r["likely_book_review"] for r in result["results"])
    # The same pair without the review flag would be merged as preprint + version of record.
    left, right = (dict(r, likely_book_review=False) for r in result["results"])
    assert _versions_of_one_work(left, right)
    compact = await engine({"openalex": Provider([preprint]), "crossref": Provider([article])}).search(
        "imagined communities", sources=["openalex", "crossref"], detail="compact")
    assert all(r.get("book_review") is True for r in compact["results"])
    assert "book_review" not in compact_record(rec("A paper", likely_book_review=False))


def test_review_penalty_applies_only_with_the_flag_and_not_when_asked_for_reviews():
    book = rec("Imagined Communities: Reflections on the Origin and Spread of Nationalism",
               work_type="book", authors=("Benedict Anderson",), cited=6000)
    review = rec("Imagined Communities: Reflections on the Origin and Spread of Nationalism",
                 authors=("Anthony Reid",), cited=6628, page_range="105-106")
    pool = [review, book]
    annotate_book_reviews(pool)

    def first(query, **kwargs):
        return score_records(pool, query, **kwargs)[0]["record"]["authors"][0]

    assert first("imagined communities nationalism") == "Anthony Reid"
    assert first("imagined communities nationalism", v04=True) == "Benedict Anderson"
    assert first("imagined communities book review", v04=True) == "Anthony Reid"


def test_providers_report_page_ranges_for_the_short_item_signal():
    from local_crawler.providers.crossref import _SEARCH_FIELDS
    from local_crawler.providers.crossref import _record as crossref_record
    from local_crawler.providers.openalex import _SELECT
    from local_crawler.providers.openalex import _record as openalex_record

    assert "biblio" in _SELECT.split(",") and "page" in _SEARCH_FIELDS.split(",")
    item = {"id": "https://openalex.org/W1", "title": "T", "biblio": {"first_page": "105", "last_page": "106"}}
    assert openalex_record(item, "https://api.openalex.org/works", "now")["page_range"] == "105-106"
    single = {**item, "biblio": {"first_page": "7", "last_page": "7"}}
    assert openalex_record(single, "https://api.openalex.org/works", "now")["page_range"] == "7"
    assert "page_range" not in openalex_record({**item, "biblio": {}}, "u", "now")
    crossref = crossref_record({"DOI": "10.1234/x", "title": ["T"], "page": "230-232"}, "https://api.crossref.org")
    assert crossref["page_range"] == "230-232"
