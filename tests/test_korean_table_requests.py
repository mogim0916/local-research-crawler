"""Match annual Korean statements and questions against original table coordinates."""

from hashlib import sha256
from itertools import permutations

import pytest

from local_crawler._korean_table_grounding import _claim
from local_crawler.network import FetchResult
from local_crawler.query_intent import build_query_plan, evaluate_document_alignment, section_alignment
from local_crawler.universal_research import _apply_document_decision
from test_quotation_numeric_rows import table
from test_research_intent import exact_sections, make as make


SOURCE = "솔내 문화회관"
CLAIM = "2024년 솔내 문화회관의 성인 부문에서 ‘판화’ 항목의 체험 인원 누계는 1,280명이다"
SUPPORT = f"‘{CLAIM}’ 이 설명을 지지할 수 있는 자료만 보여 줘."
CHECK = f"“{CLAIM}” 이게 맞는지 살펴보고 집계되지 않았어도 알려주세요."
REFUTE = f"잘못된 부분을 바로잡을 증거를 찾아줘. «{CLAIM}»"
OPEN = "2024년 솔내 문화회관의 성인 부문에서 ‘판화’ 항목의 체험 인원 누계를 명 단위로 알려 줘."


def grid(head, *rows, caption=SOURCE + " 연간 누계", order=None):
    order = order or range(len(head))
    cols = "".join(f'<th scope="col">{head[j]}</th>' for j in order)
    parts = []
    for row in rows:
        cells = "".join(f'<th scope="row">{row[j]}</th>' if i == 0 else f"<td>{row[j]}</td>"
                        for i, j in enumerate(order))
        parts.append(f"<tr>{cells}</tr>")
    return (f"<table><caption><strong>{caption}</strong></caption><thead><tr>{cols}</tr></thead>"
            f"<tbody>{''.join(parts)}</tbody></table>")


HEADER = ("대상", "연도", "항목", "체험 인원 (명)", "입장 인원 (명)")
MATCH = ("성인", "2024년", "판화", "1,280", "1,302")
OTHER = (("청소년", "2024년", "판화", "1,280", "1,287"),
         ("성인", "2023년", "판화", "1,280", "1,279"), ("성인", "2024년", "서예", "1,280", "1,260"))
GOOD = grid(HEADER, *OTHER, MATCH)
BAD = GOOD.replace("1,280</td><td>1,302", "1,238</td><td>1,280")
MISSING = GOOD.replace("1,280</td><td>1,302", "미집계</td><td>1,280")


def evaluate(query, body):
    return evaluate_document_alignment({"title": SOURCE, "markdown": "# " + SOURCE + "\n\n" + body},
                                       build_query_plan(query))


@pytest.mark.parametrize("query", [
    SUPPORT, f"직접 근거만 제시해 주세요. “{CLAIM}”", f"아래 주장을 입증하는 원문이 필요해요.\n{CLAIM}.",
    f"«{CLAIM}»와 내용이 일치하는 부분만 골라줘.", f"{CLAIM}. 이 진술이 사실이라고 쓴 대목만 찾아줘.",
    f"“{CLAIM}”의 근거가 있는 부분만 발췌해 주세요.", f"‘{CLAIM}’라고 적힌 자료를 인용해 줘.",
    f"다음 주장이 맞다고 확인한 대목만 찾아줘.\n{CLAIM}.",
    f"이와 같은 뜻을 담은 원문을 찾아주세요. 『{CLAIM}』",
])
def test_plain_declarations_have_the_same_anchors_in_both_request_orders(query):
    claim = _claim(query)
    assert claim and claim.year == "2024" and claim.number == "1,280"
    assert evaluate(query, GOOD).get("table_row_key")
    bad = evaluate(query, BAD)
    assert bad["level"] not in {"medium", "strong"}
    assert bad.get("table_condition_unbound") == "value" or bad["reason"] == "table_value_mismatch"


