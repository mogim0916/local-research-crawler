# 의도 대비 구현 독립 점검 — 진행 중

최신 상태: **Claude R2는 request_changes**다. 원래 P2 다섯은 해소됐고(P2-4는 원 재현 범위), 신규 **R2b-P2-1 한 건은 root의4760수정·관련검사뒤 독립 재검토를 기다린다**. 아래의 20/4는 그 전 진행 중 의도 대조 스냅샷이며 새 최종 판정이 아니다.

- 추적 사본 경로: `docs/benchmarks/web-app-intent-review-20261206.md`. 로컬 원본은 tmp/web-app-expansion-20261206/handoff/intent-review.md·json이다. 공개 발화 MD/JSONL은 로컬에만 보존하며 Git에 올리지 않는다. 여기에 참조한 tmp의 실행 근거는 clone에 없을 수 있다.
- 같은 지속 기록자가 제품 구현에 참여하지 않고 읽기 전용으로 대조했다. 제품·테스트·replay를 실행하지 않았고 운영 자료·외부 네트워크에 접근하지 않았다. 공개 발화 기록 API와 지정 파일만 읽었다.
- 기준은7b95최초대조→d4진단수정→최신`92b19b7cf1e71642d92c5ac3e667d540a293c84a`UIdelta다. 기준286파일과이후d4manifest282파일의모집단을구별했고,최신비교에서는app.js만달랐으며현재assetSHA가수동GUI source-binding과일치했다.

**이전 진행 중 대조 스냅샷은 확인 20·미완 4**였다. 그 뒤 도착한 R2 최종 보고서는 신규 보존 P2 1건을 열었으며 이를 최신 상태로 별도 기록한다. 최초 17/6/1 → 진단 수정 뒤 18/6/0 → EPUB 정량·새 수동 GUI 근거 뒤 20/4/0으로 갱신한 이력을 보존한다. 제품 완료·무결함 인증·Claude 최종 승인은 아니다. 남은 흐름은 **R2 closure·최종 R3·PR·마지막 delta**다.

사용자가직접정한것은아이콘흐름·모델역할·1M호출·정정한13:50Claude재개다. M1–M4세부범위/수용수치/보안구조는계획자가요청안에서정한설계이며개별사용자승인으로소급하지않는다.

최신92b19의 **CI72(run47607671653)는양OS모든단계성공**이다. Windows **2,762 pass·42 skip·경고4(119.46초)**,Ubuntu **2,761 pass·43 skip·경고4(42.89초)**이며 Ruff·STDIO/HTTP21·desktop·wheel자산·fresh-venv desktop을포함한다. CI70/71과d4로컬전체2,802 pass·2 skip·경고4(106.37초)는별도이력이다. clone의raw/platformskip과PCsymlink2skip도구별한다.

EPUB정량은정적합성source-body textContent근사이며CSS/브라우저/실제책전체QA가아니다. 새GUI는root가prelaunch한host를사용자가아이콘재클릭으로새탭에서종료한관찰이며새콜드스타트가아니다. 이전무변화관찰을성공으로바꾸지않는다.

## 항목별 직접 대조

### I01 · 확인됨 — 요청 1: 분과·언어별 실제 사용으로 우선 보완점 파악

사용 과제로 우선 보완점을 찾겠다는 이전 단계 의도와 보고서가 맞는다. 581건은 본문 과학적 검토가 아니다.

- 소스/문서: `docs/benchmarks/usability-20261205.md:7` — 8분과/8언어와 고정32과제·64검색·581메타데이터 판정; 제품 성능 인증과 구별.
- 근거: `docs/benchmarks/usability-20261205.md` — 사용 평가 방법·집계·한계를 직접 읽음; `tmp/web-app-expansion-20261206/handoff/session-visible-messages.jsonl` — 사용자 최초 분과별 평가 요청 원문 확인.
- 남은 일·한계: 과거 모든 내부 에이전트 도구 원문을 다시 열람한 것은 아니다.

### I02 · 확인됨 — 요청 2: 명확한 계획에 따라 Sol 작업자가 수정

계획 뒤 구현이라는 앞선 의도가 문서와 현재 남은 구현으로 확인된다.

- 소스/문서: `docs/USABILITY_FIX_PLAN.md:11` — 부모 계획/검토와 Sol 작업자 역할; `src/local_crawler/providers/kci.py:298` — 정확한 No Data의 정상 빈 응답 분기; `src/local_crawler/scholarly_landing.py:373` — Nature 초록/구독미리보기 본문 거절.
- 근거: `docs/benchmarks/usability-fixes-20261206.md` — F1~F7 구현·원문재현·17도구 회귀 요약 직접 읽음.
- 남은 일·한계: 옛 2,127건 검증을 현재 0.4.0 인증으로 재사용하지 않는다.

### I03 · 확인됨 — 요청 3~4: Astra 독립 검토·수정·재검토

앞선 Astra 독립 검토·수정·재검토는 별도 단계로 확인된다. 현재 Claude 최종 승인과 혼합하지 않았다.

- 소스/문서: `docs/benchmarks/independent-review-fixes-20261206.md:29` — Astra 3차 approve/10항목 closed의 이전 단계 근거; `src/local_crawler/archive.py:125` — 중앙 저장 경로의 문서 보존; `src/local_crawler/providers/pubmed.py:415` — 필수 주제어 소실 query_degraded.
- 근거: `docs/benchmarks/independent-review-fixes-20261206.md` — 원실패→수정→재검토 라운드와 2,331회귀·17도구 구별.
- 남은 일·한계: PR #7 병합 base는 제공된 계획/CURRENT_STATE에 근거하며 원격 GitHub를 재조회하지 않았다.

### I04 · 미완 — 요청 5: 기존 기능 완성도 개선과 지원 범위 확대

M1~M4 주요 사용자 흐름은 연결됐다. 크게 확장한다는 요청을 실행기·개발문서·장문/EPUB·연구흐름으로 구체화한 점은 사용자 세부 승인과 별개인 계획 결정이다.

