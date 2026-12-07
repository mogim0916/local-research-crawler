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


---

# D01 보관함 자동 공유 — 최종 의도 대조

**감사 완료·납품 가능. 새 확정 제품 불일치 0건, 필수 수정 0건**이다. 제품 기준은 75472be977dfc432d4d9509684f17bb918cabfca이며 D01 수용 항목12개 중 **10개 확인·2개 제한 검증**이다. 이전24항목 감사(21확인/3부분검증)는 닫힌 기준으로 유지하고 재개하지 않았다.

사용자 원문은 “그럼 PR을 병합할게. 따로 크롤러 사용에 영향을 끼치지 않게 전에 하던 컴퓨터 간 연결을 패치해줄래?”, 선택 답변 “다른 PC에서도 같은 보관 자료를 사용할 수 있게 확장하기”, “자동으로 해줘”다. 새 클라우드 계정을 사용자에게 추정 지정하지 않고 기존 owner-private Site/D1/R2에 자동 기능을 붙였다. 현재 사용 보존 조건 때문에 새 기능의 첫 실제 자료 게시를 **다음 정상 앱 실행**으로 준비했다. 현재 oldbuild의 ready를 새 자동기능이 이미 활성화된 것으로 해석하지 않는다.

같은 기록자가 계획·현소스·명명된 receipt를 직접 읽기 전용 대조했다. 제품 수정·검사 실행·운영 .env/키/DPAPI/DB본문·외부네트워크 접근은 하지 않았다. 공개 대화 기록 API만 사용했다. 이 감사는 두 코드 검토를 대체하지 않는다.

## 수용 항목

