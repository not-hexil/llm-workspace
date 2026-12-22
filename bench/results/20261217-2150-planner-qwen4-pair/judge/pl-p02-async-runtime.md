# Task pl-p02-async-runtime

## Prompt

Plan a minimal multi-threaded async runtime in Rust without tokio or async-std (std only), able to run a
TCP echo server on Linux. Give the components, the order to build them, the key invariants, and the risks
that usually cause hangs or UB.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Reactor on epoll (or io_uring) with registration keyed by token and wakers stored per readiness interest
2. Executor with a task queue; Waker implementation (RawWakerVTable or Wake trait) with correct ref-counting
3. Handles spurious wakeups / lost wakeups (re-poll after registration, edge vs level trigger choice explained)
4. Work distribution across threads (global queue or work stealing) and Send/Sync bounds on spawned futures
5. Shutdown and task cancellation (drop of JoinHandle, closing sockets, waking blocked reactor)
6. Build order starts with a single-threaded block_on and grows; includes tests for wakeup correctness

## Answers

### Answer A

# Minimal Multi-threaded Async TCP Echo Server in Rust (std only)

This is a significant undertaking. You are essentially building a simplified, single-purpose scheduler on top of Linux `epoll` and OS threads. Below is the architectural plan, build order, invariants, and risks.

---

## 1. Core Components

To avoid `tokio`/`async-std`, you must implement three distinct layers:

### A. The Reactor (I/O Driver)
*   **Role:** The single source of truth for I/O readiness.
*   **Mechanism:** Linux `epoll` (via raw syscalls or `nix`/`libc` crate).
*   **Function:** Registers sockets, waits for events via `epoll_wait`, and wakes up specific tasks waiting on those FDs.

### B. The Executor (Scheduler)
*   **Role:** Manages the lifecycle of Futures/Tasks across multiple threads.
*   **Mechanism:** A work-stealing deque (or simplified MPMC queue) per thread + a global injection queue.
*   **Function:** Polls futures, yields control when a Future returns `Pending`, and reschedules them when the Reactor signals readiness.

### C. The Waker Integration
*   **Role:** The bridge between the OS/Reactor and the Executor.
*   **Mechanism:** A custom `Waker` implementation that wraps an `epoll` event flag or a condition variable/futex.
*   **Function:** When a Future calls `cx.waker().wake_by_ref()`, this must eventually cause the Executor to re-poll that specific task.

---

## 2. Order to Build

Build in this strict order to isolate failures:

1.  **Raw Epoll Wrapper:** Create a safe-ish abstraction over `epoll_create1`, `epoll_ctl`, and `epoll_wait`. Verify it can detect a readable socket in a single-threaded test.
2.  **Custom Waker:** Implement `std::task::Waker` using a raw pointer to a shared state struct containing an atomic bool and a reference to the epoll fd (or futex word). Test that calling `wake()` sets the bit and notifies.
3.  **Single-Threaded Executor:** Implement a basic loop that holds a `Vec<BoxFuture>`. Poll them round-robin. Handle `Pending` by registering the waker with the reactor. **Do not add threads yet.** Get a blocking-free echo handler working here.
4.  **Reactor-E Executor Bridge:** Connect step 1 and step 3. When `epoll_wait` returns events, look up the corresponding wakers and call `wake()`. Ensure the executor loop integrates `epoll_wait` (with timeout) as its idle/sleep mechanism.
5.  **Multi-Threading:** Add worker threads. Introduce a thread-safe task queue (`Arc<Mutex<VecDeque>>` initially, optimize later). Implement work stealing if tasks aren't balanced.
6.  **TCP Accept Loop:** Spawn a dedicated acceptor task that registers the listening socket with the reactor and spawns new handler tasks on incoming connections.

---

## 3. Key Invariants

