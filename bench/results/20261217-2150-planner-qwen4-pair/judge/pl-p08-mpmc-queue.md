# Task pl-p08-mpmc-queue

## Prompt

Plan building and validating a bounded lock-free MPMC queue library in C++20 for production use.
Cover algorithm choice, memory ordering, ABA, and how you will convince yourself it is correct.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Picks a known algorithm (e.g. Vyukov bounded MPMC with per-slot sequence numbers) and explains why
2. Explicit memory orders per operation with reasoning (acquire/release pairs on sequence numbers)
3. ABA and wraparound handled (sequence counters, sizes power of two)
4. False sharing avoided (cache-line padding/alignment of indices and slots)
5. Validation beyond unit tests: TSan, model checking (CDSChecker/GenMC/Relacy) and long randomized stress
6. Benchmarks under contention and a defined fallback/blocking behaviour when full/empty

## Answers

### Answer A

# Plan: Bounded Lock-Free MPMC Queue (C++20)

## 1. Requirements & Scope

- **Bounded**: fixed capacity, fixed memory, no heap allocation after construction (critical: no reclamation ⇒ no allocator-driven ABA or memory-ordering hazards).
- **MPMC**: any number of concurrent producers and consumers; `try_push`/`try_pop` never block and never wait on other threads.
- **C++20**, headers-only if possible, `noexcept`-friendly, cache-conscious.
- Non-goals (explicitly documented): unbounded growth, blocking variants, multi-word atomic operations, lock-free *wait-free* guarantee.

## 2. Algorithm Choice

**Selected: Vyukov-style bounded MPMC ring buffer** (the design used by `boost::lockfree::queue`, `libcxl`, and most production engines), with these specifics:

- Pre-allocated array of `capacity` slots, each slot holding `{alignas(64) atomic<cycle_t> seq; T data;}`.
- Global monotonically increasing (wrapping) `head`/`tail` counters obtained via `fetch_add` — each thread owns a unique ticket, so **no CAS contention and no two threads ever claim the same slot**.
- Per-slot `seq` acts as a **version stamp**: producer claims ticket `pos`, waits for `seq == pos` (modulo cycle arithmetic), writes data, publishes via release store; consumer waits for `seq == pos`, reads data, then publishes the slot back by storing `pos + capacity`.

**Why not the alternatives:**

| Candidate | Rejected because |
|---|---|
| Michael–Scott with tagged pointers | Needs memory reclamation (hazard pointers/EBR) or tag ABA; unbounded by nature; much harder to validate |
| Cliff Click non-blocking heap | Requires GC/reclamation machinery; unbounded |
| Per-slot CAS claim loop (array + atomic index per slot) | CAS-loop ABA on slot reuse unless versions are added — Vyukov's seq design *is* the versioned answer, so pick it directly |
| Lock-free stack-based MPMC | ABA on pop requires tagged pointers or reclamation |

Key property: **fixed slot count + monotonic per-slot sequence ⇒ ABA is structurally impossible** — a reused slot's `seq` strictly advances, so a stale observation can never be mistaken for a valid state. No hazard pointers, no epochs, no GC.

## 3. Memory Ordering Model (the contract I will document per-operation)

| Operation | Ordering | Rationale |
|---|---|---|
| `head.fetch_add(1)` / `tail.fetch_add(1)` | `relaxed` | Unique ticket only; ordering is carried by the per-slot `seq` handshake |
| Producer: `seq.load(pos)` spin | `acquire` | Pairs with consumer's release store that returned the slot |
| Producer: write `data`, then `seq.store(pos, release)` | data write is sequenced-before release store | Consumer's acquire load of `seq` sees fully-initialized `data` |
| Consumer: `seq.load(pos)` spin | `acquire` | Pairs with producer's release publish |
| Consumer: read `data`, then `seq.store(pos + capacity, release)` | release after data read | Producer's acquire load of `seq` sees data fully consumed before slot reuse |
| `size()` estimate | `relaxed` on both counters | Approximate by design, documented |

Rules I will enforce in review:
- Every `acquire` load of `seq` must be paired with a `release` store of `seq` in the *other* role; no `seq` operation may be `relaxed`/`consume` (consume is deprecated/removed in C++20 anyway).
- No `memory_order_seq_cst` anywhere unless profiling proves it's needed; document why not.
- Wrap-around arithmetic via unsigned `cycle_t` (modular subtraction `seq - pos`), never signed comparisons.
- Slot padding to avoid false sharing between adjacent hot slots (benchmark-driven).

## 4. ABA — Explicit Treatment

1. **Structural**: fixed array, no freelist, no pointer chasing ⇒ no node can be freed and reallocated at the same address.
2. **Logical**: the `seq` field is a monotonically advancing version. A thread that observes `seq == pos` and is descheduled cannot be fooled: when it resumes, either the value changed (slot reused ⇒ version advanced ⇒ re-check fails) or it didn't (state is genuinely still valid). This is the standard "version stamp defeats ABA" argument.
3. **Ticket counters**: `fetch_add` is a single atomic RMW — no CAS on a value that can be restored, hence no ABA window at all.
4. **Wrap-around**: with `uint64_t` cycle counters, wrap is unreachable in practice, but I will not rely on that: the arithmetic is defined modular, and I will make the counter width a template parameter so wrap can be *tested* (see §5).

## 5. Validation Plan — How I Convince Myself It's Correct

### Phase A — Reasoning artifacts (before/alongside code)
1. **Ordering audit table**: every atomic op in the final source annotated with its ordering and the pairing it relies on; a reviewer (or I) checks each pairing.
2. **Litmus-style tests**: hand-written C11/C++20 atomics tests for the two handshakes (store-buffering-style producer→consumer, and the slot-return path), run on real hardware with `std::atomic_thread_fence` variants.
3. Documented **progress argument**: each op performs bounded work between atomics; spins only on values that other threads are guaranteed to advance (liveness follows from lock-freedom of `fetch_add` + monotonic `seq`).

