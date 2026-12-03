# Scorecard: candidate

Generated 2026-12-03T11:31:05+00:00

Code: `b9efaa292b985668e5995c3ee8a9713e29b211e9` package sha256 `1a22900b0a64` at `scratch/candidate-src/src/local_crawler/__init__.py` (Python 3.13.18)

## Search (landmark recall@10, duplicates, size, latency)

| scope | tasks | task_errors | mean_landmark_recall_at_10 | duplicate_rate | mean_tokens | mean_latency_seconds | queries_with_provider_failure |
|---|---|---|---|---|---|---|---|
| overall | 40 | 0 | 0.156 | 0.030 | 1888.050 | 3.611 | 40 |
| computer_science | 5 | 0 | 0.250 | 0.060 | 1810.200 | 3.160 | 5 |
| education | 5 | 0 | 0.100 | 0.000 | 1998.200 | 8.753 | 5 |
| mathematics | 5 | 0 | 0.150 | 0.060 | 1785.800 | 3.613 | 5 |
| natural_sciences | 5 | 0 | 0.217 | 0.000 | 1935.600 | 3.757 | 5 |
| philosophy | 5 | 0 | 0.200 | 0.020 | 1736.600 | 2.142 | 5 |
| psychology | 5 | 0 | 0.050 | 0.000 | 2108.400 | 2.811 | 5 |
| social_sciences | 5 | 0 | 0.050 | 0.100 | 1798.600 | 2.623 | 5 |
| writing_language | 5 | 0 | 0.233 | 0.000 | 1931.000 | 2.028 | 5 |

## Full text

| scope | tasks | read | read_rate | structured_share_of_read | false_read_on_expected_unavailable | median_seconds |
|---|---|---|---|---|---|---|
| overall | 96 | 56 | 0.583 | 0.357 | 0 | 4.814 |
| computer_science | 12 | 8 | 0.667 | 0.375 | 0 | 4.807 |
| education | 12 | 6 | 0.500 | 0.500 | 0 | 3.811 |
| mathematics | 12 | 7 | 0.583 | 0.286 | 0 | 2.728 |
| natural_sciences | 12 | 7 | 0.583 | 0.143 | 0 | 20.496 |
| philosophy | 12 | 4 | 0.333 | 0.000 | 0 | 3.612 |
| psychology | 12 | 9 | 0.750 | 0.667 | 0 | 4.178 |
| social_sciences | 12 | 8 | 0.667 | 0.375 | 0 | 3.489 |
| writing_language | 12 | 7 | 0.583 | 0.286 | 0 | 6.688 |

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

Provider failures: {"crossref": 1, "europepmc": 2, "kci": 8, "semanticscholar": 32}; partial: {"crossref": 7, "openalex": 17, "pubmed": 3}

Full-text by expectation: {"readable": {"tasks": 80, "read": 56, "read_rate": 0.7}, "unavailable": {"tasks": 16, "read": 0, "read_rate": 0.0}}
Failure categories: {"http_403": 19, "http_4xx": 4, "no_candidate": 2, "other": 1, "robots": 14}

## News

| outlets | feeds_ok | median_newest_item_age_hours | bodies_attempted | bodies_skipped_by_terms | bodies_evaluation_only | body_success_rate | median_body_chars | boilerplate_keyword_lines |
|---|---|---|---|---|---|---|---|---|
| 30 | 29 | 7.590 | 59 | 0 | 45 | 0.780 | 3664.000 | 15 |

Note: 45 article bodies of outlets with store_body=false were read for evaluation only (extraction quality); only the first 300 characters are kept in results, and the policy is recorded per item as store_body_policy.
