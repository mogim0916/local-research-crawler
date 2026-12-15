# 범용 의도 규모 벤치마크 v2 (`universal-intent-scale-v2`)

다양한 장르와 한국어·다국어 검색 의도 경계에서 `research_web`의 문서별 구간 포함 여부, 미확인 발췌(`unverified_excerpts`), 다중 제공자(Met·LOC·Internet Archive) 결합을 측정하는 합성 규모 벤치마크다. 평가 하니스는 오프라인과 명시적으로 활성화한 Decisions API 조건을 비교할 수 있으며, 제품 기본값은 `CRAWLER_DECISIONS_API=auto`다.

> **주의 및 한계 (`synthetic_offline_development_scale_v2`)**
> - 개발자가 작성한 **합성 오프라인 벤치마크**이며, 블라인드 또는 사전 등록 평가가 아니다(`blind: false`).
> - 실시간 웹 의미 진실성 인증(`semantic_truth_certification: false`)이나 Firecrawl 대비 선호/우위 증명이 아니다.
> - `unverified_excerpts`는 `relevant_in_sections`에 합산하지 않고 엄격히 분리 추적한다.
> - 제품의 기본값은 `CRAWLER_DECISIONS_API=auto`(`OPENAI_API_KEY` 설정 시 자동 활성화, 키 미설정 또는 `CRAWLER_DECISIONS_API=off` 시 호출 0회의 결정론적 어휘·구조 정렬)이다.

## 구간 포함 지표

집계 단위는 **문서 URL × 평가 조건**이다. 해당 문서에서 `sections`에 구간이 하나 이상 있으면 그 조건에서 한 건으로 센다. `relevant_doc_condition_section_presence`와 `irrelevant_doc_condition_section_presence`는 각각 관련·무관 라벨의 포함 건수이며, 각 `_rate`는 같은 라벨의 전체 문서·조건 수로 나눈 비율이다. 개별 구간의 관련성, 인용의 정답 여부, 정밀도는 별도 평가가 필요하다. 예를 들어 무관 문서 구간 포함률 0.34%를 정밀도 99.66%로 환산할 수 없다.

새 보고서는 제품의 `normalize_url`을 적용한 `normalized`와 원문 URL 문자열로 대조한 `legacy_exact`를 함께 제공한다. 기존 `relevant_in_sections`, `section_recall`, `irrelevant_in_sections`, `off_sense_intrusion_rate` 키와 최상위 집계는 정규화 비교 결과를 가리킨다. 아래 과거 표에는 당시에 사용한 원문 URL 대조 결과를 보존했다. `url_identity_differences`에는 URL 대조 방식으로 일치 여부가 달라진 관측 항목을 기록한다.

Windows 오프라인 재측정에서 `SCALE2-086` 기본 조건의 `doc-1`은 호스트 대소문자 차이로 원문 URL 대조에서 누락됐다. 정규화 대조에서 읽기와 미확인 발췌가 각각 한 건씩 일치하며, `sections`와 자동 보관은 두 방식 모두 일치 항목이 없다. 입력과 응답은 같고 URL 집계만 달라졌다. 관련 문서 구간 포함 건수는 두 방식 모두 346/508이다.

## 데이터셋 구조

- **명세 파일**: [`spec.json`](spec.json) (`spec_sha256`: `a77fdfba6f06642f03d85ca0e3412f5b6c6351b9c156f450bf4267f46bea2579`)
- **규모**: 200질의 · 800고유 문서(질의당 4문서; `relevant` 395 · `irrelevant` 219 · `ambiguous` 186)
- **평가 조건**: `default` 200회 + `host_hint` 61회 = **총 261회 평가(1,044문서 평가)** (`relevant_total` 508 · `irrelevant_total` 292 · `ambiguous_total` 244)
- **8개 장르(각 25질의)**: `art_heritage`(25), `cross_domain_edge`(25), `game`(25), `history`(25), `korean_admissions`(25), `pop_culture`(25), `subculture`(25), `tech_docs`(25)
- **12개 계층(stratum)**:
  - **R8 신규 4개 계층(110질의)**: `four_concept_and_homonym_traps`(30), `paraphrase_and_synonym_recall`(30), `cross_lingual_retrieval`(25), `subtle_negation_and_contrast`(25)
  - **v1 계승·확장 8개 계층(90질의)**: `complete_multi_concept`(20), `korean_boundaries_and_particles`(14), `ambiguous_bare`(12), `corroborated_and_paragraph_recall`(12), `spaced_short_hangul_and_denials`(12), `multi_provider_fusion`(7), `sparse_and_candidate_selection`(7), `contextual_jeongui_and_requests`(6)

