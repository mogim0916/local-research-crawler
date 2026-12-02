# 유지보수와 세션 인계

다른 세션이 이전 대화를 몰라도 현재 코드·실행 상태·근거를 연결해 수정하기 위한 안내다.
사용자의 2026-12-02 지시에 따라 **수집 원문·검토·수정 기록을 확실히 보존한다.**
변하는 수량·버전·진행 상태는 [CURRENT_STATE](CURRENT_STATE.md)에 기록하고 이 문서에는 반복하지 않는다.

## 시작할 때 읽을 순서

1. 저장소 루트의 [AGENTS.md](../AGENTS.md): 사용자 지시와 작업 범위를 확인한다.
2. [CURRENT_STATE](CURRENT_STATE.md): 최신 인계 시점, 브랜치·커밋, 실행 상태, 남은 작업과 증거를 읽는다.
3. 이 문서에서 해당 오류의 진입점과 자료 보존 조건을 찾는다.
4. 설치·코드 구조·검사는 [DEVELOPMENT](DEVELOPMENT.md), 연결·재시작은 [CLOUD_CONNECTION](CLOUD_CONNECTION.md)을 읽는다.
5. 변경·PR 절차는 [CONTRIBUTING](../CONTRIBUTING.md), 검토자 역할은 [평가자 명세](../configs/evaluation-agents.json)를 따른다.