| Invariant | Why It Matters |
| :--- | :--- |
| **Waker idempotency** | Calling `wake()` multiple times before the next poll must be safe. The executor must coalesce redundant wakeups. Violating this causes busy-loops or missed polls. |
| **No blocking in async context** | Any call to a blocking syscall (`read`, `write`, `sleep`, `mutex.lock` that contends) inside a future will stall the *entire* worker thread and all tasks pinned to it. |
| **Epoll FD ownership** | The reactor thread (or designated polling thread) must own the epoll FD. Worker threads must never call `epoll_wait` directly; they submit wakeups through the shared waker/reactor interface. |
| **Task state consistency** | A task transitioning from `Running` → `Pending` → `Scheduled` must have its waker registered *before* returning `Pending`. Race condition here = lost wakeup = hang. |
| **Drop safety** | If a task is dropped while pending, its registered waker must be cleaned up from the reactor to prevent dangling pointers or spurious wakes on freed memory. |

---

## 4. Risks Causing Hangs or UB

### 🔴 High Risk: UB / Memory Safety
*   **Raw pointer wakers:** Custom `Waker` impls require `unsafe`. If the pointed-to state is freed before the waker is called (e.g., task cancelled but reactor still holds stale pointer), you get **use-after-free**. Use `Arc<InnerState>` inside the waker or carefully manage lifetimes with epoch-based reclamation.
*   **Data races on task queues:** If your multi-threaded queue isn't truly lock-free or properly synchronized, you can corrupt internal state. Start with `Mutex` + `Condvar` correctness before optimizing.
*   **Epoll FD reuse after close:** If a connection closes and the FD number is reused by the OS, but the old epoll registration wasn't removed, you'll wake the wrong task or get `EBADF`. Always `EPOLL_CTL_DEL` on drop.

### 🟡 Medium Risk: Hangs / Liveness
*   **Lost wakeups:** The most common async runtime bug. Task checks condition → false, registers waker, *another thread* sets condition + wakes, task sleeps forever. Fix: check condition *after* registering waker, or use edge-triggered epoll correctly with drain loops.
*   **Busy-polling instead of sleeping:** If `epoll_wait` timeout is 0 or waker notification doesn't actually interrupt the wait, the reactor burns CPU. Ensure the waker write happens *before* `epoll_wait` and uses a mechanism (eventfd/futex) that breaks the wait.
*   **Work stealing starvation:** With naive global queues, one hot producer can saturate a queue while other threads idle. Work-stealing mitigates this but adds complexity. For a minimal runtime, a shared `Mutex<VecDeque>` is acceptable if throughput isn't critical.
*   **Blocking inside `async fn`:** Accidentally calling `std::net::TcpStream::read` (blocking) instead of your async wrapper stalls the worker thread permanently. There is no runtime protection against this in std-only mode.

### ⚠️ Subtle Trap: Edge-Triggered Epoll
If you use `EPOLLET` (edge-triggered), you **must** read/write until `EAGAIN`. Failing to drain causes missed events and hangs. For a first implementation, use **level-triggered** (`EPOLL` without `_ET`) — it's simpler and more forgiving, though slightly less performant.

---

## Minimal viable file structure

```
src/
├── main.rs          // TCP accept loop, spawn handlers
├── reactor.rs       // epoll封装, event dispatch
├── executor.rs      // thread pool, task queue, poll loop
├── waker.rs         // custom Waker impl + raw pointer safety
├── task.rs          // Future wrapper, state machine
└── net.rs           // async TcpListener/TcpStream wrappers
```

> **Recommendation:** Before writing any code, prototype the waker + epoll interaction in a ~100-line single-threaded C program or Rust test. Proving the wakeup protocol works in isolation saves weeks of debugging multi-threaded hangs later.

### Answer B

# Minimal Multi-Threaded Async Runtime in Rust (std only)

## 0. The one honest caveat up front

"std only" on Linux means you have **no `libc` crate**, so `epoll` must be reached via **raw syscalls** (inline `core::arch::asm!`) or you accept the tiny `libc` crate as the single dependency. The plan below assumes raw syscalls; swapping in `libc` changes nothing structurally.

---

## 1. Components

