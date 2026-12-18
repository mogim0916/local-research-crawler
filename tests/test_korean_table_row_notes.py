"""A note belongs to the requested item, never the entire page or a nearby year."""

from hashlib import sha256

import pytest

from local_crawler._korean_year_table import year_table_conflict
from local_crawler.network import FetchResult
from test_research_intent import exact_sections, make as make


URL = "https://survey.example.test/report"
LABEL = "2016년 남부 양식장 출하량"
QUESTION = "어업센터 자료에서 2016년 남부 양식장의 출하량 최종 수치가 몇 톤인지 표에서 그대로 인용해 줘."
OTHER = "|2016년 북부 양식장 출하량|5톤|폐기|"


def report(note, *, label=LABEL, value="24톤"):
    return f"|지표|측정 결과|비고|\n|---|---|---|\n{OTHER}\n|{label}|{value}|{note}|"


@pytest.mark.parametrize(("note", "hold"), [
    ("중복 집계로 취소. 최종 집계값은 추후 공개", True),
    ("기존 19톤에서 24톤으로 정정 완료", False),
    ("정정 후 확정", False),
])
async def test_decision_follows_only_the_selected_item_and_keeps_the_source(make, note, hold):
    raw = (
        "<html><head><title>어업센터 출하량 조사</title></head><body><main>"
        "<h1>어업센터 출하량 조사</h1><p>양식장에서 출하한 생선의 무게를 지역별로 조사했습니다. "
        "별도 조사한 전년도 소비량 기록은 무효입니다.</p>"
        "<table><tr><th>항목</th><th>집계 결과</th><th>비고</th></tr>"
        "<tr><th>2016년 북부 양식장 출하량</th><td>5톤</td><td>폐기</td></tr>"
        f"<tr><th>{LABEL}</th><td>24톤</td><td>{note}</td></tr></table>"
        "<p>출하량은 양식장별 출하 전표와 대조하였습니다.</p></main></body></html>"
    ).encode()
    service = make([])
    service.fetcher.routes[URL] = FetchResult(URL, raw, "text/html;charset=utf-8", 200, {}, len(raw), len(raw))
    result = await service.research_web(QUESTION, urls=[URL])
    page, = result["pages"]
    row = f"| {LABEL} | 24톤 | {note} |"
    assert page["archive_saved"] and row in service.archive.get(URL, 3600)["markdown"]
    if hold:
        assert page["intent_alignment"]["reason"] == "table_status_mismatch"
        assert not result["sections"] and not result["unverified_excerpts"]
    else:
        section, = result["sections"]
        assert row in section["text"] and section["raw_sha256"] == sha256(raw).hexdigest()
        exact_sections(result, service)


@pytest.mark.parametrize(("question", "label", "value", "note"), [
    ("2014년 동부 정류장 탑승객은 몇 명이었어? 연도와 수가 있는", "2014년 동부 정류장 탑승객",
     "7,853명", "연도 정정 대상. 실제로는 2013년 통계이며 2014년 실적은 미집계"),
    ("2017년 재활용 수거량은 몇 톤인가요?", "2017년 재활용 수거량",
     "420톤", "연도 표기 오류. 실제로는 2016년 통계"),
    ("먼바다 수온계의 수심이 몇 m야? 단위가 나온", "먼바다 수온계 수심",
     "2.7 m", "단위 표기 오류로 무효. 정정값 미발표"),
    ("별내천 상류는 길이가 몇 km야?", "별내천 상류 길이",
     "3 km", "지역명 정정. 하류 자료로 확인되어 상류 기록은 무효"),
    ("2020년 분교 입학 인원이 몇 명인지", "2020년 분교 입학 인원", "25명", "폐기"),
    ("2012년 과수원 면적이 얼마인지", "2012년 과수원 면적", "105", "무효 처리"),
    ("2021년 수거 건수의 정정 후 확정값을", "2021년 수거 건수", "48건", "정정 중"),
    ("조사선 운항 거리를 m 단위로 적은", "조사선 운항 거리", "753m", "해당 기록은 철회"),
])
def test_an_explicit_invalidation_of_the_requested_measurement(question, label, value, note):
    body = report(note, label=label, value=value)
    assert year_table_conflict(question + " 표 구간을 그대로 인용해 줘.", body) == "table_status_mismatch"


