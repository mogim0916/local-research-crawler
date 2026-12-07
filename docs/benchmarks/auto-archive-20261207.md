# 자동 보관함 공유 구현·검토 기록

후속 범위 D01. 기반 제품 PR #8과 구별하며 [PR #9](https://github.com/mogim0916/local-research-crawler/pull/9)에서 진행한다. 사용자의 선택은 자동 방식이며, 기존 운영 서버를 중단하거나 개발 중 실제 보관 자료를 게시하지 않는다.

## 첫 고정판과 검증

첫 통합 고정판은 `eb490223167774d1950b331f3f1140938a008492`이다. 코드·검사·운영 문서 380개 SHA와 기록 담당 3파일 revision-2를 고정한 뒤, 맥락 없는 Astra/Max와 맥락 없는 Claude Opus5.5/xhigh/Autocompact1M가 독립 검토했다. 두 첫 판정이 끝난 뒤에만 수정했다. 양쪽 모두 request_changes이며 승인으로 처리하지 않는다. Claude는 실제 Opus5.5·74turn·exit0·is_error=false였고, 정적 Read/Glob/Grep만 사용했다. Astra는 오프라인 관련 검사74개와 최소 재현2개, 380/380 및 기록3/3 SHA 일치를 확인했다.

고정판의 [CI108](https://github.com/mogim0916/local-research-crawler/actions/runs/47762378607)은 Windows3.12 **3,489 pass·43 skip**, Ubuntu3.12 **3,420 pass·112 skip**(각 경고6), Ruff·Node25·21도구 전송·desktop·wheel·새 venv를 모두 통과했다. 로컬 첫 전체는3,516/6skip/경고7였으며 hash 취소/seed guard/selftest 추가 이전 검사로 구별한다. CI 통과가 아래 경계 결함의 부재를 증명하지는 않았다.

별도 owner-private 합성 Site의 실제 HTTPS90회로 A→B→A를 확인했다. DB5표 원시 값 SHA·원본9→12파일 bytes 일치, 8MiB part, 실제 commit200 응답4회 유실 뒤 pending/반납0·재개·최종rev3/active:false/claim0. 첫 하니스가 configured DB 부모를 미리 만든 점은 아래 새 PC 경계를 가렸다. 실제 두 번째 물리 PC나 운영 대용량 seed의 검증으로 쓰지 않는다.

후보14는 실제 EXE35검사(새 보관함 왕복5개 포함), 별도 한글·공백 경로35검사, privacy2,279파일/합성3종/hit0, source380/정확한 Git archive 결속을 통과했다. 알려진 설치·동기화 결함 때문에 최종 전달 후보로 승인하지 않았다.

## 첫 검토 지적과 수정 범위

| 항목 | 확인한 문제 | 수정·회귀 |
| --- | --- | --- |
| ASTRA-D01-01 / SA-01, P1 | 새 workspace에 data 부모가 없으면 첫 복제 거절 | 기존 상위 경로만 안전 검증하고 빈 configured 경로를 만들지 않는다. 실제 존재하는 원본 캐시만 복원에 전달한다. |
| SA-02, P2 | 같은 문서의 첫 취득 sidecar가 다르면 로컬 판본 선택 실패 | 로컬 전체 판본을 별도로 게시하고 원격 판본·객체는 보존한다. 빌드 실패는 선택을 다시 표시하고, 게시 불확실은 pending을 보존하며 준비 작업을 종료한다. |
| SA-03, P2 | 원본 게시 중 남은 임시 파일·두 링크가 후속 저장 차단 | Windows 배타 rename으로 새 두 링크 창을 없앴다. 기존 정확한 두 별칭은 inode·전체 링크 수·읽기 전후 신원을 확인해 private 사본만 내보낸다. 임시 bytes는 열거나 전송하지 않고 원위치 보존·제한된 보고를 남긴다. hardlink 캐시는 읽지 않고 인증 pack으로 복원한다. 일반 hardlink 읽기 보호는 유지한다. |
| ASTRA-D01-02 / SA-05, P2/P3 | 다운로드가 디스크 공간 보호 이전에 진행 | 객체+동시 part+256MiB 사전 검사, 수신·복사·게시 중 보호선과 취소·시간 확인. |
| SA-04, P3 | 실제409 응답을 불명확 형식으로 분류 | 알려진 복합 fence/충돌 거절은 별도 ArchiveRemoteError, 실제 권한 상실과 malformed 응답은 구별한다. |
| SA-06, P3 | Site helper가 R2 바인딩을 준비하지 않음 | 비어 있으면 BUCKET 선언, 기존 DB/R2 bytes 보존, 다른 바인딩은 쓰기 전 거절. native provision과 구별한다. |
| 부모 추가 확인 | portable 첫 실행의 seed 인자 소실 | 설치·child argv까지 전달하고 부적절한 조합은 설치 전에 거절한다. 수정 전7fail/3pass→관련67pass. |

다운로드 수정57개, helper23개, 부모의 경로·sidecar·실패 후 선택/대기 회귀를 포함한 수명주기·Host34개가 통과했다. 원본 보완의 넓은 회귀172pass/2skip 뒤 cache 보완55pass/1skip, 실제 Windows junction 거부3개를 확인했다. source bytes·inode·링크·임시 파일은 그대로다. 진단 차이만으로 새 업로드/충돌이 생기지 않는 보완은 마지막 관련 검사 중이며 수정판의 전체 검사·두 검토자 후속 판정·새 설치판도 남아 있다. 서로 다른 코드의 결과를 최신 고정판의 전수 검사나 독립 승인으로 바꾸지 않는다.

SA-02는 같은 문서 bytes·다른 첫 sidecar·local 시각1/remote 시각999의 실제 codec/store 대조로 확인했다. 이전 코드는 BundleError 뒤 선택 표시가 사라지고 준비가 대기했으며, 수정 코드는 명시적 로컬 전체 판본을 revision2로 게시하면서 양쪽 DB·뉴스·FTS·sidecar와 원격 보존본을 유지했다. `root-review/sidecar-conflict/`에 옛 Git 소스와 전후 해시를 보존했다. 새 임시 파일 개수 표시 회귀의 첫 실행은 event 연결 전 1fail/6pass였고 `review-fix-sync-current.xml`에 보존한다.

## 두 번째 검토와 추가 경계

`8a2b154`의 두 후속 검토는 기존 지적과 bootstrap을 닫고 request_changes였다. Astra는 실제 재현으로 로컬 선택의 pending 전 취소와 미게시 임시 파일만 있는 seed를 확인했다. Claude는 같은 pending 창과 없는 드라이브의 상위 경로 무한 탐색을 지적했다. 이 판정들이 끝난 뒤에만 다음 수정을 진행했다.

- 로컬 선택의 conflict를 파일 검증 동안 보존하고 새 base/publishing/pending을 한 번에 기록한다. make_pending 진입·해시 직후 취소, journal 실패 후 양쪽 선택 재실행 6개가 통과했다.
- 빈 shard·임시 파일·sidecar만으로 seed하거나 키를 생성하지 않는다. 실제 DB 행이나 비어 있지 않은 canonical 문서를 확인한다.
- 두 상위 경로 탐색은 루트에서 거절하며 끝나지 않는 반복을 하지 않는다. seed 준비의 원본 탐색도 취소·시간·파일 수를 제한한다.
- 첫 수정판 전체는 **1 fail·3,585 pass·7 skip·경고7(310.09초)**였다. Windows rename의 FileExists 뒤 기존 bytes 비교 읽기가 동시 실행에서 EACCES로 실패했다. 별도 실제 200회×6스레드에서도 55회 실패했으며, 해당 비교 읽기에만 짧고 제한된 재시도를 넣었다. 이후 같은1,200회 저장 실패0, 원본 검사18개가 통과했고 손상 bytes는 계속 거절한다.

합성 Site의 수정판 실제 HTTPS91회/49.547초 검사에서 새 복제 PC의 configured 부모가 복원 전후 계속 없는 상태임을 추가로 확인했다. 정확한 소스7개 전후 SHA가 같았고 최종 권한을 반납했다(`local-wire/hosted-run-20261207-155400-875800/receipt.json`). 후보15도 EXE35×2/privacy hit0/소스384/seed bootstrap 모의10+실제 dry-run 무변경을 통과했지만 새 지적 때문에 최종 전달 승인으로 쓰지 않는다.

R3 코드·전체 검사·CI·검토·후보16의 결과는 별도로 결속한다. 기록 담당 3파일은 revision-2를 계속 유지하며 이후 사건은 별도 delta에 남긴다.

## 근거 위치

모두 개발 PC의 저장소 상대 경로이며 새 clone에는 없을 수 있다.

- 첫 코드·diff: `tmp/shared-archive-20261207/review-round-1/`
- 기록 고정: `tmp/shared-archive-20261207/fresh-review-record-snapshot/revision-2/`
- 독립 첫 검토: `astra-review-1/`, `claude-fresh-review-1/`
- 최소 재현·수정: `root-review/bootstrap-seed/`, `root-review/original-temp/`, `review-fix-sync*.xml`
- 실제 합성 전송: `local-wire/run-20261207-145726/`, `local-wire/hosted-run-20261207-150520-999600/`
- 패키징 첫 판: `build-candidate-14/`, `artifact-validation-14/`
- 동결 뒤 기록: Session recorder가 지정한 별도 `D01-after-freeze-20261207.md/.json`
