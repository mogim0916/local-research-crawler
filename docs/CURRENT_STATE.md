# 현재 상태와 다음 세션의 진입점

갱신: **2026-12-02 KST**. 이 문서는 짧은 현재 상태이며 상세 과거 증거를 대체하지 않는다.

## 목적과 현재 작업

탐구 주제를 받은 모델이 학술 색인·대학·언론·정부 자료를 선택해 검색하고, 실제 읽은 원문을 로컬에 보관하도록 돕는 프로그램이다. 최초 확장 전달은 마쳤으며 유지보수와 기능 개선은 계속한다.

인계 문서와 **이전 대화 없는 독립 유지보수 실험**을 완료했다. 같은 커밋·Python·의존성을 갖춘 별도 clone·가상환경에서 GPT-6.2 Sol High와 GPT-6.2 Astra High에게 보관함 통계 기능 추가를 한 번씩 맡겼다. 두 후보 모두 공통 기능 검사 6개를 통과했다. 기존 실제 연결 진단은 Sol 통과, Astra는 도구 수 15개 고정값이 남아 실패했다. [요청·패치·검증 결과](maintenance-drills/2026-12-02/REPORT.md)를 보존하고 인계 문서의 진단 진입점과 검증 범위 구분을 보강했다.

**통계 기능은 실험 복제본에만 있으며 운영 코드에 병합·배포하지 않았다.** 다음 세션이 채택하려면 요청 범위를 먼저 확인하고 후보 패치를 검토한다. Astra 후보는 `scripts/smoke_transports.py`의 고정 도구 수부터 수정해야 한다. 원문·검토 기록 보존은 사용자 확정 요구다.

## 코드와 검증 기준

