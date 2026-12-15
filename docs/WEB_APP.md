# 로컬 연구 크롤러 웹 앱

Windows의 **로컬 연구 크롤러** 아이콘을 누르면 내 PC의 서버를 준비하고 기본 브라우저로 연구실을 엽니다. 학술·웹 검색, 개발 문서 질의, PDF·EPUB 읽기와 보관함을 같은 화면에서 사용할 수 있습니다. 일반적인 시작에는 PowerShell 창이 필요하지 않습니다.

## 설치와 시작

일반 Windows 사용과 다른 PC 설치는 [독립 설치판 안내](WINDOWS_INSTALL.md)를 따르세요. ZIP을 모두 풀고 EXE를 열어 설치하며 별도 Python·PowerShell 준비가 필요하지 않습니다. 연결 설정 후 아이콘이 공유 실행 권한을 확인하고 그 PC의 서버·비공개 터널·브라우저를 시작합니다.

아래 명령은 **저장소를 사용하는 개발용 실행 경로**입니다. Python 설치·가상환경 준비는 [README](../README.md#다른-컴퓨터에서-시작하기)를 참고하세요. 이 개발 경로는 관리 설치판의 공유 잠금·자동 터널 계약에 참여하지 않습니다.

```powershell
pwsh -File .\windows\setup.ps1 -Python 'C:\path\to\python.exe' -AppShortcuts
```

이미 설치했다면 바로가기만 추가할 수 있습니다.

```powershell
.\.venv\Scripts\python.exe -m local_crawler.desktop install-shortcuts --project-dir .
```

바탕화면에는 **로컬 연구 크롤러**, 시작 메뉴에는 같은 이름의 실행·종료 바로가기가 생깁니다. 바로가기는 프로젝트의 `.venv\Scripts\pythonw.exe`를 사용합니다. 프로젝트나 가상환경을 옮기면 이전 위치에서 바로가기를 해제한 뒤 새 위치에서 설치하세요. 같은 이름의 다른 바로가기를 덮어쓰지 않습니다.

아이콘을 여러 번 눌러도 같은 프로젝트의 실행 중인 앱을 확인해 새 탭을 엽니다. 브라우저 창을 닫아도 서버는 계속 실행됩니다. 멈출 때는 화면의 **앱 종료** 또는 시작 메뉴의 **로컬 연구 크롤러 종료**를 사용하세요. 앱이 원격 연결용 서버까지 제공하고 있으면 연결이 끊길 수 있다는 확인을 표시합니다. 다른 프로세스의 서버를 재사용한 경우 그 서버는 종료하지 않습니다.

화면에서 종료 요청이 받아들여지면 **앱 종료를 요청했어요** 안내가 크게 표시되고 작업 버튼이 비활성화됩니다. 탭은 직접 닫아도 됩니다. 이미 종료된 앱의 이전 탭이 남아 있으면 바탕화면 아이콘으로 새로 여세요. 연결 오류도 화면 안으로 이동해 표시합니다.

관리 명령은 다음과 같습니다. `--project-dir`에는 `.env`와 보관함이 있는 프로젝트를 지정합니다.

```powershell
.\.venv\Scripts\python.exe -m local_crawler.desktop launch --project-dir .
.\.venv\Scripts\python.exe -m local_crawler.desktop status --project-dir .
.\.venv\Scripts\python.exe -m local_crawler.desktop stop --project-dir .
.\.venv\Scripts\python.exe -m local_crawler.desktop uninstall-shortcuts --project-dir .
```

개발용 콘솔의 `stop`이 `confirmation_required`를 반환하면 원격 연결 종료의 영향을 확인한 뒤 `--yes`를 붙여 실행할 수 있습니다. 바로가기 해제는 앱 종료나 보관함·원본 삭제를 수행하지 않습니다. 개발 경로는 비공개 터널을 자동 실행하지 않습니다. 로그인·재부팅 자동 시작은 두 실행 경로 모두 설정하지 않습니다.

## 화면에서 자료 읽기

| 화면 | 사용 방법과 확인할 것 |
| --- | --- |
| 학술 탐색 | 검색어와 분야를 입력하고 자료원별 상태를 확인합니다. 원문 읽기의 `read`·`needs_review`·`unavailable`을 구분합니다. 검색 결과의 인용 내보내기·참고문헌·피인용 탐색도 사용할 수 있습니다. |
| 웹·공공·뉴스 | 대학·정부·언론의 웹 자료, 공공 문서, 뉴스, SEC 공시를 찾습니다. 뉴스 목록과 본문 확보는 별도이며 매체 정책을 따릅니다. |
| 개발 문서 | 등록 사이트 또는 문서 루트를 정하고 질문합니다. 알고 있는 URL을 넣으면 그 문서에서 찾고, 비워 두면 범위 안의 문서를 제한적으로 탐색합니다. 구간 출처에서 버전·취득 시각·해시·문자 범위를 확인합니다. |
| 문서 읽기 | 공개 URL 또는 inbox 목록의 PDF·DOCX·EPUB을 읽습니다. PDF 쪽이나 EPUB 장 범위를 선택할 수 있습니다. |
| 내 보관함 | 저장 자료를 검색하고 본문을 이어 읽습니다. 추출한 범위와 아직 없는 범위를 함께 확인합니다. |
| 앱 상태 | UI·백엔드 포트, 연결 모드, 키 설정 여부와 로그 폴더를 확인합니다. 이 화면은 터널의 원격 연결 상태를 검사하지 않습니다. |

학술 검색 어댑터는 9개입니다. HAL은 자료원 선택에서 직접 체크하거나 `sources=["hal"]`로 지정해야 하며 자동 라우팅에는 포함하지 않습니다. HAL 식별자 `hal:hal-…`와 `hal.science` URL을 해석할 수 있습니다. `list_sources`의 142개 카탈로그는 이 9개 어댑터와 다른 **후보 목록**입니다. 목록에 있다는 사실이 수집 성공이나 내용 검증을 뜻하지 않습니다.

개발 문서 등록부의 `verification`은 공식 도메인·robots·제한된 탐색·표본 질의 확인 상태입니다. 사이트 전체의 문서 품질이나 모든 질의의 성공을 인증하지 않습니다. Python 루트 지도는 상위 목차 중심이며, 세부 API는 알려진 버전별 URL을 지정하는 편이 확실합니다. `query_docs`는 기본 최대 5문서·6구간을 반환하며, 명시적 URL은 최대 10개, 읽을 문서는 최대 8개, 구간은 최대 10개입니다. 구간당 기본 4,000자(500–12,000자)이며 전체 응답 예산은 48 KiB입니다. 관련 구간을 반환해도 사이트 전체를 읽었다는 뜻은 아닙니다.

`research_web`와 `query_docs`는 추출 가능한 일반 PDF도 자동 인용 구간이나 발췌에 넣지 않습니다. 검색 결과의 **PDF 원문 확인 안내**에서 **PDF 추출 텍스트 읽기**를 선택하거나 원문 사이트 링크를 열 수 있습니다. **문서 읽기** 또는 `parse_document`·`scrape_url`에서 필요한 쪽을 읽고 원본을 보존할 수 있습니다. 보관함 검색은 일치하는 PDF 주소를 보여 주고 발췌는 보류합니다. **보관 본문 읽기**로 저장된 추출물을 볼 수 있습니다. 인용하기 전에는 원본 페이지에서 문장·표·수식·읽기 순서를 확인하세요.

캐시의 최종 본문 주소도 현재 문서 범위 안에 있어야 합니다. 본문 주소는 유효하지만 canonical 별칭만 범위 밖이면, 범위 안의 최종 본문 주소를 인용 출처로 표시합니다. 저장한 원래 출처 근거는 유지합니다.

검색·읽기 결과와 인용 메타데이터는 과학적 타당성 인증이 아닙니다. 제품은 모델 API를 자동 호출하거나 질의를 자동 번역하지 않으며, 외부 수집 서비스에 작업을 자동 위임하지 않습니다.

## 웹 탐구에서 읽기 횟수와 구간 선택

**최대 읽기 시도 횟수**를 비우면 최대 문서 수(기본 3개)만큼 시도합니다. 실패한 뒤 다른 후보를 더 읽으려면 최대 문서 수의 두 배까지 입력하세요. 직접 입력한 URL이 있으면 그 안에서만 시도합니다. 추가 읽기에는 시간과 다운로드 용량이 더 들 수 있습니다.

저장한 구간의 문자 범위가 `[648, 703)`이라면 **보관 구간 다시 읽기**는 648부터, **보관 본문 이어 읽기**는 703부터 엽니다. 본문 끝에서는 이어 읽기 버튼이 나오지 않습니다. 보관한 본문이 바뀌어 열리지 않으면 새 구간을 다시 확인하세요. **미확인 조각 다시 읽기**를 눌러도 질문에 맞는 근거인지는 직접 판단해야 합니다.

## 긴 PDF·EPUB과 이어 읽기

PDF는 총 3,000쪽까지, 한 번에 최대 300쪽을 추출합니다. `pages="401-500"`처럼 물리적 쪽 번호를 지정하세요. 문서에 인쇄된 쪽 번호와 다를 수 있습니다. 범위 없이 읽은 PDF가 300쪽을 넘으면 처음 1–300쪽을 추출하고 `coverage.status="partial"`로 표시합니다. 300쪽 이하의 기본 경로는 전체 추출을 유지합니다. 다운로드 크기 상한은 별도입니다.

EPUB은 spine 순서의 장을 `chapters="2-4"`처럼 선택합니다. PDF 쪽과 EPUB 장을 동시에 지정할 수 없습니다. EPUB2·EPUB3을 지원하며 DRM·암호화된 본문은 거부합니다. 스캔 OCR과 영상 전사는 지원하지 않습니다. PDF 수식·그림·표·읽기 순서는 원본 대조가 필요합니다.

응답에서 **전체 추출 여부**와 **이번 응답의 표시 분량**을 따로 확인하세요.

| 값·호출 | 의미와 다음 행동 |
| --- | --- |
| `coverage` | 문서의 전체 단위 수 대비 저장·추출 범위입니다. 부분 추출은 문서 전체 읽기 성공이 아닙니다. |
| `next_offset` | 현재 선택한 본문의 다음 문자 위치입니다. `read_archive`를 같은 `pages` 또는 `chapters`와 함께 호출해 이어 읽습니다. |
| 읽기·추출 응답의 `next_pages` / `next_chapters` | `parse_document`·`scrape_url` 또는 `read_paper.document`에서는 아직 추출하지 않은 다음 범위입니다. `next_extraction_pages` / `next_extraction_chapters`도 이 뜻입니다. 해당 범위를 추출 호출에 전달합니다. |
| `read_archive`의 `next_pages` / `next_chapters` | 선택한 저장 범위 중 이번 표시가 다 담지 못한 단위입니다. 문자 단위 이어 읽기는 `next_offset`을 사용합니다. 추출 응답의 `range_next_pages` / `range_next_chapters`도 표시 범위를 뜻합니다. |
| `missing_pages` / `missing_chapters` | 요청했지만 보관함에 없는 단위입니다. `extraction_required`가 있으면 `parse_document`·`read_paper` 등으로 그 범위를 추출해야 합니다. 보관함 읽기는 새 추출이나 네트워크 요청을 하지 않습니다. |

UI의 **다음 본문 구간**은 저장된 텍스트를 이어 보여 주고, **PDF 쪽 추출 / EPUB 장 추출**은 새 범위를 추출합니다. 응답이 짧다고 원본이 짧거나 전체가 추출됐다고 판단하지 마세요. `read_archive`의 `field`(메타데이터/JSON Pointer 선택)는 `pages`·`chapters`와 함께 사용할 수 없습니다.

로컬 파일은 설정된 `inbox/`의 최상위 PDF·DOCX·EPUB을 목록에서 선택합니다. 하위 폴더·심볼릭 링크·임의 경로는 받지 않으며 목록은 최대 1,000개입니다. 후속 쪽·장도 같은 inbox 파일 선택 경로로 읽습니다. 인증 HTTP MCP/REST와 일반 UI 프록시의 `parse_document`는 로컬 경로를 거부하며, inbox 읽기는 별도의 UI 전용 로컬 작업입니다. CLI·STDIO의 로컬 파일 입력도 설정된 문서 루트 보호를 따릅니다.

## 인용 내보내기와 탐색

`export_citations`는 1–50개 식별자·보관 URL을 BibTeX·RIS·CSL-JSON으로 내보냅니다. 제공된 저자·날짜 정밀도를 보존하며 모르는 저자나 월·일을 만들지 않습니다. `metadata_basis`에서 공급자 해석·보관 서지·미검증 페이지 추출값을 구분하고 항목별 판정을 확인하세요. `identity_conflict`·`ambiguous_url`은 서지를 추정 합성하지 않습니다. 내보내기가 성공해도 원문과 독립적으로 대조한 서지라는 뜻은 아닙니다.

`explore_citations`는 OpenAlex 색인의 참고문헌·피인용을 한 단계 탐색합니다. 방향별 `reported_count`와 실제 `returned`, 다음 커서를 구분하세요. 색인·출판사 기탁에 의존하므로 문헌 목록은 망라적이지 않습니다. 기본 방향은 `both`, 기본 20건·최대 50건입니다.

CLI에서도 같은 기능을 사용할 수 있습니다.

```text
python -m local_crawler docs-map
python -m local_crawler docs-map --site claude-code --filter context
python -m local_crawler docs-query "context window" --site claude-code --urls https://code.claude.com/docs/en/model-config
python -m local_crawler export-citations https://example.org/saved-article --format bibtex --no-resolve
python -m local_crawler explore-citations doi:10.1038/nature14539 --direction both --limit 20
python -m local_crawler read-paper "<논문 식별자>" --pages 301-336
python -m local_crawler parse book.epub --chapters 2-4
python -m local_crawler read https://example.org/book.pdf --pages 301-336 --offset 12000
```

`--no-resolve`는 보관된 메타데이터만 사용합니다. 예시의 보관 URL과 파일은 자신의 자료로 바꾸세요. 신규 REST 경로는 `/api/docs/map`, `/api/docs/query`, `/api/citations/export`, `/api/citations/explore`이며 모두 기존 Bearer 인증과 Origin 차단을 따릅니다.

## 포트와 원격 연결

UI는 기본 `127.0.0.1:8766`에 열리며 점유되어 있으면 빈 임시 포트를 선택합니다. 실제 주소는 아이콘이 여는 탭과 앱 상태를 확인하세요. 기존 터널의 업스트림은 `127.0.0.1:8765/mcp/`입니다.

| 8765의 상태 | 앱의 동작 |
| --- | --- |
| 비어 있고 유효한 HTTP 토큰이 있으며 `CRAWLER_APP_MCP=auto` | 앱이 8765 백엔드를 소유합니다. 앱 종료로 그 원격 연결도 끊길 수 있습니다. |
| 같은 프로젝트·설정·빌드·도구 구성을 증명한 서버 | 같은 TCP 연결의 소유 증명을 확인한 뒤 Bearer를 보내 재사용합니다. 앱 종료는 그 서버를 종료하지 않습니다. |
| 알 수 없거나 구버전인 서버, 증명 실패 | 토큰을 보내거나 종료하지 않고 전용 백엔드를 임시 포트에 엽니다. 터널은 계속 기존 8765 서버를 사용합니다. 두 서버가 같은 보관함을 쓰더라도 사이트 요청 간격은 각각 계산됩니다. |
| 토큰이 없거나 약함, 또는 `CRAWLER_APP_MCP=off` | 앱 전용 임시 포트를 사용하며, 토큰이 없거나 약하면 메모리에서 임시 토큰을 만듭니다. `.env`를 고치거나 터널용 서버를 대신 갱신하지 않습니다. |

신원 증명의 사전 인증 예외는 `GET /.well-known/local-research-crawler/instance?nonce=…` 하나입니다. 루프백 연결·Host·Origin·nonce를 제한하고 도메인이 분리된 HMAC으로 소유권을 확인합니다. 나머지 백엔드 HTTP 경로는 Bearer를 요구하며 Origin이 있는 브라우저 직접 호출을 거부합니다.

앱 탭이 정상이어도 터널·계정 측 연결이 정상이라는 뜻은 아닙니다. 새 도구를 원격에서 사용하려면 **터널이 연결한 서버의 코드 갱신·재시작과 ChatGPT Plugins Refresh**를 별도로 수행하세요. 기존 운영 서버·터널을 앱이 자동 재시작하지 않습니다. [클라우드 연결 안내](CLOUD_CONNECTION.md)

## 설정·원본·로그

프로젝트 `.env`에서 다음을 설정합니다. 바꾼 값은 앱을 종료하고 다시 시작해야 반영됩니다.

| 설정 | 기본값과 의미 |
| --- | --- |
| `CRAWLER_UI_PORT` | `8766`. UI의 우선 포트이며 점유 시 임시 포트로 전환합니다. |
| `CRAWLER_APP_MCP` | `auto` / `off`. `off`이면 앱이 터널용 8765 백엔드를 제공하지 않습니다. |
| `CRAWLER_KEEP_ORIGINALS` | `documents` / `off`. 기본은 PDF·DOCX·EPUB 원본 바이트를 보존해 후속 창에서 재사용합니다. |

원본은 DB가 있는 폴더의 `originals/`에 내용 해시와 취득 근거를 함께 보존합니다. 자동 삭제는 하지 않으므로 디스크 사용량이 늘 수 있습니다. `python -m local_crawler doctor`의 `originals.count`, `size_bytes`, `automatic_deletion`에서 확인하세요. `off`는 이후 원본 보존을 끄며 기존 원본을 삭제하지 않습니다. 원본을 보존하지 않은 자료의 후속 추출에는 재다운로드가 필요할 수 있습니다. 보관 DB의 기존 추출 텍스트는 별개입니다.

URL의 후속 창은 캐시 TTL 안에서 보존 원본을 재사용합니다. 기본 TTL은 24시간이며 만료되면 새 다운로드를 시도합니다. `scrape_url`·`read_paper`는 `ttl_hours`를 최대 720시간까지 지정할 수 있습니다. 보존 원본이 있어도 만료 뒤의 원격 접근 성공을 보장하지 않습니다.

Windows 상태·로그는 `%LOCALAPPDATA%\LocalResearchCrawler\projects\<프로젝트 지문>\` 아래에 있습니다. 앱 상태의 **로그 폴더 열기**를 사용할 수 있습니다. 로그는 비밀값을 가리고 파일별 용량을 제한합니다. 연구 원문·추출물·취득 근거는 로그 회전과 별개로 보존하며, `data/`·`tmp/`가 Git에서 제외됐다고 삭제해도 되는 것은 아닙니다. 실행 중인 SQLite는 단순 복사나 여러 PC 동기화 대신 일관된 백업을 사용하세요.

## 보안과 문제 해결

앱은 루프백 전용입니다. 브라우저에는 HTTP Bearer를 전달하지 않습니다. 아이콘이 발급한 120초·1회용 시작 코드를 소비하고 주소에서 지운 뒤 탭의 `sessionStorage`에 세션을 보관하며 `X-LRC-Session` 헤더로만 전달합니다. 세션은 유휴 8시간·최대 24시간입니다. 다른 포트의 쿠키를 공유하지 않습니다. UI는 정확한 Host·같은 Origin·JSON 요청을 검사하고 CSP·Referrer 차단을 적용합니다. 수집한 문서는 실행 지시가 아닌 신뢰하지 않는 데이터로 표시합니다.

| 현상 | 확인·조치 |
| --- | --- |
| 주소를 직접 열었더니 시작 코드·세션 오류 | 아이콘을 다시 눌러 새 시작 코드를 받으세요. 이전 URL의 코드는 재사용할 수 없습니다. |
| 8765가 다른 서버라는 배너 | 앱은 전용 백엔드를 사용합니다. 기존 서버가 필요하면 그대로 두고, 원격 새 도구 반영은 별도로 서버를 갱신하세요. |
| 브라우저가 열리지 않음 | 오류 대화상자의 새 시작 URL·로그 경로를 확인하세요. 오래된 주소 대신 새 URL을 사용합니다. |
| 새 코드가 설치됐는데 구버전 화면 | 앱 종료 후 아이콘으로 다시 여세요. 재사용 중인 외부 백엔드는 별도로 갱신해야 합니다. |
| 보관함에 요청한 쪽·장이 없음 | `missing_pages`·`missing_chapters`와 추출 버튼을 확인하세요. `read_archive`만으로 새 범위를 만들지 않습니다. |
| 원문·개발 문서 질의 실패 | 공급자 상태, robots·접근 제한, 키 설정, 버전·루트 범위를 확인하세요. 403·429·robots 거부를 브라우저나 대체 URL로 우회하지 않습니다. |

설치·사용법과 현재 실행 완료 상태는 구별합니다. 실제 검증 범위와 남은 배포·검토 항목은 [현재 상태](CURRENT_STATE.md)와 [확장 검증 기록](benchmarks/web-app-expansion-20261206.md)을 확인하세요.
