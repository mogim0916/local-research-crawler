# 의도 대비 구현 독립 점검 — 진행 중

- 추적 사본 경로: `docs/benchmarks/web-app-intent-review-20261206.md`. 로컬 원본은 tmp/web-app-expansion-20261206/handoff/intent-review.md·json이다. 공개 발화 MD/JSONL은 로컬에만 보존하며 Git에 올리지 않는다. 여기에 참조한 tmp의 실행 근거는 clone에 없을 수 있다.
- 같은 지속 기록자가 제품 구현에 참여하지 않고 읽기 전용으로 대조했다. 제품·테스트·replay를 실행하지 않았고 운영 자료·외부 네트워크에 접근하지 않았다. 공개 발화 기록 API와 지정 파일만 읽었다.
- 기준은7b95최초대조→d4진단수정→최신`92b19b7cf1e71642d92c5ac3e667d540a293c84a`UIdelta다. 기준286파일과이후d4manifest282파일의모집단을구별했고,최신비교에서는app.js만달랐으며현재assetSHA가수동GUI source-binding과일치했다.

현재 **확인 20·미완 4·이 범위의 미해결 실제 차이 0**이다. 최초 17/6/1 → 진단 수정 뒤 18/6/0 → EPUB 정량·새 수동 GUI 근거 뒤 20/4/0으로 갱신한 이력을 보존한다. 제품 완료·무결함 인증·Claude 최종 승인은 아니다. 남은 흐름은 **R2 closure·최종 R3·PR·마지막 delta**다.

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