@pytest.mark.parametrize("wrong", [
    GOOD.replace("2024년", "2021년"), GOOD.replace("성인", "유아"),
    GOOD.replace("판화", "목판화"), GOOD.replace("체험 인원", "체험 신청 인원"),
    GOOD.replace("체험 인원 (명)", "체험 인원 (팀)"),
    GOOD.replace(SOURCE, "솔내 복지회관"), GOOD.replace("연간 누계", "상반기 누계"),
    GOOD.replace("연간 누계", "하루 최다"), GOOD.replace("연간 누계", "월평균"),
    GOOD.replace("1,280</td><td>1,302", "1,280 이하</td><td>1,280"), MISSING,
    GOOD + "\n\n※ 위 표의 체험 인원 수치를 바로잡습니다. 성인 판화 인원은 1,238명입니다.",
    GOOD + "\n\n" + BAD,
])
def test_another_scope_or_a_missing_observation_is_not_an_explicit_contradiction(wrong):
    result = evaluate(SUPPORT, wrong)
    assert result["eligible"] and result["level"] == "weak"
    assert result["reason"] == "table_condition_unbound"
    assert not result["semantic_truth_verified"]
    assert section_alignment(SUPPORT, [], build_query_plan(SUPPORT), result)["level"] == "weak"
    for stance in ("supports", "contradicts"):
        decision = dict(choice="same_sense_relevant", choice_confidence=.99, score=3, score_confidence=.99,
                        request_direction="support_claim", request_direction_confidence=.99,
                        claim_stance=stance, claim_stance_confidence=.99, preview_complete=True)
        merged = _apply_document_decision(dict(result), decision, {"markdown": wrong}, build_query_plan(SUPPORT))
        assert merged["eligible"] and merged["level"] == "weak"


def test_date_metric_and_population_can_be_in_different_axes():
    annual = ("대상", "항목", "지표", "2023년 (명)", "2024년 (명)")
    wrong = ("성인", "판화", "체험 인원", "1,280", "1,238")
    right = ("성인", "판화", "체험 인원", "1,238", "1,280")
    distractor = ("유아", "판화", "체험 인원", "1,280", "1,280")
    for order in permutations((0, 1, 2, 3, 4)):
        assert evaluate(SUPPORT, grid(annual, distractor, right, order=order)).get("table_row_key")
        result = evaluate(SUPPORT, grid(annual, distractor, wrong, order=order))
        assert result["level"] in {"weak", "mismatch"}


@pytest.mark.parametrize("source", [
    grid(("항목", "집계연도", "체험 인원(명)"), ("판화", "2024", "1,280"),
         caption=SOURCE + " 연간 누계 · 성인 부문"),
    grid(("대상", "항목", "2024년", "2023년"), ("성인", "판화", "1,280", "1,238"),
         caption=SOURCE + " 연간 누계 · 체험 인원 (명)"),
    grid(("연도", "분류", "부문", "체험 인원", "단위"), ("2024", "판화", "성인", "1280.00", "명")),
])
def test_local_caption_and_column_jointly_identify_one_measure(source):
    assert evaluate(SUPPORT, source).get("table_row_key")
    assert evaluate(SUPPORT, source.replace("성인", "청소년"))["level"] == "weak"
    assert evaluate(SUPPORT, source.replace("체험 인원", "접수 인원"))["level"] == "weak"


def test_bound_support_and_answerable_other_directions_keep_their_own_row():
    for query, source in ((SUPPORT, GOOD), (CHECK, GOOD), (CHECK, BAD), (CHECK, MISSING),
                          (REFUTE, BAD), (OPEN, GOOD), (OPEN, BAD), (OPEN, MISSING)):
        result = evaluate(query, source)
        assert result["eligible"] and result.get("table_row_key"), (query, result)
        assert not result.get("table_condition_unbound")
    assert evaluate(REFUTE, GOOD)["level"] in {"weak", "mismatch"}


@pytest.mark.parametrize("query", [
    f"실제 기록과 대조해 줘. «{CLAIM}»", f"‘{CLAIM}’이 맞습니까?",
    "2024년 솔내 문화회관의 성인 판화 체험 인원 누계를 알려 주세요.",
    "2024년 솔내 문화회관의 성인 판화 체험 인원 누계는?",
])
def test_plain_record_comparisons_and_open_metric_lookups(query):
    result = evaluate(query, BAD)
    assert result["eligible"] and result.get("table_row_key"), result