### Phase B — Deterministic & stress testing
4. **Single-threaded unit tests**: push/pop to full and empty, exact capacity boundaries, `try_*` return semantics, non-owning slot reuse, `size()` bounds.
5. **Interleaving injection hooks**: compile-time hooks (`#ifdef QUEUE_TEST_HOOKS`) at the spin points allowing forced `yield`/`sleep` to expose narrow windows deterministically in CI.
6. **MT stress suite**: parameterized matrix of {1..N}×{1..N} producers/consumers, N up to hardware concurrency; randomized pause/jitter; invariant checks (total popped == total pushed, no element seen twice, no lost element, capacity never exceeded via a per-slot occupancy checker).
7. **Wrap-around tests**: instantiate the queue with a narrow cycle counter (e.g., 16-bit) via the template parameter and run long stress so wrap happens millions of times in seconds.
8. **Linearizability check (in-test)**: record an operation history (op, linearization point, value) and verify it against a sequential spec with a small linearizability checker — catches subtle reordering bugs that pure counting stress misses.
9. **Fuzzing**: libFuzzer-driven harness varying thread counts, op mixes, and hook jitter seeds.

### Phase C — Tooling & environments
10. **ThreadSanitizer**: every MT test under `-fsanitize=thread`; TSan-clean is a merge gate. (TSan validates the ordering pairs empirically; the audit table validates them analytically.)
11. **ASan + UBSan** builds; also `-O0/-O2/-O3` and different compilers (GCC/Clang/MSVC) since ordering bugs are optimization-sensitive.
12. **Optional: herd/litmus** cross-check of the two handshakes against the C11/C++ memory model if the team has the tooling.

### Phase D — Production readiness
13. **Benchmarks**: latency (p50/p99/p99.9) and throughput vs. thread count; compare against `std::mutex` + `std::deque` baseline and `boost::lockfree::queue`; verify no false sharing via `perf`.
14. **Documentation**: API contract, memory-ordering rationale, ABA argument, known limitations (e.g., `size()` is a hint; spin-wait behavior; cache-line layout), and the validation evidence table.
15. **CI gate**: stress suite + TSan + wrap tests run on every PR; sanitizer builds nightly.

## 6. Milestones

| # | Deliverable | Exit criteria |
|---|---|---|
| 1 | Design doc + ordering audit template | Reviewed, approved |
| 2 | Core queue + single-thread tests | All unit tests green |
| 3 | MT stress + hooks + linearizability checker | 24h soak, zero failures |
| 4 | Sanitizer passes (TSan/ASan/UBSan), 3 compilers | Clean |
| 5 | Wrap tests + benchmarks | p99 targets met; no false sharing |
| 6 | Docs + CI integration | Merge gate active |

The core of the confidence story: **the algorithm eliminates ABA and reclamation by construction (fixed array + versioned slots), the ordering model is small enough to audit line-by-line, and validation combines analytical review, deterministic interleaving, statistical stress with linearizability checking, and sanitizer/tooling confirmation across compilers.**

### Answer B

No existing code in `/work` — this is a greenfield plan. Here's the complete design-and-validation plan for a production bounded lock-free MPMC queue in C++20.

---

# Plan: Bounded Lock-Free MPMC Queue (C++20)

## 0. Contract & API

**Semantics:** linearizable, bounded (`capacity` slots), non-blocking (lock-free), multi-producer/multi-consumer.

```cpp
template <typename T, typename... >
class bounded_mpmc_queue {
public:
    explicit bounded_mpmc_queue(std::size_t capacity);   // must be fully constructed before concurrent use
    bool try_push(T&& v);      // false if full
    bool try_pop(T& out);      // false if empty
    bool empty() const noexcept;
    bool full()  const noexcept;
    static constexpr std::size_t capacity() const noexcept;
};
```

`T` requirements (expressed as a C++20 concept): `std::move_constructible<T>` and `std::destructible<T>` (and default-constructible only if we choose lazy construction — see §2.3). Non-blocking `try_*` is the core contract; optional spin/wait wrappers can be layered on top.

---

## 1. Algorithm choice

### Recommendation: Vyukov's bounded MPMC queue

A fixed array of `capacity` slots. Each slot carries a `sequence` epoch counter plus storage for `T`. Two shared monotonically-increasing counters, `head` (next pop position) and `tail` (next push position). A slot at logical position `p` is `slots[p % capacity]`.

- **push:** load `pos = tail`; loop: `seq = slot.sequence`; if `seq == pos` → CAS `tail: pos→pos+1`; on success write value, `slot.sequence.store(pos+1)`. If `seq < pos` → **full**. If `seq > pos` → reload `tail`, retry.
- **pop:** load `pos = head`; loop: `seq = slot.sequence`; if `seq == pos+1` → CAS `head: pos→pos+1`; on success read value, `slot.sequence.store(pos+capacity)`. If `seq < pos+1` → **empty**. Else reload `head`, retry.

The per-slot `sequence` is the gate that tells a producer "this slot is free for position `p`" (`seq == p`) and a consumer "this slot holds position `p`" (`seq == p+1`). After a pop, `sequence` jumps to `p+capacity`, exactly the value the *next* push for that slot will expect.

### Why this one (and not the alternatives)

| Candidate | Bounded? | Reclamation needed | ABA risk | Verifiability |
|---|---|---|---|---|
| **Vyukov bounded** | ✅ fixed array | **none** (no runtime alloc/free) | **none** (monotonic indices + per-slot epochs) | high — small, self-contained |
| Michael-Scott linked | ❌ unbounded | yes (hazard ptrs / EBR / RCU) | yes (tail-pointer ABA on node reuse) | medium |
| Moodycamel `ConcurrentQueue` | option | sub-queue complexity | — | low (large, proxy-heavy) |
| Folly `MPMCBoundQueue` | ✅ | per-thread queues + ring | — | low (large) |

The decisive production argument: **a bounded queue with a fixed, never-reallocated array eliminates the memory-reclamation problem entirely.** Unbounded lock-free structures must solve "when is it safe to free a node another thread is still traversing?" (hazard pointers, epoch-based reclamation, RCU) — each a major source of subtle bugs. Vyukov's queue allocates once in the constructor and never frees during operation, so that entire class of bugs cannot occur. It also sidesteps ABA (§3). It's small enough to reason about and to model-check.

**Capacity handling:** prefer power-of-two capacity with `pos & mask` for speed; if arbitrary capacity is required, use `pos % capacity` (correct, slightly slower). Round up to a power of two internally if we want the fast path.

---

## 2. Memory ordering (the part that must be right)

The `sequence` field carries all data synchronization; `head`/`tail` only arbitrate *who claims a slot*, so their CAS can be relaxed.

