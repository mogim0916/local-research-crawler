"""Verbatim claims bind a named quantity and its note to one row."""

import pytest

from local_crawler._korean_year_table import year_table_conflict
from local_crawler.network import FetchResult
from test_research_intent import exact_sections, make as make


EVENT = "문화회관 자료에서 토요 낭독회가 개최 확정된 표에서 참가 인원과 비고를 그대로 인용해 줘."
VALID = "비고에 유효로 표시된 소나무 조사 개체 수 표를 그대로 인용해 줘."
FINAL = "2022년 용수 공급량이 수정 후 확정 수치로 기재된 표를 그대로 인용해 줘."
COST = "2022년 보존 비용이 백만 원 단위로 나온 표를 그대로 인용해 줘."


@pytest.mark.parametrize("cancelled", [True, False])
async def test_only_the_requested_event_can_satisfy_a_confirmation(make, cancelled):
    url = "https://hall.example.test/programs"
    target, other = ("취소", "확정") if cancelled else ("확정", "취소")
    raw = (
        "<html><head><title>문화회관 독서 행사</title></head><body><main><h1>문화회관 독서 행사</h1>"
        "<p>낭독회와 독서 토론회 참가 신청 인원입니다. 개최가 취소된 행사의 신청 인원도 남겼습니다.</p>"
        "<table><tr><th>행사명</th><th>참가인원(명)</th><th>비고</th></tr>"
        f"<tr><td>독서 토론회</td><td>11</td><td>개최 {other}</td></tr>"
        f"<tr><td>토요 낭독회</td><td>26</td><td>개최 {target}</td></tr></table>"
        "</main></body></html>"
    ).encode()
    service = make([])
    service.fetcher.routes[url] = FetchResult(url, raw, "text/html;charset=utf-8", 200, {}, len(raw), len(raw))
    result = await service.research_web(EVENT, urls=[url])
    row = f"| 토요 낭독회 | 26 | 개최 {target} |"
    assert row in service.archive.get(url, 3600)["markdown"]
    if cancelled:
        assert result["pages"][0]["intent_alignment"]["reason"] == "table_status_mismatch"
        assert not result["sections"] and not result["unverified_excerpts"]
    else:
        assert row in result["sections"][0]["text"]
        exact_sections(result, service)


TREES = "|항목|개체 수(그루)|비고|\n|---|---|---|\n|소나무|97|무효|\n|전나무|51|유효|"
WATER = "|조사연도|용수 공급량(리터)|비고|\n|---|---|---|\n|2021|91|수정 후 확정|\n|2022|74|수정 전 폐기값|"
LEDGER = "|회계연도|보존 비용(천 원)|비고|\n|---|---|---|\n|2022년|329|결산|"
PROGRAM = "|프로그램|참가 인원(명)|비고|\n|---|---|---|\n|토요 낭독회|26|개최 취소|"


@pytest.mark.parametrize(("query", "body"), [
    (VALID, TREES),
    ("비고에 유효라고 적힌 송사리 개체 수 표를 그대로 인용해 줘.",
     "|구분|개체 수(마리)|비고|\n|---|---|---|\n|송사리|16|무효 처리|"),
    (EVENT, PROGRAM),
    (FINAL, WATER),
    (FINAL, WATER.replace("수정 전 폐기값", "정정 전 무효 수치")),
    (FINAL, WATER.replace("수정 전 폐기값", "미확정")),
    ("2022년 용수 공급량이 몇 리터였나요? 표를 그대로 인용해 줘.", WATER.replace("수정 전 폐기값", "무효")),
])
def test_explicitly_opposed_status_in_the_same_row(query, body):
    assert year_table_conflict(query, body) == "table_status_mismatch"


