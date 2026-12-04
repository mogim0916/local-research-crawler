# 회귀 fixture 출처

두 HTML 파일은 Federal Register 공개 문서에서 추출기 회귀 검증에 필요한
본문 구조를 보존한 자료다. 전체 웹페이지·자산·스크립트를 배포하지 않는다.
원문 SHA256은 각 파일 첫 주석에 있으며 fixture 파일 자체의 해시와 다르다.

| 파일 | 원문 식별자 | 포함 범위 |
| --- | --- | --- |
| `federal_register_2025_00636_excerpt.html` | [FR Doc. 2025-00636](https://www.federalregister.gov/d/2025-00636) | 선택한 preamble 필드, authority 문단 10개, 첫 복합 표, 별표 구조 2개, 서명과 끝부분 |
| `federal_register_2026_10779.html` | [FR Doc. 2026-10779](https://www.federalregister.gov/d/2026-10779) | 해당 저장본의 본문 fragment |

발췌와 HTML 정리는 테스트용이다. fixture의 텍스트를 최신 법령·정책 확인에
사용하지 않는다. 정부 문서 호스팅 여부만으로 인용된 제3자 자료의 권리까지
판단하지 않으며, 새 원문을 추가할 때는 해당 출처의 이용 조건을 따로 확인한다.

## 뉴스 피드 fixture (`news/`)

`news/` 아래 XML·HTML은 `news_monitor`의 RSS 2.0·Atom·RSS 1.0(RDF)·날짜 없는 한국어 RSS·피드가 아닌 HTML 응답
처리를 시험하려고 직접 합성한 자료다. 실제 언론사의 기사 제목·본문·피드를 복사하지 않았고 `example` 도메인과
가상 문구만 쓴다. 서술 내용은 사실이 아니며 실제 매체의 형식 차이(추적 파라미터, 상대 링크, 채널 날짜만 있는 피드,
HTML 요약 속 script)를 재현하는 용도로만 사용한다.

## 학술 API 응답 fixture (`scholarly_apis/`)

Semantic Scholar·ERIC·KCI provider와 OpenAlex 인용 조회 시험용이다. 본문·제목·초록은 모두 합성한 문구이며 실제 논문이나
저자의 텍스트를 복사하지 않았다. 응답 구조와 오류 형식은 2026-12-03에 실제 호출·공식 명세로 확인했다.

| 파일 | 형식 근거 |
| --- | --- |
| `semantic_scholar_search.json`, `semantic_scholar_paper.json` | 필드 구성은 실제 `GET /graph/v1/paper/DOI:...` 응답(200)과 공식 swagger로 확인. 값은 합성 |
| `semantic_scholar_429.json` | 키 없는 검색에서 받은 실제 HTTP 429 본문 그대로 |
| `eric_search.json` | `api.ies.ed.gov/eric/` 실제 응답의 필드명과 HTML 엔티티(`&quot;`, `&apos;`) 이스케이프 형태. 값은 합성 |
| `eric_syntax_error.json` | 괄호가 닫히지 않은 질의에 대한 실제 응답(HTTP 200, `error` 객체)을 줄인 것 |
| `kci_invalid_key.xml` | 미등록 키 요청에 대한 실제 응답(`key`는 REDACTED로 바꿈) |
| `kci_search.xml`, `kci_detail.xml`, `kci_empty.xml` | **키가 없어 성공 응답을 직접 받지 못했다.** KCI Open API 명세서(`openDataView.kci` 번호 1·21)의 요소·속성 이름으로 합성했으며 실제 응답과의 차이는 키 확보 후 확인해야 한다 |
| `openalex_citations.json` | 2026-12-04 실제 `GET /works/doi:...?select=...,referenced_works,referenced_works_count`, `/works?filter=ids.openalex:W..\|W..`(값 101개는 HTTP 400 "Decrease values to 100 or below"), `/works?filter=cites:W...&sort=cited_by_count:desc` 응답의 필드 구성(`meta.count`, `biblio`, `referenced_works`)을 따랐다. ID·제목·저자·수치는 합성 |

KCI 데이터 이용허락은 저작자표시·비영리다. 이 자료는 시험용이며 재배포 대상이 아니다.

## 공식 오픈액세스 원문 API fixture (`fulltext_sources/`)

`fulltext_sources.py` 시험용이다. 제목·ID·라이선스 본문·식별자는 모두 합성했으며 실제 논문이나 저자의 텍스트를
복사하지 않았다. 응답 구조는 2026-12-03에 확인했다.

| 파일 | 형식 근거 |
| --- | --- |
| `springer_401.json` | 키 없는 `api.springernature.com/openaccess/jats` 호출의 실제 HTTP 401 본문 그대로 |
| `springer_oa_jats_hit.xml`, `springer_oa_jats_empty.xml` | **키가 없어 성공 응답을 직접 받지 못했다.** Springer Nature 개발자 문서(Open Access API·Full Text API 예시)의 `response/apiMessage/query/records` 봉투와 JATS `article` 구조로 합성했으며, `result` 요소와 DOI 위치(`article-id[@pub-id-type="doi"]`)는 추정이다. 키 확보 후 실제 응답과 대조해야 한다 |
| `core_search_hit.json`, `core_search_no_download.json`, `core_search_empty.json` | `api.core.ac.uk/v3/search/outputs/?q=doi:"..."` 실제 응답의 필드명(`downloadUrl`, `fulltextStatus`, `license`, `dataProvider`)과 `fulltextStatus: disabled`·빈 `downloadUrl` 사례를 따랐다. 값은 합성이며 `license` 값은 실제에서 `""`·`attached` 같은 비정규 문자열도 관찰됐다 |
| `osf_preprint.json`, `osf_file_pdf.json`, `osf_file_docx.json`, `osf_license.json`, `osf_404.json` | `api.osf.io/v2/preprints/`·`files/`·`licenses/`의 `?format=jsonapi` 실제 응답 구조를 줄인 것. ID·파일명·해시는 합성. `osf_404.json`은 오류 본문 형태만 흉내 낸 합성 |

OSF 다운로드 경로, Springer Nature 이용 조건(OA 콘텐츠는 해당 라이선스를 따름)과 CORE 약관 요약은
`fulltext_sources.py` 머리 주석에 출처와 함께 적었다. fixture는 시험용이며 재배포 대상이 아니다.
## 합성 뉴스 기사

`tests/test_news_body_extraction.py`는 예약된 예시 URL에 연결한 합성 HTML로 기사 본문과 구독 배너의 구조 표지를 검사한다.