- 소스/문서: `src/local_crawler/server.py:32` — 신규4개 포함21도구 목록; `src/local_crawler/server.py:458` — 신규REST4경로; `src/local_crawler/server.py:643` — CLI dispatch; `src/local_crawler/desktop/static/app.js:116` — 신규query_docs와범위입력폼; `src/local_crawler/desktop/proxy.py:11` — 21개고정프록시연결목록; `src/local_crawler/desktop/static/app.js:53` — export_citations·explore_citations버튼; `src/local_crawler/desktop/static/app.js:117` — map_docs버튼.
- 근거: `tests/test_expansion_interfaces.py` — 114행 MCP 인자·144행 CLI 인자·83행 REST 보호 검사 소스 읽음; `tmp/web-app-expansion-20261206/r3-final/ci-run70-complete.json` — 7b95 양OS CI 성공.
- 남은 일·한계: 주요흐름/진단보완/EPUB정량/수동GUI/최신CI까지확인. Claude R2closure·최종R3·PR·마지막delta를남겨전체완료판정아님.

### I05 · 미완 — 요청 5·7~8: Claude Code 계획·검토, Codex 구현·실행

지정 모델 역할과 CLI 호출은 지켰으나 현재 재검토 승인 결론은 없다.

- 소스/문서: `docs/WEB_APP_EXPANSION_PLAN.md:6` — Claude 계획/검토와 Codex 구현 역할; `tmp/web-app-expansion-20261206/r2-capabilities/claude-round2/review-invocation.json:44` — 실제 claude-opus-5-5; `tmp/web-app-expansion-20261206/r2-capabilities/claude-round2/review-invocation.json:52` — is_error true.
- 근거: `tmp/web-app-expansion-20261206/r1-desktop/claude-round2/review.md` — R1 독립 approve; `tmp/web-app-expansion-20261206/r2-capabilities/claude/review.md` — R2 request_changes/P2다섯; `tmp/web-app-expansion-20261206/r2-capabilities/claude-round2/review-invocation.json` — 23turn·exit1·is_errortrue의 한도 종료.
- 남은 일·한계: 사용자 정정대로 2026-12-06 13:50 KST Claude 재개; P2 closure·R3는 대기. 이 점검으로 대체하지 않는다.

### I06 · 확인됨 — 요청 8: Claude 호출의 Autocompact 1M

1M 호출 설정과 실제 1M 컨텍스트는 확인된다. 정확한 1M 토큰 시점 compact 발동은 확인하지 않았다.

- 소스/문서: `tmp/web-app-expansion-20261206/r2-capabilities/claude-round2/review-invocation.json:61` — contextWindow1000000; `docs/WEB_APP_EXPANSION_PLAN.md:3` — 계획자 모델 역할.
- 근거: `tmp/web-app-expansion-20261206/r1-desktop/claude-round2/review-invocation.json` — --effort xhigh/--autocompact1M·자식환경·actualmodel/context 확인; `tmp/web-app-expansion-20261206/r2-capabilities/claude-round2/review-invocation.json` — 중단 호출도 같은 설정·전역설정미변경.
- 남은 일·한계: 재개 호출도 같은 설정인지 최종 receipt 대조.

### I07 · 확인됨 — 요청 5~6·12: 아이콘으로 서버와 브라우저 준비

PowerShell 대신 아이콘을 눌러 서버+브라우저를 여는 사용자의 선택에 직접 부합한다.

- 소스/문서: `src/local_crawler/desktop/shortcuts.py:16` — pythonw.exe 대상; `src/local_crawler/desktop/shortcuts.py:27` — 바탕화면·시작메뉴 실행/종료3링크; `src/local_crawler/desktop/host.py:191` — ready후 부트스트랩 발급·기본 브라우저; `src/local_crawler/desktop/__main__.py:65` — 기존호스트 재사용·새탭.
- 근거: `tmp/web-app-expansion-20261206/r3-final/user-shortcuts/user-observation.json` — 사용자 준비됨 보고·signednative0.4.0/연결/ownedephemeral; `tmp/web-app-expansion-20261206/r3-final/user-shortcuts/round-trip.json` — 바로가기COM재읽기 근거 위치 확인; `tmp/web-app-expansion-20261206/r3-final/occupied-crash/receipt.json` — 소유호스트 강제종료 뒤2.187초재실행.
- 남은 일·한계: 설치 관찰은 사용자PC·당시 소스의 실제 사용이고 최신 소스의 GUI 단계 전체 재실행은 아니다.

### I08 · 확인됨 — 계획 M1: 기존 서버와 안전 공존·소유 서버만 종료

원격/미확인 서버를 자동 재시작하거나 인증값을 전달하지 않는 경계를 소스와 실행 근거에서 확인했다.

- 소스/문서: `src/local_crawler/desktop/host.py:118` — 증명 실패시 임시포트로 독립호스트; `src/local_crawler/desktop/verified_transport.py:28` — 재연결없는 단일TCP; `src/local_crawler/desktop/verified_transport.py:49` — 사전증명 후 같은연결 인증요청; `src/local_crawler/desktop/host.py:220` — 소유서버/tasks/sockets만 종료.
- 근거: `tests/test_desktop_pinned_proxy.py` — 15행 증명된 연결 고정 검사 소스; `tmp/web-app-expansion-20261206/r3-final/occupied-crash/receipt.json` — 더미2생존·bearer0·소유호스트만kill; `tmp/web-app-expansion-20261206/r1-desktop/claude-round2/review.md` — R1 경계 검토.
- 남은 일·한계: 기존 운영8765의 최신 배포·원격21도구 반영은 별도이며 이 점검에서 접근하지 않았다.

### I09 · 확인됨 — 계획 M1: 웹 앱 인증과 안전한 로컬 문서 읽기

UI와 로컬 파일 경계가 실용적 웹앱 흐름에 맞게 분리돼 있다.

- 소스/문서: `src/local_crawler/desktop/ui_app.py:64` — 정확Host·루프백·Origin/JSON/크기; `src/local_crawler/desktop/ui_app.py:191` — 1회용코드를탭세션으로교환; `src/local_crawler/desktop/local_actions.py:23` — 고정inbox최상위목록; `src/local_crawler/desktop/static/app.js:11` — textContent 렌더; `src/local_crawler/desktop/proxy.py:57` — 서버측Bearer.
- 근거: `tests/test_desktop_inbox.py` — 131행filelink·148행junction·260행Origin/session검사; `tmp/web-app-expansion-20261206/e2e/native-browser/browser-review.json` — 원문script텍스트·bootstrap주소제거 관찰.
- 남은 일·한계: symlink2skip은 권한한계이며 그 검사를 로컬에서 통과했다고 표시하면 안 된다.

