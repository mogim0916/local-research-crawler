# 검색 개선 세션 기록 — 2026-12-07

상태: 최종 기록 마감(E60까지). 제품 HEAD `000594f`/동일 runtime `7110551`의 로컬검사·정확CI129·Claude R3코드승인 완료, PR10 ready·미병합. 채택은 S1·K2·S2이며 K1·B는 기각·순위 복구했다. **사용자 목표는 부분 달성이고 한국어 학술 관련도는 미해결**이다. 기록자는 제품 코드와 운영 환경을 수정하지 않는다.

## 요청과 역할

부모가 전달한 사용자 요청은 PR #9에 이어 검색 결과를 개선하고, 특히 한국어 검색과 학문 분야·언어·자료 유형 지원 확대의 미진한 부분을 패치하는 것이다. Claude Code Opus 5.5 / Extra High를 읽기 전용 계획자·검토자로 사용하며 Autocompact는 1M으로 지정한다. root가 개발을 맡고 GPT-6.1 Sol / High 서브에이전트 사용이 허용된다. 별도 기록자는 종료 시 다음 리뷰 세션으로 전달 가능한 기록을 만든다.

이 문장의 출처는 부모의 작업 지시이며, 기록자가 사용자의 전체 원문을 별도 조회한 것은 아니다. 모델 지정과 실제 호출·완료·승인 판정은 구별하여 아래에 누적한다.

## 기준과 보존

- 작업 경로: `C:\Users\machu\로컬 크롤러 개발`.
- 초기 HEAD: `1675efbd2fe6b3ccf6588d8be4c86127dd4a3e4d`.
- 초기 브랜치: `feature/shared-archive-20261207`. 별도 후속 브랜치는 예정 상태다.
- 기록자가 `AGENTS.md`, `docs/CURRENT_STATE.md`를 읽었다. 초기 `git status --short` 출력은 비어 있었다.
- 현재 상태에 적힌 PR #9와 이전 제품 검사·승인은 배경 근거다. 이번 검색 변경의 검증·승인으로 사용하지 않는다.
- 수집 원문·기존 증거·운영 `.env`·DB·inbox·터널을 보호한다. 비밀값은 읽거나 기록하지 않는다.
- 기록자가 작성하는 파일은 같은 폴더의 `SESSION_RECORD.md`, `REQUEST_COVERAGE.md`, `REVIEW_HANDOFF.md` 세 개뿐이다.

## 사건 기록