|ID|사용자 의도|소스 근거|판정·확인|한계|
|---|---|---|---|---|
|D01-01|U33·U34·U35: 별도 패치로 같은 보관함을 자동 사용|docs/AUTOMATIC_ARCHIVE.md:1<br>docs/SHARED_ARCHIVE_PLAN.md:5|확인 — 정확 원문3개와 자동 선택을 대조했다. PR8/기존24항목 감사와 별도 D01·feature브랜치/PR9로 개발했다.|PR8 병합은 사용자 담당이며 root는 병합하지 않았다.|
|D01-02|다른 PC의 시작에서 최신 자료를 자동 준비|src/local_crawler/desktop/archive_sync.py:322<br>src/local_crawler/desktop/host.py:338<br>src/local_crawler/desktop/library.py:275|제한 검증 — claim→검증/stage→durable running→활성DB backend/tunnel 순서를 직접 확인했다. exact754 실제HTTPS100회에서 missing-parent replica를 포함해 A→B→A가 성공했다.|두 논리PC/한Windows호스트다. 물리두번째PC·실제첫seed는 미실행이다.|
|D01-03|종료하면 자동 저장 뒤 다른 PC로 인계|src/local_crawler/desktop/host.py:435<br>src/local_crawler/desktop/archive_sync.py:424<br>src/local_crawler/desktop/managed.py:167|확인 — writer/gate·자기tunnel/backend 정지→snapshot/commit→clean→release를 확인했다. 실제 ACK유실에서 claim보존/release0 후재개·finalslot비움이 확인됐다.|OS강제종료 안에 대용량 저장/반납을 보장하지 않고 미완상태를 보존한다.|
|D01-04|현재 크롤러 사용과 운영자료에 영향을 주지 않기|src/local_crawler/desktop/frozen_install.py:56<br>services/pc-lock-coordinator/queries.json:2|확인 — production v2 게시 후 기존STATUS가 before/after 정확히 같고 ready/oldbuild/verified/tunneltrue였다. 새파일·COM4만준비했고 appstartstop/DB/profile/upload는false다.|기존 프로그램13/old4링크bytes는보존한다. 현재oldready를새공유활성화로바꾸지않는다.|
|D01-05|DB 본문·FTS·뉴스·서지·원문 이력 보존|src/local_crawler/archive_bundle.py:309<br>src/local_crawler/archive_bundle.py:325<br>src/local_crawler/archive_bundle.py:585<br>src/local_crawler/archive_sync_bundle.py:439|확인 — mode=ro/고정readtransaction backup API·전체값hash·schema/FTS검사·원본/sidecar/capture inventory·새판본게시를 직접 확인했다. 실제왕복에서5표값/원본9→12와이전판본보존을대조했다.|전체연구 raw/replay·inbox·모든작업폴더백업이아니며 fileURI를재작성하지않는다. 실제3GB원자료왕복은미실행이다.|
|D01-06|원격 자료 암호화·인증과 자료키 분리|src/local_crawler/archive_bundle.py:704<br>src/local_crawler/archive_bundle.py:794<br>src/local_crawler/desktop/profile.py:214<br>src/local_crawler/desktop/profile.py:572|확인 — GCM tag검증후ZIP해석·독립랜덤자료키·DPAPI단일blob·v1/v2연결전송·repair/import시기존키/기기/claim보존을확인했다. 서버는암호문만보관한다.|privacy합성3값 hit0는보편적 secret부재증명이아니다. 키분실시원격평문복구·키교체/GC는범위밖이다.|
|D01-07|한PC 권한·최신head·늦은응답 보호|services/pc-lock-coordinator/archive-queries.json:6<br>services/pc-lock-coordinator/archive-queries.json:10<br>services/pc-lock-coordinator/archive.mjs:107<br>services/pc-lock-coordinator/queries.json:7|확인 — 현재owner/proof/generation과expectedhead를SQL에서fence하며R2 partACK후D1기록·seal·headCAS로게시한다. legacyclaim/release는library활성뒤차단,verify는유지한다.|knownrevision만으로localclean을서버가증명하지못하므로클라이언트정지/게시순서도필수다. 비참여CLI/예약writer는계약밖이다.|
|D01-08|취소·충돌·응답유실에서도 양쪽 자료와 복구 보존|src/local_crawler/desktop/archive_sync.py:226<br>src/local_crawler/desktop/archive_sync.py:283<br>src/local_crawler/desktop/library.py:184|확인 — make_pending 완료전 conflict/base보존,단일journal save로base/pending/phase전이,로컬선택전체판본·실패UI복원·dirty상태반납금지를직접확인했다. R3중단6경우/재시작통과근거와결합했다.|실제전원차단을시험한것은아니다. 서로다른계보/행을자동병합하지않는다.|
|D01-09|새 PC·공간·불완전 원본·Windows 경로 경계|src/local_crawler/desktop/archive_sync.py:124<br>src/local_crawler/desktop/archive_sync.py:151<br>src/local_crawler/desktop/archive_remote.py:350<br>src/local_crawler/originals.py:28|확인 — 부모없는설정경로/없는drive루프종료,진짜자료seed자격,whole+part공간예산,unknown/temp미삭제·엄격known2alias privatecopy,Windows EACCES최대5회/.25초만재시도를확인했다. 최초실패와R3폐쇄를보존했다.|진단temp는읽거나게시하지않는다. sidecar만있는판본은자료로판정하지않되원위치보존한다.|
|D01-10|정확한 코드의 새 설치판과 회귀 확인|packaging/windows/app_entry.py:10<br>src/local_crawler/desktop/frozen_install.py:56<br>src/local_crawler/desktop/selftest.py:75|확인 — exact754/R3둘approve·전체3605/CI112·후보16 EXE35·archive5·source385/Gitarchive·seed10mock/embedded3/dryrun0을구분해결속했다.|dryrun만으로실제childargv전달을증명하지않는다. 실제COM4와소스전달경로를별도로확인했다.|
|D01-11|현재 사용을 유지한 배포·자동활성화 준비|src/local_crawler/desktop/frozen_install.py:56<br>src/local_crawler/desktop/__main__.py:125<br>src/local_crawler/desktop/archive_sync.py:337|제한 검증 — production nativev2/owner1·group0·external0/env1과candidate16설치/launch에만seedflag·기존자료미접근을확인했다. 첫실제자료게시를다음정상시작에미뤄현재사용을보존했다.|실제3GB seed·그종료시간·원격대용량quota/peakRAM·물리2PC는미실행이다. 이것을현재활성화성공으로쓰지않는다.|
|D01-12|Claude 계획/두 fresh 검토·지속 기록·별도 PR 전달|docs/SESSION_RECORD_20261206.md:1<br>docs/AUTO_ARCHIVE_CONTRACT.md:1|확인 — 계획01max-turn실패/02·03·04완료,원안7정정/6필수조건,두fresh초기request_changes→R2→R3approve와실제근거를직접대조했다. 별도PR9/미병합·필수수정없음으로전달가능하다.|PR9 ready는root의마지막전달행위다. 추가GUI답변/Refresh를납품관문으로만들지않는다.|

## 실패와 수정의 연결

