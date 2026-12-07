# 사용자 의도 대비 구현 최종 점검 초안 — 2026-12-07

현재 제품 2c02944a3af3d8b3553f03a997979c238394d265에서 새로 확정한 제품 불일치는 없다. 기존24항목 중 **19개 확인, 5개 부분 완료**다. 최신 frozen13의 사용자 아이콘 “준비됨”과 Plugins Refresh 답변을 기다리므로 최종 완료 판정은 보류한다. 이 점검은 같은 기록자가 소스·계획·명명된 근거를 직접 대조한 것이며 Claude/Astra 코드 검토를 대체하지 않는다.

코드·제품 테스트를 실행하지 않았고 네트워크·운영 .env·키·DPAPI·DB본문에 접근하지 않았다. root 실행 결과는 지정 receipt를 읽어 확인했다. 공개 대화 읽기 API만 사용했고 원문은 로컬에만 둔다. 이전 진행중 검토는 로컬 보존 사본과 ledger에 남겼다.

## 기준과 사용자 의도

사용자 명시는 기존 품질 개선·지원 범위 확대·PowerShell 없는 아이콘 시작·각 Windows PC 설치·공유 잠금으로 한대만 자동 허용·Claude 계획/검토와 Codex 구현·지속 recorder·새 맥락 두 검토자다. M1–M4/300쪽 창/비만료 세대 프로토콜 등은 요청을 구체화한 계획 세부로서 구별한다. “공유 잠금 빼면 다른건 괜찮냐”는 상태 질문이었고 제거 지시가 아니다. “PR을 병합할 필요는 없어?”도 병합 실행 허가로 바꾸지 않는다.

## 현재 실행 근거

- 후보13: 실제 EXE30검사5.657초, TLS/httpx·실제 FakeService MCP lifespan 시작/종료·CA/burner pyd 포함·합성 외부 env challenge·privacy2279파일/합성3값 hit0. exact Git archive/작업사본 source346개 결속. Python socket 시도0이며 native 확장 소켓 전체를 관측한 뜻은 아니다.
- 실제 첫PC: 후보13 COM4/policy SHA 설치 후 live03 PID15524에서 backend8765/UI8766/tunnel ready/shared verified. 정상 종료에서 포트닫힘·durable claim clear·hosted slot inactive를 확인하고 PID18380으로 ready 재시작했다. lifecycle01 즉시 PID assert race 실패는 보존했고02는 PID퇴거를 wait하는 harness 보완 뒤 통과했다.
- 실제 Plugin: 재희의 연구 크롤러 native namespace mcp__codex_apps__app_d49078c741ae/list_news_outlets가30곳을 반환했다. connected mcp__local_research_crawler의 대표 호출과 별도 증거다. Plugin metadata21개 갱신은 아직 사용자 Refresh 확인이 필요하다.
- 보관 데이터: 운영전환 후 일관된 readonly snapshot의 archive_pages/FTS 각7599행 전체 값 SHA가 사전 유효backup과 완전히 같다. 검사 자체 source write없음이며 정상 WAL/journal에 따른 파일 physical hash 불변을 주장하지 않는다.
- 최신 코드: Astra envclosure approve/원 외부 합성 env read2→0/독립8pass, Claude envclosure16turn actualOpus5.5/xhigh/context1M approve. Claude는 revision-2 기록3개를 읽고 I07/U21–25를 명시했으며 Site 미게시/빈cwd 비접근 보장이라는 이전 오판을 정정했다. 당시 보고서의 운영pending은 그 검토시점이다. 이후 live03/재시작 성공으로 현재 상태가 갱신됐다.
- CI99 exact2c: Windows3148pass43skip4warnings193.70초, Ubuntu3121pass70skip4warnings77.82초. Node11/STDIO·HTTP21/desktop/wheel/cleanvenv 등 전단계 성공. clone/platform skip은 운영PC 원자료 성공으로 세지 않는다.

위 실행 근거 공통prefix: tmp/web-app-expansion-20261206/windows-portable/. 파일은 final-checks-2c02944/artifact-final-validation-receipt.json, first-pc-runtime-upgrade13-20261207-01/receipt.json, first-pc-live-20261207-03/receipt.json, first-pc-lifecycle-20261207-02/{receipt.json,native-plugin-catalog.json}, post-transition-archive-content-20261207.json과CI99 원로그다. 로컬 근거는 다른 clone에 없을 수 있다.

## 24항목 직접 대조

