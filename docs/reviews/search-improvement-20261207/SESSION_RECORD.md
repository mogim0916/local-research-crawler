# 검색 개선 세션 기록 — 2026-12-07

상태: revision-1 검토용 기록(E24까지). 최종 구현·검증·요청 대조 전이며 후속 품질 점수·검토를 추가할 예정이다. 기록자는 제품 코드와 운영 환경을 수정하지 않는다.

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

## 구현·검사·검토 현황

현재는 계획 완료와 원인 진단까지 직접 확인했고, 제품 구현·관련 검사 일부는 부모 보고다. 전체 검사·전송 스모크·블라인드 품질 결과·최종 Claude 검토 판정은 미완이다. 순위 수용 기준은 한국어8 nDCG@10 ≥0.863 및 당일 기준선 이상, 영어32·전체40 하락≤0.01, 역사5 무관 비율 증가 없음, 전체/한국어 핵심 재현율 감소 없음, 평균 live 지연 증가≤1초로 계획에 명시됐다. 미달 시 순위 상수는 되돌리고 기각 근거를 남긴다. 이전 상태 문서의 한국어 검색 수치는 배경이며 이번 효과가 아니다.

S1은 전수 검색이나 영구 색인이 아니다. 기존 list 반환형의 빈 결과는 보조 검색 중단 경고를 담을 수 없으므로 도구 설명에 한계를 명시하고 결과가 있으면 세부 진단을 붙이는 조정이 계획에 기록됐다. S2는 LoC와 IA 목록의 언어·형식 필터이며 번역·본문 판독·권리 인증이 아니다. IA는 texts만 검색하고 책·신문·필사본 하위 분류를 보장하지 않는다. LoC의 현 네트워크403은 실패로 남는다.

## 운영 경계

기록자는 운영 변경을 하지 않았다. E04~E08 시점 부모 보고도 운영 DB·서버·설정 변경 없음이며, 디스크 정리도 없다. 코드 작성, 설치판 작성, 설치, 프로세스 재시작, 실제 원격 호출은 각각 분리해 기록한다.

## 최종 대조

미실시. 최종 제품 기준, 실제 검사, 검토 판정, 남은 한계를 받은 뒤 `REQUEST_COVERAGE.md`와 함께 대조한다.
