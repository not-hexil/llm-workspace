# fast — run 20261222-1436-fast-all-merged

ctx 131072, max_tokens 8192, effort low, repeats 2

| Model | Score (mean ± sd of task means) | Worst task | Exact | Tests | Bad answers | Median wall s | Median out tok | Gen tok/s | VRAM peak MiB | n-cpu-moe |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| gemma-4-12b | 91.7 ± 9.6 (n=15) | fa-01-log-incidents (67) | 10/10 | — | 0/30 | 3 | 431 | 179.1 | 10766 | — |
| gemma-4-e2b | 67.5 ± 24.4 (n=15) | fa-13-terminal (0) | 6/10 | — | 0/30 | 3 | 496 | 207.1 | 5670 | — |
| lfm2.5-24b-a2b | 77.5 ± 17.7 (n=10) | fa-01-log-incidents (29) | — | — | 1/20 | 29 | 7634 | 275.8 | 13627 | — |
| ternary-bonsai-2.5-27b | 92.1 ± 16.0 (n=10) | fa-02-rfc-summary (46) | — | — | 2/20 | 65 | 5047 | 80.3 | 14498 | — |

Ranking: ternary-bonsai-2.5-27b > gemma-4-12b > lfm2.5-24b-a2b > gemma-4-e2b

## Per task (mean score)

| Task | gemma-4-12b | gemma-4-e2b | lfm2.5-24b-a2b | ternary-bonsai-2.5-27b |
| --- | --- | --- | --- | --- |
| fa-01-log-incidents | 67 | 46 | 29 | 92 |
| fa-02-rfc-summary | 79 | 75 | 83 | 46 |
| fa-03-code-summary | 83 | 67 | 83 | 100 |
| fa-04-meeting-actions | 92 | 88 | 75 | 100 |
| fa-05-release-notes | 100 | 75 | 100 | 100 |
| fa-06-readme | 88 | 83 | 75 | 100 |
| fa-07-migration-guide | 100 | 71 | 75 | 100 |
| fa-08-api-reference | 88 | 71 | 79 | 100 |
| fa-09-pr-description | 88 | 54 | 88 | 96 |
| fa-10-postmortem | 92 | 83 | 88 | 88 |
| fa-11-chart | 100 | 50 | — | — |
| fa-12-diagram | 100 | 50 | — | — |
| fa-13-terminal | 100 | 0 | — | — |
| fa-14-table | 100 | 100 | — | — |
| fa-15-line-chart | 100 | 100 | — | — |