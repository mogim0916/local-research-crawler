"""Regression tests for cross-lingual unconfirmed-scope fallback on Stage 2 rescued documents."""
from __future__ import annotations

import hashlib
import json

import httpx
import pytest
from test_decision_rerank import _make_service

from local_crawler import devdocs
from local_crawler._research_handoff import _section_kind
from local_crawler.query_intent import build_query_plan, evaluate_document_alignment


def _sha(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _page(url: str, title: str, markdown: str, *, final_url: str | None = None, content_kind: str = "body") -> dict:
    return {
        "url": url,
        "final_url": final_url or url,
        "title": title,
        "markdown": markdown,
        "content_kind": content_kind,
        "devdocs": {"content_sha256": _sha(markdown)},
    }


def _rescued(pages: list[dict], *, level: str = "medium", support_level: str = "moderate", score: float = 4.8) -> dict:
    return {
        page["url"]: {
            "content_sha256": page["devdocs"]["content_sha256"],
            "alignment": {
                "eligible": True,
                "level": level,
                "support_level": support_level,
                "reason": "decision_semantic_alignment",
                "score": score,
                "matched_terms": [],
                "missing_terms": [],
                "denied_only_terms": [],
                "contrastive_mention": False,
                "incidental_exclusion_mentions": 0,
            },
        }
        for page in pages
    }


def _select(pages: list[dict], query: str, *, rescued: bool = False, max_chars: int = 3500,
            precomputed: dict | None = None) -> dict:
    if precomputed is None and rescued:
        precomputed = _rescued(pages)
    return devdocs.DevDocs(None, registry=[]).select_sections(
        pages,
        query,
        max_sections=6,
        max_chars_per_section=max_chars,
        precomputed_alignments=precomputed,
    )


SCALE2_109_QUERY = "서울대 정시 교과평가 반영 비율"
SCALE2_109_DOC1 = _page(
    "https://snuguide.example.test/scale2-109/doc-1",
    "Seoul National University Jeongsi Regular Admission Subject Evaluation Weight",
    "# Seoul National University Jeongsi Regular Admission Subject Evaluation Weight\n\n"
    "Seoul National University incorporates a qualitative high school subject evaluation (교과평가) "
    "into its regular Jeongsi admission tracks. In the General Track (일반전형), Stage 1 selects 2x "
    "candidates by CSAT score 100%, and Stage 2 weights CSAT 80% plus high school subject evaluation "
    "20%; in the Regional Balance Track (지역균형전형), CSAT accounts for 60% and subject evaluation for 40%.",
)
SCALE2_109_DOC2 = _page(
    "https://koreanuniv.example.test/scale2-109/doc-2",
    "SNU High School Transcript Review Criteria in CSAT Track",
    "# SNU High School Transcript Review Criteria in CSAT Track\n\n"
    "Two independent evaluators score academic completion and performance into A, B, or C tiers using school records.",
)
SCALE2_111_QUERY = "고려대 학업우수형 면접 폐지 여부"
SCALE2_111_DOC1 = _page(
    "https://kuinfo.example.test/scale2-111/doc-1",
    "Korea University Academic Excellence Track Interview Policy Update",
    "# Korea University Academic Excellence Track Interview Policy Update\n\n"
    "In recent admission cycles, Korea University streamlined its Academic Excellence Track (학업우수전형) "
    "by eliminating the interview stage for most general departments (excluding Medicine, Nursing, and Cyber Defense), "
    "shifting to 100% document evaluation combined with CSAT minimum score requirements, while keeping interviews "
    "in the 계열적합전형 track.",
)


@pytest.mark.parametrize(
    "query,page,expected_unconfirmed",
    [
        (SCALE2_109_QUERY, SCALE2_109_DOC1, ["admission_round", "institution"]),
        (SCALE2_109_QUERY, SCALE2_109_DOC2, ["admission_round", "institution"]),
        (SCALE2_111_QUERY, SCALE2_111_DOC1, ["institution"]),
    ],
    ids=["scale2-109-doc1", "scale2-109-doc2", "scale2-111-doc1"],
)
def test_rescued_cross_lingual_docs_emit_bounded_weak_unconfirmed_scope_windows(query, page, expected_unconfirmed):
    result = _select([page], query, rescued=True)
    assert len(result["sections"]) == 1
    row = result["sections"][0]
    assert row["url"] == page["url"]
    assert row["unconfirmed_scope"] == expected_unconfirmed
    assert row["scope_evidence"] == []
    assert row["intent_alignment"]["level"] == "weak"
    assert row["text"] == page["markdown"][slice(*row["char_range"])]
    assert row["content_sha256"] == _sha(page["markdown"])
    assert len(row["text"]) <= 3500
    assert _section_kind(dict(row, evidence_kind="source_passages"), {"intent_alignment": result["alignments"][0]}) == "weak_sections"


@pytest.mark.parametrize(
    "query,page",
    [
        (SCALE2_109_QUERY, SCALE2_109_DOC1),
        (SCALE2_109_QUERY, SCALE2_109_DOC2),
        (SCALE2_111_QUERY, SCALE2_111_DOC1),
        (
            SCALE2_111_QUERY,
            _page(
                "https://unrescued.example.test/ko-missing-scope",
                "입학 전형 안내",
                "# 입학 전형 안내\n\n올해 일부 일반 학과의 평가 방식과 제출 서류 기준이 일부 조정되었습니다.",
            ),
        ),
    ],
    ids=["scale2-109-doc1-offline", "scale2-109-doc2-offline", "scale2-111-doc1-offline", "korean-missing-scope-unrescued"],
)
def test_unrescued_docs_still_return_zero_windows(query, page):
    result = _select([page], query, rescued=False)
    assert result["sections"] == []


@pytest.mark.parametrize(
    "query,page",
    [
        (
            SCALE2_111_QUERY,
            _page(
                "https://wrong-inst.example.test/yonsei",
                "연세대학교 안내",
                "# 연세대학교 안내\n\n연세대학교 학업우수전형의 면접 진행 방식과 서류 평가 절차를 상세히 안내합니다.",
            ),
        ),
        (
            SCALE2_109_QUERY,
            _page(
                "https://wrong-round.example.test/susi",
                "서울대 수시 안내",
                "# 서울대 수시 안내\n\n서울대 수시 모집에서 교과평가와 서류 심사를 병행하는 방안을 설명합니다.",
            ),
        ),
        (
            "2027학년도 서울대 정시 교과평가 반영 비율",
            _page(
                "https://wrong-year.example.test/2026",
                "2026학년도 안내",
                "# 2026학년도 안내\n\nSeoul National University explains the 2026 admission track evaluation structure in detail.",
            ),
        ),
        (
            "library v2.0 migration guide",
            _page(
                "https://docs.example.test/v1.0/migration",
                "Migration overview",
                "# Migration overview\n\nDetailed notes about upgrading configuration files and runtime defaults across releases.",
                final_url="https://docs.example.test/v1.0/migration",
            ),
        ),
        (
            "《첫번째 작품》과 《두번째 작품》 판본 비교",
            _page(
                "https://editions.example.test/other",
                "Editions overview",
                "# Editions overview\n\nThis English summary covers textual revisions and publication notes across printings.",
            ),
        ),
    ],
    ids=["same-script-institution", "same-script-round", "numeric-year-mismatch", "url-version-mismatch", "title-comparison"],
)
def test_rescued_fallback_refuses_explicit_same_script_numeric_url_or_title_mismatches(query, page):
    result = _select([page], query, rescued=True)
    assert result["sections"] == []


def test_rescued_doc_with_non_empty_scope_windows_keeps_normal_scope_evidence():
    page = _page(
        "https://ku-ko.example.test/ok",
        "고려대 학업우수형 안내",
        "# 고려대 학업우수형 면접 안내\n\n고려대 학업우수형 전형의 면접 폐지 여부와 예외 모집단위를 정리한 공식 안내입니다.",
    )
    baseline = _select([page], SCALE2_111_QUERY, rescued=False)
    rescued = _select([page], SCALE2_111_QUERY, rescued=True)
    assert len(baseline["sections"]) == 1
    assert len(rescued["sections"]) == 1
    assert rescued["sections"][0]["scope_evidence"] == baseline["sections"][0]["scope_evidence"]
    assert rescued["sections"][0]["scope_evidence"]
    assert rescued["sections"][0]["unconfirmed_scope"] == baseline["sections"][0]["unconfirmed_scope"] == []
    assert rescued["sections"][0]["char_range"] == baseline["sections"][0]["char_range"]
    assert rescued["sections"][0]["text"] == baseline["sections"][0]["text"]


def test_rescued_fallback_masks_hidden_markup_and_drops_hidden_only_docs():
    mixed = _page(
        "https://hidden.example.test/mixed",
        "Seoul National University Jeongsi Notes",
        "# Seoul National University Jeongsi Notes\n\n"
        "<div hidden>SECRET_BEFORE_TRAP</div>\n\n"
        "<nav>NAV_LINK_TRAP</nav>\n\n"
        "Seoul National University reviews academic records holistically across regular tracks. "
        "<span style=\"display:none\">SECRET_INLINE_TRAP</span>"
        "<aside>ASIDE_TRAP</aside>",
    )
    result = _select([mixed], SCALE2_109_QUERY, rescued=True)
    assert result["sections"]
    for row in result["sections"]:
        assert "SECRET_BEFORE_TRAP" not in row["text"]
        assert "SECRET_INLINE_TRAP" not in row["text"]
        assert "NAV_LINK_TRAP" not in row["text"]
        assert "ASIDE_TRAP" not in row["text"]
        assert row["text"] == mixed["markdown"][slice(*row["char_range"])]
        assert row["content_sha256"] == _sha(mixed["markdown"])
        assert row["intent_alignment"]["level"] == "weak"
        assert row["unconfirmed_scope"] == ["admission_round", "institution"]

    hidden_only = _page(
        "https://hidden.example.test/only",
        "Seoul National University Hidden Only",
        "# Seoul National University Hidden Only\n\n"
        "<div hidden>ONLY_HIDDEN_CONTENT_LONG_ENOUGH_TO_PASS_FORTY_CHARACTERS_CHECK</div>",
    )
    assert _select([hidden_only], SCALE2_109_QUERY, rescued=True)["sections"] == []


def test_rescued_fallback_respects_max_chars_and_marks_clipped_sentence_unquotable():
    long_sentence = "Seoul National University explains qualitative transcript assessment " * 20 + "across tracks."
    page = _page(
        "https://long.example.test/snu",
        "SNU Long Guide",
        "# SNU Long Guide\n\n" + long_sentence,
    )
    result = _select([page], SCALE2_109_QUERY, rescued=True, max_chars=500)
    assert len(result["sections"]) == 1
    row = result["sections"][0]
    assert len(row["text"]) <= 500
    assert row["text"] == page["markdown"][slice(*row["char_range"])]
    assert row["content_sha256"] == _sha(page["markdown"])
    assert row["intent_alignment"]["level"] == "weak"
    assert row["unconfirmed_scope"] == ["admission_round", "institution"]
    assert row["quote_eligible"] is False
    assert row["quote_omission_reason"] == "incomplete_sentence"


def test_rescued_weak_unverified_doc_stays_suppressed_by_verified_pool():
    verified = _page(
        "https://snu-ko.example.test/verified",
        "서울대 정시 교과평가 반영 비율",
        "# 서울대 정시 교과평가 반영 비율\n\n서울대 정시 전형에서 교과평가 반영 비율은 일반전형 20%, 지역균형전형 40%입니다.",
    )
    weak_en = SCALE2_109_DOC2
    plan = build_query_plan(SCALE2_109_QUERY, scoped=True)
    precomputed = {
        verified["url"]: {
            "content_sha256": verified["devdocs"]["content_sha256"],
            "alignment": evaluate_document_alignment(verified, plan),
        },
        **_rescued([weak_en], level="weak", support_level="weak_unverified", score=1.5),
    }
    result = _select([verified, weak_en], SCALE2_109_QUERY, precomputed=precomputed)
    assert [row["url"] for row in result["sections"]] == [verified["url"]]
    assert any(o["url"] == weak_en["url"] and o["reason"] == "suppressed_by_verified_pool"
               for o in result["omitted_pages"])


@pytest.mark.parametrize("stage3_prob", [0.92, 0.05, 0.0, None])
async def test_research_web_stage3_receives_and_gates_rescued_cross_lingual_candidates(tmp_path, stage3_prob):
    pages = {
        SCALE2_109_DOC1["url"]: {
            "title": SCALE2_109_DOC1["title"],
            "snippet": "English summary of SNU regular admission subject evaluation.",
            "markdown": SCALE2_109_DOC1["markdown"],
        },
        SCALE2_109_DOC2["url"]: {
            "title": SCALE2_109_DOC2["title"],
            "snippet": "SNU high school transcript review criteria in CSAT track.",
            "markdown": SCALE2_109_DOC2["markdown"],
        },
    }
    seen_stages: list[str] = []
    stage3_urls: list[str] = []

    def respond(request):
        payload = json.loads(request.content)
        data = payload["input"][1]["content"][1]["data"]
        key = next(k for k in ("candidates", "documents", "passages") if k in data)
        seen_stages.append(key)
        if key == "passages":
            stage3_urls.extend(item["url"] for item in data["passages"])
            if stage3_prob is None:
                return httpx.Response(200, json={"answers": [], "usage": {"input_tokens": 100}})
        answers = []
        for q in payload["questions"]:
            answer = {"name": q["name"], "type": q["type"]}
            if q["type"] == "score":
                answer.update(score=2.5, confidence=0.90)
            elif q["type"] == "choice":
                answer.update(choice="same_sense_relevant", confidence=0.92)
            else:
                answer.update(probability=stage3_prob)
            answers.append(answer)
        return httpx.Response(200, json={"answers": answers, "usage": {"input_tokens": 100}})

    service = _make_service(tmp_path, pages, decision_transport=respond)
    try:
        result = await service.research_web(SCALE2_109_QUERY, max_pages=2, ttl_hours=0)
    finally:
        await service.aclose()

    assert seen_stages == ["candidates", "documents", "passages"]
    assert set(stage3_urls) == {SCALE2_109_DOC1["url"], SCALE2_109_DOC2["url"]}
    handoff = result["intent_diagnostics"]["caller_handoff"]
    if stage3_prob in {0.05, 0.0}:
        assert result["sections"] == []
        assert handoff["evidence_counts"]["source_passages"] == 0
    else:
        assert {row["url"] for row in result["sections"]} == {SCALE2_109_DOC1["url"], SCALE2_109_DOC2["url"]}
        assert handoff["evidence_counts"]["source_passages"] == 0
        assert handoff["evidence_counts"]["weak_sections"] == 2
        pages_by_url = {p["url"]: p for p in result["pages"]}
        for row in result["sections"]:
            assert row["evidence_kind"] == "source_passages"
            assert _section_kind(row, pages_by_url[row["url"]]) == "weak_sections"
            assert row["intent_alignment"]["level"] == "weak"
            assert row["unconfirmed_scope"] == ["admission_round", "institution"]
            assert row["scope_evidence"] == []
            assert row["text"] == pages[row["url"]]["markdown"][slice(*row["char_range"])]
            assert row["content_sha256"] == _sha(pages[row["url"]]["markdown"])
            if stage3_prob is None and row["url"] == SCALE2_109_DOC2["url"]:
                assert row["intent_alignment"].get("decision_section_unassessed") is True
