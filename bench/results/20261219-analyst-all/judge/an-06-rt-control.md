# Task an-06-rt-control

## Prompt

Design the software architecture for a robot-arm controller running Linux with PREEMPT_RT on an 8-core
x86 board. Facts:
  - The control loop runs at 1 kHz; a cycle that finishes more than 200 µs late is a fault.
  - Every cycle's sensor data and commands must be logged to an SSD for later analysis.
  - A network service (gRPC) changes trajectory targets at any time.
  - The control code was prototyped with std::vector, std::map and a shared std::mutex for targets.
Describe threads and priorities, CPU and IRQ placement, memory handling, data exchange with the
network and logging, fault handling, and how you would prove the timing.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Logging never blocks the RT thread: lock-free SPSC ring to a lower-priority writer thread; no file I/O in the loop
2. Removes allocation from the loop (prototype containers allocate): preallocation, fixed-capacity structures, mlockall and prefaulted stacks to avoid page faults
3. Target exchange without priority inversion: replaces the shared std::mutex with a PI mutex or a lock-free/double-buffer handoff
4. CPU isolation: isolcpus/nohz_full or cpusets for the RT core, IRQ affinity away from it, SCHED_FIFO priority plan, clock_nanosleep with absolute deadlines
5. Deadline-miss handling: detect overruns, watchdog, transition to a safe state (hold/brake)
6. Proves timing with worst-case measurement under stress (cyclictest, tracing, long runs with load), not averages

## Answers

### Answer A

# Robot-Arm Controller Architecture (Linux PREEMPT_RT, 8-core x86, 1 kHz loop)

## 0. Design principles

- **Everything in the hard real-time path is fixed-priority, lock-free, allocation-free, and pinned to a core away from IRQs and from the network/logging work.**
- The three "distractions" — gRPC service, SSD logging, and dynamic memory — never execute on the control core. The control thread communicates across single-producer/single-consumer (SPSC) ring buffers with release/acquire semantics.
- The 200 µs deadline is the worst-case *latency + jitter* budget; everything below is organized around measuring and guaranteeing that budget.

---

## 1. Thread model, priorities, and CPU/IRQ placement

### Core layout (8 cores)

| Core | Role | Threads / priority |
|------|------|--------------------|
| 0 | Housekeeping: kernel workers, user daemons, shell | `SCHED_OTHER` (default) |
| 1 | **Control** (the 1 kHz loop) | control thread `SCHED_FIFO` prio 90 |
| 1 | (IRQ pinning — see below) | hard IRQs on CPU 1 for sensors |
| 2–3 | Network / gRPC service | `SCHED_FIFO` prio ~50 (or normal class), plus NIC IRQs |
| 4–5 | Logging | `SCHED_FIFO` prio ~40, plus NVMe IRQs on core 5 |
| 6 | Supervisor / watchdog / diagnostics | `SCHED_FIFO` prio 95 (highest — it only supervises) |
| 7 | Kernel work, RCU, leftover IRQs, sshd etc. | `SCHED_OTHER` |

Why this split: the control core must see **zero** context switches and **zero** IRQ handling. The watchdog runs at the *highest* priority precisely because it only sleeps and wakes on events, so it can always preempt the control thread to detect a missed deadline.

### Control thread details

- `SCHED_FIFO`, priority 90 (below the watchdog, above everything that could block).
- `CPU affinity` pinned to core 1 (`sched_setaffinity`), started *before* anything heavy.
- Uses `clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, ...)` for the 1 ms period — absolute-time scheduling so slippage doesn't accumulate; on overrun it skips a cycle rather than "catching up" with burst work.
- Runs with `mlockall(MCL_CURRENT | MCL_FUTURE)` and a pre-faulted, hugepage-backed arena; `malloc` is never called in the loop (see §3).
- Optional: `SCHED_DEADLINE` (edf/dl server) is arguably the "more correct" fit — runtime = 300 µs, deadline = 900 µs, period = 1 ms — but `SCHED_FIFO` is simpler to reason about on RT and I'd start there and keep deadline as an upgrade.

### IRQ placement

- `isolcpus=1,2,3,4,5 nohz_full=1 rcu_nocbs=1-5` kernel boot args so the kernel doesn't schedule anything on cores 1–5.
- Bind device IRQs with `/proc/irq/<n>/smp_affinity`:
  - Encoder/fieldbus/EtherCAT interrupts → CPU 1 (control core; these are deadline-critical).
  - NVMe completion IRQs → CPU 5.
  - NIC (gRPC) IRQs → CPU 2.
  - Everything else → CPU 0/7.
- Consider IRQ thread priority (`irqthreads`): give sensor IRQs `SCHED_FIFO` 80, keep all others default.
- Disable `CONFIG_PREEMPT_TRACER`-visible noise: turn off cpufreq governor (performance), disable deep C-states (`intel_idle.max_cstate=1`, `processor.max_cstate=1`) to avoid wake-up latency on the control core.

### The gRPC threads specifically

gRPC servers are thread-pool based (abseil/completion queues). Two options:

- **Preferred:** run the gRPC server in its own process (or at least on cores 2–3) with `SCHED_OTHER`, and never call into control code from it. The network is untrusted in the RT sense — GC-ish allocators, thread-pool churn, and page faults must not touch the control path.
- If in-process, all gRPC callbacks are forbidden from touching control state directly; they only push into the ring buffers of §4.

---

## 2. Fault definition and fault handling

- **Fault = cycle completion later than 200 µs past its target instant.** That is a *deadline miss*, not just slow work.
- The watchdog thread (CPU 6, prio 95):
  - Each control cycle, the control thread atomically increments a cycle counter / updates a timestamp (`std::atomic<uint64_t>`, or a lock-free "I'm alive" sequence).
  - Watchdog ticks at 2 kHz (every 500 µs) and checks the timestamp; if the age exceeds e.g. 1.5 ms → fault declared.
- **On fault:**
  1. Enter a deterministic safe state: command ramp-to-stop / brake-hold via the *same* low-level interface, executed without allocation or locks (a canned "stop sequence" already in memory).
  2. Log a fault record (from the watchdog, not the control thread) — timestamp, which stage was running, last known cycle duration.
  3. Optionally re-enable the loop in a reduced mode or trip the hardware EPO depending on the machine's safety class. (If this is a real collaborative arm, a *hardware* watchdog/ESTOP is mandatory — software cannot be the only safety layer.)
- The control thread itself also self-monitors: if it detects it missed its own deadline (i.e. the loop found itself running > 200 µs late), it flags the miss, still finishes the cycle within budget or bails to safe-state, and reports.
- Never let the fault path allocate or log through the normal pipeline — the fault log is a small pre-allocated record written directly to the ring or to a reserved SSD block.

---

## 3. Memory handling (replacing `std::vector`/`std::map`/`std::mutex`)

The prototype's containers are all sources of unbounded latency:

| Prototype construct | Problem | Replacement |
|---|---|---|
| `std::vector` growth in loop | heap allocation in the hot path | **Pre-allocated fixed-capacity arrays** / `std::array`, or a bump-arena allocated at init; no reallocation ever |
| `std::map` (ordered) | O(log n) + node allocation + possible rebalance | Flat `std::vector` + binary search if dynamic keys are truly needed; or a **fixed hash table** / enum-indexed arrays if the key set is bounded (joint IDs, etc.) |
| `shared std::mutex` on targets | priority inversion, unbounded blocking, possible deadlock with IRQs | **No mutex on the control path.** SPSC lock-free queues for target/command handoff |

