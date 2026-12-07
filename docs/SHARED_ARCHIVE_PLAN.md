# 다른 PC에서 보관 자료 이어 쓰기

상태: **제품 `75472be` 개발·지정 독립 코드 검토·고정 설치판 전달 준비 완료**. 기존 PR #8 뒤의 [PR #9](https://github.com/mogim0916/local-research-crawler/pull/9)다. 현재 실행 중인 앱·서버·프로필·운영 보관함을 유지하고 새 프로그램/아이콘은 다음 정상 실행용으로 설치했다. 최초 실제 자료 게시는 다음 실행에서 시작되며 이번 개발에서 운영3GB seed를 수행하지 않았다. 아래 구현 전 절은 계획 이력이다. 최신 검증은 [수정·검토 기록](benchmarks/auto-archive-20261207.md)과 [사용 안내](AUTOMATIC_ARCHIVE.md)를 따른다.

## 확정된 요청과 남은 선택

- 확정: 다른 PC에서도 같은 보관 자료를 사용한다. 연결 설정만 이전하는 기존 기능을 확장한다.
- 확정: 사용자가 **“자동으로 해줘”**라고 답했다. 자동/수동 선택 질문은 끝났다. 기존 owner-private 조정 서비스에 Sites가 제공하는 R2 파일 저장소를 붙이는 경로를 우선 검토한다. 소유자 한 명·그룹0·외부0을 native 도구로 재확인했고, 공개 범위를 바꾸거나 별도 클라우드 계정을 요구하지 않는다. 실제 binding 생성·호스팅 용량·운영 자료 업로드는 아직 확인하거나 실행한 것으로 처리하지 않는다.
- Claude Opus 5.5 / xhigh / Autocompact 1M가 계획·검토, Codex가 구현·실행을 맡는다. 계획 요청과 실제 호출 근거는 `tmp/shared-archive-20261207/claude-plan-01/`, `claude-plan-02/`에 보존한다. 첫 호출의 `error_max_turns`는 구독 한도가 아니며 같은 세션에서 추가 읽기 없이 재개한 두 번째 호출은 1turn·exit0·is_error=false로 계획을 완료했다.

## 두 방식에 공통인 자료 보존 계약

1. SQLite 전체를 일관된 backup API로 스냅샷한다. 실행 DB 파일·WAL을 PC 간 단순 복사하거나 클라우드 폴더에서 함께 열지 않는다. 작업 시간·디스크·취소를 제한하고 일반 수집의 공간 보호 기준을 유지한다.
2. `archive_pages`의 원시 열·payload·취득 시각, FTS 및 shadow table, 뉴스의 항목·확인 상태·체크 이력과 AUTOINCREMENT 상태를 보존한다. 서비스의 잘린 응답이나 `Archive.save`로 자료를 역구성하지 않는다.
3. DB 옆 `originals/`의 문서 bytes·첫 sidecar·모든 capture sidecar를 함께 보존한다. 최근 원본 10개 밖의 깊은 이력과 현재 미참조 원본도 임의로 버리지 않는다. 경로·형식·크기·내용 해시를 검사하며, 기존 결손과 새 이전 실패를 구별한다.
4. 원 PC의 `file:///…` URL·인용·수치·수식·추출·검토 근거를 자동 치환하지 않는다. 새 PC에서 보관 본문을 읽는 것과 새 경로의 파일을 재파싱하는 것은 별개다.
5. `.env`, 자료원/터널 키, 기기 신원·claim·DPAPI, 임의 inbox와 저장소 전체를 묶지 않는다. 과거 연구 raw/replay·manifest 증거는 별도 보존 자료다. 앱 보관함 이전을 전체 연구 작업 폴더 백업으로 설명하지 않는다.
6. 파일 검증과 스테이징 완료 뒤에만 새 묶음을 공개한다. 가져오기 실패·중단·공간 부족 때 기존 보관함·더 최신 자료를 보존한다. 기존 페이지별 `import_writer` commit을 묶음 전체의 원자성으로 간주하지 않는다.
7. 자동 방식에는 공유 잠금 외에 스냅샷의 최신 세대 확인과 공개 순서가 필요하다. 클라우드 폴더의 로컬 쓰기 완료를 다른 PC에서의 업로드 완료로 간주하지 않는다. 지연된 사본으로 자동 되돌리거나 서로 다른 보관함을 임의 합치지 않는다.

