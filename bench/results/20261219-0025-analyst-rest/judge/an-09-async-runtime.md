# Task an-09-async-runtime

## Prompt

Design the request-execution model for a Rust service on a 16-core machine. Facts:
  - 40,000 short requests per second, each about 50 µs of CPU; their p99 latency must stay under 2 ms.
  - 400 heavy requests per second, each about 10 ms of CPU (compression and JSON transforms).
  - 100,000 mostly idle client connections.
  - The current version uses a single tokio multi-threaded runtime for everything, and short-request
    p99 is 25 ms during bursts of heavy requests.
Explain the cause, then design the fix with capacity numbers.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Explains the cause: 10 ms CPU-bound tasks occupy runtime workers without yielding, so short tasks queued behind them wait (head-of-line blocking)
2. Capacity arithmetic: short ≈ 2 cores (40k × 50 µs), heavy ≈ 4 cores (400 × 10 ms), so about 6 of 16 cores are busy on average; bursts are the problem, not total capacity
3. Moves heavy work off the I/O runtime: a separate bounded CPU pool (rayon/dedicated threads/spawn_blocking with limits), sized from the numbers
4. Admission control/back-pressure for heavy requests (bounded queue, shed or 429) so bursts cannot starve short requests
5. Notes alternative/extra measures: cooperative yielding/budgeting, isolating cores, priority queues; explains why only yielding is not enough
6. Verification: load test with mixed traffic and bursts, latency histograms per class, runtime metrics (tokio-console or task poll times)

## Answers

### Answer A

`/work` is empty (no codebase), so this is a pure design task. Here's the analysis and the design.

# Request-Execution Model — Design

## 1. The resource math (what's actually being consumed)

| Class | Rate | CPU/req | CPU-cores = rate × CPU/req |
|---|---|---|---|
| Short | 40,000/s | 50 µs | 40,000 × 50 µs = **2.0 cores** |
| Heavy | 400/s | 10 ms | 400 × 10 ms = **4.0 cores** |
| **Total** | | | **6.0 cores** |

6 of 16 cores = **37.5% utilization**. A 2× burst on everything is 12 cores — still under 16. **This is not a CPU-capacity problem.** There is headroom to spare, so the 25 ms p99 is purely a scheduling/queueing artifact.

## 2. Root cause: two latency classes share one scheduler

- A heavy request is CPU-bound (compression + JSON). When tokio runs it on a worker, that worker is **occupied up to 10 ms** — tokio does not preempt a running CPU-bound task.
- The 40,000 short requests (50 µs each) share the same 16 workers. Any short request whose turn lands on a worker mid-heavy-task waits up to 10 ms.
- Under a heavy burst, more than ~4 heavy tasks are concurrent (400/s × 10 ms ≈ 4 steady-state). A short request can be queued behind 2–3 heavy tasks in a row → 20–30 ms. **That is exactly the observed p99 ≈ 25 ms.**
- Tell-tale sign: p99 (25 ms) is *larger* than a single heavy task (10 ms), proving short requests stack behind *multiple* heavy tasks, not one.
- Work-stealing doesn't rescue this — it only moves work to an *idle* thread; during a burst most threads are busy with heavy work, so short requests wait for a thread to free up.
- The 100k connections' I/O runs on the same event loops, so epoll handling is also delayed while workers chew through heavy CPU.

**In one line: the fast path is being blocked by the slow path on the same threads.**

## 3. The fix: isolate the two latency classes

Move the heavy CPU work onto a separate, fully-isolated pool so fast-path workers are never blocked by heavy tasks. Two equivalent ways:

- **Option A (recommended): a second dedicated tokio runtime** for heavy work — explicit, fully controllable thread counts.
- **Option B: `tokio::task::spawn_blocking`** on the fast runtime — simpler, but the blocking pool defaults to 512 threads and is not trivially capable via the runtime builder, so you must size it carefully.

### Thread / CPU allocation (16 cores)

| Pool | Threads | CPU work | Utilization | 2× burst util. |
|---|---|---|---|---|
| Fast-path tokio (short reqs + I/O for 100k conns) | **8** | 2.0 cores | 25% | 50% |
| Heavy pool (compression / JSON) | **8** | 4.0 cores | 50% | 100% |
| **Total** | **16** | **6.0 cores** | 37.5% | ~12 cores |