### I10 · 확인됨 — 요청 10: Firecrawl에서 사용한 개발 문서 흐름의 자체 지원

7b95에서실제진단불일치를코드경로로찾았고부모합성재현이확인했다. 부모수정d4의nested전파·정상경로유지및136관련pass를직접읽어해당차이의수정반영을확인했다.

- 소스/문서: `src/local_crawler/devdocs.py:471` — 발견진단반환계약; `src/local_crawler/service.py:1661` — 기존index지원분기유지; `src/local_crawler/service.py:1677` — d4의nested오류/상한전파; `src/local_crawler/service.py:1710` — 구조화sitemap_discovery응답.
- 근거: `tmp/web-app-expansion-20261206/live/devdocs-integrated-fixed/gate-summary.json` — 고정A/B/C9과제pass·offset/hash·캐시0네트워크; `tests/test_devdocs.py` — 251행 제한sitemapindex·95행원문/출처·223행무관련구간검사; `tmp/web-app-expansion-20261206/r3-final/intent-discovery-fix/initial.txt` — 초기3fail1pass; 정상index경로는기존성공; `tmp/web-app-expansion-20261206/r3-final/intent-discovery-fix/related.txt` — 136pass4warnings11.26s; `tests/test_crawl_discovery_diagnostics.py` — 정상index·robots·timeout·5child상한 실제단언소스읽음; `tmp/web-app-expansion-20261206/r3-final/current-source-checks/checks.json` — d4localfull2802pass2skip·Ruff/JS/21전송/desktoppass.
- 남은 일·한계: 진단수정d4는local전체/CI71,후속92는CI72까지확인. Claude독립재개에원P2와새SHA/diff전달·최종closure확인. 이전고정A/B/C를새온라인실측으로세지않음.

### I11 · 확인됨 — 계획 M2: 개발 문서 출처·버전·정확한 구간

단순 요약이 아니라 원문 위치와 출처를 반환하는 계약이 코드에 있다. 수치동등화는 ranking에만 적용한다.

- 소스/문서: `src/local_crawler/devdocs.py:647` — URL/시간/HTTP검증자/원문hash/판본저장; `src/local_crawler/devdocs.py:746` — 저장원문의정확slice; `src/local_crawler/devdocs.py:754` — 구간좌표/제목경로/출처; `src/local_crawler/markdown_source.py:24` — 엄격UTF8·원문보존.
- 근거: `tmp/web-app-expansion-20261206/live/devdocs-integrated-fixed/gate-summary.json` — 원좌표·hash·출처·캐시검증; `src/local_crawler/devdocs_sites.json` — Claude/Python두등록·verified의표본한계/루트asyncio0기재.
- 남은 일·한계: 깊은PythonAPI의루트발견/사이트전체품질은 확인되지 않았고 알려진좁은판본URL을사용해야한다.

### I12 · 확인됨 — 계획 M3: 긴 PDF를 창 단위로 읽고 원본 재사용

R2 지적과 후속 legacy 호환성 수정이 현재 코드에 반영되어 있다. 3000쪽의최대실측지연이나수학적정확성인증은아니다.

- 소스/문서: `src/local_crawler/documents.py:15` — 총3000/창300; `src/local_crawler/service.py:77` — 명시창/장문은첫범위,작은legacy는기존경로; `src/local_crawler/archive.py:317` — 같은writer lock 원자병합; `src/local_crawler/archive.py:322` — cache-only옛원본승격거절; `src/local_crawler/archive.py:431` — 단순추가snapshot중단.
- 근거: `tests/test_r2_document_regressions.py` — 50행기본첫범위·88행빈쪽·118행갱신보존·174/180행단순추가·187행실제교체이력; `tmp/web-app-expansion-20261206/live/longdoc-replay-r2-fixed/result.json` — 336쪽fixedoffline/추가fetch0/FTS1·취득시각/원본보존; `tmp/web-app-expansion-20261206/r3-final/ci-run70-complete.json` — 추가history-responsefix까지CI포함.
- 남은 일·한계: Claude의P2closure와후속delta검토. 336쪽근거는288단계offline이며7b95실제재생새실행으로세지않는다.

### I13 · 확인됨 — 계획 M3/F5: 보관함 범위·이어 읽기 의미 보존

표시 next_offset와미추출범위,offline읽기·명시field이력읽기가구별된다. 보관이력을삭제하지않고기본응답에서제외한다.

- 소스/문서: `src/local_crawler/service.py:1595` — offline read_archive; `src/local_crawler/response_projection.py:253` — 저장단위선택만수행; `src/local_crawler/documents.py:395` — 빈legacy쪽은빈span으로이미검사됨; `src/local_crawler/service.py:105` — 기본응답은이력개수+field참조.
- 근거: `tests/test_service.py` — 171행이력비대화회귀·보관원문유지/field이어읽기; `tests/test_r2_document_regressions.py` — 97행ttl0신선merge·10쪽/빈쪽/FTS정확단언; `tmp/web-app-expansion-20261206/r2-capabilities/history-response/related.txt` — 관련156pass.
- 남은 일·한계: 최신92CI72까지확인. Claude/R3/PR뒤delta에서도같은범위로이어읽기/field이력보존계약유지확인.

### I14 · 확인됨 — 계획 M3: EPUB2/3 장 순서와 안전 검사

IR02정량근거공백은정적합성XHTML6장대조로보완됐다. spine2→3→1과ZIP3→2→1을구별하고각버전1404/1404·42exact검사가통과했다. 원문공백외codepoint/부호/부정어/코드/MathMLinner/ruby를대조했다.

- 소스/문서: `src/local_crawler/epub.py:125` — spine순서; `src/local_crawler/epub.py:134` — 콘텐츠암호화거절·font난독화만허용; `src/local_crawler/zip_safety.py:13` — ZIP크기/경로/중복/암호화/중첩거절; `tests/test_epub.py:36` — 구조·부호·한글·각주표본원문단언; `tmp/web-app-expansion-20261206/r3-final/epub-visible-text/replay.py:48` — 출력과독립된원node groundtruth; `tmp/web-app-expansion-20261206/r3-final/epub-visible-text/replay.py:91` — sourcebody.itertext로기대값확인; `tmp/web-app-expansion-20261206/r3-final/epub-visible-text/replay.py:228` — 비율과criticalexact단언모두필수.
- 근거: `tests/test_epub.py` — EPUB2/3·spine·안전·문자보존표본검사소스; `tmp/web-app-expansion-20261206/e2e/native-browser/browser-review.json` — 합성EPUB장선택 관찰; `tmp/web-app-expansion-20261206/r3-final/epub-visible-text/receipt.json` — EPUB2/3각3장/1404chars중1404보존·1.0000,42criticalexact전부pass·networkattempt0·소스hash5개현재일치.
- 남은 일·한계: CSS/브라우저render visibletext측정·실제책전체QA·수학적/과학적타당성인증은아니다. SequenceMatcher정의와공백제거만한정규화한계유지. 기록자는replay실행안함.

