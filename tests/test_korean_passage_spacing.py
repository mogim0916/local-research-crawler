"""Synthetic Markdown with typographic spaces in Korean compounds."""

from hashlib import sha256
import unicodedata

import pytest

from local_crawler.korean_match import auxiliary_matches, auxiliary_terms
from test_research_intent import make as make, url


@pytest.mark.parametrize("query,source", [
    ("산림복원은", "산림\u3000복원을"),
    ("AI교육", "AI\u00a0교육은"),
])
async def test_research_reopens_typographic_gap_without_changing_source(make, query, source):
    body = "# 안내\n\n" + f"2027년에는 {source} 확대하지 않는다. 예산 변동은 -10%다." * 5
    service = make([("guide", "안내", body)])
    docs = await service.query_docs(query, root_url="https://intent.example.test/", urls=[url("guide")])
    assert source in docs["sections"][0]["text"]
    result = await service.research_web(query, urls=[url("guide")])
    assert result["query"] == query
    section = result["sections"][0]
    assert source in section["text"] and "확대하지 않는다" in section["text"]
    assert body[slice(*section["char_range"])] == section["text"]
    hint = section["read_archive_hint"]
    assert hint["expected_content_sha256"] == sha256(body.encode()).hexdigest()
    assert service.read_archive(**hint)["markdown"] == section["text"]


def test_match_offsets_skip_embedded_name_and_preserve_nfd():
    target = unicodedata.normalize("NFD", "산림\u00a0복원")
    text = f"도시산림\u00a0복원과 산림\u00a0복원사. {target}을 설명한다."
    match, = auxiliary_matches(text, auxiliary_terms("산림복원"))
    assert text[match.start:match.end] == target


@pytest.mark.parametrize("query,text", [
    ("AI교육", "XAI\u00a0교육"),
    ("AI교육", "AI\u00a0교육학과"),
    ("AI교육", "AI\u00a0교육은하"),
    ("AI교육", "--AI\u00a0교육"),
    ("산림복원", "산림\u00a0\n복원"),
    ("산림복원", "산림\u00a0안 복원"),
    ("사회운동", "사회\u3000운동장"),
    ("홍길동", "홍\u3000길동"),
    ("AI교육", "AI\u00a0교육.py"),
    ("FF14", "FF\u00a014"),
    ("2027학년도", "2027\u3000학년도"),
])
def test_no_new_typographic_match_inside_words_codes_or_numbers(query, text):
    assert not auxiliary_matches(text, auxiliary_terms(query))