@pytest.mark.parametrize(("unit", "value", "note"), [
    ("mm", "5 cm", "확정"), ("미터", "1.28km", "확정"), ("천 명", "1,203명", "확정"),
    ("킬로그램", "25kg", "단위 표기 오류"),
])
def test_verbatim_scale_of_a_named_measurement(unit, value, note):
    query = f"2019년 실측 결과가 몇 {unit}인지 표 구간을 그대로 인용해 줘."
    body = report(note, label="2019년 실측 결과", value=value)
    assert year_table_conflict(query, body) == "table_unit_mismatch"


@pytest.mark.parametrize(("field", "value", "unit", "conflict"), [
    ("측정값", "401", "cm", True),
    ("측정값 (cm)", "401", "센티미터", True),
    ("측정값 (m)", "401", "cm", False),
    ("측정값", "401m", "cm", False),
    ("측정값", "401", "미터", False),
])
def test_units_must_agree_before_comparing_the_requested_scale(field, value, unit, conflict):
    query = "고원 기지의 해발 고도가 몇 m인지 표에서 그대로 인용해 줘."
    body = f"|구분|{field}|단위|비고|\n|---|---|---|---|\n|고원 기지 해발 고도|{value}|{unit}|확정|"
    assert year_table_conflict(query, body) == ("table_unit_mismatch" if conflict else None)


@pytest.mark.parametrize("body", [
    report("북부 기록은 무효"),
    report("북부 기록이며 무효"),
    report("2014년 실적이며 무효"),
    report("전년도 기록은 무효"),
    report("무효가 아님"),
    report("무효. 정정 후 확정"),
    report("무효. 정정 후 재발표"),
    report("단위 표기 오류 수정 완료"),
    report("무효. 정정값 25톤"),
    report("무효") + "\n\n2016년 남부 양식장 출하량은 25톤으로 확정되었습니다.",
    report("무효") + "\n\n" + report("확정"),
    report("취소") + f"\n|{LABEL}|23톤|확정|",
    report("취소") + f"\n|{LABEL} (정정)|23톤|확정|",
    report("폐기", label="2015년 남부 양식장 출하량"),
    report("폐기", label="2016년 양식장 출하량"),
    report("폐기", label="2016년 출하량"),
    report("폐기", label="출하량"),
    report("폐기", label="톤"),
    report("폐기", label="최종 수치"),
    report("확정", value="23명"),
    report("폐기", value="24톤 → 23톤"),
    report("폐기").replace("비고", "이전 조사"),
])
def test_no_conflict_from_a_different_scope_or_an_alternative_value(body):
    assert year_table_conflict(QUESTION, body) is None


@pytest.mark.parametrize("query", [
    QUESTION.replace("최종 수치가 몇 톤인지", "취소된 값이 몇 톤인지"),
    QUESTION.replace("최종 수치가 몇 톤인지", "보류 여부를"),
    QUESTION.replace("몇 톤인지", "왜 바뀌었는지"),
    QUESTION.replace("최종 수치가 몇 톤인지", "정정 전 몇 톤인지"),
    QUESTION.replace("몇 톤인지", "몇 톤인지 환산해서"),
    QUESTION.replace("몇 톤인지", "몇 톤인지 북부와 비교해"),
    QUESTION.replace("남부", "북서부"),
    QUESTION.replace("남부", "남부와 북부"),
    QUESTION.replace("몇 톤인지", "몇 톤인지 몇 명인지"),
    QUESTION.replace("2016년", "2015년과 2016년"),
    QUESTION.replace("최종 수치가 몇 톤인지", ""),
    QUESTION.replace("그대로 인용해", "찾아"),
])
def test_questions_about_the_withdrawal_or_the_table_itself_are_unchanged(query):
    assert year_table_conflict(query, report("무효")) is None


@pytest.mark.parametrize("label", ["가구", "수량", "단위", "참여 가구"])
def test_a_unit_or_generic_term_is_not_the_requested_item(label):
    query = "복지관 자료에서 급식 지원 가구는 몇 가구야? 단위가 적힌 수량 표를 그대로 인용해 줘."
    body = report("무효", label=label, value="17가구")
    assert year_table_conflict(query, body) is None
