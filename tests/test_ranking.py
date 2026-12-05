"""Pure relevance ranking and compact projection, on synthetic candidate pools."""

from __future__ import annotations

import json

from local_crawler import ranking
from local_crawler.ranking import (Query, compact_record, compact_result, estimate_tokens,
                                   score_records, stem)


def rec(title, *, abstract="", cited=None, year=2015, work_type="journal-article", ranks=None,
        order=0, **extra):
    record = {"title": title, "abstract": abstract, "year": year, "work_type": work_type,
              "work_types": [work_type] if work_type else [], "_ranks": ranks or {}, "_order": order,
              "identifiers": {}, "sources": ["crossref"], "authors": ["A Author"]}
    if cited is not None:
        record["cited_by"] = cited
    record.update(extra)
    return record


def order(records, query, **kwargs):
    return [e["record"]["title"] for e in score_records(records, query, **kwargs)]


def test_cited_on_topic_classic_beats_off_topic_arxiv_top_hit():
    query = "working memory training transfer"
    pool = [
        rec("Memory agents for reinforcement learning with transfer", ranks={"arxiv": 1}, order=0,
            abstract="We train agents with external memory.", work_type="posted-content"),
        rec("Memory kernels in nonequilibrium physics", ranks={"arxiv": 2}, order=1,
            work_type="posted-content"),
        rec("Improving fluid intelligence with training on working memory", cited=2694, year=2008,
            ranks={"openalex": 4, "crossref": 3, "openalex:classics": 1}, order=2,
            abstract="Training working memory transfers to fluid intelligence."),
        rec("Is working memory training effective? A meta-analytic review", cited=2316, year=2013,
            ranks={"openalex:classics": 2}, order=3),
    ]
    assert order(pool, query)[:2] == [
        "Improving fluid intelligence with training on working memory",
        "Is working memory training effective? A meta-analytic review"]


def test_peer_review_paratext_and_recommendation_records_are_demoted_unless_asked_for():
    pool = [
        rec("Peer Review of Staggered adoption designs", work_type="peer-review", ranks={"crossref": 1},
            order=0),
        rec("Faculty Opinions recommendation of Staggered adoption designs", ranks={"crossref": 2},
            order=1),
        rec("Table of staggered adoption designs", work_type="paratext", ranks={"crossref": 3}, order=2),
        rec("Staggered adoption designs in practice", ranks={"crossref": 4}, order=3),
    ]
    assert order(pool, "staggered adoption designs")[0] == "Staggered adoption designs in practice"
    ranked = order(pool, "staggered adoption designs")
    assert ranked.index("Peer Review of Staggered adoption designs") > 0
    assert ranked.index("Faculty Opinions recommendation of Staggered adoption designs") > 0
    asked = order(pool, "peer review of staggered adoption designs")
    assert asked[0] == "Peer Review of Staggered adoption designs"
    data = [rec("Raw data for staggered adoption designs", work_type="dataset", ranks={"openalex": 1}, order=0),
            rec("Staggered adoption designs", ranks={"openalex": 2}, order=1)]
    assert order(data, "staggered adoption designs")[0] == "Staggered adoption designs"
    assert order(data, "staggered adoption designs dataset")[0].startswith("Raw data")
    book = [rec("Book review: Staggered adoption", ranks={"crossref": 1}, order=0),
            rec("Staggered adoption", ranks={"crossref": 2}, order=1)]
    assert order(book, "staggered adoption")[0] == "Staggered adoption"


def test_zero_coverage_sorts_below_every_covered_record_even_with_citations_and_rank():
    pool = [
        rec("Completely unrelated graph theory", cited=90000, ranks={"openalex": 1}, order=0),
        rec("Spaced retrieval", abstract="Spaced practice improves retention.", cited=2,
            ranks={"crossref": 40}, order=1),
    ]
    entries = score_records(pool, "spaced practice retention")
    assert [e["record"]["title"] for e in entries] == ["Spaced retrieval", "Completely unrelated graph theory"]
    assert [e["covered"] for e in entries] == [True, False]


def test_stemming_matches_plurals_and_ing_forms_and_ignores_stopwords():
    assert stem("memories") == stem("memory") == "memory"
    assert stem("training") == stem("trained") == stem("trains") == "train"
    assert stem("differences") == stem("difference")
    query = Query("effects of the learning strategies")
    assert [v for _, v in query.terms] == [stem("effects"), stem("learning"), stem("strategies")]
    pool = [rec("Strategy effect on learner", ranks={"a": 1}), rec("Unrelated", ranks={"a": 2})]
    assert order(pool, "effects of the learning strategies")[0] == "Strategy effect on learner"


