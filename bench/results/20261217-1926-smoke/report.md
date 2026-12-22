# smoke — run 20261217-1926-smoke

ctx 32768, max_tokens 4096, effort low, repeats 1

| Model | Score (mean ± sd of task means) | Worst task | Exact | Tests | Bad answers | Median wall s | Median out tok | Gen tok/s | VRAM peak MiB | n-cpu-moe |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| qwen4-35b-a3b | 88.9 ± 15.7 (n=3) | smoke-rubric (67) | 1/1 | 1/1 | 0/3 | 6 | 134 | 70.5 | 12776 | 25 |
| gpt-oss-20b | 94.4 ± 7.9 (n=3) | smoke-rubric (83) | 1/1 | 1/1 | 0/3 | 1 | 255 | 219.1 | 12742 | None |
| gemma-4-12b | 61.1 ± 43.7 (n=3) | smoke-exact (0) | 0/1 | 1/1 | 1/3 | 5 | 833 | 178.3 | 12742 | None |

Ranking: gpt-oss-20b > qwen4-35b-a3b > gemma-4-12b

## Per task (mean score)

| Task | qwen4-35b-a3b | gpt-oss-20b | gemma-4-12b |
| --- | --- | --- | --- |
| smoke-exact | 100 | 100 | 0 |
| smoke-rubric | 67 | 83 | 83 |
| smoke-check | 100 | 100 | 100 |