# 자동 보관함 구현 계약 v1

사용자는 자동 방식을 선택했다. `claude-plan-03/plan.md`와 부모 검토의 구현 기준이며 아직 배포 완료를 뜻하지 않는다. 기존 앱·운영 자료를 개발 중에 갱신하거나 중지하지 않는다. 실제 첫 자료를 게시할 PC는 이 컴퓨터로 지정하고, 새 PC는 연결 파일을 가져온 복제 PC로 시작한다.

## 저장소와 서버

기존 owner-private Site의 `DB`와 새 `BUCKET`을 사용한다. audience는 owner1명·그룹0·외부0을 유지한다. 현재 `runtime_slot`은 변경하지 않고 `archive_library`, `archive_objects`, `archive_parts`를 schema-only migration으로 추가한다. 기존 migration/snapshot/journal entry는 보존한다.

- library: 고정 `crawler`, `key_id`, 단조 `head_revision>0`, `head_object`, `head_kind`(seed/final), head owner/generation, 갱신 시각.
- objects: 무작위 hex32 `object_id`, `kind`(snapshot/pack), `key_id`, 만든 owner, part_count(1..4096), total_size(1..32GiB), 암호문 전체 SHA-256, state(open/sealed), parts_digest, 생성 시각.
- parts: object_id/index의 PK, SHA-256, 크기. index는 0부터 연속이고 마지막을 제외한 part는 정확히 8MiB다.
- 원본 pack은 최대 256MiB이며 이전 head가 참조한 변경 없는 pack을 재사용한다. 서버는 키/평문을 보유하지 않는다. 객체 삭제·GC는 구현하지 않는다.

기존 `/api/lock/claim`·`release`는 library가 없을 때만 변경 SQL을 허용한다. `/api/lock/verify`는 유지한다. 활성화 전 기존 설치판의 동작은 유지하며, 활성화 뒤에는 구버전이 자료 저장을 우회하지 못한다.

신규 경로는 사이트 이중 인증을 유지한다. Origin과 query는 거절한다. lock JSON은4KiB, archive JSON은256KiB, binary part는8MiB로 제한한다. archive 요청의 소유자 헤더는 `X-LRC-Owner`, `X-LRC-Proof`, `X-LRC-Generation`; part SHA는 `X-LRC-Part-SHA256`이다. 헤더·키·proof·원문을 응답/로그에 넣지 않는다.

| 경로 | 계약 |
| --- | --- |
| POST `/api/v2/lock/claim` | 기존 owner/proof/device_label body. 원자 claim과 library 조회를 D1 batch로 수행하되 claim 성공만 권한을 부여한다. 성공은 `{status:owned,generation,automatic_takeover:false,library:null\|head}`. |
| POST `/api/v2/lock/release` | owner/proof/generation에 `key_id`(없으면null), `known_revision`(미초기화는0)을 추가한다. 같은 owner/proof/세대와 현재 head revision/key가 맞을 때만 반납한다. |
| GET `/api/v2/archive/library` | 현재 소유자를 확인한 뒤 `{library:null\|head}`. |
| POST `/api/v2/archive/objects` | object_id/kind/key_id/total_size/part_count/sha256. 같은 owner의 동일한 등록은 멱등, 다르면409. |
| GET `/api/v2/archive/objects/<id>` | sealed 객체의 metadata와 정렬된 parts를 반환한다. |
| PUT `/api/v2/archive/objects/<id>/parts/<index>` | body SHA·정확한 크기·object owner/key/kind/state·현재 소유권 확인. 내용 주소 R2 key에 put 완료 후에만 D1 part를 기록한다. 서로 다른 part를 덮어쓰지 않는다. |
| GET 같은 part 경로 | 현재 소유권·sealed metadata를 확인한 뒤 R2 body를 스트리밍한다. |
| POST `/api/v2/archive/objects/<id>/seal` | `{parts_digest}`. `sha256(UTF8(Σ idx+":"+sha+"\n"))`, 순서/크기/합계를 확인하고 현재 소유자 조건으로 봉인한다. |
| POST `/api/v2/archive/commit` | `{object_id,key_id,expected_revision,pack_ids}`. 처음은seed/rev1, 이후는final/rev+1. snapshot과 모든 참조 pack이 sealed/동일 key인지 확인한 뒤 현재 owner/proof/generation와 예상 revision을 같은 D1 변경 문장에서 확인한다. 성공은 `{library:head,already_committed:boolean}`. |

`head`의 필드는 위 library 행의 key_id/head_revision/head_object/head_kind/head_owner_id/head_generation/updated_at이다. part metadata는 idx/sha256/size다. JSON의 다른 키·중복 pack id·알 수 없는 객체는 거절한다. 멱등 성공(이미 등록/이미 업로드/이미 commit)도 현재 소유자 fence를 우회하지 않는다. 늦은 업로드는 고아 객체로 남을 수 있지만 head를 바꾸지 못한다. 봉인 이후 변경/추가 part는 허용하지 않으며 같은 part의 멱등 확인만 허용할 수 있다.

## 키와 연결 파일

`archive_key.py`의 canonical 32byte base64url secret과 HMAC-SHA256 key ID를 공통으로 쓴다. 인증값에서 자료 키를 유도하지 않는다. 새 key는 지정 seed PC가 슬롯을 소유하고 원격 library가 없을 때에만 명시적으로 생성한다. import/load/repair에서 생성하지 않는다.

