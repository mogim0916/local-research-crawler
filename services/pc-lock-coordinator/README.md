# 컴퓨터 실행 조정 서비스

공유 잠금과 자동 보관함의 서버 소스다. 로컬 합성 검사와 실제 비공개 게시·원격 D1/R2 검증은 구별한다. 자동 보관함 계약은 [`docs/AUTO_ARCHIVE_CONTRACT.md`](../../docs/AUTO_ARCHIVE_CONTRACT.md)를 따른다.

단 하나의 실행 슬롯을 D1에 저장한다. 획득·확인·반납은 바인딩된 단일 SQL 쓰기 문장으로 결정한다. 진단용 `status` 읽기는 실행을 허용하지 않는다. 소유권에는 만료 시간이 없으며, 소유한 서버와 터널이 멈춘 다음 같은 기기 증명과 세대로만 반납한다. 절전·통신 장애가 새 PC의 강제 인수 사유가 되지 않는다.

같은 기기가 재시작해 다시 획득할 때도 세대를 증가시킨다. 응답을 잃은 이전 종료 요청이 늦게 도착해 새 실행을 반납할 수 없다. 자동 재시도는 하지 않는다. 지연된 옛 획득 요청은 같은 기기의 현재 세대를 바꿔 실행을 차단하거나 복구할 슬롯을 남길 수 있지만, 다른 기기의 소유권을 가져가지는 못한다. 이 경우 같은 PC의 보호된 증명으로 다시 확인하며 시간을 근거로 다른 PC에 권한을 주지 않는다.

`core.mjs`/`queries.json`과 `archive.mjs`/`archive-queries.json`은 실제 배포 경로와 Node/SQLite 검사가 공유한다. `site/`에는 Vinext 서버 경로·Drizzle 선언·schema-only migration이 있다. `schema.sql`은 migration 전체의 합성 검사 스키마다. 기존 `runtime_slot`과 0000 migration은 유지하며 0001은 archive 표 세 개만 추가한다. 평문·Windows 설정·증명 원문·자료 키를 서비스에 보내지 않는다. R2에는 암호문 part만 저장한다.

lock JSON은 4 KiB, archive JSON은 256 KiB, binary part는 8 MiB 이하다. 먼저 거절한 작은 HTTP 요청도 연결 재사용이 멈추지 않도록 별도로 정리한다. 이 정리는 최대 64 KiB/읽기 250ms·취소 250ms로 제한하며, 더 큰 입력을 파싱하거나 수락하는 동작이 아니다. 알 수 없는 길이·큰 스트림은 취소한다. slow sender와 끝나지 않는 취소가 인증 응답을 무한히 붙잡지 못하도록 검사한다.

`/api/v2/lock/claim`은 claim과 head 조회를 D1 atomic batch로 처리하고 claim 결과만 소유권을 부여한다. `/api/v2/lock/release`는 현재 owner/proof/generation와 최신 key/revision을 확인한다. library가 처음 게시된 뒤 기존 claim/release는 변경을 거절하며 verify는 유지한다.

archive 경로는 `X-LRC-Owner`, `X-LRC-Proof`, `X-LRC-Generation`을 받는다. v2는 모든 Origin과 query를 거절한다. object 등록은 엄격한 `{object_id,kind,key_id,total_size,part_count,sha256}`이며 snapshot은 32 GiB, pack은 256 MiB, part_count는 4096 이하다. 마지막을 제외한 part는 정확히 8 MiB다. PUT은 `X-LRC-Part-SHA256`과 실제 bytes를 대조한 뒤 `lrc/v1/objects/<id>/<idx>-<sha256>`에 저장한다. R2 성공 뒤 현재 소유권을 다시 확인하는 SQL이 part를 기록한다. 이미 등록·업로드·commit한 요청의 재시도에도 현재 소유권을 확인한다.