### I15 · 확인됨 — 계획 M4: HAL 연결·분야 auto

명시HAL실연동·판본·원문후보·분야auto라는계획범위에맞는다. HAL본문을읽었다고주장하지않는다.

- 소스/문서: `src/local_crawler/scholarly.py:31` — HAL9번째명시자료원; `src/local_crawler/scholarly.py:142` — HAL식별자정규화; `src/local_crawler/scholarly.py:740` — 실제HALprovider등록; `src/local_crawler/scholarly.py:772` — 알수없는분야auto·안내.
- 근거: `docs/benchmarks/web-app-expansion-20261206.md` — 실제HAL3검색/2판본·본문needs_review의구별; `src/local_crawler/scholarly.py` — 기본자료원은crossref/openalex/semanticscholar;HAL자동편입없음.
- 남은 일·한계: needs_review본문확보와HAL기본편입은후속사항이며전체자료원품질인증아님.

### I16 · 확인됨 — 계획 M4: 세 형식 인용 내보내기와 1홉 탐색

원값교정없이차이를보고하고근거없는venue만생략하는R2수정이실제코드에반영됐다. 15개실측대조가모든서지확정을뜻하지않는다.

- 소스/문서: `src/local_crawler/citations_export.py:156` — 7필드원claim충돌; `src/local_crawler/citations_export.py:186` — DOI근거없는mergedvenue생략; `src/local_crawler/citations_export.py:354` — resolved경로에도충돌반영; `src/local_crawler/citation_graph.py:44` — OpenAlex1홉·방향별상한·커서.
- 근거: `tests/test_citations_export.py` — 9~11행10레코드×3형식골든30; `tests/test_r2_citation_conflicts.py` — 원claim·venue·모호성·날짜회귀; `tmp/web-app-expansion-20261206/r2-capabilities/citation-fixes/result.md` — 98pass와보존2resolve×3형식offlinepass.
- 남은 일·한계: Claude독립closure·출력의비망라성과지정메타데이터basis한계유지.

### I17 · 확인됨 — 계획 F6: 기존 사용 경로와 회귀 보호

최신92b19CI72의양OSpytest/Ruff/전송21/desktop/wheel/freshvenv후속단계성공을직접receipt와log집계로확인했다. 7b95CI70/d4CI71·로컬2802결과를시간·source별로분리했다.

- 소스/문서: `src/local_crawler/server.py:128` — 21도구MCP등록; `src/local_crawler/server.py:133` — Bearer·Origin·크기보호; `.github/workflows/ci.yml:42` — 전체suite·전송·desktopCI.
- 근거: `tmp/web-app-expansion-20261206/r3-final/ci-run70-windows-logs.json` — 7b95:2758pass42skip4warnings122.01s; `tmp/web-app-expansion-20261206/r3-final/ci-run70-ubuntu-logs.json` — 7b95:2757pass43skip4warnings49.35s; `tmp/web-app-expansion-20261206/r2-capabilities/compatible-checks/checks.json` — 직전df5ea34의281소스불변/전체·스모크,새SHA와구별; `tmp/web-app-expansion-20261206/r3-final/current-source-checks/pytest.txt` — d4전체2802pass2skip4warnings106.37s; `tmp/web-app-expansion-20261206/r3-final/current-source-checks/checks.json` — 282소스불변·Ruff/JS/전송21/desktopexit0; `tmp/web-app-expansion-20261206/r3-final/ci-run72-complete.json` — 92b19/47607671653/양OS모든후속단계success; `tmp/web-app-expansion-20261206/r3-final/ci-run72-windows-logs.json` — 2762pass42skip4warnings119.46s; `tmp/web-app-expansion-20261206/r3-final/ci-run72-ubuntu-logs.json` — 2761pass43skip4warnings42.89s.
- 남은 일·한계: 현재92소스의CI대기는해소됐다. 이후productdelta가생기면다시검증하고Claude/R3/PR/마지막delta는대기.

### I18 · 확인됨 — 계획: 패키지 설치와 GUI 자원 포함

저장소의editable실행과wheel의자원/새설치를실행근거로구별해검증했다.

- 소스/문서: `pyproject.toml:33` — GUIentrypoint; `.github/workflows/ci.yml:59` — 신규JSON/static/icon/GUIwheel자원; `.github/workflows/ci.yml:76` — 새venv wheel실제설치·desktopsmoke.
- 근거: `tmp/web-app-expansion-20261206/r3-final/ci-run70-complete.json` — 양OSfresh-wheel설치단계까지success; `tmp/web-app-expansion-20261206/r3-final/wheel-r2-fixed/checks.json` — 288cleanvenv첫설치; `tmp/web-app-expansion-20261206/r3-final/wheel-compatible/checks.json` — df는직전격리venvprojectwheel만교체/deps유지; `tmp/web-app-expansion-20261206/r3-final/ci-run72-complete.json` — latest92freshvenvsmoke포함전체후속success.
- 남은 일·한계: 92b19최신CI72도양OSfresh-wheel설치/desktop까지성공. 후속제품변경이생기면패키지영향을재대조하되현재는Claude/R3/PR후delta대기.

### I19 · 확인됨 — 계획: 실제 브라우저 흐름과 종료

이전안전중단/옛탭가능성의무변화관찰과구별되는새source-bound GUI종료증거를확인했다. fresh서버는부모가미리띄웠고사용자가정확한아이콘재클릭으로새탭을연뒤큰종료요청안내를관찰했다. OSreceipt는해당호스트와소유두포트종료를확인한다.

