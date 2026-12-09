# 검색 개선 리뷰 인계 — 2026-12-07

상태: 최종 제품 기준 `000594fa509c9fd321a3bd7a7743982d4135100f`. 로컬 고정 검증·제품 동일성·정확 CI129·Claude R3 **approve**·의도 대조 완료, [PR10](https://github.com/mogim0916/local-research-crawler/pull/10)은 **ready for review·미병합**이다. 사용자 목표는 부분 달성이며 한국어 학술 관련도 목표는 미해결이다. 이후 문서전용commit과 제품검사기준을 구별한다.

## 새 리뷰 세션에 붙여 넣을 시작 문구

> `C:\Users\machu\로컬 크롤러 개발`의 검색 개선 후속 리뷰를 진행해 주세요. `AGENTS.md`, `docs/CURRENT_STATE.md`, `docs/reviews/search-improvement-20261207/`의 세 파일과 `docs/SEARCH_IMPROVEMENT_PLAN.md`, `docs/benchmarks/search-improvement-20261207.md`, `docs/PRIMARY_SOURCE_APIS.md`를 먼저 읽어 주세요. 기준1675efb부터 최종000594f까지 diff를 검토하되 운영 자료·비밀값은 읽거나 수정하지 마세요. 실제 채택은 S1·K2·S2입니다. K1·B는 기각·기준선 복구했고 한국어 학술 관련도 목표는 미해결입니다. 코드 검사와 실험 실패, 운영 미배포를 분리해서 판정해 주세요.

## 최종 제품과 요청 범위

초기 기준은 `1675efbd2fe6b3ccf6588d8be4c86127dd4a3e4d`, branch는 `feature/korean-search-expansion-20261207`다. PR10은 base `feature/shared-archive-20261207`인 별도 stack이다. 부모의 재조회상 PR8/9는 merged지만 PR9는 이전 feature에 병합되어 main에는 PR8까지만 포함됐다. `pr10-ready-receipt.json`과 `pr10-final-description-receipt.json`에서 draft=false·open·merged=false·제품head000594f를직접확인했다. 처음ready receipt에남은옛aa검사/검토진행중문구는최종description에서000/runtime711·로컬3998·CI129·R3approve·미해결범위로최신화완료했다. 옛receipt도보존한다.

실제 채택한 것은 다음 세 항목이다.

- **S1 보관함 한글 합성어 중간 검색**: exact→prefix 뒤 TEMP어휘 보조검색. 현대 한글3~32음절 질의이며 사전순 첫50,000개 한글 시작 어휘에 한정한다. 한도/마지막 검사어 `examined_through`를 결과에 표시하나 뒤쪽 어휘를 놓칠 수 있고 빈 list에는 진단을 담지 못한다. 합성8천문서(본문4,480,009자·DB27,631,616B) p95 0.1140~0.1349초, 값·스키마·DB SHA보존을 확인했다. 운영 약3GB의 속도·전체 재현율·frozen SQLite는 미측정이다.
- **K2 분야명과 안내**: 한국어·역사 분야 별칭, 원 요청/해석 보존, 인문 원전후보 도구 안내를 full/compact에 제공한다. compact는 service투영만 바뀐다. 새 학술 색인이나 전 분야 품질 인증은 아니다.
- **S2 원전 후보 metadata**: LoC/IA 첫 bounded페이지·언어/자료형식/연도 필터·공통 입력검증·실제 요청 여부·403/429쿨다운을 제공한다. MCP·REST·CLI·웹앱 프록시/selftest를 연결해 개발22도구다. IA는texts만 대상으로 한다. 한국공식 고전API·신규UI화면·자동번역·OCR/전사는 범위 밖이다.

**한국어 학술 관련도 목표는 미해결이다.** 첫 K1과 단한번의 B 모두 기각되어 `ranking.py`는1675efb의 bytes로 복구했고 hangul 순위 hooks도 제거했다. 최종 패치가 한국어 학술 순위를 개선했다고 말하지 않는다. 기존 운영 서버·설치판은21도구이며 이번에 갱신하지 않았다. 배포/재시작/Plugins Refresh/운영 원격 호출을 수행했다고 주장하지 않는다.

## 실제 자료원 확인과 한계

LoC 실제3회는 모두403·0건·본문미판독으로 실패했다. 우회하지 않았다. IA는 영어/한국어 각3건, 프랑스어 날짜식 오류 수정 후3건을 반환했다. IA총5회는 첫3회와 좁은 오류진단/수정확인2회다. 실패/수정 전후를 보존했다. 제목/설명에는2차연구·언어 표시 불일치가 있어 모두 원전이라고 할 수 없다. 원전성·권리·언어 품질·한국사 균형은 미인증이며 본문0이다. 근거는 `tmp/search-improvement-20261207/live-primary/`, `live-archive/`, S1은 `archive-korean/r2-validation.json`이다.

## 실험 기각·복구와 최종 동등성

고정45질의는 v1 영어32/한국어8 + 역사 영어4/중국어1이다. 버전을 가린 독립8분과 metadata판정은634개와 새3개를 합쳐637개다. 기존9판정파일 bytes보존·누락/잘못된판정0이며 원문/과학적 타당성 평가는 아니다.

| 동일 후보군의 한국어 nDCG@10 | 기준선 | 첫 K1 | B |
| --- | ---: | ---: | ---: |
| poolA | 0.811179 | 0.823599 | 0.834733 |
| poolB | 0.906723 | 0.907517 | 0.906723 |

K1·B 모두 poolA 사전절대0.863에 미달했다. B는11:27:39Z replay전에 등록한 KCI순위기여2.0 한 후보만 허용했고 추가네트워크0·추가변형0이다. 기준을 사후 완화하지 않았다. poolB의 한국어 핵심recall은 기준선0.21875→K1/B0.18750으로 낮아졌으므로 한국어 live재현율 저하를 전부 공급자 탓으로 돌리지 않는다. 영어32·역사5는 같은pool내 결과가 정확히 같다.

live의 OpenAlex성공은34/40→10/40, 역사5/5→0/5로 달랐다. live점수·평균11.1167→10.2633초를 순위/속도 향상으로 인증하지 않는다. 순차실행이 한도를 소진했다는 설명은 계획자 추론이다. 타시기/다른 정규화의0.863을 절대문턱으로 정한 계획 한계, 작은8질의·집계후 재시도 편향도 남긴다.

`benchmark/final-delivery-benchmark-receipt.json`은 aa597e7의45질의 auto-routing replay가 baseline top10·반환결과·응답 envelope와 전부 같고 네트워크/입력누락0임을 확인한다. `checks/final-product-manifest-000594f.json`에서 현재 학술검색10구성파일이 aa597e7와 같고 전체runtime src는7110551와 같음을 연결한다. 기록자도299개 manifest파일 SHA를 직접 다시 계산해 불일치0, 현재HEAD일치, ranking SHA `a842fce478311d8965146dfe2fde2a2b82791391936a5e909dfccf54c0d579fe`를 확인했다. 이는 **새711/000 live측정이 아니라 오프라인 회귀·컴포넌트동등성 증명**이다. K2명시별칭의 새동작은 고정 auto-routing45질의 밖이다.

기각/사전등록/판정/복구 근거는 `benchmark/{first-candidate-gate-summary.json,retry-b-final-gate-summary.json,final-delivery-benchmark-receipt.json}`와 `retry-b/{preregistration.json,r2-to-b.diff,rollback-receipt.json}`이다. 실험전용 테스트는 제품에서 제거했지만 Git/snapshot·원판정·실패증거는 보존했다.

## 코드 검토와 최종 검증

지정 Claude Code 실제Opus5.5/xhigh/Autocompact1M, Read/Glob/Grep만 사용하고 strict emptyMCP·자식환경만 적용했다. 계획21턴success, R1 27턴success·request_changes(P2세개), 후속 gate계획3턴success, R2 21턴success·`approve_code_pending_validation` 뒤 **최종R3 12턴success·approve**다. `claude-closure-3/{review.md,planning-invocation.json}`에서실제모델/1M·exit0·is_error=false·읽기전용·열린P1/P2=0·R1모두closed·R2조건충족을직접확인했다. 검토자는11회읽기도구로증거를확인했고직접검사/SHA계산을하지않았다. R1은 순위기각/복구·S1한계공개·S2공통검증으로 닫았다. R2의 P3문서모순과 Zs공백입력도수정했다. `unsupported_filter`의전체partial/error표시는공개된비차단권고로남는다. 이전근거는 `claude-plan/`, `claude-review-1/`, `claude-gate-plan/`, `claude-review-2/`에보존한다.

동일runtime7110551의 고정 로컬 전체는 **3,998 pass·7 skip·경고6(337.19초)**이며 Ruff·STDIO/루프백HTTP22도구·격리desktop22도구도 통과했다. `checks/full-final-7110551.txt`, `ruff-final-7110551.txt`, `transports-final-7110551.json`, `desktop-final-7110551/receipt.json`을 기록자가 직접 읽었다. 합성격리·원격웹요청0이며 운영전송과 구별한다.

CI127은Ubuntu3,883 pass/122skip, Windows1fail/3,961pass/43skip로 전체green이 아니었다. 부동소수시계 때문에 cooldown힌트가3601로ceil되어 테스트상한3600을 넘겼다. `ci127-clock/diagnosis.json`에 반례와 초기탐색실패를 보존했다. runtime을 바꾸지 않고 격리테스트의 시계만0.0로 고친000594f는관련349 pass·Ruff통과다. 기존전진fakeclock pacing검사는 유지했다. 제품동일성을 근거로 로컬전체를 불필요하게 반복하지 않고 정확HEAD의 새CI전체로 검증했다. 이전CI119/aa전체/r1전체는 최종HEAD 검사로 전용하지 않는다.

정확000594f의 [CI129](https://github.com/mogim0916/local-research-crawler/actions/runs/47815199152)는 **전단계성공**이다. Windows3,962 pass·43skip·경고6(333.72초), Ubuntu3,883 pass·122skip·경고6(120.39초). Lint·Node·22도구전송·desktop·wheel·catalogue·cleanvenv도 모두성공이다. 기록자는 `checks/final-ci129-receipt.json`의head/결론/단계/수치를 직접확인했다. 플랫폼/clone자료 skip이므로 전체자료품질 인증은 아니다.

## closeout과 운영 보존

최종 의도 대조는 **11항목 중7확인·4제한검증·대기0**, 채택범위의 새확정 제품불일치0·새필수제품수정0·전달문구새불일치0·열린P1/P2=0이다. 마지막에도299개제품파일SHA를재계산해불일치0을확인했다. **학술 관련도 목표 미해결은 별도로 유지한다.** R3도 user_goal_status=partial·S1K2S2만채택·한국어학술관련도UNRESOLVED를명시했다. PRready와코드승인은전체사용자목표완료가아니다. 추가사용자승인/화면확인을필수gate로만들지않는다.

운영서버·설치판·env·DB·원문 변경0이라는 부모보고가 유지된다. HTTP원본은DPAPI/SHA로 보호보존했고 기록자는 비밀값을 읽지 않았다. 기록자가 수정한 것은 이폴더의 세파일뿐이다. 이력·실패·원인가설·검증시점은 `SESSION_RECORD.md`, 요청별 상태는 `REQUEST_COVERAGE.md`에 있다.