Concrete scheme:

- **Static memory arena**: one `mmap`'d region (or `operator new` at init, then `mlockall`), carved into:
  - one SPSC ring per producer→consumer pair, power-of-two sized, cache-line padded to avoid false sharing;
  - a "latest-wins" slot for trajectory targets (see below).
- **Targets**: because the network changes targets *at any time* and we want the newest, use a **seqlock / single-writer slot** pattern: network writer publishes `{target, seq}`; control reads it, and if the seq changed during read, retries (lock-free, bounded work). This is simpler and faster than a queue when "latest value" is the semantics. If *every* target change matters, use an SPSC queue with bounded capacity and drop-oldest policy (control must never block on a full queue).
- **No exceptions, no RTTI in the hot path**, no virtual dispatch that could throw; `-fno-exceptions` on control translation units; audit for hidden allocations (e.g. `std::function`, `std::shared_ptr` copies, exception throw paths).
- Pre-fault the arena at init (`memset` the whole arena) so the first cycle doesn't take page faults.

---

## 4. Data exchange with network and logging

### Network → control (trajectory targets)

```
gRPC server (cores 2–3, SCHED_OTHER)
   │  lock-free SPSC queue / latest-value slot (seqlock)
   ▼
Control thread (core 1, FIFO 90) — consumes at 1 kHz, ignores staleness
```

- The gRPC layer parses and validates, then publishes. The control thread never calls into gRPC.
- Latency from "network says change" to "loop sees it" is intentionally *not* bounded tightly — control just samples the newest target each cycle. But it must be **bounded** (queue never grows unboundedly; latest-value or drop-oldest).

### Control → SSD logging

Never write to disk in the 1 kHz loop. Instead:

```
Control thread ──(per-cycle binary record)──► SPSC ring buffer ──► Logger thread (core 4)
                                                                     │ batched write()
                                                                     ▼
                                                             NVMe SSD (f2fs/XFS, O_DIRECT or buffered)
```

- Each cycle produces a fixed-size binary record (timestamp, joint state, targets, command, loop duration, fault flags). No serialization overhead, no allocation.
- Logger thread batches e.g. 100 records and issues one `write()` — amortizes syscall and SSD write cost. Use `O_DIRECT` or at least a dedicated preallocated log file (no filesystem metadata churn during run).
- Ring buffer sized for many seconds of buffer depth so even a multi-ms SSD hiccup (GC of the filesystem, writeback stall) doesn't drop RT data or stall control.
- **Key insight:** the SSD is for *later analysis*, not real-time recovery. So a dropped log record is acceptable; blocking the control thread for logging is not. Make the producer side never block (drop/overwrite oldest on overflow, with a counter).

### Control ← network command safety

- Any "emergency stop" from the network goes through a *separate*, high-priority channel (or a dedicated GPIO/hardware EPO) so it can't be stuck behind a full queue.

---

## 5. Proving the timing

You need to prove the *worst case*, not the average. Layered approach:

### a) Measure, always-on
- Timestamp each cycle at start and end (use `clock_gettime(CLOCK_MONOTONIC)` or better, RDTSC with `clock_gettime` calibration); store per-cycle duration in a ring buffer.
- Emit an **overrun histogram** (min/mean/p99/p99.9/max) at e.g. 10 Hz to a low-priority logger. This is the production evidence.

### b) Bounded-latency tooling on the target
- **`cyclictest`** (rt-tests) under load: run with the exact priority, affinity, and IRQ config; with `mlockall`-equivalent load (stress-ng, network flooding, SSD stress). Goal: max latency ≪ 200 µs with margin (target < 50 µs, ideally < 20 µs).
- **`hwlatdetect` / `osnoise` / `timerlat`** (rt-tests) to catch SMI and non-preemptible kernel sections — SMIs are invisible to `cyclictest` and a classic cause of mystery 500 µs misses on x86. Mitigate: disable or minimize SMIs (BIOS settings, `idle=poll`-style checks), and record them.
- **ftrace / `trace-cmd`** with `irqsoff`, `preemptoff`, `wakeup`, `swait` tracers during the full workload; inspect max latency events and their sources.

### c) Whole-system load test (the real proof)
Run the **actual application** with all three subsystems active simultaneously — control loop, gRPC hammered with target changes (flood it), SSD logging at full rate, plus CPU/memory/IO stress — for hours/days. Monitor:
- per-cycle duration histogram from the app's own instrumentation,
- `cyclictest` running alongside,
- watchdog fault counter (must be zero),
- `/proc/interrupts` distribution (confirm IRQ pinning holds).

### d) Worst-case analysis (supporting evidence)
- Static analysis of the control path: enumerate every path in the 1 kHz cycle, confirm no unbounded loops, no allocation, no unbounded data structures. This is what turns "measured p99.9 = 40 µs" into "the deadline is *architecturally* safe."
- If a tool like an RTOS-analyzable model is desired, compute the response time of the control thread under FIFO with known interrupt periods — but on Linux the measurement-driven approach above is the practical standard.

### e) Acceptance criteria
- Zero watchdog faults over ≥ 24 h full-load test,
- p-max cycle duration < 100 µs (50% margin on the 200 µs budget),
- `cyclictest` max latency < 50 µs under identical config and load,
- No IRQs observed on core 1 other than the sensor IRQ.

---

## 6. Summary diagram

```
                 ┌───────────── CPU 0/7 ─────────────┐
                 │  kernel, sshd, daemons            │
                 └───────────────────────────────────┘
   NIC ──IRQ──► CPU 2 ── gRPC server ──► [lock-free slot] ──┐
                                                            ▼
   sensors ──IRQ──► CPU 1 ──────────────────────────► CONTROL THREAD
                  (FIFO 90, mlockall, no alloc)        1 kHz, absolute clock
                        │  ▲
        [alive counter] │  │ [latest-wins target]
                        ▼  │
   CPU 6: WATCHDOG (FIFO 95) ──► fault: safe-state stop + pre-alloc fault record
                        │
   CPU 1 ──[SPSC ring]──► CPU 4: LOGGER (FIFO 40) ──► batched writes ──► NVMe SSD
```

The core of the whole design is one sentence: **the control thread is a small, closed, allocation-free, lock-free island on its own core, and every other system in the machine communicates with it only through bounded, non-blocking handoff points.**

### Answer B

# Robot-Arm Controller Architecture (Linux + PREEMPT_RT, 8-core x86)

## 0. Design principles

The prototype (`std::vector`, `std::map`, one global mutex) is the root hazard: unbounded growth, cache-hostile lookups, and a mutex that a scheduler can hold across a preemption boundary. The architecture below keeps the control loop **lock-free, allocation-free, and pinned**, and pushes everything unbounded (network, disk, parsing) into threads that can never touch the control loop's timing.

---

## 1. Thread model and priorities

| Thread | Cores | Priority (SCHED_FIFO) | Role |
|---|---|---|---|
| **control** | core 7 | 90 | 1 kHz servo + trajectory interpolation, hard deadline |
| **watchdog/supervisor** | core 7 | 95 (higher, but sleeps) | supervises control loop, handles faults |
| **logger** | core 5 | 50 | batches samples → SSD |
| **net (gRPC)** | cores 0–2 | normal (SCHED_OTHER) | trajectory target updates |
| **diagnostics/UI** | core 6 | normal | status, tuning, log tailing |
| kernel IRQ threads | core 4 (+3) | per-`irqthreads` | moved off control core |

