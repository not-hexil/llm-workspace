# analyst — run 20261219-analyst-all

ctx 65536, max_tokens 32768, effort high, repeats 2

| Model | Score (mean ± sd of task means) | Worst task | Exact | Tests | Bad answers | Median wall s | Median out tok | Gen tok/s | VRAM peak MiB | n-cpu-moe |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| qwen4-35b-a3b | 84.7 ± 7.9 (n=12) | an-08-buffer-pool (71) | — | — | 0/24 | 46 | 3334 | 73.8 | 14226 | 23 |
| swift-qwen4-35b-a3b | 72.6 ± 11.0 (n=12) | an-09-async-runtime (58) | — | — | 0/24 | 43 | 3249 | 77.4 | 14369 | 21 |
| ternary-bonsai-2.5-27b | 62.8 ± 21.9 (n=12) | an-02-lfs (17) | — | — | 4/24 | 251 | 19068 | 77.3 | 11601 | — |

Ranking: qwen4-35b-a3b > swift-qwen4-35b-a3b > ternary-bonsai-2.5-27b

## Per task (mean score)

| Task | qwen4-35b-a3b | swift-qwen4-35b-a3b | ternary-bonsai-2.5-27b |
| --- | --- | --- | --- |
| an-01-microkernel-ipc | 75 | 71 | 71 |
| an-02-lfs | 92 | 62 | 17 |
| an-03-numa-alloc | 83 | 83 | 75 |
| an-04-failure-modes | 92 | 83 | 71 |
| an-05-telemetry | 83 | 75 | 75 |
| an-06-rt-control | 100 | 96 | 75 |
| an-07-geo-cart | 79 | 71 | 92 |
| an-08-buffer-pool | 71 | 62 | 42 |
| an-09-async-runtime | 79 | 58 | 62 |
| an-10-ota | 88 | 79 | 79 |
| an-11-erasure-storage | 83 | 58 | 25 |
| an-12-plugin-sandbox | 92 | 71 | 71 |