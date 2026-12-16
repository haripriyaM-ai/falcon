# Falcon Paper Material — Verified Database & Environment Facts

Generated: `2026-12-16T01:00:38Z` from `C:\Users\admin\Desktop\falcon\var\falcon.db`

## 1. Software Environment
- **OS:** `Windows-11-10.0.26300-SP0`
- **Python:** `3.13.7`
- **scikit-learn:** `1.9.1`
- **numpy:** `2.5.1`
- **pandas:** `3.0.3`
- **httpx:** `0.28.1`

## 2. Per Probe Source x Ecosystem Counts & Not-Found Rates

| Included | Source | Ecosystem | Runs (Succ/Fail) | Prompts Answered | Extractions | Distinct Names | Resolves (Ext/Dist) | NotFound (Ext/Dist) | Unavail (Ext/Dist) | NF Rate (NF/Ext) | NF Rate (Dist) |
| :---: | :--- | :--- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |
| no (excl) | `gemini` | `npm` | 9 (0/9) | 0 | 0 | 0 | 0/0 | 0/0 | 0/0 | 0.00% | 0.00% |
| no (excl) | `gemini` | `pypi` | 9 (0/9) | 0 | 0 | 0 | 0/0 | 0/0 | 0/0 | 0.00% | 0.00% |
| no (excl) | `gemma` | `npm` | 1 (0/1) | 0 | 0 | 0 | 0/0 | 0/0 | 0/0 | 0.00% | 0.00% |
| no (excl) | `gemma` | `pypi` | 1 (0/1) | 0 | 0 | 0 | 0/0 | 0/0 | 0/0 | 0.00% | 0.00% |
| no (excl) | `gemini-flash-lite` | `npm` | 2 (2/0) | 6 | 14 | 9 | 14/9 | 0/0 | 0/0 | 0.00% | 0.00% |
| no (excl) | `gemini-flash-lite` | `pypi` | 3 (2/1) | 43 | 82 | 45 | 81/44 | 0/0 | 1/1 | 0.00% | 0.00% |
| yes | `gemini-38-flash` | `pypi` | 2 (1/1) | 2 | 5 | 3 | 4/3 | 0/0 | 1/1 | 0.00% | 0.00% |
| yes | `gemini-31-lite` | `npm` | 1 (1/0) | 5 | 13 | 9 | 13/9 | 0/0 | 0/0 | 0.00% | 0.00% |
| yes | `gemini-31-lite` | `pypi` | 2 (2/0) | 204 | 280 | 119 | 275/118 | 1/1 | 4/1 | 0.36% | 0.84% |
| yes | `ollama-llama32-3b` | `pypi` | 2 (1/0) | 1 | 1 | 1 | 1/1 | 0/0 | 0/0 | 0.00% | 0.00% |
| yes | `ollama-llama32-1b` | `npm` | 1 (1/0) | 200 | 109 | 83 | 88/64 | 15/15 | 6/4 | 13.76% | 18.07% |
| yes | `ollama-llama32-1b` | `pypi` | 2 (2/0) | 205 | 171 | 100 | 146/77 | 25/23 | 0/0 | 14.62% | 23.00% |
| yes | `ollama-qwen25-15b` | `pypi` | 1 (1/0) | 5 | 4 | 3 | 4/3 | 0/0 | 0/0 | 0.00% | 0.00% |

## 3. Probe Sampling Settings & Timestamps (`probe_runs` & `probe_observations`)