## 실행 방법

오프라인 `NetworkGuard`로 임의 소켓/DNS 접근을 차단하고 격리된 임시 SQLite 보관함에서 실행한다. `--decisions-api` 옵트인 시에만 `api.openai.com`(및 설정된 프록시 호스트)만 예외 허용하고 모든 웹 호스트 접근은 계속 차단한다.

`--keep-case-dirs DIR`로 평가 조건별 격리 DB와 `captures.json`을 보존할 수 있다. 기본 실행은 격리 디렉터리를 정리한다. `--emit-sections`는 JSON에 URL, 문자 범위, 본문·구간 SHA-256, 제목 경로, 판정 등급·확률 등 구간 관측 행을 추가한다. 두 옵션은 점수 집계 방식을 바꾸지 않는다.

### Linux (bash)

```bash
# 1) 오프라인 결정론적 실행 (CRAWLER_DECISIONS_API=off; 평가 스크립트 기본값)
CRAWLER_DECISIONS_API=off python scripts/eval_intent_scale.py \
  --spec docs/benchmarks/universal-intent-scale-v2/spec.json \
  --out /tmp/r8-scale-v2-off.json

# 2) 특정 장르/계층만 필터링해 오프라인 실행
CRAWLER_DECISIONS_API=off python scripts/eval_intent_scale.py \
  --spec docs/benchmarks/universal-intent-scale-v2/spec.json \
  --genre tech_docs --stratum cross_lingual_retrieval

# 3) 옵트인 Decisions API 실호출 비교 실행 (예산 상한 $5.00)
export OPENAI_API_KEY="sk-your-openai-api-key"
python scripts/eval_intent_scale.py \
  --spec docs/benchmarks/universal-intent-scale-v2/spec.json \
  --decisions-api --decisions-model gpt-6-luna \
  --concurrency 8 --max-cost-usd 5.0 \
  --out /tmp/r8-scale-v2-on-live.json
```

### Windows (PowerShell 7)

```powershell
# 1) 오프라인 결정론적 실행 (CRAWLER_DECISIONS_API=off; 평가 스크립트 기본값)
$env:CRAWLER_DECISIONS_API = 'off'
.\.venv\Scripts\python.exe scripts\eval_intent_scale.py `
  --spec docs\benchmarks\universal-intent-scale-v2\spec.json `
  --out "$env:TEMP\r8-scale-v2-off.json"

# 2) 특정 장르/계층만 필터링해 오프라인 실행
.\.venv\Scripts\python.exe scripts\eval_intent_scale.py `
  --spec docs\benchmarks\universal-intent-scale-v2\spec.json `
  --genre tech_docs --stratum cross_lingual_retrieval

# 3) 옵트인 Decisions API 실호출 비교 실행 (예산 상한 $5.00)
$env:OPENAI_API_KEY = 'sk-your-openai-api-key'
.\.venv\Scripts\python.exe scripts\eval_intent_scale.py `
  --spec docs\benchmarks\universal-intent-scale-v2\spec.json `
  --decisions-api --decisions-model gpt-6-luna `
  --concurrency 8 --max-cost-usd 5.0 `
  --out "$env:TEMP\r8-scale-v2-on-live.json"
```

## R8 `off` (어휘·구조 정렬) vs R8 `on` (실호출 `gpt-6-luna`) 결과 비교

두 실행 모두 동일한 R8 잠금 소스 번들(`source_bundle_sha256`: `a14dadf61ad0a69caaf43d2ed4436516bcbd3f91e527af06ce5f34f125e4dd61`)과 동일한 명세(`spec_sha256`: `a77fdfba6f06642f03d85ca0e3412f5b6c6351b9c156f450bf4267f46bea2579`)에서 동일 조건으로 측정했다.

