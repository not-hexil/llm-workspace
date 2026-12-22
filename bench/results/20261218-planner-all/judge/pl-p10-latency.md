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

No Rust project exists in `/work`, so here's the investigation plan for your scenario.

## The key signal first

**p50 unchanged + p99 regressed = tail latency problem, not throughput.** This usually means occasional stalls — allocator contention, scheduler pauses, blocking calls, or HTTP/2 flow-control/window behavior — not a uniform slowdown. That narrows the hunt considerably.

## Plan: cheapest → most expensive

### Step 0 — Validate the baseline (minutes, ~free)
- Confirm both numbers came from the **same harness, hardware, and load profile** (same request mix, same concurrency, warm cache).
- Re-run the old and new builds back-to-back in the same environment. If p99 doesn't reproduce, you're chasing a measurement artifact, not a regression.

### Step 1 — Diff what actually changed (minutes, ~free)
- `git diff Cargo.lock` (or `cargo tree` before/after) to see **exact** version deltas, not just "tokio, tonic, allocator were upgraded."
- A minor tokio bump (e.g., 1.33 → 1.38) can change scheduler internals; a tonic minor can change HTTP/2 defaults. Read the changelogs for those specific version ranges.
- Check whether the allocator change was a *swap* (glibc → jemalloc/mimalloc) vs. a version bump — these have very different failure modes.

### Step 2 — Bisect the lockfile (minutes each, cheap)
- Revert **one dependency at a time** (or use `git bisect` over commits touching `Cargo.lock`) and re-run the benchmark.
- This is the single highest-signal step: it isolates the culprit in a handful of runs. Prioritize the allocator first (most likely given the p99-only signature), then tokio, then tonic.

### Step 3 — Audit runtime/behavior defaults (an hour, cheap)
Things version bumps silently change:
- **tokio**: `worker_threads` count, `multi_thread` vs `current_thread`, blocking-pool size, whether code now uses `spawn_blocking` or `block_in_place`.
- **tonic/hyper/tower**: HTTP/2 flow-control window sizes, connection pooling/keepalive settings, compression defaults, max message size.
- **allocator**: jemalloc arenas/dirty-page decay, tcache settings; env vars like `MALLOC_ARENA_MAX`.

### Step 4 — Measure where the tail time goes (hours, moderate)
- Profile **tail requests specifically**: `perf record` under load and compare flamegraphs of old vs new; or sample with tokio-console / taskstats.
- Check for: long GC-like pauses, page faults (allocator `madvise`/decay changes), mutex contention, syscall spikes.

### Step 5 — Allocator deep-dive (hours, moderate)
- If step 2/4 points at the allocator: enable jemalloc stats/profiling (`opt.prof`, `MALLCONF`), compare allocation latency distributions, and test system allocator vs the new one on the same workload.
- Test whether the regression is fragmentation/dirty-page-return related (p99-only fits this).