| ID | 사건 | 구분 | 근거와 한계 |
| --- | --- | --- | --- |
| E01 | 부모의 요청·역할·초기 기준 전달 | 확정 요청 | 부모 작업 지시. 구현이나 실제 Claude 호출의 증거는 아님. |
| E02 | 기록자 초기 지침·현재 상태·Git 기준 조회 | 직접 확인 | PowerShell 조회 exit 0; HEAD·브랜치·빈 status 확인. |
| E03 | 세 기록 파일 초기 작성 | 수행 | 현재 기록. 이후 부모의 사건·근거와 최종 소스를 대조해 갱신 예정. |
| E04 | `feature/korean-search-expansion-20261207` 생성 | 직접 확인 | 부모 보고 뒤 기록자가 브랜치 재조회. |
| E05 | Claude 계획 호출 시작 | 호출 설정 직접 확인·계획 미완 | `tmp/search-improvement-20261207/claude-plan/planning-invocation.json`, `planning-request.md`. 2026-12-07T10:51:19Z 시작, `claude-opus-5-5`, `xhigh`, `--autocompact 1M`, Read/Glob/Grep, strict empty MCP·safe/restricted/dontAsk. 자식 환경에만 compact 관련 설정, global 설정 변경 없음. 완료·승인 판정은 아직 없음. |
| E06 | 한국어 진단 보조 작업 시작 | 부모 보고·진행 중 | GPT-6.1 Sol / High 읽기 전용 `korean_diagnosis`. 진단 결론 미수신. |
| E07 | LoC 현행 공식 API 계약 조회 | 부모 보고·범위 미확정 | Firecrawl/read-docs로 공식 `loc.gov/apis/json-and-yaml/`의 requests/parameters, working-within-limits, responses/item-and-resource 조회. 부모 확인 내용은 키 불필요·20req/min·metadata-only. 제품 자료원 채택은 계획 후 확정. |
| E08 | 현재 여유 공간 약 118GB 확인, 정리 없음 | 부모 보고 | 과거 CURRENT_STATE의 1GB 미만 기록과 시점이 다름. 이번 조회의 로컬 근거 경로는 아직 미수신. |
| E09 | Claude 계획 완료 | 직접 확인 | E05 호출은 2026-12-07T10:55:45Z 종료, 실제 `claude-opus-5-5`, CLI 2.1.337, Glob/Grep/Read, 21턴·exit0·success·is_error=false·contextWindow 1,000,000. `planning-invocation.json`, `plan.md`. 계획 완료는 코드 승인과 구별한다. |
| E10 | 실행 범위 확정·일부 조정 | 문서 직접 확인 | `docs/SEARCH_IMPROVEMENT_PLAN.md`. K1 한국어 연속 문자열/제한 조사 대안·관문 강화·공급자 가중3·인용 교차 끔, 영어 보존. K2 한국어 분야/역사 별칭. S1 TEMP 어휘 기반 3음절 이상 modern Hangul 중간 검색. S2 LoC 원전 메타데이터 검색과 MCP/REST/CLI/프록시·selftest 22도구. IA는 후속, UI는 제외. |
| E11 | 읽기 전용 한국어 진단 완료 | 보고서 직접 확인 | `tmp/search-improvement-20261207/diagnosis/{report.md,reproduce.py,results.json}`. 기준1675efb 합성21사례, 관련 기대18개에서 오탐6·누락4. 실제 질의 오류율로 일반화 불가. 합성7행 DB만 사용, 비밀값·네트워크·운영 DB 입력 없음. |
| E12 | K1/K2 구현·관련 검사 | 부모 보고·최종 아님 | 첫 ranking/scholarly 117 pass, 추가 회귀 포함135 pass·해당 Ruff 통과. 개별 로그 경로·최종 코드 기준은 아직 미수신. |
| E13 | S1·S2 및 도구 통합 진행 | 부모 보고·진행 중 | `archive_korean` TEMP vocab 개발, `primary_provider` LoC adapter 개발, root service/server/REST/CLI/proxy/selftest 통합. 미완 상태를 성공으로 세지 않음. |
| E14 | 같은 날 기준선 검색 평가 시작 | 부모 보고·진행 중 | 기준1675efb 고정45질의, 검색만·본문 없음. 키는 값 없이 설정 여부만 KCI=true·S2=false·OA=false. HTTP 원문은 DPAPI 보호 보존. 결과·live 지연은 아직 미확정이며 replay 지연과 구별할 것. |
| E15 | root 관련 검사·Ruff 통과 | 로그 직접 확인 | `tmp/search-improvement-20261207/checks/{related-r1,ruff-r1}.txt`: 291 pass·경고4·11.52초, Ruff 통과. 앞선135건을 포함하며 합산하지 않는다. 최종 전체 검사는 아님. |
| E16 | S1 검사와 긴 경로 실패 대조 | 영수증 직접 확인 | `archive-korean/validation.json`: 74 pass·Ruff통과. 확장 호출은 잘못된 테스트 파일명으로 미실행 후 정정, 176 pass·1 skip·3 fail·경고6. 같은 실패3건은 짧은 basetemp에서3 pass(5.05초). ordinary 경로261자 exists=false, extended exists=true를 근거로 테스트 경로 한계로 진단; 제품은 이 때문에 바꾸지 않음. 전체 확장 묶음이 한번에 통과했다고 기록하지 않는다. |
| E17 | S1 합성8천문서 성능·보존 확인 | 보고서 직접 확인 | `archive-korean/run-20261207-195952/report.json`: 본문551~578자, 총4,480,009자·DB27,631,616B·한글 filler56,000개. 5질의 중간검색 p95 0.1272~0.1393초(수용선1.5초), 전후 자료값/DB SHA 동일. 모두50,000어휘 한도 등으로 `bounded`, complete=false. 운영3GB/설치판 sqlite 성능은 미검증. |
| E18 | LoC 실제3회 실패 | 영수증 직접 확인 | `live-primary/receipt.json`: 3질의 모두 HTTP403·status=error·count0·full_text_read=false. 검색 성공이나 자료 없음으로 세지 않으며 우회하지 않음. |
| E19 | 원전 자료원 확대 재조정 | 부모 보고·개발 중 | LoC403 뒤 공식 `archive.org/aboutsearch.htm`, `help/json.php` 확인하여 원 계획의 Internet Archive 후보를 `primary_archive.py`로 추가 중. E10의 LoC 단독 우선 범위를 대체할 예정이며 tracked계획 갱신은 아직 미확인. |
| E20 | PR 병합 상태·새 PR 기반 확인 | 부모 보고 | 실제 GitHub 재조회상 PR8/9 모두 merged. origin/main은 PR8의 `ad8f583`까지만이며 PR9는 이전 feature 대상 병합으로 main 미포함. 새 PR은 shared-archive 위 stack 후보. 최종 대상·head는 미확정. |
| E21 | 평가 언어 범위 명확화 | 부모 정정 | 고정45질의는 v1의 영어32/한국어8 + 역사보충 영어4/중국어1. 한국어8을 역사보충에 중복 산입하지 않는다. |
| E22 | 22도구 전송 스모크 통과 | 영수증 직접 확인 | `checks/transports-r1.json`: Python3.12.16, STDIO/루프백HTTP 각22도구, 합성 보관함·실제TCP·인증/Origin/로컬파일 거부·자식 회수/포트 종료 통과. 원격 웹 요청0, 사용자 보관함과 격리. 부모는 Korean infix 합성 호출 포함을 보고. 후속 IA 변경 전 r1이며 운영 원격 호출이 아니다. |
| E23 | IA 추가·실제 검색과 날짜 오류 수정 | 일부 직접 확인·후속 검사는 부모 보고 | `live-archive/receipt.json`: 영어/한국어 각3건 성공, 프랑스어+1900이전은 오류0건. 부모는 별도1회 `date-failure-raw.json`에서 ISO colon 날짜 문법 오류를 확인하고 date-only 수정 및 request_rejected 회귀94 pass를 보고. `date-fixed-response.json`의 수정 후 같은 프랑스어 검색은3건 성공. IA는 최초3회+좁은 오류진단/수정확인2회=총5회, LoC3회와 합계8회. 본문0·metadata-only이며 결과의 원전성/권리를 인증하지 않는다. |
| E24 | 서비스·문서 통합 및 최종 검사 대기 | 부모 보고·문서 일부 직접 확인 | 2자료원 aggregator는 한 자료원 실패와 다른 성공 결과를 함께 보존, REST/CLI/프록시22도구 연결. README/API근거/MAINTENANCE/NOTICE 갱신. tracked 계획은 이제 IA 연결 및 진단 예산 예외를 명시함을 직접 확인. 전체 pytest r1은 시작 뒤 제품이 변경되어 최종 고정 검사가 아니며, 완료 후 관련/필요한 전체 재검사와 Claude 검토를 진행할 예정. |
| E25 | 제품 체크포인트·draft PR10 | HEAD 직접 확인·원격 상태는 부모 보고 | `0ce30e079bc2e9d84df555509d511bb0cfbb3836` commit/push. PR10 `https://github.com/mogim0916/local-research-crawler/pull/10`, base `feature/shared-archive-20261207`로 검색 변경만 분리. CI119/run47807634342 진행 중. PR은 블라인드·모델 검토·CI 뒤 ready 여부 판단 예정. |
| E26 | 로컬 전체 r1 및 후속 검사 결과 | 로그 직접 확인 | `checks/full-r1.txt`: 3,804 pass·7 skip·경고6·341.83초. 실행 중 후속 변경이 있어 정확한 최종 head 전체 검증은 아님. `checks/primary-r2.txt`: 후속 API162 pass·경고4·3.90초. 부모는 전체 Ruff·git diff check 통과를 보고. |
| E27 | desktop r1 통과와 셸 후속 오류 분리 | receipt/로그 직접 확인 | `checks/desktop-r1/receipt.json`, `desktop-r1.txt`: tools22·UI security·archive flow·single instance·transport boundary·shutdown·logs redacted 모두 pass. 부모는 이후 잘못된 workflow 파일 Get-Content 때문에 셸 최종exit1이었다고 보고. smoke 자체 실패와 구별함. |
| E28 | Claude 최종 코드 검토 시작 | 호출 설정 직접 확인·판정 대기 | `claude-review-1/planning-invocation.json`, `source-manifest.json`, `working.diff`. 계획과 같은 session `ce99a838-21e3-4c00-96f9-e724c81baa2c`를 resume. Opus5.5/xhigh/1M·Read/Glob/Grep·strict MCP·자식환경만 유지. 최종 판정·완료는 아직 없음. |
| E29 | Claude 코드 R1 request_changes | 판정문 직접 확인·호출 완료는 부모 보고 | `claude-review-1/review.md`: P1없음·P2 3개(기능어 필수화, S1 사전 앞50,000어휘 편향 미고지, S2 잘못된 입력/미지원 필터를 요청 실패로 분류). 읽기 전용26도구호출·직접 검사/해시 계산 없음. 부모는 실제27턴·success를 보고. 블라인드 품질은 당시 판정에 미포함. |
| E30 | R1 지적 및 인접 권고 수정 | 일부 직접 확인·구현/개별 검사는 부모 보고 | 기능어2사례 오거부 재현 뒤 stoplist+빈집합fallback, 혼합 Han/CJK fallback·회귀139 pass. S1은 선택b: 사전 첫50,000어휘/마지막 실제검토어 `examined_through` 노출과 후순위누락 회귀. `archive-korean/r2-validation.json`에서75 pass·새8천문서 p95 0.1140~0.1349초·값/스키마/DB SHA보존 직접 확인. S2 공유필터/언어별칭·호출전 검증·attempted·403쿨다운·unsupported_filter·원문오류 미반사. compact `routing_details`로 K2 안내, 영어다중어분야별칭·서버IA안내 보완. |
| E31 | R1 수정 관련 검사·영어 동일성 | 로그/영수증 직접 확인 | `checks/review-fixes-r2.txt`:498 pass·경고4·5.28초. 부모 Ruff통과 보고. `checks/english-differential.json`: 합성영어200/200 출력 완전일치, 품질 효과 증거는 아님. |
| E32 | 첫 K1 후보 블라인드 판정·사전 수용 실패 | 요약 직접 확인 | `benchmark/first-candidate-gate-summary.json`: 동일 기준선pool에서 KO nDCG .811179→.823599, EN .932865 동일, 전체 .908528→.911012, 역사 무관10% 동일·전체/KO recall 동일. 그러나 고정 절대KO .863에 미달하여 K1_acceptance=false. 부모는634판정 완료를 보고. 이전 기준을 조용히 완화하거나 합격으로 기록하지 않는다. |
| E33 | live 품질/지연의 공급자 교란 | 요약 직접 확인 | `benchmark/live-summary.json`와 E32: liveKO .907517, EN .909808·recall하락·역사무관24%. OpenAlex v1 성공34/40→10/40, 역사5/5→0/5 및429/쿨다운이 달라 순위 효과로 단정 불가. live평균11.1167→10.2633초는 당일·같은키조건의 수치이며 replay 시간이 아님. |
| E34 | gate 실패 뒤 계획자 후속 판단 | 부모 보고·미결 | `claude-gate-plan/` 같은Opus5.5/xhigh/1M·읽기전용 최대6턴 호출 중. 현재 K1채택/새변형 미정이며 최종모델·전체·CI·고정후검증 대기. |
| E35 | R2 체크포인트·첫 CI 성공 | HEAD/보고서 직접 확인·원격은 부모 보고 | `f57ce5e0be1453ef26d82981fc3e84aec723d8f7` commit/push, PR10 draft유지. `docs/benchmarks/search-improvement-20261207.md`에 첫후보 실패·검사 한계 기록. 직전0ce30e0의 CI119 성공은 R2 검증과 분리. |
| E36 | R1 수정 후 블라인드 판정 재사용 범위 확인 | 영수증 직접 확인 | `benchmark/r2-query-terms-equality.json`, `r2-replay-equality.json`:45/45 주제어·top10·반환결과 동일, 요청옵션변경0·누락0·네트워크0·소스102개 SHA검증. 한국어8건의 compact `routing_details`만 envelope에 추가. 따라서 .823599의 기존 수용 실패는 그대로다. |
| E37 | 원전 메타데이터 표본 한계 확인 | 부모 보고·보고서 직접 확인 | IA공개9건의 제목/설명 확인에서 영어Newton표본은2차연구·eng표시/스페인어설명 혼재, 한국어는 북한연감/잡지 등. 모두 원전·한국사 전반의 균형·진위를 보증하지 않으며 본문0 유지. |
| E38 | 후속 연구·문서 갱신 대기 | 부모 보고 | 후속 계획자 결론은 아직 없고 posthoc4arms는 준비만·실행0·추가네트워크0. CURRENT_STATE/IMPROVEMENT_PLAN은 최종 채택·검사 뒤 부모가 갱신 예정. |
| E39 | 후속 계획 결정: C진단+B한번만 | 결정문 직접 확인·완료는 부모 보고 | `claude-gate-plan/review.md`: 실제 읽은 것은 집계2파일, 개별 문헌/정답은 보지 않음. 부모는3턴success·읽기전용 보고. C교차재정렬은 필수진단, B는 KCI/kci:* 기여2.0만 추가하는 후보1개를 사전등록 후1회 허용. 기존 .863 문턱 완화 금지. B실패 시 ranking.py를1675efb 바이트동일 복구하고 hangul routing hooks 제거, lexical부분만 별도 배송도 불허. |
| E40 | B사전등록·고정 체크포인트 | 등록파일/HEAD 직접 확인 | `tmp/search-improvement-20261207/retry-b/preregistration.json`, `r2-to-b.diff`. 11:27:39.245505Z에 B replay 전 등록, ranking SHA `0aa683b68f253e8230bb8ef6a6cb06e500f099f812096ed44fef59320dc6d313`, 추가네트워크0. `87c471d7d036153b164bb8d3a441b26667ee8cb9` commit/push는 부모 보고·HEAD는 직접 확인. 관련48 pass는 부모 정정 보고. |
| E41 | 계획의 한계·재시도 판정 규칙 | 결정문 직접 확인 | 절대 .863은 다른시기/판정자/KCI조건/정규화에서 와 직접비교 한계가 있는 계획이었음을 계획자가 인정하되 문턱은 유지. 순차live baseline→candidate가 rate-limit를 소진한 것은 계획자의 추론이며 네트워크 교란과 구별. B는 poolA KO≥.863/기준선·EN32+역사5 top10정확동일·전체낙폭≤.01·전체/KO recall비감소, poolB KO≥기준선 모두 필요. 후보 선택은 집계후 가설이라 약한 근거임을 명시. |
| E42 | C/B오프라인 평가 진행 | 부모 보고·결과 대기 | 두 보존pool replay·새 opaque 항목만 기존8 독립판정자 추가채점 예정. 변형추가/네트워크추가 없음. 새점수·최종채택은 아직 없음. |
| E43 | B최종 불합격·기각 | 요약 직접 확인 | `benchmark/retry-b-final-gate-summary.json`: poolA KO .811179→.834733(4개선·0악화·4동일), .863미달. poolB .906723→.906723(8동일). 원K1 .823599 불합격 불변. 기존634판정/9파일 bytes보존+새3항목=637·누락/잘못된판정0은 부모 보고. 추가네트워크0, 상수추가튜닝 없음. |
| E44 | C진단에 따른 인과 표현 정정 | 요약/보고서 직접 확인 | 같은poolB 안에서도 KO핵심recall은 기준선 .21875→K1/B .18750으로 낮아졌다. 한국어 live재현율 저하를 전부 공급자 탓으로 돌릴 수 없으며 일부 순위기인이다. EN32/역사5는 같은pool내 결과동일. E33의 공급자교란은 유지하되 인과 주장을 한정한다. |
| E45 | 순위 원상복구·최종 범위 고정 | 영수증/HEAD/최종diff 직접 확인 | `retry-b/rollback-receipt.json`: ranking.py의 baselineGitblob/working SHA가 모두 `a842fce478311d8965146dfe2fde2a2b82791391936a5e909dfccf54c0d579fe`, equal=true. scholarly의 hangulhooks 제거. K2 compact안내는 서비스투영으로만 유지. `aa597e793c87e473dcda0e45b99b548c0c88cee5`를 직접 확인. |
| E46 | 최종 채택 내용·관련 검사 | diff/테스트/문서 직접 확인·검사수치는 부모 보고 | S1 한글보관함중간검색, K2 한국어/역사분야명과 원전후보안내, S2 LoC/IA metadata22도구만 채택. 최종 `test_korean_routing.py`9검사 확인, 실험 ranking검사는 제품에서 제거하되 Git/snapshot근거 보존. 관련156 pass·Ruff는 부모 보고. SEARCHPLAN/IMPROVEMENT/benchmark/MAINTENANCE는 미해결 한국어 관련도 목표를 명시. |
| E47 | 최종 고정검사·폐쇄검토 시작 | 부모 보고·대기 | aa597e7의 전체/전송/desktop/CI와 기준선45replay동일성 확인 중. PR10 draft 유지·최종Claude검토 예정. 운영/설치판/환경/DB변경0 보고. |
| E48 | aa597e7 고정 Ruff·전송·desktop 통과 | 영수증 직접 확인 | `checks/ruff-final-aa597e7.txt`:통과. `transports-final-aa597e7.json`:STDIO/루프백HTTP22도구·합성격리·원격웹요청0·통과. `desktop-final-aa597e7/receipt.json`:22도구·security/lifecycle/logs 통과. 전체pytest는 진행중·CI/Claude최종 대기. 부모는 CURRENT_STATE에 개발22/운영21·실험기각·미해결·새검사대기를 갱신했으며 aa이후 소스변경없음을 보고. |
| E49 | Claude R2 조건부 코드 승인 | 판정문 직접 확인·호출완료는 부모 보고 | `claude-review-2/review.md`:aa597e7에 `approve_code_pending_validation`, 열린P1/P2=0·R1 모두closed, P3문서/공백입력/unsupported 상태 권고. 읽기전용20도구·검사/해시계산 미실행. 부모는21턴success 보고. 당시전체/CI 미완료라 최종approve는 아님. |
| E50 | aa597e7 고정 전체 통과 | 로그 직접 확인 | `checks/full-final-aa597e7.txt`:3,994 pass·7 skip·경고6·335.71초. R2판정 이후 완료를 구별. 이후711 제품수정이 있어 그 판본의 최종전체검사로 대체하지 않는다. |
| E51 | P3문서·CJK붙여넣기 공백 수정 | diff/테스트 직접 확인·관련검사는 부모 보고 | `7110551b81a5e393b860b31c68f1cc0d43620eb7` HEAD직접확인. aa597e7 이후 제품변경은 `primary_filters.py` 하나: Unicode Zs만ASCII공백으로 바꾸고 U0085/U200B거부 유지. `test_primary_filters.py`4사례 직접 확인. 관련361 pass·경고4·Ruff통과는 부모 보고. README/IMPROVEMENT의 오래된 문장·benchmark빈제목/과거힌트 표현도 수정. |
| E52 | 711 최종 검사·폐쇄 검토 대기 | 부모 보고 | 711 exact전체/Ruff/22전송/desktop/CI를 새로 실행 중. ranking/라우팅/기존provider/보관함은 aa이후동일. Claudeclosure는 좁은diff·완료검사/CI·현재기록3파일을 읽고 최종판정 예정. 추가순위튜닝 없고 학술관련도 미해결 유지. |
| E53 | 711 고정 로컬 검사 통과 | 로그/영수증 직접 확인 | `checks/full-final-7110551.txt`:3,998 pass·7 skip·경고6·337.19초. `ruff-final-7110551.txt`, `transports-final-7110551.json`, `desktop-final-7110551/receipt.json` 모두pass·22도구. 운영전송/실제설치판갱신과 구별. |
| E54 | CI127 Windows실패·Ubuntu성공 | 부모 보고·진단 직접 확인 | run47813884598:Ubuntu3,883 pass·122skip·경고6·103.58초, Windows1fail·3,961pass·43skip·경고6·288.24초. 냉각힌트ceil가3601이 되어 테스트상한3600을 넘김. `checks/ci127-clock/diagnosis.json`은 clock496.01404212637914에서 remaining3600.0000000000005→ceil3601을 재현. 초기0..10초 탐색은 반례없었음도 보존. CI전체green 아님. |
| E55 | 테스트 시계 결정화·동일 제품소스 유지 | diff/로그 직접 확인 | `000594fa509c9fd321a3bd7a7743982d4135100f`는 LoC/IA의 격리cooldown테스트에 clock0.0주입만 수정. 711 대비diff는 테스트2파일뿐·runtime src변경0. 기존전진fakeclock pacing검사는 유지. `ci127-clock/targeted.txt`:349 pass·1.39초, Ruff통과는 부모 보고. 새정확HEAD CI대기, 동일runtime/관련349/새CI전체로 검증하며 로컬전체 반복은 하지 않음. |
| E56 | 최종 source/test 동결과 회귀증명 연결 | manifest/영수증 및 SHA 재계산 직접 확인 | `checks/final-product-manifest-000594f.json`:src/tests/smoke299파일·미커밋제품변경0·runtime src711동일·학술검색10구성파일aa597e7동일·ranking baseline exact. 기록자도299파일SHA를 재계산해 불일치0·HEAD일치·runtime src diff0을 직접확인. `benchmark/final-delivery-benchmark-receipt.json`은 aa의45auto-routing질의 top10/결과/envelope baseline동일·네트워크/누락0·102소스SHA확인이다. 새live가 아니라 해당컴포넌트동등성으로 연결하며 K2명시별칭은45질의밖. CI129/run47815199152는 부모보고로진행중. |
| E57 | 정확HEAD CI129 전단계 성공 | 영수증 직접 확인 | `checks/final-ci129-receipt.json`:head000594fa…100f·run47815199152·completed/success. Windows3,962pass·43skip·경고6·333.72초, Ubuntu3,883pass·122skip·경고6·120.39초. Lint·Node·전송·desktop·wheel·catalogue·cleanvenv 전단계성공. CI127의 원실패와 테스트시계수정은 보존한다. runtime711 로컬3,998/7skip·관련349/동일성 연결과 정확HEADCI를 구별하며 Claude최종승인만 남음. |
| E58 | Claude 최종R3 approve | 판정/호출 직접 확인 | `claude-closure-3/{review.md,planning-invocation.json}`:실제Opus5.5/xhigh/1M·CLI2.1.337·읽기전용·12턴·exit0·success·is_error=false·문맥1,000,000. 11회읽기도구로검사기록을확인했고 직접검사/SHA계산은하지않음. 열린P1/P2=0·R1모두closed·R2조건완료·코드approve. user_goal_status=partial·한국어학술관련도UNRESOLVED·S1K2S2만채택을명시. 비차단P3 unsupported_filter전체상태정책은공개된잔여권고. |
| E59 | PR10 ready전환·최종299파일재확인 | receipt/SHA재계산 직접 확인 | `pr10-ready-receipt.json`:12:10:58Z·draft=false·open·merged=false·head000594fa…100f·base shared-archive1675efb. 기록자가299파일SHA를다시계산해불일치0/제품HEAD일치를확인. receipt당시PR본문에옛aa검사/최종검토진행중문구가남아있음을부모에전달했고 root는문서/PR최종요약마감을담당한다. 제품/운영추가변경없음. |
| E60 | PR본문 최신화·전달문구 폐쇄 | 최종receipt 직접 확인 | `pr10-final-description-receipt.json`:12:12:16Z·open·draft=false·merged=false·제품head000594f 유지. 본문을000(runtime711)·로컬3998/7skip·CI129양OS전단계성공·R3approve·학술관련도미해결·S1K2S2·운영21미배포로갱신했다. E59의옛본문receipt는보존하며최신문구불일치는해소됐다. 문서전용후속commit예정과제품검사기준을구별한다. |