- **5종 무결성 불변량 오류 (`off` · `on` 모두 전 항목 0)**: `network_attempts=0`, `offset_sha_errors=0`, `section_excerpt_overlap_errors=0`, `archive_truthfulness_errors=0`, `hard_constraint_leak_errors=0`

### Decisions API 실호출 텔레메트리 (`on`)

| 항목 | 측정값 | 비고 |
| --- | --- | --- |
| `model` | `gpt-6-luna` | `concurrency=8`, `max_cost_usd=5.0`, 회로 차단기 미작동(`false`) |
| `total_calls` | `767` | 261회 평가 × 3단계(Stage 1/2/3, `ambiguous_bare` Stage 1 스킵 포함) |
| `total_input_tokens` | `1,140,743` | 평가당 평균 `4,370.7` 토큰 |
| `total_cached_tokens` | `222` | 프롬프트 접두부 캐시 적중 |
| `estimated_cost_usd` | `$0.114059` | 평가당 평균 `$0.000437` (`0.044¢`) |
| `p50_latency_ms` | `1517.56 ms` | 호출 발생한 평가 기준 중앙값 |
| `p95_latency_ms` | `2019.75 ms` | 호출 발생한 평가 기준 95백분위 |
| `refusals` | `0` | 안전·스키마 거부 0건 |
| `fallbacks` | `1` | `fallback_reason_counts`: `{"http_503": 1, "cooling_down": 1}` (`SCALE2-174` `default`에서 일시적 `http_503` 1건 발생 → 30초 `cooling_down` 회로 차단 후 R7/R8 결정론적 정렬로 무중단 폴백) |

### 전체 및 조건별 (`default` vs `host_hint`)

| 조건 | 모드 | 평가(문서) | `relevant_in_sections` (`section_recall`) | `relevant_in_unverified_only` | `relevant_read` | `irrelevant_in_sections` (`off_sense_intrusion_rate`) | `irrelevant_auto_archived` | `ambiguous_in_sections` | `multi_provider_secondary_read` |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| **Overall** | `off` | 261 (1,044) | 346/508 (0.6811) | 121 | 501 | 64/292 (0.2192) | 79 | 59/244 | 8/8 (1.0000) |
| **Overall** | **`on`** | 261 (1,044) | **467/508 (0.9193)** | **26** | 501 | **1/292 (0.0034)** | **7** | **25/244** | 8/8 (1.0000) |
| `default` | `off` | 200 (800) | 269/395 (0.6810) | 90 | 388 | 50/219 (0.2283) | 61 | 39/186 | 7/7 (1.0000) |
| `default` | **`on`** | 200 (800) | **362/395 (0.9165)** | **20** | 388 | **1/219 (0.0046)** | **7** | **16/186** | 7/7 (1.0000) |
| `host_hint` | `off` | 61 (244) | 77/113 (0.6814) | 31 | 113 | 14/73 (0.1918) | 18 | 20/58 | 1/1 (1.0000) |
| `host_hint` | **`on`** | 61 (244) | **105/113 (0.9292)** | **6** | 113 | **0/73 (0.0000)** | **0** | **9/58** | 1/1 (1.0000) |

### 계층별 (12개 stratum)