### Step 6 — Targeted microbenchmarks + known-issue search (hours)
- Benchmark the changed crates in isolation (e.g., tokio's `bench/` or a synthetic echo server on old vs new).
- Search the crates' issue trackers for reported latency regressions in those exact version ranges — often already known.

### Step 7 — Most expensive: code changes / staging A/B
- Only after steps 2–6 identify the cause: pin versions, change a runtime config, or patch. Then re-validate p50 **and** p99 in staging before shipping.

## Why this order
Steps 0–2 are near-free and will usually **isolate the culprit dependency** before any profiling. Steps 4–5 explain *why*, which tells you the correct fix (pin vs reconfigure vs patch) rather than a blind workaround.

### Answer B

## Investigation Plan: p99 Latency Regression (8ms → 30ms) After Dependency Upgrade

The signature — **p50 unchanged, p99 jumped** — means the median request path is fine, but the **tail** degraded. That points to contention, occasional stalls, or allocator/page-level behavior, not a general slowdown. Order steps cheapest to most expensive.

### Phase 0: Confirm and scope (~free)
1. **Verify the regression is real and reproducible.** Re-run the p99 baseline on the old and new commits in an isolated environment (no noisy neighbors, same hardware). Rule out deploy-time artifacts (cold caches, JIT, connection churn after deploy).
2. **Diff the exact version changes.** Get the full dependency delta (not just tokio/tonic/allocator — check transitive deps: `cargo tree -d` for duplicate/multiple versions, which cause code bloat and duplicated runtime state).
3. **Check if p99 tracks specific operations** (streaming vs unary, specific RPC methods, payload sizes). If it's payload-sized requests, suspect allocator/zero-copy changes in tonic.

### Phase 1: Cheap binary search / bisection (~minutes each)
4. **Revert one dependency at a time** (tokio, then tonic, then allocator) in a test branch and re-measure p99. This isolates the culprit with the least effort.
5. **Bisect between known-good and known-bad commits** if multiple deps moved together. Use `git bisect` with a scripted p99 measurement.
6. **Check release/profile regressions**: ensure the upgrade didn't flip a dependency's default features (e.g., `tokio` "rt-multi-thread" vs "current-thread", tonic losing "codegen"/"transport" features, jemalloc/mimalloc feature changes). Feature flags are a common silent cause.

### Phase 2: Profiling (moderate cost)
7. **Continuous profiling focused on the tail.** Run `perf`/`pprof` under load and compare flamegraphs old vs new. Look for:
   - Allocator lock contention (e.g., glibc malloc arena contention after switching away from jemalloc/mimalloc, or a jemalloc version change altering decay/arena behavior)
   - tokio scheduler changes (e.g., work-stealing, task wake-ups, `tokio::task::spawn_blocking` behavior)
   - tonic/prost serialization or HTTP/2 (h2) flow-control changes
8. **Allocate/duration histograms from inside the service.** Instrument request handling with explicit span timings (deserialization → handler → serialization → network write) to find *where* in the pipeline the tail appears.
9. **Compare tokio scheduler metrics** (`tokio-console` or runtime metrics) between versions — look for increased task wake latency, thread-pool starvation, or timer wheel changes.

### Phase 3: Expensive / deep analysis
10. **Allocation profiling** (heaptrack, bytehound, or jemalloc/mimalloc stats) old vs new. Tail spikes with unchanged p50 often = occasional large allocs hitting slow paths (page faults, madvise, arena reclamation).
11. **System-level tracing**: `strace -c`/`perf trace` for syscall changes (e.g., new `madvise`/`mmap` behavior, `futex` storms), and check for transparent hugepage / NUMA changes if the allocator moved.
12. **Microbenchmark the specific regression** in isolation (tokio runtime benchmark, allocator benchmark) to confirm root cause before fixing.
13. **Read changelogs/release notes** for the involved versions for known latency regressions (tonic/h2, tokio, and allocators all have documented tail-latency changes across releases).

### Likely suspects (to prioritize Phases 1–2)
- **Allocator change**: glibc malloc arena contention or jemalloc dirty-page decay is the classic p50-stable/p99-explosive cause.
- **tonic/h2**: HTTP/2 flow-control or connection multiplexing changes affecting tail streams.
- **tokio**: work-stealing/timer changes causing occasional task starvation under load.

Start with **Phase 1 (single-dep revert + feature diff)** — it answers the question fastest for the least cost, then move to profiling only if the revert is ambiguous.

### Answer C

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

### Answer D

Since I don't have access to your codebase or production environment, I cannot execute the investigation directly. However, here is a professional, step-by-step investigation plan ordered from **cheapest (least effort/resource)** to **most expensive (highest effort/resource)**.

The fact that **p50 is unchanged while p99 spiked** strongly suggests that the "average" path is still fast, but something is causing periodic interruptions (jitter), such as lock contention, allocator fragmentation, or task starvation.

### Phase 1: Low-Cost Analysis (Static & Configuration)
*Goal: Identify obvious changes in behavior without running any new code.*

1.  **Dependency Diffing**:
    *   Compare the old and new `Cargo.lock` files. Look for changes in transitive dependencies (e.g., a sub-dependency of `tonic` changed its locking mechanism).
2.  **Release Note Audit**:
    *   Review the changelogs for `tokio`, `tonic`, and your new allocator.
    *   **Search specifically for**: Changes to default worker thread counts, changes in `poll` behavior, changes in how HTTP/2 frames are buffered, or changes in allocator "stop-the-world" or "purge" behaviors.
3.  **Feature Flag Check**:
    *   Verify if the upgrade enabled or disabled any default Cargo features (e.g., `tokio`'s `rt-multi-thread` vs `rt`).

### Phase 2: Observability & Local Reproduction (Metrics & Tracing)
*Goal: Use existing data and low-overhead instrumentation to narrow the search space.*

4.  **Metric Correlation**:
    *   Overlay p99 latency spikes with other system metrics in your dashboard.
    *   **Does p99 spike correlate with**: CPU spikes (context switching)? Memory growth (fragmentation/purging)? Network throughput?
    *   **Check Tokio-specific metrics** (if available via `tokio-metrics`): Look for increases in "worker thread busy time" or "task scheduled delay."
5.  **Enhanced Request Tracing**:
    *   Inject `tracing` spans around the gRPC handler and the allocator-heavy sections.
    *   Use a tool like `tracing-subscriber` to look for "long tails" in individual request spans to see if the delay happens *inside* your code or *between* tasks (suggesting scheduler latency).
6.  **Micro-benchmarking (Criterion)**:
    *   Create a `criterion` benchmark that isolates the allocator. Run the same allocation/deallocation patterns used in your service to see if the new allocator shows higher variance (jitter) under load.

### Phase 3: Deep Profiling (System-Level Analysis)
*Goal: High-resolution inspection of the running process. This requires significant compute/engineering time.*

7.  **CPU Profiling (Flamegraphs/`perf`)**:
    *   Capture a flamegraph specifically during a p99 spike.
    *   **Look for**: Excessive time in `mutex_lock`, `futex`, or allocator-specific functions (e.g., `jemalloc` purging). If `tokio`'s scheduler is the culprit, you will see high overhead in task stealing or timer management.
8.  **Memory Profiling (`dhat` or `bytehound`)**:
    *   Since the allocator was upgraded, use a memory profiler to check for **fragmentation**. A p99 spike often occurs when an allocator needs to request a new large chunk of memory from the OS or perform a heavy compaction/purge.
9.  **Runtime Inspection (`tokio-console`)**:
    *   Run the service with `tokio-console` enabled. Check for **task starvation**. If a single task is holding the executor too long, or if tasks are waiting too long in the queue, `tokio-console` will show high "scheduled" time versus "busy" time.

### Phase 4: Stress Testing & Controlled Rollback (Infrastructure)
*Goal: Confirm the hypothesis in a controlled environment.*

10. **Load Testing (`ghz`)**:
    *   Use `ghz` (gRPC load testing tool) in a staging environment to replicate the p99 behavior. Increase concurrency until the p99 spikes. This confirms if the issue is load-dependent or timing-dependent.
11. **Canary Component Rollback**:
    *   If the cause is still ambiguous, perform a "partial rollback" in a canary environment:
        *   **Canary A**: New `tokio`/`tonic` + **Old** allocator.
        *   **Canary B**: **Old** `tokio`/`tonic` + New allocator.
    *   This is the most expensive/risky method but provides definitive proof of which library introduced the jitter.

### Answer E

There's no Rust project in `/work` to inspect, so I'll answer this as a pure planning task. Here's a step-by-step investigation plan, ordered from cheapest → most expensive to run.

## Situation
- **p50 unchanged** → tail behavior regressed, not throughput/normal-path latency.
- **Regressed after upgrading tokio, tonic, allocator.** Tail latency is the classic signature of allocator thrash, allocation-driven GC-like pauses, connection setup changes, or cache-line/NUMA effects — not raw compute.

## Level 1 — Free, instant, no new instrumentation
1. **Pin down the exact versions.** Capture `Cargo.lock` before/after (`cargo tree` + git diff). Regression is reproducible only if you know exactly which tokio/tonic/allocator versions shipped.
2. **Reproduce under load on an idle, isolated host.** p99 is noise-sensitive. Run a fixed-size benchmark (same message size, same client count) with a warmup phase, and report p50/p90/p95/p99/p999 + max over a fixed duration. One number ("30 ms") is meaningless without the distribution and sample size.
3. **Confirm it's real and not measurement artifacts.** Check the APM/probe itself: was the probe also upgraded? Is p90/p95 also degraded, or only p99 (suggests occasional slow tail events vs. a uniform shift)?

## Level 2 — Compare against a baseline (cheap, high signal)
4. **Roll back the upgrade in a throwaway branch** (`git stash` / pin old versions) and rerun the identical benchmark. If latency recovers, you've confirmed causation and narrowed scope to those three crates.
5. **Isolate *which* dependency.** Upgrade them one at a time (tokio-only, tonic-only, allocator-only) while holding the others at old versions. This tells you whether it's the allocator (most likely suspect for tail latency) or something in tonic/tokio.

## Level 3 — Profile the allocator (prime suspect)
6. **Check allocation volume, not just speed.** p50 unchanged + p99 up is the hallmark of occasional slow allocations. Instrument with `tikv_jemalloc_ctl`/`malloc_size` or eBPF (memlab/`bcc` `allocslabs`) to count allocations per request. A change in allocator defaults can turn a no-alloc fast path into heap allocations.
7. **Look at the tail of allocation latency specifically** — slow-page-fault / page-thrashing allocations produce exactly this distribution.

## Level 4 — Profile CPU + wall time
8. **CPU flame graph (perf / samply) on the tail requests.** samply is purpose-built for this and will flag whether the cost is in codec (tonic/serde_json vs. prost), blocking calls, or scheduler.
9. **Check tokio scheduler changes.** Newer tokio rewrote parts of the worker/mio driver; check for increased park/unpark, IO driver polling, or batch-poll latency via tokio trace/`tokio::time` instrumentation on the reactor.
10. **Confirm p50 really is flat** — if p50 is flat but p99 jumps, the tail events are rare (e.g., occasional GC-ish compaction, DNS, TCP retransmit, connection pool cold-start), not a general slowdown.

## Level 5 — Deep / infra-level (most expensive)
11. **eBPF-level end-to-end tracing** (off-CPU waits, page faults, TCP retransmits, DNS) to catch non-CPU tail causes that flame graphs miss.
12. **NUMA / cache effects** on multi-socket hosts — tail latency often appears only under real concurrency topology.
13. **Binary-level checks:** compare release flags (release profile, LTO, codegen-units) that an upgrade may have inadvertently changed — a silent downgrade from `-C opt-level=3` explains flat p50 / fat p99 too.

## Recommended order & stop condition
Do 1 → 2 → 4 → 5 first (minutes, no instrumentation), then 6–7 (allocator), then 8–10, reserving 11–13 for if the cause stays hidden. Stop when p50 and p99 both match the pre-upgrade numbers on the same hardware and benchmark.

**My strong initial hypothesis:** the allocator upgrade changed allocation behavior so that normal requests stay fast but a fraction of requests hit expensive allocations/page faults — reproduce and confirm with Level 2 before spending on Level 5.

Want me to sketch the concrete benchmark script or the `samply`/eBPF commands for the profiling stages?

### Answer F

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

### Answer G

There's no shell/file-write tool available, so the plan will be delivered as the response itself. Here's the step-by-step investigation plan, ordered cheapest → most expensive.

## Framing: what the symptom tells you

p50 unchanged + p99 8→30 ms + a dep upgrade = the fast path is fine; the *slow path* degraded. This is a scheduling/queueing/allocation/I-O symptom, not application logic. The plan is built around that.

## Phase 0 — Confirm the observation (minutes, $0)

1. Pull dashboards/metrics: confirm p50 stays flat and p99 jumps right at the deploy; exclude traffic-mix shifts, cold starts, cache flushes, or unrelated deploys in the same window.
2. Scope the blowup: by endpoint (one route or global?) and by instance (all at once → shared dep; one host → environment). Check error rate, saturation, drop counts.
3. Confirm the exact crates/versions moved (Cargo.lock diff), and what actually changed.

**Gate:** regression is real, synchronized, and correlated with the upgrade — otherwise expand scope (traffic, deploys) and stop.

## Phase 1 — Free inspection: what changed (hours, zero rebuild)

4. Diff Cargo.lock and read changelogs for: **tokio** (scheduler/wakeups, timer, spawn_blocking pool, I/O driver via mio bump), **tonic** (hyper 0.14→0.15 body/type change, h2 handling, max_concurrent_streams, buffering/keepalive defaults), **allocator** (was it a bump, a *swap*, or config change — thread-cache, arenas, page strategies).
5. Use `cargo tree -i` to see transitive bumps (mio, hyper, h2, bytes, hashbrown) — the culprit is often a transitive dep, not the headline crate.
6. Read service config: runtime builder (enable_all, max_worker_threads, blocking pool, flavor), allocator init, tonic Builder (channels/windows/buffers/compression).

**Gate:** implicated crates/versions. Cheap enough to often resolve this without rebuilding.

## Phase 2 — Cheap runtime checks + direct A/B canary (hours)

7. System metrics at the regression window: load average/run queue, context switches, steal, memory, page faults. Tail-latency-under-saturation → scheduling.
8. Roll a canary with **one** dep pinned to its last good version: (a) tokio, (b) tonic, (c) allocator. Each is a small build+deploy.
9. If disruptive, run the same A/B in staging with fixed load.

**Gate:** pin that restores p99 → that dep is the culprit. No pin restores p99 → not the deps; revisit scope.

## Phase 3 — Instrumentation: locate the 22 ms of extra p99 (half day)

10. Extend existing tracing/tower/tonic spans across stages (accept → deserialize → handler → serialize → flush), emit per-stage p50/p99 histograms.
11. tokio-console / `tokio-metrics` in staging: per-worker utilization, task poll/park counts, wake latency, queue depth. Poll storms + high wake latency → tokio.
12. Allocator stats (`mi_stats_print`, jemalloc mallctl, /proc): allocs/sec, page faults, refills under load, old vs new. Arena contention/refills at tail → allocator.

**Gate:** extra tail localized to a stage & component.

## Phase 4 — Reproducible benchmark + per-dep attribution (~1 day)

13. Build a fixed-load harness (vegeta/oha/criterion) and verify locally/staging that the new build reproduces p99 = 30 ms at the same load that was 8 ms.
14. Attribution matrix (4 builds, identical conditions): new-everything / old-everything / pin-tokio / pin-allocator / pin-tonic. Whichever restore 8 ms = the cause.
15. Only if ambiguous: bisect the transitive chain.

**Gate:** exact (crate, version).

## Phase 5 — Deep profiling & mechanism (1–3 days, only what remains)

16. CPU flamegraph (`perf`) → hot new path (framing, timer wheel, wake storm, allocator refill, memcpy).
17. Heap profiling (heaptrack/jemalloc prof/massif) → allocation patterns and fragmentation at tail.
18. Read the implicated crate's actual diff and knobs; confirm the mechanism explicitly (queue overflow → stealing; h2 concurrency default → head-of-line blocking; allocator slow path on refill).

**Gate:** named mechanism + root cause.

## Phase 6 — Mitigation & verification

19. Cheapest first: (a) tune config to restore p99 (workers, h2 window, allocator params); (b) pin back to last good version short-term + track upstream fix; (c) patch upstream.
20. Re-run reproduction load → staging → canary vs rollback; confirm p50 **and** p99 (+p999) within SLO.
21. Guardrails: p99 SLO alerting, p99 benchmark in CI, upgrade checklist requiring a p99 canary.

**Budget:** Phases 0–2 (hours) · Phase 3 (half day) · Phase 4 (~1 day) · Phase 5 (1–3 days, only if needed) · Phase 6 (1–2 days).

**Priority hypotheses** (prior-probability order): tokio scheduler/wake/mio behavior → tonic HTTP/2/hyper/h2 buffering & stream defaults → allocator swap/bump (tail = refills/page faults, not fast path) → accidental runtime/thread-config change.

One honest caveat: I couldn't inspect your actual service — `/work` is empty (no repo, no code, no shell access here). Everything above is environment-agnostic; the first phase's outputs (exact versions in Cargo.lock, runtime flavor, allocator swapped vs bumped) are what should sharpen the later phases. If you point me at the code (or its path), I can check the exact versions and turn this into a concrete, pinned investigation with real file references.

### Answer H

The work directory is empty (no Rust service, no lockfile, no dashboards to inspect), so this is a planning deliverable, not a code change. I'll plan it as a sequence of "cheap → expensive" steps with explicit decision points — the key constraint being: p50 unchanged + p99 up ~3.75× is almost never a raw CPU problem; it's a scheduling, I/O-handling, allocation, or throttling-class problem. Don't reach for code rewrites early.

## Hypothesis first (helps you prioritize)

Flat p50 + blown-out p99 after a tokio/tonic/allocator bump points at one of:
- Scheduler/timing changes in tokio (worker count, `event_interval`, `global_queue_interval`, `max_io_events_per_tick`, timer behavior).
- HTTP/2/hyper changes in tonic (stream limits, keep-alive, flow-control window, concurrency limits, body limits — head-of-line blocking shows up at the tail).
- Allocator behavior (mmap/munmap/madvise pressure, fragmentation, per-request allocation growth — tail blowups).
- Resource/infrastructure side (K8s CPU throttling, memory reclaim, new node pool, replicas).

## Step 1 — Confirm it's real (minutes, cheapest)

- Check the actual deploy: timeline of the dependency bump vs. the latency step-change; confirm no simultaneous infra/traffic change (autoscale, node pool, replicas, base image).
- Dashboards: p50/p99/p999, QPS, retries, error rate, CPU usage, **K8s CPU throttling** (`container_cpu_cfs_throttled_*`), RSS/memory pressure, pod restarts/OOM. 30 ms tail with flat median and no error increase strongly suggests throttling or tail-scheduling, not steady-state load.
- Pull the actual diff: the old vs. new `Cargo.lock` (`git diff` on `Cargo.lock`), list changed versions of `tokio`, `tonic`, `hyper`, `h2`, `tower`, `bytes`, the allocator crate (`tikv-jemallocator`/`mimalloc`/system), plus **feature flags** (`cargo tree -f "{p} {f}"`) and any changed env vars (`MALLOC_CONF`, `RUST_LOG`, allocator init). This is free — do it before anything else.

Decision: if p99 step-change coincides with infra change → stop here and investigate infra. Otherwise proceed.

## Step 2 — Reproduce in a controlled harness (hours)

- Either the service's existing benchmark/integration-test binary or a small tonic-client load harness (scripted requests with p99 histograms, fixed seed, fixed payload mix) against **old vs. new build** on the *same machine*, same allocator config, release build.
- Keep the machine idle and the load shape identical between runs; save artifacts (p50/p99 histograms, wall time, RSS).

Decision: if you can't reproduce locally, this points to environmental/infra — go back to Step 1 and confirm cluster-level metrics (throttling, reclaim) against identical workload. Do not keep digging into code yet.

## Step 3 — Bisect the dependencies (hours, cheap)

Pin back **one** dependency at a time and re-run the Step 2 harness:
1. `cargo update -p tokio --precise <old-version>` only → rerun.
2. Else pin back only `tonic` (and its transitive `hyper`/`h2`) → rerun.
3. Else pin back only the allocator → rerun.
4. If one is still slow, pin everything back and re-add one at a time.

This isolates the culprit before you invest in profiling — 3–6 runs total, cheapest information.

Decision:
- Fixed by tokio pin → tokio config/code issue (Steps 4–6).
- Fixed by tonic pin → hyper/h2/stream-handling issue (Step 4).
- Fixed by allocator pin → allocator behavior issue (Step 6).
- Fixed by none → re-check lockfile transitive changes and Step 1 infra findings.

## Step 4 — Review version-to-version defaults (hours)

For the culprit from Step 3, diff the changelog/docs and the runtime configuration:

- **tokio**: `worker_threads`, `max_blocking_threads`, `event_interval`, `global_queue_interval`, `max_io_events_per_tick` (default 3 — known to stall heavy I/O and inflate p99), runtime flavor, feature set, timer handling. Check `spawn_blocking` usage (queue saturation shows at tail).
- **tonic/hyper/h2**: `max_concurrent_streams` / per-connection limits, body/frame limits, keep-alive/timeouts, HTTP/1 vs h2 behavior, `Service` wrapping changes. Stream-limit or flow-control exhaustion is a classic p99 blowup with flat p50.
- **Allocator**: confirm it's actually wired (`#[global_allocator]`), version bump, env vars (`MALLOC_CONF` etc.), fragmentation growth over time (RSS over uptime), per-request allocation patterns.

Apply only *config* changes here, then re-run the harness. Do not touch app logic yet.

## Step 5 — Telemetry & runtime stats (medium)

- `tokio_unstable` + `tokio-metrics` (or equivalent) in the harness: spawn/poll counts, worker busy/idle, park/unpark, blocking-queue depth.
- HTTP/2/connect layer: connection counts, streams per connection, flow-control pressure (via tracing with `RUST_LOG` level for hyper/h2), request start/end timestamps for slow-outlier logging.
- Allocator stats: jemalloc `malloc_stats_print` / mimalloc `mi_stats_print` periodically; RSS-over-time; allocation rate.
- Structured logs: capture the slow requests (> p99) and the code path/queued-behind-which-request that delayed them.

Decision: identifies whether the tail is scheduling-stall, stream-limit exhaustion, or allocator — which decides Step 6/7 spending.

## Step 6 — Profiling (medium-expensive)

Only on whatever Step 5 surfaced:
- CPU profile under load: `perf record` or `samply` → flamegraph; look for time in allocator/syscalls/lock wait vs. handler work.
- Syscall tracing: `bpftrace`/`bcc` — watch `mmap`/`munmap`/`madvise` rates, scheduler wake latency, page faults. Allocator regressions show up clearly here.
- Heap profile: mimalloc/jemalloc heap profiling or `perf`+`pprof` — confirm per-request allocation growth or fragmentation.
- Scheduler traces (`perfetto`/`tokio-trace` if available) for tokio stalls.

Decision: produce concrete evidence (which symbol, which syscall, which queue) — this is when the fix becomes obvious.

## Step 7 — Structured load test (expensive)

- Reproducible traffic profile & payload mix at realistic QPS and concurrency against the current build.
- Shadow/canary A/B: old vs new build behind the same router (or dark traffic), same machine/node class, comparing p50/p99/p999, throttling metrics, allocations/sec.
- Include retries/timeouts behaving like production (retries can amplify the tail on their own — check client-side retry behavior, not just server).

## Step 8 — Code-level review (expensive)

With evidence in hand, review hot paths only:
- Synchronization: lock held across an `.await`, `std::sync::Mutex` in async code (prefer `parking_lot`/`tokio::sync::Mutex`), `select!`/`join` patterns, blocking calls in the async path.
- Allocation pattern per request: `Vec`/`String` growth, `.to_vec()`, `Bytes` clones, unnecessary `.to_vec()`/formatting in hot paths; buffer reuse.
- tokio specifics: `spawn_blocking` queue saturation, `time::timeout` nesting, excessive task spawns (per-request spawn overhead).
- tonic specifics: concurrency limits too low, request body limits forcing streams, connection pool behavior.

## Step 9 — Fix, verify, prevent

- Apply the minimal fix (config pin/knob, then narrow code change). Re-run Step 2 harness and Step 7 canary; require p99 back to ≤ 8–10 ms.
- Add a cheap regression gate: bench/p99 assertion in CI (or a scheduled p99 canary alert) so the next dependency bump surfaces this before production.

## Cheapest-first ordering summary

1. Deploy timeline + dashboards + lockfile diff — minutes, free
2. Reproduce old vs new on the same machine — hours
3. Pin-back bisection (tokio/tonic/allocator) — hours
4. Config/default diff (tokio knobs, tonic limits, allocator wiring) — hours
5. Runtime telemetry/stats + slow-request logging — medium
6. CPU/syscall/heap/scheduler profiling — medium-expensive
7. Shadow load test — expensive
8. Code review of hot path — expensive
9. Verify + add regression guard — cheap to maintain

Two explicit "don'ts" at the top: don't chase p50 or rewrite the service first, and don't touch the allocator config before Step 3 tells you the allocator is the culprit. Also note the one cheap high-yield check I'd repeat if time is tight: **CPU throttling and RSS/memory-reclaim metrics** — they explain flat-median/blown-out-tail regressions far better than steady-state CPU, and are free to check.

If you can drop the actual `Cargo.lock` diff, the runtime/tonic config, and the old vs. new p50/p99 numbers (or a pointer to your dashboard), I can narrow this to a prioritized short-list rather than a generic plan.

### Answer I

The repo is empty, so this is a pure planning task. Here's a step-by-step investigation plan ordered from cheapest to most expensive to run.

## Situation
- **p50 unchanged** → hot path for typical requests is fine; the regression lives in the *tail*.
- **p99 8 ms → 30 ms** → ~4× tail latency. Classic signatures: allocation/scheduling stalls, GC-like pauses, contention on rare paths, cache misses, or intermittent syscalls.
- **Trigger:** upgrade of `tokio`, `tonic`, `allocator` — so focus on allocation, the async runtime, and the transport stack.

## Phase 1 — Cheap (no deploys, no rework)

1. **Confirm the regression is real and reproducible**
   - Re-run the same benchmark/slo dashboard query. Is it p99 only, or did p95/p90 move too? Check the full histogram (p50/p90/p99/p99.9) — a single slow percentile bucket matters.
   - Rule out noise: correlated deploys, cold cache, provider blips, GC/host load. Compare against a canary still on old deps.

2. **Pin & diff the actual dependency changes**
   - Read `Cargo.lock` diffs. Note exact versions before/after for `tokio`, `tonic`, `allocator`, plus transitive (`mio`, `hyper`, `socket2`, `h2`, `tokio-retry`, etc.).
   - This is your regression hypothesis list. `tokio` 1.x minor bumps have changed scheduler, `mio`, and `net` behavior; `allocator` crate swaps the global allocator.

3. **Check the allocator hypothesis first (cheapest high-signal)**
   - New global allocator is the #1 suspect for p99-only regressions. Bad allocators produce long `mmap`/`munmap` or `brk` stalls, and poor fragmentation → occasional slow big allocations.
   - Temporarily revert to the previous allocator (or `mimalloc`/`jemalloc`) in a canary. One-line config change, instant signal.
   - If you can, instrument allocation with `GlobalAlloc` hooks (cheap): count, total bytes, and time spent in `alloc`/`dealloc` to see where time goes.

4. **Look at runtime/scheduler telemetry (cheap if already collected)**
   - Check tokio tracing: `scheduler_slow_object_path`, `pool_in_flight_tasks`, `block_in_place` invocations, `io_drain_steps`. A `tokio` bump can change IO driver batching → task starvation in the tail.
   - Compare thread utilization and run-queue depth during the slow window.

## Phase 2 — Medium (profiling with modest effort)

5. **Sample the tail specifically (not the average)**
   - p50 tools lie; run a profiler that captures tail events. Use `perf`/`speedscope` or `pprof` with sampling, but focus on the slow requests.
   - Better: **eBPF/sampling at request granularity** (async-trace spans) and bucket by latency to pull out only slow requests.

6. **Flamegraph on the suspect path**
   - CPU flamegraph → see if time moves to allocator/runtime code instead of your handlers.
   - If allocator looks guilty but CPU looks idle → it's **blocking syscalls / parking** → do a wall-clock (contention/blocking) flamegraph; the two differ a lot for this class of bug.

7. **Allocation profiling**
   - Use `pprof` with allocation events or `dhat`/`valgrind` (dev only) to count allocations by call site. A bump that raises allocation *count* or *size* (e.g., tonic/tonic changing buffer pooling, bytes version) explains p99 stalls without touching p50.

8. **HTTP/2 transport checks (tonic/hyper/h2)**
   - h2 stream settings, `max_concurrent_streams`, flow-control, and GOAWAY/reset rates can spike tail latency. Compare `h2`/`hyper` versions and check for stream-reset storms or head-of-line blocking from the new default settings.

## Phase 3 — Expensive (real work, last resort)

9. **Correlated end-to-end tracing**
   - Add/enable distributed spans across client → tonic → h2 → tokio → allocator. Expensive to instrument but isolates whether time is spent in network, serialization (prost/bytes), scheduling, or allocation.

10. **Controlled A/B load test with the exact dep set**
    - Build two identical binaries (old vs new deps), run head-to-head under production-like load with varied payload sizes and concurrency. Isolate which dependency in the diff is responsible by bisecting `Cargo.lock` versions.

11. **Allocator deep-dive / custom harness**
    - If still unresolved, benchmark the allocator in isolation (large/many/freed allocations, fragmentation under your real request pattern). This is the most expensive but most likely root-cause step given the symptom.

## Recommended order & stop conditions
- Start at **1 → 2 → 3**. The allocator revert alone fixes the majority of "p99-only after an allocator upgrade" cases, so stop as soon as it's confirmed.
- Move to profiling (5–8) only if reverting the allocator doesn't restore p99.
- Reserve 9–11 for when the root cause remains hidden after profiling points at the runtime or transport.

**Fastest high-signal move:** pin the previous allocator back in a canary and re-measure p99 — cheapest test with the highest expected payoff for this exact symptom.

### Answer J

Since I do not have access to your specific codebase or environment, I will provide a professional engineering investigation plan. This plan is ordered from **lowest cost** (developer time/static analysis) to **highest cost** (infrastructure/load testing/production observability).

### **Investigation Plan: p99 Latency Spike Analysis**

**Problem Statement:** p99 latency increased from 8ms to 30ms after upgrading `tokio`, `tonic`, and the global allocator. p50 remains stable, suggesting the issue is related to **contention, jitter, or tail-end resource exhaustion** rather than a change in algorithmic complexity.

---

#### **Phase 1: Static Analysis & Documentation (Lowest Cost)**
*Goal: Identify known regressions or breaking behavioral changes without running code.*

1.  **`Cargo.lock` Diff:** Precisely identify the version jumps for `tokio`, `tonic`, and the allocator.
2.  **Changelog Audit:** 
    *   **`tokio`:** Look for changes in the multi-threaded scheduler, timer precision, or worker thread management.
    *   **`tonic` / `h2`:** Check for changes in HTTP/2 flow control, window sizing, or buffer management.
    *   **Allocator:** Look for changes in thread-local cache strategies, fragmentation handling, or locking mechanisms (especially if moving between `jemalloc`, `mimalloc`, or `glibc`).
3.  **Configuration Review:** Check if the new versions require different environment variables (e.g., `TOKIO_WORKER_THREADS`) or if the new allocator requires specific tuning parameters.

#### **Phase 2: Local Isolation & Micro-benchmarking (Medium Cost - Developer Time)**
*Goal: Isolate the culprit by systematically reverting changes in a controlled environment.*

1.  **Allocator Isolation:** Revert the allocator to the previous version while keeping the new `tokio`/`tonic`. 
    *   *If p99 stabilizes $\rightarrow$ The issue is allocator contention or fragmentation.*
2.  **Runtime/Transport Isolation:** Revert `tokio` and `tonic` while keeping the new allocator.
    *   *If p99 stabilizes $\rightarrow$ The issue is in the async runtime or H2 layer.*
3.  **`criterion` Benchmarking:** Create micro-benchmarks for critical paths (serialization, core business logic, and allocation-heavy loops) to see if the regression is localized to specific functions.

#### **Phase 3: Profiling & Instrumentation (Medium-High Cost - Tooling/Compute)**
*Goal: Observe the system under load to see exactly where time is being spent.*

1.  **CPU Profiling (`flamegraph` / `perf`):** Run a local load test and capture a flamegraph.
    *   **Look for:** High percentage of time in `malloc`/`free` (allocator issue), `futex` calls (lock contention), or `tokio-runtime-worker` overhead (scheduler jitter).
2.  **Async Task Profiling (`tokio-console`):** Use `tokio-console` to inspect task execution.
    *   **Look for:** Tasks with high "poll times" or long periods of being "scheduled" but not "running," which indicates scheduler starvation or blocking.
3.  **Allocator Statistics:** If using `jemalloc` or `mimalloc`, use their built-in profiling/stats tools to check for **heap fragmentation** or excessive metadata overhead during peak loads.

#### **Phase 4: Synthetic Load Testing (Highest Cost - Infrastructure/Environment)**
*Goal: Reproduce the production tail latency in a staging environment that mirrors production scale.*

1.  **High-Concurrency Load Test (`ghz`):** Use a gRPC load testing tool like `ghz` to simulate the exact concurrency levels and request patterns seen in production.
2.  **Stress Testing:** Push the service beyond its usual limits to see if the p99 spike scales linearly with load (suggesting a resource limit) or exponentially (suggesting a lock/contention issue).
3.  **Distributed Tracing (OpenTelemetry):** In a staging environment, analyze traces of the 99th percentile requests.
    *   **Look for:** Large "gaps" between spans. A gap between a client sending a request and the server's first span indicates network/H2 layer latency. A gap between spans within the server indicates thread/scheduler latency.

---

### **Summary of Hypotheses to Test**

| Hypothesis | Likely Culprit | Diagnostic Signal |
| :--- | :--- | :--- |
| **Lock Contention** | New Allocator | High `futex` or `pthread_mutex` time in `perf`. |
| **Task Starvation** | `tokio` Scheduler | High "scheduled" time in `tokio-console`. |
| **H2 Flow Control** | `tonic` / `h2` | Gaps in traces between network arrival and application processing. |
| **Fragmentation** | New Allocator | Increased resident set size (RSS) and high latency in `malloc`. |

### Answer K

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

### Answer L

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
