from hashlib import sha256

import pytest

from local_crawler._prose_evidence import author_lead, author_query_title
from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import build_query_plan


TITLE = "별빛연대기"
QUERY = "하늘사전에서 별빛연대기를 쓴 사람이 누구인지 알려줘."
LEAD = "『별빛연대기』는 왕실 사관 한가람이 여러 나라의 역사를 순서대로 서술한 역사서이다."


def page(url, title, heading):
    text = (f"### {heading}\n\n{LEAD}\n\n### 해설\n\n"
            "그리고 『별빛연대기』 권말에 김바다가 쓴 발문에서 당시의 출판 과정을 자세히 알 수 있다."
            "\n\n### 주석\n\n편지나 그 밖의 글을 쓸 때 쓴다.")
    return dict(url=url, title=title, markdown=text,
                devdocs={"content_sha256": sha256(text.encode()).hexdigest()})


@pytest.mark.parametrize("heading", ["내용 요약", "정의"])
def test_author_lead_keeps_weak_evidence_and_offsets(heading):
    source = page("https://example.test/book", TITLE, heading)
    rows = DevDocs(None, registry=[]).select_sections(
        [source], QUERY, max_sections=1, max_chars_per_section=500)["sections"]
    row, = rows
    start, end = row["char_range"]
    assert LEAD in row["text"] == source["markdown"][start:end]
    assert row["content_sha256"] == source["devdocs"]["content_sha256"]
    assert row["intent_alignment"]["level"] == "weak"


def test_other_page_keeps_its_slot():
    other = page("https://example.test/other", "별빛연대기 해제", "내용 요약")
    source = page("https://example.test/book", TITLE, "내용 요약")
    rows = DevDocs(None, registry=[]).select_sections(
        [other, source], QUERY, max_sections=2, max_chars_per_section=500)["sections"]
    assert [(r["url"], r["heading_path"]) for r in rows] == [
        (other["url"], ["해설"]), (source["url"], ["내용 요약"])]


@pytest.mark.parametrize("sentence", [
    "『별빛연대기』", "『다른책』은 한가람이 쓴 책이다.", "『별빛연대기』는 한가람이 쓴 책이 아니다.",
    "『별빛연대기』는 한가람이 번역한 책이다.", "『별빛연대기』는 한가람이 편집한 책이다.",
    "『별빛연대기』는 한가람이 서문을 쓴 책이다.", "“『별빛연대기』는 한가람이 쓴 책이다.”",
    "『별빛연대기』는 한가람이 강물일기를 쓴 책이다.", "『별빛연대기』의 저자는 미상이다.",
    "『별빛연대기』는 한가람이 쓴 책인가?", "『별빛연대기』는 다른 책과 비교한 결과 한가람이 쓴 책이다.",
])
def test_no_author_preference(sentence):
    assert not author_lead("### 정의\n\n" + sentence, TITLE)


def test_only_plain_authorship_request():
    assert author_query_title(build_query_plan("별빛연대기의 저자는 누구인가요?")) == TITLE
    assert author_lead("별빛연대기의 저자는 한가람이다.", TITLE)
    for query in ["별빛연대기 번역자", "별빛연대기와 강물일기의 저자 비교", "초판 별빛연대기의 저자",
                  "별빛연대기를 쓰지 않은 사람", "‘별빛연대기를 쓴 사람’ 인용"]:
        assert not author_query_title(build_query_plan(query))
    assert not author_query_title(build_query_plan(QUERY, must_include=["초판"]))
