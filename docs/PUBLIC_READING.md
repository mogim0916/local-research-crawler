# 공개 주소와 문서를 읽는 방법

개발판의 MCP·인증 REST·CLI에서 쓸 수 있습니다. [웹 앱](WEB_APP.md)의 **주소로 읽기**에서는 일괄 읽기, HTML 항목 선택과 경로별 수집을 지원합니다. [연결한 서버](CLOUD_CONNECTION.md)의 실제 도구 목록과 버전을 먼저 확인하세요.

| 하려는 일 | MCP에서 시작할 도구 | 판단할 정보 |
| --- | --- | --- |
| 질문에 맞는 자료와 근거 찾기 | `research_web(query=…)` | `pages`, `sections`, `intent_diagnostics.caller_handoff` |
| 이미 아는 URL들에서 질문의 답 찾기 | `research_web(query=…, urls=[…])` | 취득 실패, 인용 보류, 첨부 후보, 다음 구간 |
| 질문 없이 1~5개 URL을 한 번에 읽기 | `batch_scrape(urls=[…])` | 입력 순서의 `pages`와 `limits` |
| 한 URL의 본문 또는 HTML 항목 선택 | `scrape_url(url=…, fields=["links","tables"])` | `fields` 생략 시 기존 본문 읽기, 렌더링 옵션은 HTML 전용 |
| 한 URL의 렌더링 화면 촬영(미보관) | `capture_page(url=…, full_page=False, mobile=False)` | MCP만 PNG 전달, REST는 메타데이터, CLI는 새 파일 저장 |
| 한 사이트의 일부 경로만 보관 | `crawl_docs(start_url=…, include_paths=["/docs"], exclude_paths=["/docs/old"])` | `path_filter`, `sitemap_discovery`, 개별 결과 |
| 같은 판본 확인 | `read_archive`, `read_source_image`, `read_pdf_page` | 각 응답에 붙은 힌트를 그대로 이용 |

## 질문에 맞는 구간을 받았다면