|ID|사용자 의도/계획|현재 소스·문서 근거|판정과 실제 확인|남은 범위|
|---|---|---|---|---|
|I01|분과·언어별 실제 사용으로 우선 보완점 파악|docs/benchmarks/usability-20261205.md:7|확인 — 8분과·8언어·32과제·64검색·122호출·581건 메타데이터 판정을 출발 근거로 사용했다.|새 전체 분과 평가·일반 검색 품질 인증을 했다는 뜻은 아니다.|
|I02|명확한 계획, Sol 작업자 수정·부모 통합|docs/USABILITY_FIX_PLAN.md:11<br>src/local_crawler/providers/kci.py:298<br>src/local_crawler/scholarly_landing.py:373|확인 — 역할 명세와 No Data 정상 빈 응답/Nature 미리보기 거절의 실제 분기를 확인했다.|정확한 재실행은 이전 보존 재현 근거를 사용했으며 이번 기록자는 실행하지 않았다.|
|I03|Astra 독립 검토·수정·재검토|docs/benchmarks/independent-review-fixes-20261206.md:29<br>src/local_crawler/providers/pubmed.py:415<br>src/local_crawler/archive.py:153|확인 — 이전10지적 폐쇄, 질의 소실 표시와 중앙 보존 경로를 확인했다. PR7 병합 단계와 PR8을 구별했다.|옛 승인만으로 최신 2c delta 승인을 대체하지 않았다.|
|I04|기존 기능 다듬기와 지원 범위 확대|src/local_crawler/server.py:32<br>src/local_crawler/server.py:461<br>src/local_crawler/server.py:646<br>src/local_crawler/desktop/proxy.py:12|확인 — M1–M4와 신규4도구가 21개 MCP/REST/CLI·고정 UI 프록시로 이어진다.|M1–M4 세부는 Claude 계획으로 구체화한 설계이며 사용자 개별 승인 발언으로 소급하지 않는다.|
|I05|Claude 계획·검토, Codex 구현·실행|docs/WEB_APP_EXPANSION_PLAN.md:6|확인 — TLS계획5turn·lifespan계획3turn·최신독립closure16turn actual Opus5.5/읽기전용을 확인했다. U31은 상태 질문이다.|계획 승인과 코드 승인, recorder 의도 점검은 서로 다른 관문이다.|
|I06|Claude Autocompact 1M|docs/WEB_APP_EXPANSION_PLAN.md:3|확인 — xhigh/--autocompact1M와 process-local 1000000 환경 및 실제 contextWindow1000000을 구별해 확인했다.|정확히 1M에 compaction이 실행된다는 보장은 하지 않는다.|
|I07|아이콘→그 PC 서버와 브라우저|src/local_crawler/desktop/frozen_install.py:56<br>src/local_crawler/desktop/__main__.py:76<br>src/local_crawler/desktop/host.py:253|부분 완료 — COM4 설치·실제 backend8765/UI8766·tunnel ready/shared verified·정상 종료 뒤 새PID18380 준비를 확인했다.|현재 frozen13 아이콘을 클릭해 준비됨이 보인다는 사용자 최종 답변이 아직 없다. 초기 source UI 관찰을 최신 frozen 사용자 성공으로 쓰지 않는다.|
|I08|기존 서버 보호·자기 서버만 정지|src/local_crawler/desktop/host.py:141<br>src/local_crawler/desktop/verified_transport.py:20<br>src/local_crawler/desktop/host.py:358|확인 — 관리 모드는 점유 backend 재사용을 거절하고 자기 tunnel/service만 정지한다. 개발 모드는 같은 TCP 증명 뒤 인증한다.|현재 전환은 사용자가 옛 수동 서버를 종료한 뒤 진행한 승인된 변경이다. 옛 PID를 지금도 유지한다고 쓰지 않는다.|
|I09|웹 인증·안전한 로컬 읽기|src/local_crawler/desktop/ui_app.py:64<br>src/local_crawler/desktop/local_actions.py:23<br>src/local_crawler/desktop/proxy.py:60<br>src/local_crawler/desktop/static/app.js:11|확인 — Host/loopback/Origin·64KiB JSON·한정 프록시·textContent·고정 inbox만 접근하는 흐름을 확인했다.|일반 임의 로컬 파일 읽기 권한을 웹 UI에 제공하지 않는다.|
|I10|실제 Firecrawl 사용 흐름 자체 지원|src/local_crawler/devdocs.py:487<br>src/local_crawler/devdocs.py:596<br>src/local_crawler/service.py:1667|확인 — 공식 범위 발견·map/query·cached final scope 재검증·nested sitemap 진단 전파를 확인했다.|전체 Firecrawl 동등성/외부모델 API 의존은 요청 범위가 아니다. Python 루트 발견의 asyncio 필터0 한계는 유지된다.|
|I11|개발 문서 정확 구간·출처·캐시|src/local_crawler/devdocs.py:688<br>src/local_crawler/devdocs.py:787<br>src/local_crawler/devdocs.py:604|확인 — 문자열 slice와 출처 metadata, 현재 finalURL 범위검사 및 canonical 응답 복사 fallback을 확인했다. 저장 원값은 바꾸지 않는다.|실제 A/B/C 각3/3·C0network 근거는 4f5 코드 측정이다. 이후 해당 기능 변경 없음이라는 범위에서 재사용하며 2c 새 실측이라고 쓰지 않는다.|
|I12|PDF 3000쪽/300쪽 창·동일 원본 병합|src/local_crawler/documents.py:15<br>src/local_crawler/service.py:75<br>src/local_crawler/archive.py:314|확인 — 기본 첫창·legacy 작은PDF 경로·writer lock 병합·원본 재사용을 확인했다.|336쪽 실제 원본의 오프라인 창 재생이며 모든 페이지 시각 QC나 과학적 타당성 검증은 아니다.|
|I13|보관함 범위/이어 읽기 의미|src/local_crawler/service.py:1600<br>src/local_crawler/service.py:75<br>src/local_crawler/service.py:105<br>src/local_crawler/service.py:1421|확인 — 표시 next_offset과 새 추출 next_pages를 구별하며 빈 선택창 자체를 body 평가한다. 보존 이력은 기본응답에서 개수/field로 제한한다.|read_archive는 새 원문을 추출하지 않는다. complete coverage만으로 빈 창을 read로 승격하지 않는다.|
|I14|EPUB2/3 spine·안전 검사|src/local_crawler/epub.py:125<br>src/local_crawler/epub.py:134<br>src/local_crawler/zip_safety.py:13|확인 — spine 순서·DRM/ZIP 보호와 정적 EPUB2/3 각1404/1404자·42 exact 검사를 대조했다.|합성 원 XHTML node groundtruth다. 실제 서적 전체/브라우저 렌더 QA는 아니다.|
|I15|HAL 명시 연결·분야 auto|src/local_crawler/scholarly.py:31<br>src/local_crawler/scholarly.py:740<br>src/local_crawler/scholarly.py:772|확인 — HAL provider·식별자·명시 source와 알 수 없는 분야 auto/안내를 확인했다.|HAL 본문은 needs_review 근거이며 확보 성공으로 올리지 않는다. 기본 순위 편입은 후속이다.|
|I16|3형식 인용·1홉 탐색|src/local_crawler/citations_export.py:156<br>src/local_crawler/citations_export.py:186<br>src/local_crawler/citation_graph.py:44|확인 — 7필드 원claim 충돌, DOI 일치 근거 없는 venue 생략, OpenAlex 방향별 상한/커서를 확인했다.|날짜·저자 선택값을 임의 교정하지 않으며 탐색은 비망라 1홉이다.|
|I17|21도구 전송·기존 경로 회귀|src/local_crawler/server.py:84<br>src/local_crawler/server.py:359<br>src/local_crawler/desktop/proxy.py:12|부분 완료 — CI STDIO/HTTP21·인증보호와 native Plugin list_news_outlets30 성공을 확인했다. raw connected MCP 호출의 transport는 그 호출만으로 확정하지 않는다.|Plugin metadata는17도구 cached 상태라 사용자 Refresh/21도구 노출 답변을 기다린다. 실제 native 대표 호출 성공과 새도구 발견 완료는 다르다.|
|I18|설치 패키지와 GUI 자원 포함|pyproject.toml:33<br>packaging/windows/LocalResearchCrawler.spec:9<br>packaging/windows/runtime_ssl.py:21<br>src/local_crawler/desktop/selftest.py:175|확인 — 현재 실제 EXE30/TLS·httpx·MCP lifespan·CA/pyd 무결성·privacy 합성3 hit0·346 source archive 결속과 cleanwheel CI를 확인했다.|후보13 relocation은 공간 부족으로 생략했고 이전 같은PC 이동시험을 13 새검사로 쓰지 않는다. 물리 두번째PC는 미실행이다.|
|I19|실제 UI 흐름과 종료|src/local_crawler/desktop/static/app.js:105<br>src/local_crawler/desktop/static/app.js:126<br>src/local_crawler/desktop/host.py:358|부분 완료 — 소스 UI 종료 안내·늦은응답 guard와 현재 native 정상 종료·반납·재실행을 구별했다.|현재 frozen13 사용자 아이콘 준비됨 관찰은 대기다. 옛 source GUI 종료 성공을 최신 frozen GUI 시험으로 바꾸지 않는다. 실제 Windows 로그아웃은 미실행이다.|
|I20|운영·비밀·원문·증거 보존|src/local_crawler/archive.py:153<br>src/local_crawler/originals.py:27<br>src/local_crawler/desktop/profile.py:464|확인 — 일관된 readonly 사후 snapshot의7599/7599 전체값SHA가 사전backup과 같음·검사source write없음을 확인했다. 최초diskfull/불확정backup/제한cleanup 실패도 보존했다.|DB 파일 physical SHA/WAL 불변·보편적 secret 부재를 주장하지 않는다. 운영전환 자체는 사용자 종료 뒤 승인된 별도 작업이며 영구 미변경 약속이 아니다.|
|I21|독립 재검토 후 PR 전달|docs/WEB_APP_EXPANSION_PLAN.md:34<br>docs/WINDOWS_MULTI_PC_PLAN.md:7|부분 완료 — 최신2c 두 code approve와 draft PR8 생성/미병합을 분리했다. 초기 fresh 두명은 결론 미공유, 후속은 동일검토자 delta다.|사용자 UI/Refresh·recorder 최종 갱신 후 root가 PR ready/인계해야 한다. U29 병합 질문을 병합 허가로 추정하지 않는다.|
|I22|대화·의도·작업 파일 기록|docs/SESSION_RECORD_20261206.md:1<br>docs/SESSION_INTENTS_20261206.json:1<br>docs/benchmarks/web-app-intent-review-20261206.md:1|확인 — 24개 안정 ID·정확 인용/재구성/unknown·원 실패·정정·고정 기록 packet과 local-only 공개 발화를 보존했다.|완전한 채팅 시스템/도구/추론 원문을 기록했다는 뜻이 아니다. raw 공개발화는 Git에 넣지 않는다.|
|I23|계속 기록하고 마지막 의도 대조|docs/SESSION_RECORD_20261206.md:1|부분 완료 — 같은 기록자가 지금 실제 source/계획/지정 receipt를 읽기 전용으로 대조했다. 제품 수정·검사 실행·운영 접근은 하지 않았다.|현재 결과는 사용자 답변2개 대기의 최종 초안이다. 답변 도착 후 delta를 반영하고 root 최종 인계까지 계속 기록한다.|
|I24|정확한 최신 SHA의 CI 확인|.github/workflows/ci.yml:42<br>.github/workflows/ci.yml:76|확인 — exact2c CI99 Windows3148pass43skip4warn193.70초/Ubuntu3121pass70skip4warn77.82초, Node11 및 후속 전단계 통과를 구별했다.|clone/platform skip은 검사 성공 건수에 합산하지 않으며 operating PC 원자료 검사와 구별한다.|

