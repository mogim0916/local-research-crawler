# Firecrawl에서 로컬 크롤러로 옮기기

먼저 자주 쓰는 한 가지 작업을 골라 공개 자료로 시험하세요. 상태 코드와 검색 건수만으로는 본문을 제대로 읽었는지 알 수 없습니다. 결과의 출처·경고·누락 사유를 보고 인용할 대목은 원문과 대조하세요.

## 설치와 연결

Python 3.11~3.13의 가상 환경에서 저장소 루트로 이동합니다. 아래 명령은 한 줄씩 실행하세요.

```text
python -m pip install -e "."
local-crawler migration-check
local-crawler --transport stdio
```

- MCP 클라이언트에서 명령을 `local-crawler`, 인수를 `--project-dir 프로젝트폴더 --transport stdio`로 지정하면 클라이언트가 프로세스를 시작합니다. stdio에는 키가 필요 없습니다. `--project-dir`은 항상 하위 명령 앞에 둡니다. 생략하면 현재 폴더의 설정을 씁니다.
- SDK나 HTTP로 연결하려면 프로젝트의 `.env`에 직접 만든 무작위 `MCP_BEARER_TOKEN`을 설정하세요. 예시 문자열을 피하고 공백 없는 ASCII 32자 이상을 씁니다. 서버를 `local-crawler --transport http --host 127.0.0.1 --port 8765`로 실행합니다. HTTP MCP는 `http://127.0.0.1:8765/mcp/`, API는 같은 서버의 `/v2/...`입니다. 둘 다 `Authorization: Bearer <로컬 토큰>`이 필요하며 브라우저의 Origin이 있는 요청은 거부합니다.
- SDK는 별도 클라이언트 환경에 있어도 됩니다. 다음 예시는 그 환경에 **같은 로컬 토큰**을 주입한 경우입니다. 서버의 `.env`가 클라이언트에 자동으로 전달되지는 않습니다. `api_url`에는 `/v2`를 붙이지 마세요. 주소와 키를 둘 다 명시해 기본 클라우드 주소나 기존 키를 쓰지 않도록 합니다.

```python
import os
from firecrawl.v2 import FirecrawlClient

client = FirecrawlClient(api_url="http://127.0.0.1:8765",
                         api_key=os.environ["MCP_BEARER_TOKEN"], max_retries=0)
page = client.scrape("https://example.org/", formats=["markdown", "links"], max_age=0)
```

`migration-check`는 설치된 서버 코드에서 임시 프로젝트로 얻은 MCP 이름과 HTTP 메서드·경로를 필수 목록과 대조합니다. 필수 항목 누락, 등록 확인 실패, 지원 범위 밖의 Python 또는 필수 모듈 탐색 실패는 종료 코드 1입니다. `missing: null`은 확인 실패입니다. 성공은 0이며 HTTP를 쓴다면 `configuration.http_token_ready`도 보세요. SDK 버전은 **이 명령을 실행한 환경**에서 읽을 수 있는 배포판 정보입니다. 선택 패키지와 인증 설정은 따로 안내합니다. 서버에 접속하거나 SDK·브라우저·OCR을 실행하지 않으며, 검색 성공이나 전체 호환성을 보증하지 않습니다.

## 작업별 대응표

Python 열은 설치된 SDK의 `firecrawl/v2/client.py`와 `methods/`, `utils/`, `watcher.py`를 로컬 라우터와 소스 수준에서 대조했습니다. 아래 경로에는 모두 `/v2`를 붙입니다. Firecrawl MCP 이름은 기존 설정에서 찾을 예시이며 원격 도구 목록과 외부 CLI는 검증하지 않았습니다. 로컬 MCP에서는 도구 이름과 인수를 함께 바꾸세요.

