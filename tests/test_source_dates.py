"""Synthetic article date fixtures; actual captured articles remain unmodified."""

import json

from lxml import html
import pytest

from local_crawler.source_dates import MAX_OBSERVATIONS, extract_source_dates


CONVERSATION = "https://theconversation.com/a-source-article-12345"
PROPUBLICA = "https://www.propublica.org/article/a-source-article"


def document(body="", head=""):
    return html.document_fromstring(f"<html><head>{head}</head><body>{body}</body></html>")


def conversation(times, extra=""):
    return (f'<article id="article" itemtype="http://schema.org/Article">'
            f'<header class="content-header-container"><div class="timestamps">{times}</div></header>'
            f'<p>Primary article text.</p>{extra}</article>')


def published(value, *, attribute="datetime"):
    return f'<time itemprop="datePublished" {attribute}="{value}">Published source label</time>'


def jsonld(value):
    return '<script type="application/ld+json">' + json.dumps(value) + "</script>"


def test_conversation_primary_publication_and_head_update_remain_separate():
    root = document(
        conversation(published("2013-07-02T20:51:41Z")),
        '<meta name="pubdate" content="20130702">'
        '<meta property="og:updated_time" content="2024-10-17T09:28:46Z">',
    )
    result = extract_source_dates(root, CONVERSATION)
    assert result["microdata_published_at"] == "2013-07-02T20:51:41+00:00"
    assert result["updated_at"] == "2024-10-17T09:28:46+00:00"
    assert result["microdata_date_provenance"]["source"] == "primary-article:datePublished"
    assert result["updated_provenance"]["source"] == "meta:og:updated_time"
    assert not result["publication_date_ambiguous"]
    assert not result["updated_date_ambiguous"]


def test_identical_datetime_and_content_attributes_are_observations_not_conflicts():
    root = document(conversation(
        '<time itemprop="datePublished" datetime="2026-11-24T19:03:28Z" '
        'content="2026-11-24T19:03:28+00:00">Published now</time>'
    ))
    result = extract_source_dates(root, CONVERSATION)
    assert result["microdata_published_at"] == "2026-11-24T19:03:28+00:00"
    assert len(result["publication_date_observations"]) == 2
    assert not result["publication_date_ambiguous"]


@pytest.mark.parametrize("wrapper", [
    "footer", "aside", "nav", 'div class="related-posts"',
    'section class="recommended"', 'div id="sidebar-dates"', 'article class="related"',
])
def test_related_footer_navigation_and_nested_article_times_are_excluded(wrapper):
    tag = wrapper.split()[0]
    extra = (f'<{wrapper}><header><div class="timestamps">'
             + published("1999-01-01T00:00:00Z") + f'</div></header></{tag}>')
    result = extract_source_dates(document(conversation(published("2026-11-24"), extra)), CONVERSATION)
    assert result["microdata_published_at"] == "2026-11-24"
    assert len(result["publication_date_observations"]) == 1
    assert not result["publication_date_ambiguous"]


def test_unscoped_body_time_and_unverified_host_do_not_become_publication_fallback():
    unscoped = document('<article id="article" itemtype="http://schema.org/Article">'
                        + published("2026-11-24") + "</article>")
    assert extract_source_dates(unscoped, CONVERSATION)["microdata_published_at"] is None
    matching_shape = document(conversation(published("2026-11-24")))
    result = extract_source_dates(matching_shape, "https://example.com/article")
    assert result["microdata_published_at"] is None
    assert result["publication_date_observations"] == []


def test_propublica_visible_pubdate_scope_has_no_itemprop_and_is_separate_from_update():
    body = ('<main id="main"><article><div class="entry-header"><div class="p-article-meta-1">'
            '<div class="p-article-meta-1__pubdate"><time datetime="2026-11-25T14:30:00-05:00">'
            'November 25</time></div></div></div><p>Primary article.</p></article></main>')
    head = ('<meta property="article:published_time" content="2026-11-25T19:30:00+00:00">'
            '<meta property="article:modified_time" content="2026-11-25T19:30:17+00:00">')
    result = extract_source_dates(document(body, head), PROPUBLICA)
    assert result["microdata_published_at"] == "2026-11-25T14:30:00-05:00"
    assert result["updated_at"] == "2026-11-25T19:30:17+00:00"
    assert result["microdata_date_provenance"]["scope"].startswith("ProPublica main#main")
    # Publication precedence against head metadata belongs to the parent extractor.
    assert result["publication_date_observations"][0]["source"] == "primary-article:datePublished"
    assert extract_source_dates(document(body), "https://www.propublica.org/donate")["microdata_published_at"] is None


def test_multiple_primary_publication_values_are_ambiguous_without_guessing():
    result = extract_source_dates(document(conversation(
        published("2026-11-24T19:03:28Z") + published("2026-11-25T19:03:28Z")
    )), CONVERSATION)
    assert result["microdata_published_at"] is None
    assert result["microdata_date_provenance"] is None
    assert result["publication_date_ambiguous"] is True
    assert len(result["publication_date_observations"]) == 2
    assert result["warnings"]


def test_equivalent_timezone_instants_are_not_publication_or_update_conflicts():
    root = document(conversation(
        published("2026-11-25T19:30:00Z") + published("2026-11-25T14:30:00-05:00")
    ), '<meta property="article:modified_time" content="2026-11-25T19:30:17Z">'
       '<meta property="og:updated_time" content="2026-11-25T14:30:17-05:00">')
    result = extract_source_dates(root, CONVERSATION)
    assert result["microdata_published_at"] == "2026-11-25T19:30:00+00:00"
    assert result["updated_at"] == "2026-11-25T19:30:17+00:00"
    assert not result["publication_date_ambiguous"]
    assert not result["updated_date_ambiguous"]


