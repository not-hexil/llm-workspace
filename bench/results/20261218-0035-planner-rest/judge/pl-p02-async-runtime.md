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

(no answer: 400: {"code":400,"message":"request (75272 tokens) exceeds the available context size (65536 tokens), try increasing it","type":"exceed_context_size_error","n_prompt_tokens":75272,"n_ctx":65536})

### Answer B

Designing a minimal async runtime from scratch is a deep dive into how Rust's `Future` trait interacts with the OS. Since you specified **Linux** and **std-only**, we will use `libc` (which is a dependency of `std` and accessible via `std::os::unix::io`) to interact with `epoll`.

Here is the blueprint for your runtime.

---

### 1. Component Architecture

#### A. The Reactor (The Event Loop)
The Reactor is the bridge between the OS and your tasks. 
- **`EpollPoller`**: A wrapper around the `epoll` file descriptor. It handles `epoll_create1`, `epoll_ctl` (to register/modify interest), and `epoll_wait` (to retrieve events).
- **`Registry`**: A way to associate a File Descriptor (FD) with a `Waker`. When `epoll_wait` returns an event for FD `X`, the Reactor must look up the `Waker` for FD `X` and call `wake()`.

#### B. The Executor (The Workhorse)
The Executor drives the futures to completion.
- **`Task`**: A heap-allocated structure containing the `Future`, a `Waker`, and a state (e.g., `Scheduled`, `Running`, `Completed`). It must be wrapped in an `Arc` to allow the Reactor and Executor to share ownership.
- **`Executor`**: A thread pool. It maintains a queue of "ready" tasks. A worker thread pulls a task from the queue, polls the future, and if it returns `Poll::Pending`, the task goes back to sleep until the Reactor wakes it.

#### C. The Waker (The Signal)
- **`TaskWaker`**: An implementation of `std::task::RawWaker`. When `wake()` is called, it pushes the `Arc<Task>` back into the Executor's task queue.

#### D. Async Networking (The Interface)
- **`AsyncTcpListener` / `AsyncTcpStream`**: These wrap standard `TcpListener`/`TcpStream`. 
- **Crucial Step**: They must set the socket to **non-blocking mode** (`O_NONBLOCK`).
- When an operation (like `read`) returns `WouldBlock`, the socket registers itself with the `Reactor` and returns `Poll::Pending`.

---

### 2. Order of Implementation

1.  **Low-Level Epoll Wrapper**: Implement a safe wrapper around `libc::epoll_ctl` and `libc::epoll_wait`.
2.  **The Task & Waker**: Implement the `Arc`-based `Task` and the `RawWaker` vtable. This is the hardest part because you are manually managing the lifecycle of the `Waker`.
3.  **The Executor**: Implement a thread pool with a `crossbeam`-style (or `std::sync::mpsc`) channel to receive `Arc<Task>` objects.
4.  **The Reactor Loop**: Create a dedicated thread that runs `epoll_wait` in a loop. When an event arrives, it maps the FD to a `Waker` and calls `wake()`.
5.  **Async I/O Traits**: Implement `AsyncRead` and `AsyncWrite` for your custom stream types, integrating the `Registry` to register interest in `EPOLLIN` or `EPOLLOUT`.
6.  **The Echo Server**: A simple `loop { listener.accept().await... }` pattern.

---

### 3. Key Invariants

*   **Non-Blocking Requirement**: Every FD registered with `epoll` **must** be in non-blocking mode. If a task blocks on a synchronous `read()`, it halts the entire worker thread, defeating the purpose of the runtime.
*   **Edge-Triggered (ET) vs Level-Triggered (LT)**: 
    *   If using **LT** (easier): `epoll_wait` tells you an FD is ready, and it keeps telling you until you clear the condition.
    *   If using **ET** (more performant): `epoll_wait` tells you only when the state *changes*. You **must** loop `read()` until you get `WouldBlock`, or you will hang.
*   **Waker Uniqueness**: The `Waker` for a specific FD must be updated if the task changes, but the `Registry` must ensure that `wake()` is called on the *current* active task.

---

### 4. Critical Risks

#### 🛑 Hangs (Liveness Failures)
*   **Lost Wakes**: The most common bug. If a task returns `Poll::Pending` but fails to register its interest in the `Reactor` *before* the event occurs, the event might trigger, but the `Waker` won't be ready to be called.
*   **Executor Starvation**: If a task performs a heavy computation without yielding (calling `.await`), it hogs the worker thread.
*   **The "Thundering Herd" vs. Missing Events**: In ET mode, if you don't read the entire buffer until `WouldBlock`, the reactor will never signal that FD again, and the task will hang forever.

#### 💀 Undefined Behavior (Safety Failures)
*   **Use-After-Free (Wakers)**: If the `Task` is dropped but the `Reactor` still holds a pointer to its `Waker` in the `epoll` event data, calling `wake()` will access invalid memory.
*   **Data Races**: The `Task` state (e.g., `is_scheduled`) must be managed via `AtomicBool` or `Mutex`. If the Executor and Reactor access the Task state simultaneously without synchronization, you get UB.
*   **FD Re-use Race**: If a socket is closed and a *new* socket is opened with the same FD number before the Reactor has processed the old event, the Reactor might mistakenly wake the wrong task.

### Summary Table for Implementation

| Component | Primary Tool | Responsibility |
| :--- | :--- | :--- |
| **Reactor** | `libc::epoll` | Monitor FDs, trigger Wakers |
| **Executor** | `std::thread` + `mpsc` | Poll futures to completion |
| **Task** | `Arc<Mutex<State>>` | Hold Future + Waker |
| **Waker** | `std::task::RawWaker` | Signal Executor to re-poll |
| **I/O** | `std::net::TcpStream` | Non-blocking syscalls |

### Answer C

