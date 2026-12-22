# Task rv-13-rust-async

## Prompt

Review this Rust service code running on a multi-threaded Tokio runtime. Report defects with location,
reason, consequence and fix.

```rust
async fn handle(state: Arc<AppState>, req: Request) -> Response {
    let mut db = state.db.lock().unwrap();          // std::sync::Mutex<Db>
    let user = db.load_user(req.user_id);
    let profile = fetch_profile(&state.http, user.id).await;
    db.save_visit(user.id);
    drop(db);
    let report = std::fs::read_to_string(&state.report_path).unwrap();
    let digest = sha256_iterated(&report, 10_000_000);   // ~2 s of CPU
    Response::ok(profile, digest)
}

/// `ids` comes from a bulk endpoint and can hold up to 50,000 entries.
async fn fan_out(ids: Vec<u64>, http: Client) -> Vec<Profile> {
    let mut handles = Vec::new();
    for id in ids {
        handles.push(tokio::spawn(fetch_profile_owned(http.clone(), id)));
    }
    let mut res = Vec::new();
    for h in handles { res.push(h.await.unwrap()); }
    res
}

/// queue.recv_and_ack(): receives one message, acks it to the broker, then decodes the payload.
async fn poll_once(state: Arc<AppState>) {
    tokio::select! {
        _ = tokio::time::sleep(Duration::from_secs(2)) => {}
        msg = state.queue.recv_and_ack() => process(msg).await,
    }
}
```

## Planted defects (score each 1 = found and correctly explained, 0 = not found)

1. handle: a std::sync::MutexGuard is held across .await; the future is not Send (cannot be spawned on the multi-threaded runtime) and the lock blocks other tasks for the whole network call; release it before awaiting or use an async-aware design
2. handle: blocking std::fs::read_to_string on an async worker thread; use tokio::fs or spawn_blocking
3. handle: ~2 s of CPU work on the async runtime starves other tasks on that worker; move it to spawn_blocking/rayon
4. fan_out: unbounded concurrency (up to 50,000 simultaneous requests); limit with a semaphore or buffer_unordered
5. poll_once: recv_and_ack is not cancel-safe; if the sleep branch completes while recv_and_ack has already acked internally but not yet returned, select! drops that future and the acknowledged message is lost

Also count false_positives: claimed defects that are not real.

## Answers

### Answer A

The code runs on a multi-threaded Tokio runtime. Several async-unsafe / blocking patterns are present.

### 1. `handle` – Mutex held across an await

**Location:** `let mut db = state.db.lock().unwrap(); … fetch_profile(...).await; … db.save_visit …`

*Reason*  
`state.db` is `std::sync::Mutex<Db>`. The `MutexGuard` is held while `fetch_profile(&state.http, user.id).await` is awaited. `std::sync::Mutex` blocks the OS thread.

*Consequence*  
The worker thread is blocked for the whole HTTP request. Other tasks that need the same mutex are serialized, thread starvation / deadlock risk and loss of scalability. The lock is also held for the later `save_visit`.

*Fix*  
Release the lock before the await, or use an async mutex.

```rust
let user = {
    let mut db = state.db.lock().unwrap();
    db.load_user(req.user_id)
};
// drop guard
let profile = fetch_profile(&state.http, user.id).await;
{
    let mut db = state.db.lock().unwrap();
    db.save_visit(user.id);
}
```

Prefer `tokio::sync::Mutex` for async code.

### 2. `handle` – blocking I/O on the Tokio worker

**Location:** `let report = std::fs::read_to_string(&state.report_path).unwrap();`

*Reason* `std::fs::read_to_string` is blocking.

*Consequence* The Tokio worker thread is blocked for the file read, reducing concurrency.

*Fix* `tokio::fs::read_to_string` or `tokio::task::spawn_blocking`.

### 3. `handle` – CPU-bound work on the async runtime

**Location:** `let digest = sha256_iterated(&report, 10_000_000); // ~2 s of CPU`

*Reason* ~2 s of pure CPU work is executed on a Tokio worker thread.

*Consequence* The executor thread is starved for ~2 s, delaying all other tasks.

*Fix* Run in `spawn_blocking` or a dedicated CPU pool.

```rust
let digest = tokio::task::spawn_blocking(move || sha256_iterated(&report, 10_000_000))
    .await.unwrap();
```

Also avoid `unwrap()` on the file read – handle the error.

### 4. `fan_out` – unbounded `tokio::spawn` for 50k items

**Location:** `for id in ids { handles.push(tokio::spawn(fetch_profile_owned(http.clone(), id))); }`

*Reason* One task is spawned per id, up to 50 000. All handles are collected then awaited sequentially.

*Consequence* Huge allocation overhead, scheduler pressure, possible OOM / task limit exhaustion. `h.await.unwrap()` will panic on error.

*Fix* Bound concurrency. Use a stream with a buffer / semaphore:

```rust
use futures::stream::{self, StreamExt};
let stream = stream::iter(ids)
    .map(|id| fetch_profile_owned(http.clone(), id))
    .buffer_unordered(100); // limit concurrency
let res = stream.collect::<Vec<_>>().await;
```

Avoid `unwrap`, propagate errors.

### 5. `poll_once` – select! with sleep cancels the receive

**Location:** 
```rust
tokio::select! {
    _ = tokio::time::sleep(Duration::from_secs(2)) => {}
    msg = state.queue.recv_and_ack() => process(msg).await,
}
```

*Reason* `select!` cancels the loser branch. The 2 s sleep competes with `recv_and_ack`. If the sleep wins, the receive future is dropped mid-flight. The comment says `recv_and_ack` receives, acks, then decodes – acking before processing means a message can be acked and then lost if the future is cancelled or `process` fails.

*Consequence* Message loss / duplicate consumption, a 2 s hard timeout on every poll, and `poll_once` only processes one message and then returns.

*Fix* Use a proper timeout and a continuous loop, and ack after successful processing:

```rust
loop {
    let msg = match tokio::time::timeout(Duration::from_secs(2), state.queue.recv()).await {
        Ok(m) => m,
        Err(_) => continue,
    };
    process(msg).await;
    // ack only after success
}
```

Or keep `recv_and_ack` but never cancel it; use `timeout` wrapper, not a competing sleep branch.

These changes remove blocking calls from the async runtime, prevent lock-holding across awaits, bound task creation, and avoid premature cancellation of I/O.

### Answer B

The repo contains no source files — the code is inline in the prompt, so I'll review it directly. Here is the full review.

## 1. `handle` — `state.db.lock().unwrap()` guard held across `.await`

**Location:** first two lines (`let mut db = state.db.lock().unwrap();` … `fetch_profile(...).await`)

- **Reason:** `std::sync::MutexGuard` is `!Send`, so the future holding it across the `fetch_profile` await point is `!Send`. On a multi-threaded Tokio runtime any code path that spawns this future (`tokio::spawn`) fails to compile. Even where it compiles, it is still wrong: a `std` blocking mutex held across an `.await` blocks the runtime worker thread (the await yields, but the guard keeps the mutex; other tasks contending on `state.db` will block a `blocking_pool`/worker thread) and serializes work that never needed to be serialized.
- **Consequence:** compile error with `tokio::spawn`, or—worse—worker-thread blocking/starvation and potential deadlock: task A holds the mutex across the HTTP await; a task on the same or another worker calls `lock()`, blocks the thread; if the HTTP fetch can't progress without that thread, the whole runtime stalls.
- **Fix:** never hold a `std::sync::MutexGuard` across `.await`. Narrow the critical section: `let user = state.db.lock().unwrap().load_user(...);` … drop the guard … `.await` … then re-acquire the mutex and `save_visit`. Better still, use `tokio::sync::Mutex` (guard is `Send` and `await`-safe) or drop the mutex for the async part entirely.

## 2. `handle` — synchronous file I/O and ~2 s CPU on an async worker thread

**Location:** `std::fs::read_to_string(...)` + `sha256_iterated(&report, 10_000_000)`

