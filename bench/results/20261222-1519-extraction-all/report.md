# extraction — run 20261222-1519-extraction-all

ctx 32768, max_tokens 8192, effort low, repeats 2

| Model | Score (mean ± sd of task means) | Worst task | Exact | Tests | Bad answers | Median wall s | Median out tok | Gen tok/s | VRAM peak MiB | n-cpu-moe |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| gemma-4-12b | 98.1 ± 2.0 (n=12) | ex-02-advisory (95) | — | — | 0/24 | 2 | 531 | 270.8 | 9469 | — |
| lfm2.5-24b-a2b | 89.5 ± 10.3 (n=12) | ex-10-cloud-region (59) | — | — | 0/24 | 17 | 4940 | 286.2 | 11971 | — |
| gemma-4-e2b | 73.4 ± 17.9 (n=12) | ex-03-dependencies (33) | — | — | 0/24 | 3 | 515 | 212.9 | 4858 | — |
| nanbeige4.3-3b | 86.9 ± 14.6 (n=12) | ex-05-incident (50) | — | — | 1/24 | 38 | 3292 | 87.9 | 7908 | — |

Ranking: gemma-4-12b > lfm2.5-24b-a2b > nanbeige4.3-3b > gemma-4-e2b

## Per task (mean score)

| Task | gemma-4-12b | lfm2.5-24b-a2b | gemma-4-e2b | nanbeige4.3-3b |
| --- | --- | --- | --- | --- |
| ex-01-acquisition | 100 | 98 | 81 | 91 |
| ex-02-advisory | 95 | 89 | 37 | 89 |
| ex-03-dependencies | 100 | 90 | 33 | 97 |
| ex-04-people | 97 | 99 | 79 | 95 |
| ex-05-incident | 100 | 85 | 79 | 50 |
| ex-06-research | 100 | 93 | 79 | 88 |
| ex-07-supply-chain | 100 | 83 | 70 | 63 |
| ex-08-open-source | 97 | 91 | 90 | 95 |
| ex-09-funding | 100 | 97 | 78 | 92 |
| ex-10-cloud-region | 97 | 59 | 86 | 83 |
| ex-11-denial | 96 | 98 | 87 | 100 |
| ex-12-vuln-chain | 95 | 92 | 84 | 100 |