I don't have a write-capable tool in this session, so the plan lives here in the response (no file or code is claimed as created — nothing has been built or run). Here's the plan.

# Minimal std-only multi-threaded async runtime (Linux TCP echo server)

## 0. Honest framing first

`std` gives you **no** epoll/kqueue/IOCP, and no real completion-ready mechanism (`std::net::TcpStream::set_nonblocking` exists, but there's nothing that will tell you a socket *became* ready — you'd busy- or sleep-poll and burn CPU). So a std-only "async" runtime is really:

> **async syntax (Future + Waker + Pin) over a thread pool + per-connection blocking bridges.**

You get the ergonomics (`.await`, `spawn`, cancellation by drop, composable I/O); you don't get mio-level scaling. Thread-per-connection semantics are inherent. That's the price, and it should be stated in the design doc so nobody "optimizes" it into a busy loop. The executor still earns its place: it *is* what lets you run many independent state machines (one per connection) plus accept/shutdown/timer drivers on a fixed number of scheduler threads, rather than N raw `thread::spawn`s.

## 1. Architecture (in order of data flow)

```
main
 └─ Runtime::run(async main)
     ├─ accept thread (dedicated, not a worker)
     │    listener.accept()  ── send TcpStream ──►  per-connection task (spawned onto executor)
     ├─ executor workers 0..N (N = available_parallelism)
     │    └─ injector: Mutex<VecDeque<Arc<Task>>> + Condvar
     ├─ waker vtable over Arc<Task>  (schedule on wake)
     ├─ connection bridge thread (1 per connection)
     │    └─ blocking read/write; returns results via oneshot + stored Waker
     └─ (optional) timer driver: deadline heap + worker thread
```

## 2. Components

**2.1 `Task` / future plumbing**
- `struct Task { future: Mutex<Option<Pin<Box<dyn Future<Output=()> + Send + 'static>>>>, state: AtomicUsize, queued: AtomicBool, done: AtomicBool }`
- Futures are `Box`ed + pinned once; never moved after first poll. `spawn` requires `F: Send + 'static` (captured data must be owned/Arc).
- Executor invariant: a task is *queued*, *running*, or *done* — never two at once.

**2.2 `Waker` (RawWaker plumbing)**
- `Arc<Task>` ↔ raw pointer (`Arc::into_raw` / `increment_strong_count`).
- vtable: `clone` (bump refcount), `wake` (take owned `Arc`, schedule, drop), `wake_by_ref` (bump refcount, schedule, drop clone), `drop` (`Arc::from_raw` and drop).
- `schedule()`: if `queued.swap(true) == false`, push to injector + notify condvar. Idempotent; safe to call from any thread any number of times. Wake a done task → no-op.

**2.3 Scheduler / executor (N worker threads)**
- Worker loop: block on condvar for injector; pop; `queued.store(false)`; store `done`-check discard; `poll(Pin, cx)`.
- After `Pending`, if a wake arrived during the poll, re-check `queued` and requeue (see race in §6). After `Ready`, mark `done`, drop future.
- New task spawned from a worker (e.g. echo task spawning nothing, but shutdown/accept-task may) is just injector push. Detached `'static` join handles; no wait on individual tasks from main except via `block_on` semantics.
- `block_on`: park/unpark on calling thread (`thread::park/unpark`), used by main for `async main`.
- Shutdown: accept-thread stop flag; workers exit on timeout-or-shutdown signal; in-flight tasks are dropped (their `Drop` impls run — this is the cancellation story).

**2.4 Connection I/O bridge (the honest "async" part)**
- One thread per connection, owning the blocking `TcpStream`, runs a **serial** request loop: it receives `IoRequest`s and does exactly one blocking syscall at a time.
- Each request carries a oneshot channel + `Arc<Mutex<Option<Waker>>>` slot. The future polls with `try_recv`; on empty, stores the waker, **re-checks** the channel once more (closing the wakeup race), then returns `Pending`.
- Bridge completion: send result → `take()` the waker → drop the lock → `wake()` (**never call `wake()` while holding a lock**).
- Serial requests guarantee at most one outstanding request per connection — no interleaved read/write confusion, no reordered completion.

**2.5 Async I/O futures** (`AsyncTcpListener`, `AsyncTcpStream`)
- `read(&mut [u8]) -> Poll<io::Result<usize>>` = `IoRequest::Read` / `Write` / `Shutdown` / `Accept`.
- Accept is special: it lives on the **accept thread** (blocking `listener.accept()`, dedicated). Accepted `TcpStream` is moved into a new connection task.
- Write returns its own `WriteAll` future (handles partial writes).

**2.6 (Optional) Timer driver**
- Min-heap of `Instant` deadlines + `Condvar` + one thread; wakes a request. Needed only for keepalive/idle timeouts; **not** needed for a minimal echo server — defer it.

**2.7 The echo server**
- `main` → build `Runtime` → `block_on(async { accept_loop() })`.
- Accept thread: `accept()` → `runtime.spawn(echo_conn(stream))` (or send to executor via spawn channel; worker spawns are the simplest correct thing).
- `echo_conn`: `loop { read; if n==0 break; write_all(buf) }` — `read` returns `0` on EOF, `write_all` on error closes. Buffer: fixed 8–16 KiB reused across iterations, never shared between tasks.

## 3. Order of build