최신 사용자 요청이 우선이다. 과거 보고서의 계획·잠정 수량·성공을 현재 상태로 복사하지 않는다.
[비공개 GitHub 저장소](https://github.com/mogim0916/local-research-crawler)는 프로그램 코드와 작은 fixture 중심이다.
`data/`·상세 연구 증거·`.tools/`·인증값은 clone에 없다. Git push를 원문·보관함 백업으로 취급하지 않는다.
없는 증거는 `unavailable`로 기록한다. 원문이 없다는 이유로 기존 보류를 해제하거나 실패를 성공으로 바꾸지 않는다.

## 증상별 진입점

아래 모듈명은 `src/local_crawler/`, 검사 파일은 `tests/`, `windows/` 경로는 저장소 루트 기준이다. 표는 실행 목록이 아니라 선택 기준이다.

| 증상 | 먼저 볼 모듈 | 관련 검사·관찰 |
| --- | --- | --- |
| 학술 검색 누락·식별자 혼동 | `scholarly.py`, `providers/`, `pmc_fulltext.py`, `service.py` | `test_scholarly.py`, `test_scholarly_service.py`, `test_pmc_fulltext.py`; 공급자별 오류·빈 결과 구분 |
| 같은 요청·새로고침·캐시 | `metadata_cache.py`, `service.py` | `test_scholarly_cache.py`; 메타데이터 refresh와 본문 TTL 구분 |
| SEC·공공문서·기사 검색 | `filings.py`, `public_documents.py`, `news.py`, `discovery.py` | `test_filings.py`, `test_public_documents.py`, `test_news.py`; 조회 범위·메타데이터/본문 구분 |
| 타임아웃·취소·접근 제한 | `network.py` | `test_network.py`, `test_owned_network_transport.py`; robots·리디렉션·크기·연결 정리 |
| HTML 본문·제목·날짜·자료원 | `extraction.py`, `source_*.py`, `sources.py`, `sources.json` | `test_extraction.py`, 해당 `test_source_*.py`, `test_sources.py` |
| JATS 목록·표·인용·그림 참조 | `jats.py` | `test_jats.py`, `test_jats_source_structure.py`, `test_jats_citation_appendix.py`, `test_jats_asset_reference.py` |
| PDF·DOCX 누락·글리프 | `documents.py` | `test_documents.py`, `test_pdf_*.py`, `test_docx_source_quality.py`; 수식·시각 품질은 원본 대조 필요 |
| 저장·FTS·import·새 자료 보호 | `archive.py` | `test_archive.py`, `test_persistent_*import*.py`; 본문·시각·대상 밖 행·FTS 보존 |
| 긴 응답·필드 구간·경고 누락 | `response_projection.py`, `service.py` | `test_response_projection.py`, `test_archive_response_transports.py`; offset·경고·전체 객체 보존 |
| 검토 보류가 적용되지 않음 | `review_registry.py`, `reviewed_extractions.json`, `corpus_review_overlay.py` | `test_corpus_review_overlay.py`; 정확한 URL·Markdown SHA256 연결 확인 |
| MCP 도구 명세·HTTP·터널 | `server.py`, `config.py`, `windows/run-*.ps1` | `test_transports.py`, `scripts/smoke_transports.py`; HTTP 확인과 실제 원격 호출은 [연결 안내](CLOUD_CONNECTION.md) 참조 |

일반 문의·문서 수정 때문에 전체 코퍼스 검사나 외부 요청을 다시 실행하지 않는다.
변경에 맞는 최소 회귀를 먼저 선택한다. 통과 뒤 추가 검사는 새 실패나 미해결 위험이 있을 때만 넓힌다.
CI의 코드 revision·운영체제·Python 버전·pass/skip을 남긴다. 자료 없는 clone의 skip은 원문 검증 통과가 아니다.

## 변경을 증거로 연결하기

공통 흐름은 **관측 → 고정 입력 → 재현 → 수정 → 필요한 검사 → 실제 결과 대조 → 인계 기록**이다.
증거에는 시각·원문 URL/capture ID·입력 해시·파서/코드 revision·출력 해시·판정 범위·미확인 부분을 남긴다.
비밀값은 `.env` 등 로컬 설정에만 두고 로그·보고서·fixture·PR에 복사하지 않는다.

### 자료원 추가

- 기존 adapter와 후보 목록을 먼저 확인하고 공식 API·접근 조건·본문 경로를 구분한다.
- 공개 API 계약과 작은 응답 fixture로 구현을 검증한 뒤 필요한 실제 요청의 범위·횟수·실패를 기록한다.
- 카탈로그 등록, 검색 메타데이터 확보, 본문 저장, 원본 대조를 각각 기록한다. 후보 수를 작동 자료원 수로 쓰지 않는다.
- 패키지 `sources.json`과 관련 목록의 변경 근거를 남긴다. 수집기 기본 큐를 무심코 확대하지 않는다.

### 파서·품질 수정

- 보존 원문과 해당 저장 결과에서 차이를 확인하고 최소 fixture의 출처·변형 범위를 [NOTICE](../tests/fixtures/NOTICE.md)에 남긴다.
- 저장 문장을 수작업으로 덮어쓰기보다 구조에 적용되는 파서 규칙을 수정한다.
- 회귀 통과 후 같은 원문을 별도 출력 위치에서 재처리하고 누락·순서·메타데이터·경고를 비교한다.
- `reviewed_extractions.json`의 판정은 정확한 URL·추출문 해시에 한정된다. 달라진 출력으로 자동 승계하지 않는다.
- 재처리는 필요 범위만 명시한다. 본문 구조·품질 보류·의미/수식/그림 검토 여부를 분리한다.

### 보관함·import 수정

- 메인 DB를 실험 대상으로 쓰지 않는다. 일관된 SQLite 백업과 별도 임시 DB·출력 경로를 준비한다.
- **실행 중인 `archive.db`를 단순 파일 복사하거나 동기화하지 않는다.** SQLite backup API 등 일관된 snapshot을 사용한다.
- 실제 반영 전 대상 집합·백업·더 최신인 자료 보호·대상 밖 행 보존을 확인한다.
- 반영 후 payload·취득 시각·FTS와 논리적 수락 수를 대조한다. 수락 수를 신규 문서나 물리 쓰기 수로 부풀리지 않는다.
- 실패하면 상태·예외·열린 핸들을 먼저 기록한다. 확인 없이 전체 import·복원·재시도를 반복하지 않는다.

### 서버·터널 수정

- 도구 추가·삭제 시 `TOOL_NAMES`, CLI/REST 연결, 입력 명세, 사용 안내와 도구 개수를 가정한 검사를 함께 찾는다. `scripts/smoke_transports.py`는 별도 합성 보관함으로 실제 STDIO·루프백 HTTP를 검사한다. pytest만 통과했다고 이 진단이 자동 통과한 것은 아니다.
- 코드 파일 수정은 실행 중인 HTTP·STDIO 서버의 자동 hot reload를 뜻하지 않는다. 프로세스별 시작 revision을 확인한다.
- 재시작이 필요하면 이 작업의 포트·소유 프로세스를 확인하고 해당 프로세스만 다룬다. 서버·터널을 중복 실행하지 않는다.
- PowerShell 7(`pwsh`)을 쓰고 HTTP 인증·도구 명세·기존 본문을 확인한 뒤 필요한 원격 클라이언트에서 실제 호출한다.
- `/readyz`만으로 원격 성공을 선언하지 않는다. ChatGPT Chat/Work와 Codex Cloud 환경·호출 증거를 구분한다.
- PC·HTTP·터널 실행 유지가 필요하며 자동 시작은 별도 설정이다. 연결 오류 때문에 인증·Origin·주소 제한을 해제하지 않는다.

## 로컬 증거와 대량 도구 보존

- `data/research-expansion/raw/`, 추출 page/text, manifest·run 입력·검토·수정·반영 영수증을 함께 보존한다.
- 최종 `canonical-final1302-retry-20261201T025626Z/manifest.jsonl`도 이전 replay 파일을 참조한다. 최신 폴더만 남기고 옛 replay 폴더를 통째로 지우면 안 된다.
- 새 수정은 새 revision·출력·보고서로 남기고 과거 원문·판정·해시를 덮어쓰지 않는다. 현재 코드와 당시 증거를 구분한다.
- 원래 상세 문서의 보존본은 개발 PC의 `.tools/repository-originals-20261202/`에 있다. portable 문서로 교체됐다고 삭제하지 않는다.
- 정리 계획은 실행 결과가 아니다. 삭제 대상의 실제 절대 경로·의존 참조·재생성 가능성을 확인하고 실행한 항목·회수량만 기록한다.
- `collect_*`, `replay_*`, `reparse_*`, `prepare_*`, `aggregate_*` 등 `scripts/`를 기본 설치·진단 명령처럼 실행하지 않는다.
- 대량 실행 전 `--help`와 코드, 고정 입력, 별도 출력, 네트워크·디스크 예산, 중단·재개 조건을 확인한다. 과거 명령을 그대로 재사용하지 않는다.

## 세션 종료 시 CURRENT_STATE 갱신

아래 항목을 현재 증거로 갱신하고 직전 기록·근거 링크를 보존한다. 재조회하지 않은 상태는 관측 시각과 함께 미확인으로 둔다.

```text
갱신 시각 / 작업자 / 이번 사용자 요청:
코드: 브랜치·커밋·PR / 배포 파일·실행 프로세스의 revision 차이:
변경: 문제·재현 조건 → 바뀐 동작 / 수정한 파일:
검증: 실제 실행한 명령·범위·pass/skip / 실행하지 않은 검사와 이유:
증거: 원문·manifest·검토·수정·반영 보고서의 경로와 SHA256:
운영: HTTP·터널·로컬/원격 클라이언트의 마지막 관측 시각·결과 / 재시작 여부:
자료 보존: 백업·신규 산출물 / 정리 계획과 실제 삭제(없으면 0)를 분리:
남은 일: 다음 최소 행동·확인 조건 / 알려진 제한·미확인 / 필요한 사용자 입력:
이전 상태·보고서 참조:
```

이 기록만으로 후속 작업을 시작할 수 있어야 한다. 확인한 성공과 아직 남은 일을 구체적으로 적고 재수집·재시험으로 대화 맥락을 복원하려 하지 않는다.

## 인계 자체를 검증하기

[2026-12-02 실험](maintenance-drills/2026-12-02/REPORT.md)에는 이전 대화 없이 수행한 두 모델의 동일 요청·원 제출 패치·독립 검사와 발견한 누락을 보존했다.
같은 커밋에서 별도 clone·가상환경을 만들고, 요청과 수용 기준을 먼저 고정한 뒤 이전 대화 없이 맡긴다. 운영 `.env`·DB를 복제하지 않으며 작업 중 한쪽에만 힌트를 주지 않는다.
작성자 시험 외에 독립 수용 검사와 변경에 해당하는 기존 진단을 대조한다. 발견된 실패도 보존하고 필요한 안내를 본 문서에 반영한다. 실험 성공만으로 운영에 병합하거나 모델 전체의 성능 순위를 정하지 않는다.
인계에는 **과거 운영 검증 / 이번 후보 검증 / 실제 배포 여부**를 구분한다. 과거 CI는 새 변경을 검증하지 않았다고 명시하고, 실패한 검사와 아직 미검증인 경로를 다음 행동과 함께 남긴다.
