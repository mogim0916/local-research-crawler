"""Source-local Korean prose selection on synthetic, offline articles."""

from hashlib import sha256
from unicodedata import normalize

import pytest

from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import build_query_plan
from test_research_intent import make as make, url


QUERY = "여울문화대백과사전에서 서해개혁의 배경을 찾아줘"
OPENING = (
    "### 정의\n\n여러 지역이 참여한 조세 제도 개선 운동이다.\n\n"
    "### 발단\n\n해마다 공물 부담이 늘어 상인들이 항의했다.\n\n"
)
DETAIL = "관아가 거둔 운송비가 늘면서 서해개혁의 필요성이 커졌다."
BODY = (
    "### 경과 및 결과\n\n"
    + "부담을 고르게 나누자는 요구가 이어졌고 상인들은 대책을 논의하였다. " * 55
    + DETAIL
    + " 서해개혁은 세금을 지역에 맞춰 조정했다.\n\n"
    "### 의의 및 평가\n\n고을마다 달랐던 조세의 기준이 통합되었다.\n\n"
)
REFERENCES = "### 참고문헌\n\n" + "".join(
    f"- 이여름, 「서해개혁의 배경」, 기록집 제{i}호.\n" for i in range(1, 6)
)
NOTICE = (
    "\n### 주석\n\n여울문화대백과사전 항목을 인용하려면 출처를 밝혀야 합니다. "
    "여울문화대백과사전 저작권 안내를 참고하세요."
)
ARTICLE = OPENING + BODY + REFERENCES + NOTICE
OTHER = "여울문화대백과사전에서 정리한 서해개혁의 배경에는 세금 문제가 있었다."


def page(markdown, *, title="서해개혁"):
    return {
        "url": url("article"),
        "title": title,
        "markdown": markdown,
        "devdocs": {"content_sha256": sha256(markdown.encode()).hexdigest()},
    }


def select(text, question=QUERY, *, limit=1, size=500, **hints):
    result = DevDocs(None, registry=[]).select_sections(
        [page(text)],
        question,
        max_sections=limit,
        max_chars_per_section=size,
        plan=build_query_plan(question, **hints),
    )
    for row in result["sections"]:
        left, right = row["char_range"]
        assert row["text"] == text[left:right] and 0 < right - left <= size
        assert row["content_sha256"] == sha256(text.encode()).hexdigest()
    assert len(result["sections"]) <= limit
    return result["sections"]


@pytest.mark.parametrize("form", ["NFC", "NFD"])
@pytest.mark.parametrize("size", [500, 3500])
def test_body_keeps_its_own_evidence_and_position_when_notes_score_higher(form, size):
    source = normalize(form, ARTICLE)
    first, second = select(source, normalize(form, QUERY), limit=2, size=size)
    assert first["heading_path"] == [normalize(form, "경과 및 결과")]
    assert normalize(form, DETAIL) in first["text"]
    assert first["matched_terms"] == ["서해개혁의"]
    assert first.get("quote_eligible", True)
    assert second["heading_path"] == [normalize(form, "참고문헌")]
    assert second["score"] > first["score"]
    assert select(source, normalize(form, QUERY), size=size) == [first]


def test_references_stay_available_and_an_unmatched_opening_never_gains_a_slot():
    with_body = select(ARTICLE, limit=6, must_include=["서해개혁"])
    without_body = select(OPENING + REFERENCES + NOTICE, limit=6)
    assert [s["heading_path"] for s in with_body] == [["경과 및 결과"], ["참고문헌"], ["주석"]]
    assert [s["heading_path"] for s in without_body] == [["참고문헌"], ["주석"]]


@pytest.mark.parametrize("limit", [2, 3])
async def test_research_reopens_the_actual_passage_without_displacing_another_page(make, limit):
    source = "# 서해개혁\n\n" + ARTICLE
    service = make(
        [
            ("article", "서해개혁", source),
            ("other", "배경", "# 소식\n\n" + OTHER),
        ]
    )
    result = await service.research_web(QUERY, max_sections=limit, max_chars_per_section=500)
    assert {s["url"] for s in result["sections"]} == {url("article"), url("other")}
    article = [s for s in result["sections"] if s["url"] == url("article")]
    answer = article[0]
    assert DETAIL in answer["text"] and answer["heading_path"] == ["서해개혁", "경과 및 결과"]
    assert answer["evidence_kind"] == "source_passages" and answer.get("quote_eligible", True)
    assert len(result["sections"]) <= limit
    assert answer["text"] == source[slice(*answer["char_range"])]
    hint = answer["read_archive_hint"]
    assert hint["expected_content_sha256"] == sha256(source.encode()).hexdigest()
    assert service.read_archive(**hint)["markdown"] == answer["text"]
    assert all("발단" not in row["heading_path"] for row in article)