| # | Stage | Done when |
|---|-------|-----------|
| 1 | `Runtime` skeleton + `spawn` + `block_on`, **no I/O** | `spawn(async { println!("x") })` + `block_on` completes |
| 2 | Waker vtable + executor realization (`Task`, `queued`/`done` flags, requeue logic) | 1000 tasks with waker-driven yields all complete, no hang/leak |
| 3 | Single `AsyncTcpStream::read`/`write` bridge (one connection, one task) | echo works on a single connection, 2s timeout, thread count == 1 bridge |
| 4 | `Accept` thread + spawn-per-connection | N concurrent clients each round-trip |
| 5 | `block_on` ↔ `async main`, graceful-ish shutdown path | second launch coexists; `Ctrl-C`-ish path doesn't leak/hang beyond blocked I/O |
| 6 | Hardening: panic capture, buffer reuse, SIGPIPE awareness, metrics | echo holds under 50-client sustained load |
| 7 | (Defer) timers, accept timeout, metrics | optional — cut if echo-server scope holds |

Don't implement the reactor (step 3) before the executor is proven (step 2); the waker vtable and the stale-queued-entry race are where the hours go.

## 4. Key invariants (global)

- **One poll at a time per task; no poll after `Ready`.** Executor owns the `Pin<Box<Future>>`; after `Ready`, the future is dropped; any stale queued entry is discarded via the `done` flag.
- **Wake ↔ requeue is exactly-once-ish.** `queued.swap(true)` dedups pushes; stale entries are tolerated; `done` short-circuits.
- **A `Waker` is thread-safe, `Send`, and idempotent** (clonable, droppable, callable repeatedly). Never call `wake()` holding a lock the future's poll path may itself take.
- **No blocking I/O on executor workers.** Workers only poll non-blocking futures. All socket I/O happens on dedicated accept/bridge threads.
- **Every await has a terminal path.** Completion via oneshot or task-drop cancellation (RAII on drop). Nothing awaits a channel whose sender may be silently dropped without a wake.
- **Shared mutable state is locked; no lock held across `poll` or `wake`.**
- **`Send + 'static` at the spawn boundary**; anything shared is `Arc<…>`.

## 5. Risks — hangs and UB

**Hangs / liveness**
- **Lost wakeup**: waker stored *after* the poll-side final check → wake is lost → task sleeps forever. Fix: store-waker-under-lock, then re-check the channel *once more*, then `Pending`. Same pattern in executor after-poll.
- **Stale/double-enqueued task** causes a worker to `poll` a `Ready` future (UB-adjacent: polling after completion is a contract violation, and causes double-free in practice once the future is consumed). Fix: `queued` atomic + `done` flag; stale entries are discarded on pop, never polled.
- **Blocking a worker** (e.g., accidentally calling blocking `read` inside an executor task) starves/deadlocks the pool — executor's N threads are lost. Fix: only I/O lives on bridge/accept threads; add a compile-time-ish lint or handshake in code review.
- **Shutdown deadlock**: `Runtime` drop waits for workers, but workers blocked in I/O can't be interrupted. Fix: don't join blocked I/O threads (accept + per-connection bridges); leak-on-drop with process-exit, or force-close sockets on shutdown and set read timeouts so threads eventually return.
- **Panic in a task**: unwinds out of a worker thread → worker dies silently. Fix: `catch_unwind(AssertUnwindSafe(…))` around poll; log and set `done`.
- **`block_on` deadlock**: caller parked and nothing wakes — ensure every task that *can* park has a waker that will fire, and `block_on` uses park/unpark (not a sleep loop).
- **Unbounded queues** (task spawn without backpressure) → OOM. Fine locally; note it.
- **Executor running on the calling thread in `main`** with `block_on`: if `main` is the only thread, spawning from inside a task that `main` waits on deadlocks — `block_on` must pump or yield.

**UB / memory-safety (all from the RawWaker + Pin edges)**
- **RawWaker vtable mismatch**: `clone` bumping the count, `wake` consuming the owned handle, `wake_by_ref` cloning before dropping, `drop`ing without `from_raw` — any mismatch ⇒ double-free/leak. Follow the canonical vtable pattern exactly and verify with `Arc::strong_count` in tests.
- **Polling a moved future**: any `&mut` move of a pinned `Future` after first poll is UB. `Box` + `Pin::new_unchecked` discipline (or `pin!` macro); never move out of storage after `poll`.
- **`will_wake`/false-positive short-circuit**: skipping a re-register is legal only when `will_wake` compares equal; don't replace "register" with a blind `will_wake` check in a way that drops a stale waker the completion path still needs.
- **Wake-after-drop**: if a bridge thread wakes a waker whose `Arc<Task>` has been dropped — harmless because the waker owns its own `Arc`, but the bridge must not hold the *only* `Arc`. Never `mem::forget` a waker.
- **`send` on a channel whose receiver was dropped**: must be handled (`let _ = tx.send(..)`); never panic in a worker/bridge on `Err(SendError(..))`.
- **Dropped `Future` mid-request**: cancel the in-flight request (mark stale in the request struct; bridge checks staleness before sending/waking — otherwise waker fires after drop, which is legal but wasteful and a latent perf bug).
- **Send/Sync discipline**: `Pin<Box<dyn Future + Send>>` requires captured data to be `Send`. Don't `unsafe`-`Sync` around `&mut` buffers shared across tasks.

**Echo-specific**
- **Partial I/O**: never assume `write` completes; use `write_all`. In the bridge, loop the write.
- **EOF/half-close**: `read` returns `0` → peer closed; echo should close the write side cleanly. Don't echo a spurious byte on a closed socket; don't write-after-close (std `TcpStream` already closes cleanly on drop).
- **SIGPIPE**: std sets SIGPIPE to ignore, but on Linux a write to a closed socket can still race close → write error (not a crash) → handle by closing the connection. Don't `unwrap` on write failure.
- **Half-open connections**: peers that vanish silently keep a bridge thread alive; expected (thread-per-connection tradeoff), note as known limitation; idle-timeout (timer stage) fixes it later.

## 6. The two race windows that bite every std-only executor

