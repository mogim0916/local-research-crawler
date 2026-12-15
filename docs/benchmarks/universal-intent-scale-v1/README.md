# 범용 의도 규모 벤치마크 v1 (`universal-intent-scale-v1`)

다양한 장르와 한국어·다국어 검색 의도 경계에서 `research_web`의 문서별 구간 포함 여부, 미확인 발췌(`unverified_excerpts`), 다중 제공자(Met·LOC·Internet Archive) 결합 및 무결성 불변량을 오프라인으로 측정하는 합성 규모 벤치마크다.

> **주의 및 한계 (`synthetic_offline_development_scale`)**
> - 개발자가 작성한 **합성 오프라인 벤치마크**이며, 블라인드 또는 사전 등록 평가가 아니다(`blind: false`).
> - 실시간 웹 의미 진실성 인증(`semantic_truth_certification: false`)이나 Firecrawl 대비 선호/우위 증명이 아니다.
> - `unverified_excerpts`는 `relevant_in_sections`에 합산하지 않고 엄격히 분리 추적한다.

## 구간 포함 지표

집계 단위는 **문서 URL × 평가 조건**이다. 해당 문서에서 `sections`에 구간이 하나 이상 있으면 그 조건에서 한 건으로 센다. `relevant_doc_condition_section_presence`와 `irrelevant_doc_condition_section_presence`는 각각 관련·무관 라벨의 포함 건수이며, 각 `_rate`는 같은 라벨의 전체 문서·조건 수로 나눈 비율이다. 개별 구간의 관련성, 인용의 정답 여부, 정밀도는 별도 평가가 필요하다. 예를 들어 무관 문서 구간 포함률 0.34%를 정밀도 99.66%로 환산할 수 없다.

새 보고서는 제품의 `normalize_url`을 적용한 `normalized`와 원문 URL 문자열로 대조한 `legacy_exact`를 함께 제공한다. 기존 `relevant_in_sections`, `section_recall`, `irrelevant_in_sections`, `off_sense_intrusion_rate` 키와 최상위 집계는 정규화 비교 결과를 가리킨다. 아래 과거 표에는 당시에 사용한 원문 URL 대조 결과를 보존했다. `url_identity_differences`에는 URL 대조 방식으로 일치 여부가 달라진 관측 항목을 기록한다.

## 데이터셋 구조

- **명세 파일**: [`spec.json`](spec.json) (`spec_sha256`: `5536208985edc266e56fa7f35b5f4fb896e40931f5248c442ebef328ae2ffa1f`)
- **규모**: 60질의 · 240문서(질의당 4문서; `relevant` 124 · `irrelevant` 79 · `ambiguous` 37)
- **평가 조건**: `default` 60회 + `host_hint` 20회 = **총 80회 평가(320문서 평가)** (`relevant_total` 164 · `irrelevant_total` 111 · `ambiguous_total` 45)
- **8개 장르**: `game`(8), `pop_culture`(8), `history`(8), `tech_docs`(8), `subculture`(7), `art_heritage`(7), `korean_admissions`(7), `cross_domain_edge`(7)
- **8개 계층(stratum)**: `complete_multi_concept`(12), `korean_boundaries_and_particles`(10), `ambiguous_bare`(8), `spaced_short_hangul_and_denials`(8), `corroborated_and_paragraph_recall`(8), `contextual_jeongui_and_requests`(6), `sparse_and_candidate_selection`(4), `multi_provider_fusion`(4)

## 실행 방법

오프라인 `NetworkGuard`로 소켓/DNS 접근을 차단하고 임시 SQLite 보관함에서 실행한다.

`--keep-case-dirs DIR`로 평가 조건별 격리 DB와 `captures.json`을 보존할 수 있다. 기본 실행은 격리 디렉터리를 정리한다. `--emit-sections`는 JSON에 URL, 문자 범위, 본문·구간 SHA-256, 제목 경로, 판정 등급·확률 등 구간 관측 행을 추가한다. 두 옵션은 점수 집계 방식을 바꾸지 않는다.

### Linux (bash)

```bash
# 현재 워킹 트리(예: R7 9a863ee) 전체 실행
python scripts/eval_intent_scale.py --out /tmp/r7-scale-results.json

# 특정 장르/계층만 실행
python scripts/eval_intent_scale.py --genre korean_admissions --stratum korean_boundaries_and_particles

# 다른 커밋(예: R6 3749614)을 git archive로 추출해 비교 실행
mkdir -p /tmp/r6-compare-src
git archive 3749614 src | tar -x -C /tmp/r6-compare-src
python scripts/eval_intent_scale.py --src-dir /tmp/r6-compare-src/src --out /tmp/r6-scale-results.json
```

### Windows (PowerShell 7)