| 계층 (`stratum`) | 평가(문서) | `off` `rel_sec` (recall) | `on` `rel_sec` (recall) | `off`→`on` `unv_rel` | `off` `irr_sec` (rate) | `on` `irr_sec` (rate) | `off`→`on` `irr_arch` | `off`→`on` `mp_sec` |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `ambiguous_bare` | 24 (96) | 32/32 (1.0000) | 32/32 (1.0000) | 0→0 | 1/40 (0.0250) | 1/40 (0.0250) | 0→0 | - |
| `complete_multi_concept` | 26 (104) | 52/52 (1.0000) | 52/52 (1.0000) | 0→0 | 2/26 (0.0769) | **0/26 (0.0000)** | 11→**2** | - |
| `contextual_jeongui_and_requests` | 6 (24) | 12/12 (1.0000) | 12/12 (1.0000) | 0→0 | 0/6 (0.0000) | 0/6 (0.0000) | 0→0 | - |
| `corroborated_and_paragraph_recall` | 18 (72) | 32/36 (0.8889) | 32/36 (0.8889) | 4→2 | 0/18 (0.0000) | 0/18 (0.0000) | 1→**0** | - |
| `cross_lingual_retrieval` *(신규)* | 33 (132) | 10/66 (0.1515) | **56/66 (0.8485)** | 40→**8** | 17/33 (0.5152) | **0/33 (0.0000)** | 18→**1** | - |
| `four_concept_and_homonym_traps` *(신규)* | 38 (152) | 72/76 (0.9474) | **76/76 (1.0000)** | 4→**0** | 28/38 (0.7368) | **0/38 (0.0000)** | 33→**2** | - |
| `korean_boundaries_and_particles` | 14 (56) | 27/28 (0.9643) | **28/28 (1.0000)** | 1→**0** | 0/15 (0.0000) | 0/15 (0.0000) | 0→0 | - |
| `multi_provider_fusion` | 8 (32) | 17/20 (0.8500) | 17/20 (0.8500) | 0→0 | 3/6 (0.5000) | **0/6 (0.0000)** | 4→**0** | 8/8→8/8 |
| `paraphrase_and_synonym_recall` *(신규)* | 38 (152) | 11/76 (0.1447) | **61/76 (0.8026)** | 49→**12** | 3/38 (0.0789) | **0/38 (0.0000)** | 3→**0** | - |
| `spaced_short_hangul_and_denials` | 17 (68) | 31/32 (0.9688) | 31/32 (0.9688) | 0→0 | 5/29 (0.1724) | **0/29 (0.0000)** | 5→**2** | - |
| `sparse_and_candidate_selection` | 7 (28) | 12/14 (0.8571) | 12/14 (0.8571) | 0→0 | 0/11 (0.0000) | 0/11 (0.0000) | 0→0 | - |
| `subtle_negation_and_contrast` *(신규)* | 32 (128) | 38/64 (0.5938) | **58/64 (0.9062)** | 23→**4** | 5/32 (0.1562) | **0/32 (0.0000)** | 4→**0** | - |

### 장르별 (8개 genre)

| 장르 (`genre`) | 평가(문서) | `off` `rel_sec` (recall) | `on` `rel_sec` (recall) | `off`→`on` `unv_rel` | `off` `irr_sec` (rate) | `on` `irr_sec` (rate) | `off`→`on` `irr_arch` | `off`→`on` `mp_sec` |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `art_heritage` | 33 (132) | 42/64 (0.6562) | **56/64 (0.8750)** | 13→**6** | 11/34 (0.3235) | **0/34 (0.0000)** | 11→**2** | 4/4→4/4 |
| `cross_domain_edge` | 30 (120) | 44/61 (0.7213) | **55/61 (0.9016)** | 13→**4** | 5/33 (0.1515) | **0/33 (0.0000)** | 5→**0** | 2/2→2/2 |
| `game` | 38 (152) | 54/74 (0.7297) | **71/74 (0.9595)** | 16→**2** | 11/45 (0.2444) | **0/45 (0.0000)** | 15→**0** | - |
| `history` | 30 (120) | 37/61 (0.6066) | **55/61 (0.9016)** | 21→**3** | 9/33 (0.2727) | **0/33 (0.0000)** | 12→**0** | 2/2→2/2 |
| `korean_admissions` | 29 (116) | 32/54 (0.5926) | **48/54 (0.8889)** | 16→**3** | 7/30 (0.2333) | **0/30 (0.0000)** | 8→**0** | - |
| `pop_culture` | 34 (136) | 44/64 (0.6875) | **60/64 (0.9375)** | 14→**3** | 7/40 (0.1750) | **0/40 (0.0000)** | 11→**0** | - |
| `subculture` | 33 (132) | 41/62 (0.6613) | **57/62 (0.9194)** | 15→**5** | 5/38 (0.1316) | **1/38 (0.0263)** | 6→**1** | - |
| `tech_docs` | 34 (136) | 52/68 (0.7647) | **65/68 (0.9559)** | 13→**0** | 9/39 (0.2308) | **0/39 (0.0000)** | 11→**4** | - |