- 소스/문서: `src/local_crawler/desktop/static/app.js:13` — 연결오류focus/scroll·종료뒤오류무시; `src/local_crawler/desktop/static/app.js:29` — 늦은run응답의renderguard; `src/local_crawler/desktop/static/app.js:105` — 늦은status응답guard; `src/local_crawler/desktop/static/app.js:124` — accepted안내·폼숨김·버튼중지·세션제거; `src/local_crawler/desktop/static/app.js:125` — 수락응답후showShutdown; `src/local_crawler/desktop/host.py:214` — 소유호스트종료정리.
- 근거: `tmp/web-app-expansion-20261206/e2e/native-browser/browser-review.json` — GUI종료는ComputerUse안전중단으로unknown; `tmp/web-app-expansion-20261206/r3-final/user-shortcuts/user-observation.json` — 사용자준비화면·signedstop구별; `tmp/web-app-expansion-20261206/r3-final/user-shortcuts/shutdown-user-followup-state.json` — 첫무변화응답은옛094f/PID24164 stopped상태. 새GUI성공으로세지않음; `tmp/web-app-expansion-20261206/r3-final/user-shortcuts/gui-retry-ready.json` — root가--open none으로준비한fresh d043/PID25792 ready·UI8766/backend55008; `tmp/web-app-expansion-20261206/r3-final/user-shortcuts/gui-shutdown-confirmed.json` — 사용자큰종료안내+정확생성호스트exit/stopped/두포트닫힘/기존8765보존·UI자동화없음; `tmp/web-app-expansion-20261206/r3-final/user-shortcuts/gui-shutdown-source-binding.json` — 92b19source/buildid/freshGUIassetSHA결속·현재app.js SHA직접일치.
- 남은 일·한계: 새콜드스타트아님/브라우저자동조작·ComputerUse우회없음/첫무변화원인미확정을유지. 92CI72통과확인. Claude최종검토/R3/PR뒤delta대기.

### I20 · 확인됨 — 사용자 AGENTS: 운영·비밀값·원문 증거 보존

보존경계는소스·지정해시/비밀값receipt에서확인했다. 기록자가운영.env/DB를읽거나전체비밀부재를인증한것은아니다.

- 소스/문서: `src/local_crawler/archive.py:125` — 이전원본/캡처/추출물보존; `src/local_crawler/originals.py:27` — fsync/해시/배타hardlink원본보존; `src/local_crawler/originals.py:93` — 자동삭제없음; `src/local_crawler/desktop/host.py:120` — 외부서버보호.
- 근거: `tmp/web-app-expansion-20261206/r3-final/preservation.json` — raw155/encrypted24 SHA불일치0; `tmp/web-app-expansion-20261206/r3-final/record-secret-scan.json` — tracked338+공개발화2/실제비밀4값hits0·값미기록; `tmp/web-app-expansion-20261206/r2-capabilities/claude-round2/frozen-files.json` — 기준과소스/검사/config/script286파일직접해시대조불일치0.
- 남은 일·한계: 새기록추가후최종실제값scan은root영역. 운영상태주장은소유검사기록범위에한정.

### I21 · 미완 — 요청 4~5: 독립 재검토 후 PR 전달

새확장의독립재검토후PR이라는인계요청은아직완료되지않았다. 현재과정은사용자가택한Claude대기를따른다.

- 소스/문서: `docs/WEB_APP_EXPANSION_PLAN.md:34` — R1→R2→R3/P1P2해결후재검토; `tmp/web-app-expansion-20261206/r2-capabilities/claude-round2/review-invocation.json:52` — quota오류종료.
- 근거: `tmp/web-app-expansion-20261206/r2-capabilities/claude-round2/review.stdout.jsonl` — 최종result의한도안내만직접읽음;승인결론없음; `tmp/web-app-expansion-20261206/handoff/session-visible-messages.jsonl` — 15/16번재개시각정정원문확인.
- 남은 일·한계: 13:50KSTClaude재개→R2closure→최종R3→PR작성/CI/인계. 이보고서는Claude최종코드리뷰를대체하지않는다.

### I22 · 확인됨 — 요청 13: 서브에이전트가 대화·의도·작업을 파일로 정리

파일기록과같은기록자의의도대조를진행중검토까지수행했고추적보고서에도보존했다. 공개발화원문은local만두며전체도구대화를복원했다고하지않는다.

- 소스/문서: `docs/SESSION_RECORD_20261206.md:1` — durable대화/작업요약; `docs/SESSION_INTENTS_20261206.json:1` — 의도별24항목; `tmp/web-app-expansion-20261206/handoff/session-visible-messages.jsonl:1` — 공개발화만로컬보존; `docs/benchmarks/web-app-intent-review-20261206.md:1` — 다른세션/PR에서읽을추적Markdown사본.
- 근거: `tmp/web-app-expansion-20261206/handoff/session-visible-messages.md` — 페이지경계/수집시각/마스킹/잘림표시·추론/도구제외; `tmp/web-app-expansion-20261206/handoff/intent-review.json` — 같은기록담당자의이번24항목직접대조.
- 남은 일·한계: root의문서commit/push와13:50Claude재개는예정. 최종Claude/R3/PR뒤같은agent가진짜마지막delta를확인한다.

### I23 · 미완 — 요청 14: 구현자가 아니라 작업을 계속 따라가는 기록자

기록자는제품수정·테스트실행·운영접근·외부네트워크없이기록/읽기전용대조를했다. 최종마무리가남아기록업무도계속된다.

- 소스/문서: `docs/SESSION_RECORD_20261206.md:1` — 지속기록/역할정정·정정된재개시각을보존; `tmp/web-app-expansion-20261206/handoff/intent-review.md:1` — 구현없이읽기전용으로직접점검; `docs/benchmarks/web-app-intent-review-20261206.md:1` — 구현없이기록/독립대조진행상태.
- 근거: `tmp/web-app-expansion-20261206/handoff/session-visible-messages.jsonl` — 사용자'남은일구현아닌계속기록'정정과후속대기선택.
- 남은 일·한계: 부모의진단재현/수정·새SHA/CI·Claude재개·R3/PR후같은기록자의delta확인.

### I24 · 확인됨 — 계획: 최종 CI를 과거 CI와 구별

92b19CI72(run47607671653)의완료·sourcehead·양OS각14단계success와log집계를직접확인했다. 이전CI70/71과rootlocal검사는이력으로보존한다.

