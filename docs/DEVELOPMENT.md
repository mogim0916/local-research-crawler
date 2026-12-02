# 개발 안내

## 구조

| 경로 | 역할 |
| --- | --- |
| `src/local_crawler/server.py` | CLI, MCP STDIO, 인증 HTTP 진입점 |
| `service.py` | 검색·추출·보관 흐름 |
| `network.py` | 공개 주소 검증, 리디렉션, robots, 크기·속도 제한 |
| `scholarly.py`, `providers/` | 학술 색인 검색과 식별자 확인 |
| `extraction.py`, `source_*.py`, `jats.py`, `documents.py` | 본문·구조 추출 |
| `archive.py`, `response_projection.py` | SQLite FTS5 보관, 응답 구간 제한 |
| `sources.json`, `reviewed_extractions.json` | 패키지에 포함하는 자료원·검토 판정 |
| `scripts/` | 수집·원문 대조·오프라인 재처리·검증용 개발 도구 |
| `tests/` | 합성 입력 및 작은 fixture 기반 회귀 |

실행 설정은 현재 작업 디렉터리의 `.env`만 읽는다. CLI의 `--project-dir`로 작업 디렉터리를 지정할 수 있다. 새로운 clone에는 개인 보관함이나 계정 인증값이 없다.

## 설치와 검사

Python 3.11–3.13의 가상환경에서 저장소 루트를 기준으로 실행한다.

```text
python -m pip install -e ".[dev]"
python -m local_crawler doctor
python -m local_crawler sources --limit 3
python -m ruff check src tests
python -m pytest -q
python -m pip wheel --no-deps . -w dist
```

Windows 초기 설치는 `windows/setup.ps1`와 `requirements-windows.lock`을 사용한다. Linux/macOS는 `pyproject.toml`로 설치하며 Windows lock을 사용하지 않는다.

CI는 비밀값과 대량 코퍼스 없는 새 checkout에서 Windows·Ubuntu / Python 3.12를 검사한다. CI 통과는 다른 Python 버전 전체나 모든 사이트 접근을 검증했다는 뜻은 아니다. wheel에는 `sources.json`과 `reviewed_extractions.json`이 포함되어야 한다.

일부 실제 원문 회귀는 개발 PC의 `data/research-expansion/`에 의존한다. 해당 자료가 없는 clone에서는 이유를 표시하고 skip한다. 코드가 필요로 하는 합성 fixture와 `docs/research/expansion/optimization/concentration-family-taxonomy.json`은 Git에 포함한다. 실제 자료를 일부만 반입하면 연관된 증거 파일이 없어 실패할 수 있으므로 코퍼스 재현은 일관된 별도 snapshot에서 수행한다.

## 연결 검사

`doctor`와 `sources`는 네트워크 없이 설정과 패키지 자료원을 확인한다. HTTP는 최소 32자 이상의 유효한 `MCP_BEARER_TOKEN`을 요구한다.

`windows/check-http.ps1`은 인증 거절·정상 호출, MCP 도구 목록, **기존 보관 본문**을 확인한다. 빈 보관함에서는 `archive_missing` 또는 `archive_has_no_public_body`가 나올 수 있다. 이 검사는 문서를 한 건 수집하거나 일관된 보관함을 반입한 뒤 사용한다. 이 검사만으로 클라우드 연결을 검증하지 않는다.

## 추출 품질 변경

1. 원문과 추출 결과를 비교해 재현 가능한 차이를 확인한다.
2. 필요한 구조를 담은 작은 합성 입력이나 출처가 명확한 최소 fixture를 만든다.
3. 특정 저장 문장을 덮어쓰기보다 파서의 일반 규칙을 수정한다.
4. 해당 회귀와 관련 검사를 실행한다. 네트워크 성공, 본문 확보, 의미·시각 품질 판정을 구별한다.
5. 실제 코퍼스 재처리가 필요하면 별도 출력 디렉터리와 revision을 만들고 기존 원문·판정을 보존한다.

`reviewed_extractions.json`은 URL과 Markdown SHA256이 일치하는 추출물에 한정해 경고·보류 판정을 적용한다. 새 문서의 품질 인증이나 원문 텍스트 교정 기능이 아니다. 패키지 자원에는 과거 개인화·검토 provenance가 남아 있으며 외부 공개 전에는 별도로 검토해야 한다.

## 수집 실험과 자료 관리

`scripts/collect_expansion_corpus.py` 등은 대량 네트워크 호출과 로컬 기록을 만들 수 있는 개발 도구다. clone 직후의 일반 설치·검증 과정에 포함하지 않는다. 각 명령의 `--help`, 입력 manifest, 출력 경로, 요청 제한과 중단 조건을 먼저 확인한다. 기존 증거를 대상으로 재처리 기본 명령을 실행하지 않는다.

개발 원본·보관 DB·실험 산출물은 Git에서 제외하며 작은 정책 taxonomy와 평가 계약만 예외로 포함한다. `.env`, 키, 터널 인증값을 코드·로그·PR에 넣지 않는다. 새 fixture의 출처와 변형 범위는 [fixture NOTICE](../tests/fixtures/NOTICE.md)에 기록한다.

코드 수정 후에는 [기여와 리뷰 안내](../CONTRIBUTING.md)에 따라 브랜치에서 PR을 만든다. 필요한 검사만 실행하고 이미 통과한 대량 코퍼스 검증을 단순 문서 변경 때문에 반복하지 않는다.