## 관련 진입점과 검증

자료 코어는 `archive.py`, `originals.py`, `news_monitor.py`; 앱 통합은 `desktop/host.py`, `local_actions.py`, `ui_app.py`와 화면 자원이다. 새 보관함 이전을 일반 원격 MCP의 임의 파일 접근으로 노출하지 않는다. 새 대용량 파일 흐름이 필요하면 현재 UI의 JSON 64KiB·Origin·세션 보호를 별도로 유지한다.

합성 자료로 WAL 중 동시 본문/뉴스 쓰기, 깊은 원본 교체 이력, 동일 bytes의 여러 취득 근거, 뉴스 재확인 중복, 한글·다른 드라이브 경로, PDF/EPUB 창 확장, 결손·손상·경로 주입, 대상 충돌·디스크 부족·중단/재시도를 검증한다. 운영 자료에 대한 대량 재처리나 실제 자료 업로드를 설치 검사로 수행하지 않는다.

이전 보존 계약의 읽기 전용 확인은 GPT-6.1 Sol / High가 맡았으며 제품 결함 판정이나 실제 두 번째 PC 시험으로 해석하지 않는다. 자동 통합의 구체 계약은 Claude 후속 계획으로 확정한다.

## 공통 코어 구현 순서와 부모 검토

1. 새 `archive_bundle.py`에 읽기 전용 일관 백업·자료 묶음 생성·검증을 추가한다. 기존 `Archive`·뉴스·운영 실행 흐름은 이 단계에서 바꾸지 않는다.
2. 자료 묶음은 암호로 보호한 스트리밍 AES-256-GCM으로 만든다. 고정 KDF와 인증된 짧은 헤더·16바이트 tag를 사용하며, tag 검증 성공 전에는 ZIP을 해석하거나 자료를 게시하지 않는다. 평문 스냅샷은 명시된 로컬 private scratch에만 두고 공유 출력 폴더에 만들지 않는다. 초기 전체 크기 한도는 32GiB다.
3. 가져오기는 존재하지 않는 새 보관함 디렉터리에만 준비한다. 기존 자료와 자동 병합하거나 실행 DB를 교체하지 않는다. 자동/수동 앱 통합은 이 검증 코어를 호출하되 실제 적용 시점을 별도로 다룬다.
4. 합성 왕복·동시 쓰기·변조·경로·중단·공간·기존 대상 보존 검사를 통과한 뒤 코드와 전송 경로 변경 범위에 맞춰 후속 검사를 실행한다. 현재 설치판을 갱신하는 단계와 소스/검사 완료를 구별한다.

Claude 제안 중 `VACUUM INTO` 대신 부모가 지정한 backup API를 사용한다. `fetched_at`만으로 더 최신 판본을 정하거나 뉴스 표를 생략하는 병합은 채택하지 않는다. 재추출에서도 원 취득 시각이 유지될 수 있으므로 서로 다른 보관함의 자동 병합은 별도 문제다. 계획의 과거 1GB 미만 여유 공간 수치는 현재 고정값이 아니며 실제 작업 시 재측정한다. 평문 연구 자료에 비밀값이 없다고 가정하지 않는다.