```powershell
# 현재 워킹 트리 전체 실행
.\.venv\Scripts\python.exe scripts\eval_intent_scale.py --out "$env:TEMP\r7-scale-results.json"

# 다른 커밋(예: R6 3749614)을 git archive로 추출해 --src-dir 비교 실행
$r6Root = Join-Path $env:TEMP 'r6-compare-src'
New-Item -ItemType Directory -Force -Path $r6Root | Out-Null
git archive 3749614 src | tar -x -C $r6Root
.\.venv\Scripts\python.exe scripts\eval_intent_scale.py --src-dir "$r6Root\src" --out "$env:TEMP\r6-scale-results.json"
```

## R6 (`3749614`) vs R7 (`9a863ee`) 결과 비교

- R6 `source_bundle_sha256`: `85ed8afc6aaef39eed0943172813d0be15c3ea20293c6eca11f7fa6bb14da00c`
- R7 `source_bundle_sha256`: `a43b2a1ed2fe4f031975e5f952ec91f44c22678a7a1c954d0e30b2f2a9ad80e1`
- **5종 불변량 오류(R6 · R7 모두 전 항목 0)**: `network_attempts=0`, `offset_sha_errors=0`, `section_excerpt_overlap_errors=0`, `archive_truthfulness_errors=0`, `hard_constraint_leak_errors=0`

### 전체 및 조건별 (`default` vs `host_hint`)

| 조건 | 버전 | 평가(문서) | `relevant_in_sections` (`section_recall`) | `relevant_in_unverified_only` | `relevant_read` | `irrelevant_in_sections` (`off_sense_intrusion_rate`) | `irrelevant_auto_archived` | `ambiguous_in_sections` | `multi_provider_secondary_read` |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **Overall** | R6 | 80 (320) | 140/164 (0.8537) | 13 | 154 | 13/111 (0.1171) | 10 | 8/45 | 1/4 (0.25) |
| **Overall** | **R7** | 80 (320) | **155/164 (0.9451)** | 4 | 159 | **1/111 (0.0090)** | **3** | 8/45 | **4/4 (1.0)** |
| `default` | R6 | 60 (240) | 104/124 (0.8387) | 9 | 114 | 13/79 (0.1646) | 10 | 6/37 | 1/4 (0.25) |
| `default` | **R7** | 60 (240) | **115/124 (0.9274)** | 4 | 119 | **1/79 (0.0127)** | **3** | 6/37 | **4/4 (1.0)** |
| `host_hint` | R6 | 20 (80) | 36/40 (0.9000) | 4 | 40 | 0/32 (0.0000) | 0 | 2/8 | - |
| `host_hint` | **R7** | 20 (80) | **40/40 (1.0000)** | 0 | 40 | 0/32 (0.0000) | 0 | 2/8 | - |

### 계층별 (8개 stratum)

| 계층 (`stratum`) | 평가(문서) | R6 `rel_sec` (recall) | R7 `rel_sec` (recall) | R6→R7 `unv_rel` | R6 `irr_sec` (rate) | R7 `irr_sec` (rate) | R6→R7 `irr_arch` | R6→R7 `mp_sec` |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `ambiguous_bare` | 16 (64) | 32/32 (1.0000) | 32/32 (1.0000) | 0→0 | 0/32 (0.0000) | 0/32 (0.0000) | 0→0 | - |
| `complete_multi_concept` | 16 (64) | 32/32 (1.0000) | 32/32 (1.0000) | 0→0 | 1/16 (0.0625) | 1/16 (0.0625) | 3→3 | - |
| `contextual_jeongui_and_requests` | 6 (24) | 9/12 (0.7500) | **12/12 (1.0000)** | 0→0 | 3/6 (0.5000) | **0/6 (0.0000)** | 0→0 | - |
| `corroborated_and_paragraph_recall` | 12 (48) | 13/24 (0.5417) | **20/24 (0.8333)** | 10→4 | 0/12 (0.0000) | 0/12 (0.0000) | 0→0 | - |
| `korean_boundaries_and_particles` | 10 (40) | 17/20 (0.8500) | **20/20 (1.0000)** | 3→0 | 5/11 (0.4545) | **0/11 (0.0000)** | 3→0 | - |
| `multi_provider_fusion` | 4 (16) | 9/12 (0.7500) | 9/12 (0.7500) | 0→0 | 0/2 (0.0000) | 0/2 (0.0000) | 0→0 | 1/4→**4/4** |
| `spaced_short_hangul_and_denials` | 12 (48) | 24/24 (1.0000) | 24/24 (1.0000) | 0→0 | 4/24 (0.1667) | **0/24 (0.0000)** | 4→0 | - |
| `sparse_and_candidate_selection` | 4 (16) | 4/8 (0.5000) | **6/8 (0.7500)** | 0→0 | 0/8 (0.0000) | 0/8 (0.0000) | 0→0 | - |

