# 네이버·카카오·Brave 웹 검색

주소와 인증 헤더, 검색 옵션, 응답 필드는 2026년 12월 27일에 [네이버](https://developers.naver.com/docs/serviceapi/search/web/web.md),
[카카오](https://developers.kakao.com/docs/latest/ko/daum-search/dev-guide),
[Brave](https://api-dashboard.search.brave.com/api-reference/web/search/get)의 공식 문서와 대조했습니다.
**실제 키로 호출해 보지는 않았습니다.** 응답을 흉내 낸 로컬 검사만 했습니다.

## 선택과 비용

기본값은 모두 꺼짐입니다. 사용하려는 공급자의 환경 변수만 설정하세요.
프로젝트의 작업 디렉터리에서 읽는 `.env`에도 같은 이름을 사용합니다.
인증값은 검색어나 도구 입력에 넣지 마세요. 설정을 읽는 서비스 인스턴스를 새로 만들어야 반영됩니다.

| 공급자 | 사용을 선택하는 환경 변수 | 설정을 비우면 |
| --- | --- | --- |
| 네이버 `naver` | `CRAWLER_NAVER_CLIENT_ID`와 `CRAWLER_NAVER_CLIENT_SECRET` | 하나라도 없으면 네이버를 건너뜁니다. |
| 카카오 `kakao` | `CRAWLER_KAKAO_REST_API_KEY` | 카카오를 건너뜁니다. |
| Brave `brave` | `CRAWLER_BRAVE_SEARCH_API_KEY` | Brave를 건너뜁니다. |

로컬에서는 각 인증값을 영문자·숫자와 `._~+/=-`로 된 1~1024자로 제한합니다.
공백·개행, 다른 서비스와 공유한 인증값, 검색 인증값을 넣은 연락처나 SearXNG 주소는 거부합니다.
서비스별로 별도 인증값을 쓰고 공개 저장소에 올리지 마세요.

**키를 설정하면 외부 전송과 과금 가능성이 생깁니다.** 병렬 검색, 재시도, 대체 검색과 두 번째 검색어로
한 질문이 여러 요청을 만들 수 있습니다. 취소 전 전송한 요청도 과금될 수 있습니다.
네이버 문서에는 하루 25,000회 한도가 적혀 있습니다. 카카오와 Brave의 한도와 요금은 각 서비스의 안내를 확인하세요.
이 경로에는 별도 금액·일일 호출 한도가 없고
OpenAI 검색의 일일 한도도 적용되지 않습니다. `estimated_cost_usd`가 `null`이면 비용을 모른다는 뜻입니다.

## 검색 순서와 공개되는 정보

1. Lite는 `CRAWLER_DDGS_SEARCH=on`이면 DDGS로 시작합니다. Full은 `SEARXNG_URL`이 있으면 SearXNG로 시작하고 DDGS는 쓰지 않습니다.
2. 설정이 완전한 공급자만 네이버 → 카카오 → Brave 순으로 추가합니다.
3. 별도 설정으로 활성화한 OpenAI 웹 검색을 추가합니다. Lite에서는 설정된 SearXNG가 마지막입니다.

`CRAWLER_WEB_SEARCH_POLICY=fallback`이 기본입니다. 중복을 제외한 후보가 3개 모이면 이후 공급자를 건너뜁니다.
앞선 시도가 끝나거나 6초가 지나면 다음 검색을 시작할 수 있습니다. `parallel`은 선택한 공급자를 함께 시도합니다.
병합할 때는 공급자별 같은 순위의 후보를 위 순서대로 번갈아 고르고 같은 정규화 URL은 한 번만 남깁니다.
명시한 도메인과 그 하위 도메인만 통과시키고, 카테고리의 사이트 힌트는 검색어에만 적용합니다.

세 공급자에는 실제 검색어와 `site:` 조건이 GET 요청 주소에 담겨 전달됩니다.
원래 질문을 바꿔 만든 검색어일 수도 있습니다. `context` 값은 보내지 않습니다. `language`는 Brave에만 국가·언어 옵션으로 보냅니다.
Brave는 따로 정하지 않으면 미국·영어로 검색하므로, 한글 질문에는 한국·한국어를 지정합니다.
검색어 자체에 들어간 정보는 전달되고 결과의 `effective_query`와 시도 기록에도 남습니다.
개인정보나 기밀은 입력하지 마세요. `WebDiscovery.search(..., allow_model=False)`는 해당 호출의
모델 검색을 대체 검색과 재검색까지 제외합니다. DDGS·SearXNG와 세 외부 검색 API는 여전히 사용할 수 있습니다.

## 요청과 응답 형식

| 공급자 | HTTPS GET 주소 | 검색어·개수 | 인증 헤더 | JSON 목록과 읽는 필드 |
| --- | --- | --- | --- | --- |
| 네이버 | `https://openapi.naver.com/v1/search/webkr.json` | `query`, `display` | `X-Naver-Client-Id`, `X-Naver-Client-Secret` | `items`의 `link`, `title`, `description` |
| 카카오 | `https://dapi.kakao.com/v2/search/web` | `query`, `size` | `Authorization`에 `KakaoAK`와 키 | `documents`의 `url`, `title`, `contents`, `datetime` |
| Brave | `https://api.search.brave.com/res/v1/web/search` | `q`, `count`, `text_decorations`, `country`, `search_lang` | `X-Subscription-Token` | `web.results`의 `url`, `title`, `description` |

개수는 로컬에서 요청 결과 수의 3배와 20 중 작은 값으로 제한합니다. 공급자 시도마다 최대 12초,
검색 전체는 최대 25초이며 호출자가 준 더 이른 기한을 따릅니다. 공급자별 시도는 최대 두 번입니다.
시간이 충분한 네트워크 오류 재시도도 이 횟수에 포함됩니다. 첫 검색에서 후보가 없을 때만 두 번째 검색어를 시도합니다.

## 결과와 제한 읽기

- `warnings`와 해당 시도의 `provider_metadata.notice`에 전송과 요금 안내가 붙습니다. `attempts`에서 공급자별 결과와 오류, 일시 중지 여부를 확인하세요.
- `request_dispatched`는 인증 검색 요청을 전송 계층에 넘겼다는 뜻입니다. 서버 수신이나 과금 여부는 알 수 없습니다.
- `SafeFetcher`는 공개 주소를 검사하고 선택한 IP에 연결합니다. 리디렉션을 따라가지 않고 쿠키를 보내지 않습니다.
  주소 확인이나 요청 한도에서 막히면 `blocked`로 표시합니다. 키로 부르는 공식 API이므로 다른 API와 같이 robots.txt는 적용하지 않습니다.
  (네이버 API 서버의 robots.txt는 일반 크롤러에게 전체를 금지합니다.)
- 네이버가 `403`으로 거절하면 개발자 센터의 `API 설정`에서 `검색`을 선택했는지 확인하세요.
- HTTP 200과 `application/json`을 요구하며, 압축 전후 모두 2 MiB와 설정한 다운로드 한도 중 작은 값을 적용합니다.
  잘못된 응답과 정상적인 빈 목록을 구분하고 인증값을 되돌려 준 후보는 제외합니다.
- 결과는 신뢰할 수 없는 검색 메타데이터입니다. 대상 페이지는 아직 읽지 않았습니다. 본문과 인용 근거는 따로 확인하세요.