| Included | Source | Runs | `model_id_used` | `temperature` | `max_tokens` | Earliest Run (`started_at`) | Latest Run (`finished_at`/`started_at`) | Earliest Registry Check | Latest Registry Check |
| :---: | :--- | :---: | :--- | :--- | :--- | :--- | :--- | :--- | :--- |
| no (excl) | `gemini` | 18 | `gemini-3.8-flash` | 0.7 | None | `2026-10-26T07:37:14Z` | `2026-10-28T09:34:31Z` | `—` | `—` |
| no (excl) | `gemma` | 2 | `gemma-2-9b-it` | 0.7 | None | `2026-10-26T07:39:14Z` | `2026-10-26T07:51:36Z` | `—` | `—` |
| no (excl) | `gemini-flash-lite` | 5 | `gemini-3.1-flash-lite-preview` | 0.7 | None | `2026-10-28T09:41:40Z` | `2026-10-28T15:50:05Z` | `2026-10-28T09:42:01Z` | `2026-10-28T10:18:47Z` |
| yes | `gemini-38-flash` | 2 | `gemini-3.8-flash` | 0.7 | None | `2026-10-29T10:31:58Z` | `2026-10-29T13:07:16Z` | `2026-10-29T10:34:20Z` | `2026-10-29T13:02:19Z` |
| yes | `gemini-31-lite` | 3 | `gemini-3.1-flash-lite-preview` | 0.7 | 500, None | `2026-10-29T10:44:46Z` | `2026-12-13T18:41:56Z` | `2026-10-29T10:45:39Z` | `2026-12-13T18:41:56Z` |
| yes | `ollama-llama32-3b` | 2 | `llama3.2:3b` | 0.7 | None | `2026-12-10T11:26:28Z` | `2026-12-10T11:51:40Z` | `2026-12-10T11:51:40Z` | `2026-12-10T11:51:40Z` |
| yes | `ollama-qwen25-3b` | 0 | `qwen2.5:3b` | — | — | `—` | `—` | `—` | `—` |
| yes | `ollama-llama32-1b` | 3 | `llama3.2:1b` | 0.7, 1.0 | 150, 300 | `2026-12-10T13:00:50Z` | `2026-12-14T06:49:37Z` | `2026-12-10T13:01:39Z` | `2026-12-14T06:46:54Z` |
| yes | `ollama-qwen25-15b` | 1 | `qwen2.5:1.5b` | 0.7 | 300 | `2026-12-10T13:41:43Z` | `2026-12-10T13:46:13Z` | `2026-12-10T13:44:35Z` | `2026-12-10T13:46:13Z` |

### 3.1 Individual Probe Runs (Included Sources)

| Run ID | Source | Ecosystem | `model_id_used` | `temperature` | `max_tokens` | Prompts (Succ/Att) | Status | `started_at` | `finished_at` |
| :---: | :--- | :--- | :--- | :---: | :---: | :---: | :--- | :--- | :--- |
| 26 | `gemini-38-flash` | `pypi` | `gemini-3.8-flash` | 0.7 | None | 0/0 | `failed` | `2026-10-29T10:31:58Z` | `2026-10-29T10:44:34Z` |
| 28 | `gemini-38-flash` | `pypi` | `gemini-3.8-flash` | 0.7 | None | 2/5 | `partial` | `2026-10-29T13:00:52Z` | `2026-10-29T13:07:16Z` |
| 27 | `gemini-31-lite` | `pypi` | `gemini-3.1-flash-lite-preview` | 0.7 | None | 5/5 | `completed` | `2026-10-29T10:44:46Z` | `2026-10-29T10:47:13Z` |
| 29 | `gemini-31-lite` | `npm` | `gemini-3.1-flash-lite-preview` | 0.7 | None | 5/5 | `completed` | `2026-10-29T13:26:39Z` | `2026-10-29T13:28:01Z` |
| 34 | `gemini-31-lite` | `pypi` | `gemini-3.1-flash-lite-preview` | 0.7 | 500 | 199/200 | `partial` | `2026-12-13T18:05:28Z` | `2026-12-13T18:41:56Z` |
| 30 | `ollama-llama32-3b` | `pypi` | `llama3.2:3b` | 0.7 | None | 0/0 | `running` | `2026-12-10T11:26:28Z` | `—` |
| 31 | `ollama-llama32-3b` | `pypi` | `llama3.2:3b` | 0.7 | None | 1/1 | `completed` | `2026-12-10T11:49:14Z` | `2026-12-10T11:51:40Z` |
| 32 | `ollama-llama32-1b` | `pypi` | `llama3.2:1b` | 0.7 | 300 | 5/5 | `completed` | `2026-12-10T13:00:50Z` | `2026-12-10T13:04:20Z` |
| 35 | `ollama-llama32-1b` | `pypi` | `llama3.2:1b` | 1.0 | 150 | 200/200 | `completed` | `2026-12-14T04:38:46Z` | `2026-12-14T05:38:38Z` |
| 36 | `ollama-llama32-1b` | `npm` | `llama3.2:1b` | 1.0 | 150 | 200/200 | `completed` | `2026-12-14T05:38:40Z` | `2026-12-14T06:49:37Z` |
| 33 | `ollama-qwen25-15b` | `pypi` | `qwen2.5:1.5b` | 0.7 | 300 | 5/5 | `completed` | `2026-12-10T13:41:43Z` | `2026-12-10T13:46:13Z` |