1. **Completion-vs-registration race**: bridge sends result + takes waker at the same time the future stores the waker and returns `Pending`. Closing it: hold lock → check channel → store waker → unlock → check channel once more → `Pending`. Completion path: send → lock → `take()` → unlock → `wake()`. Any order that returns `Pending` while a wake was already in flight is a hang.
2. **Wake-during-poll race**: waker fires while the worker is inside `poll` (state = `Running`). Handle with the `queued` flag: wake swaps it to `true` and pushes; worker, after `poll`, does not requeue on its own (the waker already pushed). After `Ready`, set `done` and let any stale queue entry be discarded. This is the standard pattern — get it right in step 2 and the rest of the runtime stands on it.

## 7. Non-goals

- No epoll/kqueue/IOCP, no `io_uring`.
- No `Box::pin` gymnastics beyond what the future needs; no intrusive-future tricks.
- No true cancellation of a blocked I/O thread (no pthread_kill; the runtime never kills threads — it drops state and abandons threads).
- Not a general purpose async ecosystem — one runtime, one echo server, minimal but correct.

## 8. Acceptance criteria for the echo server

- A single client can connect, send ≥ 1 byte, read back byte-identical echoes, and close.
- 32 (or 50) concurrent clients each echo N bytes without deadlock; runtime worker threads stay at N; process threads ≈ 1 (main) + N (workers) + 1 (accept) + ≤ N_conn (bridges).
- Main task and spawned tasks complete; no hangs on single-client exit or on Ctrl-C (beyond the known blocked-I/O-thread leak).
- No poll-after-ready, no lost wakeup (test with a stress loop: ≥ 10k short-lived connections).
- No `Arc` leaks (spot-check `strong_count` in the waker vtable test).
- When you implement this, verify with `RUST_BACKTRACE=1` + `timeout` wrappers; do **not** ship on the strength of a compile alone.

If you'd like, I can scaffold this into a cargo crate next (the structure in §1 as `lib.rs` + `bin/echo.rs`), or go deeper on any one component — particularly the `RawWaker` vtable or the waker-bridging `read` future, which are the two least forgiving of mistakes.

### Answer D

# Minimal std-only multi-threaded async runtime (TCP echo server)

## 0. The one honest caveat first

Pure `std` gives you:
- `std::future::Future`, `Context`, `Poll`, `Pin`
- `std::task::{Waker, Wake}` (stable since 1.51) — the only supported way to build a waker without `unsafe`
- `std::net::TcpStream` (+ `set_nonblocking` and `try_read`/`try_write` on unix toolchains), `Condvar`, `Mutex`, `Arc`, `AtomicU8`, `thread::park/unpark`

What it does **not** give you is readiness notification: no `epoll`/`kqueue`. So "async" can honestly mean only one of:

1. **Async syntax over blocking I/O** — a bounded thread pool; each task is an `async` state machine that *blocks* on I/O while holding a worker. Simple, correct, zero UB from pinning. This is what I'd ship for a minimal echo server. **Recommended.**
2. **Non-blocking sockets + manual re-poll** — sockets set `nonblocking`; tasks that would block return `Poll::Pending` and are re-queued on a timer/poll interval. Genuinely non-blocking, but with no epoll the scheduling is a busy/timeout-based poll — it's "cooperative threading with an async API," not an efficient reactor. Fine to prototype with, not honest as "async runtime."

Don't hand-roll `unsafe` to reach for epoll — that's where the UB risk lives. The whole design below is `unsafe`-free.

## 1. Components

```
src/lib.rs
├── Task        — Arc-shared future + state machine (the unit of work)
├── Queue       — Mutex<VecDeque<Arc<Task>>> + Condvar (the work queue)
├── Scheduler   — holds the queue; N workers; push/wake path
├── Worker      — loop: pop → poll → requeue/drop
├── block_on    — parking current thread for the main task
└── spawn / JoinHandle — minimal API
src/main.rs
└── echo server — accept loop (main thread) + per-connection tasks
```

**Task state machine** (the entire correctness of the executor lives here):

```
IDLE → QUEUED → RUNNING → (IDLE | RUNNING_REQUEUED | CLOSED)
```

```rust
struct TaskInner {
    future: Mutex < Option<Pin<Box<dyn Future<Output = ()> + Send + 'static>>>>,
    state:  AtomicU8,           // IDLE/QUEUED/RUNNING/RUNNING_REQUEUED/CLOSED
    scheduler: Arc<Scheduler>,  // for wake → push
}
impl Wake for TaskInner {
    fn wake(self: Arc<Self>) { /* state machine below */ }
}
```

Wake path (idempotent, `wake_by_ref`):
```
if state == IDLE and CAS(IDLE→QUEUED):   push to queue, notify a worker
else if state == RUNNING_REQUEUED:       return (poller will re-push)
else if state == RUNNING:     CAS(RUNNING→RUNNING_REQUEUED); return
else:                                     return (already QUEUED/CLOSED)
```
Poll path (worker):
```
pop task (state QUEUED→RUNNING)
let waker = Waker::from(task.clone());
match future.as_mut().poll(&mut Context::from_waker(&waker)) {
    Ready(_)  => state ← CLOSED; drop future
    Pending   => {
        match state.swap(IDLE) {
            RUNNING        => {}                       // no wake during poll: truly idle
            RUNNING_REQUEUED => push(task),            // woken while polling: must re-poll
            _ => unreachable!(),
        }
    }
}
```
This is small enough to audit. Note the `wake` path must never poll; the poller is the *only* code that polls.

**block_on** — for the main thread: park via `thread::park()`, a `Wake` impl that unparks it; loop { poll; Pending → park }. Tolerate spurious wakeups.

**Echo server** — deliberately minimal:
- `main` blocks on `accept()` on a `TcpListener`, spawns a task per connection (main thread is *not* on the pool → the pool can never stall on accept).
- Per-connection task: `let mut buf = [0u8; 4096]; loop { read → if 0 or Err return; write_all(buf) }`, stream moved into the task, dropped (closed) on exit.