판정용 조회는 `env.DB`의 직접 binding으로 실행한다. [D1의 공식 계약](https://developers.cloudflare.com/d1/worker-api/d1-database/#guidance-3)에 따라 Sessions API를 쓰지 않은 조회는 primary에서 처리된다. 이 경로를 `withSession()` 또는 지연된 읽기 복제본으로 바꾸지 않는다. Claude 계획04의 no-op UPDATE 권고가 막으려던 오래된 소유권 판정은 이 primary 조회와 각 SQL의 fence로 방지한다.

`GET /api/v2/archive/objects/<id>` 응답은 `{object,parts}`다. object는 `object_id/kind/key_id/owner_id/part_count/total_size/sha256/state/parts_digest/created_at`, parts는 정렬된 `{idx,sha256,size}` 배열이다. 현재 슬롯 소유자는 sealed 객체를 읽을 수 있고, 자기 open 객체의 metadata를 조회해 중단한 업로드를 이어 갈 수 있다. part GET은 sealed 객체만 허용한다. 등록 성공은 `{object_id}`, part PUT은 `{object_id,idx,already_uploaded}`, seal은 `{object_id,sealed:true}`다. 알 수 없는 객체·충돌·오래된 소유권은 409다.

봉인은 part 순서·개수·크기 합계와 `SHA256(UTF8(Σ idx+":"+sha256+"\n"))`를 검사한다. 봉인된 객체는 변경하지 않는다. head CAS는 현재 owner/proof/generation, expected revision, sealed snapshot과 모든 sealed pack의 key 일치를 같은 변경 SQL에서 확인한다. 처음은 seed/rev1, 이후는 final/rev+1이며 `{library,already_committed}`를 반환한다. 서버는 암호문 전체 hash 선언을 보관하고, 각 part의 hash와 봉인 digest를 검증한다. 클라이언트가 전체 암호문 hash·GCM·manifest를 검증한다. 객체 삭제와 GC는 구현하지 않는다.

Sites의 Vinext starter에서 다음 순서로 준비한다. 새 Site는 비공개 상태를 유지한다.

1. 기존 Site ID를 확인하고 `scripts/prepare_lock_site.py --checkout ... --project-id ...`로 이 소스만 옮긴다. Sites의 `sites()` 빌드 통합과 소스 저장소 연결을 유지한다.
2. helper는 `.openai/hosting.json`의 비어 있는 `d1`/`r2`를 `DB`/`BUCKET`으로 선언하고 다른 R2 바인딩은 쓰기 전에 거절한다. 두 선언이 이미 맞으면 설정 파일의 기존 bytes를 보존한다. 이미 적용한 Drizzle migration·journal entry는 다시 쓰지 않는다. 실제 provision·빌드·게시는 native Sites 흐름에서 수행하며, 바인딩 선언만으로 저장 성공을 판단하지 않는다.
3. 첫 PC에서 앱 키를 생성해 DPAPI에 저장하고, 그 SHA-256만 `LRC_LOCK_API_KEY_SHA256`으로 native Sites 환경 변수 도구에 **secret** 설정한다. 앱 키 원문은 stdout·argv·소스·hosting.json·설치 ZIP에 넣지 않는다. Worker는 헤더 원문을 해시해 저장된 digest와 비교하며 digest 자체는 인증 수단이 아니다. 준비 호출이 중단되면 `--report-key-digest`로 같은 보호된 키의 digest만 다시 확인한다.
4. Sites build/source helper로 검사·커밋·패키징한 정확한 소스를 비공개로 게시한다. 자격 증명은 메모리와 helper의 숨김 stdin만 사용한다.
5. 실제 비공개 호스팅에서 인증 거절·두 기기 동시 획득·이전 세대 거절·반납을 따로 확인한다. 로컬 Wrangler 검사는 호스팅 인증 검사가 아니다.

PC는 그 Site에만 `OAI-Sites-Authorization`을 보내고 별도 앱 키로 API를 인증한다. Sites의 서비스 토큰은 방문자 신원을 제공하지 않으므로 API 경로는 사용자 헤더로 서비스를 판별하지 않는다. 사이트 공개 범위를 바꾸어 연결 문제를 해결하지 않는다.

기기가 고장 나거나 종료 확인이 불명확하면 권한을 유지한다. 같은 PC는 보호된 기기 증명과 OS 잠금을 사용해 재확인할 수 있다. 영구 분실 기기의 전환은 기존 터널 자격 증명을 무효화하는 별도 복구·이전 절차가 필요하다. 확인되지 않은 프로세스를 죽이거나 강제 반납하는 API는 제공하지 않는다. 기존 수동 터널은 이 프로토콜에 참여하지 않으므로 전환 전 배타 실행을 보장하지 않는다.

합성 검사: `node --test services/pc-lock-coordinator/core.test.mjs services/pc-lock-coordinator/archive.test.mjs`와 `python -m pytest -q tests/test_shared_ownership_sql.py tests/test_archive_service_sql.py`를 사용한다. 실제 사이트 인증·R2/D1, 두 번째 물리 PC, 운영 자료 업로드는 이 검사에 포함하지 않는다.