- 저장소: [mogim0916/local-research-crawler](https://github.com/mogim0916/local-research-crawler), **private**, 기본 브랜치 `main`.
- 기존 운영 코드 기준: `1b0668a26a8d24d7764607c21e1a007b354fcaf3`. 아래 과거 CI·설치 검사는 이번 실험 통계 기능을 포함하지 않는다. 이후 문서 변경 커밋은 Git 이력으로 확인한다. 버전은 `pyproject.toml` 기준 **0.3.0**이다. 옛 보고서의 “v0.4 확장”은 개발 목표 명칭이다.
- [CI 실행](https://github.com/mogim0916/local-research-crawler/actions/runs/46785728425): Ubuntu·Windows / Python 3.12에서 각각 **1,344 passed, 42 skipped, 4 warnings**, Ruff·wheel 빌드·필수 JSON 검사 통과.
- 42 skip은 Git에 포함하지 않은 실제 원문 회귀다. CI를 모든 코퍼스·모든 사이트 품질 검증으로 확대하지 않는다. 이 CI는 Python 3.11·3.13의 별도 실행 증거가 아니다.
- 로컬 새 가상환경·깨끗한 clone에서 관련 검사 63개 통과. wheel을 실제 설치해 자료원 142개·검토 판정 289개를 읽었다. 원문 코퍼스 없이 실행·개발 가능함을 확인했다.
- 초기 CI에서 발견한 기존 `data/` 폴더 의존과 개인 증거 파일 의존을 테스트 두 곳에서 제거했다. 검증용 임시 폴더와 해시가 있는 합성 증거를 사용하며 제품 규칙을 완화하지 않았다.

## 전달된 기능과 현재 관측

| 항목 | 확인한 범위 |
| --- | --- |
| 인터페이스 | CLI, MCP STDIO, Bearer 인증 HTTP MCP/REST; 도구 15개 |
| 학술 검색 | arXiv, PubMed, Europe PMC, Crossref, OpenAlex; 식별자 확인과 선택한 원문 읽기 별도 |
| 다른 자료 | 대학·정부·언론 일반 검색, 뉴스/RSS, SEC 회사별 공시, World Bank·Federal Register |
| 본문 | HTML·텍스트·PDF·DOCX·JATS, 자료 링크 발견, SQLite FTS5 검색·구간 읽기 |
| 카탈로그/판정 | 후보 142개 / 해시 범위 검토 판정 289개; 모든 출처 성공·전체 의미 품질 인증 아님 |
| 평가 모집단 | 대표 본문 7,254개. 원문과 비교한 결함을 파서·저장소 수정과 회귀에 사용함 |
| 현재 개발 PC 보관함 | 2026-12-02 읽기 전용 조회에서 `archive_pages`·`archive_fts` 각각 7,555행 |
| 클라우드 | 2026-12-01 ChatGPT Chat·웹 Work·별도 Codex Cloud에서 실제 호출 확인. 12-02 원격 플러그인 검색·본문 1,716자 읽기 재확인 |
| SEC | 운영 연락처 설정 후 실제 HTTP MCP 공시 메타데이터 조회 성공. `partial`은 제한된 이력 조회 범위; 공시 본문 수집 증거 아님 |

클라우드는 개발 PC의 HTTP 서버와 비공개 터널이 실행 중이어야 한다. **자동 시작은 미설정**이다. HTTP 기본 주소는 `127.0.0.1:8765/mcp/`이고 터널 health 포트·PID는 실행마다 달라지므로 이전 값을 고정해 사용하지 않는다. Windows 실행기는 PowerShell 7을 사용한다.

## 보존과 배포의 경계

Git에는 코드·테스트·설치/인계 안내와 작은 평가 정책이 있다. `data/`, 대량 `docs/research/`, `tmp/`, `.tools/`, `.env`는 GitHub 백업 대상이 아니다. 원래 개발 PC에는 해당 자료를 **삭제·이동 없이 보존**한다. 복제본에 없다는 이유로 원본이 삭제됐다고 판단하지 않는다.

특히 최종 replay manifest가 이전 stage의 page/text를 참조하고, 패키지 검토 판정은 일부 `tmp/` 원문 그림을 참조한다. 재현용 원문·검토·수정 기록·참조된 파일은 보호 대상이다. 프로그램 실행에 불필요하다는 사실만으로 삭제하지 않는다.

2026-12-02 기존 Git 검증용 clone·가상환경과 재생성 가능 캐시 **9경로, 265,209,008바이트**를 정리했다. 절대 경로·Git 이력·고유 변경 부재·실행 프로세스를 재확인했다. 수집 원문·검토·수정 기록·운영 환경·새 인계 실험은 삭제하지 않았다. 실행 내역은 `.tools/cleanup/cleanup-receipt-20261202T015218Z.json`에 있다. 설치 검증 기록과 원본 문서도 보존되어 있다.

## 원래 개발 PC에만 있는 상세 근거 색인

아래는 **Git에 없는 로컬 경로 문자열**이다. 필요한 작업에 해당하는 작은 보고서부터 읽는다. 다른 PC에서 파일이 없다면 “근거 미보유”로 기록하고 인증된 사실을 새로 지어내지 않는다.

| 목적 | 저장소 루트 기준 경로 |
| --- | --- |
| 마지막 요구사항별 전달 감사 | `docs/research/expansion/audits/goal-final-completion-audit-20261201.json` |
| 어떤 오류를 왜 고쳤는지 | `docs/research/expansion/optimization/repair-batch-status.md` |
| 최종 파서 배포·검증 | `docs/research/expansion/optimization/production-final-source-quality-20261201T024821Z.json` |
| 모집단 분포와 미확인 값 | `docs/research/expansion/audits/final1302-observed-coverage.json` 및 `.txt` |
| 독립 기술 검사 | `docs/research/expansion/audits/final1302-final-independent-technical.json` |
| 원문 대조 품질 한계 | `docs/research/expansion/reviews/next1256-20261201/final1182-022654Z/final1302-delivery-quality-gate-v1.json` |
| 메인 보관함 반입 | `docs/research/expansion/verification/final1302-main-import-38a0133f/receipt.json` |
| 마지막 replay·manifest | `data/research-expansion/replays/canonical-final1302-retry-20261201T025626Z/` |
| 자료원별 접근·수집 계획 | `docs/research/expansion/source-plan.json` |
| 클라우드 실제 호출 | `docs/research/expansion/verification/cloud-connection-completion-20261201.json` |
| 12-02 연결 재점검 | `.tools/tunnel/post-reboot-request-verification-20261202.json` |
| 저장소 이전·설치 검증 | `.tools/github/repository-delivery-20261202.json` |
| 저장소 정리 전 README·개발 문서 | `.tools/repository-originals-20261202/` |

최종 replay manifest SHA256: `38a0133f291d2f568febd5671109dbae1698536da08415d3769810421ffa9f47`. 보존된 과거 입력을 수정하지 말고 재처리가 필요하면 새 revision·출력 폴더를 만든다. 향후 기록이 갱신되면 날짜·해시로 후속 결과를 구분한다.

## 알고 있는 한계와 후속 후보

- 스캔 OCR·JS 렌더링·영상 자동 전사·의미 검색은 미지원. PDF 수식·그림·복잡한 표의 시각/의미 정확성을 보장하지 않는다.
- 자료원의 접근 제한·제공자 실패는 남아 있다. 후보 등록·URL 발견·OA 표시는 읽기 성공과 다르다.
- 7,254개 전체를 수동 검토하지 않았다. 출처·분과 균형 상한 인증도 하지 않았다. 이전 집계의 언어는 7,254개 모두 미기록, 발행자 4,104개·발행연도 4,536개가 미확인이다.
- 터널의 `server/discover` HTTP 400 관찰은 남아 있지만 검증한 도구 호출은 성공했다. 응답 본문이 없어 정확한 원인은 미확정이다.
- 자동 시작, 별도 서버 배포, 추가 형식 지원은 **후속 후보**다. 이 문서를 읽는 것만으로 수집·배포·계정 설정 변경을 시작하지 않는다.

## 새 세션에 전달할 짧은 요청

> 이 저장소의 `AGENTS.md`, `docs/CURRENT_STATE.md`, `docs/MAINTENANCE.md`부터 읽고 작업해줘. 이번 요청은 **[수정할 동작]**이야. 기존 수집 원문과 검토·수정 기록을 보존하고, 관련 검증을 한 뒤 현재 상태 문서도 갱신해줘.

저장소를 열지 않은 별도 ChatGPT 대화에는 위 파일을 명시적으로 제공해야 한다. 로컬 세션의 지침·파일·비밀 설정이 자동 전달된다고 가정하지 않는다.