def test_exact_phrase_in_title_beats_scattered_terms():
    pool = [
        rec("Training of memory and transfer of working skills", ranks={"a": 1}, order=0),
        rec("Working memory training", ranks={"a": 2}, order=1),
    ]
    assert order(pool, "working memory training")[0] == "Working memory training"
    quoted = [rec("Memory of working deep training", ranks={"a": 1}, order=0),
              rec("A deep working memory study", ranks={"a": 2}, order=1)]
    assert order(quoted, '"working memory"')[0] == "A deep working memory study"


def test_hangul_terms_match_through_character_pairs_despite_particles():
    pool = [
        rec("영어 교육의 역사", abstract="", ranks={"kci": 1}, order=0),
        rec("한국어 형태소분석기의 성능 비교", ranks={"kci": 2}, order=1),
        rec("Unrelated English title", ranks={"kci": 3}, order=2),
    ]
    entries = score_records(pool, "한국어 형태소 분석")
    assert entries[0]["record"]["title"] == "한국어 형태소분석기의 성능 비교"
    assert entries[-1]["record"]["title"] == "Unrelated English title"
    assert entries[-1]["covered"] is False
    assert Query("한국어 형태소 분석").coverage(ranking._Text("형태소분석")) > 0
    # an exact spaced phrase beats the same words scattered through the title
    scattered = [rec("한국어 형태소 및 어휘 사용 빈도의 분석", ranks={"kci": 1}, order=0),
                 rec("어절 사전을 이용한 한국어 형태소 분석", ranks={"kci": 2}, order=1)]
    assert order(scattered, "한국어 형태소 분석")[0] == "어절 사전을 이용한 한국어 형태소 분석"


def test_citation_prior_is_log_scaled_and_missing_counts_are_neutral():
    pool = [rec("Topic study alpha", cited=10, order=0), rec("Topic study beta", cited=10000, order=1),
            rec("Topic study gamma", order=2)]
    entries = {e["record"]["title"]: e["signals"]["citation"] for e in score_records(pool, "topic study")}
    assert entries["Topic study beta"] == 1.0
    assert 0 < entries["Topic study alpha"] < 1
    assert entries["Topic study alpha"] < entries["Topic study gamma"] < entries["Topic study beta"]
    assert all(e["signals"]["citation"] == 0.0 for e in score_records([rec("x y", order=0)], "x y"))


def test_recency_only_with_year_from_or_a_recency_cue():
    pool = [rec("Deep topic old", year=2005, order=0), rec("Deep topic new", year=2025, order=1)]
    plain = score_records(pool, "deep topic", now_year=2026)
    assert all(e["signals"]["recency"] == 0 for e in plain)
    bounded = score_records(pool, "deep topic", year_from=2000, now_year=2026)
    assert [e["record"]["title"] for e in bounded] == ["Deep topic new", "Deep topic old"]
    cue = score_records(pool, "recent deep topic", now_year=2026)
    assert cue[0]["record"]["title"] == "Deep topic new"


def test_ties_keep_provider_interleave_order_and_scoring_is_deterministic():
    pool = [rec("Same words here", ranks={"crossref": 1}, order=0),
            rec("Same words here too", ranks={"pubmed": 1}, order=1),
            rec("Same words here again", ranks={"crossref": 2}, order=2)]
    first = order(pool, "same words here")
    assert first == order(list(pool), "same words here")
    assert first[0] == "Same words here"
    assert pool[0]["_order"] == 0 and "relevance" not in pool[0]  # inputs untouched


def test_agreement_between_sources_raises_rank():
    pool = [rec("Topic alpha beta", ranks={"crossref": 5}, order=0),
            rec("Topic alpha beta", ranks={"crossref": 6, "openalex": 6, "europepmc": 6}, order=1,
                year=2015)]
    entries = score_records(pool, "topic alpha beta")
    assert entries[0]["record"]["_order"] == 1


def test_describe_ranking_states_what_was_done():
    text = ranking.describe_ranking(pool=30, merged=3, versions=2, demoted=1, uncovered=4,
                                    recency=True, classics=True)
    for fragment in ("30 candidates", "citation", "most-cited", "recency", "merged 3", "2 preprint",
                     "demoted 1", "4 record(s) with no query-term match"):
        assert fragment in text


# ----------------------------------------------------------------- blended order

def picks(entries):
    return [(e["record"]["title"], e["pick"]) for e in entries]


