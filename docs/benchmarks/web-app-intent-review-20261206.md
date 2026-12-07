# 사용자 의도 대비 구현 최종 점검 — 2026-12-07

**의도감사를 완료했다. 새 확정 제품 불일치 0건, 필수 수정 없음, 납품 가능**이다. 제품 기준은 2c02944a3af3d8b3553f03a997979c238394d265이며 [PR #8](https://github.com/mogim0916/local-research-crawler/pull/8)은 ready for review(draft=false), 미병합이다. 추가 사용자 답변을 전달 조건으로 두지 않는다.

24항목 중 **21개 확인·3개 부분 검증**이다. 이전 초안의19확인/5부분완료에서 PRready(I21)와 의도감사 완료(I23) 두 절차가 닫혀 분류를 바꿨다. 최신 GUI/Refresh의 새 실측이 추가된 것은 아니다. 그 두 수동 확인과 물리 두번째PC/실제 로그아웃은 성공으로 채우지 않고 검증 한계로 남긴다.

같은 지속 기록자가 계획·현소스·지정receipt를 직접 대조했다. Claude/Astra 코드검토를 대체하지 않는다. 코드·제품 테스트·네트워크·운영 .env·키·DPAPI·DB본문은 실행하거나 열지 않았다. 공개 대화 읽기 API만 사용했고 원문은 로컬에만 보존한다. 실패·정정·이전초안은 ledger와 불변사본에 남겼다.

## 기준과 사용자 의도

사용자 명시는 기존 품질 개선·지원 범위 확대·PowerShell 없는 아이콘 시작·각 Windows PC 설치·공유 잠금으로 한대만 자동 허용·Claude 계획/검토와 Codex 구현·지속 recorder·새 맥락 두 검토자다. M1–M4/300쪽 창/비만료 세대 프로토콜 등은 요청을 구체화한 계획 세부로서 구별한다. “공유 잠금 빼면 다른건 괜찮냐”는 상태 질문이었고 제거 지시가 아니다. “PR을 병합할 필요는 없어?”도 병합 실행 허가로 바꾸지 않는다.

## 현재 실행 근거

- 후보13: 실제 EXE30검사5.657초, TLS/httpx·실제 FakeService MCP lifespan 시작/종료·CA/burner pyd 포함·합성 외부 env challenge·privacy2279파일/합성3값 hit0. exact Git archive/작업사본 source346개 결속. Python socket 시도0이며 native 확장 소켓 전체를 관측한 뜻은 아니다.
- 실제 첫PC: 후보13 COM4/policy SHA 설치 후 live03 PID15524에서 backend8765/UI8766/tunnel ready/shared verified. 정상 종료에서 포트닫힘·durable claim clear·hosted slot inactive를 확인하고 PID18380으로 ready 재시작했다. lifecycle01 즉시 PID assert race 실패는 보존했고02는 PID퇴거를 wait하는 harness 보완 뒤 통과했다.
- 실제 Plugin: 재희의 연구 크롤러 native namespace mcp__codex_apps__app_d49078c741ae/list_news_outlets가30곳을 반환했다. connected mcp__local_research_crawler의 대표 호출과 별도 증거다. Plugin metadata21개 갱신 뒤 새도구 수동 확인은 미실행이며 비차단 검증 한계다.
- 보관 데이터: 운영전환 후 일관된 readonly snapshot의 archive_pages/FTS 각7599행 전체 값 SHA가 사전 유효backup과 완전히 같다. 검사 자체 source write없음이며 정상 WAL/journal에 따른 파일 physical hash 불변을 주장하지 않는다.
- 최신 코드: Astra envclosure approve/원 외부 합성 env read2→0/독립8pass, Claude envclosure16turn actualOpus5.5/xhigh/context1M approve. Claude는 revision-2 기록3개를 읽고 I07/U21–25를 명시했으며 Site 미게시/빈cwd 비접근 보장이라는 이전 오판을 정정했다. 당시 보고서의 운영pending은 그 검토시점이다. 이후 live03/재시작 성공으로 현재 상태가 갱신됐다.
- CI99 exact2c: Windows3148pass43skip4warnings193.70초, Ubuntu3121pass70skip4warnings77.82초. Node11/STDIO·HTTP21/desktop/wheel/cleanvenv 등 전단계 성공. clone/platform skip은 운영PC 원자료 성공으로 세지 않는다.

위 실행 근거 공통prefix: tmp/web-app-expansion-20261206/windows-portable/. 파일은 final-checks-2c02944/artifact-final-validation-receipt.json, first-pc-runtime-upgrade13-20261207-01/receipt.json, first-pc-live-20261207-03/receipt.json, first-pc-lifecycle-20261207-02/{receipt.json,native-plugin-catalog.json}, post-transition-archive-content-20261207.json과CI99 원로그다. 로컬 근거는 다른 clone에 없을 수 있다.

## 24항목 직접 대조

|ID|사용자 의도/계획|현재 소스·문서 근거|판정과 실제 확인|명시한 한계|
|---|---|---|---|---|
|I01|분과·언어별 실제 사용으로 우선 보완점 파악|docs/benchmarks/usability-20261205.md:7|확인 — 8분과·8언어·32과제·64검색·122호출·581건 메타데이터 판정을 출발 근거로 사용했다.|새 전체 분과 평가·일반 검색 품질 인증을 했다는 뜻은 아니다.|
|I02|명확한 계획, Sol 작업자 수정·부모 통합|docs/USABILITY_FIX_PLAN.md:11<br>src/local_crawler/providers/kci.py:298<br>src/local_crawler/scholarly_landing.py:373|확인 — 역할 명세와 No Data 정상 빈 응답/Nature 미리보기 거절의 실제 분기를 확인했다.|정확한 재실행은 이전 보존 재현 근거를 사용했으며 이번 기록자는 실행하지 않았다.|
|I03|Astra 독립 검토·수정·재검토|docs/benchmarks/independent-review-fixes-20261206.md:29<br>src/local_crawler/providers/pubmed.py:415<br>src/local_crawler/archive.py:153|확인 — 이전10지적 폐쇄, 질의 소실 표시와 중앙 보존 경로를 확인했다. PR7 병합 단계와 PR8을 구별했다.|옛 승인만으로 최신 2c delta 승인을 대체하지 않았다.|
|I04|기존 기능 다듬기와 지원 범위 확대|src/local_crawler/server.py:32<br>src/local_crawler/server.py:461<br>src/local_crawler/server.py:646<br>src/local_crawler/desktop/proxy.py:12|확인 — M1–M4와 신규4도구가 21개 MCP/REST/CLI·고정 UI 프록시로 이어진다.|M1–M4 세부는 Claude 계획으로 구체화한 설계이며 사용자 개별 승인 발언으로 소급하지 않는다.|
|I05|Claude 계획·검토, Codex 구현·실행|docs/WEB_APP_EXPANSION_PLAN.md:6|확인 — TLS계획5turn·lifespan계획3turn·최신독립closure16turn actual Opus5.5/읽기전용을 확인했다. U31은 상태 질문이다.|계획 승인과 코드 승인, recorder 의도 점검은 서로 다른 관문이다.|
|I06|Claude Autocompact 1M|docs/WEB_APP_EXPANSION_PLAN.md:3|확인 — xhigh/--autocompact1M와 process-local 1000000 환경 및 실제 contextWindow1000000을 구별해 확인했다.|정확히 1M에 compaction이 실행된다는 보장은 하지 않는다.|
|I07|아이콘→그 PC 서버와 브라우저|src/local_crawler/desktop/frozen_install.py:56<br>src/local_crawler/desktop/__main__.py:76<br>src/local_crawler/desktop/host.py:253|부분 검증 — COM4 설치·실제 backend8765/UI8766·tunnel ready/shared verified·정상 종료 뒤 새PID18380 준비를 확인했다.|최신 frozen13의 사용자 아이콘/GUI 수동 관찰은 미실행이다. 실제 준비·정상종료/재실행은 확인됐다. 비차단 검증 한계로 남기며 추가 사용자 답변을 요구하지 않는다.|
|I08|기존 서버 보호·자기 서버만 정지|src/local_crawler/desktop/host.py:141<br>src/local_crawler/desktop/verified_transport.py:20<br>src/local_crawler/desktop/host.py:358|확인 — 관리 모드는 점유 backend 재사용을 거절하고 자기 tunnel/service만 정지한다. 개발 모드는 같은 TCP 증명 뒤 인증한다.|현재 전환은 사용자가 옛 수동 서버를 종료한 뒤 진행한 승인된 변경이다. 옛 PID를 지금도 유지한다고 쓰지 않는다.|
|I09|웹 인증·안전한 로컬 읽기|src/local_crawler/desktop/ui_app.py:64<br>src/local_crawler/desktop/local_actions.py:23<br>src/local_crawler/desktop/proxy.py:60<br>src/local_crawler/desktop/static/app.js:11|확인 — Host/loopback/Origin·64KiB JSON·한정 프록시·textContent·고정 inbox만 접근하는 흐름을 확인했다.|일반 임의 로컬 파일 읽기 권한을 웹 UI에 제공하지 않는다.|
|I10|실제 Firecrawl 사용 흐름 자체 지원|src/local_crawler/devdocs.py:487<br>src/local_crawler/devdocs.py:596<br>src/local_crawler/service.py:1667|확인 — 공식 범위 발견·map/query·cached final scope 재검증·nested sitemap 진단 전파를 확인했다.|전체 Firecrawl 동등성/외부모델 API 의존은 요청 범위가 아니다. Python 루트 발견의 asyncio 필터0 한계는 유지된다.|
|I11|개발 문서 정확 구간·출처·캐시|src/local_crawler/devdocs.py:688<br>src/local_crawler/devdocs.py:787<br>src/local_crawler/devdocs.py:604|확인 — 문자열 slice와 출처 metadata, 현재 finalURL 범위검사 및 canonical 응답 복사 fallback을 확인했다. 저장 원값은 바꾸지 않는다.|실제 A/B/C 각3/3·C0network 근거는 4f5 코드 측정이다. 이후 해당 기능 변경 없음이라는 범위에서 재사용하며 2c 새 실측이라고 쓰지 않는다.|
|I12|PDF 3000쪽/300쪽 창·동일 원본 병합|src/local_crawler/documents.py:15<br>src/local_crawler/service.py:75<br>src/local_crawler/archive.py:314|확인 — 기본 첫창·legacy 작은PDF 경로·writer lock 병합·원본 재사용을 확인했다.|336쪽 실제 원본의 오프라인 창 재생이며 모든 페이지 시각 QC나 과학적 타당성 검증은 아니다.|
|I13|보관함 범위/이어 읽기 의미|src/local_crawler/service.py:1600<br>src/local_crawler/service.py:75<br>src/local_crawler/service.py:105<br>src/local_crawler/service.py:1421|확인 — 표시 next_offset과 새 추출 next_pages를 구별하며 빈 선택창 자체를 body 평가한다. 보존 이력은 기본응답에서 개수/field로 제한한다.|read_archive는 새 원문을 추출하지 않는다. complete coverage만으로 빈 창을 read로 승격하지 않는다.|
|I14|EPUB2/3 spine·안전 검사|src/local_crawler/epub.py:125<br>src/local_crawler/epub.py:134<br>src/local_crawler/zip_safety.py:13|확인 — spine 순서·DRM/ZIP 보호와 정적 EPUB2/3 각1404/1404자·42 exact 검사를 대조했다.|합성 원 XHTML node groundtruth다. 실제 서적 전체/브라우저 렌더 QA는 아니다.|
|I15|HAL 명시 연결·분야 auto|src/local_crawler/scholarly.py:31<br>src/local_crawler/scholarly.py:740<br>src/local_crawler/scholarly.py:772|확인 — HAL provider·식별자·명시 source와 알 수 없는 분야 auto/안내를 확인했다.|HAL 본문은 needs_review 근거이며 확보 성공으로 올리지 않는다. 기본 순위 편입은 후속이다.|
|I16|3형식 인용·1홉 탐색|src/local_crawler/citations_export.py:156<br>src/local_crawler/citations_export.py:186<br>src/local_crawler/citation_graph.py:44|확인 — 7필드 원claim 충돌, DOI 일치 근거 없는 venue 생략, OpenAlex 방향별 상한/커서를 확인했다.|날짜·저자 선택값을 임의 교정하지 않으며 탐색은 비망라 1홉이다.|
|I17|21도구 전송·기존 경로 회귀|src/local_crawler/server.py:84<br>src/local_crawler/server.py:359<br>src/local_crawler/desktop/proxy.py:12|부분 검증 — CI STDIO/HTTP21·인증보호와 native Plugin list_news_outlets30 성공을 확인했다. raw connected MCP 호출의 transport는 그 호출만으로 확정하지 않는다.|Plugin Refresh 뒤 신규21개 metadata/새도구 호출의 수동 확인은 미실행이다. 실제 native 대표 호출 성공과 구별하는 비차단 검증 한계이며 추가 사용자 답변을 요구하지 않는다.|
|I18|설치 패키지와 GUI 자원 포함|pyproject.toml:33<br>packaging/windows/LocalResearchCrawler.spec:9<br>packaging/windows/runtime_ssl.py:21<br>src/local_crawler/desktop/selftest.py:175|확인 — 현재 실제 EXE30/TLS·httpx·MCP lifespan·CA/pyd 무결성·privacy 합성3 hit0·346 source archive 결속과 cleanwheel CI를 확인했다.|후보13 relocation은 공간 부족으로 생략했고 이전 같은PC 이동시험을 13 새검사로 쓰지 않는다. 물리 두번째PC는 미실행이다.|
|I19|실제 UI 흐름과 종료|src/local_crawler/desktop/static/app.js:105<br>src/local_crawler/desktop/static/app.js:126<br>src/local_crawler/desktop/host.py:358|부분 검증 — 소스 UI 종료 안내·늦은응답 guard와 현재 native 정상 종료·반납·재실행을 구별했다.|최신 frozen13의 사용자 아이콘/GUI 수동 관찰은 미실행이다. 실제 준비·정상종료/재실행은 확인됐다. 비차단 검증 한계로 남기며 추가 사용자 답변을 요구하지 않는다.|
|I20|운영·비밀·원문·증거 보존|src/local_crawler/archive.py:153<br>src/local_crawler/originals.py:27<br>src/local_crawler/desktop/profile.py:464|확인 — 일관된 readonly 사후 snapshot의7599/7599 전체값SHA가 사전backup과 같음·검사source write없음을 확인했다. 최초diskfull/불확정backup/제한cleanup 실패도 보존했다.|DB 파일 physical SHA/WAL 불변·보편적 secret 부재를 주장하지 않는다. 운영전환 자체는 사용자 종료 뒤 승인된 별도 작업이며 영구 미변경 약속이 아니다.|
|I21|독립 재검토 후 PR 전달|docs/WEB_APP_EXPANSION_PLAN.md:34<br>docs/WINDOWS_MULTI_PC_PLAN.md:7|확인 — 최신2c 양 코드 approve·의도감사 필수수정없음과 PR8 ready_for_review(draft=false)/미병합을 직접 receipt로 대조했다. checkpoint73f CI103 success도 결속한다.|병합은 수행하지 않았다. 수동 확인4범위는 명시한 검증 한계이며 전달을 막는 작업이 아니다.|
|I22|대화·의도·작업 파일 기록|docs/SESSION_RECORD_20261206.md:1<br>docs/SESSION_INTENTS_20261206.json:1<br>docs/benchmarks/web-app-intent-review-20261206.md:1|확인 — 24개 안정 ID·정확 인용/재구성/unknown·원 실패·정정·고정 기록 packet과 local-only 공개 발화를 보존했다.|완전한 채팅 시스템/도구/추론 원문을 기록했다는 뜻이 아니다. raw 공개발화는 Git에 넣지 않는다.|
|I23|계속 기록하고 마지막 의도 대조|docs/SESSION_RECORD_20261206.md:1|확인 — 같은 지속 기록자가 계획·24항목·현소스/지정proof를 직접 읽기 전용 대조해 의도감사를 완료했다. 새확정 제품불일치0/필수수정없음/납품가능이다.|기록자는 다음 사용자 발화에 응답 가능하게 유지한다. 불필요한 사용자 답변 대기나 반복 조회를 최종감사 미완 사유로 두지 않는다.|
|I24|정확한 최신 SHA의 CI 확인|.github/workflows/ci.yml:42<br>.github/workflows/ci.yml:76|확인 — exact2c CI99 Windows3148pass43skip4warn193.70초/Ubuntu3121pass70skip4warn77.82초, Node11 및 후속 전단계 통과를 구별했다.|clone/platform skip은 검사 성공 건수에 합산하지 않으며 operating PC 원자료 검사와 구별한다.|

## 추가 Windows 범위와 보장 경계

각 PC 설치는 Python 포함 EXE와 보호 설정/프로그램 분리, 자기 신원 생성, AES-GCM 연결 export/import로 구현됐다. 같은PC 한글/공백 경로 이동과 실제COM 검사는 있으며 물리 두번째PC는 미시험이다. 후보13 새 relocation은 디스크 때문에 생략한 사실을 유지한다.

공유 SQL은 claim마다 generation을 늘리고 verify/release를 owner/proof/generation 일치의 modifying 문장으로 결정한다. ManagedExecution은 proof 영속화→claim→backend/tunnel, AdmissionGate는 요청마다 verify, cleanup은 gate차단→자기 tunnel/서버 정지·drain→release 순서다. 따라서 옛 release가 새 소유 세대를 지우는 초기 P1을 막는다. 근거는 queries.json:2–4, managed.py:38/114/141, ownership.py:134/155, host.py:253/358이다.

이 보장은 참여 관리앱·공유 조정 경계다. 남아 있는 옛 수동 실행기나 재사용한 원 runtime key를 전세계에서 영구 폐기한 보장은 아니다. 첫 전환은 사용자 정상 종료/포트·프로세스 부재를 별도 확인했고, 비참여 수동서버에는 강제 종료·자동 편입을 하지 않는다. 비만료 슬롯은 전원차단 때 자동 인수되지 않으며 영구 분실은 옛 원격 권한 무효화와 새 격리 coordinator/D1로 별도 이전한다. 실제 Windows 로그아웃 반납도 미시험이다.

## 실패·정정·자료 보존

실제 live01은 SSLContext Python wrapper가 읽는 906B 공개 TRUSTED CA sidecar 누락, live02는 Docket 동적 burner_redis 누락이었다. native DLL 실패라는 초기 진단은 철회됐고, 정책 bytes를 보존하는 패키징/TLS 생성 및 MCP lifespan selftest로 보완했다. 이어 Astra가 FASTMCP_ENV_FILE 외부 합성파일 read2회를 밝혀2c 입력/cached Settings 격리·복원으로 닫았다. 최초실패·반례·원보고서는 보존한다. 최신 성공으로 과거실패를 지우지 않는다.

첫 DB 이중copy 공간preflight 누락/diskfull, IOERR로 미확정인 첫 scratch, 두번째 preflight 중단 뒤 plain 단일backup 성공을 구별한다. 유효 backup/원본/전체값 SHA·링크 원bytes는 보존했고 이번 task의 중복 미완성 scratch만 제한 정리했다. 사본 물리SHA 차이를 전체값 SHA 일치로 덮지 않는다.

후보8–11 NTFS압축은 논리bytes 보존에 성공했지만 free686,227,456→384,606,208B로 줄어 공간확보 성공이 아니다. compiler 중복20파일은 retained EXE와 byte-exact 복원 검증·recipe/hash를 남긴 뒤 정리해859,807,744B가 됐다. 원재현이 참조하는 후보10 PYZ는 보존한다. 후보13 중복 정리 공개 receipt를 직접 재독했다. .pkg23,301,623B와PYZ23,270,646B는 retained verified EXE의 suffix/CArchive entry에서 byte-for-byte 복원 검증·SHA·recipe를 보존한 뒤 두 중복만 정리했다. before_free619,315,200→after665,886,720B이며 original_data_or_evidence_deleted=false다. 후보10 PYZ는 여전히 제외한다. ZIP/dist/source/log/원문/유효backup의 고유자료 삭제 주장은 없다. 현재 약750MB는 root 시점 관찰이며 대량수집 보호를 완화하지 않는다.

## 정정·최종 전달과 검증 한계

사용자 U32 정확 원문은 “누구 답변을? 작업이 끝났는데?”다. root가 UI/Refresh 추가 질문을 전달 필수 관문으로 두어 불필요하게 보류한 판단을 바로잡았다. 이 발화를 GUI 성공/Refresh 완료나 새 구현 지시로 해석하지 않는다. 다음 수동 미확인4범위는 추가 답변 대기 작업이 아니다.

|범위|현재 확인|미확인 한계|
|---|---|---|
|최신 아이콘/GUI|COM4·실제 backend/UI/tunnel ready 및 native 정상종료/재실행|최신 frozen13 화면을 사용자가 직접 관찰했다는 답변 없음|
|Plugins Refresh|native Plugin 대표 list_news_outlets30 및 소스/STDIO/HTTP21|Refresh 후 신규21개 metadata/새도구 수동 호출 미실행|
|다른 PC|같은PC 한글/공백 이동·설치·COM 및 hosted 두논리기기 1owner/1busy|물리 두번째PC 미시험, 후보13 relocation은 공간으로 생략|
|Windows 종료|합성 소유 창 메시지와 실제 앱 native 정상종료·반납·재실행|실제 Windows 로그아웃/전원차단 반납 미시험|

FINAL-DOC-01은 root가 CURRENT_STATE 최신12-07 section·WINDOWS_INSTALL·WINDOWS_MULTI_PC_PLAN·WEB_APP를 갱신한 뒤 재독하여 closed다. 과거 날짜의 실패/pending 기록은 그대로 보존하며 현재 상태와 구별한다.

pr8-ready-20261207.json을 직접 읽어 2026-12-07T03:16:49Z의 draft=false/merged=false/head73f6d53/product2c를 확인했다. 같은 receipt는 checkpoint73f6d53 CI103/run47734786282 success를 결속한다. 제품 자체는 exact2c CI99·후보13·실제 운영 근거를 사용하며 문서전용 후속 CI와 섞지 않는다. 병합은 하지 않았다.

최종3기록·SHA 사본은 tmp/web-app-expansion-20261206/windows-portable/final-intent-snapshot-2c02944-final/revision-1/manifest.json에 고정한다. 공개 발화는 local snapshot41/273개(사용자31·assistant242)이며 Git에 올리지 않는다. 기록자는 다음 새 사용자 발화에 대응할 수 있도록 유지하되 의미 없는 반복 조회는 하지 않는다. 이후 새 사실이 오면 완료된 이번 감사와 별도의 delta로 누적한다.

## 후속 delta D01 — 기존 감사 완료 유지

U33 “그럼 PR을 병합할게. 따로 크롤러 사용에 영향을 끼치지 않게 전에 하던 컴퓨터 간 연결을 패치해줄래?”로 새 작업을 시작한다. 사용자가 PR8 병합을 맡고 root는 병합하지 않는다. 실제 병합 여부는 미조회다. 현재 앱·자료·사용에 영향을 주지 않는 별도 패치라는 조건 아래, 기존 PC전환/연결 이전 안정화와 자료공유 확장 중 범위를 root가 async 질문1개로 확인 중이다. 새 구현/검사는 아직 없으며 이 이전24항목 감사의 완료/21확인3부분검증 판정을 되돌리지 않는다. 상세는 local connection-followup-delta-20261207.md/json에 별도 누적한다.

### 범위 선택 후속

사용자 구조화 답변의 answer 값 “다른 PC에서도 같은 보관 자료를 사용할 수 있게 확장하기”을 API와 직접 대조했다. 기존 연결 안정화만의 수정이 아니라 새 보관 자료 공유/이전 범위다. root는 자동 공유 저장소 방식과 앱 자료묶음 export/import 중 선택을 추가로 물었다. 자동 방식을 선택하면 공유 저장 위치도 필요하며 아직 정해지지 않았다. 실행 DB 단순복사·다중PC DB sync 금지는 유지하고 일관 백업·원문·서지·FTS 보존으로 설계한다는 root 인계다. Claude 계획은 준비 중이며 실제 호출·완성 계획·코드·검사 결과로 승격하지 않는다. 이전 완료 감사는 그대로 유지한다.

## 66. 후속 전용 브랜치와 Claude 계획 최대 turn 중단

H/E: root가6a148ba 기준 feature/shared-archive-20261207 브랜치를 만들었고 기록자는 .git/HEAD ref에서 이름만 직접 확인했다. 원PR8/설치판은 건드리지 않았다는 root 인계다. 현재 C여유 약125GB는 root 관찰이며 원인 확인이나 우리 정리의 효과로 주장하지 않는다. 기록자는 저장장치·운영자료를 조사하지 않았다.

claude-plan-01/planning-invocation.json을 직접 읽었다. actual claude-opus-5-5/xhigh/Autocompact1M/context1000000/동일planner UUID ebd3…c65a, exit1/is_errortrue/result_type error_max_turns/num_turns10이다. 호출 max-turns9와 실제 count10을 그대로 구분한다. 최종 계획이 생성되지 않았고 구독한도 오류가 아니다. 원stdout/stderr/request/invocation은 tmp/shared-archive-20261207/claude-plan-01에 보존한다는 root 인계와 해당 파일 목록을 확인했다.

H: 같은 UUID plan02는 추가 읽기 없이 결론만 작성하도록 max3으로재개 중(session6853)이며 아직 결과가 없다. 자동공유 vs 명시적 자료묶음export/import 선택 답변은 여전히미정이고 제품코드변경도없다. 계획 승인/완성·새 기능·공유저장위치 확정으로 승격하지 않는다. 기존2c 감사완료는 유지하며 새D01에만누적한다.

## 67. Claude 계획완료와 부모의 보존·암호화 설계 보완

E: plan02/plan.md·planning-invocation과 docs/SHARED_ARCHIVE_PLAN.md를 직접 읽었다. 같은planner UUID/actualOpus5.5/context1M·xhigh/autocompact1M·1turn·exit0/is_errorfalse/resultsuccess/globalsettings불변으로 최종 계획이 생성됐다. plan01 max-turn실패 원근거는 그대로 보존하며 구독quota가 아니다.

계획은 공통코어를 먼저 만들고 자동공유/명시적export-import 앱통합은 선택뒤정하는 구조다. root는 Claude 원안의 VACUUM INTO 대신 readonly backup API, fetched_at기준 자동최신판정/병합과뉴스생략의배제, 평문자료secret-free가정금지를 명시했다. 원취득시각은 재추출에서도 유지될수있어시계값만으로새자료를결정하지않는다. 과거1GB미만공간도현재고정수치로쓰지않는다. 이차이는원Claude계획을지우지않고부모결정으로기록한다.

현재공통코어계약은 SQLite전체의raw열/payload/FTS·shadow/news항목·상태·체크·sequence와 originals의첫/capture sidecar·깊은이력·미참조원본까지보존하는것이다. fileURL/원문수치·수식·인용/검토근거를자동치환하지않고설정·자격·DPAPI·claim·임의inbox/전체연구폴더를묶지않는다. streamAES256GCM/인증header·16Btag/인증전ZIP해석없음/private scratch·초기32GiB상한·검증후새디렉터리stage만을계획했다. 현재DB덮어쓰기/기존자료병합/활성화/서버재시작은이단계에서하지않는다.

H: root가 사용자 허용 GPT6.1Sol/High archive_bundle_core에게새모듈+새합성검사2파일만위임했고기존파일·운영접근은금지했다. worker실제결과는아직없다. 읽기전용Sol inventory는보존계약8항목확인으로완료됐다는인계지만기록자가해당원보고서를읽거나제품결함/검사통과로인증한것은아니다. root공식문서조회는SQLite backup/cryptography계약을확인했고검색에비밀/코드를보내지않았다는인계다. 기록자직접외부조회는없다. 자동vs수동선택·저장위치/인증은여전히미정이며새묶음/앱통합/후속PR완료로표시하지않는다. 이전24항목감사완료는유지한다.

## 68. 공통 코어 초기검사와 FTS 비용 대조·부모 보완

H: 새코어 worker의초기26합성검사/Ruff통과보고는최종검증이아니다. root는FTS무색인중첩scan·posting무결성·암호최소12자·같은볼륨동시사본공간·허용DDL검사5항목을검토해현재보완중이다. 이사항은신규미완성코어에대한부모검토이며이전배포2c의새확정결함으로합치지않는다.

E: root-review/fts-query-scaling.json은synthetic_only/initial_draft_query_reproduction=true다. 100→400행에서초안SQL의대략VMops124,100→1,936,400(약15.6배), FTS를바깥루프로둔대조2,400→9,600(4배)을직접확인했다. queryplan도초안SCAN p+SCAN f LEFT-JOIN과대조SCAN f+archive_pages index search를구분한다. 이는독립합성SQL비용대조이며최종모듈전체성능·실제운영자료·벽시계지연실측이아니다.

H: 첫긴fixture경로실패는fixture이름을짧게조정했고기존OriginalStore/운영코드는바꾸지않았다. 자동vs수동방식선택은아직pending이며현재앱설정/서버/DB/원문은사용하지않았다는인계다. root보완후최종검사·계획/독립검토·앱통합·운영실행은각각별도근거를기다리며초기26pass만으로완료로쓰지않는다.

## 69. 긴 경로 실패 독립 분리: 신규 코어3건과 기존 조건33건

E: root-review/long-path-initial-failure.json을직접읽었다. root결합합성회귀는36fail127pass1skip4warnings36.41초다. 새bundle stage3fail은긴capture sidecar의target_file.open(xb)에서Windows일반경로길이를넘어FileNotFoundError가난신규코어결함이며실제수정이필요하다. 앞절의첫fixture짧은이름조정만으로새코어긴경로지원이해결됐다고쓰지않는다.

나머지33fail은변경없는기존OriginalStore의os.link capture경로가긴basetemp에서제한을넘은별도조건이다. 원metadata는full_original_tool_output_was_truncated=true를명시한다. 실패metadata/가능한원근거를보존하되전체원툴출력이완전하게남았다고주장하지않는다. operating_data_used=false/existing_originals_code_modified=false를확인했다.

E/H: 기존archive/originals/news_monitor/longdoc4묶음만짧은새합성tmp/rb01에서다시실행한로그/XML은125pass4warnings14.09초다. txt끝의실제집계를직접읽었고기존코드의조건차이대조로둔다. 신규코어3fail폐쇄나최종전체검사통과를이수치로대체하지않는다.

H: root가새코어worker를재개해내부검증후extended localdrive FS I/O·긴scratch회귀를보완중이다. OS설정/기존OriginalStore/운영자료는바꾸지않았고아직앱통합/배포완료가아니다. 새후속코어결함과이전2c완료감사는분리하며자동vs명시적통합선택도미정이다.

## 70. 공통 코어 최종 제한검사와 진행중 체크포인트

E/H: root-review/bundle-final.txt끝의53pass1skip24.22초와XML파일존재를직접확인했다. skip은Windows symlink권한이라는root인계다. 기존관련4묶음125pass4warnings14.09초는별도짧은basetemp로그이며새bundle/전체제품실행수치와합산하지않는다. 새2파일Ruff최종통과는root인계다. 기록자는어떤제품검사도실행하지않았다.

source2파일의실제SHA를읽기전용계산했다. archive_bundle.py40,081B/e78b259d9826fb2f2581516e5fb9c8f527d9d09cea515fd3d8eab91b1cd8ccf1, test_archive_bundle.py24,140B/e604b9369475fa77305a4e7d3fa0edfd26c581c417641c99e840dcc7af1db4b7로worker인계prefix와일치한다. 이시점은공통코어작업중내용이며아직commitSHA라고쓰지않는다.

H: worker2단계수정은긴capture·DB경로260자초과에서내부검증후extended localdrive I/O를사용하고readonlyURI를유지해신규3fail을닫았다. 원root긴경로3+기존조건33실패는보존한다. SQLliteral의공백정규화반례도수정·합성확인됐고큰base64JSON대신chunk-framed값hash를사용한다. 검사통과는원문내용을receipt에노출했다는뜻이아니다. OS설정·기존OriginalStore·운영앱/자료는바꾸지않았다는인계를유지한다.

root가계획/CURRENT에코어결과와통합방식pending을갱신할예정이다. 자동vs직접파일선택은여전히미정이며공통코어통과를전체제품·자동공유·앱배포완료로쓰지않는다. root는새feature브랜치에서공통코어+계획+기록의진행중commit을준비하며PR8병합은사용자가맡는다. 새PRready지시나새범위최종감사완료가아니다.

3기록을 tmp/shared-archive-20261207/pre-commit-record-snapshot/revision-1/manifest.json으로고정하고rootcheckpoint동안tracked3만동결한다. 기존24ID/2c감사21확인3부분검증은그대로두고새D01진척과소스2SHA를별도manifest에결속한다. 요청대로공개스냅샷반복은하지않고현재snapshot43을유지한다. 새선택/근거가오면delta로이어간다.

## 71. 자동 방식 확정·기존 비공개 R2/D1 후보 조사

U35 정확 원문 “자동으로 해줘”를 공개 API에서 직접 확인했다. D01의 자동vs수동 선택은자동으로확정됐으며더이상그질문답변을기다리지않는다. 이선택이R2구성완료나저장소특정구현승인을대화원문으로제공한것은아니며root가요청범위안에서설계를구체화한다.

H: root는Sites스킬/스토리지지침에서기존비공개Site의R2 binding자동provision지원가능성을확인했다. native조회 project appgprj_6b14fe731b7c8191a320fd1e0b08948d/slug research-crawler-pc-lock-20261206은active/version1/currentuserowner이고custom정책owner1/groups0/external0을유지한다. service access는존재만확인했으며원토큰출력/파일저장없이rootfunctions메모리만유지한다는인계다. 기록자는nativeSite/credentials/키/DB에접근하지않는다.

현재후보는이기존owner-privateR2와D1공유슬롯에선택적자동동기화를붙여새클라우드계정질문없이진행할수있는지Claude계획을재개해검토하는것이다. R2직접ACK가디스크폴더동기화지연보다명확한게시근거가될수있음을root가공식문서에서확인했다는인계이며기록자가외부문서를조회하거나실제속도/게시성공을측정한것은아니다.

아직R2실제provision/새코드배포/운영보관자료upload는없다. 7370911공통코어의제한합성검사통과와전체자동기능완료를구별한다. 현재사용·설치판·원문보존,실행SQLite단순복사/다중PCDBsync금지와기존2c감사완료는유지한다. 새동기화계획/앱통합/보안검토/전체검사/배포/최종감사는미완이다.

공개스냅샷44는294개(사용자34/assistant260)다. 직전경계가최근100item밖으로밀린turn은olderitem2페이지를읽어경계뒤공개발화만추가했고system/추론/도구/명령은저장하지않았다. 이전공개전사와immutable기록은그대로보존한다.

## 72. 자동 계획03·04 정정 수용과 구성요소 합성검사·통합 진행

E: claude-plan-03/04의plan.md와invocation을직접읽었다. 동일planner UUID/actualOpus5.5/xhigh/autocompact1M/context1000000·globalsettings불변이며03은12turn/04는1turn·각exit0/is_errorfalse/success다. 이는계획·조건부구현방향확인이며새코드독립approve/운영완료가아니다. plan03은원안이고최신계약은plan04의정정으로읽는다.

설계는기존owner-private D1/R2의암호화immutable snapshot/원본pack,8MiB part의SHA검사→R2 putACK→D1 part기록→seal→fenced head CAS다. root7정정은자동snapshot DB만DEFLATE/수동coreSTORED, hardlink재사용철회·core st_nlink거절유지/복사검증, archive키를동일DPAPI blob에서원자저장, 이미자동요청한소유자--archive-seed로충분·library없는replica의임의local실행철회, 이전running/publish_pending취소때반납금지, already_committed멱등성공도현재slot fencing, knownrevision만으로localclean을증명할수없음을모두수용했다. 원03의별도archive레코드·hardlink·시작취소무조건release·library없는replica fallback을현재채택설계로표시하지않는다.

계획04 필수6조건은모든멱등성공/head조회권한의수정형SLOT_OK no-op와stale세대409,필요할때만v2profile쓰기/rollback·키보존,nonempty/nonreplica/no-library조건seed와취소후sealedpack재사용, GCM tag검증후ZIP해석·DB선언SHA/CRC·32GiB/디스크/취소/시간한도,원본복사hash재검증/배타게시/GC없음·판본공간증가,이전dirty/pending/conflict/변경감지상태의취소release0회다. 조건부계획승인이실제모두구현검증됐다는뜻은아니다.

H: 구성요소worker검사는profile122pass1skip,codec36pass+readonlycontrol1,common53pass1skip,remote43pass,serviceNode23/SQL12pass,OriginalStorelongpath68pass다. 각구성요소범위·대조가있어합산전체통과로쓰지않고원receipt경로/동일source최종검증을아직직접대조하지않았다. workerfrozen뒤rootArchiveSync와journal/ownership/hostUI/prepare+CI통합작업을새로분담해진행중이다. Foundation7370911push는앞선체크포인트이며이번통합완료커밋으로세지않는다.

기존비공개Site source열기/682dependency설치/새migration0001생성까지만진행했고배포/R2provision/seed/upload/기존runtime변경은아직없다는root인계다. 서버가localclean을증명할수없음·비참여CLI/예약작업·강제종료/오프라인소유권유지·키분실·다른계보자동병합금지·실제binarydispatch/seed/2PC단계분리의한계도계획에명시됐다. 기존완료감사는유지하고D01전체자동기능/새독립검토·배포·최종감사는미완이다.

## 73. 첫 통합 전체검사·로컬 wire 왕복과 fresh 검토용 기록 동결

E: full-first.log의 실제 집계는 3,516 pass·6 skip·경고7·278.93초다. XML은 tests3,522/skip6/failures0/errors0/time278.783초여서 stdout 시간과 구분한다. Ruff·Node25·21도구 전송·desktop 통과는 root 인계다. 이후 CPU hash 취소와 seed guard 두 사례 검사는 진행 중이므로 이 앞선 전체 결과를 최신 추가 변경의 검증으로 자동 승계하지 않는다.

E: local-wire/run-20261207-145726/receipt.json을 직접 읽었다. 실제 빌드된 로컬 loopback Worker/D1·R2 경로에서 합성 논리기기 A→B→A 왕복이 success/85HTTP/11.297초다. DB5표(archive_pages/FTS/news_items/news_checks/news_state)의 값 hash와 원본9→12파일을 대조했고 8MiB part PUT/GET이 있다. 실제 Worker commit200 응답을 네 번 전송 단계에서 버려 B를 pending으로 만들었을 때 claim bytes는 유지되고 release 요청은0회다. B가 같은revision3을 복구/반납한 뒤 A가 B의 DB/원본12개를 복원하고 원래 A판본도 보존했다. 마지막 generation4·active0/Worker종료·포트폐쇄, 대상source 전후SHA 일치를 확인했다. 이는 Sites platform인증·실제호스팅quota·물리2PC·브라우저/운영runtime 검사가 아니다.

H: host72/launcher94 구성요소 검사를 확인했다는 root 인계다. root는 마지막 CPU hash취소·seedguard 검사를 더 진행 중이다. 이전 구성요소 결과와 합산한 새 전체통과 수를 만들지 않는다. 기존 감사와 새 D01 최종 검토는 구분한다.

H: 검증 전용의 별도 owner-private Site appgprj_6b164acdc7408191a8d618ec16f117f3만 새로 만들었다(owner1/groups0/external0/envrevision1, 합성키 digest secret). 처음 빈 remote source에서 manifest가 없어 source open이 실패했고 같은ID를 project setup 후 다시 열어 수정했다. 682dependencies설치·package/build진행 단계다. 기록자는 secret 값/서비스접근/운영자료를 읽지 않았다. 기존 production Site는 source build통과/R2선언만 있으며 publish/seed/install/기존runtime변경은 없다. 두 Site를 같은 실제운영배포 근거로 합치지 않는다.

E/H: docs/AUTOMATIC_ARCHIVE.md를 읽어 자동 공유 사용·암호화/원본/뉴스·미완게시 소유권유지·복제판본보존·비참여CLI/예약작업·키/연결파일 범위를 확인했다. 사용법 문서는 실제 설치·호스팅 성공 영수증이 아니다. root의 계획 문서 갱신은 현재 통합 진척과 별도로 남긴다.

3기록을 tmp/shared-archive-20261207/fresh-review-record-snapshot/revision-1/manifest.json으로 고정한다. fresh 독립 검토/commit 동안 tracked3는 수정하지 않는다. 새 사건은 NEW tmp D01-after-freeze-20261207.md/json에만 이어 쓰며 고정 기록 사본과 로컬 공개스냅샷44는 그대로 둔다. D01 최종 의도감사는 fresh 검토와 실제검사 뒤 별도 단계이며 지금 닫지 않는다. 이전2c의 완료감사/24ID/21확인3부분검증은 유지한다.

## 74. 동결 직전 추가 로컬검사와 격리 privateSite HTTPS 성공

H: root integration-final-local은86pass1skip3warnings53.32초(library60/lifecycle20/host6)이고 library취소회귀60pass1skip·Event kwargs반영, lifecycle worker의seedguard2사례추가22pass를별도로확인했다는인계다. 앞선전체3,516pass를새추가변경전체검증으로바꾸지않으며구성요소중복을합산하지않는다.

H/E: 별도검증Site appgprj_6b164acdc7408191a8d618ec16f117f3는version1/source d137447dfff327603c656d09edee7884c06c9a9c/nativeprivatepublish성공/envrevision1·owner1/groups0/external0이라는root인계다. hosted-run-20261207-150520-999600/receipt.json을직접읽어actualhosted_https=true/success/90HTTP/55.782초,revision0→3/finalactive=false/finalclaimfilesabsent=true·대상source전후SHA일치를확인했다. 합성논리A→B→A에서DB5표값hash·원본9→12파일왕복,실제성공commit응답유실후claimbytes보존/release0·복구후반납과8MiBpart전송을확인했다. 원로컬85HTTP와새실제HTTPS90HTTP는각각별도근거다.

이결과는격리private검증Site/한Windows호스트의두논리기기·합성자료다. 운영coordinator/연구원문/설치판은무접촉이고브라우저UI·물리2PC는시험하지않았다. 직접SQL조회없이최종슬롯은HTTPstatus로확인했으며service token은메모리만·합성DPAPI설정은dummy라는receipt한계를유지한다. 기존productionSite는v1/source92fc3e7그대로이며자동공유patchpublish/seed/install/runtime전환은없다.

root는이후frozenEXE Archivecodec selftest한검사추가뒤commit/freshreview를진행할예정이다. 그변경과향후판정은NEWtmpdelta에만기록한다. 요청한최신사실을포함한reviewpacket은 tmp/shared-archive-20261207/fresh-review-record-snapshot/revision-2/manifest.json이며revision-1은수정하지않고보존한다. 더이상tracked기록을변경하지않고root해제까지동결한다. D01최종의도감사는fresh검토/실제운영확인뒤별도이며기존2c완료감사는유지한다.