Rationale:

- **One real-time priority class, strictly ordered.** Control (90) is the only thread that must meet deadlines; supervisor is higher priority but is mostly a sleeper/`clock_nanosleep` checker — it only runs when the control thread has missed something (a 90-priority control thread starves an 80-priority one, which is what you want, but a *higher*-priority supervisor that only acts on faults can safely kill/reset the control thread).
- **Everything else is SCHED_OTHER.** gRPC threads (gRPC spawns a thread pool) get CFS, so they can never preempt the control loop. If you ever need gRPC to be deterministic too, don't — you don't.
- **`mlockall(MCL_CURRENT|MCL_FUTURE)`** on the control and supervisor threads so page faults can never stall the loop.
- Control loop timing via `clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, next_deadline)` on an absolute schedule — never `sleep_for(duration)`, which drifts and accumulates.
- Use `SCHED_DEADLINE` only if you need admission control; SCHED_FIFO + absolute-time sleeps is simpler and sufficient with a dedicated core.

---

## 2. CPU and IRQ placement

- **Isolate core 7** for control: kernel cmdline `isolcpus=7 nohz_full=7 rcu_nocbs=7`, disable `irqbalance`, set `sched_affinity` of all IRQs away from it.
- **Move IRQs off cores 3–7.** Write the affinity mask in `/proc/irq/<n>/smp_affinity` (scripted at boot, not manually): NIC, NVMe, timer broadcast, etc. leave cores 0–2 for network/disk and cores 3–5 for general kernel work; core 7 gets *no* IRQs at all.
- **Disable turbo/thermal variance:** set the governor to `performance`, pin the frequency (`cpupower frequency-set -g performance`), consider `intel_pstate=disable` + fixed P-states so cycle time is repeatable.
- **Disable SMI sources** if the board allows (BIOS: disable system-management interrupts storms); SMIs are invisible to the kernel and will blow the 200 µs budget unpredictably.
- **Network coalescing** on the NIC: set `rx-usecs`/`tx-usecs` modest and disable interrupt moderation only if latency-critical — for gRPC target updates, moderate coalescing is fine and reduces IRQ load.
- **NVMe:** leave its IRQ on core 3–5; the logger thread and the NVMe completion IRQ share a core, never core 7.
- **`kernel/sched` tuning:** `sched_rt_runtime_us = -1` or a large runtime so RT threads aren't throttled (caveat: then a runaway RT thread can hang the box — this is why the supervisor exists). Set `sysctl kernel.timer_migration=0`, `kernel.timer_slack` small for RT tasks.

---

## 3. Memory handling

The prototype's containers are replaced by **fixed-size, pre-allocated, cache-line-aware structures**:

- **No dynamic allocation in the control path.** Replace `std::vector` with fixed-capacity arrays sized from the spec (e.g., a ring buffer of 1024 trajectory setpoints). Replace `std::map` with either:
  - a **flat sorted array** (targets are few, updates rare → linear scan beats map), or
  - a small open-addressed hash if lookup count is high.
  - `std::map` node allocation + pointer chasing is both slow and a malloc-lock hazard.
- **One target object, triple-buffered by sequence number**, protected by **seqlock**, not mutex (see §5). No `std::mutex` anywhere in the RT path.
- **Allocate everything at init**: `mlockall`, then pre-touch all pages (write them) so the loop never takes a page fault or triggers zeroing.
- **Use per-CPU data** where possible (`alignas(64)` for hot structures) to avoid false sharing between control and logger reads.
- **Huge pages** for the logging buffer if the board supports it, to reduce TLB misses during the copy-out phase.
- The SSD log ring buffer is allocated once with `O_DIRECT` alignment; the logger never mallocs.

---

## 4. Data exchange with network and logging

### Network → control (trajectory targets)

Use a **single-producer/single-consumer lock-free queue + seqlock snapshot**:

```
gRPC thread: parse new target → enqueue(slot, seq++) 
control:     read latest committed slot at loop start (seqlock read)
```

- The gRPC thread writes into a slot, then publishes a sequence number with a release store; the control thread reads the sequence, loads the slot, re-reads the sequence — retry if it changed (classic seqlock). **No locks, no syscalls, ~100 ns.**
- If the network is slower than 1 kHz (it will be), control simply uses the newest target — the queue depth is 1–2 slots; you want *latest wins*, not *all commands delivered*. Document this: command loss is acceptable, cycle misses are not.
- Never let the gRPC thread touch the control loop's memory directly; hand off only immutable-by-convention snapshot structs.

### Control → SSD logging

- The control thread appends each cycle's record (timestamp, sensor vector, commanded torque/pos, target seq, deadline margin) into a **pre-allocated SPSC ring buffer** (one writer = control, one reader = logger).
- The **logger thread** drains the ring in chunks (e.g., every 100 ms, ~1000 records), writes with **`O_DIRECT`** into pre-formatted blocks to bypass page cache and avoid dirty-page writeback spikes landing on the control core. Batch writes ≥ 1 MB to keep NVMe efficient.
- Log format: fixed-size binary records (trivially parseable offline), or a tiny append-only format with a CRC per block. No `printf`/JSON in the RT path.
- The logger is SCHED_OTHER; if the SSD stalls, the ring buffer simply overwrites oldest data (drop policy: **control data is sacred, logs are best-effort**). Optionally keep a small "last N seconds" reserve so a disk hiccup doesn't lose the fault window.
- If you need guaranteed delivery, add a monotonic record counter and let the analysis tool detect gaps — don't make the control loop wait for the disk.

---

## 5. Fault handling

**Definition:** a cycle that finishes >200 µs late = fault. Detect and act:

1. **Detection (in-loop):** control thread reads `CLOCK_MONOTONIC` at end of cycle, compares against deadline + margin. If late, set a fault flag and record the cycle's context (what it was doing, last target seq, CPU time).
2. **Supervisor thread (priority 95, core 7):** sleeps on the control thread's heartbeat (a counter/seqlock the control thread bumps each cycle, or `futex`/timerfd). If the heartbeat stops for > 1 ms (i.e., control is stuck or preempted):
   - put the arm in a **safe state**: ramp joints to zero velocity, enable brakes (this is a *hardware* path — the supervisor triggers it via a dedicated GPIO/CAN line, not via the control thread).
   - log the fault, then either restart the control process or halt, per policy.
