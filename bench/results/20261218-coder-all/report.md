# coder — run 20261218-coder-all

ctx 65536, max_tokens 32768, effort high, repeats 1

| Model | Score (mean ± sd of task means) | Worst task | Exact | Tests | Bad answers | Median wall s | Median out tok | Gen tok/s | VRAM peak MiB | n-cpu-moe |
| --- | --- | --- | --- | --- | --- | --- | --- | --- | --- | --- |
| flint-v1.1 | 71.4 ± 38.0 (n=18) | co-r09-kernel-int3 (0) | — | 13/18 | 5/18 | 541 | 40714 | 80.8 | 14712 | 26 |
| inkling-2-mini | 68.1 ± 42.9 (n=18) | co-r09-kernel-int3 (0) | — | 12/18 | 4/18 | 321 | 25610 | 82.1 | 14428 | — |
| inkling-2-mini-gsq | 82.5 ± 33.8 (n=18) | co-r09-kernel-int3 (0) | — | 15/18 | 2/18 | 231 | 23708 | 117.6 | 12604 | — |
| ornith-1.5-35b-a3b | 54.2 ± 39.9 (n=18) | co-r06-futex-mutex (0) | — | 9/18 | 4/18 | 218 | 18334 | 100.2 | 13794 | 18 |
| swift-qwen4-35b-a3b | 80.3 ± 31.9 (n=18) | co-r06-futex-mutex (20) | — | 14/18 | 0/18 | 145 | 10074 | 77.4 | 14376 | 21 |
| qwen4-35b-a3b | 77.5 ± 38.1 (n=18) | co-r09-kernel-int3 (0) | — | 14/18 | 3/18 | 257 | 18185 | 73.8 | 14215 | 23 |

Ranking: inkling-2-mini-gsq > swift-qwen4-35b-a3b > qwen4-35b-a3b > flint-v1.1 > inkling-2-mini > ornith-1.5-35b-a3b

## Per task (mean score)

| Task | flint-v1.1 | inkling-2-mini | inkling-2-mini-gsq | ornith-1.5-35b-a3b | swift-qwen4-35b-a3b | qwen4-35b-a3b |
| --- | --- | --- | --- | --- | --- | --- |
| co-r01-spsc-ring | 90 | 85 | 90 | 85 | 85 | 90 |
| co-r02-frame-bitmap | 85 | 100 | 100 | 100 | 100 | 90 |
| co-r03-pt-walker | 100 | 100 | 95 | 100 | 100 | 100 |
| co-r04-elf64 | 100 | 100 | 100 | 15 | 100 | 100 |
| co-r05-slab | 80 | 95 | 85 | 85 | 85 | 95 |
| co-r06-futex-mutex | 95 | 100 | 100 | 0 | 20 | 95 |
| co-r07-vma | 30 | 25 | 25 | 15 | 100 | 100 |
| co-r08-gpt | 95 | 100 | 100 | 95 | 100 | 100 |
| co-r09-kernel-int3 | 0 | 0 | 0 | 15 | 100 | 0 |
| co-c01-ebr | 90 | 0 | 95 | 0 | 90 | 0 |
| co-c02-intrusive-list | 0 | 100 | 100 | 85 | 25 | 100 |
| co-c03-fixed-pool | 95 | 100 | 100 | 100 | 100 | 100 |
| co-c04-mpmc | 0 | 25 | 95 | 20 | 20 | 0 |
| co-c05-mmap-file | 100 | 100 | 100 | 25 | 100 | 100 |
| co-c06-timer-wheel | 100 | 100 | 100 | 100 | 100 | 100 |
| co-k01-buddy | 95 | 0 | 100 | 25 | 100 | 95 |
| co-k02-ticket-lock | 100 | 95 | 100 | 90 | 20 | 100 |
| co-k03-ksnprintf | 30 | 0 | 0 | 20 | 100 | 30 |