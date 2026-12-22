# planner — run 20261218-planner-all

ctx 65536, max_tokens 32768, effort high, repeats 2

| Model | Score (mean ± sd of task means) | Worst task | Exact | Tests | Bad answers | Median wall s | Median out tok | Gen tok/s | VRAM peak MiB | n-cpu-moe |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| qwen4-35b-a3b | 86.7 ± 13.9 (n=20) | pl-x2-cache (50) | 15/16 | — | 0/40 | 48 | 3484 | 73.2 | 14472 | 23 |
| qwen4-35b-a3b-gsq | 86.9 ± 14.6 (n=20) | pl-p11-kv-store (46) | 16/16 | — | 1/40 | 48 | 3971 | 88.2 | 14567 | 17 |
| swift-qwen4-35b-a3b | 74.6 ± 23.3 (n=20) | pl-p05-smp-bringup (33) | 15/16 | — | 4/40 | 47 | 3558 | 77.1 | 14691 | 21 |
| inkling-2-mini | 80.6 ± 26.5 (n=20) | pl-x6-rta (0) | 14/16 | — | 1/40 | 145 | 11353 | 84.4 | 14441 | — |
| gemma-4-26b-a4b | 69.2 ± 22.4 (n=20) | pl-p02-async-runtime (33) | 14/16 | — | 2/40 | 36 | 2962 | 84.8 | 14065 | 10 |
| ornith-1.5-35b-a3b | 59.0 ± 26.7 (n=20) | pl-p02-async-runtime (0) | 12/16 | — | 3/40 | 32 | 2858 | 105.9 | 13798 | 18 |

Ranking: qwen4-35b-a3b-gsq > qwen4-35b-a3b > inkling-2-mini > swift-qwen4-35b-a3b > gemma-4-26b-a4b > ornith-1.5-35b-a3b

## Per task (mean score)

| Task | qwen4-35b-a3b | qwen4-35b-a3b-gsq | swift-qwen4-35b-a3b | inkling-2-mini | gemma-4-26b-a4b | ornith-1.5-35b-a3b |
| --- | --- | --- | --- | --- | --- | --- |
| pl-x1-schedule | 100 | 100 | 100 | 100 | 50 | 100 |
| pl-x2-cache | 50 | 100 | 100 | 100 | 100 | 50 |
| pl-x3-paging | 100 | 100 | 100 | 100 | 100 | 50 |
| pl-x4-buddy | 100 | 100 | 50 | 100 | 100 | 100 |
| pl-x5-litmus | 100 | 100 | 100 | 100 | 100 | 100 |
| pl-x6-rta | 100 | 100 | 100 | 0 | 100 | 50 |
| pl-x7-liars | 100 | 100 | 100 | 100 | 100 | 100 |
| pl-x8-bits | 100 | 100 | 100 | 100 | 50 | 50 |
| pl-p01-frame-allocator | 88 | 71 | 58 | 88 | 62 | 54 |
| pl-p02-async-runtime | 75 | 71 | 62 | 71 | 33 | 0 |
| pl-p03-journaling | 88 | 83 | 46 | 96 | 67 | 54 |
| pl-p04-riscv-port | 88 | 83 | 58 | 50 | 42 | 29 |
| pl-p05-smp-bringup | 62 | 88 | 33 | 29 | 58 | 58 |
| pl-p06-cap-ipc | 92 | 79 | 67 | 67 | 62 | 54 |
| pl-p07-cpp-to-rust | 96 | 88 | 83 | 92 | 58 | 75 |
| pl-p08-mpmc-queue | 75 | 100 | 92 | 96 | 79 | 21 |
| pl-p09-tcpip | 83 | 83 | 92 | 71 | 67 | 79 |
| pl-p10-latency | 75 | 71 | 54 | 83 | 54 | 58 |
| pl-p11-kv-store | 88 | 46 | 50 | 96 | 58 | 62 |
| pl-p12-wayland-shell | 75 | 75 | 46 | 75 | 42 | 33 |