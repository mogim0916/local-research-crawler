# Scorecard: baseline

Generated 2026-12-03T06:17:20+00:00

Code: `fa1eb3fdab81365cd893a25fa8521849f54327d6` package sha256 `9a71a08373a1` at `scratch/baseline-src/src/local_crawler/__init__.py` (Python 3.13.18)

## Search (landmark recall@10, duplicates, size, latency)

| scope | tasks | task_errors | mean_landmark_recall_at_10 | duplicate_rate | mean_tokens | mean_latency_seconds | queries_with_provider_failure |
|---|---|---|---|---|---|---|---|
| overall | 40 | 0 | 0.106 | 0.058 | 7817.125 | 4.806 | 37 |
| computer_science | 5 | 0 | 0.100 | 0.040 | 7226.400 | 6.146 | 5 |
| education | 5 | 0 | 0.050 | 0.020 | 7649.400 | 3.421 | 5 |
| mathematics | 5 | 0 | 0.200 | 0.160 | 7036.400 | 3.319 | 5 |
| natural_sciences | 5 | 0 | 0.117 | 0.040 | 9018.400 | 4.716 | 4 |
| philosophy | 5 | 0 | 0.150 | 0.040 | 7344.000 | 11.086 | 3 |
| psychology | 5 | 0 | 0.050 | 0.080 | 8340.000 | 3.251 | 5 |
| social_sciences | 5 | 0 | 0.000 | 0.080 | 7866.400 | 3.271 | 5 |
| writing_language | 5 | 0 | 0.183 | 0.000 | 8056.000 | 3.242 | 5 |

## Full text

| scope | tasks | read | read_rate | structured_share_of_read | false_read_on_expected_unavailable | median_seconds |
|---|---|---|---|---|---|---|
| overall | 96 | 58 | 0.604 | 0.362 | 1 | 5.006 |
| computer_science | 12 | 8 | 0.667 | 0.375 | 0 | 3.812 |
| education | 12 | 9 | 0.750 | 0.333 | 0 | 3.902 |
| mathematics | 12 | 8 | 0.667 | 0.250 | 1 | 3.791 |
| natural_sciences | 12 | 6 | 0.500 | 0.333 | 0 | 14.973 |
| philosophy | 12 | 6 | 0.500 | 0.000 | 0 | 4.944 |
| psychology | 12 | 8 | 0.667 | 0.750 | 0 | 2.958 |
| social_sciences | 12 | 7 | 0.583 | 0.429 | 0 | 8.982 |
| writing_language | 12 | 6 | 0.500 | 0.333 | 0 | 6.402 |

## Learning pages

| scope | tasks | success | success_rate | median_chars | js_suspected |
|---|---|---|---|---|---|
| overall | 24 | 24 | 1.000 | 12753.500 | 4 |
| computer_science | 3 | 3 | 1.000 | 42344.000 | 0 |
| education | 3 | 3 | 1.000 | 3071.000 | 1 |
| mathematics | 3 | 3 | 1.000 | 1013.000 | 1 |
| natural_sciences | 3 | 3 | 1.000 | 9864.000 | 1 |
| philosophy | 3 | 3 | 1.000 | 11056.000 | 0 |
| psychology | 3 | 3 | 1.000 | 29799.000 | 0 |
| social_sciences | 3 | 3 | 1.000 | 14451.000 | 0 |
| writing_language | 3 | 3 | 1.000 | 15817.000 | 1 |

Provider failures: {"europepmc": 37}; partial: {"crossref": 1, "openalex": 1}

Full-text by expectation: {"readable": {"tasks": 80, "read": 57, "read_rate": 0.7125}, "unavailable": {"tasks": 16, "read": 1, "read_rate": 0.0625}}
Failure categories: {"http_403": 11, "http_4xx": 4, "no_candidate": 1, "other": 1, "robots": 21}

## News

| outlets | feeds_ok | median_newest_item_age_hours | bodies_attempted | bodies_skipped_by_terms | bodies_evaluation_only | body_success_rate | median_body_chars | boilerplate_keyword_lines |
|---|---|---|---|---|---|---|---|---|
| 30 | 29 | 9.055 | 59 | 0 | 45 | 0.780 | 4111.000 | 15 |

Note: 45 article bodies of outlets with store_body=false were read for evaluation only (extraction quality); only the first 300 characters are kept in results, and the policy is recorded per item as store_body_policy.