|단계|사실과 결과|
|---|---|
|공통코어|Claude01 max-turn오류는구독quota가아님. 계획02완료 뒤 root가backup API/뉴스보존/암호화/시계병합금지를보완했다. FTS124100→1936400 VMops 반례와외부FTS루프2400→9600 대조, 긴stage3+기존긴fixture33실패를보존하고코어53/1skip·별도기존125로검사했다.|
|자동선택·계획|U35 자동으로확정. 계획03/04가7정정·6필수조건을구체화했다. 원안의hardlink/별도키레코드/무조건취소반납/replica-localfallback을최종계약으로승계하지않았다.|
|eb4902/R1|두fresh초기판정request_changes. 없는data부모·sidecar충돌·crashartifact·DTO/공간/R2helper·seedflag를수정했다. 당시로컬85/격리HTTPS90/CI108성공이모든문제부재증명은아니었다.|
|8a2b154/384files R2|oldSA01–06/bootstrapclosed. 새atomicpending P2·temp-onlyseed P2·missingdrive P3와전체검사1fail3585pass7skip/Windows실제200x6의55실패를보존했다. “8a384”는SHA+파일수축약으로별도commit이아니다.|
|75472be/385files R3|두R2최종뒤atomicstate·진짜seed자격·drive끝조건·boundedEACCES를고쳤다. 실제stress200x6 실패0, root관련117/1skip·두R3approve(Astra35/40.82초,Claude정적6turn),최종전체3605/7skip와CI112를결속했다.|

원보고서·실패·하니스초기오류·원source/단계별manifest·기록revision1/2는 덮어쓰지 않았다. 상세 시간순 기록은 SESSION_RECORD의D01/AFD절과 로컬 D01-after-freeze-20261207.md/json에 있다. 코드상 새 gap은 발견하지 못했다.

## 최종 실행·배포 근거

공통prefix는 tmp/shared-archive-20261207/다. 로컬근거는다른clone에없을수있다.

- full-round3.log/XML:3605pass7skip7warnings343.41초. ci112-receipt.json:exact754/run47769649829·전단계성공,Windows3569pass43skip6warnings268.99초/Ubuntu3490pass122skip6warnings137.10초. clone/platform skip을 운영자료검증으로 세지 않는다.
- local-wire/hosted-run-20261207-161546-893000/receipt.json:exact754·격리privateHTTPS100회61.047초,두논리PC A→B→A/DB5표값·원본9→12/8MiB·실제commitACK유실후반납0·복구,missingparent전후absenttrue/7source전후동일/finalactivefalse/claim0. 실제호스팅이지만production3GB/물리2PC/GUI는아니다.
- artifact-validation-16/artifact-final-validation-receipt.json:release91c17d2b602b00e85bb8acb20836a429de9c505292cb35fce7bdb7105002ad4b,ZIP76c469a73ec707600a13eac72b109034bb2205435fb1e87cfd0da0afde04956e. EXE35검사2회·archive5·privacy2279파일/합성3hit0·385source/Gitarchive·seedmock10/embedded3·actualdryrun0/nochange. worker receipt의delivery_approved=false는오프라인하니스가납품승인을하지않은범위표시이며다음실제설치근거와구별한다.
- production-deployment-receipt.json:기존URL/nativeprivateversion2/sourcefb5e9c16fc28c6bb5bb9270861b7da0ea209c75e/envrevision1·owner1/groups0/external0/deploymentsuccess. 운영자료upload와runtime재시작은false다.
- first-pc-next-launch-75472be/receipt.json:프로그램16/COM4target·인자확인·old4linkbytes백업·oldprogram13보존. production게시후runtimeSTATUS가전후정확히같은oldbuild38c73e/ready/verified/tunneltrue다. appstartstop/DBopen/profileopenchange/realarchiveupload모두false다. 다음정상실행용준비와현재실제활성화를명확히구분한다.
- final-code-integrity.json:product/test/config374개changed없음. reviewmanifest385개와모집단이달라수치차이를파일유실로해석하지않는다.

## 전달 판정과 남은 검증 범위

D01 구현·검토·배포준비는 사용자 요청에 부합한다. 실제운영3GBseed/큰자료종료시간·quota/peakRAM,물리두번째PC,실제전원손실/OS로그오프는 수행하지 않았다. 이한계는 성공으로채우지않으며 현재사용을유지한단계적적용을실패나필수추가답변관문으로바꾸지않는다. CLI/STDIO/예약수집의비참여·키분실·자동GC없음·자료증가한계도안내에남긴다.

PR8 병합은사용자담당이고root는병합하지않았다. PR9는감사시점draft이며root가최종문서/ready전달을마무리할수있다. 새GUI답변/Refresh를인위적납품차단으로추가하지않는다. 이후첫실제seed/두PC결과는새delta로기록한다.

공개발화는local-only snapshot45/315개(사용자34·assistant281)로보존했고기존base44는불변이다. 최종고정3파일의manifest는 tmp/shared-archive-20261207/final-intent-audit-75472be/revision-1/manifest.json이다.