## 추가 Windows 범위와 보장 경계

각 PC 설치는 Python 포함 EXE와 보호 설정/프로그램 분리, 자기 신원 생성, AES-GCM 연결 export/import로 구현됐다. 같은PC 한글/공백 경로 이동과 실제COM 검사는 있으며 물리 두번째PC는 미시험이다. 후보13 새 relocation은 디스크 때문에 생략한 사실을 유지한다.

공유 SQL은 claim마다 generation을 늘리고 verify/release를 owner/proof/generation 일치의 modifying 문장으로 결정한다. ManagedExecution은 proof 영속화→claim→backend/tunnel, AdmissionGate는 요청마다 verify, cleanup은 gate차단→자기 tunnel/서버 정지·drain→release 순서다. 따라서 옛 release가 새 소유 세대를 지우는 초기 P1을 막는다. 근거는 queries.json:2–4, managed.py:38/114/141, ownership.py:134/155, host.py:253/358이다.

이 보장은 참여 관리앱·공유 조정 경계다. 남아 있는 옛 수동 실행기나 재사용한 원 runtime key를 전세계에서 영구 폐기한 보장은 아니다. 첫 전환은 사용자 정상 종료/포트·프로세스 부재를 별도 확인했고, 비참여 수동서버에는 강제 종료·자동 편입을 하지 않는다. 비만료 슬롯은 전원차단 때 자동 인수되지 않으며 영구 분실은 옛 원격 권한 무효화와 새 격리 coordinator/D1로 별도 이전한다. 실제 Windows 로그아웃 반납도 미시험이다.

