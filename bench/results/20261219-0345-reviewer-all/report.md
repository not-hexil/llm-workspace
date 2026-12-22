# reviewer — run 20261219-0345-reviewer-all

ctx 65536, max_tokens 32768, effort high, repeats 2

| Model | Score (mean ± sd of task means) | Worst task | Exact | Tests | Bad answers | Median wall s | Median out tok | Gen tok/s | VRAM peak MiB | n-cpu-moe |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| gpt-oss-20b | 74.9 ± 13.7 (n=15) | rv-11-design-cache (53) | — | — | 0/30 | 29 | 5996 | 211.3 | 13048 | — |
| gemma-4-26b-a4b-gpu | 87.3 ± 9.3 (n=15) | rv-05-cpp-spsc (62) | — | — | 0/30 | 30 | 4376 | 150.1 | 14292 | — |
| muse-glimmer-30b | 86.1 ± 13.9 (n=15) | rv-05-cpp-spsc (54) | — | — | 0/30 | 78 | 4353 | 56.0 | 13326 | — |
| inkling-2-mini | 97.6 ± 4.4 (n=15) | rv-11-design-cache (86) | — | — | 0/30 | 162 | 13146 | 84.1 | 14445 | — |
| inkling-2-mini-gsq | 95.6 ± 6.0 (n=15) | rv-02-rust-oncebox (80) | — | — | 0/30 | 88 | 10686 | 122.2 | 12613 | — |
| ternary-bonsai-2.5-27b | 83.9 ± 16.8 (n=15) | rv-05-cpp-spsc (29) | — | — | 1/30 | 136 | 10778 | 79.8 | 11594 | — |

Ranking: inkling-2-mini > inkling-2-mini-gsq > gemma-4-26b-a4b-gpu > muse-glimmer-30b > ternary-bonsai-2.5-27b > gpt-oss-20b

## Per task (mean score)

| Task | gpt-oss-20b | gemma-4-26b-a4b-gpu | muse-glimmer-30b | inkling-2-mini | inkling-2-mini-gsq | ternary-bonsai-2.5-27b |
| --- | --- | --- | --- | --- | --- | --- |
| rv-01-rust-rawbuf | 74 | 89 | 70 | 100 | 94 | 80 |
| rv-02-rust-oncebox | 62 | 80 | 62 | 100 | 80 | 73 |
| rv-03-rust-ffi | 84 | 82 | 82 | 100 | 94 | 90 |
| rv-04-cpp-cache | 85 | 100 | 100 | 100 | 100 | 100 |
| rv-05-cpp-spsc | 57 | 62 | 54 | 94 | 94 | 29 |
| rv-06-cpp-worker | 74 | 89 | 85 | 89 | 89 | 94 |
| rv-07-kernel-irq-lock | 67 | 88 | 89 | 100 | 100 | 82 |
| rv-08-kernel-rcu | 94 | 100 | 100 | 100 | 100 | 90 |
| rv-09-kernel-dma-ring | 80 | 82 | 89 | 100 | 100 | 80 |
| rv-10-design-lease-lock | 57 | 86 | 94 | 100 | 100 | 76 |
| rv-11-design-cache | 53 | 86 | 80 | 86 | 86 | 93 |
| rv-12-design-idempotency | 75 | 94 | 100 | 100 | 100 | 88 |
| rv-13-rust-async | 70 | 94 | 90 | 100 | 100 | 89 |
| rv-14-cpp-ub | 100 | 95 | 95 | 100 | 100 | 100 |
| rv-15-rust-bank | 90 | 82 | 100 | 95 | 95 | 95 |