@pytest.mark.parametrize(
    "label", ["참고 문헌", "문헌 목록", "인용 문헌", "참고 자료", "주석", "각주", "저작권 안내"]
)
def test_only_an_ordinary_question_prefers_prose_to_bibliography_or_citation_instructions(label):
    note = f"### {label}\n\n" + (f"서해개혁의 배경을 인용하는 방법과 {label} 안내. " * 5)
    source = OPENING + BODY + note
    assert DETAIL in select(source, "서해개혁의 배경을 찾아줘")[0]["text"]
    explicit = f"서해개혁의 배경을 다룬 {label}"
    assert select(source, explicit)[0]["heading_path"] == [label]


@pytest.mark.parametrize(
    "hints",
    [
        {"context": "인용 방법"},
        {"must_include": ["저작권"]},
        {"must_include": ["기록집"]},
        {"exclude_terms": ["운송비"]},
    ],
)
def test_context_and_constraints_apply_before_moving_a_passage(hints):
    assert select(ARTICLE, **hints)[0]["heading_path"] == ["참고문헌"]


def test_visible_topic_link_beside_a_quoted_work_still_supports_the_prose():
    question = "포구나무 단풍 시기"
    source = (
        "## 관측 기록\n\n《숲 메모》에 따르면 [포구나무](/tree)는 늦가을에 잎이 붉어진다.\n\n"
        "## 참고문헌\n\n" + "「포구나무 단풍 시기」, 하늬 저.\n" * 5
    )
    result = DevDocs(None, registry=[]).select_sections(
        [page(source, title="포구나무")],
        question,
        max_sections=1,
    )
    (answer,) = result["sections"]
    assert "늦가을" in answer["text"]
    assert answer["text"] == source[slice(*answer["char_range"])]


def test_an_authored_footnote_without_a_citation_notice_keeps_its_rank():
    note = "### 각주\n\n서해개혁의 배경에는 운송비 인상이 있었다."
    source = OPENING + BODY + note
    assert select(source, "서해개혁의 배경을 찾아줘")[0]["heading_path"] == ["각주"]


@pytest.mark.parametrize(
    "unrelated",
    [
        "서해의 물고기를 조사한 보고서이다.",
        "여울문화대백과사전은 개편 이후에 메뉴를 통합하였다.",
        "산골의 겨울 풍경을 배경으로 이야기가 펼쳐진다.",
        "『서해개혁』은 책 제목이다.",
        "해당 기록은 <code>서해개혁</code>으로 구분한다.",
        "안내문이 변경되었습니다. <aside>서해개혁</aside>",
        "서해개혁의 배경은 자료실에서 확인하세요.",
        "이 문서는 서해개혁을 다루지 않습니다.",
        "> 서해개혁의 필요성이 커졌다고 전해진다.",
        "~~~\n서해개혁에 관한 기록이다.\n~~~",
        "| 항목 | 값 |\n| --- | --- |\n| 서해개혁 | 3건 |",
        "서해개혁은 " + "도시의 상인들과 함께 " * 100 + "추진되었다.",
    ],
)
def test_no_substitution_for_missing_protected_or_incomplete_prose(unrelated):
    source = OPENING + "### 추가 설명\n\n" + unrelated + "\n\n" + REFERENCES + NOTICE
    assert select(source)[0]["heading_path"] == ["참고문헌"]


def test_heading_alone_cannot_promote_an_unrelated_paragraph_or_rescue_a_rejected_page():
    source = OPENING + "### 서해개혁\n\n해마다 새로운 꽃이 피었다.\n\n" + REFERENCES + NOTICE
    assert select(source)[0]["heading_path"] == ["참고문헌"]
    assert not select(ARTICLE, must_include=["미확인항목"])