## 실패·정정·자료 보존

실제 live01은 SSLContext Python wrapper가 읽는 906B 공개 TRUSTED CA sidecar 누락, live02는 Docket 동적 burner_redis 누락이었다. native DLL 실패라는 초기 진단은 철회됐고, 정책 bytes를 보존하는 패키징/TLS 생성 및 MCP lifespan selftest로 보완했다. 이어 Astra가 FASTMCP_ENV_FILE 외부 합성파일 read2회를 밝혀2c 입력/cached Settings 격리·복원으로 닫았다. 최초실패·반례·원보고서는 보존한다. 최신 성공으로 과거실패를 지우지 않는다.

첫 DB 이중copy 공간preflight 누락/diskfull, IOERR로 미확정인 첫 scratch, 두번째 preflight 중단 뒤 plain 단일backup 성공을 구별한다. 유효 backup/원본/전체값 SHA·링크 원bytes는 보존했고 이번 task의 중복 미완성 scratch만 제한 정리했다. 사본 물리SHA 차이를 전체값 SHA 일치로 덮지 않는다.

후보8–11 NTFS압축은 논리bytes 보존에 성공했지만 free686,227,456→384,606,208B로 줄어 공간확보 성공이 아니다. compiler 중복20파일은 retained EXE와 byte-exact 복원 검증·recipe/hash를 남긴 뒤 정리해859,807,744B가 됐다. 원재현이 참조하는 후보10 PYZ는 보존한다. 후보13 중복 정리 공개 receipt를 직접 재독했다. .pkg23,301,623B와PYZ23,270,646B는 retained verified EXE의 suffix/CArchive entry에서 byte-for-byte 복원 검증·SHA·recipe를 보존한 뒤 두 중복만 정리했다. before_free619,315,200→after665,886,720B이며 original_data_or_evidence_deleted=false다. 후보10 PYZ는 여전히 제외한다. ZIP/dist/source/log/원문/유효backup의 고유자료 삭제 주장은 없다. 현재 약750MB는 root 시점 관찰이며 대량수집 보호를 완화하지 않는다.