| # | Component | Responsibility |
|---|-----------|----------------|
| 1 | **Epoll wrapper** | `epoll_create1`, `epoll_ctl(ADD/MOD/DEL)`, `epoll_wait` via inline asm syscalls. Owns readiness events for fds. |
| 2 | **Reactor** | One loop (or per-worker shard) that blocks in `epoll_wait`, dispatches ready fds to registered callbacks. |
| 3 | **Task / executor** | A `Task` = boxed future + state. Workers pull tasks from a shared ready queue and `poll()` them to completion or until they park. |
| 4 | **Waker** | Custom `RawWaker` vtable backed by an `Arc<TaskInner>`; `wake()` pushes the task onto the ready queue and signals a worker condvar. |
| 5 | **Worker pool** | N OS threads. Each: pop task → poll → if `Pending`, the future has registered its waker; park on condvar when queue empty; unpark on `wake()`. |
| 6 | **Async net glue** | `AcceptStream`, `ReadHalf`, `WriteHalf`: non-blocking `TcpStream` + epoll registration + `WouldBlock` → re-register + return `Pending`. |
| 7 | **Echo server** | `TcpListener` bound, accept loop spawns one task per connection; per-connection read→write echo loop. |
| 8 | *(Optional)* **Timer** | Not needed for echo; add later via `timerfd` + epoll or a hash wheel. |

---

## 2. Build order (each step testable in isolation)

1. **Raw epoll layer** — create instance, add/del fd, wait. Test: register a pipe, write to it, assert `epoll_wait` returns.
2. **Single-threaded `block_on`** — ready queue (single-consumer), waker that sets a flag + pushes, poll a future until `Ready`. Test: a future that yields twice.
3. **Spawn + worker threads** — `Arc<Mutex<Deque>>` ready queue, `Condvar` for parking. Test: 4 workers, 1000 tiny tasks, assert completion.
4. **Park/unpark correctness** — add a **10–50 ms `epoll_wait` timeout** as a safety net against lost wakeups while developing; remove or keep as a watchdog later.
5. **Net glue** — non-blocking accept/read/write with `EPOLLIN`/`EPOLLOUT` registration. Test against a hand-written blocking client.
6. **Echo server** — wire it together; test with `nc`/a Rust test client.
7. **Backpressure** — `WriteHalf` buffers, registers `EPOLLOUT` only when the socket is full; flush before re-arming reads.
8. **Shutdown** — close listener, drop tasks, drain queue, join threads, close epoll fd.

Rule: **never go multi-threaded before step 2 is provably correct.** Most hangs are single-thread bugs made invisible by threads.

---

## 3. Key invariants

1. **No blocking anywhere inside a task.** Only workers may block, and only in `epoll_wait`/`condvar_wait`. A blocking `read()` on a stream without `O_NONBLOCK` stalls the whole worker.
2. **Level-triggered epoll (default).** Simpler contract: re-arm on every readiness event; partial reads/writes are safe. Edge-triggered requires draining to `EAGAIN` on every event or you lose events → hang. Use LT until everything works.
3. **The waker keeps the task alive.** `RawWaker` holds `Arc<TaskInner>`; the task entry in the ready queue holds another `Arc`. A task may be woken after it "finished" from the queue's perspective — refcounts must make that safe.
4. **Wake-before-park ordering.** The parking worker must: lock queue → check "am I still needed?" → *then* wait. The waker must: push to queue → signal condvar. If the flag/queue push happens before the check under the same mutex, lost wakeups are impossible.
5. **Never hold the queue mutex while running user code** (polling a future, calling `wake()` on other tasks). Deadlock and latency killer.
6. **fd lifetime ≥ epoll registration.** `epoll_ctl(DEL)` before `close(fd)`, and the epoll fd outlives all registrations. Registration and deregistration are serialized through the epoll wrapper's own mutex.
7. **`WouldBlock` is a control-flow signal**, never an error: unregister interest → store `Pending` → return. Converting it to a spin or an error is a hang or a busy loop.
8. **Pinned futures don't move.** Self-referential async state machines must be heap-allocated once (`Box::pin`) and never relocated after first poll.

---

## 4. Risks: hangs