def minor_papers(count, query_title="Spaced practice retention"):
    return [rec(f"{query_title} in cohort {i}", cited=i % 6, order=i, ranks={"crossref": i + 1},
                abstract="Spaced practice and retention were measured.") for i in range(count)]


def test_seminal_cited_on_topic_by_abstract_work_enters_top_ten_over_title_restating_minor_papers():
    seminal = rec("Distributed learning and the testing effect", cited=4200, year=2006, order=20,
                  ranks={"openalex:classics": 1},
                  abstract="Spaced practice improves long-term retention.")
    pool = [*minor_papers(20), seminal]
    # by relevance alone the seminal work is buried behind the title-restating papers ...
    relevance = [e["record"]["title"] for e in score_records(pool, "spaced practice retention")]
    assert relevance.index("Distributed learning and the testing effect") >= 10
    # ... the blend places it in the first influence slot
    blended = ranking.rank_records(pool, "spaced practice retention", limit=10)
    assert picks(blended)[1] == ("Distributed learning and the testing effect", "influence")
    assert [e["pick"] for e in blended[:4]] == ["relevance", "influence", "relevance", "relevance"]


def test_off_topic_highly_cited_work_stays_below_the_gate():
    off = rec("Deep residual learning", cited=150000, order=20, ranks={"openalex": 1},
              abstract="Image recognition with residual networks and practice datasets.")
    pool = [*minor_papers(12), off]
    blended = ranking.rank_records(pool, "spaced practice retention", limit=10)
    assert [e["record"]["title"] for e in blended].index("Deep residual learning") == len(pool) - 1
    entry = blended[-1]
    assert entry["on_topic"] is False and entry["signals"]["text_coverage"] < ranking.ON_TOPIC_MIN_COVERAGE
    assert entry["covered"] is True  # one term matched: below the gate but above zero coverage
    assert all(e["on_topic"] for e in blended[:-1])
    zero = rec("Quantum chromodynamics", cited=999999, order=21)
    last = ranking.rank_records([*pool, zero], "spaced practice retention", limit=10)
    assert [e["record"]["title"] for e in last[-2:]] == ["Deep residual learning", "Quantum chromodynamics"]


def test_recency_mode_orders_influence_by_citations_per_year():
    old = rec("Gradient boosting classics", cited=30000, year=1995, order=0, ranks={"a": 1},
              abstract="Gradient boosting for tabular models.")
    new = rec("Efficient tabular models", cited=12000, year=2024, order=1, ranks={"a": 2},
              abstract="Gradient boosting for tabular models.")
    filler = [rec(f"Gradient boosting tabular models study {i}", cited=1, year=2020, order=2 + i,
                  ranks={"a": 3 + i}) for i in range(4)]
    pool = [*filler, old, new]
    def influence(entries):
        return {e["record"]["title"]: e["signals"]["influence"] for e in entries}

    plain = influence(ranking.rank_records(pool, "gradient boosting tabular models", limit=4, now_year=2026))
    assert plain["Gradient boosting classics"] > plain["Efficient tabular models"]
    recent = influence(ranking.rank_records(pool, "gradient boosting tabular models", limit=4,
                                            year_from=1990, now_year=2026))
    assert recent["Efficient tabular models"] > recent["Gradient boosting classics"]
    cue = influence(ranking.rank_records(pool, "latest gradient boosting tabular models", limit=4,
                                         now_year=2026))
    assert cue["Efficient tabular models"] > cue["Gradient boosting classics"]
    # without a year the rate is unknown, so the record cannot take an influence slot in recency mode
    no_year = rec("Undated boosting note", cited=90000, year=None, order=9, ranks={"a": 9},
                  abstract="Gradient boosting for tabular models.")
    undated = ranking.rank_records([*pool, no_year], "gradient boosting tabular models", limit=4,
                                   year_from=1990, now_year=2026)
    assert "Undated boosting note" not in [e["record"]["title"] for e in undated if e["pick"] == "influence"]