## 실제 차이와 마지막 확인

FINAL-DOC-01: 읽은 시점의 WINDOWS_INSTALL 첫문단은 실제 서비스 인증/독립검토 미완, WINDOWS_MULTI_PC_PLAN 첫상태는 사용자 수동 종료대기, CURRENT_STATE 끝은59d 후보11대기였다. 최신 receipt와 맞지 않는 문서 상태 표시다. root에 현황 갱신을 요청했다. 이후 네 문서의 최신 문구를 다시 읽어 FINAL-DOC-01을 closed로 바꿨다. 최신 2c/CI99/후보13/실제 운영과 사용자 pending을 구분하며 과거 이력은 보존한다. 제품 버그로 확대하지 않는다. recorder의 옛 pending도 과거 시점으로 명시하고 현재 객체/최상단은 최신화했다.

1. USER-UI pending: 최신 frozen13 바탕화면 아이콘에서 사용자가 준비됨을 실제 관찰했는가?
2. USER-REFRESH pending: 사용자 Plugins Refresh 후 새21도구 metadata가 표시되는가? 관리 API로 Refresh를 실행했다고 하지 않는다.
3. DELIVERY pending: 위 답변 delta·최신문서·recorder 최종 갱신을 반영해 PR8 draft를 ready로 인계했는가? PR은 아직 미병합이며 이 점검은 병합 명령이 아니다.

현재267개 공개발화(사용자30/assistant237, snapshot39)를 로컬 보존했다. 사용자 답변 전에는 위 빈칸을 성공으로 채우지 않는다. 기록자는 계속 활성 상태이며 답변 도착 뒤 같은 보고서와24항목을 갱신한다.

최종 초안 체크포인트: root 문서전용 bbe84fb(제품346개는2c와동일) 뒤 기록3개를 임시동결한다. 사본/해시는 tmp/web-app-expansion-20261206/windows-portable/final-intent-snapshot-2c02944-draft/revision-1/manifest.json. 사용자 UI/Refresh 답변은 여전히 빈칸이며 root commit 뒤 resume하면 계속 갱신한다.