| Risk | Symptom | Mitigation |
|------|---------|------------|
| Lost wakeup (event arrives between check and park) | Task sleeps forever | Invariant 4; condvar predicate re-check under lock |
| Forgot to re-register `EPOLLIN` after a partial read | Connection silently stalls | LT + re-arm on every event; integration test with slow client |
| Worker parked with no timeout and no unpark path | Whole runtime freezes | `epoll_wait` timeout watchdog during development; assert queue-nonempty-before-park |
| Blocking syscall on a worker (DNS, blocking write, `println!` to a blocked stdout) | One worker dies, tasks on it hang | Audit: no std blocking I/O in tasks; writes go through `WriteHalf` |
| Panic in a task leaves fd registered / task half-dropped | fd leak, ghost readiness | `Drop` impl on task wrapper: `epoll_ctl(DEL)`; catch panics at poll boundary |
| Accept race: connection arrives between `accept()` and epoll register | Missed connection | LT handles it automatically — another reason to use LT |
| Write never completes because `EPOLLOUT` never armed | Echo hangs on large payloads | Arm `EPOLLOUT` only when buffer is non-empty; flush fully before re-arming read interest |

## 5. Risks: UB

| Risk | Why it's UB | Mitigation |
|------|-------------|------------|
| Hand-rolled `RawWaker` vtable: wrong fn pointers, wrong `drop`/`clone`, double-free | Arbitrary memory corruption | Keep the vtable thin: `clone` = `Arc::clone`, `drop` = `Arc` drop; unit-test wake/drop cycles |
| Inline asm syscall: wrong clobbers, wrong register constraints, `epoll_event` layout mismatch | Crash or kernel misreads memory | Copy the `epoll_event` struct layout exactly (`events: u32, data: u64`); verify clobber list (`"rax","rbx","rcx","rdx","rsi","rdi",...`); test against known-good behavior |
| Reusing/closing epoll fd while workers still wait | Use-after-free in kernel memory | Shutdown protocol: stop workers → join → *then* close fd |
| `&mut Context` or task state touched from two threads | Data race | `Context` never escapes `poll()`; task state guarded by executor ownership |
| Moving a pinned/self-referential future | Dangling self-references | `Box::pin` once at spawn; never move after first poll |
| Shared read/write buffers without synchronization | Torn reads | Each half owns its buffer; transfer via `Arc<Mutex<…>>` or message passing |
| `unsafe` in the syscall wrapper leaking into safe API | — | Contain all `unsafe` in the epoll module; everything above it is safe Rust |

---

## 6. Verification checklist

- [ ] Single-thread `block_on` runs a multi-yield future (step 2).
- [ ] 1k tasks on 4 workers complete; queue drains to empty (step 3).
- [ ] `nc localhost 8080` echoes; kill client mid-read, server doesn't leak fd (`lsof`).
- [ ] Slow-drip client (1 byte/sec) echoes correctly → proves LT re-arming.
- [ ] Large payload (1 MB) echoes → proves `EPOLLOUT` backpressure.
- [ ] Runtime shuts down cleanly, threads join, no panic on drop.
- [ ] Run under `-Z sanitizer=thread` (nightly) once, to shake out races.

This is realistically ~600–1000 lines of Rust for steps 1–7. The two places that actually deserve `unsafe` review are the syscall wrapper and the waker vtable; everything else is `Arc`, `Mutex`, and `Condvar`.

Want me to scaffold this as a cargo project with the step-1 epoll wrapper and step-2 `block_on` written out?

### Answer C

# Minimal Multi-Threaded Async Runtime in Rust (std only)

## 1. Scope

A runtime capable of:
- An epoll-based reactor over a set of TCP listeners/connections (Linux only).
- A work-stealing or shared-queue thread pool for blocking tasks.
- `Future` polling, a waker mechanism, timers, and a TCP echo server as the acceptance test.

No `tokio`, no `async-std`, no external crates — `std` only.

---

## 2. Components

| # | Component | Responsibility |
|---|-----------|----------------|
| 1 | **Executor** | Owns N worker threads; pulls tasks from a multi-producer queue; polls `Context`-driven futures. |
| 2 | **Task / Waker** | Heap-allocated `Context` + vtable-like state; `Waker` clones an `Arc` and signals "ready" by pushing onto a run queue. |
| 3 | **Reactor (epoll)** | One epoll fd per worker (or shared with `EPOLLEXCLUSIVE`); registers `Interest(TCP read/write)`; maps fd → `Arc<Task>`; wakes the task on readiness. |
| 4 | **Timer wheel / min-heap** | `epoll_wait` timeout + sorted list of expiry times; wakes expired tasks. |
| 5 | **MPSC run queue** | Lock-free or mutex-guarded queue of ready tasks shared across workers. |
| 6 | **TCP acceptor + stream** | `TcpListener::set_nonblocking(true)`; on `EPOLLIN`, accept loop until `EAGAIN`; spawn a task per connection; `read`/`write` loop with partial-I/O handling. |
| 7 | **Blocking pool** (optional) | Dedicated thread(s) for genuinely blocking ops (`std::fs`, DNS) so they don't stall workers. |