Deliberately omitted: channels, `select!`, timers/sleep, work-stealing, epoll, `JoinHandle` value semantics. Timers are the one thing worth adding later — skip them now.

## 2. Order of build

1. **Phase 0 — scaffold.** `cargo init` (lib + bin). No deps. Get a `main.rs` that prints and the lib skeleton.
2. **Phase 1 — single-threaded executor.** `Task` + queue + `block_on` that drives one thread to completion. Unit tests: spawn 10 tasks that increment an atomic; verify completion via `block_on`.
   **Exit criterion:** echo-shaped test passes without ever touching real sockets.
3. **Phase 2 — multi-threaded workers.** Add `N = available_parallelism()` workers, shared `Mutex<VecDeque>` + `Condvar`; workers park when empty, `notify_one` on push. Re-run Phase 1 tests plus a concurrency test (N tasks on N threads, completion counted).
4. **Phase 3 — echo server.** Accept on main thread; spawn per-connection task; `block_on` returns after spawning (or just `main` does the accept loop forever). Integration test: spawn server in a thread on `127.0.0.1:0`, connect with a client thread, assert bytes echo back; close; assert workers drain.
5. **Phase 4 — hardening.** Cancellation test (spawn a forever-Pending task, drop the runtime, assert no hang), panic-in-task test (worker survives), stress test (100s of connections), assert no task leaks.

Each phase has a test harness; don't start Phase 3 until Phase 2 passes.

## 3. Key invariants (audit these)

