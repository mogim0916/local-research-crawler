# 컴퓨터 실행 조정 서비스

현재는 **Claude의 선택된 공유 잠금 계획 확인 전 초안**이다. 실제 호스팅 인증·기존 수동 연결의 이전·다른 PC 검증과 구별한다.

각 PC의 보관함은 그대로 두고 단 하나의 실행 슬롯만 D1에 저장한다. 획득·확인·반납은 바인딩된 단일 SQL 쓰기 문장으로 결정한다. 진단용 `status` 읽기는 실행을 허용하지 않는다. 소유권에는 만료 시간이 없으며, 소유한 서버와 터널이 멈춘 다음 같은 기기 증명과 세대로만 반납한다. 절전·통신 장애가 새 PC의 강제 인수 사유가 되지 않는다.

`core.mjs`와 `queries.json`은 실제 배포 경로와 Node/SQLite 검사가 공유한다. `site/`에는 Vinext 서버 경로·Drizzle 선언·불변 schema-only migration이 있다. `schema.sql`은 첫 생성 migration과 같다. 본문·DB·Windows 설정·기기 증명의 원문·연결 키를 서비스 소스나 DB에 넣지 않는다.

Sites의 Vinext starter에서 다음 순서로 준비한다. 새 Site는 비공개 상태를 유지한다.

1. 기존 Site ID를 확인하고 `scripts/prepare_lock_site.py --checkout ... --project-id ...`로 이 소스만 옮긴다. Sites의 `sites()` 빌드 통합과 소스 저장소 연결을 유지한다.
2. `.openai/hosting.json`의 `d1`은 `DB`, `r2`는 미사용으로 둔다. 이미 적용한 Drizzle migration·journal은 다시 쓰지 않는다.
3. `LRC_LOCK_API_KEY`는 native Sites 환경 변수 도구로 **secret** 설정한다. 소스·브라우저·hosting.json·설치 ZIP에는 넣지 않는다.
4. Sites build/source helper로 검사·커밋·패키징한 정확한 소스를 비공개로 게시한다. 자격 증명은 메모리와 helper의 숨김 stdin만 사용한다.
5. 실제 비공개 호스팅에서 인증 거절·두 기기 동시 획득·이전 세대 거절·반납을 따로 확인한다. 로컬 Wrangler 검사는 호스팅 인증 검사가 아니다.

PC는 그 Site에만 `OAI-Sites-Authorization`을 보내고 별도 앱 키로 API를 인증한다. Sites의 서비스 토큰은 방문자 신원을 제공하지 않으므로 API 경로는 사용자 헤더로 서비스를 판별하지 않는다. 사이트 공개 범위를 바꾸어 연결 문제를 해결하지 않는다.

기기가 고장 나거나 종료 확인이 불명확하면 권한을 유지한다. 같은 PC는 보호된 기기 증명과 OS 잠금을 사용해 재확인할 수 있다. 영구 분실 기기의 전환은 기존 터널 자격 증명을 무효화하는 별도 복구·이전 절차가 필요하다. 확인되지 않은 프로세스를 죽이거나 강제 반납하는 API는 제공하지 않는다. 기존 수동 터널은 이 프로토콜에 참여하지 않으므로 전환 전 배타 실행을 보장하지 않는다.