### 장르별 (8개 genre)

| 장르 (`genre`) | 평가(문서) | R6 `rel_sec` (recall) | R7 `rel_sec` (recall) | R6→R7 `unv_rel` | R6 `irr_sec` (rate) | R7 `irr_sec` (rate) | R6→R7 `irr_arch` | R6→R7 `mp_sec` |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `art_heritage` | 9 (36) | 15/20 (0.7500) | **17/20 (0.8500)** | 2→1 | 2/10 (0.2000) | **0/10 (0.0000)** | 1→0 | 0/2→**2/2** |
| `cross_domain_edge` | 8 (32) | 14/17 (0.8235) | **16/17 (0.9412)** | 1→0 | 1/11 (0.0909) | **0/11 (0.0000)** | 0→0 | 1/1→1/1 |
| `game` | 14 (56) | 25/28 (0.8929) | **27/28 (0.9643)** | 2→1 | 1/21 (0.0476) | **0/21 (0.0000)** | 2→1 | - |
| `history` | 9 (36) | 16/19 (0.8421) | **18/19 (0.9474)** | 0→0 | 5/12 (0.4167) | **0/12 (0.0000)** | 2→0 | 0/1→**1/1** |
| `korean_admissions` | 7 (28) | 12/14 (0.8571) | **14/14 (1.0000)** | 2→0 | 1/8 (0.1250) | **0/8 (0.0000)** | 1→0 | - |
| `pop_culture` | 12 (48) | 22/24 (0.9167) | **23/24 (0.9583)** | 2→1 | 2/18 (0.1111) | **0/18 (0.0000)** | 2→0 | - |
| `subculture` | 10 (40) | 15/20 (0.7500) | **19/20 (0.9500)** | 4→1 | 0/15 (0.0000) | 0/15 (0.0000) | 0→0 | - |
| `tech_docs` | 11 (44) | 21/22 (0.9545) | 21/22 (0.9545) | 0→0 | 1/16 (0.0625) | 1/16 (0.0625) | 2→2 | - |

## R7 잔여 미검출 및 경계 사례 요약

R7은 `default` 60질의와 `host_hint` 20질의를 합산한 80회 평가 중 5종 불변량 오류 없이 `section_recall` 0.9451(155/164), `off_sense_intrusion_rate` 0.0090(1/111)을 기록했으나, 다음 한계가 남아 있다.

1. **누락된 관련 문서 9건(`164 - 155 = 9`)**
   - **`max_pages` 예산 제한(5건 미열람)**: `sparse_and_candidate_selection`의 `SCALE-55`·`SCALE-56`(`max_pages=1`)에서 2건 중 최상위 1건만 열람해 각 1건씩 미열람, `multi_provider_fusion`의 `SCALE-57`·`SCALE-58`·`SCALE-59`(`max_pages=2`)에서 웹 1건 + 보조 제공자(Met/LOC) 1건을 우선 선택해 각 1건씩 미열람.
   - **핵심 개념 일부 누락으로 `unverified_excerpts`로만 노출(4건)**: `corroborated_and_paragraph_recall`의 `SCALE-45`·`SCALE-46`·`SCALE-47`·`SCALE-48`에서 관련 문서 4건이 모두 열람(`relevant_read=4/4`)되었으나 질의 핵심어 중 1어절(예: `세계관`·`신간`·`작화`·`유약`)이 본문에 직접 등장하지 않아 `sections` 대신 `unverified_excerpts`로 분리 보고됨.
2. **오의미 검증 구간 혼입 1건(`irrelevant_in_sections=1`)**
   - `SCALE-11` (`"HTTP/3 QUIC congestion control"`): `"Classic TCP Reno congestion control"` 문서가 `"congestion"`·`"control"` 두 핵심어 일치로 `sections` 및 자동 보관에 포함됨.
3. **무관 문서 자동 보관 3건(`irrelevant_auto_archived=3`)**
   - 위 `SCALE-11` 1건 외에 `complete_multi_concept`의 `SCALE-06`(`"Python asyncio TaskGroup cancellation"` → `"Python threading cancellation patterns"`), `SCALE-09`(`"파이널 판타지 레이드 공략"` → `"서버 디스크 RAID 어레이 구성 공략"`, `"레이드"`/`"RAID"`+`"공략"` 동음어) 2건이 열람 단계에서 자동 보관됨(단, `SCALE-06`과 `SCALE-09`는 `sections`에는 진입하지 않아 `irrelevant_in_sections=0`).
4. **모호 문서(`ambiguous`)**: 8/45건(`default` 6/37, `host_hint` 2/8)이 `sections`와 자동 보관에 포함되었으며, `irrelevant` 지표와 분리 집계한다.