- 질문에 지정한 학년도·연도·단위·기관과 표의 행과 열이 맞는지 확인하세요. `table_evidence.context`에는 근거에 딸린 제목·행·열·단위·각주가 담길 수 있습니다. 표 전체를 받은 경우에는 직접 대응시켜야 합니다. 연도 판별은 단순한 병렬 제목과 명확한 연도 하나에 한정합니다.
- `quote_eligible=false`인 조각은 검토용입니다. `heading_only_match`는 반복되는 글에서 제목과의 관련성만 남은 경우입니다. `incomplete_sentence`는 문장이 잘린 경우입니다. 마지막 부정·조건·결론이 빠질 수 있습니다. 메뉴, 별책 안내, 접수 사실, 제목만으로 답을 확정하지 마세요.
- `char_range=[a,b]`는 **추출된 Markdown**에서 첫 글자를 0으로 세고 `b`를 제외한 문자 범위입니다. `content_sha256`은 해당 추출문 전체의 해시입니다. 원본 파일의 해시와 구별하세요. `read_archive_hint`의 `url`과 `expected_content_sha256`을 유지하고, 잘린 문장은 `sentence_char_range`의 첫 위치부터 다시 읽으세요. 한 번에 100~40,000자로 요청하고 실제 `next_offset`을 따라갑니다. 앞뒤 문맥과 겹치는 글자가 같은지 확인합니다. 판본이 달라지면 이전 인용과 섞지 마세요.
- `pages[i].document_links`는 검토 전 첨부 후보입니다. 2 MiB 이내의 정적 HTML에서 본문 링크를 최대 512개 검사해 같은 출처의 [지원하는 문서](../README.md#읽을-수-있는-문서) 후보를 최대 4개 표시합니다. 후보를 자동으로 열지 않습니다. 관련성이 있을 때만 별도로 읽고 취득 여부를 확인하세요.

## 읽은 내용과 저장 상태가 다를 때

- 본문 전체를 요청했는데 HTTP 206이나 `Content-Range`가 돌아오거나 확인 가능한 전송 길이가 맞지 않으면 `partial_response`로 거절합니다. 잘린 내용으로 기존 원문을 교체하지 않습니다. 반면 여러 자료를 읽은 결과의 `partial`은 일부가 실패했어도 다른 자료가 남을 수 있다는 뜻입니다.
- `archive_saved=false`이면 해당 응답이 보관함에서 다시 열린다고 가정하지 마세요. `archive_issue=save_failed`는 저장 실패, `newer_capture_preserved`는 먼저 도착한 응답이 늦게 저장을 시도해 더 최근 판본을 지켰다는 뜻입니다. 다른 판본의 이어 읽기 힌트를 가져와 붙이지 마세요.
- 예전에 추출한 HTML의 원본과 공개 범위를 다시 확인할 수 없으면 `cached_html_source_scope_unavailable`이 표시될 수 있습니다. 과거 판본은 `read_archive`로 검토하고, 현재 공개 웹을 새로 읽으려면 `ttl_hours=0`을 명시하세요. 이때 대상 사이트로 요청이 나갈 수 있습니다.
- 원문 대조에서 보류된 판본은 자동 구간과 발췌에서 제외합니다. 보관본을 직접 열면 검토 기록과 원문을 대조할 수 있습니다. [합성 실험과 한계](benchmarks/CRAWLER_RELIABILITY.md)에서 각 동작의 검증 범위를 확인할 수 있습니다.

## 주소로 읽기

예시 도메인은 사용하려는 공개 주소로 바꾸세요. CLI는 프로젝트 디렉터리에서 실행합니다. REST 경로는 인증과 기존 주소·Origin 보호를 적용하는 POST 요청입니다.

```text
local-crawler batch-scrape https://example.org/a https://example.org/b --max-chars-per-page 2000 --no-archive
local-crawler scrape https://example.org/guide --fields metadata links tables markdown
local-crawler scrape https://example.org/app --mode dynamic --wait-for-selector ".article" --wait-ms 500 --mobile
local-crawler capture-page https://example.org/app --output page.png --full-page
local-crawler crawl https://example.org/docs --include-paths /docs --exclude-paths /docs/old --max-pages 5
```

**여러 주소** · `/api/batch-scrape`는 한 호출에서 캐시를 재사용하지 않고 정적으로 읽습니다. 검색과 모델 호출은 없습니다. 입력의 순서와 중복 위치, 실패·미열람·본문 보류를 구분하세요. 주소별 표시 기본값은 4,000자이고 허용 범위는 100~12,000자입니다. 저장은 기본으로 켜져 있습니다. `save_to_archive=false` 또는 `--no-archive`는 원본과 추출문 저장을 모두 건너뛰며 새 보관본 재열람도 제공하지 않습니다.

- 전체 시간 60초, HTTP 요청 24회, 응답 본문 24 MiB, 결과 48 KiB의 한도를 공유합니다. robots와 리디렉션도 HTTP 계수에 포함합니다. 마지막 수신 청크나 이미 시작한 동기 작업은 한도를 넘을 수 있습니다. `limits`에서 실제 수신량·예약량·중단 사유를 구분하세요.
- 권한·접근 거절을 만나면 해당 호스트의 후속 읽기를 제한합니다. 불완전한 HTTP 본문은 전체 문서로 보관하지 않습니다. PDF와 문자 인코딩이 불확실한 추출문은 보류합니다. 저장한 페이지는 `read_archive_hint`로 다시 열고, 이어 읽을 때는 `offset`만 `next_offset`으로 바꾸세요.

- **HTML 항목 선택** · `/api/scrape`의 `fields`는 현재 HTML 추출본에서 `metadata`, `links`, `tables`, `markdown`을 고릅니다. 결과는 48 KiB 이내이며 `pages`나 `include_source_images=true`와 함께 쓸 수 없습니다. 쿼리 없는 단순 인라인 링크, 보존된 HTML 표와 단순 Markdown 표를 대상으로 합니다. 링크의 연결 가능 여부나 도착 페이지 내용은 검사하지 않습니다. 생략·잘림 이유와 추출문 범위를 확인하세요. 메타데이터는 본문 해시의 검증 범위 밖입니다. 브라우저로 렌더링된 페이지라면 `rendering="browser"`와 요약 `render` 정보가 함께 표시될 수 있습니다.
- **브라우저 렌더링 옵션과 촬영** · `scrape_url`·`/api/scrape`·CLI `scrape`는 선택적 `wait_for_selector`, `wait_ms`, `scroll`, `include_frames`, `mobile` 옵션을 받습니다. 렌더링이 가능한 HTML에만 허용하며 `mode=static`, 문서 파일, `pages`, `include_source_images=true`, 크롤 범위와 함께 쓸 수 없습니다. 서로 다른 렌더링 옵션으로 저장된 캐시는 다른 옵션의 요청에 재사용하지 않습니다. `capture_page`·`/api/capture-page`·CLI `capture-page`는 보관함이나 원본 저장소에 쓰지 않고 PNG 한 장을 촬영합니다. MCP는 PNG와 메타데이터(256 KiB 응답 상한)를 함께 반환하고, REST는 메타데이터만 반환하며, CLI는 `--output`의 새 파일에만 저장합니다(기존 파일과 심볼릭 링크 덮어쓰기 거부, 2 MiB 상한).

**경로 수집** · `/api/crawl`은 같은 사이트의 `url_prefix` 안에서 동작하며 기본 범위는 `start_url`입니다. `max_pages`는 1~50, `max_depth`는 0~5입니다. 포함·제외 목록은 각각 1~16개이며 항목은 `/`로 시작하는 최대 512자의 경로입니다. 대소문자를 구분하며 해당 경로와 하위 경로에 적용합니다. 제외가 우선입니다. 예를 들어 `/docs`는 `/docs/api`를 포함하고 `/docs-old`를 포함하지 않습니다. URL 쿼리는 비교에서 뺍니다.

시작 페이지가 범위 밖이면 페이지를 읽지 않습니다. 깊이가 양수일 때 사이트맵에서 범위 안의 후보를 찾을 수 있습니다. `/robots.txt`와 명시적으로 제외하지 않은 `/sitemap.xml`은 범위 밖에서도 확인할 수 있습니다. 하위 사이트맵과 리디렉션에는 범위를 적용합니다. 보관된 추출문은 결과의 `url`과 `content_sha256`을 사용해 `read_archive`에서 대조하세요.

## 그림과 PDF 대조

```text
local-crawler scrape https://example.org/guide --include-source-images
local-crawler parse https://example.org/scan.pdf --allow-visual-only
local-crawler read-pdf-page URL --capture-sha256 ORIGINAL --acquisition-sha256 RECORD --page-number 2
```

- **내장 PNG** · 정적 HTML의 그림을 확인하려면 `scrape_url(include_source_images=True)`를 요청하고 `read_source_image_hint`를 따르세요. 원본 저장 설정이 허용할 때 원본이 빠진 캐시를 한 번 다시 취득할 수 있습니다. `read_source_image`는 저장된 그림을 열며 추가 다운로드를 하지 않습니다. 별도 이미지 주소나 페이지 전체의 스크린샷은 지원하지 않습니다.
- **보관 PDF** · `read_pdf_page_hint.arguments`의 URL, 원본 해시 `capture_sha256`과 취득 기록 해시 `acquisition_sha256`을 그대로 두고 `page_number`만 1부터 지정하세요. `read_pdf_page`는 저장한 파일과 취득 기록을 렌더링 전후에 대조합니다. 이전 취득 시각이 맞지 않거나 원본이 교체됐거나 지원 범위를 벗어나면 열람을 거절할 수 있습니다. 원본을 새로 다운로드하지 않습니다.
- **스캔한 PDF** · [글자 인식(OCR)](../README.md#스캔-문서와-이미지의-글자-인식ocr)을 설치했다면 `parse_document`가 글자 정보 없는 쪽을 읽습니다. 결과의 `ocr`에서 인식한 쪽과 읽지 못한 쪽을 확인하세요. 인식한 숫자와 글자는 틀릴 수 있으므로 아래 방법으로 원본 쪽을 열어 대조합니다.
- **텍스트를 얻지 못한 PDF** · 공개 PDF URL과 원본 보관이 필요합니다. `parse_document(url_or_path=…, allow_visual_only=True)` 또는 `/api/document`의 같은 옵션을 선택합니다. 선택한 쪽에서 텍스트를 추출하지 못해도 `status=visual_only`, `extraction_status=pdf_no_extracted_text`와 쪽 확인 힌트를 받을 수 있습니다. 전체 파일을 저장할 수 있으므로 보관 범위를 확인하세요. 원문을 다시 취득하면 예전 힌트는 무효가 될 수 있습니다. 기존 본문을 빈 추출문으로 덮지 않습니다.
- **호환성** · 처음으로 무텍스트 원본을 별도 저장하면 `archive_pdf_visual` 테이블이 생깁니다. 일반 검색 색인과 본문 캐시에서는 제외합니다. [여러 PC가 공유할 때](AUTOMATIC_ARCHIVE.md)는 이 기능을 쓰기 전에 모두 갱신하세요. 구버전은 새 백업과 동기화 자료를 거부할 수 있습니다.
- **그림 전달** · MCP만 PNG를 전달합니다. 인증 REST `/api/archive/pdf-page`, `/api/archive/source-image`와 PDF 확인 CLI는 메타데이터만 반환합니다. 화면 대조나 글자 인식 완료를 의미하지 않으며 자동 인용 보류를 유지합니다. PDF는 `CRAWLER_MAX_DOCUMENT_MB`와 50 MiB 중 작은 값, 3,000쪽, 긴 변 1,800픽셀, PNG 176 KiB, MCP 응답 256 KiB 이내입니다. 별도 PDFium 프로세스의 제한 시간은 12초입니다. 암호화·양식 PDF는 지원하지 않습니다.

[실행 계획](plans/FIRECRAWL_REPLACEMENT_20261216.md) · [고정 지문과 공개 표본의 검사 결과](benchmarks/PUBLIC_READING.md) · [검색 설정과 외부 전송](WEB_SEARCH.md)