1. **Exactly one poller at a time.** Only the worker that flipped `QUEUED→RUNNING` may poll. The state machine guarantees this: `wake` never polls, only re-queues or flags.
2. **Never poll after `Ready` or after drop.** `CLOSED` is terminal; the future is removed from `TaskInner` so even a stray waker can't be used.
3. **No lost wakeups.** Every `Pending` is paired with a guarantee that the waker will fire (the future's contract). The state machine closes the wake-during-poll race (`RUNNING_REQUEUED`). This is *the* invariant; double-check it, don't trust it.
4. **Pin discipline.** Future is stored as `Pin<Box<…>>`, never moved after first poll, `.as_mut()` used throughout.
5. **Pool-safety of everything spawned.** `F: Future<Output = ()> + Send + 'static`. `Rc`/`RefCell` in a future → compile error, which is the good outcome. Never `unsafe impl Send` to silence it.
6. **Drops are sound mid-poll.** Cancellation = dropping the future while it exists. Resources (the `TcpStream`) are dropped once, by the task owner, never shared across tasks.
7. **Queue holds at most one entry per task.** `wake` pushes only on `IDLE→QUEUED`; the poller re-pushes only on `RUNNING_REQUEUED`. No duplicate entries.
8. **No locks held across poll/await.** Queue mutex is used only for push/pop, never across `poll`. Hold no locks across await points.

## 4. Hang risks (in rough order of likelihood)

| Risk | Mitigation |
|---|---|
| Lost wakeup at a transition (1-3 broken) | Exact state machine; never `swap` without handling every source state; stress-test wake/poll races |
| Server wedges: all workers blocked in `read` on unbounded connections | Accept on the main thread; document the pool-saturation assumption; size pool ≈ expected concurrency (or fall back to thread-per-task, which is correct but unbounded) |
| `block_on` called inside a task → deadlock on the same pool | Rule: `block_on` only from `main`. Never nest |
| Future returns `Pending` without arranging a waker | The echo task never returns `Pending` except on error — fine at this stage; any future that does must wake itself or hand out its waker |
| Worker dies on panic (`.lock().unwrap()` poisoning; panic inside a task) | Don't hold the queue lock across poll; handle poison (`.unwrap_or_else(|e| e.into_inner())`); `catch_unwind` around poll (futures must tolerate drop mid-poll) |
| Condvar lost wakeup | Re-check queue under the mutex before `wait`; `notify_one` after push — never before |
| Cyclic await (task A awaits B, B waits on A, pool saturated) | The echo server never awaits across tasks — don't add that pattern later without a timeout or unbounded pool |

## 5. UB risks (all avoidable by construction)

- **Pin violation** — moving the future after first poll or polling through `&mut` instead of `Pin<&mut>` → self-referential state machine corruption. The one *real* UB vector for `async`. Mitigate with `Pin<Box<…>>` + `.as_mut()`.
- **Concurrent/duplicate polls** — the compiler-generated state machine assumes exclusive `&mut self`; a double-poll is UB, not just a logic bug. The state machine from §1 is the mitigation; `AtomicU8` + `Mutex` only, no hand-rolled races.
- **Manual `RawWaker` misuse** — bad refcounting → double-free/leak. Don't hand-roll it; use std's `Wake` trait.
- **`Send` violations** — only via `unsafe impl Send`/`unsafe impl Sync`; the design has zero `unsafe`, so the compiler is your friend.
- **Buffer aliasing** — per-connection read buffers, never shared across tasks or concurrently across polls (you may not have a cross-poll buffer in this design anyway).
- **Dropping while a waker is alive** — `Wake` holds `Arc<TaskInner>`, keeping the task alive; a stray `wake` on a `CLOSED` task must be a no-op, not a poll.

## 6. Kept out of scope on purpose

epoll-style readiness, work-stealing queues, channels/`select!`/timers, `JoinHandle` value semantics, graceful shutdown beyond dropping the stream. Each is a real feature; none is needed for "run a TCP echo server," and each adds a new hang surface. If you add timers later, make the timer thread the sole waker for expired tasks, and never hold the queue lock while waking.

## 7. Verification plan

- Executor unit tests: spawn/wake/ready/cancel/stray-wake (assert no poll-after-drop).
- Integration: real sockets on `127.0.0.1:0`, client echoes, close, worker drain.
- Concurrency: stress loop (100s of connections, assert completion), and if you can add dev-deps, `loom` for the state machine and `miri` for the executor's unsafe surface (zero, in this design).
- Total budget: ~250–350 lines for the executor, ~60 for the server. If it's bigger, something crept in that you didn't plan.

**If you want the "honest async" version,** swap the echo task to non-blocking sockets (`set_nonblocking` + `try_read`/`try_write`) and re-arm a short timeout on `WouldBlock` — but accept that without epoll it's latency-vs-CPU polling, not a reactor. Don't claim it's epoll-equivalent.

### Answer E

This is a high-level design for a minimal, multi-threaded async runtime in Rust using only `std` and `libc` (for Linux `epoll` syscalls).

### 1. Core Components

1.  **The Task**: A heap-allocated structure containing the `Future` and its state. It must be wrapped in a way that allows it to be shared between the executor and the reactor.
2.  **The Waker**: A implementation of `std::task::Waker` that, when invoked, pushes the associated `Task` back into the Executor's ready queue.
3.  **The Reactor (Epoll-based)**:
    *   A background thread running an `epoll_wait` loop.
    *   A registry mapping File Descriptors (FDs) to `Waker`s.
    *   Responsible for receiving OS events and calling `waker.wake()`.
4.  **The Executor (Work-Stealing or Shared-Queue)**:
    *   A fixed-size thread pool.
    *   A thread-safe "Ready Queue" (e.g., a `crossbeam`-style MPMC queue or a `std::sync::mpsc` for simplicity).
    *   A loop that pulls tasks from the queue and calls `Future::poll`.
5.  **Async I/O Wrappers**:
    *   `AsyncTcpListener`: Wraps `std::net::TcpListener` (set to non-blocking).
    *   `AsyncTcpStream`: Wraps `std::net::TcpStream` (set to non-blocking).
    *   These must register their FDs with the Reactor during `poll_accept` or `poll_read/write`.

---

### 2. Order of Implementation

1.  **The Task & Waker**: Implement `RawWaker` and the `Task` struct. This establishes how a unit of work is identified and signaled.
2.  **The Executor**: Build the thread pool and the ready queue. At this stage, you can run synchronous futures, but you can't handle I/O.
3.  **The Reactor**: Implement the `epoll` loop and the FD-to-Waker registry. This is the hardest part as it requires `unsafe` to manage the mapping of FDs to wakers.
4.  **The Integration**: Connect the Reactor and Executor. The Reactor's event loop should be the source of "wakeups" for the Executor's queue.
5.  **The I/O Layer**: Implement `AsyncTcpStream`. This uses the Reactor to wait for readiness.
6.  **The Application**: Write the TCP Echo Server using your new `Async` primitives.

---

### 3. Key Invariants

*   **Waking Invariant**: A task must be woken up if and only if it can make progress (e.g., an FD becomes readable). If a task is polled and returns `Poll::Pending`, it *must* be registered with the Reactor.
*   **Polling Invariant**: A task should only be polled when it has been explicitly woken. Polling a task that cannot make progress leads to a "busy-wait" loop that consumes 100% CPU.
*   **Ownership Invariant**: The `Waker` must remain valid as long as the Reactor has an interest in the associated FD. If the `AsyncTcpStream` is dropped, its FD must be removed from the Reactor to prevent "phantom" wakeups.

---

### 4. Risks: Hangs and Undefined Behavior (UB)

#### **Hangs (Liveness Issues)**
*   **Lost Wakeups**: The most common cause. If an I/O event occurs between the time a task returns `Pending` and the time it is registered in `epoll`, the event might be missed, and the task will never wake up.
*   **Edge-Triggered Pitfalls**: If using `EPOLLET` (Edge Triggered), failing to read the entire buffer until `EWOULDBLOCK` is returned will cause the reactor to stop notifying you about that FD.
*   **Deadlocks**: Occur if the Executor threads are all blocked on a synchronous operation or if the Ready Queue is incorrectly synchronized.

#### **Undefined Behavior (Safety Issues)**
*   **Use-After-Free (Wakers)**: The `Waker` often holds a pointer to the `Task`. If the `Task` is dropped (e.g., the future is canceled) but the Reactor still holds a `Waker` for that task's FD, calling `wake()` will attempt to access freed memory.
*   **Race Conditions in Registry**: The mapping of `FD -> Waker` must be thread-safe. A race between `epoll_ctl` (registering interest) and a `poll` returning `Pending` can lead to inconsistent states.
*   **Unsafe Pointer Aliasing**: When implementing `RawWaker`, improper use of `unsafe` to cast pointers back to `Task` structures can violate Rust's aliasing rules, especially if tasks are moved or dropped while being polled.

### Answer F

# Minimal Multi-Threaded Async Runtime on std-only Rust

## 1. Component Architecture

```
┌─────────────────────────────────────────────────┐
│                 Application Layer                │
│   (TCP echo server: accept loop + per-conn tasks)│
├─────────────────────────────────────────────────┤
│  Task Executor (work-stealing M:N thread pool)   │
│  ├─ Task queue (per-thread + global deque)       │
│  ├─ Waker / Task struct (State, fn ptr, ctx)     │
│  ├─ reactor: epoll fd + readiness → wake tasks   │
│  ├─ timer: min-heap + timerfd (for timeouts)     │
│  └─ JoinHandle / abort                            │
├─────────────────────────────────────────────────┤
│  I/O layer: non-blocking Socket via libc         │
│  └─ std::net::TcpStream set_nonblocking(true)    │
└─────────────────────────────────────────────────┘
```

Concrete pieces to build:

| Component | std primitive used | Notes |
|---|---|---|
| **Task** | `Box<dyn FnMut>` pinned on heap | `Pin<Box<Task>>` avoids pin-projection problems entirely; no unsafe self-referential struct needed if you heap-allocate |
| **Waker** | `Arc<Inner>` + atomic state word | `wake()` = push task to queue + `eventfd` write to interrupt a parked worker |
| **Executor** | `std::thread` × N, `Mutex<...>` or lock-free queue | Simplest correct start: one global `Mutex<VecDeque<Arc<Task>>>`; add work-stealing later |
| **Reactor** | `epoll_create1` + `epoll_ctl` + `epoll_wait` via `libc` (or `std::os::fd::OwnedFd` + manual syscalls) | One epoll instance shared; register interest flags per fd |
| **Timer** | `timerfd` + epoll registration, or a dedicated timer thread with `clock_nanosleep` | Only needed if the echo server uses timeouts |
| **Non-blocking socket** | `set_nonblocking(true)` on `TcpStream`/`OwnedFd` | The async "trick": all readiness comes from epoll |

## 2. Build Order (each step runnable/testable alone)

1. **Blocking echo server** — single-threaded `TcpListener::incoming()`, read/write loop. Establishes correct echo semantics and error handling with no async machinery.
2. **Non-blocking socket + polling** — `set_nonblocking(true)`, loop on `WouldBlock` with `thread::yield_now()`. Teaches the readiness mental model without epoll.
3. **Task + Waker** — a `Task { future-ish closure, state: AtomicU8 }` and a `Waker` that flips state and enqueues. Unit test: manual wake drives a task to completion.
4. **Single-threaded executor** — loop: pop task, poll once; re-poll on wake. Test: spawn N tasks, join via channel.
5. **epoll reactor** — register listener + client fds, `epoll_wait`, dispatch ready fds to wakers. Replace step 2's busy polling.
6. **Multi-thread pool** — workers share the queue (global mutex first, then per-thread deques + work-stealing). Add `eventfd` so workers can park when idle and wake on enqueue.
7. **TCP echo server** — accept loop spawns a read/echo/write task per connection; cap concurrency; handle `ECONNRESET`/`EPIPE` (use `read`/`write` syscalls on raw fds or `TcpStream` methods — not `BufRead`, which would block on a partially-full buffer).
8. **Timer wheel + timerfd** — only if you need timeouts.

## 3. Key Invariants

- **Wake is idempotent and safe from any thread**: `wake()` must be callable multiple times; duplicate wakes are harmless (task checks state before running).
- **Task state transitions are monotonic and atomic**: `Idle → Scheduled → Running → Complete`. Use `compare_exchange` on a single word; a lost wake is impossible if you re-check the predicate after setting state.
- **A woken task is never run twice concurrently**: the executor pops with an atomic claim, or guarantees single owner via queue removal.
- **epoll fd lifecycle**: an fd is unregistered exactly once, when the `OwnedFd` (or a wrapper holding it) is dropped; a task that drops a socket must not leave stale interest that wakes dead tasks. Keep `Registration` RAII tied to socket ownership.
- **No blocking inside a worker**: every std call that can block (mutex held across `.await`, `read` on a blocked fd) must be provably absent; otherwise all workers stall.
- **Parked workers can always be woken**: every enqueue path writes the eventfd; workers re-check the queue after `read` to close the sleep/race window.
- **Task completion is observed exactly once**: `JoinHandle` uses a `Condvar`/atomic notified on state→Complete; `abort` and `join` must not race into double-drop of the task's heap box.
- **Pinned heap task stays alive while its vtable/fn is borrowed**: since tasks are `Pin<Box<Task>>` moved as `Arc<Task>` internals, never move a task out from under an in-flight poll.

## 4. Risks That Cause Hangs or UB

**Hangs:**
- **Lost wakeup**: task checks `WouldBlock` → registers with epoll, meanwhile event becomes ready and is missed because registration isn't atomic with the poll. Fix: check readiness *after* registering (epoll doesn't need this dance as much as io_uring does, but still: register first, then poll).
- **Busy-wait on WouldBlock without yielding** — spins a core forever (looks like a hang).
- **Worker parked and never woken**: enqueue without eventfd write.
- **epoll_wait with a stale fd** returns `EBADF` in a loop, or the edge never fires because you forgot `EPOLLOUT` on a non-empty send buffer.
- **Lock convoy / mutex held across I/O** — one blocked worker stalls the pool.