---

## 3. Build Order (each step compiles & has a test before moving on)

1. **Task + Waker + single-threaded executor** — `BlockOn` future that polls a future to completion using a local queue. Test: run a trivial future that yields.
2. **Epoll reactor** — register a listener fd, get readiness events, store `RawWaker` keyed by fd. Test: accept one connection in a manual `epoll_wait` loop.
3. **Waker plumbing** — `TcpStream::read_wait()`/`write_wait()` futures that register interest and yield `Pending`, waking via epoll. Test: echo one byte over a real socket, single-threaded.
4. **Timer** — deadline heap + `epoll_wait` timeout. Test: `sleep(50ms).await` advances correctly.
5. **Multi-threaded executor** — shared `Mutex<VecDeque<Arc<Task>>>` run queue (start with a mutex — correctness first), N worker threads, work stealing later. Test: run 1000 tasks across threads, all complete.
6. **TCP echo server** — accept loop spawning per-connection tasks:
   ```rust
   loop {
       let (mut stream, _) = listener.accept()?;
       spawn(async move {
           let mut buf = [0u8; 4096];
           loop {
               match read_until_pending_or_eof(&mut stream, &mut buf).await { ... write back ... }
           }
       });
   }
   ```
7. **Hardening** — overflow-safe waker, bounded queue/backpressure, graceful shutdown, `EPOLLEXCLUSIVE` if scaling to many threads.

---

## 4. Key Invariants

1. **A woken task must be in exactly one run queue.** Duplicate enqueue → double-poll → data races in user futures. Use an "executed flag" (atomic bool) on the task header; only transition idle→queued once.
2. **`epoll_wait` must never sleep with pending expired timers.** Timeout = `min(next_deadline, INFINITE)`. Forgetting this causes multi-second hangs on every timer wake.
3. **Nonblocking fds + `EAGAIN` is the only path forward.** Any `WouldBlock` mishandled as an error (or vice versa) hangs or spins the loop. All I/O in tasks must go through readiness futures, never direct blocking reads.
4. **Task state transitions are linear:** `Pending → Queued → Running → Pending/Complete`. A `Complete` task must be removed from the epoll fd set *before* dropping its waker, else a late epoll event wakes freed memory.
5. **The reactor is the single owner of fd registration.** Unregister (`EPOLL_CTL_DEL`) exactly once, on task completion or drop — not on every `Pending`.
6. **No blocking calls on worker threads** (`std::io::stdin`, `Mutex` held across `.await`, DNS, `std::fs`). Violation stalls all futures sharing that worker.
7. **Backpressure bound:** unbounded accept loop + unbounded spawn queue = OOM under load. Cap in-flight tasks or pause the listener.

---

## 5. Risks: What Usually Causes Hangs and UB

