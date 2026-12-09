"""Synthetic R4 contracts, separate from all semantic evaluation datasets."""

from local_crawler.query_intent import build_query_plan, evaluate_document_alignment, matched_query_terms


def test_repeated_topic_denials_do_not_hide_later_positive_definition():
    text = "This guide does not discuss collective action.\n" * 45
    text += "Collective action describes coordinated participation by people."
    plan = build_query_plan("collective action")
    assert matched_query_terms(text, plan) == list(plan.core_terms)
    assert evaluate_document_alignment({"title": "Guide", "markdown": text}, plan)["eligible"]


def test_repeated_homonym_headings_do_not_hide_late_prose_topic_denial():
    text = "# Collective action\n\n" * 45
    text += "This guide does not discuss collective action."
    result = evaluate_document_alignment({"title": "Guide", "markdown": text}, build_query_plan("collective action"))
    assert not result["eligible"] and result["denied_only_terms"]