3. **Loop-level fault policy** (decide per your safety analysis): on any late cycle, latch a fault, finish the current cycle, then transition to safe state. Don't try to "catch up" by running faster — that hides the problem.
4. **Watchdog hardware:** feed a hardware watchdog from the supervisor only when control is healthy; if the kernel itself wedges, the hardware resets the board.
5. **gRPC faults:** network thread dying must never affect control (it's a separate process or at least a separate thread pool with no shared locks). Use a process boundary for gRPC if you can afford the IPC — then a gRPC crash can't take down the controller. If same process, the seqlock handoff means a crashed writer just leaves a stale target.
6. **Logging faults:** disk full / NVMe error → ring overwrite + set a "degraded" flag; never block control.

**Prototype migration note:** the shared `std::mutex` for targets must go first — a mutex held by a SCHED_OTHER thread can block the RT loop for an unbounded time (priority inversion, and PREEMPT_RT doesn't fully fix unbounded critical sections). Seqlock removes this class of bug entirely.

---

## 6. Proving the timing

You need evidence at three levels:

### A. Kernel-level (offline, before integration)
- **`cyclictest`** with the exact config (isolcpus, IRQ affinity, governor) for ≥ 24 h: record max latency. Requirement: worst-case latency ≪ 200 µs (target < 20–50 µs) with zero outliers.
- **`hwlatdetect`** / `osnoise` (rt-app, `perf sched`) to catch SMIs and firmware latency that cyclictest can't see.
- **`ftrace`/`trace-cmd`** with `irqsoff`, `preemptoff`, `wakeup` tracers during a soak to find any non-preemptible region on core 7.
- Verify with `chrt -p`, `taskset -pc`, `/proc/interrupts` that nothing migrated onto core 7.

### B. Application-level (the actual proof)
- **Instrument the control loop itself**: record per-cycle `start`, `end`, computed work time, and *deadline slack* into the same SPSC ring (cheap, no syscalls).
- Run a **24–72 h soak** with: gRPC targets changing at worst-case rate (e.g., every 1 ms), logger writing at full rate, plus synthetic load on cores 0–6 (`stress-ng`, `fio` on the SSD, `iperf3` network flood) to simulate the real environment.
- **Acceptance criteria:**
  - 0 cycles > 200 µs late (hard requirement);
  - p99.9 cycle time and max observed slack reported;
  - zero ring-buffer overwrites (i.e., logger kept up);
  - supervisor never triggered.
- **`rt-app`** scenario file to reproduce the exact thread/deadline mix under controlled load — this is the standard way to get a reproducible, reportable result.
- **`perf stat`/`perf sched`** on core 7 to confirm no involuntary context switches of the control thread (each one is a latency event you must explain or eliminate).

### C. Statistical / regression
- Keep the harness in CI: every build runs a 30-minute `cyclictest` + `rt-app` + soak and fails on any outlier. Timing regressions (a new library that mallocs, a new IRQ) show up as max-latency growth long before they become faults.
- Track **max latency trend**, not just mean — mean is useless here.

---

## Summary diagram

```
 core 0-2: gRPC (CFS) ──seqlock──▶ ┐
                                    ▼
 core 7: control (FIFO 90) ──SPSC ring──▶ core 5: logger (CFS, O_DIRECT ──▶ SSD)
              │  ▲
              ▼  │ heartbeat
        supervisor (FIFO 95) ──▶ safe-state GPIO / HW watchdog
 core 4: all IRQs (moved off 7), NVMe IRQ on 3-5
```

The whole design reduces to one rule: **the control thread does fixed work, touches fixed memory, waits on absolute clocks, and hands off everything unbounded (network, disk) through single-writer/single-reader channels that can never block it.** The 200 µs fault budget then becomes a measurable, provable property rather than a hope.

### Answer C

# Robot‑Arm Controller — Software Architecture (PREEMPT_RT, 8‑core x86)

## 0. Design principles

- **One real‑time path.** Only the 1 kHz control loop is real‑time. It must never block: no locks, no heap allocation, no I/O, no page faults.
- **Decouple with lock‑free rings.** Producer → SPSC ring → consumer. No `std::mutex` anywhere on the hot path.
- **Pre‑allocate everything.** All buffers exist at boot; the hot loop only touches memory that was already mapped and populated.
- **The log is the proof.** Every cycle is timestamped into the ring, so timing is verified offline from the log itself, not just by assertion.

---

## 1. Threads and priorities

| Thread | Class | Priority | Core(s) | Responsibility |
|---|---|---|---|---|
| `control_loop` | SCHED_FIFO | **95** | **0** | 1 kHz sample → interpolate → command; self‑timed |
| `logger` | SCHED_FIFO | 80 | 1 | Drain SPSC ring, batch to SSD (O_DIRECT / io_uring) |
| `watchdog` | SCHED_FIFO | 70 | 4 | Independent liveness check → safe‑stop + alarm |
| `grpc_server` | SCHED_OTHER | — | 2–3 | gRPC service, trajectory‑target updates |
| `init` | SCHED_OTHER | — | 5 | Startup, calibration, file setup |

Key points:

- `control_loop` is the **only high‑priority RT thread**, so the only things that can preempt it are other RT threads (logger/watchdog, both *lower* priority, so they never preempt it) and interrupts pinned to core 0 (see §3 — we keep it clean). With PREEMPT_RT, an SCHED_FIFO thread preempts all non‑RT threads, so the loop is immune to gRPC/daemon jitter.
- The **watchdog is on a different core** and *lower* priority than the control loop, so it can never steal control's CPU — but it can stop the arm if control goes silent.
- `grpc_server` may allocate freely (it's non‑RT). It only writes to a lock‑free handoff (§4).

### Control loop timing pattern

```c
// deadline is the 1 ms grid; work must finish by deadline + 200 µs
for (;;) {
    const struct timespec target = next_deadline;      // absolute, drift‑corrected
    // sleep out the bulk of the period
    while (now() < target - 200e-6) sleep_until(target - 200e-6);
    // spin the final 200 µs (deterministic wake, no scheduler granularity)
    while (now() < target) {}
    const auto t0 = now();
    do_work();                                         // sensor read + interp + command
    const auto t1 = now();
    const int64_t late_us = (t1 - (target + 200e-6));  // > 0 => FAULT
    log_record(t0, t1, late_us, ...);
    next_deadline += 1ms;                              // correct for drift
}
```

The "sleep most, spin the tail" pattern removes kernel scheduler granularity from the wake‑up; the busy‑wait uses `clock_gettime(CLOCK_MONOTONIC)` (TSC, ~ns resolution).

---

## 2. CPU and IRQ placement

- **Pin every thread** (`pthread_sethrt`/`taskset` + `cpuset.cpus`). Verify with `chrt -p` and `/proc/<pid>/status` (`Affinity`).
- **Core 0 (control):** isolate it. Disable SMT (BIOS or `taskset` to one thread per physical core), pin to a fixed frequency (performance/locked governor), and disable deep C‑states so wake‑up latency is bounded.
- **IRQ placement (all away from core 0 in the hot path):**
  - **Sensors:** use DMA into a pre‑allocated, aligned buffer. If an interrupt is required, pin it to core 1; the control thread **polls** the DMA buffer (latest‑index) rather than depending on an interrupt → no interrupt latency in the loop.
  - **NIC:** pin to cores 2–3 (gRPC cores); enable RPS/ASO. The gRPC thread polls the socket (`epoll`/`recv`), never blocks the control path.
  - **Everything else:** cores 5–7.
  - Disable `irqbalance` (it will migrate IRQs and break your pinning). Verify via `/proc/irq/<n>/s_affinity`.
- **Cache:** small working set pinned to one core stays in L1/L2; keep the target struct on its own cache line to avoid false sharing with the sensor/command buffers.

---

## 3. Memory handling (retiring `std::vector` / `std::map` / `std::mutex`)

- **No heap allocation on the hot path.** `malloc`/`new` can hold glibc locks and fault in pages. Pre‑allocate at startup:
  - Sensor buffer: `mmap`'d aligned region (e.g. 1 MB) for DMA.
  - Command array: fixed `struct Command cmd[N_JOINTS]`.
  - Target: fixed struct (`float target[6]` for a 6‑DOF arm) — **not a `std::map`**.
  - Log ring: pre‑allocated (mmap'd file or anonymous, 5–10 MB).
- **No page faults in the hot loop:** populate all pages at startup (`madvise(MADV_POPULATE_WRITE)` or touch‑all).
- **No `std::vector`:** sensor data is a fixed‑size array.
- **No `std::mutex`:** targets are exchanged lock‑free.

### Lock‑free target handoff (seqlock)

```c
struct Target { float pos[6]; float vel[6]; int32_t seq; };
static __attribute__((aligned(64))) Target g_target;   // producer: grpc thread

// producer (grpc thread):
g_target.pos[0] = ...;  // ... fill ...
atomic_store_explicit(&g_target.seq, ++g_seq, memory_order_release);

// consumer (control thread):
for (;;) {
    int32_t s1 = atomic_load_explicit(&g_target.seq, memory_order_acquire);
    Target t = g_target;
    if (atomic_load_explicit(&g_target.seq, memory_order_acquire) == s1) break; // retry on mismatch
}
```

Because the target is small, seqlock retry is essentially free. (A 32‑slot SPSC ring works equally well.) The control loop reads the target, interpolates, and issues commands — it never touches the network.

---

## 4. Data exchange — network and logging

### Network (gRPC)
- Runs on non‑RT cores 2–3. On target update, the handler copies into the seqlock buffer (§3). No blocking, no allocation on the handoff path. The gRPC layer's own allocations are fine (non‑RT).
- The control loop never makes a network call.

### Logging (SSD) — the "every cycle must be logged" requirement
- **Control thread** appends a fixed‑size record (e.g. 512 B: cycle count, timestamp, sensor sample, command, target, status) to a **lock‑free SPSC ring** (power‑of‑two, atomic head/tail, masking — no locks). Size the ring for ~10 s of data (10 000 × 512 B = 5 MB).
- **Logger thread** (core 1, FIFO 80) drains the ring, batches records into a **1 MB aligned buffer**, and writes to the SSD with **O_DIRECT** (bypasses page cache → durable) or io_uring. At 1 kHz × 512 B ≈ 512 KB/s, a 1 MB batch is flushed every ~2 s — a tiny fraction of modern SSD bandwidth, with ms‑scale per‑write latency that never touches the control thread.
- Each record carries a **sequence number** so offline analysis can verify continuity (no missing cycles).
- **Ring full** (logger can't keep up) ⇒ control thread triggers a fault (see §5). The ring is sized so this is impossible in normal operation; it is the last line of defense against silent data loss.

---

## 5. Fault handling

Two independent layers:

1. **Self‑check (inside the loop):** if a cycle finishes > 200 µs late, or a sensor sample is stale, or the ring is full, or an I/O error occurs → control thread (still RT, all paths pre‑allocated) issues the **safe‑stop command**, sets an atomic fault flag, and logs the fault.
2. **External watchdog (core 4, FIFO 70):** polls an atomic `last_cycle_ts` heartbeat. If it's stale (> 3 ms, i.e. several cycles), the control thread is stuck/dead → watchdog drives safe‑stop (pre‑allocated command or hardware GPIO), raises the global fault flag, and signals the operator (gRPC notify / E‑stop).

State machine: `NORMAL → FAULT → (explicit RESET via gRPC) → NORMAL`. No auto‑restart; a reset must be a deliberate command.

Rules for the RT thread: **no exceptions, no dynamic allocation, no `exit()`** — every error path is pre‑allocated and deterministic, so the thread always keeps looping (either controlling or in safe‑stop).

---

## 6. Proving the timing budget

1. **The log is the primary evidence.** Every cycle is timestamped. Offline, verify: (a) every consecutive pair is 1 ms ± 200 µs, (b) no cycle is missing (sequence number), (c) max observed lateness over the run. Report the max and p99 jitter.
2. **Design margin:** target an observed max of **< 150 µs**, leaving headroom below the 200 µs fault threshold.
3. **Cycle budget:** use `perf stat -e cycles` (or `perf record`) to measure the loop body in cycles. At 3 GHz, 200 µs ≈ 600k cycles — confirm the actual cycle count is a small fraction of that.
4. **Stress test:** run a load generator (gRPC request burst, logger ring fill, SSD write under load) and measure worst‑case jitter over a long soak (e.g. an hour). The max observed is your proof.
5. **Baseline tools:**
   - `cyclictest` on core 0 with the control thread active (real‑time tester) for worst‑case jitter baseline.
   - `/proc/irq/<n>/s_affinity`, `chrt -p`, `taskset` to confirm pinning.
   - `dmesg` / `perf stat -e context-switches,cache-misses` to confirm the RT core has no unexpected preemptions or cache pressure.
   - `clock_gettime(CLOCK_MONOTONIC)` resolution check (~ns).

---

**Net effect:** the control loop is a single, pinned, high‑priority, lock‑free, allocation‑free thread with a bounded wake‑up and a measured cycle budget; the network and logging are fully decoupled through lock‑free rings and run on dedicated cores with isolated IRQs; and faults are caught both by the loop itself and by an independent watchdog, with the ring log providing a verifiable record of every cycle.

### Answer D

# Robot-Arm Controller Architecture — Linux PREEMPT_RT, 1 kHz, 8-Core x86

## 1. Thread model & priorities

| Thread | Scheduling class / prio | CPU | Duty |
|---|---|---|---|
| `ctrl` (control loop) | `SCHED_FIFO`, prio 90 | core 7 (isolated) | 1 kHz: read sensors → compute → write actuators → publish snapshot |
| `logger` | `SCHED_FIFO`, prio 40 | core 7 | drain ring buffer, write to SSD, `fdatasync` batching |
| `grpc_server` | `SCHED_OTHER`, nice 0 (or FIFO 10) | core 0–3 | accept RPCs, parse trajectories, publish targets |
| `netirq` | — (kernel IRQ threads) | cores 0–5 | NIC interrupts |
| watchdog/supervisor | `SCHED_FIFO`, prio 95 | core 7 | monitors `ctrl` heartbeat, triggers fault path |

Key rules:
- Only `ctrl` gets the highest RT priority and the isolated CPU. Everything RT is *below* the watchdog, which gets the top priority so it always runs if `ctrl` stalls.
- gRPC threads stay `SCHED_OTHER` — network work must never preempt control. Bound it away from core 7 via cpuset/cgroups.
- `logger` is RT but low priority so it can still run on core 7 without competing meaningfully with `ctrl`, and can be starved safely if control is busy.

## 2. CPU & IRQ placement

- Boot params: `isolcpus=6,7 nohz_full=6,7 rcu_nocbs=6,7`. Core 6 is a spare RT island; core 7 runs only `ctrl`, `logger`, watchdog, and their kernel threads.
- Pin all device IRQs off cores 6–7: `/proc/irq/<n>/smp_affinity` mask excluding 6–7. Use `irqbalance --banirq` for the NIC and SSD.
- Disable ASLR, transparent hugepages defrag spikes, cpufreq boost; set performance governor.
- `ctrl` uses `SCHED_FIFO` + `mlockall()` and is the only thread allowed on core 7.

## 3. Memory handling (kill the prototype's dynamic allocations)

The prototype's `std::vector`, `std::map`, `std::mutex` are replaced:

- **Zero heap in the control path.** Fixed-size arrays / `std::array` for state; a flat open-addressing table or sorted array instead of `std::map` for joint/target lookup.
- **Targets:** a triple-buffered / seqlock-protected shared struct. `grpc_server` writes a new target set into a spare slot and flips an atomic sequence number; `ctrl` reads a consistent snapshot via seqlock retry (no mutex, no blocking). Writer never blocks reader; reader never blocks writer.
- **Sensor/command logging:** lock-free SPSC ring buffer (single producer = `ctrl`, single consumer = `logger`) sized for e.g. 2–4 s of data. `ctrl` memcpy's a compact binary record (timestamp + sensor + command) into the ring; it never allocates, never blocks, never touches the SSD.
- **Stack sizing:** give `ctrl` a large preallocated stack; call `mlockall(MCL_CURRENT|MCL_FUTURE)` so no page faults occur in-loop.

## 4. Data exchange: network, control, logging

```
gRPC thread ──(seqlock triple buffer)──► ctrl ──(lock-free SPSC ring)──► logger ──► SSD
```

- **Network → control:** seqlock triple buffer (above). gRPC parses/validates trajectories *off* the control core.
- **Control → log:** SPSC ring buffer of fixed-size POD records. `ctrl` stamps each record with `clock_gettime(CLOCK_MONOTONIC)` and the cycle's expected deadline.
- **Logger I/O:** batch records, write with `O_DIRECT` to avoid page-cache stalls, `fdatasync` on a bounded cadence (e.g. every 100 ms or N records) so SSD latency never lands on core 7's critical path. Rotate/preserve on fault.

## 5. Fault handling

- `ctrl` self-checks each cycle: if it detects it finished >200 µs late (measured against its own deadline), it sets a fault flag and the **watchdog** (prio 95) takes over.
- Watchdog independently monitors a heartbeat counter incremented each cycle. If heartbeat stalls beyond ~2× cycle time, watchdog commands a **controlled stop** (ramp joints to zero / engage brakes) and logs the event.
- On fault: snapshot the last N cycles from the ring buffer to a persistent file, enter a safe state, and surface the fault over gRPC.
- Never let the logger's SSD stalls delay fault detection — logging is best-effort; safety is not.

## 6. Proving the timing

- **Measure, don't assume:** instrument `ctrl` with `clock_gettime(CLOCK_MONOTONIC)` at cycle start/end; histogram the lateness distribution over hours. A cycle is a fault only if >200 µs late, so track the **p99.9 and max** lateness, not the mean.
- **Tracing:** `ftrace`/`perf sched` with `sched_switch`, `irq`, and `sched_wakeup` events to correlate lateness with IRQs, preemptions, and migrations. Confirm no RT thread ever ran on a non-isolated core and no IRQ hit core 7.
- **Stress + soak:** run under thermal load, SSD write bursts, and gRPC flood; verify worst-case lateness stays under budget. Use `cyclictest` on core 7 to establish the baseline RT jitter floor.
- **Offline proof:** `osnoise`/`timerlat` tracers to quantify residual interference; static analysis to prove no dynamic allocation or syscalls in the `ctrl` path.

**Summary:** one isolated core runs a single mutex-free, allocation-free 1 kHz control thread; gRPC hands targets through a seqlock triple buffer; logging goes through a lock-free ring to a low-priority RT writer doing batched `O_DIRECT` SSD I/O; a top-priority watchdog guarantees safe shutdown; and timing is proven by latency histograms plus `ftrace`/`cyclictest` correlation under stress.

### Answer E

# Robot-Arm Controller Architecture (Linux PREEMPT_RT, 8-core x86)

## 1. Thread model and priorities

| Thread | Class/Prio | Core | Role |
|---|---|---|---|
| `ctrl` | SCHED_FIFO 90 | isolated core 7 | 1 kHz control loop |
| `watchdog` | SCHED_FIFO 95 | isolated core 7 (same core, preempts) | monitors deadline misses, enforces fault policy |
| `log-writer` | SCHED_FIFO 60 | core 6 | drains log ring, batched SSD writes |
| `grpc-server` | SCHED_OTHER 0 | cores 0–3 | trajectory target ingestion, status RPC |
| `diag` | SCHED_OTHER 0 | cores 0–3 | latency stats, fault records, slow diagnostics |

Rules:
- **The `ctrl` thread never blocks on anything user-visible.** No mutex, no malloc, no syscall that can sleep, no I/O on its own thread.
- **PREEMPT_RT turns all mutexes into PI futexes**, but priority inheritance still costs time and can still delay you; the design goal is that `ctrl` holds no locks at all (see §4).
- `ctrl` loop timing: `clock_nanosleep(CLOCK_MONOTONIC, TIMER_ABSTIME, next)` with absolute deadlines — never relative sleeps (drift), never `usleep`.
- `watchdog` runs at higher prio than `ctrl` so it preempts a stuck loop; it only checks a timestamp and flips a state variable.

## 2. CPU and IRQ placement

- **Isolate the control core**: kernel cmdline `isolcpus=7 nohz_full=7 rcu_nocbs=7` (plus `tsc=nowtsc_reliable` if available). No userspace threads scheduled there except `ctrl`/`watchdog`.
- **Move all IRQs off core 7**:
  - Write `/proc/irq/<n>/smp_affinity` masks for every device, or boot with `nohz_full=7` and verify via `irq/` naming.
  - NIC IRQs → cores 0–3 (they are the gRPC source; never near control).
  - NVMe/SSD IRQs → cores 0–5 (logging is latency-tolerant).
  - Leave at least one core (e.g., 4) for kernel housekeeping (kworkers, timers).
- **Pin everything**: `ctrl`/`watchdog` → 7 via `sched_setaffinity` (also `taskset`/cpuset at launch so nothing else lands there); `log-writer` → 6; everything else → 0–3.
- Disable SMI-triggering features where possible (BIOS power management), disable turbo/C-states or pin frequency — C-state exit latency alone can eat tens of µs.

## 3. Memory handling

The prototype's `std::vector`, `std::map`, and `std::mutex` are the three things to eliminate from the RT path:

- **No dynamic allocation in `ctrl`**: all buffers, target slots, and log records are preallocated at init in static/pooled memory. Never `new`/`delete`/`vector::push_back` mid-cycle.
- **Replace `std::map`** with a flat fixed-capacity array (or a small open-addressed table) indexed by a precomputed slot id; the map's only role was lookup, which a direct array index does in O(1) with one cache line touched.
- **Replace `std::vector`** in the hot path with fixed-size ring buffers and a struct-of-arrays layout for anything iterated.
- **Cache-line discipline**: pad shared state to 64 bytes; `ctrl`-written state and `watchdog`-read state must not share a line.
- **Lock everything RT-relevant**: `mlockall(MCL_CURRENT|MCL_FUTURE)` so no page fault ever happens on core 7 (a page fault = unbounded latency). Optionally use hugepages for the log ring.
- **No shared `std::mutex` for targets** — see §4.

## 4. Data exchange: network → control, control → logging

All cross-thread data flows through **SPSC lock-free ring buffers** (single producer, single consumer), which is exactly the pattern each pair here has:

```
grpc thread ──(SPSC: latest target + seq)──▶ ctrl thread
ctrl thread  ──(SPSC: sensor+cmd records)──▶ log-writer thread
log-writer   ──▶ SSD (batched writes)
watchdog     ◀─(ctrl writes its exit timestamp)
```

**Network → control (trajectory targets):**
- Producer (gRPC) writes a new target into the ring with a monotonically increasing sequence number; consumer (`ctrl`) takes **the newest** entry each cycle and discards stale ones (latest-wins semantics — targets are overwritable by nature).
- Because it's single-producer/single-consumer with a sequence-number handshake, `ctrl` never blocks and never takes a lock.
- gRPC thread never touches control memory other than the ring.

**Control → logging:**
- `ctrl` writes each cycle's sensor snapshot + applied command into a large RAM ring buffer (lock-free, one write per cycle). If the ring is full (SSD stalled), **overwrite oldest / drop** — logging must never back-pressure control.
- `log-writer` drains the ring and coalesces many cycles into one big `write()` (e.g., every 10–50 ms or 1 MB), so SSD latency is hidden by the OS page cache and the writer thread. `fsync` policy is a tunable trade-off (durability vs. latency) — the writer thread can afford to block; `ctrl` cannot.
- Fault records and diagnostics go through a separate, lower-rate path so they can't be lost to log rotation.

**Why SPSC and not a mutex:** a mutex on the shared target introduces a priority-inversion window and unbounded wait on core 7 if the gRPC thread is descheduled — a single bad scheduling event becomes a 200 µs+ overrun. The ring converts "any-time update" into "latest value visible next cycle" with a bounded, lock-free cost.

## 5. Fault handling

- **Detection**: `watchdog` (SCHED_FIFO 95) reads `ctrl`'s exit timestamp each cycle; if the loop overruns by > 200 µs, it sets a fault flag and records the cycle's context (timestamps, last target seq, ring occupancy) into an in-RAM black-box region.
- **Response policy** (fail-safe, ordered):
  1. Freeze the trajectory setpoint immediately (stop integrating new targets).
  2. Ramp the arm to a controlled stop along a deceleration profile — never hard-cut torque.
  3. Keep `ctrl` alive (or at least the watchdog) so the state is reported; notify gRPC clients with a fault code.
- **Fault classes**: deadline miss (above), log ring overflow (warn, drop), SSD write failure (switch to RAM-only logging, alarm), watchdog itself detects `ctrl` death → trigger safe stop via a separate mechanism (e.g., hardware enable line).
- **Recovery**: fault latch is cleared only by an explicit operator command over gRPC, not automatically.
- **Logging of faults is best-effort but recorded in RAM first** so it survives an SSD failure and is always exportable.

## 6. Proving the timing

Evidence in three layers:

1. **OS-level baseline** — run `cyclictest -p 99 -i 1000 -D 200µs` for hours on core 7 with the system otherwise idle and then fully loaded; target max latency well under 200 µs (aim for < 30–50 µs). Also `hwlatdetect` to measure SMI/NMI interference.
2. **Application-level measurement** — `ctrl` stamps entry/exit with `rdtsc`/`CLOCK_MONOTONIC_RAW` every cycle into a lock-free histogram (min/max/mean/p99/p99.9, miss count); exported over gRPC and persisted periodically. This is the actual acceptance metric: p99.9 < 200 µs, max < 200 µs over ≥ 24 h soak.
3. **Adversarial/load testing** — the proof must be done with everything running: `stress-ng` on cores 0–5, network flooding the gRPC service, `fio` hammering the SSD, and the log-writer active. Inject faults (kill the gRPC thread mid-stream, stall the SSD with fio) and confirm `ctrl` never misses the deadline and the safe-stop logic fires correctly.

Additionally: `ftrace`/`trace-cmd` with `sched` and `irq` events to confirm no IRQ lands on core 7 and no kworker is scheduled there, and `sched_setattr` deadline checks if you want kernel-enforced admission control.

**Success criterion:** zero > 200 µs overruns over a 24 h soak under full load, with a documented fault-injection drill showing safe stop and intact black-box logging.

### Answer F

I only have read-only tools here, so the deliverable is the design itself, presented directly:

# Robot-Arm Controller Architecture (Linux + PREEMPT_RT, 8-core x86)

## 1. Governing principle

Split the system into **three hard/soft partitions** that never share locks or buffers:

| Partition | Budget | Threads |
|---|---|---|
| **Hard RT** — control loop (1 kHz, ≤200 µs late = fault), sensor acquisition | µs | `rt_control`, `rt_sensor`, `rt_monitor` |
| **Soft** — gRPC service, logging to SSD | ms–s | `grpc_server`, `log_writer` |
| **Kernel/IRQ** | µs | interrupt handlers (pinned, minimal) |

The only cross-partition interfaces are **lock-free rings** and **atomic pointer publishes**. The control thread never blocks, never allocates, never takes a lock.

## 2. Threads, priorities, and placement

| Thread | Policy / priority | CPU | Role |
|---|---|---|---|
| `rt_control` | **SCHED_FIFO 50** | **CPU 0** | 1 kHz control loop: read sensor frame → compute → write command → log entry. Driven by absolute-deadline `clock_nanosleep(TIMER_ABSTIME)`. Kicks kernel watchdog each cycle. |
| `rt_sensor` | **SCHED_FIFO 45** | **CPU 1** | Polls the sensor at ≥1 kHz (or its IRQ handler, if interrupt-driven), pushes `SensorFrame` into an SPSC ring. |
| `rt_monitor` | **SCHED_FIFO 40** | **CPU 4** | Independent 1 kHz timer; checks the control thread's atomic cycle counter for stalls; aggregates fault flags; feeds the gRPC status stream. (Catches a hung `rt_control` that couldn't self-report.) |
| `grpc_server` (+ 2–4 pool threads) | **SCHED_OTHER** | **CPU 2–3** | gRPC server; validates target changes; publishes to the target exchange. |
| `log_writer` | **SCHED_OTHER** | **CPU 5** | Consumes the log ring, batched `O_DIRECT` writes to the SSD, fsync every ~1 s / ~64 MB. |
| Cores 6–7 | — | — | Free for kernel work, gRPC overflow, and any stray IRQs. |

Key rules:

- **CPU 0 must have no IRQs at all.** Only the FIFO-50 control thread runs there.
- The only preemption source for the control thread is a short interrupt; every device IRQ is pinned *away* from CPU 0 (see §3).
- `rt_monitor` sits on its own core so a logging or network stall can't hide a control stall.

## 3. CPU and IRQ placement

Static, done at boot via a systemd unit or udev rules (and **disable `irqbalance`**):

- Sensor device IRQ → CPU 1 (same core that consumes the data; handler does one store into the ring, ~1–3 µs).
- NIC IRQ → CPU 2 (gRPC core).
- SSD (NVMe/ATA) IRQ → CPU 5 (log core).
- All other IRQs → CPUs 6–7.

Power management (all pinned at boot, verified with `cpupower`):

- `cpufreq` governor = `performance`, **fixed frequency** (`min = max`), turbo off.
- C-states disabled (`cpuidle.disable=1` or per-state), so no idle entry/exit latency.
- `nohz_full` left on, but with the fixed frequency the remaining jitter is negligible; the loop itself is self-synchronizing (absolute deadlines).

## 4. Memory handling

**No heap in the control path.** The prototype's `std::vector` / `std::map` / `std::mutex` are all removed from the hot path:

- `std::vector` → fixed-size C arrays (sensor channel count is known at build time).
- `std::map` (targets) → a fixed `Target` struct, exchanged via **double-buffer + atomic pointer** (no mutex, see below).
- `std::mutex` → **SPSC ring buffers**, lock-free.

All buffers are:

- allocated once at startup (`aligned_alloc` / `mmap`),
- `mlock()`'d so the control thread can never page-fault,
- power-of-two sized for bitmask indexing.

**SPSC ring buffer** (single producer, single consumer, lock-free):

```cpp
template <class T>
struct SPSC {                 // cap is a power of two
    T*  data;
    uint64_t head = 0;        // written by producer
    uint64_t tail = 0;        // written by consumer
    void push(T v) {
        while (head - tail + 1 >= cap) head++;        // full: drop oldest
        data[head & (cap - 1)] = v;
        __sync_synchronize();
        __atomic_store_explicit(&head, head + 1, memory_order_release);
    }
    bool pop(T& v) {
        if (head == tail) return false;
        v = data[tail & (cap - 1)];
        __sync_synchronize();
        __atomic_store_explicit(&tail, tail + 1, memory_order_acquire);
        return true;
    }
};
```

**Target exchange** (replaces the shared `std::mutex`):

```cpp
struct Target { float pos[6], vel[6]; };
struct TargetExchange {
    Target slots[2];
    std::atomic<const Target*> current{&slots[0]};

    void publish(const Target& t) {        // gRPC thread (writer)
        const Target* cur = current.load(memory_order_acquire);
        Target* slot = (cur == &slots[0]) ? &slots[1] : &slots[0];
        *slot = t;
        __sync_synchronize();
        current.store(slot, memory_order_release);
    }
    const Target* read() const {           // control thread (reader)
        return current.load(memory_order_acquire);
    }
};
```

The reader holds a pointer to a slot the writer never touches; no locking, no atomics per field, and the worst-case target latency is ≤ 1 cycle (1 ms).

## 5. Data exchange with the network (gRPC)

- gRPC server runs on CPUs 2–3 as **SCHED_OTHER** with a small thread pool (2–4). It is allowed to do everything: heap, syscalls, blocking.
- On a target-change RPC: validate bounds → `TargetExchange::publish()` → respond. The publish is two stores; the control thread picks up the new target on its next 1 kHz cycle.
- Overrun policy: rapid target changes simply overwrite (last-wins), which is the correct semantic for a trajectory target.
- **The control loop never calls gRPC.** If the network dies, the loop keeps the last target — network failure is not a control fault.
- Outbound: the gRPC server exposes a status stream (cycle latency, fault flags, sensor age) so an operator can see timing headroom live.

## 6. Logging

- Per cycle, `rt_control` appends one record to a **log SPSC ring**: sensor frame + command + cycle index + measured latency. One store into a preallocated buffer — **no I/O, no syscalls** in the hot path.
- Ring size: ~1 s of data (e.g., 1024 × 512 B). The log thread's "grace period" — if it stalls up to a second, nothing is lost.
- If the ring still fills, **drop oldest** and bump an atomic drop counter (never block the control loop).
- `log_writer` (CPU 5, SCHED_OTHER) batches ring entries and writes with **`O_DIRECT`** (aligned buffers, no page-cache interference), fsync'ing periodically for durability.
- The per-cycle latency timestamp also goes into the log — the analysis data is self-contained.

## 7. Fault handling

Faults are classified, detected, and responded to in this order:

1. **Timing fault** — cycle finishes >200 µs late (measured by the control thread itself, §8). The control thread:
   - sets an atomic `fault_timing` flag,
   - logs the event (cycle index, actual latency),
   - enters **safe state**: the loop *keeps running at 1 kHz* (stopping the loop is itself a fault) but commands the actuators to a safe trajectory (hold/zero). Safe command is a plain computed constant — no locks, no I/O.
2. **Sensor fault** — no fresh sensor frame in N cycles (e.g., 3) → same safe state.
3. **Control stall** — `rt_monitor` sees the cycle counter not advance → sets `safe_stop` flag (the control loop polls it atomically each cycle). If the control thread is truly dead, the **kernel watchdog** (kicked by `rt_control` each cycle) fires the configured action (reset).
4. **Log fault** — ring-full drop rate above threshold → alert via status stream; control is unaffected.
5. **Network fault** — gRPC unreachable → keep last target, alert via status stream when the connection returns.

All fault flags are `std::atomic` — the control thread writes/reads them lock-free; `rt_monitor` and the gRPC server only read.

## 8. Proving the timing

**a) Self-measurement (primary evidence).** The loop is driven by an *absolute* deadline so it cannot drift:

```cpp
auto next = now();                       // CLOCK_MONOTONIC
next += 1'000'000 ns;
for (uint64_t k = 0;; k++) {
    auto t_start = now();                // CLOCK_MONOTONIC_RAW
    const Target* t = target_exch.read();
    auto frame     = sensor_ring.latest();
    auto cmd       = compute(t, frame);
    actuators.store(cmd);                // non-blocking: write to DMA buffer
    log_ring.push({frame, cmd, k, late(t_start, next)});
    if (late(t_start, next) > 200e-6 s) { set_fault(); safe_stop(); }
    next += 1'000'000 ns;                // deadline, not relative sleep
    auto now = now();
    if (next > now) nanosleep(next - now, TIMER_ABSTIME);
}
```

`late = t_finish − (t_0 + k·1 ms)`; the log contains the full latency history (max, p99, p999, count). Acceptance criterion: **max latency ≤ 200 µs** over the test run.

**b) Independent cross-check.** `rt_monitor` keeps its own 1 kHz phase and compares the control thread's cycle counter — this catches a control thread whose self-measurement is itself wrong (e.g., CPU stalled).

**c) Preemption audit.** With `ftrace` (`sched:sched_switch`, `irq` events) or `perf record -e sched:*,irq:*` over a long run:
- the only preemptions of `rt_control` must be interrupt handlers,
- sum of interrupt time on CPU 0 per cycle must be far below 800 µs (target: < 50 µs).

**d) Allocation / page-fault audit.** `perf stat -p <rt_control pid>` must show **`page-faults == 0`** (guaranteed by `mlock` + preallocation). A static audit (code review + clang-tidy) confirms the control thread contains no allocation, no lock, and no blocking syscall.