### Hangs
- **Lost wakeup:** waker fires while the task is between poll and sleep, but the queue push races with dequeue. Fix with the executed-flag + "wake under the same lock as state change" pattern (same discipline as `std`'s condvar).
- **Epoll edge vs. level confusion:** with `EPOLLET`, failing to drain to `EAGAIN` silently stops events → connection appears dead. Start with level-triggered (`EPOLLONESHOT` or plain LT) until ET is proven.
- **Timer wheel overflow:** a coarse wheel (e.g., 1s buckets) with a task needing 1ms → sleeps a full second. Recompute deadline granularity each `epoll_wait`.
- **`epoll_wait` returning 0 events with no timeout** (spurious/interrupt) treated as "no work" → task stuck. Always recompute and re-poll rather than assuming.
- **Worker starvation:** one worker grabs all tasks, or a blocking op (mutex across await) pins a worker. Monitor via task-steal metrics during testing.
- **Graceful shutdown deadlock:** joining threads while a task waits on a channel nobody drains. Shutdown order: stop accepting → drain queue → drop tasks → join.

### UB / Memory Safety
- **Use-after-free on waker:** `Waker::from_raw` with a raw pointer to a stack/pooled task that's been dropped. Use `Arc<Task>` everywhere; never raw pointers to task data across `poll`.
- **Data race on `Context`:** polling the same future from two threads concurrently (duplicate queue entry). Invariant #1 prevents this — but also, `poll` must not be called while a previous `poll` is still unwinding.
- **Uninitialized `epoll_event.events`/`data`** read from the kernel buffer: always set `events = 0` and use a tagged union with a discriminant in `data.u64`, never read fields the kernel didn't fill.
- **fd reuse race:** after `EPOLL_CTL_DEL`, the fd number is reused by a new accept before epoll processes the old event. Keep an epoch/generation counter in `data.u64` and ignore stale events.
- **`unsafe` around `epoll_ctl`/`epoll_wait`:** leaking the epoll fd, or writing to `epoll_event` buffers with wrong sizes. Wrap in a small `Drop`-owning `Epoll` struct.
- **Panic in a task:** unwinding across an `extern "C"`-style executor boundary or leaving a half-removed epoll registration. Catch panics per-task (`catch_unwind` in the poll loop) and mark the task complete.
- **`Rust's Future` self-referential structures** (e.g., `async` blocks capturing `&mut` of local buffers across yields) are fine for the compiler, but *your* heap layout must pin them: allocate the task box once and never move it after first poll.

---

## 6. Testing Strategy (catches the bugs early)

- **Stress echo:** 10k concurrent connections, random delays, verify byte-for-byte echo via `nc`/script.
- **TSan + Miri:** `cargo +nightly miri` on the executor/waker unit tests (epoll syscalls aren't supported by Miri, so test the task machinery separately with a mock reactor).
- **Chaos test:** kill the client mid-write, half-close, send `RST` — ensure no leak of epoll fds or tasks (check `/proc/self/fd` count stays flat).
- **Timer accuracy test:** assert `sleep(10ms)` fires within 10–15ms under load, catching the lost-wakeup class.

---

## 7. Estimated Size

- Reactor + epoll wrapper: ~200 lines
- Task/waker/executor: ~300 lines
- Timer: ~100 lines
- Echo server + tests: ~150 lines

Total well under 1,000 lines — the difficulty is entirely in the invariants and races above, not the volume of code.

If you'd like, I can scaffold this project in `/work` and implement step 1–3 (executor + reactor + waker) as a starting point.

### Answer D

# Minimal Multi-Threaded Async Runtime (std only)

## Scope
A runtime that runs a TCP echo server on Linux: accept connections, read from each, write back, all concurrently across a thread pool, using the future/executor/poller model — no tokio, no async-std.

## 1. Components

**a) Reactor (I/O event driver)**
- Linux `epoll` via `libc` (or `syscall` wrappers) — one `Epoll` fd watching registered sockets.
- Waker plumbing: each registered socket has an `AtomicBool` + `thread::park`/`unpark` (or a condvar) so `Future::wake` can unblock the waiting thread.
- API: `register(fd, token, interest)`, `reregister`, `deregister`, `poll(timeout) -> Vec<Event>`, `wake(token)`.

**b) Timer wheel / time source**
- `Instant`-based deadline queue (binary heap or timing wheel) with a condition variable; `sleep` futures wake when the deadline passes. Needed only if you want timeouts (recommended for the echo server to avoid stuck connections).

**c) Task / TaskSlot**
- A `Task` wraps `BoxFuture` in a state cell: `enum State { Pending, Running, Complete, TimedOut }` with an `AtomicUsize` lock-free state machine.
- `Waker` impl that sets the flag and unparks (or pushes to run queue if used by the reactor thread).
- Task arena: `Vec<Option<Arc<Task>>>` indexed by task id for O(1) wake/cancel.

**d) Executor (work-stealing thread pool)**
- N worker threads, each with a local multi-producers single-consumer deque; shared global queue for spawns from non-worker threads; stealing at 2× local depth.
- `block_on`: parks the current thread, wakes it when the task completes (used to drive `main`).

