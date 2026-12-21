# 한국어 원문 근거 검증 인계 명세

2026-12-18 KST · [작업 지침](../../AGENTS.md) → [현재 상태](../CURRENT_STATE.md) → 이 문서 순으로 읽는다. 이전 대화나 운영 보관함 없이 시작할 수 있다.

**다음 개발의 첫 과제는 반박을 요청한 질문에서 정정 문장을 되찾는 것이다.** 같은 원문을 긍정 주장의 인용으로 요청하면 오인용을 막아야 한다. 아래 `g26`과 `g2`를 먼저 재현한다. 검색 순위, 실제 원문 확보, 인용 가능한 구간, 주장을 뒷받침하는지는 각각 따로 확인한다.

## 어느 버전을 열어야 하나

- 이 변경은 [선행 PR #16](https://github.com/mogim0916/local-research-crawler/pull/16)의 `codex/public-research-coverage-20261216` (`8ef971e`) 위에 쌓았다. 작업 브랜치는 `codex/korean-web-reliability-20261218`이다. 검토 시점에는 두 브랜치의 차이를 본다. #16을 먼저 병합한 뒤 대상 브랜치와 변경 목록을 재확인한다. 특히 squash 병합 뒤에는 #16의 변경이 다시 포함되는지 확인한다.
- 아래 기준은 제품 [`5114ecb`](https://github.com/mogim0916/local-research-crawler/commit/5114ecb7674b503e9e41858a466c068d01c3d08e)와 [재생기 `e4e7a48`](https://github.com/mogim0916/local-research-crawler/commit/e4e7a48553b88eb20212e23278884bbb1c0566ff)을 함께 갖춘 시점이다. 새 사본에서 `git rev-parse HEAD:src`가 `a7c02e79327ec543a23322efa1bccfd5631523b0`이면 제품 소스가 같다. 값이 다르면 현재 커밋과 기준의 차이부터 확인한다.
- 새 환경에서는 아래처럼 원격 브랜치를 가져온다. 이미 해당 작업 사본에 있다면 첫 두 줄은 생략한다. 브랜치 정리 후에는 PR의 커밋 목록에서 기준을 찾는다.

~~~powershell
git fetch origin codex/korean-web-reliability-20261218
git switch --detach FETCH_HEAD
git status --short --branch
git rev-parse HEAD HEAD:src
~~~

## 외부 요청 없이 재현하기

저장소 루트에서 운영 `.env`가 없는 사본과 Python 3.12 가상 환경을 쓴다. 최초 의존성 설치 `python -m pip install -e ".[dev]"`에는 패키지 다운로드가 필요할 수 있다. 설치 후 아래 명령은 합성 자료와 임시 보관함을 사용한다. 개발을 시작할 때는 확인한 기준에서 새 브랜치를 만든다.

Windows에서는 전체 pytest 검사에 기본 임시 폴더나 짧은 새 경로를 쓴다. 긴 `--basetemp` 밑에서 합성 캡처 파일 경로가 260자를 넘으면 `test_archive_bundle.py`의 테스트 준비 단계에서 `FileNotFoundError`가 날 수 있다.

~~~powershell
python -m pytest -q tests/test_eval_korean_quotations.py tests/test_stress_public_reading.py
python scripts/stress_public_reading.py --rounds 12
python scripts/eval_korean_quotations.py --suite v1
$out = Join-Path ([IO.Path]::GetTempPath()) ("ko-quotes-" + [guid]::NewGuid() + ".json")
python scripts/eval_korean_quotations.py --suite v2 --output $out
$report = Get-Content -LiteralPath $out -Encoding utf8 -Raw | ConvertFrom-Json
$g = $report.runs | Where-Object { $_.suite -eq 'G' -and $_.cap -eq 500 }
$g.summary
$g.failures
$g.rows | Where-Object { $_.id -in 'g1','g2','g14','g17','g18','g20','g26' } |
    Format-Table id,expected,matched,withheld,alignment,sections,next_action
$cases = Get-Content docs/benchmarks/korean-quotations-v2/G.json -Encoding utf8 -Raw | ConvertFrom-Json
$cases | Where-Object id -eq 'g26' | Format-List query,html,expected,must_include,reason
~~~

`--output`은 기존 파일을 덮어쓰지 않는다. **종료 코드 0은 재생이 끝났다는 뜻이다.** 채점 누락은 v2의 `runs[].failures`와 `rows`에서 확인한다. `cap`을 3500으로 바꿔 같은 사례를 확인한다. 원문이나 표 머리글 범위가 다르거나, 해시가 바뀌거나, 입력 문서를 읽지 못하면 채점 자체가 실패한다.

| 고정 자료 | 필요한 문구가 한 구간에 있음 | 혼동 문구가 노출되지 않음 | 해석 |
| --- | ---: | ---: | --- |
| [v1 ko·b·c](../benchmarks/korean-quotations-v1.json) | 30/30 | 30/30 | 개발용 60건, 정확한 문자열 비교 |
| [v2 D](../benchmarks/korean-quotations-v2/D.json) | 18/18 | 11/18 | 나머지 7건은 취소·미정·참가 불가 등 반대 정보의 가치도 검토 |
| [v2 E](../benchmarks/korean-quotations-v2/E.json) | 12/12 | 12/12 | 첫 평가 후 개발에 사용 |
| [v2 F](../benchmarks/korean-quotations-v2/F.json) | 18/18 | 12/12 | 첫 평가 후 개발에 사용 |
| [v2 G](../benchmarks/korean-quotations-v2/G.json) | 23/24 | 1/12 | 제품 확정 뒤 처음 채점했고 이제는 회귀 검사 자료 |

500자와 3,500자에서 결과는 같았다. 두 길이는 같은 문항의 반복이다. v2의 126건은 검색을 거치지 않고 `.test` 주소 하나씩을 읽는다. [재생기](../../scripts/eval_korean_quotations.py)는 기대 문구의 공백만 무시한다. 본문과 `char_range`, 원본·본문 해시와 표 문맥은 그대로 대조한다. `fixture_lf_sha256`은 LF 변환 후 파일 기준이며 F의 원래 마지막 줄바꿈은 CRLF였다.

- `allow`는 인용이 금지되지 않고 탐색 전용이 아닌 **단일 구간 본문**에 모든 `must_include`가 있어야 한다. 여러 구간이나 표 머리글을 이어 붙여 통과시키지 않는다.
- `hold`는 `forbidden`이 어떤 구간·표 문맥·`unverified_excerpts`에도 없어야 한다. `weak`도 노출로 센다. `hold_reason`과 `omission`을 확인해 숨긴 이유를 구분한다.
- G의 36건 중 구간 34개는 모두 `weak`였다. 23개에는 필요한 문장이 있고 11개에는 다른 조건이 있다. 페이지의 `evidence_kind=source_passages`만 보고 인용하지 않는다. `intent_diagnostics.caller_handoff.evidence_counts.source_passages`는 전부 0이고 `next_if_needed`는 모두 `disclose_limits`였다. 재생 결과에는 각각 `counts`와 `next_action`으로 기록된다.

## 문제를 재현한 뒤 읽을 코드

| 경로 | 먼저 확인할 동작 | 회귀 검사 |
| --- | --- | --- |
| [언어](../../src/local_crawler/query_language.py) → [검색](../../src/local_crawler/discovery.py) → [기관 후보](../../src/local_crawler/_korean_institution.py) | 한글 자동 감지와 명시적 `language`, DDGS 결과 형식, 설정된 SearXNG, 기관명과 주제 적합성. 인용 재생에서는 이 경로를 건너뛴다. | [검색 분기](../../tests/test_korean_discovery_dispatch.py) · [기관](../../tests/test_korean_institutional_discovery.py) |
| [research_web](../../src/local_crawler/universal_research.py) → [문서 판정](../../src/local_crawler/query_intent.py) | `evaluate_document_alignment`에서 범위·필수어·제외어를 검사한다. `topical_denial_conflict`가 `_quotation_conflict`보다 먼저 결정되므로 뒤쪽 규칙만 바꿔도 `g26`은 돌아오지 않는다. | [한국어 서술어](../../tests/test_korean_source_predicates.py) · [범위와 부정](../../tests/test_query_intent_w14.py) |
| [작품과 역할](../../src/local_crawler/_korean_work_credit.py) · [행사](../../src/local_crawler/_korean_activity.py) · [인용문](../../src/local_crawler/_korean_claim.py) · [연도와 표](../../src/local_crawler/_korean_year_table.py) | 같은 작품·행사·행에 주체, 관계, 수치와 단위가 함께 속하는지 본다. `marked_quote_conflict`가 검사하는 입력 조건도 확인한다. | [다른 행사의 영향](../../tests/test_korean_activity_claims.py) · [인용 결합](../../tests/test_quotation_evidence_binding.py) · [연도와 값](../../tests/test_quotation_annual_values.py) |
| [구간 선택](../../src/local_crawler/devdocs.py) → [호출자 안내](../../src/local_crawler/_research_handoff.py) → [응답 크기 조절](../../src/local_crawler/response_projection.py) | `_section_kind`와 `project_handoff`에서 최종 구간과 등급·개수·다음 행동이 일치하는지 본다. [재정렬](../../src/local_crawler/decision_rerank.py)이나 짧은 응답에서도 보류 문구가 다시 나타나면 안 된다. | [약한 구간](../../tests/test_research_handoff.py) · [호출 경로](../../tests/test_research_web_interfaces.py) · [검토 보류](../../tests/test_reviewed_quote_hold.py) |
| [다운로드](../../src/local_crawler/network.py) · [수신과 저장](../../src/local_crawler/_capture_io.py) · [보관함](../../src/local_crawler/archive.py) · [파서](../../src/local_crawler/_parser_workers.py) | 잘린 응답 거절, 같은 프로세스에서 겹친 동일 시각 수신 순서, 쓰기 실패의 부분 결과, 취소 후 실제 작업 종료까지 한도 유지 | [전송](../../tests/test_network_completeness.py) · [수신 순서](../../tests/test_response_receipt_order.py) · [저장](../../tests/test_research_archive_writes.py) · [취소](../../tests/test_parser_workers.py) |

## 다음 변경의 제안과 통과 조건

아래 분류와 목표치는 다음 개발을 위한 제안이다. 현재 API에서 주장 검증 결과를 제공하지 않는다.

1. **수정 전 대조군을 만든다.** 새 작품명·기관·숫자로 지지 요청, 반박 요청, 중립 확인을 나눈다. 한 조건만 바꾼 문서와 질문을 짝짓고 기대 문구·금지 문구·판정 이유를 고정한다. 새 평가용 묶음은 구현에 쓰는 예제와 분리한다. 기존 G의 정답이나 해시를 고치지 않는다.
2. **정정 문장을 복원한다.** `g26`은 『풀잎 시계』가 장편이라는 주장을 반박해 달라는 요청이다. 필요한 세 표현이 한 구간에 있어야 한다. 같은 문서로 장편이라는 근거를 달라고 하면 이를 지지 문장으로 건네지 않는다. 주제 자체를 다루지 않는 문서, 명시적 제외어와 다른 주체의 정정은 계속 거른다. 목표는 두 길이 모두 G에서 23/24 → 24/24, 기존 성공 사례 손실 0건이다.
3. **다른 조건의 문장이 섞이는 문제를 줄인다.** `g1/g2`는 그림 작가, `g14`는 참가 가능 여부, `g17/g18`은 연도, `g20`은 체인 교체와 세척의 차이다. `g18`의 `table_row_mismatch` 보류와 `g17`의 정상 행을 함께 유지한다. 현재 G의 미보류 11건 중 적어도 한 쌍을 새로 구분하고, 어떤 오답도 인용 가능한 강한 근거로 승격하지 않는다. 수정 후 남은 ID와 원인을 기록한다.
4. **부정 정보의 쓰임을 구분한다.** 원문이 특정 주장을 지지하는지, 반박하는지, 판단하기 어려운지를 질문의 요청 방향과 별도로 검토한다. D의 유용한 취소·휴관·미정 정보를 통째로 지워 점수를 올리지 않는다. 별도의 반대 정보 표시를 도입해도 기존 노출 점수와 새 판독 결과를 각각 보고한다.
5. **검증 결과를 남긴다.** v1, D–G, 새 독립 자료를 각각 두 길이로 대조하고 이전 성공 사례의 변화, `section_hits`·`excerpt_hits`, 출처·문자 위치·표 머리글, `weak_sections`와 호출자 안내를 확인한다. 도구 응답을 바꿨다면 `python scripts/smoke_transports.py`로 로컬 STDIO와 인증 HTTP도 점검한다.

### 범위와 운영 경계

- [검색 실측](../benchmarks/KOREAN_SEARCH.md), [기관 원문 실측](../benchmarks/KOREAN_SOURCE_READING.md), [수집·인용 실측](../benchmarks/CRAWLER_RELIABILITY.md)은 단계와 표본이 다르다. 마지막 기관 6문항은 최초 구간 4/6, 주소 두 개를 추가한 뒤 고정 응답 재생 6/6, 사람이 직접 참고할 수 있다고 판독한 구간 3/6이었다. 실웹 원응답은 이 저장소만으로 재생할 수 없다.
- [공개 자료 읽기](../PUBLIC_READING.md)와 [검색 사용법](../WEB_SEARCH.md)의 요청 수, robots·주소·인증·Origin·다운로드 제한과 검토 보류를 유지한다. 원문의 수치·단위·부정어를 임의로 고치지 않는다. 운영 DB·원본·설치판·터널 변경은 이 작업에 포함하지 않는다.
- [대체 목표와 판정 기준](FIRECRAWL_REPLACEMENT_20261216.md)의 실제 도구 선택, 답변 근거의 타당성, 서비스 전체의 기능 동등성은 이 합성 평가로 확인할 수 없다.

## 기존 실험 기록과 GitHub 커밋 대조

이전 문서의 짧은 해시는 실험 당시 로컬 커밋이다. 검토를 위해 중간 작업을 묶었고 각 행의 `src` 트리가 같은지 대조했다. GitHub에서 소스나 변경 범위를 열 때는 두 번째 열을 쓴다. 실험 이후 추가한 재생기·인계 문서는 마지막 행 다음에 있다.

| 기록상 식별자 | PR 커밋 | 확인할 내용 |
| --- | --- | --- |
| `fdc3173` | [`0e50209`](https://github.com/mogim0916/local-research-crawler/commit/0e5020952aac94e32dbc0236d89e255a663137b9) | 한글 자동 감지와 첫 질문 묶음 |
| `40e1997` | [`5467409`](https://github.com/mogim0916/local-research-crawler/commit/5467409c3ba85849f14b9b24c9b48e6c4e387de7) | 검색 결과 해석과 언어 전달 |
| `1addd36` | [`d197265`](https://github.com/mogim0916/local-research-crawler/commit/d1972659994c09ae0585cda042567d5732cb75f2) | 후보 다양화와 공급자 선택 |
| `3b78d95` | [`a503beb`](https://github.com/mogim0916/local-research-crawler/commit/a503beb76de5eda359fe3d42cf2a112d381559d3) | 한국어 식별자와 독립 검색 평가 |
| `a53355a` | [`475477e`](https://github.com/mogim0916/local-research-crawler/commit/475477e9ddb8823df5f8ae2a3e161d1df9b1d014) | 모바일 주소·참고문헌 중복 |
| `e78c2b4` | [`c983c0f`](https://github.com/mogim0916/local-research-crawler/commit/c983c0fb747ba5e6e57108e82ffded85112c94cc) | SearXNG와 전송 확인 |
| `3935159` | [`3da586e`](https://github.com/mogim0916/local-research-crawler/commit/3da586ee06b6ec94f806514e1db605d4bcb8bd30) | 검색 실측 기록 |
| `6e63679` | [`5fbacd5`](https://github.com/mogim0916/local-research-crawler/commit/5fbacd537cd11c31b0340863d29154581cae54bc) | 기관명과 작품·요일·표 |
| `9d86a20` | [`7214ac6`](https://github.com/mogim0916/local-research-crawler/commit/7214ac6a99e1e093ac4f01c172504c111413c305) | 소장품과 추가 기관 문항 |
| `63c259f` | [`8ac4d6b`](https://github.com/mogim0916/local-research-crawler/commit/8ac4d6bc16c31143d58416d195e9f4970efdf4d5) | 단위와 연혁 행 |
| `54ae654` | [`5425825`](https://github.com/mogim0916/local-research-crawler/commit/542582546ed8f54d9ebfc6e106619f373b044061) | 기관 실측 기록과 수집 개선 기준 |
| `bb9a20a` | [`18d8a96`](https://github.com/mogim0916/local-research-crawler/commit/18d8a9686192d450c4b626d06113b6ad4a4516e9) | 부분 응답·보관·취소 |
| `e0acf82` | [`f875c9a`](https://github.com/mogim0916/local-research-crawler/commit/f875c9a0e929951ac912c8f7b4b775598e471de0) | 공개 본문·문서 처리와 데스크톱 |
| `3be569c` | [`7122363`](https://github.com/mogim0916/local-research-crawler/commit/7122363621f2e300473cb3793cc92407bc2081e4) | 원본 식별과 검토 보류 |
| `2ffd6ed` | [`f45f985`](https://github.com/mogim0916/local-research-crawler/commit/f45f9850727a162125473a590859d4e22bc34a80) | HTML 캐시 재검사와 명시 인용 |
| `aaad04c` | [`172cb26`](https://github.com/mogim0916/local-research-crawler/commit/172cb2641d978d0dd1662aa67d964e1657bd95f0) | 같은 시각의 수신 순서 |
| `aaffdf2` | [`3012a85`](https://github.com/mogim0916/local-research-crawler/commit/3012a8542f0dbfcfc5daa4b40ad2214edbfd3838) | 게시판 질문·저작·일정·행 주석 |
| `83cde9a` | [`39c0bdb`](https://github.com/mogim0916/local-research-crawler/commit/39c0bdb60c8151c5a90594db0b6096433474e47f) | 응답 출처와 합성 인용 재생 |
| `42d8127` | [`976fb69`](https://github.com/mogim0916/local-research-crawler/commit/976fb69596708bff353cbf0b36b875f829281f9f) | 취소·동시 쓰기·분류와 연도 |
| `4c3fb6a` | [`5114ecb`](https://github.com/mogim0916/local-research-crawler/commit/5114ecb7674b503e9e41858a466c068d01c3d08e) | 최종 제품 소스 |
| `b7ffc62` | [`52d6be5`](https://github.com/mogim0916/local-research-crawler/commit/52d6be5bebe1d95eacdac4fa9ecff8191aa71982) | 최종 수집·인용 실측 기록 |
