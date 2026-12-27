# 공개 웹 검색

## 질문에 맞는 도구

- 공개 웹의 개방형 질문은 `research_web` 한 번으로 시작합니다. 게임·서브컬처·대중문화·예술·역사·교육·기술·정책 등에서 후보를 찾고, 그중 선택한 공개 페이지를 읽어 관련 구간과 출처를 반환합니다. `category=all`과 기본 웹 발견에는 등록 사이트 목록이 필요 없습니다.
- 여러 질문 중 근거를 찾지 못한 부분을 다시 검색하려면 [`deep_research`](../README.md#여러-자료를-대조하는-심층-조사)를 쓰세요. 이 도구는 보관한 원문에서 다시 확인한 구간과 출처를 제공합니다. 아래 `research_web`의 설정·응답과 구분하세요.
- 이미 알고 있는 공개 URL의 본문은 `scrape_url`로 읽습니다. 질문 없이 1~5개의 지정 페이지를 읽을 때는 `batch_scrape`를 사용합니다. 여러 URL을 이미 골랐다면 `research_web(urls=[…])`에 넘겨 질문과 관련된 구간을 찾습니다. 사이트 안에서 탐색하려면 `root_url` 또는 `map_docs`와 `query_docs`를 사용합니다.
- 학술 논문은 `search_literature`로 찾고 필요하면 `resolve_paper`와 `read_paper`를 사용합니다. 제목과 초록을 확보한 상태와 논문 본문을 읽은 상태를 구별합니다.
- ‘운동’의 뜻이 앞 대화에서 정해졌다면 그 단서를 유지합니다. 예를 들어 사회운동을 찾을 때 `query="운동"`, `context="시민운동·집단행동"`, `must_include=["사회 운동"]`, `exclude_terms=["헬스장"]`처럼 줄 수 있습니다. `context`에는 원하는 뜻을, `must_include`에는 원문에서 꼭 확인할 개념을, `exclude_terms`에는 빼려는 뜻을 넣습니다. 영화·장소처럼 자료의 대상 유형이 알려졌다면 `entity_type`도 쓸 수 있습니다.

## 발견과 원문 읽기

`search_web`는 후보 메타데이터를 반환합니다. `research_web`의 `discovery.attempts`, `discovery.provider_chain`, `discovery.fallback_used`, `discovery.completeness`로 실제 시도와 범위를 확인합니다. 실제 전송한 검색어는 `routing.provider_queries`에 표시됩니다. 검색이 정상 완료되어 후보가 없을 때와, 공급자 오류·요청 제한·시간 한도 때문에 후보를 확보하지 못했을 때를 구별합니다. `partial`이면 반환된 자료와 함께 실패한 경로를 확인하세요. `needs_query_refinement`이면 뜻을 유지하며 질의를 다듬거나 알고 있는 URL·사이트 범위를 넘깁니다. `intent_diagnostics.caller_handoff.recovery`가 있으면 표시된 복구 경로와 재시도 간격을 참고하세요. `category`나 `domains`로 범위를 좁힌 웹 발견이 `no_results`로 끝나면 `caller_handoff.next_if_needed`가 범위를 푼 `research_web` 한 번을 제안합니다. 사용자가 그 범위를 직접 요청했다면 범위를 유지하고 한계를 밝히세요.

### 받은 근거로 답할 수 있는지 판단하기

먼저 `status`와 `intent_diagnostics.caller_handoff.action_hint`를 보고, 실제로 받은 `sections`를 해당 `pages`와 맞춰 보세요. 같은 기관·대상·학년도·판본인지, 표의 단위와 예외 조건이 빠지지 않았는지도 살핍니다. 예를 들어 안내문을 게시한 해와 모집 대상 학년도는 다를 수 있습니다.

- 원문 구간이 질문에 충분히 답하면 그 자리에서 마칩니다. 주장마다 확인한 구간의 출처 URL과 관련 날짜를 붙이고, 적용일·발표일·취득 시각을 구분하세요. 추론은 추론이라고 밝힙니다.
- `evidence_kind`에서 작성 본문, 제한된 본문, 구조화된 원기록과 메타데이터를 구분합니다. 공식 기록의 필드가 뒷받침하는 범위만 말하세요. 후보 제목이나 요약만 받은 경우에는 원문을 읽었다고 쓰지 않습니다. 저장했더라도 이번 답변에 전달되지 않은 내용, 인용 보류 자료와 미검증 발췌로 주장을 뒷받침할 수 없습니다.
- 근거가 부족하면 판단을 바꿀 수 있는 다음 한 단계만 고릅니다. 대상이 모호하면 확인 질문을 하고, 알고 있는 공개 주소는 직접 읽습니다. 이미 보관한 구간은 아래 방법으로 다시 엽니다. 같은 인자를 반복하지 마세요. 더 읽을 수 없으면 차단·미열람·생략 등 답에 영향을 주는 한계를 밝힙니다.

### 읽기 실패 시 다음 후보 시도

`max_pages`는 1~5개로 기본 3개입니다. 데스크톱에서 읽기 시도 한도를 비워 두거나 `max_read_attempts`를 생략하면 실패한 시도도 이 한도에 포함됩니다. **사용자가 추가 읽기를 허용한 경우에만** 같은 후보군에서 `max_pages` 이상, 그 두 배 이하로 시도 한도를 지정하세요. 예를 들어 CLI의 `--max-pages 3 --max-read-attempts 6`은 최대 6번 시도해 3개까지 확보합니다. 질문의 뜻을 먼저 확인해야 할 때는 확보할 페이지를 최대 2개로 줄입니다. 이 읽기 설정은 검색 공급자를 바꾸는 `fallback`과는 별개이며 시간·요청·다운로드 한도는 늘어나지 않습니다.

`limits.candidate_reads`는 시도 횟수이고 `limits.pages_read`는 캐시를 포함해 확보한 페이지 수입니다. 시도 한도를 지정했다면 `read_recovery.stop_reason`에서 중단 이유를 확인하세요. 구조화된 원기록(`records_read`)과 검색 제목·요약, 페이지 본문은 구분해서 사용합니다.

### 저장한 구간 다시 열기

데스크톱에서 **보관 구간 다시 읽기**가 보이면 같은 판본의 문장을 대조하세요. **미확인 조각 다시 읽기**로 연 내용은 여전히 확인할 단서입니다. 버튼이 안 보일 때는 응답의 `read_archive_hint`와 보관 상태를 확인하세요. 본문이 화면에 보여도 저장이 성공했다고 단정할 수 없습니다.

저장한 구간의 `read_archive_hint`를 인자 그대로 `read_archive`에 넘기세요. `offset`은 `char_range`의 시작 문자 위치입니다. `max_chars`는 최소 100이므로 짧은 구간은 앞에서 해당 길이만큼 비교합니다. 예를 들어 `[648, 703)` 구간은 648에서 시작해 처음 55자를 확인합니다. 짧게 잘려 돌아오면 같은 해시를 유지한 채 `next_offset`부터 부족한 범위만 더 읽습니다.

`expected_content_sha256`은 보관한 Markdown **전체**를 UTF-8로 인코딩한 SHA-256입니다. 원본 바이트 해시와 구간 해시는 따로 확인하세요. 보관본이 교체돼 요청이 거절되면 해시를 빼고 재시도해 예전 인용과 연결하지 마세요. 새 판본은 새 근거로 확인합니다. 구간을 다시 열어도 미검증 발췌의 의미나 원문 충실도가 자동으로 확인되지는 않습니다.

문서 처음부터 확인할 때는 `pages[].read_archive_hint`를 그대로 `read_archive`에 넘기세요. 새 페이지 힌트는 `url`, `offset=0`, `expected_content_sha256`을 담습니다. 이전 응답의 URL과 위치만으로도 현재 저장본을 열 수 있지만 판본은 확인할 수 없습니다. 이전 판본을 대조하려면 해당 응답의 `pages[].content_sha256`을 `expected_content_sha256`으로 함께 보내세요. 이 값을 모르면 같은 판본이라고 판단하지 마세요.

이어 읽을 때는 `continue.reader`가 `read_archive`인지 확인하세요. 이때 `read_archive`에는 `url`, `offset`, `expected_content_sha256`만 넘깁니다.

- 구간 안의 `continue`는 구간 직후(예시에서는 703)부터 읽도록 세 값을 함께 줍니다. 본문 끝에는 이어 읽을 내용이 없습니다.
- 최상위 `continue`는 선택이나 응답 크기 제한으로 빠진 부분을 가리킵니다. 이때는 `continue`의 URL과 위치에 `intent_diagnostics.caller_handoff.continue_content_sha256`을 `expected_content_sha256`으로 붙이세요.

저장하지 않았거나 추출본이 달라졌다면 URL과 위치만으로 보관함을 열지 마세요. 이전 기준으로 추출한 HTML에 `extraction_status=visibility_unknown`과 `quote_eligible=false`가 표시되면 해시가 일치해도 인용을 보류하고 원본에서 공개 범위와 문자셋을 확인하세요.

### 인용 전 확인

후보가 있어도 원문을 못 읽었거나 읽은 원문에서 질문에 맞는 구간을 찾지 못할 수 있습니다. 후보의 제목·URL, 미열람 자료, `unverified_excerpts`는 확인할 단서입니다. 인용할 때는 읽은 `sections`가 질문에 답하는지 확인하고, URL·취득 시각·구간 위치·출처 해시·부분 추출 표시를 살핍니다. 자료에 나온 주장 자체의 진위는 그 주장에 맞는 추가 근거로 확인합니다.

텍스트를 추출할 수 있는 PDF도 `research_web`와 `query_docs`에서는 자동 구간과 발췌를 보류합니다. `research_web`가 PDF로 확인한 후보는 검색 스니펫도 보류합니다. `search_archive`는 일치한 PDF의 주소를 보여 주고 본문 발췌는 보류합니다. `read_document_hint`의 주소를 `parse_document`에 넘기거나 `scrape_url`로 공개 URL을 읽고, 보관한 자료는 `read_archive`로 이어 읽을 수 있습니다. `read_pdf_page_hint.arguments`를 MCP `read_pdf_page`에 넘기고 필요한 쪽 번호를 지정합니다. 추출 텍스트의 문장 순서·부정어·표·수식은 인용 전에 렌더링된 원본 페이지와 대조하세요. 받은 `sections`나 다른 이어 읽기 단서가 없고 보류된 PDF가 있으면 `caller_handoff.next_if_needed`가 `parse_document`와 해당 `pages[i].read_document_hint`를 가리킵니다.

그림이 답에 필요하고 `visual_unread`가 표시되면 `read_source_image_hint`의 URL·원본 해시·자산 ID를 MCP `read_source_image`에 넘기세요. 현재 보관된 공개 정적 HTML에서 검증할 수 있는 내장 PNG 한 장을 전달합니다. 새로 다운로드하지 않으며 인증 REST `/api/archive/source-image`는 메타데이터만 반환합니다. 픽셀 전달 여부와 그림의 내용을 실제로 읽었는지는 따로 확인하세요. 그림을 확인할 예정이라면 `scrape_url`에 `include_source_images=True`를 지정하세요. 기본 저장 방식으로 수집한 페이지에 원본이 없으면 원본 보관 설정에 따라 `research_web`가 한 번 다시 취득할 수 있습니다.

`search_web.attempts`와 `research_web.discovery.attempts`의 `candidate_counts`는 확인한 행·상대주소·기타 무효·도메인 제외·중복을 구분합니다. `examined=0`인 정상 빈 결과와 `invalid_response`, `ambiguous_empty_or_error`를 구분하세요. 집계할 수 없는 응답에는 집계가 없습니다. 주소를 임의로 복원하지 마세요. 독립적으로 아는 공개 주소가 있으면 그 페이지나 사이트에서 한 번 확인하세요. [열람과 보류 기준](PUBLIC_READING.md)을 참고하세요.

## 한국어 자료 찾기

한글이 들어 있는 질문은 평소처럼 입력하세요. 영어 이름·코드만 넣고 한국어 자료를 찾을 때는 `language="ko"`를 지정합니다. 기본 Lite 검색은 별도 가입이나 키 없이 사용할 수 있습니다. 외부 검색 서비스에 검색어를 보내므로 공개해도 되는 말만 입력하세요. [웹 앱 사용법](WEB_APP.md#웹-탐구에서-읽기-횟수와-구간-선택)과 [공개 표본 결과](benchmarks/KOREAN_SEARCH.md)도 참고하세요.

```powershell
python -m local_crawler web "GitHub Pages" --language ko --limit 5
python -m local_crawler research-web "국립국어원에서 설명하는 며칠의 표기" --domains korean.go.kr --max-pages 2 --no-archive
```

첫 명령은 후보만 찾습니다. 둘째 명령은 지정한 사이트와 하위 도메인에서 최대 두 페이지를 읽고 새 보관 기록을 남기지 않습니다. 설치된 실행 파일을 쓸 때는 `python -m local_crawler`를 `local-crawler`로 바꾸면 됩니다. 실행 폴더의 설정을 먼저 확인하세요. 키가 있다면 아래의 선택형 서비스가 작동할 수 있습니다.

- MCP·REST의 `search_web`와 `research_web`에서 모두 `language`를 생략하거나 `ko`, `ko-KR`처럼 지정할 수 있습니다. 일반 웹 검색은 원래 질문과 실제 검색어의 한글을 살핍니다. 따옴표 안의 한글 예시나 `site:` 뒤의 한글 도메인만으로는 자동 선택하지 않습니다. 다른 언어를 지정하면 한국어 우선 설정을 끕니다. 질문 번역이나 결과 언어 필터는 적용하지 않습니다.
- 한국어로 `government` 또는 `university`를 선택하면 기존 검색 대상에 각각 `go.kr`, `ac.kr`을 더합니다. [한국인터넷정보센터의 도메인 구분](https://www.krnic.or.kr/jsp/resources/domainInfo/krDomainInfo.jsp)을 참고한 검색어 단서입니다. 특정 기관 안에서만 찾으려면 `domains`를 직접 지정하세요. 이때는 분야별 기본 도메인을 대체하고, 검색 결과의 주소도 다시 걸러 냅니다.
- 일반 한국어 검색에서 같은 호스트가 앞자리를 채우면 DDGS가 돌려준 다른 사이트를 먼저 보여 줄 수 있습니다. `provider_local_rank`가 원래 순위입니다. `research_web`은 같은 제목과 경로의 모바일·PC 후보가 겹치면 관련 있는 다른 사이트를 먼저 읽을 수 있습니다. 미룬 주소도 후보로 남습니다. 같은 본문이라는 판정은 하지 않습니다.
- `search_web`의 `attempts`, `research_web`의 `discovery.attempts`에서 시도별 `request_dispatched`, `outcome`, `provider_metadata`를 함께 보세요. DDGS에는 모든 언어에서 `configured_backend="yahoo,startpage,wikipedia"`를 지정합니다. 나머지 엔진은 프로그램의 요청을 거절하거나 응답하지 않아 검색 전체가 시간 제한에 걸리곤 했습니다. 한국어 설정은 `backend="korean_ordered"`와 `configured_region="kr-ko"`로, 다른 언어는 `backend="ordered"`로 기록합니다. 여러 엔진이 작동할 수 있고 지역 설정을 반영하지 않는 엔진도 있습니다. 이미 연결한 SearXNG에는 [검색 API](https://docs.searxng.org/dev/search_api.html)의 `language=ko`를 보내고 `configured_language="ko"`를 기록합니다.
- `yahoo_temporary_error`는 서비스의 일시 오류 안내를 확인한 경우입니다. `yahoo_section_candidates`는 언어와 관계없이 같은 응답에서 추가 형식을 읽어 얻은 필터 전 개수이고, `host_diversified`는 실제로 호스트 순서를 바꾼 경우에 기록합니다. 후보 수나 언어 설정만으로 본문이 질문에 답하는지는 알 수 없습니다.

### 기관을 지목한 질문

기관 이름과 확인할 대상을 함께 적으세요. 예를 들어 `국립중앙박물관 수요일 야간 개장 관람시간`처럼 물으면, 전체 웹 후보 안에서 기관과 주제가 함께 드러나는 자료를 앞에서 검토합니다. 검색 시도에 `provider_metadata.named_source_reordered=true`가 있으면 이 기준으로 순서가 바뀌었다는 뜻입니다. 특정 사이트만 허용하려면 `domains`를 명시하세요.

- `candidates`에서 읽기 시도 여부를, `pages`와 `failed_urls`에서 취득 여부를 확인하세요. 사이트 이름이나 주소만으로 발행 기관과 본문 내용을 확정하지 않습니다.
- 작품과 작가를 함께 물었는데 읽은 소장품의 제목이 분명히 다르면 `record_title_mismatch`로 구간을 보류합니다. 다른 URL에서 `content_sha256`이 같은 구간을 얻었다면 독립적인 두 출처로 세지 마세요.
- 표를 읽은 경우 `table_evidence.context`에서 행·열 이름, 단위와 주석도 확인하세요. 연혁 한 행에 여러 날짜가 나오면 해당 사건을 명시한 문장과 날짜를 함께 대조하세요. `weak` 표시는 추가 확인이 필요하다는 뜻입니다.
- 첫 자료가 불충분하면 `intent_diagnostics.caller_handoff.action_hint`가 같은 사이트의 다른 표를 한 번 읽도록 제안할 수 있습니다. 실제 호출 전까지 그 후보는 미열람 상태입니다. [실제 검색과 읽기 결과](benchmarks/KOREAN_SOURCE_READING.md)에서 첫 호출과 별도 확인의 차이를 볼 수 있습니다.

### 한국어 원문을 그대로 인용할 때

예를 들어 “2기 신청자는 몇 명인가요?”라면 표에서 ‘2기’ 행과 ‘신청자’ 열이 만나는 값이 맞는지, 단위가 명인지, 비고에 제외 대상이 있는지 확인하세요. 옆 열의 모집 정원은 신청자 수로 인용할 수 없습니다. 같은 기수의 정정 공지가 있으면 무엇이 바뀌었는지 보여 주는 문장까지 함께 읽으세요.

하나의 사실을 지정해 인용을 요청하면 원문의 명시적인 충돌을 검사합니다. 작품의 창작자·역할과 제목, 행사의 요일·시각·장소, 표의 연도·항목·단위·수치와 확정 상태를 함께 봅니다. 분명한 충돌은 `rejected_pages`의 사유와 `intent_diagnostics.caller_handoff.reasons`에서 확인할 수 있습니다. 예컨대 `table_value_mismatch`는 지목한 행에 다른 수치가 있다는 뜻입니다. 이때도 읽은 페이지의 정보는 남습니다.

반대 내용이 `weak` 구간에 남을 수 있습니다. `status=ok`여도 `intent_diagnostics.caller_handoff.evidence_counts`에서 `source_passages`가 0이고 `weak_sections`만 있다면 그 단서만으로 답을 확정하지 마세요. 본문 구간이 있어도 실제로 받은 `sections`에 해당 수치와 조건이 함께 있는지 확인하세요. 게시판의 질문과 답변도 작성자를 구별해야 합니다. 확인하기 어려우면 무엇이 부족한지 밝히세요. [처음 보는 문항에서의 결과](benchmarks/CRAWLER_RELIABILITY.md)를 함께 참고하세요.

## 공급자와 데이터 전송

| 경로 | 활성 조건과 전송 범위 |
| --- | --- |
| DDGS | Lite의 일반 웹 발견에서 기본 `on`입니다. 후보를 찾기 위해 DDGS로 Yahoo·Startpage·Wikipedia에 유효 검색어를 보내며, 한국어 우선일 때 지역 힌트를 더합니다. |
| SearXNG | 운영자가 지정한 `SEARXNG_URL`의 `/search`로 유효 검색어와 검색 옵션을 보냅니다. 한국어 우선이면 언어 힌트를 포함합니다. 설정한 경우 Full에서 먼저 사용하고 Lite에서 보조 경로로 사용할 수 있습니다. |
| Naver 웹 검색 | 로컬 설정 `CRAWLER_NAVER_CLIENT_ID`와 `CRAWLER_NAVER_CLIENT_SECRET`이 모두 필요합니다. `openapi.naver.com/v1/search/webkr.json`, `X-Naver-Client-Id`·`X-Naver-Client-Secret`, `query`·`display`로 묻고 `items`를 읽습니다. |
| Kakao 웹 검색 | 로컬 설정 `CRAWLER_KAKAO_REST_API_KEY`가 필요합니다. `dapi.kakao.com/v2/search/web`, `Authorization`의 `KakaoAK` 방식, `query`·`size`로 묻고 `documents`를 읽습니다. |
| Brave 웹 검색 | 로컬 설정 `CRAWLER_BRAVE_SEARCH_API_KEY`가 필요합니다. `api.search.brave.com/res/v1/web/search`, `X-Subscription-Token`, `q`·`count`와 국가·언어로 묻고 `web.results`를 읽습니다. |
| OpenAI Responses 웹 검색 | `CRAWLER_OPENAI_WEB_SEARCH=on`과 기존 `OPENAI_API_KEY`가 있어야 사용할 수 있습니다. 고정된 `https://api.openai.com/v1/responses`에 유효 검색어와 선택적 긍정 맥락·언어를 보냅니다. 로컬 파일·보관함·수집한 원문은 이 호출의 전송 범위에서 제외합니다. 구조화된 검색 출처와 URL 인용을 정규화된 주소로 합치고 인용에 등장한 후보를 먼저 둡니다. `provider_return_order`와 `provider_citation_order`는 각각 원래 URL을 중복 제거한 목록(검색 출처 다음에 새 인용 URL을 추가)과 구조화된 인용 목록에서의 위치입니다. 최종 후보 순위는 달라질 수 있습니다. 모델이 생성한 답변 문장은 근거에 포함하지 않습니다. |
| OpenAI Decisions 의미 재순위 | `research_web`에서 `CRAWLER_DECISIONS_API=auto`(기본값) 또는 `on`과 키가 있으면 사용할 수 있습니다. 설정된 `CRAWLER_DECISIONS_BASE_URL` 아래 `/decisions`로 질의와 의도 단서, 후보 제목·URL·스니펫, 크기를 제한한 원문 미리보기와 구간 발췌를 단계별로 보낼 수 있습니다. `decision_api`에서 실제 사용과 폴백을 확인합니다. |

**Naver·Kakao·Brave**의 주소와 요청·응답 형식은 2026년 12월 27일에 공식 문서와 대조했습니다. 실제 키로 호출해 보지는 않았습니다. 호출 제한·이용 약관·요금은 각 서비스의 안내를 확인하세요. 각 인증값은 해당 서비스의 고정 HTTPS 주소로만 보냅니다. 인증값을 질문에 붙이지 마세요. 인증값 설정만으로 기본 검색 경로에 참여할 수 있고, 검색어와 사이트 조건이 전송되며 호출마다 요금이 발생할 수 있습니다.

기본 전환 방식에서는 Lite의 DDGS 또는 Full의 SearXNG 다음에 설정된 Naver, Kakao, Brave를 차례로 시도할 수 있습니다. 병렬 검색은 처음부터 여러 곳에 질문을 보낼 수 있습니다. 검색 한 번을 실제 전송 한 건으로 계산하지 마세요. `deep_research`의 `max_usd`에는 검색료가 들어가지 않습니다. 이 도구에서 `urls`를 지정하고 모델을 쓰지 않거나 `only_urls=true`를 함께 지정하면 검색 서비스로 질문을 보내지 않습니다. 모델 사용을 허용했다면 지정 주소에서 읽은 인용 후보와 질문은 해당 모델의 입력이 될 수 있습니다.

Wikipedia는 DDGS가 함께 묻는 엔진 가운데 하나이며, 별도 자동 발견 공급자로 추가하지 않았습니다. 공개 Wikipedia 문서가 웹 검색 후보로 잡히거나 직접 URL로 주어지면, 다른 공개 원문처럼 수집 보호를 적용해 해당 URL을 읽습니다. `research_web`로 직접 URL이나 사이트 범위에서 원문을 읽을 때도 조건을 충족하면 Decisions 재순위가 작동할 수 있습니다.

DDGS는 내부에서 여러 검색 엔진을 시도할 수 있습니다. DDGS가 빈 결과와 오류를 구별할 수 없는 신호를 내면 `ambiguous_empty_or_error`로 보고합니다. `CRAWLER_DDGS_SEARCH`는 일반 웹 발견 설정입니다. 뉴스 검색의 DDGS 경로는 별도입니다.

## 설정 예시

기본 설정에서는 기존 OpenAI 키가 있어도 **Responses 웹 검색은 꺼져 있습니다**. Decisions는 별도 `auto` 설정을 따릅니다. 아래 예시는 DDGS를 끄고 기존 키로 Responses 검색을 사용합니다. 의미 재순위에는 어휘·구문 단서를 사용합니다. 운영 적용 전에 검증된 설치판을 사용하고 해당 프로젝트 설정을 확인하세요.

```dotenv
CRAWLER_DDGS_SEARCH=off
CRAWLER_OPENAI_WEB_SEARCH=on
CRAWLER_OPENAI_WEB_SEARCH_MODEL=gpt-6-luna
CRAWLER_OPENAI_WEB_SEARCH_DAILY_CAP=200
CRAWLER_OPENAI_WEB_SEARCH_TIMEOUT=20
CRAWLER_WEB_SEARCH_POLICY=fallback
CRAWLER_DECISIONS_API=off
```

`OPENAI_API_KEY`는 기존 자격증명을 사용합니다. 위 예시로 OpenAI만 쓰는 발견을 구성하려면 `SEARXNG_URL`과 위의 Naver·Kakao·Brave 인증 설정도 비워 둡니다. `search_web`의 웹 후보 발견에도 같은 공급자 설정이 적용됩니다. 기본 `fallback`은 필요할 때 다음 공급자를 시도하며 `parallel`은 구성된 공급자의 병렬 경로를 선택합니다. 기본 `doctor`와 데스크톱 상태 카드에서 모드와 활성 여부를 확인할 수 있습니다. 이 표시는 설정 상태이며 실제 호출 결과는 발견 시도 기록에서 확인합니다.

선택형 Responses 검색의 `gpt-6-luna` 요청은 `reasoning.effort=none`을 명시합니다. 다른 모델을 지정하면 해당 모델의 기본 추론 설정을 따릅니다.

Responses 웹 검색에는 API 검색 호출료와 모델 토큰 요금이 적용될 수 있습니다. 별도로 활성화된 Decisions 재순위에도 API 비용이 발생할 수 있습니다. 추정 비용은 실제 청구액과 다를 수 있습니다. 일일 상한은 같은 키·모델에 대한 프로세스 내 UTC일별 Responses 요청 수를 제한하며, 실패하거나 취소된 실제 전송 시도도 셉니다. 프로세스를 다시 시작하면 이 카운터가 초기화됩니다. Responses 요청의 `store=false`와 API 제공자의 데이터 보존 정책은 각각 적용됩니다. [API 요금](https://developers.openai.com/api/docs/pricing), [API 데이터 보존](https://developers.openai.com/api/docs/guides/your-data#web-search)

## GPT 지시문

새로 설정할 때는 [v2](#v2)를 권장합니다. 두 버전 모두 첫 도구 선택을 안내합니다. 별도 지시 없이 실제 호스트에서 어떤 도구를 먼저 고르는지는 독립적으로 확인해야 합니다.

### v1

이전 실험을 재현할 때 쓰는 원문입니다. UTF-8 762바이트, SHA-256 `d06fbfc6653b59c30e3c59bc7372d9002fe57e88c9813156b1e455dd94b377b2`입니다.

```text
For an open-ended public-web research question, start with one research_web call. Use scrape_url to read a known public URL and search_literature to find scholarly papers, then resolve_paper or read_paper as needed. Preserve the intended meaning and use context, must_include, exclude_terms, or entity_type when they clarify the query. Inspect the returned status, discovery.attempts, and caller_handoff, then follow recovery guidance where useful. Distinguish search metadata, unread candidates, and unverified excerpts from checked source passages. Cite only evidence you have read and checked against the question, with its source URL. Follow a visual_unread read_source_image hint only when the image matters. State any gaps or limits that affect the answer.
```

### v2

읽기 재시도와 인용 확인까지 안내하는 지시문입니다. UTF-8 969바이트, SHA-256 `2ef673516e05a9fad8c829fc37220835a2c1c5d742f0b0d4fa857e652e61cd94`입니다. 두 버전 모두 코드 블록 안의 한 줄만 사용하며 마지막 줄바꿈을 제외합니다.

```text
Start open web research with one research_web call. Use scrape_url for a known URL and search_literature for papers. Preserve context, target, year and edition. Increase max_read_attempts only with explicit user permission. Check status and intent_diagnostics.caller_handoff.action_hint. Match the returned sections to the question, conditions and exceptions. Distinguish article text, structured records and search metadata. Never cite unread sources, unverified excerpts or withheld material as evidence. If the evidence suffices, answer now. Otherwise take one targeted next step, clarify the question or state the limit. Avoid repeating an unchanged call. Recheck a saved section with its exact read_archive_hint. Use continue for new text and read_source_image only for essential visuals. Cite only what you received and checked. Give the source URL and relevant date for each claim. Label inferences and disclose material gaps, failed access and partial coverage.
```
