# LaTeX Table Numbers Verification (`NUMBERS_CHECK.md`)

Generated programmatically by `research/08_ieee_tables.py` at `2026-12-16T10:43:18Z`.
All numeric cells were formatted directly from source JSON/CSV files without manual editing.

## Source File SHA-256 Checksums

| Source File | SHA-256 |
| :--- | :--- |
| `research/outputs/results.json` | `64dfe442bfebc3dd8153d902c41ba21da724016b9e7e189f592e7f92ee98d738` |
| `research/outputs/table_ablations.csv` | `1dc5506e21e109ca413411d4eca3118fc5177539410377b76a2b6e305b5565cb` |
| `research/outputs/table_baseline_comparison.csv` | `b36936d9497eabcba16a14a7aa226b122d29e97985c5b0f912a576238c903beb` |
| `research/outputs/table_dataset_counts.csv` | `8ec6eddf28886167e10676f4edcc1910a7f6b65ee0647106f9a215676dbfd78f` |
| `research/outputs/table_hard_slice_n1.csv` | `ebdde3b2601967c7961d76438fd4f5d620f02460b0b2f1634f11bccabd2b904d` |
| `research/outputs/table_oof_results.csv` | `d33c42902c95241ee6e46be90829e739cdc763707ae0b2e47c403d81fb273bbd` |
| `research/outputs/table_r5_cli_demo.csv` | `3dc9f6896e38c62791e7f1a3b5cdeef2412f56b95341550c9f34b597b1f8d65f` |
| `research/outputs/table_stress_n4.csv` | `935f2a1b286d1140cdac0c34dd2bc1e09ebe41d9ed7692e7e9b7105dfc651bfb` |
| `research/outputs/table_val_model_selection.csv` | `b7c1910e9428f2fdf3fc5475a9dcacea04587bd3afcf76492768b93e9418c9a0` |

## Generated `.tex` Table Provenance

| Generated LaTeX File | Primary Source File(s) | Primary Source SHA-256 | Output SHA-256 | Notes |
| :--- | :--- | :--- | :--- | :--- |
| `table_dataset_counts.tex` | `research/outputs/table_dataset_counts.csv`, `research/outputs/results.json` | `8ec6eddf28886167e10676f4edcc1910a7f6b65ee0647106f9a215676dbfd78f` | `e4e5e8049334c5872580d1e7811bfae8346ad93f381a98c5f3bd7e5524aa32dc` | Exact integer counts grouped by ecosystem, label, source_kind, split. |
| `table_val_model_selection.tex` | `research/outputs/results.json`, `research/outputs/table_val_model_selection.csv` | `64dfe442bfebc3dd8153d902c41ba21da724016b9e7e189f592e7f92ee98d738` | `5a3e7db99549d2284a3511c91e16d19cb35380d8f09ae83f4b8ec52912007c0a` | 3-decimal mean validation PR-AUC matching RESULTS_SUMMARY.md. |
| `table_oof_results.tex` | `research/outputs/results.json`, `research/outputs/table_oof_results.csv` | `64dfe442bfebc3dd8153d902c41ba21da724016b9e7e189f592e7f92ee98d738` | `9057e47c5ac68612e08434e7041174c061d824b9b983d3bd9db59d49a656f767` | Pooled, PyPI, npm OOF metrics (3 decimals + exact 4-decimal Brier). |
| `table_source_matched_results.tex` | `research/outputs/results.json`, `research/outputs/table_oof_results.csv` | `64dfe442bfebc3dd8153d902c41ba21da724016b9e7e189f592e7f92ee98d738` | `70429cbd3ecb98649a3516c972a354f0e343379deafcb511bf209d583bb31e34` | Source-matched Pooled, PyPI, npm OOF metrics (3 decimals + exact Brier). |
| `table_baseline_comparison.tex` | `research/outputs/results.json`, `research/outputs/table_baseline_comparison.csv` | `64dfe442bfebc3dd8153d902c41ba21da724016b9e7e189f592e7f92ee98d738` | `2cc73262cab94c88072e5ed0143a631490a531fbf4d1e11b64c53debeecef7f1` | 3-decimal Abs Diff and CIs matching RESULTS_SUMMARY.md; exact Yes/No flags. |
| `table_hard_slice_n1.tex` | `research/outputs/results.json`, `research/outputs/table_hard_slice_n1.csv` | `64dfe442bfebc3dd8153d902c41ba21da724016b9e7e189f592e7f92ee98d738` | `67f7d52fdeef5d3ac5bc991d5a5742798c9d49121d8fc22ff0164bb3ea31718a` | 3-decimal metrics and 95% CIs for positives vs. N1 negatives. |
| `table_stress_n4.tex` | `research/outputs/results.json`, `research/outputs/table_stress_n4.csv` | `64dfe442bfebc3dd8153d902c41ba21da724016b9e7e189f592e7f92ee98d738` | `066f7118a2188449d052c7e8b3919ee82b340d810f175b268d743f57ccc18940` | 3-decimal stress FPRs, thresholds, and scores. |
| `table_ablations.tex` | `research/outputs/results.json`, `research/outputs/table_ablations.csv` | `64dfe442bfebc3dd8153d902c41ba21da724016b9e7e189f592e7f92ee98d738` | `debc273a237cdc7b64fa580c38f3cdd05d1a9cc97f86bbe75bed1788732ab75f` | 3-decimal deltas and CIs (ngrams_only raw delta 0.010456 = +0.010 / +0.0105 in CSV). |
| `table_r5_cli_demo.tex` | `research/outputs/table_r5_cli_demo.csv`, `research/outputs/results.json` | `3dc9f6896e38c62791e7f1a3b5cdeef2412f56b95341550c9f34b597b1f8d65f` | `b99eb092c862a36151c5ed220f9241bd845491eadda3bb4fc7f18a8562e153ab` | Exact CLI exit codes, categories, and one-line verdicts. |