- 소스/문서: `.github/workflows/ci.yml:42` — 전체suite실제CI; `.github/workflows/ci.yml:76` — fresh-wheel실제설치/desktopCI; `scripts/smoke_transports.py:367` — 설치scheme의CLI실행기경로사용 위치.
- 근거: `tmp/web-app-expansion-20261206/r3-final/ci-run70-complete.json` — 47604789853/head7b95/completed/verifiedpassed/양OS모든단계success; `tmp/web-app-expansion-20261206/r3-final/ci-latest.json` — 동일run/head성공; `tmp/web-app-expansion-20261206/r3-final/ci-run71-complete.json` — d4CI71양OS전체후속단계success; `tmp/web-app-expansion-20261206/r3-final/ci-run71-windows-logs.json` — 2762pass42skip4warnings136.24s; `tmp/web-app-expansion-20261206/r3-final/ci-run71-ubuntu-logs.json` — 2761pass43skip4warnings62.21s; `tmp/web-app-expansion-20261206/r3-final/ci-run72-complete.json` — source92b19/47607671653 completed/verified_passedtrue/양OSallstepssuccess; `tmp/web-app-expansion-20261206/r3-final/ci-latest.json` — 동일head/run최신완료receipt일치.
- 남은 일·한계: 현재CI72대기는해소. 제품추가변경없다는부모계획과구별해후속변경발생시에만새source검증. R2/R3/PR/마지막delta대기.

## 최초 차이와 후속 보완

### IR-01 · resolved_in_d4_full_local_and_ci71_passed_latest92_ci72_passed

조건: 공개 root의HTML에자식링크없음; /sitemap.xml=sitemapindex→child.xml; child가robots거절/timeout(또는자식6개로5개상한초과); root자체는정상추출

영향: 공용발견은discovery.errors/limits_reached/truncated를기록하지만crawl_docs는이를버려warnings=[]와saved=1처럼누락을설명하지않는결과를낼수있다. index지원자체는구현됨.

후속판정: 부모의3fail1pass재현→d4최소수정/관련136pass→d4전체local/CI71→최신92CI72성공확인. 코드결함을새로발견한index미구현철회와분리했다. Claude독립확인은대기.

### IR-02 · resolved_bounded_static_synthetic_quantitative_evidence

조건: 합성EPUB2/3 XHTML의보이는텍스트전체와추출본의대조비율을수용기준으로삼은경우

영향: 최초 점검 당시: 검사소스는구조/원문부호표본을검증하지만지정자료에서0.98정량측정근거는찾지못했다. 구현실패나실제책전반의품질저하를발견한것은아니다.

후속판정: 기존H2의독립nodegroundtruth·정적출력투영으로EPUB2/3각1404/1404(1.0000),42criticalexact모두pass·network0확인. source-static의정의범위에서정량근거보완. 브라우저/CSS/실제책전체품질은여전히주장하지않음.

보완근거: `tmp/web-app-expansion-20261206/r3-final/epub-visible-text/{receipt.json,replay.py}`.

### IR-03 · resolved_source_bound_user_manual_gui_and_OS_evidence_prelaunched_host

조건: 실제Chrome의앱종료확인

영향: 최초 점검 당시: ComputerUseURLguard로결과unknown. HTTP/CLIstop과GUI관찰은다른근거다.

후속판정: 처음무변화발화는옛rootcleanup상태라성공으로세지않음. 새fresh호스트를root가prelaunch→사용자iconreclick새탭→GUIshutdown큰안내→같은호스트/포트종료를receipt로확인. source92b19assetSHA일치. 새로운콜드스타트아님.

보완근거: `tmp/web-app-expansion-20261206/r3-final/user-shortcuts/{shutdown-user-followup-state.json,gui-retry-ready.json,gui-shutdown-confirmed.json,gui-shutdown-source-binding.json}`.

### IR-04 · documented_environment_deviation

조건: 현재Windows계정의파일symlink생성권한없음

영향: 로컬2skip/정션pass이며계획0skip문자그대로충족아님. CI42/43skip은clone없는raw/platform으로별도.

후속판정: 현재문서처럼사유를명시하고0skip으로홍보하지않는다.

### 철회 W-01

함수앞부분만읽고 sitemap-index미구현이라고전한잠정판단은부정확했다. 부모지적뒤7b95 service.py1659–1674를직접읽고철회했다. 정상index→child는원래구현됐고양성대조도기존통과였다. 별개nested진단누락IR-01만부모가재현·수정했다.

## 미완료와 마지막 delta

Claude R2round2는23turn quota/exit1/is_error=true였고result_type=success는승인이아니다. 사용자최종정정은2026-12-06 13:50KST같은Claude재개다. 최신CI대기는해소됐지만R2 P2closure·최종R3·PR·마지막delta는미완료다. 이번의도점검은Claude승인을대체하지않는다. 이후같은기록자에게실제최종followup을전달해source/검증/사용자설명을확인한다.

## 로컬 후속: 지정시각 Claude 재개 중 — 추적 사본 동결

현재검토repoHEAD662c7e259068ce33b5288b6e8696fc4373a27990은92b19productsource이후문서만변경됐다. 재개checks는workingclean/282source동일을확인했다. CI73(run47608935718)도양OS모든후속단계success:Windows2762pass42skip4warnings136.64s/Ubuntu2761pass43skip4warnings45.98s. product92CI72와별도이다.

실제CLI시작은2026-12-06 04:50:15.419634UTC(13:50:15KST)다. 부모는13:50:05이후guard를통과했다고보고했고receipt는시작시각/동일중단session--resume/Opus5.5/xhigh/Autocompact1M/동일자식환경/전역설정미변경을기록한다. stdout에서는init모델claude-opus-5-5와Glob/Grep/Read만확인했고그시점최종result0·종료metadata없음이었다.

현재R2검토는active이며승인/P2closure가아니다. 확인20·미완4유지(R2closure/R3/PR/마지막delta). 이번수치는부모가보고한진척16calls와직접선택집계한Read15tool-use를최종호출수로해석하지않는다.

추적3문서가동결돼이후내용은이tmp사본에만있다. Claude결과뒤root가동결을해제할때추적보고서/기록과동기화한다. 공개발화스냅샷10은assistant3개추가·누계사용자17/assistant124·새마스킹/잘림0이다.

## 후속 기록: 재개 R2 최종 수정 요청