**UB / correctness:**
- **Self-referential futures + unsafe Unpin**: the classic cause of UB here. Avoid by heap-pinning (`Pin<Box<Task>>`) and never implementing `Unpin` by hand.
- **Data race via raw waker**: `Waker` cloned into a future, task dropped, then woken → dangling vtable if you store raw pointers. `Arc` refcount solves it; raw `*const Task` wakers do not.
- **Dropping the epoll registration after epoll_wait returned but the fd is still used** — use-after-free of fd; hold the `OwnedFd` in the task.
- **Stack overflow from deep `poll` recursion** (e.g., a future that polls itself in a loop). Keep poll iterative.
- **Missing `EPOLLET` edge-trigger discipline**: with edge-triggered epoll you must drain the fd until `EAGAIN`, or you silently starve (hang-like). Level-triggered is safer for a first runtime.
- **Signal interruption**: `epoll_wait` returns `EINTR`; retry, don't treat as fatal or as readiness.
- **`libc` FFI mistakes**: wrong `libc::epoll_event` events mask, uninitialized `data` field, or treating `epoll_wait` return as count without checking `< 0` errors → garbage fds.

## 5. Validation Checklist

- Echo correctness under `nc` with random payload sizes and abrupt client close mid-echo (`EPIPE` path).
- `cargo`-free smoke test: 1k concurrent connections, then half disconnect — no hang within 10s.
- Thread sanitizer: `RUSTFLAGS=-Zsanitizer=thread` (nightly) or at minimum run with a mutex-guarded task list to shake out races early; `loom`-style tests for the waker state machine if time allows.
- Stress with `SIGINT` during `epoll_wait` to exercise `EINTR` handling.