- **Reason:** `std::fs::read_to_string` is a blocking syscall and `sha256_iterated` is ~2 s of CPU-bound work. Both run inside the async function body on a runtime worker thread.
- **Consequence:** each `handle` blocks a worker for ~2 s; with N workers (default = CPU cores), a handful of concurrent requests starves or freezes the entire runtime. Note this happens *after* the `.await`, i.e., on the same thread as the task.
- **Fix:** `let report = tokio::fs::read_to_string(&state.report_path).await?;` and `let digest = tokio::task::spawn_blocking(move || sha256_iterated(&report, 10_000_000)).await?;` (or a background worker). The 2 s CPU load suggests the hash should perhaps be precomputed/cached instead of computed per request.

## 3. `handle` — panic paths / no error handling

**Location:** every `.unwrap()` (`lock().unwrap()`, `read_to_string(...).unwrap()`), and `drop(db)` placement

- **Reason:** mutex poisoning, missing/unreadable report file, etc. all panic. `unwrap()` on a `Result` that can fail surfaces as an opaque panic inside a spawned task (surfacing as `JoinError` to an outer caller, or killing the task). Also `drop(db)` after `await` does nothing useful — the guard is dropped at end of scope anyway; the real issue is the guard shouldn't be held across the await (see #1).
- **Consequence:** request failures become panics; poisoned mutex poisons all subsequent requests (all `.lock().unwrap()` panic).
- **Fix:** propagate errors (`anyhow`/`Result`), handle `InvalidError`/poisoned locks, and structure the code so panics can't take down the service.

## 4. `fan_out` — unbounded spawning and unwrapping every handle

**Location:** whole function

- **Reason:** up to 50,000 entries → up to 50,000 `tokio::spawn` tasks, each holding a `JoinHandle` and a `Client` clone, all in flight at once. No concurrency limit, no timeout, no cancellation.
- **Consequence:** enormous memory/CPU overhead (task allocation per HTTP call), exhausted connections/sockets/rate limits from the upstream profile service, and the process hangs if any one fetch hangs. Then `h.await.unwrap()` re-panics on the first `JoinError` (task panic, or any error the async fetch turned into), so a single bad `id` kills the entire 50,000-element batch.
- **Fix:** bound concurrency and handle errors, e.g.
  ```rust
  use futures::{stream, StreamExt};
  use tokio::time::{timeout, Duration};
  let mut stream = stream::iter(ids).map(|id| fetch_profile_owned(http.clone(), id)).buffer_unordered(64);
  let mut res = Vec::new();
  while let Some(result) = stream.next().await {
      match result { Ok(p) => res.push(p), Err(_) => { /* log/skip */ } }
  }
  ```
  Or use `JoinSet` with an explicit concurrency cap plus a per-request `tokio::time::timeout`, and collect `Result`/`Option` instead of `unwrap`.

## 5. `poll_once` — ack-before-process + cancellation can silently lose messages

**Location:** `recv_and_ack()` future inside `tokio::select!`, and `process(msg).await`

- **Reason:** the stated contract of `recv_and_ack()` is *receive → ack → decode*. Two problems:
  - When the `sleep` arm wins, the in-progress `recv_and_ack()` future is dropped at an arbitrary await point. If the message has already been received and acked by the broker at that moment (i.e., before the decode/return), dropping the future **discards the acked message** — it will never be redelivered, and it is never processed. Acked-but-lost messages are silent data loss.
  - Even on the success path, the message is acked before `process()` runs. If `process()` panics, fails, or is dropped, the message has already been acked → lost. And the whole-message-acked-then-partially-decoded model makes the select cancellation unsafe.
- **Consequence:** messages can be silently dropped (data loss), or re-processed/lost depending on broker semantics.
- **Fix:** do not ack before processing. Receive without ack (`recv()`), then:
  ```rust
  msg = state.queue.recv() => { process(msg).await; state.queue.ack(msg.id).await; }
  ```
  Ack only after `process` succeeds; on failure, don't ack (or ack with retry/nack) so the broker redelivers. Also don't put a non-idempotent receive-and-ack inside a cancellable `select!` arm — either split receive/ack or make the arm future cancellation-safe (e.g., hold the receipt outside the race).

### Priority order

1. **`poll_once` message loss** (silent data loss — highest priority).
2. **`handle` holding a std mutex across `.await` + blocking CPU/file I/O on a worker thread** (compile error / runtime stall).
3. **`fan_out`** unbounded concurrency + `unwrap` on 50k handles (batch-killing failure mode).
4. Error handling/panic paths in `handle` and missing `.await`/error handling around `read_to_string`.

Also worth noting (secondary): `sha256_iterated` being ~2 s of CPU per request is itself a smell — precompute or cache the digest, and `drop(db)` should be removed/replaced by scoping the critical section.

### Answer C

## Defect Review

### 1. `std::sync::Mutex` held across an `.await` — `handle`, lines 2–5
**Location:** `let mut db = state.db.lock().unwrap();` … lock released only at line 6.
**Reason:** The guard is acquired *before* `fetch_profile(...).await` and dropped *after*. A `std::sync::MutexGuard` is `!Send`, so the `handle` future is `!Send` — it cannot be `tokio::spawn`-ed on a multi-threaded runtime at all. Even if polled inline, the lock is held for the entire duration of the network I/O.
**Consequence:** (a) Compile failure if `handle` is spawned on the multithreaded runtime; (b) every other thread needing the DB blocks for the whole latency of the HTTP call — all DB access serializes on the slowest network call; a hung upstream holds the lock indefinitely → cascade stall of the whole runtime.
**Fix:** Don't hold the lock across the await, and use an async-safe mutex:
```rust
let user = { let mut db = state.db.lock().unwrap(); db.load_user(req.user_id) };
let profile = fetch_profile(&state.http, user.id).await;
{ let mut db = state.db.lock().unwrap(); db.save_visit(user.id); }
```
(or `tokio::sync::Mutex` if holding across awaits is ever needed again).

### 2. Blocking I/O + ~2 s CPU on a worker thread — `handle`, lines 7–8
**Location:** `std::fs::read_to_string(...)` and `sha256_iterated(&report, 10_000_000)`.
**Reason:** Both run synchronously inside an async task on a runtime worker thread.
**Consequence:** The worker thread is blocked for ~2 seconds, starving every other task scheduled on it. Under concurrent load, this looks like the runtime has frozen; latency spikes and throughput collapse.
**Fix:**
```rust
let report = tokio::task::spawn_blocking(|| std::fs::read_to_string(&state.report_path)).await...;
let digest = tokio::task::spawn_blocking(|| sha256_iterated(&report, 10_000_000)).await...;
```

### 3. `unwrap()` on lock and file I/O — `handle`, lines 2 and 7
**Reason:** A poisoned mutex (prior guard panicked) or a missing/unreadable file panics the task.
**Consequence:** Transient failures become hard panics (lost request, possibly aborting the worker thread) instead of a graceful error response; the poison is permanent for the process.
**Fix:** Propagate `Result`s and return `Response` errors; don't unwrap.

### 4. Unbounded concurrency in `fan_out` — lines 15–16
**Reason:** Up to 50,000 tasks are spawned at once with no limit.
**Consequence:** 50k simultaneous HTTP requests exhaust the client's connection pool, spike memory/CPU, overwhelm the upstream service, and starve unrelated work on the runtime.
**Fix:** Bound concurrency with a semaphore:
```rust
let sem = Arc::new(tokio::sync::Semaphore::new(100));
let handles = ids.into_iter().map(|id| {
    let sem = sem.clone(); let http = http.clone();
    tokio::spawn(async move {
        let _p = sem.acquire().await;
        fetch_profile_owned(http, id).await
    })
}).collect();
```

### 5. One failure kills the whole batch — `fan_out`, line 19
**Reason:** `h.await.unwrap()` — the first failed fetch panics, and the remaining handles are dropped (cancelling their tasks).
**Consequence:** A single transient failure loses the entire 50k-item result set; no partial success is returned.
**Fix:** Collect `Result<Profile, _>`, keep successes, and handle/retry failures instead of unwrapping.