최종receipt는Opus5.5/xhigh/Autocompact1M/context1M,54turn·exit0·is_error=false·읽기전용이다. 보고서의실제판정은request_changes이며approve가아니다.

원P2-1/2/3/5는closed,원P2-4는closed_original_scope다. 신규R2b-P2-1은archive.py127–129의earlyreturn: 확장자없는 /files/123의PDF A→TTL0 HTML→TTL0 HTML에서두번째HTML저장이carried previous_originals/document_captures를지운다. documents/off양모드조건이며Claude는코드경로로확정했고실행/발생빈도측정은하지않았다. root가구체재현후수정할예정이다.

P3-A는같은SHA의창없는재처리에서직전현재추출snapshot누락이다. 한버전내실제본문변경경로는찾지못해P3이며root가같은함수의새P2와함께재현/수정할예정이다. P3-B는기본범위가새fetch에따라가dynamic/HTML전환에서명시적오류가나는경우, P3-C는byte-volatile문서capture/hash증가이며영향미측정이다. 원P3중1/4/6/11/12closed,2/3/5/7/8/9/10은유지·이번재검토안함으로기록한다.

사용자새명시지시: “Session recorder는 계속 가동해둬. 작업을 끝내고 최종 검토를 맡길거야”. 기록자는계속활성상태로기록만누적하고단계보고를send_message로한다. 최종검토는구현·Claude·PR마무리후명시요청때만수행한다. 원/중단/재개보고서·실패로그는보존한다.

## 후속 기록: 보존 수정4760c23, 독립 재검토 대기

root가4760c23ba5e4464ce6cf132804650c6f2b62b197에신규R2b-P2-1과인접P3-A를같은함수에서수정했다. 원본없는HTML→HTML도기존문서refs/captures를유지하고,동일SHA의실제교체/누락본문·퇴역hashreview만이전현재추출snapshot을남긴다. 순수창추가/메타데이터만변경/빈PDF자동heading차이는snapshot없음이다. 기록자는새분기와검사소스만읽었다.

재현을분리한다: initial.txt의5fail2pass에는지원안되는article_html(title=...)의2TypeError와실제P3assert실패3개가있다. related.txt의2fail175pass도2TypeError라P2재현으로세지않는다. 직접쓴합성HTML로정정후oldGit662함수만메모리에대체한격리pytest는documents/off각KeyError previous_originals,총2fail을확인했다. 이실행은root가했고원caller/다른Archive함수는그대로였다는재현방법이다.

원함수SHA는컴파일한Git추출LF문자열의SHA이며Windows저장파일CRLF raw바이트SHA와구별한다. LF정규화시일치함을기록자가정적해시로확인했다. 원dump/SHA를고치지않고모두보존했으며root는별도binding근거를추가할예정이다.

related-fixed.txt는177pass·기존경고1(19.39초),ruff-fixed.txt는pass다. 새5case+기존full-save2case강화/10창추가성장양성대조/빈쪽/퇴역검토를포함한다. 현재4760전체suite·전송및CI74run47611601237는진행중이다. 원5P2closed와신규1수정후독립closure대기를구별하고아직approve로쓰지않는다.

## 후속 기록: 전체 검사 자원 조건과 합성 fixture 보완

4760의첫전체로그(history-fixed-checks/pytest.txt)는2,802 pass·2 skip·5 fail·경고4(107.82초)다. 다섯실패는기존합성collector스케줄러가호스트디스크여유<운영10,000,000,000B floor에서archive호출전정상중단돼dispatch calls가비었던경우다. 새보존회귀는통과했다는부모보고와별도로실패목록이모두기존스케줄러임을확인했다.

local-resource-condition.json의관측값은9,257,984,000B다. 부모초기인계9,258,151,936B와같은측정으로합치지않으며둘다floor미달이다. 운영환경을정리하거나원자료를삭제하지않고,tests의collector모듈c.shutil만free20,000,000,000B SimpleNamespace로명시했다. 전역shutil/운영collect코드는불변이며독립minimum_free9,999,999,999B stop검사는유지됐다.

해당fixture는test_bounded_run_allowlist checkpoint와test_collection_policy의합성스케줄러에적용되고test_collector_run_stop_target도공유checkpoint를쓴다. scheduler-determinism.txt는관련3파일50 pass·경고1(3.88초)다. 전체최초실패로그를보존하고테스트commit/새전체suite·CI를대기한다. 기존CI73을이테스트후속의검증으로표시하지않는다.

original-helper-binding.json도직접읽었다. Git추출LF컴파일stringSHA와WindowsCRLFdumprawSHA를각각명시하고CRLF→LF일치를결속한다. 원dump/원SHA/원문자료를교정한것이아니다. 기록자는제품·검사를실행하거나자료를정리하지않았다.

## 동결 전 기록: 전체 통과·CI75·새 전체 검토 지시

7a53c35842d168ec1f80286c10779d1d5e78c5fe는합성scheduler fixture전용후속이다. history-final-checks의head일치/전체2807pass2skip4warnings107.49초(명령109.438초),Ruff·JS·STDIOHTTP21·desktop전부exit0·283source불변을직접읽었다. 최초5fail로그는그대로보존한다.

CI74(product4760/run47611601237)양OSsuccess와CI75(fixture7a53/run47612250758)양OS모든단계success는부모connector확인이다. CI75로그는직접읽어Windows2767pass42skip4warnings110.48초/Ubuntu2766pass43skip4warnings62.13초를확인했다. ci-latest.json은그시점CI73을가리켜CI75근거로세지않았고root에알렸다.

사용자새명시원문: “개발 끝내고, 맥락 없는 GPT-6 Astra, Max와, 맥락 없는 Claude Opus 5.5, Extra High를 호출해서 코드와 Session recorder가 기록한 것들을 주고 검토하게”. 개발뒤2명fresh/no-history검토자에게동일code+기록packet을주라는요구다. 진행중이전세션을최종맥락없는검토로세지않으며실제호출/결과는추후기록한다.

이번내용까지tracked3문서에반영한뒤다음검토동안동결하고tmp기록만계속한다. 원P2다섯closed/신규R2b수정후독립closure대기는그대로며approve/PR/최종의도검토아니다.

## 로컬 후속: 두 fresh 전체 검토 시작·독립성 동결