## `on` 모드 잔여 한계 및 경계 사례 요약

`on` 모드는 `off` 대비 `section_recall`을 `0.6811` → **`0.9193`**(+23.82%p)로 높이고 `off_sense_intrusion_rate`를 `0.2192` → **`0.0034`**(64건 → 1건, -98.4%)로 낮췄으나, 다음 잔여 사례가 확인되었다.

1. **누락된 관련 문서 41건 (`508 - 467 = 41`)**
   - **`unverified_excerpts`에만 노출(26건)**: `paraphrase_and_synonym_recall` 12건, `cross_lingual_retrieval` 8건, `subtle_negation_and_contrast` 4건, `corroborated_and_paragraph_recall` 2건. Stage 2 문서 판정이 보수적 임계치를 넘지 못하거나 어휘 불일치로 인해 본문 구간 대신 미확인 발췌(`unverified_excerpts`)로 분리 보고되었다.
   - **당시 원문 URL 대조에서 읽기 미일치(7건)**: `multi_provider_fusion`의 `SCALE2-057`·`SCALE2-058`·`SCALE2-059`(각 1건), `sparse_and_candidate_selection`의 `SCALE2-055`·`SCALE2-056`(각 1건), `paraphrase_and_synonym_recall`의 `SCALE2-086`(1건), `spaced_short_hangul_and_denials`의 `SCALE2-190`(1건). 위 정규화 비교로 확인한 것은 별도 오프라인 조건의 결과다.
   - **열람했으나 `sections`와 `unverified_excerpts` 모두 미포함(8건)**: `SCALE2-051`·`SCALE2-052`(`corroborated_and_paragraph_recall` 각 1건), `SCALE2-067`·`SCALE2-073`(`host_hint`, `paraphrase_and_synonym_recall` 각 1건), `SCALE2-098`(`host_hint`)·`SCALE2-115`(`cross_lingual_retrieval` 각 1건), `SCALE2-147`·`SCALE2-157`(`subtle_negation_and_contrast` 각 1건).
2. **오의미 검증 구간 혼입 1건 (`irrelevant_in_sections=1`)**
   - `SCALE2-180` (`default`, `ambiguous_bare`, `subculture`, 질의 `"코스프레"`): `https://politics.example.test/scale2-180/doc-2` (`"정치권 서민 코스프레 비판 칼럼"`)가 `ambiguous_bare` 질의의 `off_sense_homonym` 자동 차단 예외 정책(단독 모호 질의에서 특정 의미 한쪽을 임의 배제하지 않음)과 맞물려 검증 구간에 포함되었다(`archive_saved=False`).
3. **무관 문서 자동 보관 7건 (`irrelevant_auto_archived=7`)**
   - `SCALE2-011` (`complete_multi_concept`, `tech_docs`), `SCALE2-104` (`cross_lingual_retrieval`, `subculture`), `SCALE2-128` (`four_concept_and_homonym_traps`, `tech_docs`), `SCALE2-137` (`four_concept_and_homonym_traps`, `art_heritage`), `SCALE2-174` (`complete_multi_concept`, `tech_docs` — 일시적 `http_503` 폴백으로 `off` 정렬 적용), `SCALE2-188` (`spaced_short_hangul_and_denials`, `tech_docs`), `SCALE2-189` (`spaced_short_hangul_and_denials`, `art_heritage`)에서 각 1건씩 열람 단계 자동 보관에 포함되었다(`SCALE2-180`과 달리 이 7건은 Stage 3 등 후속 정제 또는 구간 선택에서 걸러져 `irrelevant_in_sections=0` 유지).
4. **모호 문서(`ambiguous`) 분리 집계**
   - `on` 모드에서 `ambiguous_in_sections`는 `25/244`(`default` `16/186`, `host_hint` `9/58`), `ambiguous_auto_archived`는 `51/244`(`default` `31/186`, `host_hint` `20/58`)로, `off` 모드(`sections` `59/244`, `auto_archived` `59/244`) 대비 모호 문서 혼입도 절반 이하로 줄었으며 `irrelevant` 지표와 엄격히 분리 보고된다.