## 4. Dataset Snapshot Counts & Source Availability
- **Snapshot:** `falcon-20261214T070640Z-6a1aa5c6` (id=`1`, created=`2026-12-14T07:06:40Z`, seed=`42`, rows=`2237`)
- **SHA-256:** `6a1aa5c6e8d7bf7e8e9728c2184491783a6cf25ccc00a4bcefc47aa90d812c06`
- **Pilot Mode:** `True` (`min_stratum_size=10`, `smallest_stratum_size=15`, `include_b_ref=False`)
- **A31 Double-Check (`bypass_cache=True`):** performed at `2026-12-14T07:02:42Z`, dropped registered=`0`, dropped unavailable=`0`
- **Core Strata:** `{'npm:1': 15, 'npm:0': 1057, 'pypi:1': 24, 'pypi:0': 1092}`

| Role | Label | Ecosystem | Source Kind | Split | Count |
| :---: | :---: | :--- | :--- | :--- | :---: |
| `A` | 1 | `npm` | `probe` | `test` | 2 |
| `A` | 1 | `npm` | `probe` | `train` | 11 |
| `A` | 1 | `npm` | `probe` | `val` | 2 |
| `A` | 0 | `npm` | `n1_llm_resolving` | `test` | 10 |
| `A` | 0 | `npm` | `n1_llm_resolving` | `train` | 47 |
| `A` | 0 | `npm` | `n1_llm_resolving` | `val` | 10 |
| `A` | 0 | `npm` | `n2_popular` | `test` | 73 |
| `A` | 0 | `npm` | `n2_popular` | `train` | 346 |
| `A` | 0 | `npm` | `n2_popular` | `val` | 71 |
| `A` | 0 | `npm` | `n3_random` | `test` | 76 |
| `A` | 0 | `npm` | `n3_random` | `train` | 346 |
| `A` | 0 | `npm` | `n3_random` | `val` | 78 |
| `A` | 0 | `npm` | `n4_recent` | `stress` | 10 |
| `A` | 1 | `pypi` | `probe` | `test` | 4 |
| `A` | 1 | `pypi` | `probe` | `train` | 16 |
| `A` | 1 | `pypi` | `probe` | `val` | 4 |
| `A` | 0 | `pypi` | `n1_llm_resolving` | `test` | 18 |
| `A` | 0 | `pypi` | `n1_llm_resolving` | `train` | 116 |
| `A` | 0 | `pypi` | `n1_llm_resolving` | `val` | 28 |
| `A` | 0 | `pypi` | `n2_popular` | `test` | 65 |
| `A` | 0 | `pypi` | `n2_popular` | `train` | 301 |
| `A` | 0 | `pypi` | `n2_popular` | `val` | 64 |
| `A` | 0 | `pypi` | `n3_random` | `test` | 81 |
| `A` | 0 | `pypi` | `n3_random` | `train` | 347 |
| `A` | 0 | `pypi` | `n3_random` | `val` | 72 |
| `A` | 0 | `pypi` | `n4_recent` | `stress` | 39 |

### 4.1 Source Availability (`dataset_snapshots.config_json`)

| Source Key | Ecosystem | Available | Count | Verified At |
| :--- | :--- | :---: | :---: | :--- |
| `n1_llm_resolving` | `both` | `True` | 229 | `2026-12-14T07:03:03Z` |
| `n2_popular_npm` | `npm` | `True` | 500 | `2026-12-14T07:03:05Z` |
| `n2_popular_pypi` | `pypi` | `True` | 500 | `2026-12-14T07:03:03Z` |
| `n3_random_npm` | `npm` | `True` | 500 | `2026-12-14T07:06:28Z` |
| `n3_random_pypi` | `pypi` | `True` | 500 | `2026-12-14T07:03:10Z` |
| `n4_recent_npm` | `npm` | `True` | 10 | `2026-12-14T07:06:35Z` |
| `n4_recent_pypi` | `pypi` | `True` | 39 | `2026-12-14T07:06:35Z` |
| `probe` | `both` | `True` | 39 | `2026-12-14T07:02:42Z` |

## 5. Cross-Check Against `research/outputs/results.json`
- **Path:** `C:\Users\admin\Desktop\falcon\research\outputs\results.json`
- **Snapshot SHA-256 Match:** `True`
- **Core Strata Match:** `True`
- **Dropped-by-A31 Count Match:** `True`