HEAD66001f3826860b2c5c3d3d6159c8afe353c00264,제품4760c23/test7a53의clean341trackedhash packet(checks/frozen-files/review-request)을직접읽었다. root가fork_turns none의GPT-6 Astra/Max(/root/fresh_astra_review)와새ClaudeOpus5.5/xhigh1M를동일brief/code/recorder3파일로시작했다고보고했다. Claudeinvocation은새UUID72f8d901…/--session-id/no--resume·05:24:53UTC시작을직접확인했고actualinit은root가claude-opus-5-5/GlobGrepRead/CLI2.1.337로확인했다. 아직판정없음이다.

기존R2round3같은세션resume는실행하지않았고사용자U20의fresh전체두검토가R2bclosure와R3를함께맡는다. 새문서CI76run47612941329는부모보고상진행중이다. 두검토자의중간지적/판정을서로전달하거나조회하지않고최종두보고서뒤에대조한다.

tracked3문서는동결유지다. 공개원본MD/JSONL도U20까지149개(부모freezecheckpoint14:23:03)로고정하고새공개발화는session-visible-messages-after-freeze.*에만격리한다. 현재별도2개를보존했으며고정packet에추가하지않았다. 동결원본과후속파일을합치거나검토자에게후속내용을전하지않는다.

최종가독성보완은readability-followup.md에계획만남긴다. 인용원문/수치/정정이력/경로와JSON키를보존하고본문띄어쓰기·모델/숫자/경로주변공백만동결해제후정리한다. 코드변경/새최종판정없음이다.

## 두 fresh 최종 판정 이후 — 최종 의도 판정 아님

E: 같은 HEAD 66001f3/제품 4760c23/고정 341파일에서 두 fresh 검토가 종료됐다. Claude 최종 review.md와 invocation을 직접 읽어 approve/P1·P2=0, Opus 5.5·xhigh·context 1M·97 turns·exit 0·is_error false·Read/Glob/Grep만 사용을 확인했다. 기존 R2b-P2-1/P3-A는 closed로 판정했다. Claude는 직접 읽은 코드 범위의 승인이지 모든 경로 인증이 아니며, 341개 SHA를 스스로 재계산하지 못한 한계를 밝혔다. Astra review.md/JSON은 request_changes/confirmed P2 두 건·P1 없음이며 고정 341개 SHA를 직접 대조했다고 명시한다. 두 초기 판정 종료 전 서로 결론을 전달하지 않았다. ASF-1: 넓은 docs 범위에서 /guide/start.md→/reference/actual.md로 redirect된 캐시를 좁은 /guide/ 질의가 재사용하면 final_url 재검증 없이 범위 밖 본문/section을 반환했다. root 메모리·deepcopy callback cold 경로 원재현 2 fail/0.78s를 직접 읽었으며 실제 SQLite 재시작 시험은 아니다. ASF-2: 1쪽이 빈 3쪽 PDF 전체를 먼저 추출한 뒤 pages=1 읽기가 2·3쪽 본문으로 read 판정했다. partial 선행 control은 거절해 원재현 1 fail/1 pass/1.24s다. 두 문제는 범위·본문 근거의 응답 불일치이며 원문 손상·과학적 오류·새 네트워크 SSRF 재현으로 확대하지 않는다.
H/E: root 수정 push 4f5b099는 캐시 final/canonical 현재 scope 재검증과 partial/complete에 독립적인 선택 PDF 창 본문 assessment를 추가했다. devdocs.py:574–578/service.py:1420–1433,1456–1460을 직접 읽었다. complete의 명시 full_text=False 거절은 유지하고 성공 창에는 body_presence=window_body_evidence를 붙인다. 확대 초기 9 fail/39 pass/6.19s, 수정 관련 175 pass/4 warnings/18.13s, 원최소재현 두 파일 합쳐 4 pass/1 warning/1.15s 로그를 직접 확인했다. root Ruff pass 보고도 분리한다. 새 전체 astra-fixed-checks와 CI77, 두 same-reviewer 재검토는 아직 pending이며 이전 전체/CI75를 이 수정의 통과로 쓰지 않는다. Claude P3 안내 중 원본 TTL 24h/호출 TTL 최대 720h 조건, query_docs HTML·Markdown/PDF 별도 쪽 읽기를 WEB_APP에 명시하고 bs4 직접 의존성을 선언한 것은 root 인계다. 나머지 P3와 devdocs 과거 live receipt의 source binding/registry hash 차이, frozen 기록 secret scan 시점 차이, 336쪽 replay의 이전 source 한계는 후속 확인 대상으로 보존한다. 한 검토자의 approve만으로 최종 완료 처리하지 않으며 최종 recorder 의도 delta/PR/인계는 별도 미완이다.
두 보고서 종료 뒤 root가 tracked 3문서·원공개발화 동결을 해제했다. 동결 당시 149개 원본은 frozen-149.*로 별도 보존하고 after 2개+신규 7개를 ID 중복 없이 합쳐 스냅샷 16 총 158개(사용자 19/assistant 139), 새 마스킹·잘림 0을 확인했다. 공개 원문은 계속 로컬에만 두고 기록자는 active를 유지하며 제품 수정/검사 실행/Git mutation/운영 접근은 하지 않았다.

E: 4f5b099 전체 astra-fixed-checks는 2820 pass/2 skip/4 warnings/108.56s이며 Ruff·JS·전송 21·desktop 모두 exit 0, 검사 대상 283파일 불변을 직접 확인했다. 새 실제 devdocs-postreview receipt의 code_head=4f5b099/source_file_sha256/현재 registry 결속과 gate-summary 필수 9경로 전부 true를 읽었다. A/B/C 필수 각 3/3, 전체 27 HTTP, B 최대 11요청, C 0 network, A최대 9.578s/B최대 10.750s/C필수 0.282–0.297s·약19–24KiB는 root 인계와 receipt 범위의 실측이다. 기존 integrated-fixed receipt에도 code_head=8751e086/source_file_sha256가 실제 존재하므로 Claude 보고서 6절의 source SHA 없음 관찰은 정정한다. 기존 registry hash d142…와 현재 8748…는 다르며 후속 registry 변경으로 구분하고 원근거를 유지한다. CI77 run47614124422는 Ubuntu success/Windows 진행 중이라는 root 인계다. 두 reviewer 재검토·최종 recorder delta·PR은 미완이며 이 갱신 직후 tracked 3문서를 다시 동결한다.