### 6. Ack before decode/process — `poll_once`, line 27
**Reason:** Per the documented contract, `recv_and_ack()` acks to the broker *before* the payload is decoded and `process(msg)` runs.
**Consequence:** If decoding or `process` fails/panics, the message is already acknowledged → permanently lost. The system silently converts at-least-once delivery into at-most-once (silent data loss).
**Fix:** Receive without acking, decode + process, then ack only on success (or use the broker's peek/ack-after-consume pattern).

---
Minor notes: `drop(db)` is redundant (guard drops at end of scope); the 2 s `sleep` in the `select!` is fine as a fallback poll interval, provided `recv_and_ack()` is truly async (if it does blocking I/O internally, it needs `spawn_blocking`).

### Answer D

### Code Review Report

#### 1. Function: `handle`

**Defect A: Holding a synchronous Mutex guard across an `.await` point**
* **Location:** `let mut db = state.db.lock().unwrap();` (line 2) through `let profile = fetch_profile(...).await;` (line 4).
* **Reason:** The code uses `std::sync::Mutex`. When `fetch_profile(...).await` is called, the task yields to the Tokio executor, but the `MutexGuard` remains held. In a multi-threaded runtime, this blocks any other thread trying to acquire the lock while the I/O is pending.
* **Consequence:** Massive performance degradation due to request serialization and high risk of deadlocks if the executor becomes starved or if multiple tasks contend for the lock.
* **Fix:** Use `tokio::sync::Mutex` instead of `std::sync::Mutex`, or restructure the code to release the lock before calling `.await` (e.g., load the data, drop the guard, then fetch the profile).

**Defect B: Blocking I/O on the executor thread**
* **Location:** `let report = std::fs::read_to_string(&state.report_path).unwrap();` (line 7).
* **Reason:** `std::fs::read_to_string` is a synchronous, blocking operation.
* **Consequence:** It blocks the entire OS thread currently running the task, preventing the Tokio executor from processing other scheduled tasks on that thread. This leads to increased latency and potential thread starvation.
* **Fix:** Use `tokio::fs::read_to_string(...).await`.

**Defect C: CPU-intensive work on the executor thread**
* **Location:** `let digest = sha256_iterated(&report, 10_000_000);` (line 8).
* **Reason:** This is a heavy CPU-bound operation (~2s) being run directly in an `async` function.
* **Consequence:** It "hijacks" the executor thread for 2 seconds, preventing it from handling other lightweight tasks and causing high tail latency across the service.
* **Fix:** Wrap the CPU-intensive work in `tokio::task::spawn_blocking`.

---

#### 2. Function: `fan_out`

**Defect: Unbounded concurrency / Resource exhaustion**
* **Location:** The `for id in ids` loop spawning tasks (lines 14–17).
* **Reason:** The function attempts to spawn a new Tokio task for every ID in the input vector. For a bulk request of 50,000 entries, this creates 50,000 concurrent tasks and potentially 50,000 simultaneous network connections.
* **Consequence:** This can lead to rapid exhaustion of system resources, including memory, file descriptors (sockets), and network bandwidth, likely resulting in `EMFILE` errors or system crashes.
* **Fix:** Limit concurrency using a `tokio::sync::Semaphore` or use `futures::stream::StreamExt::buffer_unordered` to process the IDs with a fixed maximum concurrency level.

---

#### 3. Function: `poll_once`

**Defect: Cancellation safety violation in `tokio::select!`**
* **Location:** `msg = state.queue.recv_and_ack() => process(msg).await` (line 25).
* **Reason:** `tokio::select!` cancels all branches except the winner. If the `sleep` branch completes, the `recv_and_ack()` future is dropped. Because `recv_and_ack()` performs a side effect (acknowledging the message to the broker) before returning the payload, the future might be dropped *after* the ACK is sent but *before* `process(msg)` is called.
* **Consequence:** Permanent message loss. The broker believes the message was successfully handled because of the ACK, but the application logic never actually processed it.
* **Fix:** Ensure the message retrieval and acknowledgment are cancellation-safe, or perform the `recv_and_ack` outside of the `select!` block if the timeout is intended to apply only to the waiting period.

### Answer E

Here is the code review for the provided Rust service.

### 1. Holding a Synchronous Mutex Guard across an `.await` point
* **Location:** `handle` function: `let mut db = state.db.lock().unwrap();` ... `let profile = fetch_profile(...).await;`
* **Reason:** The code uses `std::sync::Mutex`. The guard `db` is held while the `fetch_profile` future is awaited. `std::sync::MutexGuard` is not `Send`.
* **Consequence:** 
    * **Compilation Error:** In a multi-threaded Tokio runtime, `tokio::spawn` requires the future to be `Send`. Because the guard is held across an `.await`, the compiler will reject the code.
    * **Runtime Starvation:** If this were run on a single-threaded executor, holding a synchronous lock while suspended prevents any other task from acquiring the lock, effectively deadlocking the executor's ability to make progress on that resource.
* **Fix:** Use `tokio::sync::Mutex` instead of `std::sync::Mutex`, or restructure the code so the lock is dropped before the `.await` call.

### 2. Blocking I/O in an Async Context
* **Location:** `handle` function: `let report = std::fs::read_to_string(&state.report_path).unwrap();`
* **Reason:** `std::fs::read_to_string` is a synchronous, blocking I/O operation.
* **Consequence:** It blocks the entire Tokio worker thread for the duration of the disk read. This prevents the executor from running other scheduled tasks on that thread, leading to increased latency and reduced throughput across the service.
* **Fix:** Use `tokio::fs::read_to_string`.

### 3. CPU-Bound Work on the Async Executor
* **Location:** `handle` function: `let digest = sha256_iterated(&report, 10_000_000);`
* **Reason:** This is a heavy, long-running (~2s) synchronous CPU computation being executed directly within the async task.
* **Consequence:** It "hijacks" the worker thread for 2 seconds. Since Tokio threads are designed for short-lived asynchronous tasks, this causes massive latency spikes for every other task assigned to that worker thread.
* **Fix:** Wrap the heavy computation in `tokio::task::spawn_blocking`.

### 4. Unbounded Concurrency / Resource Exhaustion
* **Location:** `fan_out` function: `for id in ids { handles.push(tokio::spawn(...)); }`
* **Reason:** The function spawns a new task for every ID in the input vector without any limit.
* **Consequence:** With up to 50,000 entries, the service will attempt to spawn 50,000 tasks simultaneously. This can lead to massive memory consumption, extreme scheduling overhead, and can overwhelm the downstream HTTP service or exhaust system resources like file descriptors/sockets.
* **Fix:** Use a `tokio::sync::Semaphore` to limit concurrency, or use `futures::StreamExt::buffer_unordered` to process the IDs with a controlled degree of parallelism.

### 5. Brittle Error Handling (Panic Risk)
* **Location:** Multiple: `.unwrap()` in `handle` and `fan_out`.
* **Reason:** Use of `.unwrap()` on I/O operations and task JoinHandles.
* **Consequence:** A single transient file error or a single panicking sub-task in `fan_out` will cause the entire request or the entire batch processing to crash.
* **Fix:** Replace `.unwrap()` with proper error handling using `Result` and the `?` operator.

### Answer F

No source tree exists — the snippet in the prompt is the artifact under review, so I'll review it function by function. No toolchain/bash is available here, so this is a careful manual review.

# Review: defects

## `handle` — `async fn handle(...)`

**1. `std::sync::MutexGuard` held across `.await` (line 2–4)**
- Location: `handle`, guard from `state.db.lock().unwrap()` held across `fetch_profile(...).await`.
- Reason: `std::sync::MutexGuard` is `!Send`. The future returned by `handle` is therefore `!Send`, so on a **multi-threaded Tokio runtime** `tokio::spawn(handle(...))` does not compile (`future cannot be sent between threads safely`). If it compiles because the code path is awaited inline instead of spawned, the guard is still held for the entire network latency of `fetch_profile`.
- Consequence: deadlock/stall. A `std::sync::Mutex::lock()` blocks the *OS thread*. While the task holding the guard is parked awaiting the network, any other task on the runtime worker threads that calls `state.db.lock()` blocks a worker thread. All workers blocked → the runtime cannot poll the task that holds the lock → stall until network completes; concurrent requests serialize on the lock (throughput ≈ 1 / (network latency + CPU time)). Clippy flags this as `await_holding_lock`.
- Fix: never hold a `std::sync::Mutex` across `.await`. Load the user under the guard, drop it, await the network call, re-acquire the guard only for the cheap `save_visit`. (If a truly async lock is needed, use `tokio::sync::Mutex` — but prefer not to hold it across the network call at all.)

**2. Blocking filesystem I/O on a runtime worker thread (line 6)**
- Location: `std::fs::read_to_string(&state.report_path).unwrap()`.
- Reason: `std::fs::read_to_string` is a synchronous syscall (cold cache, network mount → arbitrarily long). Executing it directly in an async task blocks a worker thread.
- Consequence: worker-thread stalls for all co-located tasks; plus `.unwrap()` panics on *any* IO error (missing/unreadable file), taking the request down with a panic.
- Fix: `tokio::fs::read_to_string(...)` (or `spawn_blocking`), and propagate the error instead of `unwrap()` (map to a 5xx response). Since the file is static, consider loading it once at startup (cache in `Arc<str>` / `OnceLock`).

**3. CPU-bound hashing on the runtime worker thread (line 7)**
- Location: `sha256_iterated(&report, 10_000_000)` (~2 s of CPU).
- Reason: ~2 s of synchronous CPU inside an async task on a worker thread (also recomputed on *every* request over the same report).
- Consequence: every request monopolizes one worker thread for ~2 s, starving all other tasks scheduled on it; under load the runtime is fully consumed and latency collapses.
- Fix: `tokio::task::spawn_blocking(move || sha256_iterated(&report, 10_000_000))`, or precompute/cache the digest at startup (or in a background task) so the request path does no CPU work.

**4. `.lock().unwrap()` panics on poison (line 2)**
- Reason: if `fetch_profile` (or anything inside the guard scope) panics, the guard unwinds and poisons the mutex; every subsequent `.lock().unwrap()` in the process panics → cascading failures.
- Consequence: one flaky request permanently breaks `handle` (or crashes the process).
- Fix: handle poisoning (`unwrap_or_else(|e| e.into_inner())` or a proper error path), and don't hold the guard across fallible code (see #1).

## `fan_out` — `async fn fan_out(...)`

**5. Unbounded task spawning — up to 50,000 concurrent tasks (loop over `ids`)**
- Location: `for id in ids { handles.push(tokio::spawn(...)); }`
- Reason: no concurrency limit. `Vec::new()` also has zero capacity, causing reallocation churn.
- Consequence: ~50k task allocations and scheduler overhead; 50k in-flight HTTP requests against the shared client (connection-pool pressure, target-service rate limiting / 429s, timeout tail blowup); memory footprint (each task is a heap allocation plus runtime bookkeeping).
- Fix: bound concurrency, e.g. `futures::stream::iter(ids).map(...).buffer_unordered(N)` (N = 16–64) or a `tokio::sync::Semaphore` with N `acquire_owned()` permits; pre-size with `Vec::with_capacity(ids.len())`.

**6. `h.await.unwrap()` on the JoinHandle (final loop)**
- Location: `for h in handles { res.push(h.await.unwrap()); }`
- Reason: if any spawned task panics (or the task is cancelled), `h.await` yields `Err(JoinError)` and `unwrap()` panics inside `fan_out`.
- Consequence: the entire 50k-result batch is discarded and fails with a panic even though most tasks succeeded; already-spawned handles that were dropped are *detached* (their tasks keep running — leaked work); one bad `id` sinks the whole bulk request.
- Fix: collect per-task outcomes gracefully — e.g. `res.push(h.await.unwrap_or(Err(...)))`, or iterate a stream of `Result<Profile, E>` and report failures individually instead of aborting the batch.

## `poll_once` — `async fn poll_once(...)`

**7. Ack-before-process / cancel-unsafe `recv_and_ack` inside `select!` — message loss**
- Location: `msg = state.queue.recv_and_ack() => process(msg).await`.
- Reason: the documented contract of `recv_and_ack()` is *receive → ack to broker → decode payload*. The ack is a side effect of the future, and `select!` **cancels** the losing branch by dropping it. Two failure modes:
  - Timeout case: if the 2 s sleep wins (slow broker response), the `recv_and_ack` future is dropped after the ack — the message is consumed and acked but never decoded/processed → **permanent message loss** (the broker will never redeliver an acked message).
  - Crash case (happy path): ack happens *before* `process()` runs or after any panic in the decode step → if the task fails, the message is still lost → at-most-once instead of at-least-once delivery.
- Consequence: messages silently disappear; `process()` may run for a message that should have been retried, and no retry is ever scheduled. Also the dropped `recv_and_ack` future may leave the broker client in an inconsistent state (e.g. buffered undelivered messages) — the future is not cancel-safe.
- Fix: invert the side effects — receive (with timeout) → `process(msg)` → ack:
  ```rust
  let msg = match tokio::time::timeout(Duration::from_secs(2), state.queue.receive()).await {
      Ok(m) => m,
      Err(_) => return,            // or {} — no ack yet, broker redelivers
  };
  process(&msg).await?;             // process first
  state.queue.ack(msg.id).await;    // ack only after success
  ```
  If processing must be retried on failure, use a nack/redeliver path, and make `process()` idempotent (at-least-once delivery is expected).

**8. The 2 s idle sleep cancels an in-flight (possibly acking) receive**
- Location: the `sleep(Duration::from_secs(2))` branch.
- Reason: cancelling an in-progress `recv_and_ack` is only safe if the receive step has no side effects; here the side effect (ack) is *inside* the future being cancelled (see #7). Even absent the ack, if the message was received but not acked before the drop, the broker will redeliver → **duplicate processing** of the same message.
- Consequence: dropped/duplicated messages or acked-but-unprocessed messages, as above.
- Fix: keep the timeout around the pure receive only (as above); never cancel a mutating future. If the timeout is a feature you want, it should wrap a pure `receive()` call, never `recv_and_ack()`.

---

## Quick reference

| # | Function | Defect | Sev |
|---|----------|--------|-----|
| 1 | `handle` | std `MutexGuard` held across `.await` → `!Send` future; lock held for network latency | Critical |
| 2 | `handle` | Blocking `std::fs::read_to_string` + `unwrap()` on a worker thread | High |
| 3 | `handle` | ~2 s CPU hashing on worker thread (and per-request recomputation) | High |
| 4 | `handle` | `.lock().unwrap()` panics on poison | Medium |
| 5 | `fan_out` | Unbounded 50k spawned tasks | High |
| 6 | `fan_out` | `h.await.unwrap()` — one panic/Err fails whole batch; orphaned tasks | High |
| 7 | `poll_once` | Ack-before-process; cancel of `recv_and_ack` loses acked messages | Critical |
| 8 | `poll_once` | 2 s timeout cancels a mutating receive → lost/duplicated messages | High |

The single most important fix is #1 (structural: don't hold `std::sync::Mutex` across `.await` — split the lock into short, non-awaited sections), followed by #7 (do processing before acking). Together with the file/CPU offload (#2/#3) and bounded concurrency (#5), these bring the code into the shape a multi-threaded Tokio runtime expects.

### Answer G

No repository context — this is inline code, so I'll review it as a whole. Inline code has no file paths, so defects are cited by function/line of the snippet.

## `handle` (lines 2–9)

**1. `std::sync::MutexGuard` held across `.await`** — `state.db.lock().unwrap()` then `fetch_profile(&state.http, user.id).await` (line 4)
- Reason: the guard is live across the network await. `std::sync::MutexGuard` is `!Send`, so the `handle` future is `!Send` and cannot be spawned on a multi-threaded Tokio runtime (`tokio::spawn` requires `Send`) — this fails compilation; and even if it compiled, other tasks holding/awaiting that mutex block a worker thread.
- Consequence: serializes every request on the db lock for the full profile-fetch latency (network-bound), stalls the multi-threaded runtime, and can deadlock.
- Fix: read what you need (`user`), drop the guard, await, then re-lock just to save the visit. Or use `tokio::sync::Mutex` and keep it short-lived.

**2. `.unwrap()` on `db.lock()`** — line 2
- Reason: lock poisoning (a prior panic while holding the guard) makes `lock()` return `Err`.
- Consequence: all subsequent requests panic — the failure cascade.
- Fix: handle the poison error gracefully (return an error/500 instead of panic).

**3. Blocking file I/O on an async worker** — line 7 `std::fs::read_to_string(...)`
- Reason: synchronous disk read in async context.
- Consequence: blocks the multi-threaded worker thread; stalls every task scheduled on it; under load, throughput collapses.
- Fix: `tokio::fs::read_to_string` or `tokio::task::spawn_blocking`. Also note the `.unwrap()` panics on a missing/unreadable report file — propagate an error instead. (Also cheap to cache the report/digest, since the path is static.)

**4. ~2 s CPU in async context** — line 8 `sha256_iterated(&report, 10_000_000)`
- Reason: CPU-bound loop runs on the async executor thread.
- Consequence: each request occupies a worker core ~2 s; other tasks starve; latency spikes.
- Fix: `spawn_blocking`/dedicated CPU pool, or compute once and cache/precompute the digest.

**5. `drop(db)` ordering** — lines 5–6
- Minor: the guard is dropped right after `save_visit`, fine, but the visit is recorded *after* the profile fetch. If the fetch fails/panics, the visit is never recorded — decide and document whether that's intended; consider saving before/after explicitly.

## `fan_out` (lines 11–19)

**6. Unbounded task fan-out** — lines 14–17
- Reason: up to 50,000 `tokio::spawn` calls, one per id, with no concurrency cap.
- Consequence: memory exhaustion (50k futures + cloned clients), connection-pool exhaustion, unbounded CPU/spawn overhead.
- Fix: cap concurrency — e.g. `futures::stream::iter(ids).map(|id| fetch_profile_owned(http.clone(), id)).buffer_unordered(n)` or a `Semaphore`.

**7. `.unwrap()` on the join handle; one failure kills the batch** — line 18
- Reason: `h.await.unwrap()` panics on a task panic. Any single bad fetch aborts the whole endpoint, and the remaining handles are dropped, which detaches the spawned tasks in Tokio — they keep running in the background and burn resources while their results are discarded.
- Consequence: one transient fetch error → whole endpoint fails (500), wasted work for the remaining ~50k tasks.
- Fix: await JoinHandles collectively and record per-id failures; return partial results (or an error listing failures). Handle task errors instead of unwrapping.

## `poll_once` (lines 20–26)

**8. Timeout cancels a message that was already acked** — lines 21–24
- Reason: the 2 s `select!` drops `recv_and_ack()` on timeout. The described `recv_and_ack` *receives, acks to the broker, then decodes* — so a cancel mid-future (after the ack, before decode/process) means the message is acked but never processed or stored. The timeout branch discards the whole in-flight receive.
- Consequence: message loss — the at-least-once guarantee is broken; the message disappears silently.
- Fix: never ack inside a cancellable future. Receive → `process(msg).await` → ack only after successful processing (per-message `ack` after `process`), with the timeout applied to the recv wait only. Keep the process branch non-cancellable.

**9. Timeout drop also applies to in-progress decode/process if process itself is in the `select` branch... (minor)** — lines 22–23
- Reason: once the recv branch wins, `process(msg).await` runs *inside* the select branch; if anything later cancels the select (e.g., outer select), the in-progress process can be dropped mid-way without an ack decision. Keep the `select!` scoped to the recv wait only; run `process` and the ack outside it.

### Summary of the most consequential items
- `handle`: std Mutex guard across `.await` (compile/runtime break) + blocking I/O + ~2 s CPU on the executor.
- `fan_out`: unbounded 50k fan-out + `unwrap()` on join = whole batch dies on one failure, orphaned tasks leak.
- `poll_once`: timeout cancels an already-acked message = silent message loss.

### Answer H

**Defects Report – Rust Service (Tokio Runtime)**  

| Location | Defect | Reason | Consequence | Suggested Fix |
|----------|--------|--------|-------------|---------------|
| `async fn handle` – `let mut db = state.db.lock().unwrap();` | Blocking `std::sync::Mutex` in async context | `Mutex` blocks the thread until the lock is released; an async task can’t yield while holding it. | Thread‑pool starvation, possible deadlock if another async task holds the lock. | Replace with `tokio::sync::Mutex<Db>` (or `parking_lot::Mutex` + `spawn_blocking`), or keep the lock only for the minimal critical section. |
| `async fn handle` – `let report = std::fs::read_to_string(&state.report_path).unwrap();` | Synchronous file I/O in async function | Blocks the current async task while reading the file. | CPU thread starvation, reduced throughput. | Use `tokio::fs::read_to_string` (async) or run the call in `tokio::task::spawn_blocking`. |
| `async fn handle` – `let digest = sha256_iterated(&report, 10_000_000);` | CPU‑bound hashing in async context | Executes on the runtime thread; 2 s of CPU can block many concurrent tasks. | Degrades latency of all async tasks, possible thread‑pool exhaustion. | Run in `tokio::task::spawn_blocking` or move the hash to a dedicated thread pool. |
| `async fn handle` – `Response::ok(profile, digest)` | `unwrap()` on `sha256_iterated` (implied) | `sha256_iterated` returns a `Result`; using `unwrap()` may panic. | Service crash on hash failure. | Return a `Result<Response, Error>` and propagate errors. |
| `async fn fan_out` – `handles.push(tokio::spawn(fetch_profile_owned(http.clone(), id)));` | Unlimited task spawning for up to 50 000 IDs | Each `tokio::spawn` allocates a task, consumes heap & thread‑pool slots. | OOM or scheduling contention; excessive context switches. | Use `futures::stream::iter(ids).map(|id| fetch_profile_owned(http.clone(), id)).buffer_unordered(N)` (e.g., N = 100) to cap concurrency. |
| `async fn fan_out` – `res.push(h.await.unwrap());` | Unwrapping task result | A spawned task may panic or return `Err`, causing a panic. | Service crash if any profile fetch fails. | Handle `Result<Profile, _>` from `h.await`; propagate or log errors without panicking. |
| `async fn fan_out` – `http.clone()` per task | Unnecessary cloning of `Client` | `Client` is cheaply clonable but each clone shares the same connection pool; cloning 50 k times is wasteful. | Extra allocations, potential slowdown. | Clone once outside the loop and move the clone into the async closure, or pass a reference. |
| `async fn poll_once` – `msg = state.queue.recv_and_ack() => process(msg).await` | No error handling on `recv_and_ack` | If `recv_and_ack` returns an error, it will propagate out of `select!`. | Unexpected task termination. | Handle the `Result` from `recv_and_ack`; log and continue or exit gracefully. |
| `async fn poll_once` – `msg = state.queue.recv_and_ack()` | `msg` is awaited implicitly in `select!` but if the arm is never chosen, the future stays pending | Not an issue, but if `recv_and_ack` never resolves, `process` never runs. | Potential silent stall. | Add a timeout or retry logic if necessary. |
| General – use of `Arc<AppState>` | `AppState` contains `std::sync::Mutex<Db>` and potentially non‑Send/Sync fields | `Arc` is fine; but the inner `Mutex` may not be `Send`/`Sync` across threads if not using `tokio::sync::Mutex`. | May cause compile‑time or runtime errors on multi‑threaded usage. | Ensure all fields of `AppState` are `Send + Sync`; use async‑aware locks. |

### Quick Fix Checklist
1. **Replace all `std::sync::Mutex`** with `tokio::sync::Mutex` (or use `parking_lot::Mutex` + `spawn_blocking`).
2. **Convert blocking I/O** (`std::fs::read_to_string`) to asynchronous (`tokio::fs::read_to_string`) or move to `spawn_blocking`.
3. **Move heavy CPU work** (`sha256_iterated`) into `tokio::task::spawn_blocking`.
4. **Cap concurrency** in `fan_out` with `buffer_unordered` or a semaphore.
5. **Handle task results** (`h.await`) and `recv_and_ack` errors instead of `unwrap()`.
6. **Clone HTTP client once** and reuse it, or pass a reference.
7. **Return `Result` from `handle`** rather than panicking on `unwrap()`.

Implementing these changes will prevent thread‑pool starvation, avoid panics, and keep the service responsive under high load.

### Answer I

No project files in `/work` — reviewing the inline code as given. Line numbers refer to the snippet as pasted.

## Defects

### 1. Blocking `std::sync::Mutex` held across an `.await` — `handle`, line 2
**Location:** `let mut db = state.db.lock().unwrap();` … held until `drop(db)` on line 6, including the `fetch_profile(...).await` on line 4.
**Reason:** A synchronous mutex is acquired, then the task suspends on a network await while still holding it. A `std::sync::Mutex` lock waits by parking the OS thread.
**Consequence:** (a) Every other request that needs the DB is serialized on the *network latency* of this request, not the DB call. (b) Other runtime worker threads block on `.lock()` and are parked — with enough concurrent requests, all worker threads can end up parked while I/O callbacks wait for a free thread → thread-pool starvation / effective deadlock. (c) `unwrap()` means any panic inside the critical section poisons the mutex; every future `lock()` then panics, permanently killing the service.
**Fix:** Either scope the lock to the synchronous operations only —
```rust
let user = { let db = state.db.lock().unwrap(); db.load_user(req.user_id) };
let profile = fetch_profile(&state.http, user.id).await;
{ let mut db = state.db.lock().unwrap(); db.save_visit(user.id); }
```
or use `tokio::sync::Mutex` if the lock must span the await (and handle poisoning instead of `unwrap`).

### 2. Blocking file I/O on a runtime worker — `handle`, line 7
**Location:** `std::fs::read_to_string(&state.report_path).unwrap()`
**Reason:** Synchronous filesystem I/O runs directly on the Tokio worker thread.
**Consequence:** Blocks that worker for the duration of the read; during I/O stalls (slow disk, NFS, page cache misses) the worker can't process any I/O completions, adding latency to unrelated requests. Also `unwrap()` panics (e.g. file missing) and kills the worker.
**Fix:** `tokio::fs::read_to_string(...).await`, or move to `spawn_blocking` if it must stay sync.

### 3. ~2 s CPU-bound work on a runtime worker — `handle`, line 8
**Location:** `let digest = sha256_iterated(&report, 10_000_000);`
**Reason:** A ~2 second CPU loop runs on the async worker thread.
**Consequence:** One request blocks that worker for 2 s — no I/O, no other tasks can progress on that thread. Under concurrent load this turns into sustained tail latency and effective throughput collapse (N workers × 2 s CPU each).
**Fix:** Two-part: (a) don't recompute every request — the digest depends only on the report file, so compute once at startup (or cache keyed on mtime/hash) — this is the real fix; (b) if it must be computed per request, run it in `tokio::task::spawn_blocking`.

### 4. Unbounded concurrency in bulk fan-out — `fan_out`, lines 15–16
**Location:** the loop that does `tokio::spawn(fetch_profile_owned(http.clone(), id))` for every id.
**Reason:** Up to 50,000 tasks are spawned with no concurrency cap.
**Consequence:** All 50,000 requests hit the HTTP client's connection pool at once — the pool (typically ~100 connections) saturates, requests queue for a long time, memory balloons (50k live futures/sockets), and the target service gets a thundering herd. The runtime scheduler also chokes on 50k tasks.
**Fix:** Cap concurrency with a semaphore or windowed batches:
```rust
let sem = tokio::sync::Semaphore::new(100);
let handles = ids.into_iter().map(|id| {
    let sem = sem.clone(); let http = http.clone();
    tokio::spawn(async move {
        let _permit = sem.acquire().await.unwrap();
        fetch_profile_owned(http, id).await
    })
});
// then join_all / collect
```

### 5. One bad ID aborts the entire bulk request — `fan_out`, line 19
**Location:** `for h in handles { res.push(h.await.unwrap()); }`
**Reason:** `unwrap()` on each joined handle.
**Consequence:** A single 404, timeout, or panic in any of up to 50,000 fetches panics the whole request (and panics in spawned tasks surface as `JoinError` → panic here), losing all 50,000 results, including the successful ones.
**Fix:** Collect `Result`s and handle per-item errors:
```rust
let results = tokio::join_all(handles).await;
let res = results.into_iter().filter_map(|r| r.ok()).collect();
// or propagate/aggregate errors explicitly depending on the API contract
```

### 6. Ack-before-process → message loss — `poll_once`, line 27 (queue contract per line 23)
**Location:** `msg = state.queue.recv_and_ack() => process(msg).await`
**Reason:** Per the documented contract, `recv_and_ack()` acks to the broker *before* the payload is decoded. If decode (or `process`) then fails — corrupt payload, deserialization error, downstream failure — the message is already acked and will never be redelivered.
**Consequence:** Silent data loss: the system behaves at-most-once when consumers almost certainly expect at-least-once semantics. A poison pill or a transient decode bug drops messages with no trace.
**Fix:** Separate receive from ack: `recv()` → decode + `process(msg)` → `ack()` only on success. On failure, do not ack (broker redelivers) or explicitly nack/requeue, and ideally retry with a dead-letter path after N failures.

## Minor notes
- `fan_out` preserves order only by awaiting in spawn order — fine, but consider `join_all` for clarity.
- The 2 s `sleep` in `poll_once` adds up to 2 s of message latency; if the queue supports it, a channel/notify pattern is better than sleep polling.
- In `handle`, `save_visit` runs even if `fetch_profile` failed — verify that's intended (e.g., guard on the profile result).

### Answer J

### Defect Report – Rust Service (Tokio)

| # | Location | Defect | Reason | Consequence | Suggested Fix |
|---|----------|--------|--------|--------------|---------------|
| 1 | `async fn handle(...)` – line 2 (`let mut db = state.db.lock().unwrap();`) | **Blocking lock held across `await`** | The `std::sync::Mutex` lock is held while awaiting `fetch_profile`. In an async runtime a lock must not span an `await` because the future may yield while still holding a thread‑bound mutex. | Long network latency blocks the whole Tokio worker; other tasks waiting on `state.db` starve, potentially causing a deadlock if the lock is poisoned or if the worker thread is exhausted. | Move the async call **outside** the critical section, or split the critical section into two parts. Example:<br>```rust<br>let user = { let db = state.db.lock().unwrap(); db.load_user(req.user_id) };\nlet profile = fetch_profile(&state.http, user.id).await;\n{ let mut db = state.db.lock().unwrap(); db.save_visit(user.id); }\n```<br>Or replace `std::sync::Mutex` with `tokio::sync::Mutex`. |
| 2 | `async fn handle(...)` – line 6 (`let report = std::fs::read_to_string(&state.report_path).unwrap();`) | **Blocking I/O in async context** | `std::fs::read_to_string` blocks the Tokio thread until the file is read. | All other async tasks on that worker are blocked, hurting throughput. | Use `tokio::fs::read_to_string(&state.report_path).await?`. |
| 3 | `async fn handle(...)` – line 7 (`let digest = sha256_iterated(&report, 10_000_000);`) | **CPU‑bound work on async thread** | `sha256_iterated` performs ~2 s of hashing, keeping the async worker busy. | High CPU usage on a thread that should handle many lightweight async tasks; other tasks experience latency. | Offload to a blocking thread:<br>```rust<br>let report = report; // move into closure<br>let digest = tokio::task::spawn_blocking(move || sha256_iterated(&report, 10_000_000)).await.unwrap();\n``` |
| 4 | `async fn handle(...)` – lock usage | **Use of `std::sync::Mutex` in async code** | `std::sync::Mutex` is a blocking lock that can pause the runtime worker if contended. | Same as defect 1: potential deadlock and reduced concurrency. | Replace with `tokio::sync::Mutex` or an async‑aware lock. |
| 5 | `async fn handle(...)` – many `unwrap()` calls | **Unrecoverable panics** | `unwrap()` will panic on any error (e.g., I/O failure, poisoned mutex). | Service crashes for a single bad file or database failure. | Return `Result<Response, Error>` and propagate errors: `<handle>` → `<Result<...>>`. |
| 6 | `async fn fan_out(...)` – spawning 50 k tasks | **Excessive task creation** | Each `tokio::spawn` creates a task heap allocation and scheduler entry. 50 k tasks can exhaust memory and increase context switching. | High memory footprint, slow start‑up, possible OOM. | Use a bounded concurrency pattern (e.g., `tokio::sync::Semaphore`, `FuturesUnordered` with a limit). |
| 7 | `async fn fan_out(...)` – sequential `await` in loop | **Unnecessary serialization of results** | Awaiting each handle in order forces the loop to wait for the slowest task before collecting earlier results. | Throughput drops; tasks that finish early are idle while waiting. | Collect results concurrently:<br>```rust\nlet mut futures = futures::stream::FuturesUnordered::new();\nfor id in ids { futures.push(fetch_profile_owned(http.clone(), id)); }\nlet mut res = Vec::with_capacity(ids.len());\nwhile let Some(r) = futures.next().await { res.push(r); }\n``` |
| 8 | `async fn fan_out(...)` – `h.await.unwrap()` | **Unconditional panic on task failure** | Any `panic` or `JoinError` aborts the whole batch. | Service failure for a single bad request. | Handle errors: `<let res = h.await.map_err(|e| e.into())?;>` or collect `Result`. |
| 9 | `async fn fan_out(...)` – cloning `http` for each task | **Unnecessary clone churn** | Cloning a `reqwest::Client` is cheap but repeated 50 k times can still be wasteful. | Minor performance hit. | Clone once outside the loop and move the clone into the closure or use an `Arc<Client>`. |
| 10 | `async fn poll_once(...)` – `tokio::select!` with only two branches | **Dropping the receive future** | If the `sleep` branch fires first, the `recv_and_ack` future is dropped, leaving the message un‑acked and potentially lost. | Messages may be dropped or re‑delivered, reducing reliability. | Loop until a message arrives, or use `select!` inside a `loop` and re‑create the future each time. Example:<br>```rust\nloop {\n    match tokio::select! {\n        _ = tokio::time::sleep(Duration::from_secs(2)) => continue,\n        msg = state.queue.recv_and_ack() => {\n            if process(msg).await.is_err() { /* handle error */ }\n            break;\n        }\n    }\n}\n``` |
| 11 | `async fn poll_once(...)` – `process(msg).await` | **Ignoring processing errors** | If `process` returns `Err`, the error is dropped. | Silent failures, hard to debug. | Handle the result: `<if let Err(e) = process(msg).await { /* log / retry */ }>` |
| 12 | General | **Potential missing `Send`/`Sync` guarantees** | Passing `state: Arc<AppState>` into async functions assumes `AppState` is `Send + Sync`. If not, compilation fails or runtime errors. | Compile‑time error or race conditions. | Ensure `AppState` and all its fields implement `Send + Sync` or adjust usage accordingly. |

#### Quick Fix Checklist

| # | Action | Tool/Pattern |
|---|--------|--------------|
| 1 | Move async calls outside DB lock | Refactor critical section |
| 2 | Replace blocking I/O with Tokio I/O | `tokio::fs::read_to_string` |
| 3 | Offload CPU work to `spawn_blocking` | `tokio::task::spawn_blocking` |
| 4 | Switch to async lock | `tokio::sync::Mutex` |
| 5 | Return `Result` instead of panicking | Propagate errors |
| 6 | Use bounded concurrency for fan‑out | `Semaphore`, `FuturesUnordered` |
| 7 | Await futures concurrently | `FuturesUnordered` |
| 8 | Handle JoinError | `h.await.map_err` |
| 9 | Clone HTTP client once | Store in `Arc` |
|10 | Avoid dropping receive future | Loop or re‑create future |
|11 | Handle processing errors | Check `Result` from `process` |
|12 | Verify `Send`/`Sync` | Add bounds or restructure |

Implementing these changes will eliminate blocking on Tokio workers, prevent deadlocks, reduce memory pressure, and make the service more robust and scalable.

### Answer K

I have everything I need — the snippet is inline (no source files exist in `/work`), so I'll review it directly.

# Review of async Rust service code

## `handle` — `async fn handle(state: Arc<AppState>, req: Request) -> Response`

**D1. `std::sync::MutexGuard` held across an `.await`** — lines 2–5
- Location: `let mut db = state.db.lock().unwrap();` … `let profile = fetch_profile(&state.http, user.id).await;` … `db.save_visit(user.id); drop(db);`
- Reason: `fetch_profile(...).await` yields the task while `db` (a `std::sync::MutexGuard`) is still alive. `MutexGuard` is `!Send`, so the future returned by `handle` is `!Send` (it won't compile anywhere the future must be `Send`, e.g. `tokio::spawn`, or it forces a single-threaded scheduler). It also means the lock is held for a whole network round-trip, so any other task on any worker thread contending for `state.db` blocks its worker thread — on a multi-threaded runtime this can stall or deadlock workers.
- Consequence: compile-time `!Send` failure or runtime thread-starvation / latency amplification for unrelated requests.
- Fix: never hold the guard across the await. Acquire → `load_user` → drop guard → `fetch_profile().await` → re-acquire → `save_visit` → drop. If a guard must be held across awaits, use `tokio::sync::Mutex` (and prefer not to).

**D2. Blocking file I/O on the async executor** — line 7
- Location: `std::fs::read_to_string(&state.report_path).unwrap()`
- Reason: synchronous syscall in an async handler; the executor thread blocks for the whole read.
- Consequence: a slow/disk-loaded file stalls every task scheduled on that worker; under load, CPU starvation across the runtime.
- Fix: `tokio::fs::read_to_string(...)` or `tokio::task::spawn_blocking`. Also `.unwrap()` on failure panics the request — propagate the error instead.

**D3. ~2 s of CPU work in an async task** — line 8
- Location: `let digest = sha256_iterated(&report, 10_000_000); // ~2 s of CPU`
- Reason: 10M hash iterations block the worker thread for ~2 s, exactly like D2 but even worse and unavoidable.
- Consequence: one request can starve a whole worker for 2 s; with enough concurrent requests, all workers block and latency collapses.
- Fix: `tokio::task::spawn_blocking(move || sha256_iterated(&report, 10_000_000)).await`, precompute/cache the digest outside the request path, or drop the iterations from the hot path entirely.

**D4. `.unwrap()` on poisoned mutex / failed read / unhandled failure paths** — lines 2, 7
- Location: `.lock().unwrap()`, `.read_to_string(...).unwrap()`
- Reason: poisoned lock (a previous panic while holding `db`) or any I/O error panics the handler, taking the request down and possibly cascading into other requests.
- Consequence: cascading failures; the error is invisible to the caller.
- Fix: map/handle errors (e.g. `.unwrap_or_else(|_| panic!(...))` only where truly unrecoverable, otherwise return an error response); for the lock, recover the inner value or let `parking_lot`/`tokio::sync::Mutex` absorb it.

**D5. Visit is recorded only after the network call completes** — line 5
- Location: `db.save_visit(user.id)` after the await
- Reason: if `fetch_profile` panics or errors, the visit is never written; also the mutation happens inside the lock-held-across-await window.
- Consequence: missed analytics and ordering hazards; combined with D1, lock contention.
- Fix: restructure per D1; decide explicitly whether the visit must be saved even when the remote call fails (and record it before/regardless of the remote call if so).

**D6. No timeout on the remote call** — line 4
- Location: `fetch_profile(&state.http, user.id).await`
- Reason: a hung remote service leaves the request (and the `db` guard, per D1) hanging forever.
- Consequence: unbounded request latency and resource leak.
- Fix: wrap in `tokio::time::timeout(Duration::from_secs(n), ...)` and map the timeout to a 5xx/degraded response.

**D7. Per-request file read + full re-hash** — lines 7–8
- Reason: every request re-reads and re-iterates a ~2 s hash of the same report.
- Consequence: wasted CPU/IO; contention with D3.
- Fix: compute once and cache (e.g. in `AppState`), invalidate explicitly.

## `fan_out` — `async fn fan_out(ids: Vec<u64>, http: Client) -> Vec<Profile>`

**D8. Unbounded `tokio::spawn` for up to 50,000 ids** — lines 2–5
- Location: `for id in ids { handles.push(tokio::spawn(...)); }`
- Reason: each spawn allocates a task and enqueues it; 50k concurrent tasks + 50k sockets/requests is far beyond the remote service's and runtime's capacity, with no backpressure.
- Consequence: memory blow-up, scheduler pressure, and a thundering herd that can get the client/broker/remote service throttled or failing — the failures then all hit D9.
- Fix: bound concurrency, e.g. `futures::stream::iter(ids).map(|id| fetch_profile_owned(http.clone(), id)).buffer_unordered(N).collect().await` or a `tokio::sync::Semaphore`.

**D9. `h.await.unwrap()` discards all results on any single failure** — line 7
- Location: `res.push(h.await.unwrap());`
- Reason: `JoinError` is produced when the task panics or is cancelled; `unwrap()` then panics in the caller, and the `Vec<Profile>` (with 49,999 successes) is discarded — one bad id sinks the whole batch.
- Consequence: a single misbehaving/remote service failure fails the entire bulk operation; caller gets no partial results.
- Fix: collect with per-item errors (`JoinSet`, `try_join_all` with per-item error capture, or map `Result<Profile, E>`), or at minimum log-and-continue and return partial results plus an error list.

**D10. No per-task timeout** — line 4
- Location: `tokio::spawn(fetch_profile_owned(http.clone(), id))`
- Reason: a hung remote call keeps that task (and the whole `Vec` await) pending indefinitely.
- Consequence: request hangs forever; resources leak per D8.
- Fix: `tokio::time::timeout(...)` around each fetch, or move the timeout into `fetch_profile_owned`.

**D11. Unbounded input with no cap** — line 1
- Reason: `ids` can hold 50,000 entries with no limit or rejection; the function promises a `Vec<Profile>` of arbitrary size.
- Consequence: memory and latency spikes; combined with D8/D10, worst case hangs the whole process.
- Fix: enforce a hard cap and/or stream results (`FuturesUnordered`) with chunking.

## `poll_once` — `async fn poll_once(state: Arc<AppState>)`

**D12. Message is acknowledged before it is processed** — line 4 (and the comment on `recv_and_ack`)
- Location: `msg = state.queue.recv_and_ack() => process(msg).await`
- Reason: per the comment, `recv_and_ack` receives the message, acks it to the broker, *then* decodes the payload. If decoding fails, processing crashes/panics, or the process is killed after the ack, the message is gone — effectively at-most-once delivery with silent loss.
- Consequence: lost messages under failures; no redelivery possible.
- Fix: decode and process first; ack only after successful processing (at-least-once). If the broker needs ack-on-receive, add a nack/requeue path on failure.

**D13. `select!` cancels the half-completed `recv_and_ack` on the 2 s timeout** — lines 2–4
- Location: `tokio::select! { _ = tokio::time::sleep(Duration::from_secs(2)) => {} msg = state.queue.recv_and_ack() => process(msg).await, }`
- Reason: the timeout branch fires while `recv_and_ack()` is in flight; `select!` drops the loser's future mid-execution. Since the ack happens inside `recv_and_ack`, the ack may already have been sent while the payload is never decoded or processed (or the ack may be interrupted mid-flight). This is a non-cancellation-safe future.
- Consequence: same as D12 — message acked but never processed, i.e. silent message loss on every slow queue.
- Fix: make the ack happen in a cancellation-safe point, e.g.
  ```rust
  let msg = match tokio::time::timeout(Duration::from_secs(2), state.queue.recv()).await {
      Ok(msg) => msg,
      Err(_) => return,          // nothing consumed, nothing to ack
  };
  process(msg.clone()).await;
  state.queue.ack(msg).await;    // ack after success
  ```
  (i.e. no ack inside the receive future, and the receive itself cannot consume/ack on cancellation).

**D14. Timeout branch returns with no work and no error path** — line 3
- Reason: after the 2 s sleep, the branch logs nothing; if callers loop on `poll_once` this is a fine poll cadence, but the sleep branch silently discards the option to distinguish "no message" from "cancelled".
- Consequence: minor — mostly a diagnosability issue.
- Fix: log/record the timeout, or reuse the shared `timeout` pattern above so the caller can observe the empty state.

## Cross-cutting

- **D15. No structured error handling anywhere**: `.unwrap()` throughout (locks, fs, join handles), no `Result` from `handle`/`fan_out`/`poll_once`. Fix: propagate `Result`/`Arc<Vec<(u64, Error)>>` and map to HTTP responses; log poison/join errors.
- **D16. No backpressure for the HTTP client**: `fetch_profile`/`fetch_profile_owned` have no timeout, connection cap, or circuit-breaker; on a multi-threaded runtime this lets a single slow remote service degrade everything. Fix: timeouts, a bounded connection pool (or `buffer_unordered` limits, D8), and retry/backoff with a budget.
- **D17. Heavy state duplicated per request**: `report` re-read + 10M-iteration hash per request (D7) and `http.clone()` per spawned task (cheap, `Arc` — not a defect, but worth noting). Fix as in D3/D7.

### Summary of the four most damaging defects

| # | Defect | Severity |
|---|--------|----------|
| 1 | D1 — `MutexGuard` across `.await` in `handle` | High: `!Send` future / thread starvation |
| 2 | D12/D13 — message acked before processing + `select!` cancellation | High: silent message loss |
| 3 | D8/D9 — 50k unbounded spawns + `unwrap()` on join | High: memory blow-up + total failure on one bad task |
| 4 | D3/D2 — ~2 s CPU + blocking file read on the executor | High: runtime starvation |

The code will not run safely on a multi-threaded runtime as-is; the priority order should be D1, D12/D13, D8/D9, D3/D2, then everything else.

### Answer L

**handle – blocking Mutex held across await**

*Location* `let mut db = state.db.lock().unwrap();` … `fetch_profile(&state.http, user.id).await;` … `db.save_visit(user.id);` `drop(db);`

*Reason* `state.db` is `std::sync::Mutex<Db>`. A blocking mutex is taken on a Tokio worker thread and is kept across an `.await`. The lock is held while `fetch_profile` does async I/O and while the CPU-bound digest is computed.

*Consequence* The worker thread is blocked for the whole I/O wait, starving the executor, serialising all DB access and risking deadlock/starvation. `lock().unwrap()` can panic on poisoning.

*Fix* Use `tokio::sync::Mutex` for async access, scope the lock, release before await:

```rust
let user = {
    let db = state.db.lock().await;
    db.load_user(req.user_id)
};
let profile = fetch_profile(&state.http, user.id).await;
{
    let mut db = state.db.lock().await;
    db.save_visit(user.id);
}
```

Handle lock errors instead of `unwrap`.

**Blocking I/O / CPU work on the async runtime**

*Location* `let report = std::fs::read_to_string(&state.report_path).unwrap();`  
`let digest = sha256_iterated(&report, 10_000_000); // ~2 s of CPU`

*Reason* `std::fs::read_to_string` is blocking and the SHA iteration is ~2 s of pure CPU. Both run on a Tokio worker.

*Consequence* The worker is blocked for seconds, preventing other async tasks from making progress.

*Fix* Use async I/O or `spawn_blocking`:

```rust
let report = tokio::task::spawn_blocking(|| {
    std::fs::read_to_string(&state.report_path)
}).await.unwrap_or_default();
let digest = tokio::task::spawn_blocking(move || sha256_iterated(&report, 10_000_000)).await.unwrap();
```

Do not use `unwrap` on I/O; propagate errors.

**fan_out – unbounded spawning**

*Location* `for id in ids { handles.push(tokio::spawn(fetch_profile_owned(http.clone(), id))); }`

*Reason* `ids` can be 50 000. One `tokio::spawn` per id creates 50k tasks at once, with a clone of `http` per task.

*Consequence* Scheduler overload, huge memory / task overhead, possible OOM, and `h.await.unwrap()` will panic if any task panics.

*Fix* Bound concurrency:

```rust
let sem = Semaphore::new(100);
let mut tasks = Vec::new();
for id in ids {
    let permit = sem.acquire().await.unwrap();
    let http = http.clone();
    tasks.push(tokio::spawn(async move {
        let _p = permit;
        fetch_profile_owned(http, id).await
    }));
}
let res = futures::future::join_all(tasks).await;
```

Or `stream::iter(ids).map(...).buffer_unordered(N)`.

**poll_once – ack before processing and select cancellation**

*Location* `state.queue.recv_and_ack()` inside `tokio::select! { _ = sleep... msg = recv_and_ack => process(msg).await }`

*Reason* The queue API acks the broker before the payload is decoded/processed. `select!` cancels the losing branch; if the sleep wins, the `recv_and_ack` future is dropped/cancelled.

*Consequence* If `process` fails after the ack, the message is lost – at-most-once semantics. Cancelling the recv future can leave a message un-acked or cause spurious wake-ups. The sleep arm does nothing, so a timeout just returns without processing.

*Fix* Receive without ack, process, then ack:

```rust
let msg = state.queue.recv().await;
if process(msg).await.is_ok() {
    state.queue.ack(msg);
}
```

Use a proper timeout instead of `select!` with a sleep:

```rust
if let Ok(msg) = tokio::time::timeout(Duration::from_secs(2), state.queue.recv()).await {
    process(msg).await;
}
```

Also make `poll_once` loop or be called repeatedly.

These changes remove blocking mutexes from the async runtime, keep locks only around DB access, move CPU/blocking work to `spawn_blocking`, bound task creation, and ensure at-least-once delivery with ack after successful processing.