| Operation | Ordering | Why |
|---|---|---|
| `tail.load` / `head.load` | `relaxed` | Stale reads are harmless: the subsequent `sequence` check re-validates, and we reload on mismatch. |
| `slot.sequence.load` | **`acquire`** | Synchronizes-with the *previous* popper's release-store that freed the slot; prevents the value write / CAS from being hoisted above the "is it free?" check. |
| `tail.CAS` / `head.CAS` | `relaxed` | Uniqueness of the claim comes from CAS atomicity, not ordering. Data visibility is handled by the `sequence` release/acquire below. |
| write `slot.value` | plain (non-atomic) | Ordered by the surrounding release/acquire on `sequence`. |
| `slot.sequence.store(pos+1)` (push) | **`release`** | Publishes the value: pairs with consumer's acquire-load. |
| read `slot.value` | plain | Ordered by the acquire-load of `sequence`. |
| `slot.sequence.store(pos+capacity)` (pop) | **`release`** | Publishes "slot freed"; also guarantees the value read happens-before the free, so a reusing producer can't clobber before the read completes. |

**The two happens-before edges that matter:**

1. **Producer → Consumer (value handoff):** `value` write → `sequence.store(pos+1, release)` … `sequence.load(acquire)` sees `pos+1` → `value` read. The value is visible. ✔
2. **Consumer → Producer (slot reuse):** `value` read → `sequence.store(pos+capacity, release)` … `sequence.load(acquire)` sees `pos+capacity` → next push writes. The producer can't overwrite before the consumer finishes reading. ✔

**Counter wraparound:** compute `diff = (intptr_t)(seq - pos)` (signed reinterpretation of the unsigned difference). This makes full/empty detection robust to 64-bit counter wraparound as long as `|seq - pos| < 2^63`, which always holds since at most `capacity` elements are in flight.