**e) Configuration audit.** `cpupower frequency-info` shows fixed frequency; `/proc/irq/*/smp_affinity` shows the pinning; no C-states reachable; `irqbalance` off.

**f) Soak and stress test.** Run 24 h+ with representative load: gRPC target updates at the maximum legal rate, continuous logging, and a competing load on CPUs 6–7. Pass criteria: zero timing faults, zero control preemptions by non-RT code, drop counter at 0. Then failure-injection: kill `log_writer` (ring must absorb it), burst the gRPC target rate, pull the network — control loop stays fault-free.

## Summary of the prototype → production mapping

| Prototype | Production |
|---|---|
| `std::vector` for sensor data | Fixed-size arrays in a preallocated, mlocked SPSC ring |
| `std::map` for targets | Fixed `Target` struct, double-buffer + `std::atomic` pointer |
| Shared `std::mutex` for targets | Atomic pointer publish; control thread never locks |
| Ad-hoc logging | Control thread appends to ring; dedicated thread writes `O_DIRECT` |
| gRPC mixed into loop | gRPC on SCHED_OTHER cores; only atomic publish crosses into RT |
| No timing discipline | FIFO-50 on pinned core, absolute-deadline sleep, kernel watchdog, independent monitor |

The design's core bet: **the 1 kHz loop touches only atomics and preallocated memory**, so its worst case is a fixed, measurable, and auditable constant — which is exactly what makes the ≤200 µs guarantee provable rather than assumed.
