# 1차 자료 검색의 접근 근거

확인일: 2026-12-07. 검색 메타데이터, 실제 원문 취득, 원전 여부 판단은 구별한다.

## Library of Congress

- [공식 API와 범위](https://www.loc.gov/apis/json-and-yaml/): 공개 JSON/YAML API, 키 불필요. 책·지도·사진·필사본·영상 등 디지털 자료를 포함하지만 전체 도서관 목록은 아니다. 현대 행사 녹화도 포함하므로 검색 결과를 모두 역사 1차 사료로 단정하지 않는다.
- [요청 매개변수](https://www.loc.gov/apis/json-and-yaml/requests/parameters/): `/search/?fo=json`의 `q`, `c`, `sp`, `fa`(언어·원자료 형식 등), `at`을 사용한다. 분류 값은 완전한 통제 어휘가 아니다.
- [제한](https://www.loc.gov/apis/json-and-yaml/working-within-limits/): JSON API는 분당 20회, 초과 차단 1시간. 클라이언트는 요청 간격과 장애 쿨다운을 지킨다. 날짜 범위는 `dates=start/end`; 깊은 페이지 탐색은 100,000개를 넘지 않는다.
- [응답](https://www.loc.gov/apis/json-and-yaml/responses/search-results/)과 [자료·원문 필드](https://www.loc.gov/apis/json-and-yaml/responses/item-and-resource/): 제목·기여자·날짜·언어·원자료 형식·권리/접근 표시 및 실제로 제공된 파일 주소만 사용한다. 썸네일·자료 소개 주소를 본문 다운로드로 만들지 않는다.

고정 검색 API에만 문서화된 API 접근 정책을 적용한다. 반환된 자료/파일 주소는 일반 공개 주소·robots·다운로드 제한을 그대로 따른다. 접근 가능 표시만으로 저작권 자유 이용이나 텍스트 판독 성공을 보증하지 않는다. 이미지·음성·영상은 발견 메타데이터로 제공하며 OCR·전사를 제공한다고 주장하지 않는다.

공식 문서의 한국어 언어 필터는 한국어 자료 메타데이터 범위를 뜻한다. 한국사 자료원 전체 지원이나 한국어 검색의 영어와 동등한 품질을 뜻하지 않는다.

## Internet Archive

- [공식 검색 API](https://archive.org/help/aboutsearch.htm)와 [JSON API](https://archive.org/help/json.php): 키 없는 `advancedsearch.php` 메타데이터 검색에서 `q`, `fl[]`, `rows`, `page=1`, `output=json`을 사용한다. 정렬된 페이지 결과는 10,000개 한도지만 이 클라이언트는 첫 20건까지만 조회한다.
- 텍스트 매체(`mediatype:texts`)만 대상으로 한다. 책·신문·필사본을 구별하는 공통 하위 분류를 보장하지 않으며 지원하지 않는 필터를 알린다. 언어는 공급자의 코드·이름을 제한된 별칭으로 조회하고 자동 번역하지 않는다.
- 검색 API는 원문 파일 목록이 아니다. 식별자에서 다운로드 파일명·OCR 주소를 지어내지 않으며 개별 `details`와 공식 `metadata` 주소를 연결한다. 대여·제한 자료도 포함할 수 있어 권리·접근 가능·원전 여부는 별도 확인한다.
- 문서화된 API 주소만 API 정책을 적용하며, 원문 읽기는 일반 보호를 따른다. 클라이언트 요청 간격·429 쿨다운을 적용하고 대량 수집은 하지 않는다.