def test_plain_countervalue_requires_same_conditions_and_exclusive_support():
    assert evaluate(SUPPORT, BAD)["reason"] == "table_value_mismatch"
    assert evaluate(CHECK, BAD)["eligible"]
    assert evaluate(REFUTE, BAD)["eligible"]
    assert evaluate(SUPPORT, BAD + "\n\n정정된 연간 누계는 1,280명입니다.")["level"] == "weak"
    assert evaluate(SUPPORT, BAD.replace("성인", "아동"))["reason"] == "table_condition_unbound"


def test_an_error_count_is_a_measurement_not_a_refutation_request():
    source = GOOD.replace("체험 인원 (명)", "오류 신고 (건)")
    query = SUPPORT.replace("체험 인원", "오류 신고").replace("1,280명이다", "1,280건")
    assert evaluate(query, source).get("table_row_key")


@pytest.mark.parametrize("query", [
    "‘2024년 항공 사진 기증 수량은 1,084장이다’의 직접 근거만 부탁합니다.",
    "다음 진술을 뒷받침해 줘. «2024년 항공 사진 기증 수량은 1,084장입니다.»",
    "2024년 항공 사진 기증 수량이 1084장이라고 적힌 자료를 인용해 줘.",
])
def test_sheet_counter_equivalence_keeps_its_value_and_does_not_include_boxes(query):
    def observed(value):
        return table(("연도", "항목", "기증 수량"), ("2024", "항공 사진", value), ("2025", "항공 사진", "1,084장"))
    assert evaluate(query, observed("1,084매"))["level"] in {"medium", "strong"}
    for wrong in ("1084상자", "11,084매", "1,084.4장", "1,020~1,084매"):
        assert evaluate(query, observed(wrong))["level"] in {"weak", "mismatch"}


def html_doc(source):
    return (f'<html lang="ko"><head><meta charset="utf-8"><title>{SOURCE}</title></head>'
            f"<body><article><h1>{SOURCE}</h1><p>연간 방문 통계와 체험 인원을 함께 공개합니다.</p>"
            f"{source}<p>이 표의 각 열은 별개의 항목을 집계한 결과입니다.</p></article></body></html>")


@pytest.mark.parametrize("query,source,written", [
    (SUPPORT, GOOD, "1,280"), (CHECK, BAD, "1,238"), (REFUTE, BAD, "1,238"),
    (OPEN, MISSING, "미집계"), (CHECK, MISSING, "미집계"),
])
@pytest.mark.parametrize("cap", [500, 3500])
async def test_oversized_captioned_table_keeps_the_original_observation_and_labels(
        make, query, source, written, cap):
    # Competing rows repeat the asserted value. Their years and identities differ.
    extra = "".join(f'<tr><th scope="row">성인</th><td>19{i}년</td><td>판화</td>'
                    f'<td>1,280</td><td>1,302</td></tr>' for i in range(50, 99))
    source = source.replace("</tbody>", extra + "</tbody>")
    service = make([])
    url = "https://table.example.test/annual"
    payload = html_doc(source).encode()
    service.fetcher.routes[url] = FetchResult(url, payload, "text/html;charset=utf-8", 200, {},
                                              len(payload), len(payload))
    result = await service.research_web(query, urls=[url], max_chars_per_section=cap)
    assert result["status"] == "ok" and result["pages"][0]["raw_sha256"] == sha256(payload).hexdigest()
    row, = result["sections"]
    text = row["text"]
    assert f"<td>2024년</td><td>판화</td><td>{written}</td>" in text and "성인" in text
    assert len(text) <= cap and "청소년" not in text and "2023년" not in text
    exact_sections(result, service)
    stored = service.archive.get(url, 3600)["markdown"]
    evidence = row["table_evidence"]
    assert sha256(text.encode()).hexdigest() == evidence["row_text_sha256"]
    start, end = evidence["table_char_range"]
    assert start <= row["char_range"][0] < row["char_range"][1] <= end
    labels = []
    for part in evidence["context"]:
        value = stored[slice(*part["char_range"])]
        assert part["text_sha256"] == sha256(value.encode()).hexdigest()
        if "text" in part:
            assert part["text"] == value
            labels.append(value)
    assert any(SOURCE + " 연간 누계" in label for label in labels)
    assert any("체험 인원 (명)" in label for label in labels)
    assert "table_row_context_unavailable" not in result["warnings"]