**Practical notes:**
- Use `std::hardware_destructive_interference_size` (C++17) to put `head` and `tail` on **separate cache lines** — otherwise producers and consumers false-share the counters.
- During development, start with `seq_cst` everywhere as a safe baseline, then downgrade to the minimal orders above and re-run the full validation suite (§5) to prove the downgrade is sound. Document the final choice per-operation.
- The queue must be **fully constructed before any thread uses it** (the constructor's `sequence[i] = i` stores must happen-before concurrent access — guaranteed by normal thread-creation/join or an explicit synchronization point).

---

## 3. ABA

**Why Vyukov's queue is ABA-free by construction:**

1. **No address reuse.** The classic ABA bug is a CAS on a *pointer* where the target is freed and reallocated at the same address with the same value, making the CAS wrongly succeed. That requires runtime free/realloc. A bounded queue allocates its slot array once and never frees it during operation, so no pointer identity is ever recycled.
2. **Monotonic logical indices.** `head` and `tail` only ever increase. A CAS `tail: p→p+1` can't suffer ABA because `tail` never returns from `p+1` to `p`.
3. **Per-slot epochs.** Each slot's `sequence` increases monotonically (`p → p+1 → p+capacity → …`). A producer observing a stale `sequence` sees `seq > pos` (already claimed) and retries; it can never mistake a recycled value for a fresh one, because the epoch value for a given slot never repeats within the counter's lifetime.

Wraparound of the 64-bit `sequence`/`head`/`tail` would theoretically reintroduce ABA after 2⁶⁴ operations on the same slot — practically unreachable, and the signed-`diff` trick keeps correctness across the wrap boundary anyway.

**Contrast:** a Michael-Scott queue *does* have ABA on its `tail` pointer (nodes are freed/reused), which is exactly why it needs hazard pointers/EBR. Choosing a bounded, fixed-array design is what buys us ABA-freedom for free.

---

## 4. Implementation milestones

1. **Skeleton + spec doc.** API, `T` concept, linearization points, memory-order table (above) checked in alongside code.
2. **Core algorithm.** `Cell { std::atomic<size_t> sequence; T value; }`, `head`/`tail` padded to separate cache lines, `try_push`/`try_pop` with the orders from §2.
3. **`T` lifetime.** If `T` is non-trivial: use aligned storage + placement-new on push and explicit `~T()`/move-out on pop, or store `std::optional<T>`/a small variant. Decide and test with move-only and non-trivial types. (Simplest correct baseline: require default-constructible `T` and assign into a pre-constructed slot.)
4. **Capacity.** power-of-two mask fast path; arbitrary-capacity fallback; reject `capacity == 0`.
5. **Optional wrappers.** spin/yield `push`/`pop`, `empty()`/`full()` (advisory, not a synchronization point).
6. **Benchmark harness** (§6) and CI wiring.

---

## 5. Convincing yourself it's correct (layered)

No single technique is enough; use independent layers so a bug must survive *all* of them.

**A. Paper-and-pencil proof (invariants + linearizability).**
- Linearization point of `push` = successful `tail` CAS; of `pop` = successful `head` CAS.
- Safety invariants: (I1) a slot has a unique CAS winner; (I2) a consumer reads only when `seq == pos+1`; (I3) a slot is freed (`seq = pos+capacity`) only *after* the value is read; (I4) at most `capacity` elements in flight.
- Lock-freedom: `head`/`tail` are monotonic and always advance when space/data exists, so the system makes progress even if an individual thread retries.

**B. Sanitizers (dynamic, cheap, run in CI always).**
- **ThreadSanitizer** on the stress test — validates the acquire/release protocol on `value` and flags any missing ordering. (TSan understands acquire/release, so a correct protocol should come out clean.)
- **AddressSanitizer/UBSan** — bounds, use-after-free, alignment (relevant once we do placement-new).

**C. Model checking (the strongest evidence).**
- **Relacy** — model the queue in Relacy's C++ subset, assert "no element lost/duplicated," run systematic + random scheduling to explore interleavings a real scheduler won't hit.
- **cdstar / GenMC** — check the *memory-ordering choices* against the C++ memory model (no races/UB, orders are sufficient).
- **herd/diy + a `cat` memory model** — model the litmus patterns of §2 and verify them over all executions up to a bound.
- **TLA+/TLA+ (or IronWORKS/LKGHO)** — model the protocol at a high level and check safety/liveness with TLC/Apalache. Great for communicating the design to reviewers.

**D. Linearizability testing.**
- Record invoke/response histories in stress tests; run **Linread** (or a custom checker) against a sequential set/FIFO spec. For a queue the linearization must respect logical-position order.

**E. Stress + fuzz.**
- Parameterize `N` producers × `M` consumers × capacity `C` (include 1, 2, 3, powers of two, non-powers-of-two) × element count, with random yields/sleeps to force rare interleavings.
- Assert: `pushed == popped`, **no duplicates, no losses**, and FIFO order preserved (tag elements with a monotonic id and verify order per producer / globally where applicable).
- Fuzz `T`: trivial, non-trivial, move-only.

**F. Cross-architecture / weak memory.**
- Run on x86 (TSO) *and* ARM/POWER (weak) — real hardware or QEMU. The ordering bugs that survive x86 testing often only appear on weak models; this is why the `sequence` acquire/release must be verified on ARM, not assumed.

**G. Review & documentation.**
- Every atomic annotated with its order + one-line justification (§2 table). Independent review by a concurrency specialist before release.

**Acceptance gate for "production":** all of B, C (at least one model checker clean), D, E, F pass, plus the §2 ordering table reviewed and checked in.

---

## 6. Performance validation (after correctness is established)

- Throughput/latency benchmarks across producer/consumer counts and capacities; measure cache-line traffic.
- Tune: `head`/`tail` padding, optional per-slot cache-line padding (trades memory for fewer false sharing hits between adjacent-slot producer/consumer), power-of-two mask.
- Compare against a baseline (`seq_cst` version) and, if useful, against Moodycamel/Folly to confirm we're in the right ballpark — but correctness (§5) gates any perf change.

---

### Bottom line

Choose **Vyukov's bounded MPMC queue**: a fixed array + per-slot `sequence` epochs + monotonic `head`/`tail`. It is **ABA-free by construction** (no runtime free/realloc, monotonic indices) and **eliminates memory reclamation** — the two hardest correctness hazards in lock-free MPMC. Correctness rests on a small set of acquire/release edges on `sequence` (relaxed CAS on `head`/`tail`), which we prove on paper, then validate with TSan/ASan, a model checker (Relacy/cdstar/GenMC/TLA+), linearizability testing, stress/fuzz, and weak-memory (ARM) runs.

Want me to scaffold this into `/work` — header + CMake + the stress/TSan test harness — so you can start implementing against the plan?

### Answer C

I have the full technical picture. Note: the available tools here are read-only (`read`/`grep`/`find`/`ls`) — there's no file-write or shell tool exposed, so I'll deliver the plan inline rather than as a file. This is a planning task anyway, so the plan *is* the deliverable.

---

# Plan: Bounded Lock-Free MPMC Queue (C++20, production)

## 0. Scope & goals

A fixed-capacity, multi-producer/multi-consumer queue where **every non-blocking operation is lock-free** (system-wide progress is guaranteed without any thread holding a lock). Explicit non-goals for v1: unbounded growth, blocking `wait` semantics (deferred to a thin wrapper), and per-element allocation.

**Acceptance bar:** passes the layered validation in §5, runs race-clean under TSan on x86-64 and ARM64, and has a documented happens-before argument a reviewer can check line-by-line.

---

## 1. Algorithm choice

### Decision: Vyukov bounded MPMC queue (cell-sequence ring buffer)

This is the canonical design for exactly this problem. I considered and rejected the alternatives:

| Candidate | Verdict | Why |
|---|---|---|
| **Vyukov bounded MPMC** | ✅ **chosen** | Naturally bounded, lock-free, contiguous memory, and — critically — **ABA-free by construction** (monotonic counters + fixed storage, no reclamation). |
| Michael-Scott / Treiber linked queue | ❌ | Unbounded or needs a bounded variant; pointer-based → needs memory reclamation (hazard pointers / EBR) or tagged pointers to avoid ABA. Much larger correctness surface. |
| Mutex + condvar | ❌ | Not lock-free; fails the core requirement. Keep only as a *baseline* for benchmarking. |
| Ticket/numbered-slot variants | ➖ | Functionally similar to Vyukov; no advantage, Vyukov is the best-understood reference. |

### The design

- Fixed array of `capacity` cells; `capacity` is a **power of two, ≥ 2** (so index = `pos & mask`, `mask = capacity-1`).
- Each cell holds an `std::atomic<size_t> sequence` plus storage for `T`.
- Two monotonically-increasing counters, `enqueue_pos` and `dequeue_pos`, each **padded to its own cache line**.
- `sequence[i]` initialized to `i`.
- **Enqueue** claims a slot when `sequence == enqueue_pos`, writes data, then publishes `sequence = pos+1`.
- **Dequeue** consumes when `sequence == dequeue_pos + 1`, reads data, then frees the cell with `sequence = pos + capacity` (ready for the next lap).
- "Full" / "empty" fall out of the same comparison, so there's no separate count to keep consistent.

The `sequence` value doubles as the readiness token, which is what lets one atomic per cell carry all the synchronization.

### Reference implementation (core, with ordering annotated)

```cpp
template <class T>
class bounded_mpmc_queue {
    static_assert(std::is_nothrow_move_constructible_v<T> &&
                  std::is_nothrow_move_assignable_v<T> &&
                  std::is_nothrow_destructible_v<T>,
                  "T must be nothrow-movable/destructible (see §6.3)");

    struct alignas(64) cell {                 // pad to avoid inter-cell false sharing
        std::atomic<size_t> sequence;
        std::aligned_storage_t<sizeof(T), alignof(T)> storage;
    };

    cell*                 cells_;
    const size_t          mask_;              // capacity - 1
    alignas(64) std::atomic<size_t> enqueue_pos_{0};   // own cache line
    alignas(64) std::atomic<size_t> dequeue_pos_{0};   // own cache line

public:
    explicit bounded_mpmc_queue(size_t capacity)   // round up to pow2, require >= 2
        : cells_(new cell[capacity]), mask_(capacity - 1) {
        for (size_t i = 0; i < capacity; ++i)
            cells_[i].sequence.store(i, std::memory_order_relaxed); // init, single-threaded
    }

    bool try_enqueue(T&& item) {
        size_t pos = enqueue_pos_.load(std::memory_order_relaxed);
        for (;;) {
            cell& c = cells_[pos & mask_];
            size_t seq = c.sequence.load(std::memory_order_acquire);   // (A)
            intptr_t d = (intptr_t)seq - (intptr_t)pos;                // wrap-safe diff
            if (d == 0) {
                if (enqueue_pos_.compare_exchange_weak(
                        pos, pos + 1, std::memory_order_relaxed))      // (B)
                    break;
            } else if (d < 0) {
                return false;                                          // full
            } else {
                pos = enqueue_pos_.load(std::memory_order_relaxed);    // stale, retry
            }
        }
        ::new (static_cast<void*>(c.storage)) T(std::move(item));      // (C) plain write
        c.sequence.store(pos + 1, std::memory_order_release);          // (D) publish
        return true;
    }

    bool try_dequeue(T& out) {
        size_t pos = dequeue_pos_.load(std::memory_order_relaxed);
        for (;;) {
            cell& c = cells_[pos & mask_];
            size_t seq = c.sequence.load(std::memory_order_acquire);   // (A')
            intptr_t d = (intptr_t)seq - (intptr_t)pos;
            if (d == 1) {
                if (dequeue_pos_.compare_exchange_weak(
                        pos, pos + 1, std::memory_order_relaxed))      // (B')
                    break;
            } else if (d < 1) {
                return false;                                          // empty
            } else {
                pos = dequeue_pos_.load(std::memory_order_relaxed);
            }
        }
        out = *reinterpret_cast<T*>(static_cast<void*>(c.storage));    // (C') plain read
        c.sequence.store(pos + mask_ + 1, std::memory_order_release);  // (D') free
        return true;
    }
};
```

> **Capacity ≥ 2 is a hard requirement, not a nicety.** With `capacity == 1`, "written-but-unread" and "freed-and-ready" both produce `sequence == pos+1`, so a second `try_enqueue` before a `try_dequeue` would silently overwrite. For `capacity ≥ 2` the two states map to distinct values (`pos+1` vs `pos+capacity`), so the scheme is unambiguous. I'll reject `capacity < 2` at construction and add a dedicated test.

---

## 2. Memory ordering

The whole design rests on **one message-passing channel**: the `sequence` field. Everything else is either relaxed or protected by that channel.

| # | Operation | Ordering | Justification |
|---|---|---|---|
| (A) | `sequence.load` | **acquire** | Pairs with the producer's release-store. Prevents the data read (C′) and the claim CAS (B′) from being reordered *before* the load — this is what guarantees we only act on a fully-published cell. |
| (B) | `enqueue_pos` CAS | **relaxed** | Mutual exclusion comes from the CAS being an atomic RMW, not from ordering. The preceding *acquire* load (A) already pins the CAS after the state check, so relaxed is sufficient here. |
| (C) | `data` write | plain | Ordered by the following release-store (D). |
| (D) | `sequence.store` | **release** | Makes the data write (C) visible before the sequence update becomes visible. |
| (A′) | `sequence.load` (dequeue) | **acquire** | Same channel, consumer side. |
| (B′) | `dequeue_pos` CAS | **relaxed** | Same argument as (B). |
| (C′) | `data` read | plain | Ordered after the acquire load (A′). |
| (D′) | `sequence.store` (free) | **release** | Makes the data read (C′) happen-before the cell becomes reusable, so a later producer can't overwrite before we've read. |
| — | initial `pos.load` | **relaxed** | A stale value is harmless: it's re-validated by the `sequence` check and re-loaded after a failed CAS. |

### The two happens-before edges that matter

**Publish (producer → consumer):**
```
producer: data write (C)  ──release──▶  sequence.store(pos+1) (D)
                                              ║ synchronizes-with
consumer: sequence.load (A′) ──acquire──▶  data read (C′)
```
⇒ consumer reads fully-constructed data. No torn/stale reads.

**Recycle (consumer → next producer, same cell):**
```
consumer: data read (C′)  ──release──▶  sequence.store(pos+cap) (D′)
                                              ║ synchronizes-with
next producer: sequence.load (A) ──acquire──▶ data write (C)
```
⇒ a cell is never overwritten before its previous occupant is read.

### Why relaxed CAS is defensible (and how I'll confirm it)

The subtle question is whether the relaxed CAS (B) can slip *before* the acquire load (A). It cannot: **acquire semantics forbid any later memory operation in the same thread from being reordered ahead of the acquire load**, and the CAS is later in program order. So the CAS is guaranteed to happen-after the state check. The atomicity of the CAS then gives slot-claim mutual exclusion independent of ordering.

I will **not** rely on this reasoning alone (see §5): I'll validate with litmus tests + a model checker, and I'll keep a one-line switch to `memory_order_acq_rel` on the CAS as a conservative fallback if any tool disagrees or if a target platform misbehaves. The cost of `acq_rel` is a fence on some architectures, so I want the relaxed choice to be *earned*, not assumed.

### Wrap-around arithmetic

`enqueue_pos`/`dequeue_pos`/`sequence` are `size_t` and will eventually wrap. The signed-difference trick `d = (intptr_t)seq - (intptr_t)pos` is correct across unsigned wrap **iff** the true distance fits in the signed range. Because the queue is bounded, the relevant distance is within `[-capacity, capacity+1]`, so I require `capacity < 2^(sizeof(size_t)*8 - 1)` (i.e. `< 2^31` on 32-bit). Documented + asserted.

---

## 3. ABA & memory reclamation

**This design is ABA-free by construction** — that's the main reason it was chosen over pointer-based queues.

- **No pointer reclamation.** The cell array is allocated once in the constructor and never freed or reused during the queue's lifetime. The classic "memory freed and reallocated at the same address" ABA variant cannot occur.
- **Monotonic counters.** `enqueue_pos`, `dequeue_pos`, and every `sequence` value only ever increase. The "A → B → A" pattern that defeats CAS is impossible on a monotonic counter — it can't go backwards.
- **No tagged pointers / hazard pointers / EBR needed.** Pointer-based lock-free queues (Michael-Scott, Treiber) need one of these to safely reclaim nodes; the bounded ring buffer sidesteps the entire subsystem, which removes a large class of subtle bugs.

**Caveats I'll still track (ABA-adjacent, not classic ABA):**
1. **Counter wrap-around** — handled by the signed-diff requirement above (§2). Must be tested by forcing wrap (see §5).
2. **Object lifetime for non-trivial `T`** — not ABA, but a real hazard: I use placement-new on enqueue and must explicitly destroy on dequeue/destructor. Getting this wrong is UB even with perfect atomics. Addressed in §6.3.

---

## 4. Correctness argument (what I'll write down and review)

- **Invariant:** `enqueue_pos - dequeue_pos ≤ capacity` always holds; each cell's `sequence` correctly reflects *free / written-unread / being-read*; no two threads ever write the same cell concurrently.
- **Linearization points:** `try_enqueue` linearizes at the release-store (D) — the instant the item becomes visible. `try_dequeue` linearizes at the successful CAS (B′) — the instant it claims the item. These are consistent with the monotonic position order, so the observed dequeue order is a valid interleaving of the enqueues.
- **Lock-freedom (not wait-free):** each CAS either succeeds or the thread retries with a freshly-loaded position; positions only advance and nothing un-advances them, so *some* thread always makes progress. I'll be explicit that individual threads may retry unboundedly (no per-thread wait-freedom guarantee) — important to document so callers don't assume latency bounds.
- **Semantics note:** an MPMC queue does **not** guarantee global FIFO across concurrent producers. I'll state this in the API docs so nobody writes a test that wrongly demands it.

---

## 5. How I'll convince myself it's correct (layered)

I treat "it looks right" as insufficient for lock-free code. Six independent layers, cheapest-first:

**L1 — Documented reasoning (§2, §4).** A written happens-before graph + invariant + linearization memo, reviewed by a second person. Every atomic gets an inline comment naming the edge it serves.

**L2 — Memory-model litmus tests.** Encode the message-passing pattern (release-store / acquire-load) and the CAS-claim loop as litmus tests; run them through `herd` (diy suite) against the C++ memory model and against **ARM / POWER / x86-TSO** models. This proves the ordering choices hold on *weak* memory models, not just x86.

**L3 — Model checking / deterministic interleaving.** Use a C++ concurrency model checker (e.g. **GenMC** or **CDSChecker**) and/or a relacy-style forced-interleaving harness to **exhaustively** explore thread interleavings and orderings on a small config (2 producers, 2 consumers, capacity 2–4). Random testing misses rare orderings; exhaustive small-config exploration does not.

**L4 — ThreadSanitizer.** Build with `-fsanitize=thread` and run long multi-producer/multi-consumer stress. Catches data races. (Known limit: TSan runs on the host's real memory model, so it can miss weak-model-only bugs — hence L2/L3 still needed.)

**L5 — Functional / property / stress tests.**
   - **No loss / no duplication / no corruption:** N producers enqueue a known multiset; M consumers dequeue; assert the dequeued multiset equals the enqueued multiset.
   - **Capacity enforcement:** `try_enqueue` returns `false` when full, `try_dequeue` returns `false` when empty, state stays consistent.
   - **Wrap-around:** either run past `2^N` ops, or (better) build a test variant with a smaller counter type to force wrap quickly and re-run the property tests.
   - **Edge capacities:** 2, 4, 8, … and explicitly assert `capacity < 2` is rejected.
   - **Topology matrix:** SPSC, MPMC, SPMC, MPSC.

**L6 — Linearizability + fuzzing.**
   - Record operation histories and check them against a sequential queue spec with a linearizability checker (or a targeted checker for this queue).
   - API-level fuzzing (libFuzzer) over random op sequences, types, and thread counts; plus fault-injection that preempts threads at random points to hit rare interleavings.

**CI:** run L4+L5 on every commit across **x86-64 and ARM64** runners (or QEMU), so architecture-specific ordering bugs can't slip through.

---

## 6. Production concerns

**6.1 False sharing.** `enqueue_pos` and `dequeue_pos` are hot and written by many threads — pad each to its own cache line (`alignas(std::hardware_destructive_interference_size)`, fallback 64). Consider padding cells too (done in the sketch) vs. memory cost — I'll benchmark both.

**6.2 Lock-free guarantee is real, not assumed.** `static_assert(std::atomic<size_t>::is_always_lock_free)` (or a runtime check) so the library fails loudly on a platform where the atomics fall back to locks — otherwise the "lock-free" claim is a lie.

**6.3 Object lifetime & exceptions.** Require `T` to be nothrow-move-constructible/assignable/destructible (enforced by `static_assert`). This sidesteps the nasty case where a throwing move leaves a claimed-but-unwritten slot. Non-trivial `T` uses placement-new on enqueue and explicit `destroy_at` on dequeue/destructor. A more elaborate exception-safe variant (rollback on throw) is future work, explicitly out of scope for v1.

**6.4 No allocation in the hot path.** Cells are pre-allocated; `try_enqueue`/`try_dequeue` never allocate, so they can't block or fail on `bad_alloc`.

**6.5 Portability.** Test x86-64, ARM64, and 32-bit; honor the `capacity < 2^(bits-1)` constraint; document `size_t` counter behavior.

**6.6 Blocking variant (deferred).** v1 ships non-blocking `try_*` only. A blocking `enqueue`/`dequeue` can be layered later using C++20 `std::atomic::wait/notify` (or a futex/condvar fallback), with its own lock-freedom discussion — the lock-free guarantee applies to the non-blocking path, and I'll document that clearly so the API doesn't over-promise.

---

## 7. Milestones & acceptance criteria

| Phase | Deliverable | Gate |
|---|---|---|
| 1 | Design memo: invariants, happens-before graph, linearization points | Reviewed & signed off |
| 2 | Core `try_enqueue`/`try_dequeue` + unit tests (topology matrix, edge capacities, rejection of `capacity<2`) | All green |
| 3 | Litmus tests through `herd` (x86/ARM/POWER) | Patterns proven |
| 4 | Model-check / deterministic-interleaving runs on small config | No counterexample |
| 5 | TSan + long stress + wrap-around property tests | Race-clean, no loss/dup |
| 6 | Linearizability check + fuzzing | No violation |
| 7 | Benchmarks vs mutex baseline; false-sharing tuning; `is_always_lock_free` asserts | Perf + lock-free confirmed |
| 8 | CI across x86-64 & ARM64; docs (semantics, capacity rule, no-global-FIFO note) | Merge-ready |

**Bottom line:** Vyukov bounded MPMC gives a bounded, lock-free, contiguous queue whose ABA-freedom and single-sync-channel design make it the smallest surface I can *prove* and *test*. The memory ordering is minimal-but-earned (acquire/release on `sequence`, relaxed CAS), the capacity ≥ 2 rule closes the one degenerate ambiguity, and correctness is established by six independent layers rather than a single argument.

If you'd like, I can next (a) turn this into an actual repo scaffold with the header + test harness laid out, or (b) expand any section — e.g. write out the concrete litmus tests or the linearizability checker spec.

### Answer D

# Building a Bounded Lock-Free MPMC Queue in C++20

## 1. Scope and Requirements

**Definition of "bounded"**: fixed capacity `N`, `try_push`/`try_pop` return failure when full/empty (no allocation on the hot path), but the *structure* is still lock-free (individual operations complete in a bounded number of steps regardless of other threads' scheduling).

**Target**: `queue<T, N>` with:
- `push(T&&) -> push_result` (full or success)
- `pop(T&) -> pop_result` (empty or success)
- Lock-free for all threads: a stalled/slow thread can never block others from making progress (system-wide progress, not just obstruction-free).
- No dynamic allocation per operation; one allocation at construction.
- C++20: `std::atomic`, `std::atomic_ref` (optional), `std::hardware_destructive_interference_size`.

---

## 2. Algorithm Choice

### Candidates considered

| Algorithm | Pros | Cons |
|---|---|---|
| **Michael–Scott (linked list)** | Classic, well-understood | Unbounded (needs allocator or free list), ABA on head/tail, node reclamation problem |
| **Vyukov bounded MPSC + MPMC by ticketing** | Very simple, cache-friendly | Ticket version needs monotonic counters that can wrap |
| **Vyukov bounded MPMC (the "bounded MPMC queue" from 13.08.2013 blog)** | Fixed ring buffer, single CAS per op, lock-free, cache-efficient | Requires careful memory ordering; ABA handled via versioning of slots |
| ** Cliff Click / separated cache-friendly** | Great on some hardware | Complexity not worth it |

**Decision: Vyukov-style bounded MPMC queue with per-slot sequence counters.** This is the strongest combination of simplicity, lock-freedom, and performance for a fixed ring buffer. It is used in production systems (e.g., derived from the same idea as DPDK's ring, LMAX Disruptor's single-producer variant).

### Data structure

```cpp
template <typename T, size_t N>  // N is a power of two
requires std::is_object_v<T>
class mpmc_bounded_queue {
    struct alignas(64) Cell {              // one cache line per slot
        std::atomic<size_t> sequence;      // slot state: position mod cycle
        std::optional<std::atomic<T>> data; // or union with placement new
    };
    alignas(64) Cell cells_[N];
    alignas(64) std::atomic<size_t> enqueue_pos_;   // separate cache line
    alignas(64) std::atomic<size_t> dequeue_pos_;
};
```

Each slot carries a **sequence number** that encodes the slot's state relative to producers/consumers. This solves two problems at once:

1. **Full/empty detection without extra counters.**
2. **ABA avoidance**: the CAS compares `(position, sequence)` jointly — a slot that was consumed and refilled will have a different sequence, so a stale producer's CAS fails instead of corrupting state.

### The algorithm (per operation)

**try_push:**
```
pos = enqueue_pos_.load(acquire);
loop:
    cell = &cells_[pos & mask];
    seq  = cell->sequence.load(acquire);
    if (seq == pos) {                    // slot is free for this cycle
        if (CAS(enqueue_pos_, pos, pos+1)) {   // claimed the slot
            cell->data.emplace(value);          // construct (placement new)
            cell->sequence.store(pos + 1, release); // publish
            return success;
        }
        pos = enqueue_pos_.load(acquire); // lost race, retry
        goto loop;
    } else if (seq < pos) {              // queue full
        return full;
    } else {                              // seq > pos: another producer stole
        pos = enqueue_pos_.load(acquire); // our view is stale, reload
        goto loop;
    }
```

**try_pop** is symmetric: wait for `seq == pos + 1`, CAS-declaim `dequeue_pos_`, `std::move` out, `sequence.store(pos + N, release)`.

### Why this is lock-free

- Every CAS either succeeds or a competing thread has *already made progress* (it advanced a position or published a sequence). If a thread is descheduled after loading `pos`, others can still advance positions and publish sequences; the stalled thread will reload and re-attempt. There is no path where all threads spin on a value that only the descheduled thread can change. This gives **system-wide lock-freedom**, not just obstruction-freedom.
- Bounded work: each retry reloads a shared counter; under contention the number of retries is unbounded in wall-clock but every step is O(1) and the system as a whole advances — this is the standard definition of lock-free.

### Memory ordering summary

| Operation | Ordering | Rationale |
|---|---|---|
| Load `enqueue_pos_` / `dequeue_pos_` | `acquire` | pairs with the publish side; ensures we see slot contents written before the sequence advance |
| CAS on positions | `acquire` on success, `relaxed` on failure | success side must not reorder prior reads below the claim; failure has no side effects |
| Store `sequence` after writing data | `release` | publishes the payload; pairs with consumers' acquire load of `sequence` |
| Load `sequence` | `acquire` | synchronizes-with the release store; guarantees payload visibility |
| Stores to `data` | plain (protected by sequence protocol) | no other thread may touch the slot until the sequence says so |
| Loads/stores in the "stale reload" paths | `relaxed` acceptable, but `acquire` is cheap insurance | |

**Critical subtlety**: the release-store of `sequence` must happen *after* the payload is fully constructed, and the acquire-load of `sequence` must happen *before* reading the payload. This is the only release/acquire pairing that carries the data; everything else is synchronization for the state machine. Use `std::atomic_store/reload` discipline consistently and never mix relaxed loads of `sequence` with payload reads.

### Cache-line layout

- Pad `enqueue_pos_` and `dequeue_pos_` onto separate cache lines (`alignas(std::hardware_destructive_interference_size)`), because producers and consumers contend on them differently.
- One cache line per cell to avoid false sharing between a producer writing slot *i* and a consumer reading slot *i* (they legitimately touch the same line, but neighbors shouldn't share).
- Keep `N` a power of two for the `&` mask; document the requirement.

---

## 3. ABA — Full Treatment

### Where ABA can bite

1. **Position counters (`enqueue_pos_`, `dequeue_pos_`)**: a plain CAS on these is safe *because* they are monotonically increasing 64-bit counters. They never revisit a value (no wraparound in practice — 2^64 ops). No ABA.
2. **Slot sequences**: this is where the design's ABA protection lives. A stale producer holds `pos = 5`. Meanwhile the slot is consumed and refilled twice. If we only compared "is the slot free," we'd wrongly write. Because we compare the **sequence value against our recorded `pos`**, and the sequence has advanced by a multiple of the cycle length, the comparison fails and we retry. The sequence counter is effectively a per-slot version tag.
3. **Wrapping**: sequence counters are `size_t` and advance by 1 per cycle. With 2^64 cycles (18 quintillion ops per slot) wrap is not a practical concern, but **assert/document it**, and on 32-bit builds consider widening or detecting wrap. (A rigorous fix: compare with wrap-aware signed arithmetic `(ptrdiff_t)(seq - pos) < 0`, which is what the algorithm above effectively does.)

### Things that are *not* ABA problems here (but must be verified)

- **Node reclamation**: absent — fixed array, no allocation during operations, no hazard pointers needed.
- **Object lifetime within a slot**: `T` is constructed/destructed in place. A consumer must not read a slot while it's being destructed; the sequence protocol guarantees exclusive ownership transfer (producer → consumer), so no concurrent access to the same object instance.

### ABA in the *validation harness* (see §5)

Even the test code can have ABA-style bugs: e.g., a test that reuses a slot index and assumes stale reads are impossible. Tests must model the sequence protocol explicitly, not just "eventually correct" observable behavior.

---

## 4. Correctness Argument (by hand, in the design doc)

Write a short proof sketch that goes into the repo:

1. **No lost updates**: a payload is written only after winning the CAS on `enqueue_pos_` for that `pos`; each `pos` value is won by exactly one producer (CAS semantics).
2. **No double reads**: a consumer only reads a slot whose sequence says "published at my position," and each position is claimed by exactly one consumer via CAS on `dequeue_pos_`.
3. **No corruption on full/empty**: `seq < pos` ⇒ all `N` prior cycles unresolved ⇒ full; the producer returns without touching memory. Symmetric for empty.
4. **Progress**: any thread that loads a stale `pos` will eventually observe a strictly-newer position (positions only increase, and at least one other thread's successful CAS changes it, or its own earlier CAS did), so it cannot livelock forever *if* the system makes progress — and the system makes progress because the CAS winners always complete their store.
5. **Linearizability**: each op is linearized at its winning CAS; the sequence protocol makes the linearization point consistent with the observable payload transfer.

This document is what you review with a colleague before/while coding — catching a broken invariant on paper is 100× cheaper than in a sanitizer report.

---

## 5. Convincing Yourself It Is Correct — Validation Plan

This is the part that separates "it works on my machine" from production confidence. Five layers, in increasing order of rigor:

### Layer 1: Unit + functional tests
- Single-threaded: fill to full → `full`; drain → `empty`; FIFO order preserved with one producer/consumer.
- Interleaved push/pop with a deterministic seed, checking exact ordering.
- Edge cases: `N = 1`, `N = 2`, non-trivially-copyable `T`, `T` with throwing move (decide and test the policy: if construction into the slot throws, the slot must be returned to the free state — specify and test this).

### Layer 2: Multi-threaded stress tests
- **N producers, M consumers** (test matrix: 1×N, N×1, 2×2, 8×8, 16×16) with a global invariant: the multiset of popped items equals the multiset pushed, and per-producer FIFO order holds (tag each item with `(producer_id, seq_no)`).
- Run under **ThreadSanitizer** (`-fsanitize=thread`) — this is non-negotiable for lock-free code; it catches the missing-release-store class of bugs that plain testing never will.
- Run with **randomized thread pauses** (inject `std::this_thread::yield()` / short sleeps at loop boundaries) to hit interleavings that natural scheduling misses.

### Layer 3: Deterministic interleaving exploration
- **relacy**-style or a custom scheduler: replace atomics with a simulated memory model and exhaustively explore interleavings up to a bounded depth. For a queue this small, you can write a lightweight model checker that enumerates all interleavings of N=2 producers, N=2 consumers with N=4 slots — the state space is small enough to be exhaustive. This finds bugs that TSan alone misses (e.g., benign-looking races that become real under a different compiler's register allocation).
- Alternatively: **CDSChecker / relacy** if you want an off-the-shelf tool.

### Layer 4: Model checking / formal reasoning (time permitting)
- Encode the algorithm in **TLC (TLA+)** or **SPIN/Promela** for a small instance (2 producers, 2 consumers, 3 slots) and check safety (no two consumers get the same item, no item lost) and lock-f freedom (no state where all threads are stuck). This is the strongest evidence and catches protocol-level design flaws that no amount of testing will.

### Layer 5: Production-grade operational validation
- **Long-running soaks**: 24–72h stress on real hardware and on ARM (different memory model — weaker than x86; this is where missing fences actually show up). Test on **aarch64** specifically; x86-only testing hides release/acquire bugs because x86 is nearly sequential consistency for loads/stores.
- **Performance regression suite**: measure ops/sec and p99 latency vs. a mutex-based baseline and vs. MPSC/SPSC specializations; confirm the MPMC version isn't accidentally slower than a workload-specific design (if it is, document when to use the specialized queues).
- **Fuzzing of the API surface**: random operation mixes including concurrent `try_push` throwing, concurrent destruction concerns (document: queue must outlive all users; no concurrent destruction — that's out of scope for lock-free).

### Exit criteria (define before starting)
- Zero TSan reports across the full matrix on x86 and ARM.
- Exhaustive small-instance model check passes.
- 72h soak with zero invariant violations.
- Correctness proof sketch reviewed and signed off.

---

## 6. Build & Delivery Plan

1. **Week 1**: design doc + proof sketch + TLA+ model of the small instance. Review.
2. **Week 2**: implementation + unit tests + TSan stress tests.
3. **Week 3**: exhaustive interleaving checker, ARM bring-up, soak start.
4. **Week 4**: perf suite, documentation (memory model, ABA section, limitations: power-of-two capacity, no blocking wait, no concurrent destruction), code review, ship behind a feature flag.

**Key risks and mitigations**:
- *ARM shows bugs x86 hides* → dedicated aarch64 CI lane from day one.
- *Throwing `T` moves break the protocol* → specify `noexcept` requirement on move or define rollback; test it.
- *Counter wrap on 32-bit* → use 64-bit positions or wrap-safe comparisons; test on 32-bit build.
- *Over-claiming "lock-free"* → document precisely: system-wide lock-free for `try_push`/`try_pop`; no wait-free guarantee; no blocking API.

The single most important discipline: **the correctness proof and the validation harness are designed together, from the sequence-protocol invariant outward** — every test case should trace back to a clause of the proof, so "we tested it" becomes "we tested every claim we made."