| 기존 MCP 이름 예시 | 로컬 MCP | Python SDK 메서드와 HTTP 경로 |
|---|---|---|
| `firecrawl_scrape` | `scrape_url`, 화면 캡처는 `capture_page` | `scrape` → POST `/scrape` |
| `firecrawl_search` | 후보는 `search_web`, 질문과 본문은 `research_web` | `search` → POST `/search` |
| `firecrawl_map` | `map_docs`, 연결 자료는 `discover_resources` | `map` → POST `/map` |
| `firecrawl_crawl`, `firecrawl_check_crawl_status` | `start_crawl`, `crawl_status`, `cancel_crawl`, `list_crawl_jobs` | `crawl` 또는 `start_crawl` → POST `/crawl`, `get_active_crawls` → GET `/crawl/active` |
| `firecrawl_batch_scrape` | 정적 1~5개는 `batch_scrape`, 긴 목록은 `start_crawl(urls=...)` | `batch_scrape` 또는 `start_batch_scrape` → POST `/batch/scrape` |
| `firecrawl_extract` | `extract_data` | `extract` 또는 `start_extract` → POST `/extract`, `get_extract_status` → GET `/extract/{id}` |
| 문서 파일 | `parse_document` | `parse(file, filename=..., options=...)` → POST `/parse`, `get_parse_formats` → GET `/parse/formats` |
| `firecrawl_browser_create`, `firecrawl_browser_execute`, `firecrawl_browser_list`, `firecrawl_browser_delete` | `interact_page` | `browser`, `list_browsers` → POST·GET `/browser`, `browser_execute` → POST `/browser/{id}/execute`, `delete_browser` → DELETE `/browser/{id}` |
| `firecrawl_interact`, `firecrawl_interact_stop` | `interact_page` | `interact`, `stop_interaction` → POST·DELETE `/scrape/{id}/interact` |
| 변경 확인 | `manage_monitors` | `create_monitor`, `list_monitors` → POST·GET `/monitor`, `get_monitor`, `update_monitor`, `delete_monitor` → GET·PATCH·DELETE `/monitor/{id}` |
| `firecrawl_agent`, `firecrawl_agent_status` | 모델 사용을 허용한 `deep_research` | `agent`·`start_agent` → POST `/agent`, `get_agent_status`·`cancel_agent` → GET·DELETE `/agent/{id}`, `list_agents` → GET `/agent` |
| `firecrawl_deep_research` | [`deep_research`](../README.md#여러-자료를-대조하는-심층-조사) | 인증 REST POST `/api/deep-research`, 상태·취소는 GET·DELETE `/api/deep-research/{run_id}` |

- 크롤과 일괄 작업의 `start_...`는 작업 ID를 반환합니다. `get_crawl_status`·`get_batch_scrape_status`는 각 경로 뒤 `/{id}`에 GET, `cancel_crawl`·`cancel_batch_scrape`는 DELETE, `get_crawl_errors`·`get_batch_scrape_errors`는 `/{id}/errors`에 GET을 보냅니다. 다음 쪽은 응답의 `next`와 `get_crawl_status_page`·`get_batch_scrape_status_page`로 확인합니다. `crawl`의 `poll_interval`과 전체 대기 `timeout`, 요청별 `request_timeout`은 초 단위입니다. 일괄 작업의 전체 대기는 `wait_timeout`입니다.
- **크롤·일괄 작업의 이벤트 스트림**은 지원하지 않습니다. SDK `watcher`는 WebSocket을 먼저 시도하고 HTTP로 재조회할 수 있습니다. 로컬 크롤·일괄 경로는 HTTP 상태 조회용입니다. 진행 확인에는 위 조회 메서드를 제한된 간격과 대기 시간으로 쓰세요. 실시간 브라우저 화면 공유도 제공하지 않습니다.
- 예약 실행과 이력은 `run_monitor` → POST `/monitor/{id}/run`, `list_monitor_checks` → GET `/monitor/{id}/checks`, `get_monitor_check` → GET `/monitor/{id}/checks/{checkId}`입니다. `targets`는 공개 `scrape`·`crawl`만 받습니다. `schedule`의 기본 시간대는 API에서 UTC이며 `retention_days` → `retentionDays`는 1~365일입니다. 일반 서버가 켜져 있어야 자동 실행됩니다.
- `get_queue_status` → GET `/team/queue-status`는 로컬 작업 정보입니다. `get_credit_usage`·`get_token_usage` → GET `/team/credit-usage`·`/team/token-usage`는 0을 반환합니다. 실제 결제·모델 비용을 알려 주지 않습니다. 사용량 이력, `get_concurrency`, `crawl_params_preview`, 특화 검색 API 및 클라우드 프로필은 지원하지 않습니다.

## 자주 바꾸는 옵션

| Python SDK → 요청 본문 | 로컬 적용 범위 |
|---|---|
| `formats`, `only_main_content` → `onlyMainContent`, `include_tags`·`exclude_tags` → `includeTags`·`excludeTags` | 단일 페이지에서 `markdown`·`links`·`html`·`rawHtml`·`images`·`attributes`·`screenshot` 등을 요청합니다. 선택자는 일부만 지원합니다. `wait_for` → `waitFor`는 0~30,000ms 또는 CSS 선택자입니다. `mobile`, `include_frames` → `includeFrames`도 지원합니다. |
| `max_age` → `maxAge`, `store_in_cache` → `storeInCache` | 밀리초 단위이며 0이면 새로 읽습니다. 로컬 기본 2일, 최대 7일입니다. `storeInCache=false`는 단일 읽기와 검색에서 쓸 수 있습니다. 크롤·일괄 작업은 결과를 저장합니다. |
| `sources`, `include_domains`·`exclude_domains` → `includeDomains`·`excludeDomains`, `scrape_options` → `scrapeOptions` | 검색은 `web`만, 최대 20건입니다. `scrapeOptions`로 본문을 요청하세요. 검색 설명은 원문 확인이 필요합니다. 지도는 `search`, `sitemap`, `include_subdomains` → `includeSubdomains` 등을 씁니다. |
| `include_paths`·`exclude_paths` → `includePaths`·`excludePaths`, `max_discovery_depth` → `maxDiscoveryDepth`, `max_concurrency` → `maxConcurrency` | 크롤의 경로 필터는 정규식입니다. `sitemap`, `limit`, `delay`, `webhook`도 지원합니다. 읽기 옵션은 크롤에서 `scrapeOptions` 안에, 일괄 작업에서 `urls`와 같은 수준에 둡니다. 기존 작업에 `append_to_id`로 추가할 수 없습니다. |
| `parsers`, `formats` | `parse`는 multipart `file`과 JSON `options`로 보냅니다. PDF `mode`는 `auto`·`fast`·`ocr`, `maxPages`는 최대 300입니다. OCR은 선택 설치이며 `parsers: []`로 PDF 원본을 돌려받을 수 없습니다. |
| `urls`, `schema`, `prompt`, `show_sources` → `showSources` | 일반 추출은 공개 주소와 `/*` 경로를 합쳐 최대 100쪽입니다. 주소를 생략하거나 `enable_web_search=True`를 지정하면 아래 검색 추출을 사용합니다. 추출용 `scrapeOptions.formats`는 지원하지 않습니다. |

robots.txt, 공개 주소, 인증서 검사를 유지합니다. 임의 헤더·쿠키, 프록시 위치 지정, 접근 제한 우회는 지원하지 않습니다. 웹 검색어는 활성화한 검색 제공자에게, 웹훅은 지정한 외부 주소로 전송될 수 있습니다.

### 에이전트와 검색 추출

두 방식 모두 [모델 설정](../README.md#근거가-있는-값-추출하기)이 필요하며 질문과 공개 본문을 설정한 모델에 보냅니다. 주소를 생략하면 검색 서비스에도 질문이 전송될 수 있습니다.

```python
schema = {"type": "object", "properties": {"name": {"type": "string"}}}
job = client.start_agent(prompt="공식 행사 이름은?", urls=["https://example.org/"],
                         strict_constrain_to_urls=True, effort="low", schema=schema)
status = client.get_agent_status(job.id)
result = client.extract(urls=None, prompt="공식 행사 이름은?", schema=schema, show_sources=True)
```

- 에이전트는 `urls`의 주소부터 읽고 검색합니다. 지정한 주소만 읽으려면 `strictConstrainToURLs=true`를 사용하세요. `agent(...)`는 완료까지 기다립니다. 목록은 최신순 20건씩이며 다음 쪽은 `next`의 주소나 `list_agents(before=...)`로 봅니다. `before`는 유닉스 시각(밀리초)입니다.
- `effort`는 `low`(5쪽·3회 검색·90초·0.05달러), 기본 `medium`(10쪽·6회·180초·0.10달러), `high`(20쪽·10회·360초·0.30달러)입니다. `maxCredits`는 받아도 차감하지 않습니다. 모델과 검색 서비스 요금은 별도입니다. `model`을 지정해도 설정된 모델을 쓰고 응답에 실제 모델과 안내를 담습니다.
- 스키마가 있으면 `data`에 추출한 값이, 없으면 답변·주장·출처·남은 질문·엇갈린 내용이 들어갑니다. 원본 HTTP 응답의 `sources`와 `warning`도 확인하세요. SDK 4.63.0은 에이전트 취소 상태를 구분하지 않아 `failed`와 취소 사유로 돌려줍니다. 중단된 조사는 자동으로 재개하지 않습니다.
- `mode="chat"`, `threadId`, `exchange`, `location`, `threatProtection`, `zeroDataRetention=true`, 에이전트 `webhook`은 400으로 거절합니다. 추적·스냅샷·대화 기록 조회는 501입니다.
- 검색 추출에는 `prompt`를 입력하세요. `urls`를 생략하거나 빈 목록을 보내도 됩니다. `enableWebSearch=true`이면 지정한 주소(최대 20개)부터 읽고 검색합니다. 검색 추출에서는 `/*` 순회, `systemPrompt`, 본문 선택 옵션, `allowExternalLinks=true`를 함께 쓸 수 없습니다. `showSources=true`는 JSON 포인터별 출처를 제공합니다.


### 화면과 로그인

- 화면 작업은 `.[browser]` 추가 설치와 Chromium 계열 브라우저, `CRAWLER_BROWSER=on`이 필요합니다. `scrape(actions=...)`와 `formats=["markdown", "changeTracking"]`은 따로 요청하세요. 둘 다 새로 읽습니다.
- 탭을 유지하려면 직접 POST `/v2/scrape`에 `{"url":"https://example.org/","keepSession":true}`를 보내고 `data.metadata.scrapeId`로 이어서 작업한 뒤 닫습니다. 확인한 SDK의 `scrape`에는 `keep_session` 인수가 없습니다. `browser()`로 빈 탭을 열었다면 첫 `browser_execute`의 `code`에 `'{"url":"https://example.org/","actions":[{"type":"scrape"}]}'`처럼 JSON 문자열을 넣습니다. 이후에는 JSON 작업 목록도 받습니다. `/v2/interact`도 `/v2/browser`와 같은 생성·목록·실행·종료 경로를 제공합니다.
- `ttl`은 30~600초, `activity_ttl` → `activityTtl`은 10~120초입니다. 같은 서버 프로세스에서만 이어집니다. `language`를 지정해도 Python·Node·셸 프로그램과 자연어 `prompt`는 실행하지 않습니다. CDP 주소, 화면 공유, 계정 프로필도 제공하지 않습니다. 사이트에 쓰는 요청은 사용자가 허용한 해당 요청에서만 `allowWrites`를 지정하세요.
- **로그인은 Windows 앱과 대화형 터미널에서만** 가능합니다. `login add URL --name 이름`으로 별도 창에서 직접 로그인하고 `login read 프로필ID URL`로 읽습니다. 암호를 명령이나 공개 작업에 넣지 마세요. 로그인 상태는 현재 Windows 계정으로 보호하며 비공개 본문은 MCP·HTTP·일반 보관함·동기화·내보내기에서 제외합니다. [화면 작업과 예약 예시](../README.md#공개-페이지를-이어-보기)

## CLI를 쓰던 경우

왼쪽은 **실행·버전 미확인**인 Firecrawl CLI 표기 예시입니다. 오른쪽은 로컬 파서의 명령입니다. 각 도구의 `--help`에서 옵션을 다시 확인하세요.

| 기존 표기 예시 | 로컬 명령 |
|---|---|
| `firecrawl scrape URL --format markdown,links` | `local-crawler scrape URL --fields markdown links` |
| `firecrawl scrape URL --wait-for 1000` | `local-crawler scrape URL --mode dynamic --wait-ms 1000`, 선택자는 `--wait-for-selector` |
| `firecrawl search "질문" --limit 5`, `--scrape` | `local-crawler web "질문" --limit 5`, 본문까지는 `local-crawler research-web "질문" --max-pages 3` |
| `firecrawl map URL --search guide` | `local-crawler docs-map --root-url URL --filter guide` |
| `firecrawl crawl URL --limit 50 --max-depth 2` | `local-crawler crawl start URL --limit 50 --depth 2 --include "^/docs/"` |
| 여러 자료를 대조하는 조사 | `local-crawler deep-research "질문" --max-searches 2 --max-pages 4 --timeout-seconds 60` |
| 긴 주소 목록과 파일 출력 | `local-crawler crawl start --urls-file urls.txt`, `local-crawler crawl status ID`, `local-crawler crawl export ID --format jsonl --output result.jsonl` |
| 추출·파일·화면 | `local-crawler extract URL --schema schema.json`, `parse 파일 --pdf-mode fast`, `page read URL --actions steps.json`, `page session URL` |

`crawl start`는 기본으로 완료까지 기다립니다. `--no-wait`는 작업을 저장하고 종료합니다. 작업 서버를 실행하거나 `local-crawler crawl resume ID`로 이어 가세요. `--only-main-content`·`--include-tags` 같은 외부 CLI 옵션은 로컬 `scrape`에 그대로 붙일 수 없습니다. 위 SDK·HTTP 옵션을 사용하세요.

`deep-research`에서 `--urls`와 `--only-urls`로 공개 주소를 지정하면 검색 없이 읽습니다. 검색을 허용하면 질문과 사이트 조건이 [설정한 검색 서비스](WEB_SEARCH.md#공급자와-데이터-전송)로 전송될 수 있습니다. Naver·Kakao·Brave는 키를 설정한 경우에만 쓰고, 각 서비스의 한도와 요금이 적용됩니다. 모델은 기본으로 꺼져 있습니다. 모델을 설정한 뒤 `--use-model`로 질문과 공개 페이지 본문을 보내도록 허용할 수 있습니다. `--max-usd`는 모델 사용 한도이며 검색 서비스 요금은 별도입니다.

## 직접 기록하는 사용 장부

```text
local-crawler usage-ledger record --category search --tool search_web --outcome local
local-crawler usage-ledger record --category browser --tool interact_page --outcome firecrawl --reason unsupported
local-crawler usage-ledger record --category research --tool deep_research --outcome unresolved --reason missing
local-crawler usage-ledger summary --days 30
```

기록은 선택 사항입니다. `record`만 보관함 옆의 `usage-ledger.log`에 UTC 시각과 지정된 분류·도구·결과·사유를 저장합니다. 주소나 메모는 받지 않습니다. 결과는 `local`(로컬 완료), `firecrawl`(Firecrawl 필요), `other`(다른 도구 필요), `unresolved`(미해결)입니다. `local`에는 사유를 빼고 나머지에는 `--reason`을 하나 지정하세요. 전체 허용값은 `usage-ledger record --help`로 봅니다.

`summary`는 오늘을 포함해 UTC 기준 최근 1~365일(기본 30일)의 시도 수·결과와 대체 도구가 필요했던 사유, 미해결 사유를 따로 집계합니다. `local_completion_ratio`는 로컬 완료 건수 ÷ 전체 기록 건수이며 0건이면 `null`입니다. 수동 기록만으로 실제 30일간 Firecrawl을 쓰지 않았는지 확인할 수 없습니다.

어느 폴더에서 실행해도 한 파일에 쌓입니다. 장부는 로컬 일반 파일이며 암호화하지 않습니다. 보관함 동기화와 내보내기에 포함되지 않습니다. 1MiB에 도달하거나 파일이 손상되면 기존 기록을 지우지 않고 추가를 중단합니다.