def weak_article(repetitions=1):
    body = BODY.replace("서해개혁은 세금을 지역에 맞춰 조정했다.", "이곳이 항구에 더 가깝다.")
    body += (
        "### 기념 기록\n\n시민이 지금도 서해개혁을 기억한다. 당시 여러 지역의 대표들이 "
        "산골 고을까지 다니며 의견을 모아 함께 뜻을 나눈 것이 후대에 알려졌다.\n\n"
    )
    bibliography = (
        "### 참고문헌\n\n" + "- 이여름, 「서해개혁과 그 시대의 기록 배경」, 세계사 2001.\n" * repetitions
        + "\n### 주석\n\n" + "본문을 인용할 경우 해당 글의 작성자를 소개하고 출처를 명시하세요. " * 16
        + "여울문화대백과사전 글을 재이용할 때 주의하세요.\n"
    )
    return OPENING + body + bibliography


@pytest.mark.parametrize("extra", [0, 10])
def test_weak_prose_can_use_a_weak_reference_slot_without_changing_its_evidence_level(extra):
    filler = "### 날씨 기록\n\n" + "맑은 날씨에 구름이 끼어 보였다. " * 28 + "\n\n"
    article = filler * extra + weak_article(3 if extra else 1)
    rows = select(article, limit=2, size=3500)
    assert {s["heading_path"][-1] for s in rows} == {"기념 기록", "경과 및 결과"}
    assert all(s["intent_alignment"]["level"] == "weak" for s in rows)
    assert any(DETAIL in s["text"] for s in rows)
    expanded = select(article, limit=6, size=3500)
    assert [s["heading_path"][-1] for s in expanded[2:]] == ["참고문헌", "주석"]
    assert all(s["text"] == article[slice(*s["char_range"])] for s in expanded)
    assert select(article, "서해개혁 배경에 대한 참고문헌")[0]["heading_path"] == ["참고문헌"]


def test_repeated_titles_do_not_set_the_prose_floor_or_buy_another_sources_slot():
    article = page(weak_article(3))
    other = page(
        "### 소식\n\n당시 서해개혁에 참여한 사람들이 기록한 사회 변화의 배경을 설명합니다. "
        + "새 기록을 살펴보세요. " * 35 + "\n\n### 정보\n\n여울문화대백과사전 자료를 활용했습니다.\n\n"
        + ("### 기록\n\n" + "맑은 날씨에 구름이 끼어 보였다. " * 28 + "\n\n") * 10
    )
    other["url"] = url("other")
    rows = DevDocs(None, registry=[]).select_sections(
        [article, other], QUERY, max_sections=3, max_chars_per_section=3500, plan=build_query_plan(QUERY),
    )["sections"]
    assert [(s["url"], s["heading_path"][-1]) for s in rows] == [
        (article["url"], "기념 기록"), (other["url"], "소식"), (article["url"], "경과 및 결과")
    ]
    assert rows[2]["intent_alignment"]["level"] == "weak"
    assert DETAIL in rows[2]["text"]
    assert rows[2]["text"] == article["markdown"][slice(*rows[2]["char_range"])]


def test_english_question_keeps_lexical_order():
    text = (
        "## Details\n\nThe harbor reform raised transport costs.\n\n"
        "## 참고문헌\n\n" + "Harbor reform transport costs. " * 5
    )
    assert select(text, "harbor reform transport costs")[0]["heading_path"] == ["참고문헌"]


def test_scoped_comparison_still_covers_each_year():
    editions = (
        "## 2030학년도\n\n### 참고문헌\n\n수강료 연간 5만원.\n\n"
        "## 2031학년도\n\n### 본문\n\n수강료 연간 7만원."
    )
    rows = select(editions, "2030학년도와 2031학년도 수강료 비교", limit=2)
    assert {
        item["value"]
        for row in rows
        for item in row["scope_evidence"]
        if item["kind"] == "academic_year"
    } == {"2030", "2031"}


def test_an_extra_korean_particle_match_cannot_bypass_clipped_heading_safeguards():
    question = "River Meadow council이 분수대 설치를 결정했나요?"
    head = "# River Meadow 공고\n\n"
    body = (
        "River Meadow council, " + "after reviewing the proposal, " * 25 + "delayed the fountain."
    )
    (lead,) = select(head + body, question)
    assert "council이" in lead["matched_terms"]
    assert not lead["quote_eligible"] and lead["quote_omission_reason"] == "incomplete_sentence"
    assert (head + body)[slice(*lead["sentence_char_range"])] == body
    assert not select(head + body, question, must_include=["공고"])
    assert not select(head + body, question, exclude_terms=["fountain"])
    assert not select(head + "<aside>" + body + "</aside>", question)
    (whole,) = select(head + body, question, size=3500)
    assert whole.get("quote_eligible", True) and whole["text"] == head + body
