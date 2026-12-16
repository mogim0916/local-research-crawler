"""An ordinary year can distinguish matching headings within one branch."""

from hashlib import sha256

import pytest

from local_crawler.devdocs import DevDocs
from local_crawler.query_intent import build_query_plan
from test_research_intent import make as make, response, url


@pytest.mark.parametrize(
    "topic,question,older,current,details",
    [
        (
            "Harbor observatory {} temperature",
            "Harbor observatory 2024 temperature",
            "The temperature was 17.9 °C.",
            "The Harbor observatory 2024 temperature was 14.6 °C.",
            "Instruments were calibrated every day and logs were archived. ",
        ),
        (
            "바다 전망대 {} 평균 기온",
            "바다 전망대 2024년 평균 기온",
            "평균 기온은 17.9 °C였습니다.",
            "바다 전망대 2024년 평균 기온은 14.6 °C였습니다.",
            "관측 장비를 점검하고 일지를 보관했습니다. ",
        ),
    ],
    ids=["English", "Korean"],
)
@pytest.mark.parametrize("reverse", [True, False])
async def test_only_requested_year_is_selected_and_reopens_at_both_budgets(
    make, topic, question, older, current, details, reverse
):
    first = f"<h2>{topic.format(2022)}</h2><p>{older}</p>"
    second = f"<h2>{topic.format(2024)}</h2><p>{current} {(details * 60)[:900]}</p>"
    body = (second + first) if reverse else (first + second)
    html = f"<html><head><title>Weather</title></head><body><article>{body}</article></body></html>"
    service = make([("weather", "Weather", "")])
    link = url("weather")
    service.fetcher.routes[link] = response("weather", html, "text/html")
    for cap in (500, 3500):
        result = await service.research_web(question, urls=[link], max_chars_per_section=cap)
        (row,) = result["sections"]
        assert row["heading_path"][-1] == topic.format(2024)
        assert current in row["text"] and older not in row["text"]
        assert row.get("quote_eligible", True)
        stored = service.read_archive(**result["pages"][0]["read_archive_hint"])["markdown"]
        assert older in stored and current in stored
        a, b = row["char_range"]
        assert row["text"] == stored[a:b] and b - a <= cap
        hint = row["read_archive_hint"]
        assert hint["expected_content_sha256"] == sha256(stored.encode()).hexdigest()
        assert service.read_archive(**hint)["markdown"][: b - a] == row["text"]


def select(source, query, **hints):
    page = dict(url=url("weather"), title="Weather", markdown=source, devdocs={})
    rows = DevDocs(None, registry=[]).select_sections(
        [page], query, plan=build_query_plan(query, **hints)
    )["sections"]
    assert all(row["text"] == source[slice(*row["char_range"])] for row in rows)
    return rows


def readings(label="River {} depth", extra=""):
    return (
        f"## {label.format(2022)}\n\nRiver depth was nine metres. {extra}\n\n"
        f"## {label.format(2024)}\n\nRiver depth was five metres."
    )


@pytest.mark.parametrize(
    "query",
    [
        "River depth",
        "Compare river depth in 2024 with the prior measurement",
        "River depth 2022 and 2024",
        "River depth 2022–2024",
        "River depth since 2022",
        "River depth excluding 2024",
        "River depth not in 2024",
        "River depth 2024년 제외",
        "River depth published in 2024",
        "River depth effective 2024",
        'River depth from "Study 2024 report"',
        "River depth from RV-2024",
        "River depth from \x602024\x60",
        "River depth 2024년 이전",
    ],
)
def test_comparisons_and_nonperiod_literals_do_not_choose_a_sibling(query):
    assert len(select(readings(), query)) == 2


@pytest.mark.parametrize(
    "label",
    [
        "River depth published in {}",
        "River depth effective {}",
        "River depth {}-05-12",
        "River depth {}년 1월 발행",
        "River depth RV-{}",
        "River depth model {}",
        "River depth ‘Run {} samples’",
        "River depth {}학년도",
    ],
)
def test_year_in_metadata_or_an_identifier_does_not_relabel_the_section(label):
    assert len(select(readings(label), "River 2024 depth")) == 2


def test_different_branches_and_single_reports_can_correct_a_date():
    source = readings().replace("## River 2024", "# Downstream\n\n## River 2024")
    assert len(select("# Upstream\n\n" + source, "River 2024 depth")) == 2
    only = "## River 2022 depth\n\nRiver depth was not surveyed in 2024."
    assert select(only, "River 2024 depth")[0]["text"] == only


@pytest.mark.parametrize(
    "extra",
    [
        "In 2024, river depth returned to normal.",
        "River depth rose from a low in 2022 to five metres in 2024.",
    ],
)
def test_a_real_retrospective_is_still_readable(extra):
    text = readings(extra=extra)
    assert len(select(text, "River 2024 depth")) == 2


def test_an_explicit_year_in_context_also_distinguishes_three_siblings():
    text = readings() + "\n\n## River 2023 depth\n\nRiver depth was seven metres."
    (row,) = select(text, "River depth", context="2023")
    assert "seven metres" in row["text"]
    assert len(select(text, "River 2024 depth", context="2023")) == 3


@pytest.mark.parametrize("extra", ["Published in 2024.", "Effective 2024.", "Code: RV-2024."])
def test_incidental_dates_do_not_rescue_the_wrong_parent(extra):
    text = readings("{}\n\n### River depth", extra)
    (row,) = select(text, "River 2024 depth")
    assert "five metres" in row["text"] and "nine metres" not in row["text"]


@pytest.mark.parametrize(
    "extra,retrospective",
    [
        ("강변 수심 보고서의 발행일은 2024년 8월이다.", False),
        ("강변 수심 자료의 코드는 강-2024이다.", False),
        ("강변 수심 통계에는 “강변 수심 2024년”이라는 제목을 넣었다.", False),
        ("2024년에 강변 수심은 5미터로 줄었다.", True),
    ],
)
def test_korean_year_suffix_and_explicit_discussion(extra, retrospective):
    text = (
        f"## 강변 수심 2022년\n\n강변 수심은 9미터였다. {extra}\n\n"
        "## 강변 수심 2024년\n\n강변 수심은 5미터였다."
    )
    rows = select(text, "강변 수심 2024")
    assert any("5미터였다" in row["text"] for row in rows)
    assert any("9미터였다" in row["text"] for row in rows) is retrospective
    assert len(select(text, "2022년과 2024년 강변 수심 비교")) == 2
