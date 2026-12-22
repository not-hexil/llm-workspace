# ui — run 20261219-0909-ui-all

ctx 65536, max_tokens 32768, effort medium, repeats 3

| Model | Score (mean ± sd of task means) | Worst task | Exact | Tests | Bad answers | Median wall s | Median out tok | Gen tok/s | VRAM peak MiB | n-cpu-moe |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| qwen4-35b-a3b | 74.5 ± 18.4 (n=2) | ui-shell (56) | — | — | 2/6 | 485 | 32956 | 73.4 | 14217 | 23 |
| swift-qwen4-35b-a3b | 88.5 ± 0.9 (n=2) | ui-blog (88) | — | — | 1/6 | 808 | 39600 | 76.9 | 14369 | 21 |
| gemma-4-26b-a4b | 53.1 ± 22.1 (n=2) | ui-shell (31) | — | — | 0/6 | 213 | 14062 | 81.7 | 14077 | 10 |
| muse-glimmer-30b | 54.8 ± 13.3 (n=2) | ui-shell (42) | — | — | 0/6 | 143 | 7043 | 55.3 | 13322 | — |
| inkling-2-mini | 84.1 ± 3.5 (n=2) | ui-shell (81) | — | — | 5/6 | 1800 | 122820 | 79.4 | 15771 | — |
| ornith-1.5-35b-a3b | 61.0 ± 8.9 (n=2) | ui-shell (52) | — | — | 0/6 | 233 | 19175 | 99.7 | 13743 | 18 |

Ranking: swift-qwen4-35b-a3b > inkling-2-mini > qwen4-35b-a3b > ornith-1.5-35b-a3b > muse-glimmer-30b > gemma-4-26b-a4b

## Per task (mean score)

| Task | qwen4-35b-a3b | swift-qwen4-35b-a3b | gemma-4-26b-a4b | muse-glimmer-30b | inkling-2-mini | ornith-1.5-35b-a3b |
| --- | --- | --- | --- | --- | --- | --- |
| ui-shell | 56 | 89 | 31 | 42 | 81 | 52 |
| ui-blog | 93 | 88 | 75 | 68 | 88 | 70 |