ConnectionSettings의 기존 다섯 필드와 `load_settings` API는 유지한다. 단일 `profile.dpapi`에 기존5필드(v1) 또는 연결 설정+선택적 archive key/로컬 role을 담은 엄격한 v2 wrapper를 원자 저장한다. device/claim의 형식·entropy·정확한 암호문 bytes는 건드리지 않는다.

- `ArchiveCredentials(secret, role)`은 repr에 secret을 드러내지 않는다. role은 seed_candidate/replica이며 key_id는 공통 함수로 계산한다.
- `PrivateProfileStore.load_archive_credentials()`와 명시적인 `save_archive_credentials()`를 추가한다. 기존 설정과 다른 키로 바꾸지 않는다.
- `export_activation(settings,password,archive_secret=...)`는 키가 없으면v1, 있으면 별도 AAD의v2를 쓴다. v2에는 key만 포함하고 role/device/proof/경로/자료는 포함하지 않는다.
- `import_activation_profile()`은 v1/v2 설정과 선택적 key를 반환한다. store의 단일 import/repair 저장은 같은 binding에서 기존 key를 유지하고 다른 key를 거절한다. 새 PC로 가져온 key의 role은 replica다.
- ConnectionActions는 선택적 archive credentials provider로 현재 key를 포함해 내보낸다. 기존 v1 생성자/경로는 유지한다. SetupProxy는 v2를 단일 저장하며 v1 관련 기존 검사도 유지한다.

별도의 로컬 sync journal에는 secret/proof를 넣지 않는다. 인증 복구가 자료 key를 제거하거나 바꾸지 않게 한다.

## 자동 객체 codec

기존 전체 `.lrc-archive`와 다른 엄격한 snapshot/pack manifest를 사용한다. GCM 인증 성공 전에는 ZIP을 처리하지 않는다. DB snapshot entry는 bounded DEFLATE로 압축하고 원본 pack은 STORED로 둔다. 선언·실제 비압축 크기/항목 수·시간·디스크를 제한한다. 원본 bytes·취득 sidecar·capture·원시 DB와 뉴스/FTS를 보존한다. 기존 common loader를 완화해 아무 ZIP이나 받지 않는다.

새 `archive_sync_bundle.py`의 통합 API:

- `build_library(db_path, output_dir, secret, *, scratch_root, previous=None, cancel=None, progress=None, timeout=900, min_free_bytes=256MiB)` → `{changed,manifest,snapshot:null\|object,packs:[object],pack_ids:[id]}`. object는 object_id/kind/path/size/sha256이다. output_dir은 명시적 로컬 private 작업 폴더, 기존 객체를 덮어쓰지 않는다. unchanged면 새 객체를 만들지 않는다. 이전 manifest의 동일 원본·pack을 재사용하며 삭제를 전파하지 않는다.
- `inspect_library(snapshot_path, secret, *, scratch_root, ...)` → 인증·형식 검증한 manifest.
- `restore_library(snapshot_path, secret, destination, packs, *, scratch_root, cached_roots=(), ...)` → `{destination,manifest}`. packs는 pack_id→암호문 Path. 검증된 로컬 원본을 복사해 재사용할 수 있으나 hardlink는 쓰지 않는다. destination은 새 폴더만 허용한다.

manifest는 format/version/key_id/database/originals/files를 포함한다. files는 original 상대 이름→`{size,sha256,pack_id}`다. pack manifest의 entries는 이름→`{size,sha256}`. snapshot은 DB와 manifest만, pack은 원본류와 manifest만 담는다. 이름·자료 키·파일/pack ID·hash·크기는 엄격히 검증한다. 같은 원본 이름의 bytes 충돌은 임의로 바꾸지 않는다. 구체 필드의 확장은 구현자가 부모에게 알리고 통합 전에 고정한다.

## 앱 수명주기

native project fingerprint/runtime 경로는 configured DB에 고정한다. 실제 backend/BackendIdentity/LocalActions에는 활성 버전 DB를 적용한다. 첫 PC는 configured DB, 복제 PC는 검증한 새 version 폴더를 사용한다. 기존 보관함과 이전 버전은 보존하고 행/시각 기준 자동 병합을 하지 않는다. CLI/STDIO/예약 작업은 자동 계약에 참여하지 않는 별도 경로임을 문서화한다.

준비 화면 → v2 claim → key/head/journal 대조 → 필요시 다운로드/새 버전 검증/원자 pointer → 실행 전 dirty/session 영속화 → backend/tunnel → ready. replica에 정본이 없으면 별도 로컬 보관함으로 조용히 시작하지 않는다. 같은 head의 비정상 종료는 로컬 변경을 이어 쓰고, 다른 head와 로컬 변경이 겹치면 양쪽을 보존한 충돌 상태로 멈춘다.

정상 종료는 gate 차단·업무 drain·tunnel/backend/service 정지 뒤에만 snapshot/새 pack 저장 → head commit 확인 → local clean/base 저장 → v2 release → UI 종료 순서다. 변경이 없으면 업로드 없이 현재 head 확인 후 release한다. 실패·취소·응답 유실은 pending/원본/claim을 보존한다. 이전 dirty/pending 세션이 있으면 이번 시작에서 backend가 아직 없어도 취소 시 반납하지 않는다. OS 종료에서 대용량 업로드·반납 성공을 가정하지 않는다.

part별120초·멱등 재시도3회·동시2개, 전체 동기화의 취소·실패 예산을 둔다. 오래된 상태로 자동 시작하거나 강제 인수하지 않는다. 실제 private dispatch/R2/D1 검증은 격리된 합성 자료를 먼저 사용하고 현재 운영 슬롯을 시험 소유자로 덮어쓰지 않는다.