def test_interleave_alternates_skips_duplicates_and_falls_back_to_relevance():
    # the most relevant record is also the most cited one: it is placed once, as the relevance pick
    top = rec("Topic alpha beta", cited=9000, order=0, ranks={"a": 1, "b": 1})
    others = [rec(f"Topic alpha beta variant {i}", cited=50 - i, order=1 + i, ranks={"a": 2 + i})
              for i in range(5)]
    blended = ranking.rank_records([top, *others], "topic alpha beta", limit=6)
    titles = [e["record"]["title"] for e in blended]
    assert len(titles) == len(set(titles)) == 6
    assert titles[0] == "Topic alpha beta"
    assert [e["pick"] for e in blended[:6]] == ["relevance", "influence", "relevance", "influence",
                                                 "relevance", "influence"]
    # no record reaches the citation floor: every slot is a relevance pick
    flat = ranking.rank_records([rec(f"Topic alpha beta {i}", cited=3, order=i, ranks={"a": i + 1})
                                 for i in range(4)], "topic alpha beta", limit=4)
    assert {e["pick"] for e in flat} == {"relevance"}
    # a limit larger than the pool, and limit 1, both work
    assert len(ranking.rank_records(others, "topic alpha beta", limit=50)) == 5
    assert [e["pick"] for e in ranking.rank_records(others, "topic alpha beta", limit=1)][0] == "relevance"


def test_demoted_and_unknown_citation_records_are_not_influence_candidates():
    review = rec("Peer Review of Topic alpha beta", work_type="peer-review", cited=80000, order=0,
                 ranks={"a": 1}, abstract="Topic alpha beta.")
    unknown = rec("Topic alpha beta without counts", order=1, ranks={"a": 2})
    cited = rec("Topic alpha beta classic", cited=400, order=2, ranks={"a": 3})
    blended = ranking.rank_records([review, unknown, cited], "topic alpha beta", limit=3)
    assert dict(picks(blended))["Topic alpha beta classic"] in {"influence", "relevance"}
    assert [e["pick"] for e in blended if e["record"]["title"].startswith("Peer Review")] != ["influence"]
    assert all(e["signals"]["influence"] is None for e in blended
               if e["record"]["title"] in {"Peer Review of Topic alpha beta", "Topic alpha beta without counts"})
    assert next(e for e in blended if e["record"]["title"] == "Topic alpha beta classic")["signals"]["influence"] > 0


def test_blend_is_deterministic_and_ties_keep_provider_order():
    pool = [rec(f"Same words here {i}", cited=100, order=i, ranks={"a": 1}, abstract="Same words here.")
            for i in range(6)]
    first = picks(ranking.rank_records(pool, "same words here", limit=6))
    assert first == picks(ranking.rank_records(list(reversed(pool)), "same words here", limit=6))
    assert first == picks(ranking.rank_records(list(pool), "same words here", limit=6))
    assert [t for t, _ in first] == [f"Same words here {i}" for i in range(6)]
    assert "pick" not in pool[0] and pool[0]["_order"] == 0  # input records untouched


def test_weights_no_longer_let_title_coverage_dominate_citations():
    assert ranking.WEIGHTS["title_coverage"] == 2.0 and ranking.WEIGHTS["text_coverage"] == 1.5
    assert ranking.WEIGHTS["title_phrase"] == 0.75 and ranking.WEIGHTS["citation"] == 1.5


def test_describe_ranking_names_the_blend():
    text = ranking.describe_ranking(pool=30, merged=0, versions=0, demoted=0, uncovered=1, recency=True,
                                    classics=False, below_gate=4)
    assert text.startswith("blended: relevance + influential works (on-topic only)")
    assert "citations per year" in text and "3 record(s) matching under half" in text


# ----------------------------------------------------------------- compact projection

def full_record(index):
    return {
        "title": f"A reasonably long scholarly article title about topic number {index}: methods and findings",
        "authors": ["Ada Lovelace", "Alan Turing", "Grace Hopper", "Edsger Dijkstra"],
        "year": 2015 + index % 8, "venue": "Journal of Representative Studies",
        "work_type": "journal-article", "doi": f"10.1234/example.{index}",
        "identifiers": {"doi": f"10.1234/example.{index}", "pmid": str(1000 + index),
                        "openalex": f"W{900000 + index}", "pmcid": f"PMC{index + 1}"},
        "cited_by": 100 + index, "open_access": True,
        "abstract": ("This abstract describes the sample, the design and the measured outcomes in detail. " * 12),
        "fulltext_urls": [
            {"url": "https://publisher.example/landing", "format": "landing-page", "access": "unknown",
             "source": "crossref", "content_version": "vor", "intended_application": None},
            {"url": f"https://europepmc.example/PMC{index + 1}/fullTextXML", "format": "jats_xml",
             "access": "open", "source": "europepmc", "license": "cc-by"},
            {"url": "https://repo.example/file.pdf", "format": "pdf", "access": "open", "source": "openalex"},
        ],
        "landing_url": "https://publisher.example/landing", "sources": ["crossref", "openalex"],
        "provenance": [{"source_engine": "crossref", "record_id": "x" * 80, "api_url": "https://api" + "y" * 200}] * 4,
        "identifier_aliases": {"doi": [f"10.1234/example.{index}"]}, "relevance_score": 7.123,
    }


