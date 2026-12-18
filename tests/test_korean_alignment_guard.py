"""Offline checks for extra Korean ranking bonuses and reference-slot promotion."""

from hashlib import sha256

import pytest

from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import build_query_plan, rank_web_candidates, select_candidates_for_read


def first_read(query, first, second):
    rows, _ = rank_web_candidates([{"title": first}, {"title": second}], build_query_plan(query))
    return select_candidates_for_read(rows, 1)[0]["provider_rank"]


@pytest.mark.parametrize("label", ["XR2-A", "XR 2.exe", "XR2별관", "XR2+", "XR2 미제공", "XR2 자료 없음"])
def test_fused_name_does_not_certify_a_partial_or_unavailable_model(label):
    question = "바다 생태 연구 센터의 XR2 관측 자료를 알려줘"
    assert first_read(question, "XR2 관측", f"관측자료 {label} | 바다생태연구센터") == 0


def test_model_spacing_and_korean_particle_preserve_the_bonus():
    question = "바다 생태 연구 센터의 XR2 관측 자료를 알려줘"
    assert first_read(question, "XR2 관측", "XR 2의 관측자료 | 바다생태연구센터") == 1


@pytest.mark.parametrize(("subject", "other"), [
    ("XR2", "XR2-A"), ("XR-2", "XR-2.exe"), ("백마강길", "백마강길축제"), ("백마강길", "새백마강길"),
])
def test_matching_year_needs_the_whole_title_subject(subject, other):
    question = f"{subject} 2025년 실태 보고서"
    prior = question.replace("2025년", "2024년")
    assert first_read(question, prior, question.replace(subject, other)) == 0
    assert first_read(question, prior, question) == 1


def test_year_bonus_accepts_a_complete_compound_but_not_an_absence_notice():
    question = "백마강길 2025년 실태 보고서"
    prior = "백마강길 2024년 실태 보고서"
    assert first_read(question, prior, "백마강길 2025년 실태 보고서 없다") == 0
    assert first_read(question, prior, "백마강길 2025년 실태보고서") == 1


def selected(excerpt, citation):
    query = "새길문화자료관에서 백마강길의 배경을 찾아줘"
    source = (
        f"## 안내사항\n\n{excerpt}\n\n"
        "강의 북쪽에 해마다 풀이 자라고 꽃이 피기 때문에 아침마다 행인들이 풍경을 구경하러 온다고 합니다.\n\n"
        f"## 참고문헌\n\n- 가람, 「{citation}」, 연구사 2001.\n\n## 주석\n\n"
        + "이곳의 자료를 쓸 때에는 저작권을 확인하고 주의를 기울여 주세요. " * 16
        + "새길문화자료관 글을 재이용할 때 주의하세요.\n"
    )
    page = {"url": "https://example.test/road", "title": "백마강길", "markdown": source,
            "devdocs": {"content_sha256": sha256(source.encode()).hexdigest()}}
    (row,) = DevDocs(None, registry=[]).select_sections(
        [page], query, max_sections=1, max_chars_per_section=3500, plan=build_query_plan(query),
    )["sections"]
    assert row["text"] == source[slice(*row["char_range"])]
    return row


@pytest.mark.parametrize("citation", ["백마강길과 그 시대의 역사 배경", "백마강길의 배경"])
@pytest.mark.parametrize("text", [
    "[백마강길](/guide)", "오류가 있습니다. 백마강길 바로가기.", "백마강길 정보가 없습니다.",
    "백마강길은 아닙니다.", "백마강길.xml 파일을 보내 주었습니다.", "강변의 백마강길축제는 도심에서 열린다.",
])
def test_unrelated_prose_cannot_supply_the_claim_for_a_lone_subject(text, citation):
    assert selected(text, citation)["heading_path"] == ["참고문헌"]


@pytest.mark.parametrize(("citation", "strength"), [
    ("백마강길과 그 시대의 역사 배경", "weak"), ("백마강길의 배경", "medium"),
])
def test_subject_link_with_a_statement_keeps_its_own_strength(citation, strength):
    row = selected("이름을 모르는 사람도 있습니다. 지역 주민들이 [백마강길](/guide)을 정비했습니다.", citation)
    assert row["heading_path"] == ["안내사항"]
    assert row["intent_alignment"]["level"] == strength


def test_a_negative_fact_is_still_a_statement_about_the_subject():
    sentence = "강을 건너는 백마강길에는 구름다리가 없습니다."
    row = selected(sentence, "백마강길과 그 시대의 역사 배경")
    assert sentence in row["text"] and row["intent_alignment"]["level"] == "weak"