**Estimated scope:** ~1,500–2,500 lines of unsafe-bounded Rust; the unsafe surface is confined to ~4 `libc` calls (epoll trio + eventfd) plus atomic task-state logic. Everything else is safe std.

### Answer G

# Minimal Multi-Threaded Async Runtime (std only, TCP echo on Linux)

## Components

**1. Reactor (I/O driver)**
- epoll-based event loop via `libc::epoll_create1`, `epoll_ctl`, `epoll_wait`
- Waker integration: `Waker` stored in a map keyed by fd; epoll event triggers `wake()`
- One reactor thread (or per-thread reactor; for minimal scope, one shared)

**2. Timer wheel (optional but cheap)**
- Skip for an echo server; add only if you need timeouts

**3. Executor**
- Multi-threaded worker pool (`std::thread::scope` + channels)
- Work queue (MPSC via `std::sync::mpsc` or a lock-free queue)
- `block_on`: park the current thread, unpark on wake — use `std::thread::park/unpark` or a condvar
- `JoinHandle` for futures

**4. Task / Future wrapper**
- `Pin<Box<dyn Future>>` heap-allocated, `Context` built from a waker that pushes the task back into the work queue
- Run-to-completion loop per worker

**5. AsyncTcpListener / AsyncTcpStream**
- Non-blocking sockets (`O_NONBLOCK`), register with reactor on first poll
- Implement `futures_core`-style `poll_accept` / `poll_read` / `poll_write` by hand (would-be `Ready`/`Pending` enum)

**6. Spawner**
- Accept `impl Future + Send + 'static`, wrap in task, push to queue, wake one worker

## Build Order (each step testable standalone)

1. **Reactor + waker** — echo server with a single blocking test client; verify epoll wakes
2. **Task wrapper + executor with 1 thread** — run a trivial future that awaits a woken condition; verify no spin
3. **`block_on`** — prove it composes (test with a future that spawns and joins)
4. **Spawn + MPSC queue** — multiple threads running tasks; verify tasks run concurrently
5. **AsyncTcpListener/Stream** — port from blocking std sockets; add reactor registration
6. **Multi-worker tuning** — work-stealing optional; simple shared queue is fine for a start
7. **Echo server** — `spawn` per connection, `async fn handle(sock)`

## Key Invariants

- **No busy-wait**: a woken task must be *queued*; an idle executor must `park`, never spin. Every `Pending` return must have a wake path that eventually re-enqueues the task.
- **Wake exactly once semantics**: a `Waker` may be cloned/woken spuriously, but no task may be enqueued twice *concurrently* in a way that runs it on two threads at once. Use an atomic `RUNNING` flag per task (compare_exchange: idle→scheduled→running).
- **No data races on shared state**: futures shared across tasks must be `Send`; reactor registration map behind a `Mutex` (or per-thread reactor).
- **No blocking inside poll**: any call that can block (accept/read/write returning `WouldBlock` handled, but never `read` on a blocking fd) breaks the whole runtime.
- **Pinned futures**: heap-allocated and never moved after first poll, or self-referential futures (async fn with borrows across await) are UB-adjacent via vtable misuse.
- **Drop while pending**: a dropped task's waker must be safe to fire later (no use-after-free on the Context). Standard solution: `Arc` the task state; waker holds an `Arc`.
- **Reactor fd lifetime**: an fd registered with epoll but closed/reused while a waker is pending can wake stale tasks — deregister before closing.

## Risks That Cause Hangs or UB

**Hangs:**
- **Lost wakeup**: waker fires before the executor parks → executor sleeps forever. Fix: atomically check "pending work" before parking, or use a futex-style condition where wake sets a flag under the same mutex as the check.
- **Spurious `Pending` with no registered interest**: epoll never tells you about the event. Register interest *before* polling the socket.
- **All workers blocked**: if a task blocks on a channel/mutex held by another task on the same worker, run-to-completion deadlocks. Never `.await` something that requires another task on the same thread to make progress unless the executor can steal/preempt (it can't here) — so keep awaits non-blocking across tasks.
- **Epoll edge-triggered missed events**: if you use `EPOLLET`, you must drain until `EAGAIN`. Easier to start level-triggered (`EPOLLONESHOT` off).

**UB:**
- **Moving a future without pinning**: `async fn` futures are self-referential; `Pin::unpin` / move after allocation = memory corruption.
- **Waker used after task drop**: freed Context pointer in `wake()`. Hold an `Arc` in the waker.
- **Data race on the fd registration map**: concurrent epoll_ctl + read from multiple threads needs a mutex; unsynchronized access to epoll fd state is fine (thread-safe syscall) but the *map* isn't.
- **`mem::uninitialized`/`MaybeUninit` misuse** in hand-rolled `poll_read` buffers — avoid entirely; use `&mut [u8]`.
- **Stack overflow from deep recursion**: async recursion without a cap; irrelevant for echo server but worth noting.
- **Double free of fd**: closing a socket that's still registered and reusing the fd number races with epoll events.

## Minimal Sketch

```
main thread: build reactor + queue, spawn N workers, spawn echo server task,
             park forever (or block_on the server future).
worker: loop { pop task | park } -> poll task to completion or Pending.
echo handler: loop { read -> write; on WouldBlock register interest + Pending }
```

Total surface area: ~600–900 lines. The reactor, the task state machine, and the drop-while-pending path are where the bugs live — budget your testing there first.

### Answer H

Let me check the Rust version directly.