def test_compact_record_has_decision_fields_and_one_best_fulltext_candidate():
    record = full_record(1)
    record["versions"] = [{"kind": "preprint"}, {"kind": "published"}]
    compact = compact_record(record)
    assert compact["authors"] == "Ada Lovelace; Alan Turing; Grace Hopper et al."
    assert compact["doi"] == "10.1234/example.1" and compact["pmid"] == "1001"
    assert compact["pmcid"] == "PMC2" and compact["openalex"] == "W900001"
    assert compact["cited_by"] == 101 and compact["open_access"] is True
    assert compact["fulltext_url"] == "https://europepmc.example/PMC2/fullTextXML"
    assert compact["fulltext_other"] == 2 and compact["versions"] == 2
    assert compact["venue"] == "Journal of Representative Studies"
    assert len(compact["abstract"]) <= 300 and compact["abstract"].endswith("…")
    assert compact["sources"] == ["crossref", "openalex"]
    assert "type" not in compact and "provenance" not in compact and "landing_url" not in compact
    assert compact_record({**record, "work_type": "book-chapter"})["type"] == "book-chapter"
    assert "versions" not in compact_record({**record, "versions": [{"kind": "published"}]})
    short = compact_record({"title": "T", "authors": ["Only One"], "landing_url": "https://x.example/p",
                            "identifiers": {}, "sources": ["arxiv"]})
    assert short["authors"] == "Only One" and short["url"] == "https://x.example/p"
    claim = {"publication_status_claims": [{"is_retracted": True}]}
    assert compact_record({**record, **claim})["retracted"] is True


def test_best_fulltext_prefers_open_then_structured_formats():
    record = {"fulltext_urls": [{"url": "https://a.example/x", "format": "pdf", "access": "unknown"},
                                {"url": "https://b.example/y", "format": "pdf", "access": "open"},
                                {"url": "https://c.example/z", "format": "landing-page", "access": "open"}]}
    best, others = ranking.best_fulltext(record)
    assert best["url"] == "https://b.example/y" and others == 2
    assert ranking.best_fulltext({}) == (None, 0)


def test_compact_result_stays_within_token_budget_for_ten_results():
    result = {"status": "partial", "results": [full_record(i) for i in range(10)],
              "sources": [{"source": "crossref", "status": "ok", "accepted_count": 25, "result_count": 25,
                           "attempted": True, "cache_state": "miss", "elapsed_seconds": 1.2},
                          {"source": "openalex", "status": "partial", "accepted_count": 30,
                           "configured": False, "auth_mode": "anonymous", "error": "x" * 400},
                          {"source": "pubmed", "status": "error", "accepted_count": 0,
                           "error": "boom", "error_type": "PubMedProviderError",
                           "details": {"code": "rate_limited"}}],
              "warnings": ["w" * 400] * 12,
              "routing": {"reason": "Broad default coverage.", "ranking": "fused 30 candidates."},
              "candidate_count": 80, "deduplicated_count": 5, "filtered_count": 1,
              "related_work_pairs": [{"x": "y" * 500}] * 5}
    full_tokens = estimate_tokens(result)
    compact = compact_result(result)
    assert estimate_tokens(compact) <= 2500
    assert estimate_tokens(compact) < full_tokens / 2
    assert compact["status"] == "partial"
    assert compact["sources"][2] == {"source": "pubmed", "status": "error", "count": 0, "error": "rate_limited"}
    assert compact["sources"][1] == {"source": "openalex", "status": "partial", "count": 30,
                                      "configured": False}
    assert compact["sources"][0]["attempted"] is True
    assert compact["sources"][0]["elapsed_seconds"] == 1.2
    assert compact["counts"] == {"returned": 10, "candidates": 80, "merged": 5, "filtered": 1}
    assert len(compact["warnings"]) == 8 and compact["warnings_omitted"] == 4
    assert "Broad default coverage." in compact["routing"] and "fused 30" in compact["routing"]
    assert "metadata only" in compact["note"].lower()
    assert "related_work_pairs" not in compact and "coverage" not in compact


def test_hangul_heavy_compact_output_is_estimated_per_character():
    korean = "가" * 100
    assert estimate_tokens(korean) == 100
    assert estimate_tokens("a" * 100) == 25
    record = full_record(0) | {"title": korean, "abstract": "나" * 900}
    compact = compact_record(record)
    assert len(compact["abstract"]) <= 140
    assert estimate_tokens(json.dumps(compact, ensure_ascii=False)) < 500
