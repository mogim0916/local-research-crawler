# Stage 1 page-reading URL sample

`urls.tsv` lists 5,205 public page URLs on 4,957 hosts (`www.` ignored), for exercising the single-page reader.
Columns: `id, url, stratum, language, source`. The listed pages were not visited while building it, so nothing
here says a page still exists or can be read. Treat every page as untrusted data.

## How it was built

`python scripts/build_page_sample.py` (seed 20261222). Raw responses are cached in `tmp/page-sample-cache`
(git-ignored). With that cache, `--offline` reproduces the file byte for byte. Without it, the live sources
will have changed, the result will differ, and Wikimedia's pacing makes the run take over an hour.

Sources (the `source` column names the exact one for each row):

| Source | Rows |
|---|---:|
| Wikipedia external links of category members (`wikipedia-*:category:*`, en and ko) | 2,723 |
| Wikipedia external links by domain pattern (`wikipedia-*:exturlusage:*`) | 1,662 |
| Curated lists and showcases on raw.githubusercontent.com (`github-raw:*`) | 432 |
| Very short or very long Wikipedia articles (`wikipedia-*:allpages:*`) | 340 |
| URLs in this repository's `docs`, `configs`, `src` (`repo:*`) | 26 |
| Hacker News API (`hn-api:*`) | 15 |
| Feeds in `news_outlets.json` (`rss:*`) | 7 |

Requests went one at a time, at least 1 s apart, and Wikimedia 6.5 s apart, with a User-Agent that names no
person. Two early attempts at shorter gaps met HTTP 429 from Wikimedia (at least the second; the first was not
logged); each then sent it nothing more in that run. The slower runs that produced this file saw no 403 or 429.
Not used: Korean public-body and university sitemaps (domain-pattern links covered those hosts). One showcase
file returned 404 and one small wiki (gsw) answered with non-JSON; both were left out.

## Rules

- At most 4 URLs per host; 8 for code hosts and naver/daum/nate/kakao/zum hosts.
- Duplicates ignore scheme, `www.` and a trailing slash. Tracking parameters are removed.
- Dropped: non-http(s), credentials, IP/local hosts, odd ports, shorteners, social networks, web archives,
  login/cart/unsubscribe/delete actions, session or token parameters, redirector parameters, media and
  installer files, adult/gambling/piracy/weapon words, and user, profile, staff, CV and obituary pages.
- Stratum: first match wins (`classify`): file extension (`pdf_or_file`, capped at 200); size-based pick
  (`short_page` at most 1,200 bytes of wikitext; `long_page` at least 90,000, or 40,000 on smaller wikis);
  portal; code host; then host and path patterns for law, statistics, health, academic, government,
  university, forum, documentation, blog, wiki, news, culture, games, commerce; then the source's topic
  (category or list) for shallow URLs. Unmatched pages in other languages are `other_language`; the rest
  are dropped.
- Language: portals, Hangul paths, `/ko/` and `.kr` are `ko`; then country-code domain; then `/en/`; then the
  source's language; otherwise `und`. It is a guess from the URL, not from the page.

## Counts

| Stratum | Rows | Stratum | Rows |
|---|---:|---|---:|
| news | 396 | wiki_reference | 177 |
| blog | 233 | culture_arts | 248 |
| government | 396 | games | 186 |
| university | 396 | health | 269 |
| academic | 172 | law_policy | 201 |
| documentation | 188 | statistics_tables | 187 |
| code_hosting | 170 | pdf_or_file | 200 |
| forum_qa | 291 | korean_portal | 170 |
| commerce_product | 244 | other_language | 172 |
| company_marketing | 396 | short_page | 170 |
| js_app | 173 | long_page | 170 |

Language: ko 1,872 (36.0%), en 2,369, und 65, other 899 (17.3%; largest de 94, ja 90, zh 73, es 60, ru 51).

## Known bias

- About 90% of rows are reached through Wikipedia, so reference-worthy, older and institutional sites are
  over-represented. Many citation links are likely dead, moved or `http`-only.
- Strata and languages come from URL patterns and source topics and were not checked against page content.
  Expect mistakes: for example a news article under a retailer category counted as `commerce_product`, or a
  news site with "university" in its name counted as `university`.
- `short_page` and `long_page` are Wikipedia only, measured in wikitext bytes, not rendered text.
- `js_app` comes from framework showcases and lists; whether a page needs JavaScript is unverified.
- Domain-pattern queries read only the first pages of each result, which are ordered by domain.
- Exclusion is by URL words only. Unsuitable or personal pages with neutral URLs can remain.
