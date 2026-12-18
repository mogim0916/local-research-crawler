"""Unread Korean metadata. All titles are synthetic."""

import pytest

from local_crawler.query_intent import (
    build_query_plan,
    rank_web_candidates,
    select_candidates_for_read,
)


@pytest.mark.parametrize(("wanted", "other"), [("C++", "C#"), ("C#", "C++"), ("F#", "F++")])
@pytest.mark.parametrize("prior", [True, False])
def test_parallel_korean_titles_disambiguate_an_explicit_symbol(wanted, other, prior):
    plan = build_query_plan(f"{wanted} 수업 교재")
    entries = [
        {"title": f"{other} 수업 교재", "source_engine": "one", "provider_local_rank": 0},
        {"title": f"{wanted[0]} 수업 교재", "source_engine": "two", "provider_local_rank": 0},
        {"title": f"{wanted} 수업 교재", "source_engine": "two", "provider_local_rank": 500},
    ]
    ranked, summary = rank_web_candidates(entries, plan, use_provider_prior=prior)
    assert ranked[0]["provider_rank"] == 2
    assert ranked[0]["provider_local_rank"] == 500
    assert summary["eligible"] == 3
    assert all(not row["intent_alignment"]["metadata_is_body_evidence"] for row in ranked)
    assert select_candidates_for_read(ranked, 1)[0]["title"] == entries[2]["title"]


@pytest.mark.parametrize(("query", "head", "other", "options"), [
    ("C++ 수업 교재", "C# 수업 교재", "C++ 수업 안내", {}),
    ("C++ 수업 교재", "C# 수업 교재", "C++ 수업 교재", {"snippet": "C# 수업 포함"}),
    ("C++ 수업 교재", "C# 수업 교재", "C++ 수업 교재", {"snippet": "미제공"}),
    ("C++ 수업 교재", "C# 수업 교재", "C++ 수업 교재", {"title_generated": True}),
    ("C++ 수업 교재", "C 수업 교재", "C++ 수업 교재", {}),
    ("C++ 수업 교재", "C# 수업 교재", "C++17 수업 교재", {}),
    ("C++ 수업 교재 비교", "C# 수업 교재 비교", "C++ 수업 교재 비교", {}),
    ("C++ 수업 교재 2025", "C# 수업 교재 2025", "C++ 수업 교재 2025", {}),
    ('"C++" 수업 교재', "C# 수업 교재", "C++ 수업 교재", {}),
    ("C++ class book", "C# class book", "C++ class book", {}),
])
def test_ambiguous_symbols_keep_provider_order(query, head, other, options):
    rows, _ = rank_web_candidates([{"title": head}, {"title": other, **options}], build_query_plan(query))
    assert select_candidates_for_read(rows, 1)[0]["provider_rank"] == 0


@pytest.mark.parametrize("label", ["XR-2", "XR-2의", "XR-20", "XR-2.1", "XR-2A", "XR-2_code", "XR-2-B"])
def test_identifier_particle_keeps_model_boundary(label):
    plan = build_query_plan("고운 도시 생태 연구소의 XR-2와 관측 자료를 찾아줘")
    rows, _ = rank_web_candidates([{"title": f"관측자료 {label} | 고운도시생태연구소"}], plan)
    assert "xr-2와" in plan.core_terms
    assert (rows[0]["meta_tier"] == "strong_meta") == (label in {"XR-2", "XR-2의"})