def test_conflicting_modified_metadata_is_exposed_as_ambiguous():
    head = ('<meta property="article:modified_time" content="2026-11-24T19:03:28Z">'
            '<meta property="og:updated_time" content="2026-11-25T19:03:28Z">')
    result = extract_source_dates(document(conversation(published("2026-11-23")), head), CONVERSATION)
    assert result["microdata_published_at"] == "2026-11-23"
    assert result["updated_at"] is None and result["updated_provenance"] is None
    assert result["updated_date_ambiguous"] is True
    assert {item["raw"] for item in result["update_date_observations"]} == {
        "2026-11-24T19:03:28Z", "2026-11-25T19:03:28Z",
    }


def test_primary_date_modified_is_update_only_not_publication():
    root = document(conversation('<time itemprop="dateModified" datetime="2026-11-25T19:30:17Z">Updated</time>'))
    result = extract_source_dates(root, CONVERSATION)
    assert result["microdata_published_at"] is None
    assert result["updated_at"] == "2026-11-25T19:30:17+00:00"
    assert result["updated_provenance"]["source"] == "primary-article:dateModified"


def test_jsonld_update_matches_primary_identity_and_excludes_author_and_related_article():
    graph = {"@graph": [
        {"@type": "WebPage", "@id": PROPUBLICA, "dateModified": "2026-11-25T19:30:17Z"},
        {"@type": "Article", "@id": PROPUBLICA + "#article", "dateModified": "2026-11-25T14:30:17-05:00",
         "author": {"@type": "Person", "dateModified": "2000-01-01"}},
        {"@type": "Article", "url": "https://www.propublica.org/article/different-story", "dateModified": "2001-01-01"},
        {"@type": "Article", "url": "https://unrelated.example/article/a-source-article", "dateModified": "2002-01-01"},
    ]}
    result = extract_source_dates(document(head=jsonld(graph)), PROPUBLICA)
    assert result["updated_at"] == "2026-11-25T19:30:17+00:00"
    assert len(result["update_date_observations"]) == 2
    assert not result["updated_date_ambiguous"]
    assert all(item["source"] == "json-ld:dateModified" for item in result["update_date_observations"])


def test_foreign_identity_jsonld_cannot_supply_an_update_when_primary_missing():
    data = {"@type": "Article", "url": "https://example.org/another-article", "dateModified": "2024-01-02"}
    result = extract_source_dates(document(head=jsonld(data)), PROPUBLICA)
    assert result["updated_at"] is None
    assert result["update_date_observations"] == []


def test_same_host_canonical_can_identify_primary_jsonld_but_foreign_canonical_cannot():
    canonical = "https://www.propublica.org/article/canonical-story"
    graph = {"@type": "Article", "url": canonical, "dateModified": "2026-11-25"}
    head = '<link rel="canonical" href="' + canonical + '">' + jsonld(graph)
    assert extract_source_dates(document(head=head), PROPUBLICA)["updated_at"] == "2026-11-25"
    foreign = "https://example.org/foreign-story"
    head = '<link rel="canonical" href="' + foreign + '">' + jsonld({
        "@type": "Article", "url": foreign, "dateModified": "2026-11-25",
    })
    assert extract_source_dates(document(head=head), PROPUBLICA)["updated_at"] is None


@pytest.mark.parametrize("value", ["2026", "2026-11", "2026-02-30", "yesterday", "November 24, 2026"])
def test_invalid_or_partial_dates_remain_unknown_but_observations_are_retained(value):
    root = document(conversation(published(value)), '<meta property="article:modified_time" content="' + value + '">')
    result = extract_source_dates(root, CONVERSATION)
    assert result["microdata_published_at"] is None and result["updated_at"] is None
    assert result["publication_date_observations"][0]["raw"] == value
    assert result["update_date_observations"][0]["raw"] == value
    assert not result["publication_date_observations"][0]["valid"]
    assert not result["update_date_observations"][0]["valid"]
    assert result["warnings"]


def test_invalid_observation_does_not_hide_single_valid_explicit_date():
    result = extract_source_dates(document(conversation(
        published("not-a-date") + published("2026-11-24T19:03:28Z")
    )), CONVERSATION)
    assert result["microdata_published_at"] == "2026-11-24T19:03:28+00:00"
    assert not result["publication_date_ambiguous"]
    assert result["warnings"]


def test_observations_are_bounded_and_excess_is_not_silently_selected():
    root = document(conversation(published("2026-11-24") * (MAX_OBSERVATIONS + 1)),
                    '<meta property="article:modified_time" content="2026-11-25">' * (MAX_OBSERVATIONS + 1))
    result = extract_source_dates(root, CONVERSATION)
    assert len(result["publication_date_observations"]) == MAX_OBSERVATIONS
    assert len(result["update_date_observations"]) == MAX_OBSERVATIONS
    assert result["publication_date_observations_truncated"]
    assert result["update_date_observations_truncated"]
    assert result["publication_date_ambiguous"] and result["updated_date_ambiguous"]
    assert result["microdata_published_at"] is None and result["updated_at"] is None


def test_human_labels_and_footer_years_are_not_date_candidates():
    root = document('<article><p>Published in 2026.</p></article><footer>Copyright 2026</footer>',
                    '<meta property="article:published_time" content="2026-11-24">')
    result = extract_source_dates(root, CONVERSATION)
    assert result["microdata_published_at"] is None
    assert result["updated_at"] is None
    assert result["publication_date_observations"] == []
    assert result["update_date_observations"] == []