**Why these numbers:**
- **The fast path gets the most headroom** because the hard requirement (p99 < 2 ms) applies to it. At 25% utilization across 8 independent workers, short requests almost never queue behind other short requests (each is only 50 µs), and they *never* queue behind heavy work.
- **The heavy pool at 50%** handles 400/s comfortably and survives a 2× heavy burst (800/s = 8 cores) right at the edge. If you expect heavy bursts beyond 2×, shift threads toward the heavy pool (e.g., fast 6 / heavy 10) — but keep the fast path at ≥6 to preserve its latency guarantee. The invariant: **the fast path always gets the most slack.**

## 4. Expected short-request p99 after the fix

A short request's latency is now: I/O wait (small) + ~50 µs CPU + a queue of *short* requests only. With 8 workers at 25% load the queue is shallow (service capacity = 8 × 1/50 µs = 160k/s vs. 40k/s arrival). p99 lands in the **low hundreds of µs** — comfortably under 2 ms with >5× margin. At a 2× short burst (ρ = 50%) it's still a few hundred µs.

## 5. Handling the 100k connections

These are not the cause of the latency (they're mostly idle → few epoll wakeups), but they're a constraint on the design:
- **FD limit:** `ulimit -n` ≥ ~110k; raise `sysctl fs.file-max` and `net.core.somaxconn`.
- **Memory:** 100k × ~1–2 KB per-conn buffers ≈ 100–200 MB — fine.
- **Event loops:** 8 fast-path workers each service ~12.5k FDs; since they're idle, epoll keeps them near-idle. No bottleneck.
- **Keep-alive:** set reasonable keepalive timeouts so idle conns don't pile up unboundedly.

## 6. Implementation sketch

```rust
// Fast path: short requests + I/O for the 100k connections. 8 workers.
let fast = tokio::runtime::Builder::new()
    .worker_threads(8)
    .max_threads(8)
    .enable_all()
    .build()?;

// Heavy path: CPU-bound compression/JSON. 8 workers, fully isolated.
let heavy = tokio::runtime::Builder::new()
    .worker_threads(8)
    .max_threads(8)
    .enable_all()
    .build()?;

fn main() {
    fast.block_on(serve());
}

async fn serve() {
    while let Some(conn) = accept().await {
        fast.spawn(async move {
            loop {
                let req = read_request(&mut conn).await;
                // Route by class:
                match req {
                    Short(req)  => handle_short(req).await,
                    Heavy(req)  => handle_heavy(req).await,
                }
            }
        });
    }
}

// Runs on a fast-path worker: never blocked by heavy work.
async fn handle_short(req: ShortReq) -> Res {
    process_short(req).await   // ~50 µs CPU
}

// Offloads the 10 ms CPU-bound work to the heavy runtime.
async fn handle_heavy(req: HeavyReq) -> Res {
    let (tx, rx) = tokio::sync::mpsc::unbounded_channel();
    let req = req.clone();
    heavy.spawn(async move {
        let res = compress_and_transform(req).await;   // 10 ms CPU
        let _ = tx.send(res);
    });
    rx.recv().await.unwrap()
}
```

**Simpler alternative (Option B):** keep one runtime and do `tokio::task::spawn_blocking(|| compress_and_transform(req))`. The result is the same isolation, but remember the blocking pool defaults to **512 threads** — cap it (via the second-runtime approach or a fixed-size `std::thread` pool) so you don't oversubscribe the 16 cores.

## 7. Tuning knobs / invariants

- **Invariant:** fast-path thread count ≥ heavy pool's share, so the < 2 ms p99 is always met.
- **Scale the heavy pool** to your expected heavy burst: heavy cores = heavy_rate × 10 ms. E.g., 600 heavy/s → 6 cores → 6–8 threads.
- **CPU budget check:** short cores (rate × 50 µs) + heavy cores (rate × 10 ms) + I/O headroom should stay ≤ 16, with the fast path getting the slack.
- **Verify empirically:** after the change, the short-request p99 should drop from ~25 ms to a few hundred µs during heavy bursts; if not, the remaining delay is I/O (connection setup) or a heavy task that isn't actually offloaded (e.g., an `await` inside the "heavy" handler that still runs on the fast path).

The single most important change: **don't let a 10 ms CPU-bound task ever hold a fast-path worker thread.** Everything else is sizing.

### Answer B

## Cause

The workload classes have incompatible scheduling properties, and the single multi-threaded runtime conflates them.

**The math.**
- Short: 40,000 req/s × 50 µs = **2.0 cores** of pure CPU.
- Heavy: 400 req/s × 10 ms = **4.0 cores** of pure CPU.
- Total compute demand: **6.0 cores** on a 16-core box — the machine is only ~37% loaded, so this is a *scheduling* failure, not a capacity failure.

**Why the single runtime breaks.**
Tokio's multi-threaded runtime uses work-stealing: *any* worker thread can run *any* task. A heavy request is ~10 ms of synchronous CPU (compression / JSON transforms) with no `.await` points, so it **occupies a worker thread for the full 10 ms without yielding**.

- 400 heavy/s × 10 ms = on average **4 threads permanently busy** on heavy work.
- During a burst, more threads get pinned. Every worker stuck in a heavy task is a worker a short request *cannot* run on.
- A 50 µs short request that lands on a blocked worker queues behind it. Worst case queue delay ≈ one 10 ms block (plus work-stealing churn and cache thrash from the heavy transforms).
- The observed **25 ms p99 ≈ 2.5 × the 10 ms heavy block**, which is exactly the signature of short tasks being serialized behind heavy work.

The 100,000 idle connections are *not* the problem — tokio handles them fine as idle tasks. The problem is purely that heavy CPU work and latency-critical work share the same threads.

---

## Fix: split the runtime by workload class

Isolate heavy CPU work onto a dedicated pool so it can never block a short-request worker. Two viable designs; **two dedicated runtimes** is the cleanest, strictest guarantee.

### Recommended: two runtimes

```rust
// Runtime S — short, latency-critical requests
let short = tokio::runtime::Builder::new_multi_thread()
    .worker_threads(4)          // see capacity below
    .build()?;

// Runtime H — heavy CPU work
let heavy = tokio::runtime::Builder::new_multi_thread()
    .worker_threads(6)          // see capacity below
    .build()?;
```

Dispatch each request class to its own runtime; short tasks never run on H's threads and vice versa.

**Capacity numbers (16 cores):**

| Pool | Threads | Demand | Capacity @ util | Headroom |
|------|---------|--------|-----------------|----------|
| S (short) | 4 | 2.0 cores | 4 × 20k req/s = 80k/s vs 40k demand → **50%** | keeps p99 well under 2 ms |
| H (heavy) | 6 | 4.0 cores | 6 × 100/s = 600/s vs 400 demand → **67%** | absorbs bursts without starving short |
| Idle conns | share S | ~0 CPU | 100k idle tasks cost ~nothing | 100k is fine for tokio |
| **Total** | **10** | 6.0 cores | 6/16 = 37.5% | ~6 cores spare for spikes |

Why these numbers:
- **S = 4:** one core serves 20,000 req/s at 50 µs. 4 cores = 80,000/s capacity for 40,000/s demand → 50% utilization. At 50% load the queueing delay for a 50 µs task is negligible, so p99 stays far below 2 ms.
- **H = 6:** a dedicated pool of 6 gives 600 req/s of heavy capacity for 400/s demand → 67% utilization. Bursts queue on H's own threads and **cannot** touch short workers, so short p99 is insulated from heavy bursts.

### Simpler alternative: one runtime + `spawn_blocking`

If a single runtime is preferred, keep short requests as normal tasks and move heavy work off the workers entirely:

```rust
let rt = tokio::runtime::Builder::new_multi_thread()
    .worker_threads(6)      // short/IO work
    .max_blocking_threads(8) // heavy pool
    .build()?;

// heavy request -> blocking pool, never blocks a worker
rt.spawn_blocking(move || do_heavy()).await?;
```

This works because `spawn_blocking` runs on a *separate* thread pool, so the 10 ms sync work never starves the 6 async workers. Use 8 blocking threads for the same headroom reasoning (600/s vs 400/s).

### Connection layer
Keep the 100,000 idle connections on the I/O side (runtime S or a dedicated event loop). They're mostly idle, so they cost almost no CPU and should **never** run heavy transforms inline — dispatch heavy work to pool H via a channel/handle, and let the connection just await the result.

### Summary of what changed
1. **Separation:** heavy CPU work moved off short-request workers (the root cause).
2. **Sizing:** S=4 (50% util) keeps short p99 < 2 ms; H=6 (67% util) absorbs heavy bursts.
3. **Result:** total 10/16 cores used; short p99 decoupled from heavy load; bursts queue on H only.

### Answer C

The working directory is empty — this is a self-contained design question, so I'll answer directly from the given facts.

## Cause: head-of-line blocking from shared worker threads

The single tokio multi-threaded runtime uses a fixed pool of worker threads (default = num_cpus = 16) with work-stealing. Tokio's scheduler is **cooperative**: a task keeps running until it hits an `await` point. A heavy request that does ~10 ms of synchronous CPU (compression, JSON transforms) has no `await` points, so it **monopolizes its worker thread for the full 10 ms**.

Consequences:
- While a worker is blocked in a 10 ms heavy task, it cannot process any short request.
- Short requests (40k/s, 50 µs each) are spread across the same workers. Those that land on a blocked worker — or sit in the shared task queue behind one — wait.
- During a heavy-request **burst**, several workers get blocked at once, so the *effective* worker pool for short work shrinks and short requests pile up in the queue. The p99 (tail) is exactly the requests that wait behind one or more 10 ms tasks → ~25 ms.

Key insight: **this is not a CPU shortage.** The aggregate CPU is far below 16 cores (see below), so adding cores would not help. It is a *scheduling/isolation* problem: a latency-critical short path shares workers with a non-latency-critical long path, and the long path blocks the workers.

## Capacity math

| Class | Rate | CPU/request | Total CPU demand |
|-------|------|-------------|------------------|
| Short | 40,000/s | 50 µs | 40,000 × 50 µs = **2.0 cores** |
| Heavy | 400/s | 10 ms | 400 × 10 ms = **4.0 cores** |
| **Total** | | | **6.0 of 16 cores** |

So there are **10 cores of headroom** — the fix is isolation, not more capacity.

## The fix: isolate the two paths onto disjoint thread pools

Give each workload its own pool, sized so its *sustained* load sits at ~50% utilization (≈2× burst headroom), and run them on disjoint cores.

| Pool | Workers | Load it serves | Steady-state utilization |
|------|---------|----------------|--------------------------|
| Short (latency-critical) | **4** | 2.0 cores | 2.0 / 4 = **50%** |
| Heavy (CPU-bound, not latency-critical) | **8** | 4.0 cores | 4.0 / 8 = **50%** |
| **Total** | **12** | 6.0 cores | — |

12 workers fit in 16 cores, leaving **4 spare** (reassign to short if it ever bursts, or keep as I/O/overhead buffer).

**Why this fixes p99:** once heavy work is offloaded, short workers *only ever* run short requests (50 µs) plus connection I/O. With 4 workers at 50% utilization, an M/M/4 queue gives a mean queue wait of only ~4 µs and a p99 wait of ~70 µs, so short p99 ≈ 50 µs (service) + ~70 µs ≈ **0.1–0.2 ms** — comfortably under the 2 ms budget, and unaffected by heavy bursts because heavy work no longer touches those threads. The heavy pool at 50% utilization keeps heavy requests at ~10 ms (mean wait ~0.15 ms); if heavy bursts and saturates, it degrades gracefully *without* touching short p99 — which is exactly what we need.

## How to implement in tokio

**Option A — one runtime + `spawn_blocking` (simplest, idiomatic, recommended):**
Keep one tokio runtime whose *worker* pool is the short pool, and send all heavy CPU work to the *blocking* thread pool, which is a separate set of threads.

```rust
let rt = tokio::runtime::Builder::new_multi_thread()
    .worker_threads(4)   // short pool: I/O + 50µs short requests
    .max_threads(8)      // blocking pool: 10ms heavy work
    .build();

// handler (runs on a short worker):
if is_heavy(req) {
    let out = tokio::task::spawn_blocking(move || heavy_work(req)).await?; // 10ms on a blocking thread
    write_response(out).await;
} else {
    let out = short_work(req);          // ~50µs, inline, no await
    write_response(out).await;
}
```

The short worker `await`s the `JoinHandle` while heavy runs — it's free, not blocked. Heavy work never holds a short worker. This alone removes the root cause.

**Option B — two separate runtimes (maximum isolation):** A short runtime (4 workers) handles accept + I/O + short CPU; a heavy runtime (8 workers, pinned to disjoint cores) handles heavy work, reached via a channel. Choose this if you need per-pool CPU pinning/priority or the heaviest bursts are sustained; it's more code but gives the cleanest separation.

## The 100,000 idle connections

These are **I/O-bound, not CPU-bound**. Tokio's event loop multiplexes them with the kernel (`epoll`/`kqueue`): idle connections produce no events, so the polling cost is negligible and a handful of worker threads service all of them. Keep their I/O on the **short** pool (short requests arrive through these connections). Watch only for user-space *memory* — 100k connection states can be ~100 MB–500 MB; size buffers accordingly, but this is not a throughput or latency issue.

## Expected result

- Short p99: **~0.1–0.2 ms** (was 25 ms), stable even during heavy-request bursts, well under 2 ms.
- Heavy: still ~10 ms per request (was ~10 ms + queue on shared workers), degrading gracefully under heavy bursts without affecting short.
- Total footprint: 12 of 16 cores, 4 spare.

## Tuning notes

- The hard constraint is short p99, so give the short pool the headroom. If short requests *also* burst (not stated here), bump short to 6–8 workers and take cores from heavy.
- Set `max_threads` (blocking pool) to the heavy pool size rather than the default `num_cpus + 5` (21), to avoid over-subscribing cores with idle heavy threads.
- Verify with per-pool metrics: short-worker queue depth and p99 should be flat during heavy bursts; heavy-pool queue depth may rise during heavy bursts (acceptable).

### Answer D

# Cause

The runtime itself isn't undersized — the workload mix is. On one multi-threaded tokio runtime, short and heavy requests share the same worker pools. A heavy task holds its worker for ~10 ms of CPU; tokio's work-stealing only helps *between* workers, so a short request that lands on a busy worker (or gets enqueued behind several heavy tasks on that worker's local queue) waits. With bursts, heavy tasks arrive faster than they drain on individual workers, so short requests queue behind 1–2 heavy tasks — exactly the ~25 ms p99 observed. CPU-bound 10 ms tasks also can't be preempted cooperatively.

Note the CPU budget is nowhere near exhausted:

| Workload | Rate | CPU/req | CPU-seconds/sec |
|---|---|---|---|
| Short | 40,000 rps | 50 µs | 2.0 |
| Heavy | 400 rps | 10 ms | 4.0 |
| **Total** | | | **6.0 of 16 cores** |

The fix is **isolation**, not more cores.

# Fix

Run two runtimes (or one runtime plus a dedicated CPU pool) and keep the 100k connections on the I/O side:

1. **Short-request runtime** — its own tokio runtime, 6 worker threads. Handles all I/O (including the 100k connections) and dispatches short requests.
2. **Heavy runtime / blocking pool** — dedicated threads for compression/JSON. Either a second tokio runtime (`Builder::new_multi_thread().worker_threads(6)`) crossed via a channel, or `spawn_blocking` with the blocking pool size capped (the default 512 threads would be wasteful). Use a **bounded queue** and shed/load-shed heavy requests beyond capacity so a burst can't grow unboundedly.
3. **Connections** — 100k idle connections are fine for epoll-based tokio (tens of MB of state). Just ensure no CPU-bound work ever runs on the connection-owning worker.

# Capacity numbers

- **Short path:** 1 worker = 1/50 µs = 20,000 rps. With 6 workers → **120,000 rps capacity vs 40,000 demand (33% util)**. Queueing delay at this utilization is microseconds — p99 ≈ 50 µs CPU + ε, comfortably under 2 ms.
- **Heavy path:** 1 worker = 100 rps. With 6 workers → **600 rps capacity vs 400 demand (67% util)**. Worst-case added wait = queue depth × 10 ms; a bounded queue of ~24 caps it at ~240 ms, and backpressure rejects beyond that. (You didn't state a heavy p99 target — if you want ~50 ms p99 there, cut the queue to ~4.)
- **Core budget:** 6 + 6 = 12 worker threads, leaving 4 cores for kernel, the accept loop, heartbeat timers, and burst headroom.

# Why this fixes the p99

Short requests can no longer be delayed by heavy work at all — they only ever compete with each other on the short pool, where utilization is 33%. Heavy bursts degrade only the heavy path (bounded queue, graceful shedding), which is the correct tradeoff. As a sanity check: 25 ms ≈ one heavy task's 10 ms plus queueing; removing that queueing collapses p99 toward the ~50 µs service time plus scheduler noise.