**e) I/O adapter (AsyncRead/AsyncWrite over epoll)**
- `TcpStream` split into reader/writer halves; `try_read`/`try_write` non-blocking; on `WouldBlock`, register with reactor and return `Pending`; reactor wake resumes the future.

**f) Echo server glue**
- `TcpListener` accept loop as a spawned task; per-connection task doing read-echo-write until EOF.

## 2. Build order (each step testable in isolation)

1. **Reactor + raw epoll** — spawn a thread, register a listener socket, verify `poll()` returns an event. No futures yet.
2. **Task + Waker with `AtomicBool`/park** — verify a manual wake unparks a blocked thread.
3. **Executor with one thread** — run `block_on(fut)` where fut polls a counter until done.
4. **Thread pool + work stealing** — spawn 1000 tasks, assert all complete.
5. **TcpStream adapter** — single-threaded echo of one connection.
6. **Echo server** (accept loop + per-connection tasks).
7. **Timers/timeouts**, then graceful shutdown (task cancellation via drop + reactor deregister).

## 3. Key invariants

- **Waker idempotency**: waking an already-woken or completed task must be a no-op; `wake()` must be safe to call from any thread, including while the task runs.
- **State transitions are atomic and monotonic**: `Pending → Running → Complete`, never back; use CAS, never `load/store` pairs. A wake racing with completion must lose safely.
- **Task slot never freed while a waker exists**: keep tasks alive (Arc or arena) until all wakers dropped, or use a generation counter so stale wakers can't corrupt a recycled slot.
- **Registration consistency**: a socket must be deregistered (or its event drained) before the fd is closed; otherwise the fd number gets reused and epoll delivers events to the wrong task.
- **One executor task per connection task, no blocking calls**: worker threads must never block on I/O or locks held by blocked threads — that starves the pool.
- **`block_on` only from a thread not owned by the pool** (or reentrant-guarded), and only drives one future at a time.

## 4. Risks that cause hangs or UB

| Risk | Symptom | Mitigation |
|---|---|---|
| **Missed wake / lost event** (event consumed before future re-registers) | Server hangs forever on a connection | Edge-triggered epoll requires drain-until-EWOULDBLOCK; level-triggered is simpler for a first pass. Re-check state after wake. |
| **fd reuse race** (close fd, epoll keeps old number, new socket gets events) | Wrong task woken, data corruption | Deregister *before* close; keep `Registration` token with generation. |
| **Waker on dropped/recycled task slot** | UB or silent corruption in the state machine | Arc'd task cells or generation-checked arena. |
| **Busy-spin in the reactor** (poll returns 0, loop immediately re-polls) | 100% CPU, apparent hang under load | Block in epoll with a timeout when no wake is pending. |
| **Self-wake deadlock**: future wakes itself during poll, executor parks waiting for a wake that already fired | Hang in `block_on` | Pending→wake happens-before check: set woken flag *before* returning Pending. |
| **Blocking syscalls in async code** (std `read`/`write` on blocking sockets) | Whole worker thread stalls, pool throughput collapses | O_NONBLOCK everywhere; only the reactor blocks. |
| **Data race via `UnsafeCell` misuse** — waker/future accessed from two threads without synchronization | UB (torn state, double-drop) | Keep `Context` behind atomics; never share `&mut Context` across threads. |
| **Unbounded task spawn per connection** | OOM / scheduler thrash under SYN flood | Cap concurrent tasks, or accept backpressure via listen backlog. |
| **Graceful shutdown ordering** — dropping listener while accept task still holds fd | Panic or leaked threads | Join tasks in defined order; use cancellation flag checked in accept loop. |
| **Timer/thread-per-connection assumptions** — park/unpark missed spurious wakes | Intermittent hangs | Loop `park_timeout` and re-check predicate; never `park` on a latched flag alone. |

## Minimal validation gate
Before calling it done: run the echo server, hammer it with 1k concurrent clients sending 64KB payloads, kill half the clients mid-transfer, and confirm (a) no hangs after 60s idle, (b) CPU drops near zero when idle, (c) clean shutdown with exit code 0. That exercises every risk row above.

Want me to scaffold this as an actual crate skeleton (Cargo.toml + module stubs) in `/work`?
