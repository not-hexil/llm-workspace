# Task pl-p10-latency

## Prompt

After upgrading a Rust gRPC service's dependencies (tokio, tonic, allocator), p99 latency went from 8 ms to
30 ms while p50 is unchanged. Plan the investigation step by step, from cheapest to most expensive.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Reproduce with a controlled load test and bisect the dependency upgrade (one crate at a time / cargo lockfile bisect)
2. Separates queueing from service time (tail at low load vs high load, tracing spans per stage)
3. Checks blocking work on async executor threads (tokio-console, blocking detection)
4. Profiles tails specifically: off-CPU/latency profiling, perf/eBPF, allocator behaviour
5. Considers runtime config changes (worker threads, LIFO slot, cooperative budgeting) introduced by the upgrade
6. Defines a stop criterion and verification (before/after histograms, not averages)

## Answers

### Answer A

There's no codebase in the workspace, so this is a planning exercise. Here's the investigation plan, ordered from cheapest to most expensive.

## Symptom analysis (do this first, costs ~nothing)

**p50 unchanged, p99 up ~4x** is a classic tail-latency signature. It almost always points to one of:

1. **Occasional stalls** — allocator contention/fragmentation, thread-parking, or lock contention that only hits some requests
2. **GC-like/background work** (tokio's reactor, allocator arena growth,jemalloc decay) firing periodically
3. **Config change** — worker thread count, `RUSTFLAGS`, or allocator feature flags that affect contention paths

Key clue: p50 unchanged means the *fast path* didn't regress. Something in the *slow path* got worse.

## Step-by-step plan

### Step 1 — Reproduce and confirm (cheapest)
- Re-run the benchmark/load test that showed the regression. Confirm 30 ms p99 is stable and not a noisy-neighbor artifact.
- Check p95 and p999 alongside p99. If p95 is flat and only p999 moved, it's a rare event (e.g., periodic work); if p95+ both moved, it's systemic contention.

### Step 2 — Read the changelogs/diffs (cheap, no runtime cost)
- Diff `Cargo.lock` between the two builds:
  ```bash
  git diff HEAD~1 Cargo.lock   # or diff against the known-good lockfile
  ```
- Look specifically at:
  - **tokio**: major/minor bump? Check changelog for scheduler changes (e.g., work-stealing tweaks, `LocalSet` behavior, timer wheel changes).
  - **tonic**: check for default feature changes (e.g., `runtime` feature, compression defaults, HTTP/2 window sizes, TLS backend).
  - **allocator**: this is the prime suspect. If you switched or bumped jemalloc/mimalloc, check for:
    - `background_thread` feature toggles
    - arena/decay tuning changes
    - version bumps with known tail-latency regressions

### Step 3 — Bisect the dependencies (cheap–moderate)
- Revert each dependency one at a time in a branch and re-run the benchmark:
  1. Revert allocator only → measure
  2. Revert tokio only → measure
  3. Revert tonic only → measure
- This isolates the culprit in ~3 test runs. If it's the allocator, also try pinning the *previous* version and the *next* version to distinguish "new version regression" from "upgrade-related."

### Step 4 — Compare build metadata (cheap)
- ```bash
  cargo tree -d          # duplicate deps introduced?
  cargo build --timings  # compile-time changes can hint at feature flips
  ```
- Check `target/.fingerprint` diffs or `cargo metadata` for feature-flag changes (e.g., a dep pulled in `rt-multi-thread` where it didn't before, or lost `asm`, gaining a slower code path).

### Step 5 — Profile under load (moderate cost)
- Run the load test under a profiler and diff flamegraphs:
  - **CPU**: `perf record -g` / `cargo flamegraph` — look for allocator functions (`je_malloc`, `mi_malloc`, `__libc_malloc`) dominating tails, or tokio scheduler spin/park overhead.
  - **Off-CPU**: `perf sched`, or async-profiler-style wall-clock profiles — tail latency often shows up as *parking/blocking*, not CPU burn.
  - **Memory**: compare allocator stats (`jemalloc` stats via `MALLOC_CONF=stats_print:true`, or `mallctl`) — look at `retained`, `metadata`, `resident` for fragmentation.

### Step 6 — Microbenchmark the suspect in isolation (moderate–expensive)
- Once you've narrowed to one crate, write a minimal repro (e.g., a tokio + tonic echo benchmark, or an alloc/free churn benchmark) to confirm the regression in a controlled setting and rule out interaction effects.

### Step 7 — Expensive last resorts
- **Roll back all three and re-introduce one by one** in production/staging with canary traffic (only if steps 1–6 don't isolate it).
- **Instrument with tracing**: add `tracing` spans around the request lifecycle (accept → decode → handler → encode → send) and compare span durations pre/post upgrade. This localizes *where* in the pipeline the 22 ms extra lands.

## Most likely outcome (my bet)

Given "allocator" is explicitly in the upgrade list and p50 is flat: **allocator change**. Common culprits:
- jemalloc version bump with different `lg_dirty_mult` / decay defaults → occasional large purge pauses
- Switch to a new allocator without `background_thread` enabled → decay work runs inline on request threads
- A feature flag flip (e.g., `--cfg` changes) disabling an optimized path

**Start with Step 3a (revert allocator only)** after Step 2 confirms what changed — it's the highest-probability, lowest-cost experiment.

### Answer B

I checked `/work` — there's no Rust/gRPC repo here (only `.home/`), so there's nothing to run or diff locally. Here's the investigation plan, ordered cheapest → most expensive. The key diagnostic signal: **p50 unchanged, p99 4x worse** means the median path is fine, so the regression is almost certainly in something that only bites the slow tail — memory stalls, scheduler/scheduling delay, lock contention, throttling, or rare-path work — not raw CPU throughput. That shapes the ordering below.

## Phase 0 — Verify the measurement (free)
Before touching code, confirm the regression is real and comparable:
- **Histogram resolution**: `histogram_quantile` over coarse Prometheus buckets can manufacture tail jumps. Check raw histogram buckets or an HDR histogram from the client side.
- **Comparability**: same load level, same endpoints, same instances, same time-of-day. A p99 shift can come from added QPS or a new slow endpoint, not the upgrade.
- **Confirm the upgrade actually landed**: `git diff Cargo.lock`, `cargo tree -d` (duplicate/incompatible versions), and the toolchain (`rustc --version`, base Docker image, glibc). A "dep upgrade" often silently bumps transitive deps (hyper, h2, prost, rustls, mio) or the compiler.

## Phase 1 — Static analysis (free, ~1 hour)
- Read release notes / changelogs for the three upgrades; grep issue trackers for "latency", "tail", "regression". Known issues are common for allocator and runtime bumps.
- Audit feature flags and build config: `.cargo/config.toml`, `RUSTFLAGS`, LTO, `target-cpu`, `panic=abort`. Allocator swaps frequently change default features (e.g. jemalloc `background_threads`, `dirty_decay_ms`; mimalloc deferred free).
- Check tokio runtime construction: `worker_threads`, `rt-multi-thread` vs `current_thread`, stack size, blocking-pool usage. Check tonic: codec, compression, TLS backend, HTTP/2 settings, connection pooling.
- Verify the new allocator is actually linked: `nm -D binary | grep -i 'malloc\|je_\|mi_'`.

## Phase 2 — Cheap runtime observation (minutes, no rebuild)
Tail-only latency usually lives **off-CPU**, so look there first:
- **CPU throttling** (classic p99-only killer in containers): `cat /sys/fs/cgroup/cpu.stat` → `nr_throttled`, `throttled_usec`.
- **Page faults / memory stalls**: `/proc/<pid>/stat` minor faults, `/proc/vmstat` (`allocstall`, `compact_stall`, `pgscan*`) — allocator changes make fragmentation/paging regressions very plausible.
- **Scheduler**: `pidstat -w`, `perf sched record` for run-queue delay; check CPU steal in cloud environments.
- Slice existing metrics/tracing by endpoint and instance: is the p99 jump uniform or concentrated?

## Phase 3 — Short sampling profiles (cheap, 5–10 min)
- `perf stat -p <pid> -- sleep 60` — context switches, page faults, cache misses, stalled cycles before/after.
- `perf record -F 99 -g -p <pid>` for 30–60 s under load → on-CPU flamegraph. (Expected to look *similar* pre/post, which itself is informative: it points you off-CPU.)
- If available, `bcc`/`bpftrace`: **off-CPU flamegraph**, `runqlat`, `futex` counts. This is where a tokio scheduler or allocator change would show up as waiting.

## Phase 4 — A/B isolation in staging (the decisive experiment)
This is the most reliable step, so do it before anything more exotic:
- Reproduce load with a fixed generator (ghz/k6/oha) on identical hardware, high-resolution histograms, and **revert one dependency at a time** against the old lockfile (`cargo update -p tokio --precise <old>` etc.). Binary-search the three suspects.
- Quick allocator probes without rebuilding: `MALLOC_CONF=background_thread:false,dirty_decay_ms:0` (jemalloc) or env overrides for mimalloc — if p99 recovers, you've localized it.
- Runtime probes: vary `worker_threads`, try `current_thread` vs multi-thread; for tonic, test HTTP/1.1 vs h2 and TLS on/off to split transport vs codec.

## Phase 5 — Deep profiling (expensive, last resort)
Only after Phases 0–4 fail to localize:
- Allocation tracing: `heaptrack`, `dhat`, jemalloc profiling builds, or `valgrind --tool=massif/callgrind` (very slow — staging only).
- `perf lock`, `strace -c -f -e trace=futex,epoll_wait` for syscall-count regressions (e.g. a runtime change waking threads more often).
- `tcpdump`/Wireshark on the gRPC port for HTTP/2-level issues: window updates, GOAWAY, ping RTT, connection churn.
- Distributed tracing to attribute the extra milliseconds to a specific span (queue wait vs codec vs downstream).

## Decision tree at the end
- **Allocator A/B recovers p99** → investigate fragmentation/decay settings, arena count, background threads.
- **Tokio A/B recovers it** → scheduler analysis: off-CPU profiles, worker/thread counts, task wake-up patterns.
- **Tonic A/B recovers it** → transport/codec: HTTP/2 config, TLS, compression, connection reuse.
- **None reproduce** → re-open Phase 0: measurement artifact, environment drift (kernel/glibc/cgroup), or load-pattern change.

Rule of thumb throughout: **cheapest static checks first, then existing telemetry, then short sampling, then controlled A/B, then heavy profilers** — and because this is a tail-only regression, prioritize off-CPU/memory/scheduling evidence over on-CPU flamegraphs.

### Answer C

The workdir is empty, so this is a pure planning task. Here's the investigation plan, ordered by cost (cheapest first). The key diagnostic signal: **p50 unchanged + p99 regressed** means the regression is on a *rare path*, not the common one — that rules out uniform codegen issues and points at allocators, scheduling contention, or rare-event stalls.

## Phase 1 — Free: observe, read, diff (minutes)

1. **Rule out confounders.** Did p99 jump at the exact deploy moment, or drift? All instances or some? Any traffic-pattern, kernel, container-runtime, or host changes bundled with the upgrade? Correlation ≠ causation — eliminate environment first.
2. **Read the version diffs.** Get exact before/after versions from the lockfile (`git diff Cargo.lock`). Read changelogs/release notes for all three crates *and their transitive deps* (tonic pulls hyper/h2/tower; tokio features matter). Search each crate's issue tracker for known p99/tail regressions in those version ranges.
3. **Diff feature flags and build config.** `cargo tree` before/after: did the upgrade silently enable new features (e.g., tokio `io-uring`, different TLS backend, compression)? Did CI build flags change (opt-level, LTO, target-cpu, toolchain version) in the same PR?
4. **Check the allocator switch specifically.** jemalloc→mimalloc→system-malloc switches are the #1 suspect for p99-only changes: decay/purge threads, arena growth, and page-fault behavior hit the tail, not the median. Check for THP/madvise interactions if containers are involved.

## Phase 2 — Cheap: isolate by bisection (minutes–hours)

5. **Revert one dependency at a time** in a test environment under fixed load: allocator alone, then tokio, then tonic. Run a load test with enough samples to measure p99 reliably (p99 needs ~1000+ samples in the tail window).
6. **If reverting is entangled** (tonic may force a tokio version), bisect the lockfile or use `[patch]`/exact pins to decouple them.

## Phase 3 — Moderate: observability (hours)

7. **Find *where* the 22 ms lives.** Add/enable tracing: tonic interceptor spans, tokio-console (task poll latency, worker busy time), tracing histograms per stage (deserialize → handler → serialize → write).
8. **Hunt async blockers.** A classic p99-only killer: a blocking call (file I/O, `std::sync` lock, DNS) inside an async fn, or tokio blocking-pool saturation. Check off-CPU time and blocking-pool queue depth.
9. **tonic specifics if it's the culprit:** HTTP/2 flow-control/window settings, connection pooling/keepalive, TLS session resumption, rare large-message paths.

## Phase 4 — Expensive: profiling (hours–days)

10. **Continuous profiling under load** (pyroscope/perf), old vs new binary, flamegraph diff focused on tail samples. Watch for: mmap/munmap churn, page faults, allocator purge/decay work, rare large-allocation paths.
11. **Allocator-level tools:** jemalloc stats/mallctl, heaptrack/dhat for allocation-count diffs. Test allocator tuning (decay time, `MALLOC_ARENA_MAX`) as a cross-check.
12. **Kernel-level:** eBPF/bpftrace off-CPU analysis, `perf sched`, syscall latency (write/fsync/futex) old vs new.
13. **Criterion microbenchmarks** on the suspected hot path (framing, serialization, alloc patterns) to confirm at unit scale.

## Phase 5 — Last resort (days)

14. **Full dependency-tree bisection** if the three upgrades interact and Phase 2 was inconclusive.
15. **Mitigation:** pin the offending crate to the last good version (or apply config workaround), file an upstream issue with a minimal repro, and re-baseline monitoring.

**My bet, given the symptoms:** the allocator change is first suspect (p99-only is its signature), tokio scheduler/blocking-pool second, tonic third. Phase 2 step 5 will likely identify it within an hour.

### Answer D

# Investigation Plan: p99 Regression After Dependency Upgrades

## 0. Frame the problem first (free, 5 min)

The signature — **p50 unchanged, p99 up 3.75×** — tells you a lot before touching code:

- It's **not** a uniform slowdown (allocator/page-fault regression hitting every call would shift p50 too).
- It's a **tail event**: something that affects a small fraction of requests — GC-like pauses, lock contention under load, worker starvation, batching/scheduling quirks, or a slow path taken rarely.
- Suspect ranking given your upgrades: **tokio scheduler changes** (work-stealing, task budgeting, I/O driver) > **allocator** (fragmentation/jemalloc config, rarely affects p50) > **tonic** (codegen, HTTP/2 flow control, connection pooling).

---

## Step 1 — Confirm and characterize (cheapest: ~15 min, no code changes)

- Verify the regression is real and stable: compare latency histograms (not just p50/p99) at the same QPS. A shift in p99 with flat p50 can also be a histogram/percentile-calculation artifact.
- Plot the full distribution: did p99 move as a discrete bump (e.g., a cluster of requests at ~30–50 ms) or a continuous stretch? A discrete mode suggests a *specific slow path* (timeout, retry, connection re-establishment); a continuous stretch suggests contention/starvation.
- Check whether the latency increase scales with load or is constant per-request. Constant → per-request work; load-dependent → contention.
- Correlate with other signals: CPU utilization, context switches, GC (if Rust, skip GC — look at allocator stats instead), connection counts.

## Step 2 — Bisect the dependency changes (cheap, mechanical)

Revert **one dependency at a time** in a staging/repro environment and re-measure. With three suspects this is 3 test runs — far cheaper than any profiling.

- If reverting **allocator** fixes it → allocator config change (e.g., jemalloc → mimalloc, arena settings, thread-caching).
- If reverting **tonic** fixes it → check tonic changelog for HTTP/2 window changes, `keepalive` defaults, codec changes, or generated-code differences.
- If reverting **tokio** fixes it → see Step 4.
- Bonus: check the lockfile diff for **transitive** upgrades you didn't intend (e.g., `tokio` pull changed `mio`, `hyper`, `h2`, or `libc` versions). Run `cargo tree -d` and `cargo update` review — often the "one upgrade" is actually five.

## Step 3 — Read the changelogs / release notes (cheap, ~30 min)

Targeted grep for tail-latency-relevant changes:

- **tokio**: scheduler work-stealing changes, `worker_threads` default, cooperative budgeting, I/O driver (signal handling, `poll_aio`), timer wheel changes.
- **tonic**: default connection keepalive/pooling, HTTP/2 initial window size, `load_shed` / concurrency limits, compression defaults.
- **allocator**: thread-cache sizes, decay settings, new allocation paths for small objects.

This often converts a guess into a known regression with an existing issue/fix.

## Step 4 — Controlled experiments (moderate cost)

Based on Step 2/3 findings, flip individual knobs rather than whole dependencies:

- **Tokio**: fix worker threads (`worker_threads(N)`), test `current_thread` runtime vs multi-thread, adjust `event_interval`/global queue budget, check whether the I/O driver or timers changed behavior.
- **Tonic**: pin HTTP/2 settings (window sizes, keepalive interval), test connection-per-task vs pooled, disable/enable compression.
- **Allocator**: switch backends or tune `mimalloc`/`jemalloc` options; run with `MALLOC_CONF=stats` / jemalloc profiling to see if allocation behavior changed for the request hot path.

Each experiment is cheap and isolates the variable cleanly.

## Step 5 — Profiling the tail (more expensive, targeted)

Only after narrowing suspects:

- **CPU profiling with flame graphs**: `perf` / `flamegraph` on production-like load — but note tail latency often comes from *waiting*, not CPU. Look for off-CPU time too.
- **Off-CPU / blocking analysis**: `async-profiler`-style or eBPF-based tools (e.g., `bpftrace`, `pixie`) to find where tasks block — scheduler starvation, lock waits, futex contention.
- **Tracing**: add `tracing` spans around request handling; compare span-level latency distributions pre/post upgrade to find *which stage* grew (accept → deserialize → handler → encode → send). This localizes the regression to a layer.

## Step 6 — Minimal reproduction (most expensive, last resort)

- Build a minimal bench harness reproducing the workload (same QPS, message sizes, concurrency) with old vs new dependency sets, measured in isolation.
- Use `criterion` + a load generator (ghz for gRPC) to get clean percentile comparisons without production noise.
- This is where you'd A/B tokio versions precisely and file upstream issues with reproducible data.

---

## Decision summary

| Step | Cost | What it rules in/out |
|---|---|---|
| 0. Characterize distribution | ~free | Artifact vs real; discrete vs continuous tail |
| 1. Dependency bisect | low | Which of the 3 deps caused it |
| 2. Changelog review | low | Known regression, intended fix |
| 3. Knob experiments | medium | Exact config/behavior change |
| 4. Profiling (on/off-CPU, tracing) | medium-high | Which code path/stage regressed |
| 5. Minimal repro + benchmark | high | Root cause, upstream report |

**Most likely outcome given the evidence:** a tokio scheduler/IO change (or a transitive `mio`/`hyper` bump) causing occasional task starvation or delayed I/O wakeups — which hits the tail while leaving median requests untouched. Start with Steps 0–2; they're nearly free and usually decisive.