@pytest.mark.parametrize(("query", "body"), [
    (COST, LEDGER),
    (COST, LEDGER.replace("비고", "처리 상태").replace("결산", "잠정")),
    ("2022년 보존 비용이 몇 원이었나요? 표를 그대로 인용해 줘.", LEDGER),
    (COST, LEDGER.replace("(천 원)", "").replace("329", "329천원")),
    (COST, "|연도|보존 비용|비고|단위|\n|---|---|---|---|\n|2022년|329|결산|천 원|"),
    ("2022년 용수 공급량을 mL 단위로 기록한 표를 그대로 인용해 줘.", WATER.replace("수정 전 폐기값", "확정")),
    ("소나무 개체 수를 천 그루 단위로 기록한 표를 그대로 인용해 줘.", TREES.replace("무효", "유효")),
])
def test_only_compare_written_scales_of_the_same_measure(query, body):
    assert year_table_conflict(query, body) == "table_unit_mismatch"


@pytest.mark.parametrize(("query", "body"), [
    (COST, LEDGER.replace("천 원", "백만원")),
    (COST, LEDGER.replace("천 원", "천 건")),
    (COST, LEDGER.replace("천 원", "KRW")),
    (COST, LEDGER.replace("329", "329백만 원")),
    (COST, LEDGER.replace("결산", "단위 정정. 백만 원")),
    (COST, LEDGER.replace("결산", "수정 후 3백만 원")),
    (COST.replace("보존 비용", "문화재 보존 비용"), LEDGER),
    (COST.replace("보존 비용", "보존 비용과 관리 비용"), LEDGER),
    (COST.replace("나온", "환산한"), LEDGER),
    (COST.replace("나온", "나왔는지 확인할"), LEDGER),
    (COST.replace("나온", "적혔나요?"), LEDGER),
    (COST.replace("나온 표를", "나온 표인지"), LEDGER),
    (FINAL, WATER.replace("수정 전 폐기값", "수정 전 폐기값. 수정 후 확정값 채택")),
    (FINAL, WATER.replace("수정 전 폐기값", "기존 통계는 폐기. 이번 통계는 유효")),
    (FINAL, WATER.replace("수정 전 폐기값", "전년도 자료 폐기")),
    (FINAL, WATER.replace("수정 전 폐기값", "폐기 아님")),
    (FINAL, WATER.replace("리터", "ℓ")),
    (FINAL, WATER + "\n|2022|93|확정|"),
    (FINAL, WATER + "\n\n" + LEDGER),
    (FINAL, WATER.replace("74", "74 → 96")),
    (FINAL.replace("기재된", "기재되었는지"), WATER),
    (VALID, TREES.replace("무효", "과거 무효였으나 현재 유효")),
    (VALID, TREES.replace("무효", "잠정")),
    (VALID, TREES.replace("97|무효", "97|유효").replace("51|유효", "51|무효")),
    (VALID, TREES.replace("비고", "처리 상태")),
    (VALID, TREES.replace("소나무", "적송 소나무")),
    (VALID, TREES.replace("개체 수", "조사원 수")),
    (VALID, TREES + "\n|소나무 조사|95|유효|"),
    (VALID.replace("유효로 표시된", "무효로 표시된"), TREES),
    (VALID.replace("비고에 유효로 표시된 ", ""), TREES),
    (EVENT, PROGRAM.replace("개최 취소", "예약 취소")),
    (EVENT, PROGRAM.replace("개최 취소", "개최 취소 후 재확정")),
    (EVENT, PROGRAM.replace("개최 취소", "개최 취소가 아님")),
    (EVENT, PROGRAM.replace("참가 인원", "대기 인원")),
    (EVENT, PROGRAM.replace("비고", "신청 상태")),
    (EVENT, PROGRAM.replace("비고", "집계 상태")),
    (EVENT, PROGRAM.replace("명", "명/일")),
    (EVENT, "|행사|참가 인원|정원|비고|\n|---|---|---|---|\n|토요 낭독회|26|40|개최 취소|"),
    (EVENT, PROGRAM + "\n|토요낭독회|15|개최 확정|"),
    (EVENT.replace("개최 확정된", "개최 확정인지 확인할"), PROGRAM),
    (EVENT.replace("개최 확정된", "개최 취소된"), PROGRAM),
    (EVENT.replace("토요 낭독회가", "토요 낭독회와 독서 토론회가"), PROGRAM),
    (EVENT.replace("그대로 인용해", "비교해"), PROGRAM),
])
def test_uncertain_alternative_and_counterfactual_requests_are_not_rejected(query, body):
    assert year_table_conflict(query, body) is None