## 구현·검사·검토 현황

첫 코드 검토는 request_changes이고 최종 폐쇄 판정은 대기다. 첫 K1과 단한번의 B 모두 .863 문턱 미달로 기각했으며 E45에서 순위 파일의 기준선 bytes복구를 확인했다. 최종 제품에 한국어 학술 관련도 향상 실험을 채택하지 않았다. E36은 R1수정 후 기존후보 판정 재사용을 증명하지만 채택 승인과 구별한다. 고정aa597e7의 최종 전체/전송/desktop/CI·기준선replay증명은 E47 진행 상태다.

S1은 전수 검색이나 영구 색인이 아니다. 기존 list 반환형의 빈 결과는 보조 검색 중단 경고를 담을 수 없으므로 도구 설명에 한계를 명시하고 결과가 있으면 세부 진단을 붙이는 조정이 계획에 기록됐다. S2는 LoC와 IA 목록의 언어·형식 필터이며 번역·본문 판독·권리 인증이 아니다. IA는 texts만 검색하고 책·신문·필사본 하위 분류를 보장하지 않는다. LoC의 현 네트워크403은 실패로 남는다.

## 운영 경계

기록자는 운영 변경을 하지 않았다. E04~E08 시점 부모 보고도 운영 DB·서버·설정 변경 없음이며, 디스크 정리도 없다. 코드 작성, 설치판 작성, 설치, 프로세스 재시작, 실제 원격 호출은 각각 분리해 기록한다.

## 최종 대조

제품범위·실험기각/복구·실제metadata확보/실패·299파일동일성·로컬검사·정확CI129·ClaudeR3·PRready/본문최신화까지 요청11항목을 대조했다. 결과는 **7확인/4제한검증/대기0**, 이와 별개로 **한국어 학술 관련도 목표1개는 미해결**이다. 채택범위의 새확정 제품불일치0·새필수제품수정0·전달문구새불일치0, 열린P1/P2=0이다. 코드패치는전달가능하지만전체사용자목표완료로판정하지않는다. 최신인계는현재제품000594f/운영21/개발22·S1K2S2만채택·K1미해결과복붙용리뷰시작문구를제공한다. 부모의최종문서전용commit이후HEAD가바뀌어도제품검사기준000594f와구별해야한다.