공식 근거: [SQLite Online Backup API](https://www.sqlite.org/c3ref/backup_finish.html), [cryptography 50.0.2 GCM](https://cryptography.io/en/50.0.2/hazmat/primitives/symmetric-encryption/#cryptography.hazmat.primitives.ciphers.modes.GCM). 문서의 API 계약과 실제 합성 검사 결과는 구별해 기록한다.

## 현재 구현과 실제 검사

`export_bundle`은 전체 DB의 일관된 읽기 전용 스냅샷과 인식한 원본·취득 파일 전체를 암호화한다. `stage_bundle`은 인증·크기·경로·내용 해시·DB/FTS 구조와 내부 색인을 검사한 뒤 새 보관함 디렉터리에만 게시한다. 기존 출력·기존 보관함은 덮어쓰지 않는다. 자료 결손·잘못된 참조는 별도로 보고하며 조용히 교정하지 않는다.

부모 검사: 새 코어 **53 pass·1 skip(24.22초)**, 기존 Archive/Originals/뉴스/장문 관련 **125 pass·경고4(14.09초)**, 새 두 파일 Ruff 통과. skip은 Windows symlink 생성 권한이다. 로그/XML은 `tmp/shared-archive-20261207/root-review/`의 `bundle-final.*`, `existing-regression-short.*`에 보존한다.

초안의 FTS 무색인 중첩 탐색을 합성으로 재현해 FTS 한 번 탐색과 페이지 PK 조회로 수정했다. 일반 JSON 문자열 재직렬화 대신 형식·길이가 구분된 chunk 해시로 원시 값 검사를 수행한다. 같은 볼륨에 함께 존재할 사본의 공간을 합산하고, 암호·ZIP 실제 중앙 항목 수·허용 SQL 구조를 제한한다. SQL 정규화는 리터럴 안 공백을 보존한다.

긴 테스트 경로에서 새 stage 3건과 변경 없는 기존 원본 저장 경로 33건이 실패한 기록도 보존한다(`long-path-initial-failure.json`). 기존 네 묶음은 짧은 별도 경로에서 125건 통과했다. 새 코어는 fixture 이름을 줄이는 데서 멈추지 않고 검증 후 내부 Windows 파일 I/O·SQLite 연결에 extended drive 경로를 써서 DB 자체·capture 경로가 260자를 넘어도 왕복하도록 수정·확인했다. 공개 경로와 보관된 원 파일 URI는 바꾸지 않았으며, `query_only=OFF`에서도 내부 `mode=ro`의 쓰기 거부를 확인했다. 기존 `OriginalStore`와 OS 설정은 수정하지 않았다.

아직 앱 버튼·공유 저장소·자동 시작/종료 동기화와 연결하지 않았다. 새 코어의 지정 독립 최종 검토·새 배포물·실제 대용량/두 번째 PC는 후속 통합 범위에서 다룬다. POSIX 배타 디렉터리 게시도 이 Windows 실행에서 확인하지 않았다. 드라이브 유형만으로 클라우드 동기화 폴더 여부를 증명할 수 없으므로 caller가 명시적 로컬 scratch를 정해야 한다.

## 자동 통합의 검토 방향

기존 비공개 Site는 `appgprj_6b14fe731b7c8191a320fd1e0b08948d`다. 현재 게시 소스 `92fc3e7`의 별도 checkout을 열었으며 `d1: DB`, `r2: null` 상태를 확인했다. 아직 게시본을 바꾸지 않았다. Sites 스킬의 저장소 계약은 논리 `BUCKET` 바인딩의 자동 provision을 지원한다. [R2 Workers API](https://developers.cloudflare.com/r2/api/workers/workers-api-reference/)는 성공한 put 뒤의 강한 일관성을 명시한다. 동기화 폴더의 로컬 파일 생성만으로 원격 내구성을 추정하는 방식 대신, 크기를 제한한 암호화 part의 직접 저장 확인과 D1의 최종 head를 검토한다. 플랫폼 계정 할당량과 실제 대용량 처리 성능은 별도 확인 대상이다.

- 현재 실행 슬롯·인증값·기존 API는 새 자동 자료 계약을 활성화하기 전까지 유지한다. 새 앱의 정상 다음 실행에서만 활성화하며 실행 중인 구버전을 강제로 종료하지 않는다. 활성화 이후에는 구버전이 자료 저장 절차를 우회해 PC를 전환하지 못하도록 호환성 규칙을 둔다.
- 자료 암호화 키는 인증 키와 분리해 DPAPI로 보호하고 새 PC의 암호화된 연결 설정으로 이전한다. 인증 복구가 자료 키를 새로 만들거나 바꾸지 않게 한다. 서버는 자료 키 원문을 보유하지 않는다.
- 자료 head는 소유자·증명·실행 세대와 예상 head revision을 같은 D1 변경 문장에서 확인한 뒤에만 갱신한다. 늦은 업로드·이전 세대·응답 유실이 head를 되돌리거나 권한을 잘못 반납하지 못하게 한다.
- 새 자료는 로컬 새 버전 폴더로 검증한 뒤 활성 위치를 원자적으로 기록한다. 기존 DB와 원본은 보존한다. 로컬 미게시 변경이 남아 있으면 원격의 옛 사본을 그 위에 가져오지 않는다.
- 준비 중에는 진행 화면을 열고, 최신 자료 확인 뒤 백엔드·터널을 시작한다. 정상 앱 종료는 작업·서버·터널 정지 후 자료 저장과 head 확인을 마친 뒤 권한을 반납한다. OS 강제 종료 예산 안에 대용량 저장을 보장하지 않고 미완 상태·원본·복구 증명을 남긴다.

이는 구현 전 검토 방향이며 확정된 동작·검증 결과가 아니다. Claude 계획 요청은 `tmp/shared-archive-20261207/claude-plan-03/`에 있다. 서비스 소스·설치 파일 준비와 실제 게시·현재 PC 적용을 구별한다.

## 자동 공유 구현과 통합 검사

Claude 계획03은 실제 Opus5.5/xhigh/1M·12턴으로 완료했고, 계획04는 부모의 7개 정정을 수용하며 6개 필수 보완을 남겼다. 공통 API와 수명주기 계약은 [AUTO_ARCHIVE_CONTRACT](AUTO_ARCHIVE_CONTRACT.md)에 고정했다. 구현은 DPAPI 단일 프로필, 압축 DB snapshot·재사용 원본 pack, 8MiB 전송, fenced v2 서버, private journal·새 판본 복원, UI 우선 준비·정지 후 게시·반납을 연결한다. Windows의 새 버전 폴더에서 긴 원본 경로를 쓰기 때문에 `OriginalStore` 내부 파일 I/O도 좁게 보완했다. 기존 foundation 단계의 “OriginalStore 미수정”은 그 단계 결과다.

부모 Windows 전체 검사 첫 실행은 **3,516 pass·6 skip·경고7, 278.93초**였다. Ruff, Node25, STDIO/인증 HTTP21도구, 격리 desktop 스모크도 통과했다. 근거는 `tmp/shared-archive-20261207/{full-first.*,node-first.log,transports-first.log,desktop-first.log}`다. 이 전체 검사 뒤 추가한 pending hash 취소 처리와 화면 문구는 별도 관련 검사에 결속한다.

실제 built Worker의 로컬 HTTP·D1·R2로 A→B→A를 검증했다. HTTP85회, PUT7개/9,456,974B(8MiB part 포함), GET part9개/18,898,353B. DB5표의 원시 값 SHA와 원본9→12파일 bytes가 같았고 이전 A도 보존했다. commit200 응답4회 유실 뒤 claim bytes 유지·pending·반납 요청0을 확인하고 재준비·무변경 반납에 성공했다. 최종 head rev3/객체6/part7/active0, 시험 프로세스와 포트는 종료했다. `local-wire/run-20261207-145726/receipt.json`이 최종 근거이며 앞선 검사 측 긴 경로 집계 실패와 GETlength 집계 한계는 보존했다.

기존 Site source와 새 R2 선언의 build는 통과했지만 운영 게시·자료 게시·설치 전환은 아직 하지 않았다. 별도 owner-private 합성 검증 Site `appgprj_6b164acdc7408191a8d618ec16f117f3`를 준비한다. 기존 운영 슬롯을 시험 기기로 덮어쓰지 않는다. fresh Astra/Max·fresh Claude/Opus5.5/xhigh의 독립 코드·기록 검토, 실제 비공개 호스팅 검증과 새 고정 설치판은 아직 남아 있다.
