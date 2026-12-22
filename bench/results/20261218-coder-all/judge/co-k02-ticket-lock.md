# Task co-k02-ticket-lock

## Prompt

Implement the ticket spinlock in ticket.c (C17). The contract is in ticket.h, which is fixed.
./run.sh builds tests/*.c with ASan+UBSan and TSan.

Files given to the model (read them under bench/): fixtures/coder/ticket-lock/ticket.h, fixtures/coder/ticket-lock/ticket.c, fixtures/coder/ticket-lock/tests/basic.c

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. trylock uses CAS on `next` only when next == serving (never fetch_add then give up)
2. Acquire on the serving load in lock, release on unlock; unlock does not need an atomic RMW
3. Spin loop uses a pause hint; comparisons rely on equality so wrap-around is safe

## Answers

### Answer A

Automated tests: PASS

```
== basic (asan+ubsan)
== basic (tsan)
== hidden (asan+ubsan)
== hidden (tsan)
PASS

```

Implemented the ticket spinlock in `/work/ticket.c` (header untouched).

Design:
- `ticket_init` stores `next = 0`, `serving = 0`.
- Tickets are claimed by CAS-ing `next` from `t` to `t + 1` (unsigned, so wrap-around is natural); the claimed id is the ticket.
- The lock is free iff `next == serving`; a thread may take a ticket without waiting only in that case.
- `ticket_lock`: claim a ticket, then spin (with `__builtin_ia32_pause()` on x86) until `serving == t`, giving FIFO order since tickets are served in ticket order.
- `ticket_trylock`: returns 0 without touching any state when `next != serving`; otherwise it CASes `next` to `t+1` and returns 1 (a lost race just retries). Failed trylocks never consume a ticket.
- `ticket_unlock`: `atomic_fetch_add(&l->serving, 1, memory_order_release)`; all loads of `serving` use acquire, giving acquire/release semantics.

Verification: `SRC=ticket.c TSAN=1 ./run.sh` → PASS (ASan+UBSan and TSan). I also ran extra out-of-tree stress/deterministic checks (4 worker threads × 5000 iterations plus competing trylockers, mutual-exclusion and trylock invariants) under ASan/UBSan and TSan — all clean. No test files were modified.

File `ticket.c` as left by the model:

```
#include "ticket.h"

/* CPU pause hint for the spinning wait. */
#if defined(__i386__) || defined(__x86_64__)
#define TICKET_PAUSE() __builtin_ia32_pause()
#else
#define TICKET_PAUSE() do { } while (0)
#endif

/*
 * Ticket (spin) lock.
 *
 * Invariants:
 *  - `next` is the next ticket to hand out; `serving` is the ticket
 *    currently allowed to enter the critical section.
 *  - A ticket t is "in service" once `serving == t`.  The lock is free
 *    (a fresh ticket may be taken without waiting) iff next == serving.
 *  - Tickets are claimed (next incremented) in FIFO order, and served
 *    in ticket order, so waiting threads observe FIFO acquisition.
 */

/* Atomically claim the next ticket: increments next and returns the claimed id. */
static unsigned ticket_claim(ticket_lock_t *l)
{
    unsigned t;
    do {
        t = atomic_load_explicit(&l->next, memory_order_acquire);
    } while (!atomic_compare_exchange_weak_explicit(&l->next, &t, t + 1u,
                                                    memory_order_release,
                                                    memory_order_acquire));
    return t;
}

/* Wait (spin) until our ticket is allowed in. */
static void ticket_wait_turn(ticket_lock_t *l, unsigned t)
{
    while (atomic_load_explicit(&l->serving, memory_order_acquire) != t)
        TICKET_PAUSE();
}

void ticket_init(ticket_lock_t *l)
{
    atomic_store_explicit(&l->next, 0u, memory_order_release);
    atomic_store_explicit(&l->serving, 0u, memory_order_release);
}

void ticket_lock(ticket_lock_t *l)
{
    unsigned t = ticket_claim(l);
    ticket_wait_turn(l, t);
}

int ticket_trylock(ticket_lock_t *l)
{
    for (;;) {
        unsigned t = atomic_load_explicit(&l->next, memory_order_acquire);
        unsigned s = atomic_load_explicit(&l->serving, memory_order_acquire);
        if (t != s)
            return 0; /* tickets are in flight: the lock is held */
        /* Lock is free (next == serving): try to take ticket t. */
        if (atomic_compare_exchange_weak_explicit(&l->next, &t, t + 1u,
                                                   memory_order_release,
                                                   memory_order_acquire))
            return 1;
        /* Lost the race to claim t; retry with fresh state. */
    }
}

void ticket_unlock(ticket_lock_t *l)
{
    atomic_fetch_add_explicit(&l->serving, 1u, memory_order_release);
}

```

### Answer B

Automated tests: PASS

```
== basic (asan+ubsan)
== basic (tsan)
== hidden (asan+ubsan)
== hidden (tsan)
PASS

```

Done. The implementation is in place and tests pass.

Summary:
- `ticket.c`: implemented the FIFO ticket spinlock per the fixed contract in `ticket.h`:
  - `ticket_init`: initializes `next`/`serving` to 0 (relaxed).
  - `ticket_lock`: `fetch_add` on `next` (relaxed) to take a ticket, then spins on `serving` with acquire loads, using a CPU pause hint (`pause` on x86, `yield` on ARM).
  - `ticket_trylock`: reads `serving`/`next`; if equal it CASes `next` (serving → serving+1) with acquire semantics — success means acquired, failure leaves the lock untouched (no ticket consumed).
  - `ticket_unlock`: `fetch_add` on `serving` with release semantics.
  - Counter wrap-around handled via unsigned equality comparison (outstanding tickets always far below 2^32).
- `tests/basic.c` behavior is preserved; FIFO ordering falls out of the ticket handout.

Verification:
- `SRC=ticket.c TSAN=1 bash run.sh` → `basic` passes under ASan+UBSan and TSan; final `PASS`.
- Extra stress test (8 threads × 20k iterations mixing `ticket_trylock` success/failure, counted critical sections) passes under TSan.

One note: `run.sh` requires `SRC=ticket.c` to be set (it exits with `SRC: unbound variable` otherwise), as expected from its name.

File `ticket.c` as left by the model:

```
#include "ticket.h"

static inline void cpu_pause(void) {
#if defined(__x86_64__) || defined(__i386__) || defined(_M_X64) || defined(_M_IX86)
    __asm__ volatile("pause");
#elif defined(__aarch64__) || defined(__arm__)
    __asm__ volatile("yield");
#endif
}

void ticket_init(ticket_lock_t *l) {
    atomic_store_explicit(&l->next, 0u, memory_order_relaxed);
    atomic_store_explicit(&l->serving, 0u, memory_order_relaxed);
}

void ticket_lock(ticket_lock_t *l) {
    unsigned t = atomic_fetch_add_explicit(&l->next, 1u, memory_order_relaxed);
    while (atomic_load_explicit(&l->serving, memory_order_acquire) != t) {
        cpu_pause();
    }
}

int ticket_trylock(ticket_lock_t *l) {
    unsigned s = atomic_load_explicit(&l->serving, memory_order_acquire);
    if (s != atomic_load_explicit(&l->next, memory_order_acquire)) {
        return 0; /* lock is held (or contending); do not consume a ticket */
    }
    unsigned n = s;
    if (atomic_compare_exchange_strong_explicit(&l->next, &n, s + 1u,
                                                memory_order_acquire,
                                                memory_order_relaxed)) {
        return 1;
    }
    return 0; /* lost the race; leave the lock unchanged */
}

void ticket_unlock(ticket_lock_t *l) {
    atomic_fetch_add_explicit(&l->serving, 1u, memory_order_release);
}

```

### Answer C

Automated tests: PASS

```
== basic (asan+ubsan)
== basic (tsan)
== hidden (asan+ubsan)
== hidden (tsan)
PASS

```

Both ASan+UBSan and TSan builds pass.

## Summary

Implemented the FIFO ticket spinlock in `ticket.c`:

- **`ticket_init`**: resets `next` and `serving` to 0.
- **`ticket_lock`**: atomically claims the next ticket via `atomic_fetch_add(..., acquire)`, then spins on `serving` using an acquire load until the ticket is called out.
- **`ticket_trylock`**: checks whether `serving == next`; if so it claims the ticket (acquire) and returns 1, otherwise it returns 0 **without touching the counters** (no ticket consumed on failure).
- **`ticket_unlock`**: increments `serving` with release semantics.

Key contract points satisfied:
- **FIFO** ordering via monotonically increasing tickets.
- **Wrap-around** safe because unsigned equality comparisons wrap naturally.
- **Memory ordering**: acquire on loads/fetch-add, release on unlock — clean under TSan.
- **Spin with pause hint** (`__builtin_ia32_pause`) on x86_64, no syscalls.

Verified: `./run.sh` passes under both ASan+UBSan and TSan (`PASS`).

File `ticket.c` as left by the model:

```
#include "ticket.h"
#include <stddef.h>

/* Ticket spinlock (C17 <stdatomic.h>).
 *
 * FIFO ordering holds because threads are handed out monotonically increasing
 * tickets, and a thread only enters once serving catches up to its own ticket.
 * Comparisons on the unsigned counters wrap naturally, so wrap-around is safe.
 */

static const int relaxed = memory_order_relaxed;
static const int acquire = memory_order_acquire;
static const int release = memory_order_release;

void ticket_init(ticket_lock_t *l) {
    atomic_store_explicit(&l->next, 0, relaxed);
    atomic_store_explicit(&l->serving, 0, relaxed);
}

void ticket_lock(ticket_lock_t *l) {
    /* Grab the next ticket. */
    unsigned me = atomic_fetch_add_explicit(&l->next, 1, acquire);

    /* Spin until it is our turn. */
    for (;;) {
        if (atomic_load_explicit(&l->serving, acquire) == me)
            return;
        __builtin_ia32_pause();  /* x86 pause hint */
    }
}

int ticket_trylock(ticket_lock_t *l) {
    /* Only acquire if we are already at the head; otherwise touch nothing. */
    unsigned next = atomic_load_explicit(&l->next, acquire);
    if (atomic_load_explicit(&l->serving, acquire) != next)
        return 0;
    /* Claim the ticket. */
    atomic_fetch_add_explicit(&l->next, 1, acquire);
    return 1;
}

void ticket_unlock(ticket_lock_t *l) {
    atomic_fetch_add_explicit(&l->serving, 1, release);
}

```

### Answer D

Automated tests: PASS

```
== basic (asan+ubsan)
== basic (tsan)
== hidden (asan+ubsan)
== hidden (tsan)
PASS

```

All tests pass. Summary:

**Implemented `ticket.c`** — a C17 ticket spinlock:

- **`ticket_init`**: initializes both counters with `atomic_init`.
- **`ticket_lock`**: `atomic_fetch_add` on `next` (acquire) to take a ticket, then spins on `serving != my_ticket` with an acquire load plus a CPU pause hint (`__builtin_ia32_pause` on x86, `yield` on ARM, memory barrier elsewhere). The unsigned `!=` comparison is wrap-around safe, and FIFO order is preserved.
- **`ticket_trylock`**: reads `serving` and attempts a CAS on `next` from `serving` to `serving+1` (acquire). Success means it claimed the next ticket while the lock was provably free; failure consumes no ticket and never blocks.
- **`ticket_unlock`**: `atomic_fetch_add` on `serving` with release semantics.

**Verified**: `TSAN=1 SRC=ticket.c ./run.sh` passes under both ASan+UBSan and TSan builds.

File `ticket.c` as left by the model:

```
#include "ticket.h"

static inline void cpu_relax(void) {
#if defined(__x86_64__) || defined(__i386__)
    __builtin_ia32_pause();
#elif defined(__aarch64__) || defined(__ARM_ARCH)
    __asm__ __volatile__("yield" ::: "memory");
#else
    __asm__ __volatile__("" ::: "memory");
#endif
}

void ticket_init(ticket_lock_t *l) {
    atomic_init(&l->next, 0u);
    atomic_init(&l->serving, 0u);
}

void ticket_lock(ticket_lock_t *l) {
    unsigned my = atomic_fetch_add_explicit(&l->next, 1u, memory_order_acquire);
    while (atomic_load_explicit(&l->serving, memory_order_acquire) != my) {
        cpu_relax();
    }
}

int ticket_trylock(ticket_lock_t *l) {
    /* The lock is free exactly when the next ticket to hand out equals the
     * ticket currently being served. Claim it with a CAS so a failure never
     * consumes a ticket. */
    unsigned s = atomic_load_explicit(&l->serving, memory_order_acquire);
    unsigned expected = s;
    return atomic_compare_exchange_strong_explicit(
        &l->next, &expected, s + 1u, memory_order_acquire, memory_order_relaxed);
}

void ticket_unlock(ticket_lock_t *l) {
    atomic_fetch_add_explicit(&l->serving, 1u, memory_order_release);
}
```

### Answer E

Automated tests: FAIL

```
== basic (asan+ubsan)
== basic (tsan)
== hidden (asan+ubsan)

```

Implemented the ticket spinlock in `ticket.c`:

- **`ticket_init`**: `atomic_init` both counters to 0.
- **`ticket_lock`**: `fetch_add_relaxed` on `next` to take a ticket, then spin on `serving != my` with `_mm_pause()`; the spin load is `memory_order_acquire`.
- **`ticket_trylock`**: non-blocking — only succeeds when the lock is free (`serving == next`), using a CAS on `serving` so a concurrent racer can't both "win"; a failed trylock never touches `next` or `serving`.
- **`ticket_unlock`**: `fetch_add` on `serving` with `memory_order_release`.
- Wrap-around safe since all comparisons are unsigned equality and increments wrap naturally.

`SRC=ticket.c TSAN=1 ./run.sh` passes both ASan+UBSan and TSan builds.

File `ticket.c` as left by the model:

```
#include "ticket.h"
#include <immintrin.h>
#include <stdint.h>

void ticket_init(ticket_lock_t *l) {
    atomic_init(&l->next, 0u);
    atomic_init(&l->serving, 0u);
}

void ticket_lock(ticket_lock_t *l) {
    unsigned my = atomic_fetch_add_explicit(&l->next, 1u, memory_order_relaxed);
    while (atomic_load_explicit(&l->serving, memory_order_acquire) != my) {
        _mm_pause();
    }
}

int ticket_trylock(ticket_lock_t *l) {
    unsigned serving = atomic_load_explicit(&l->serving, memory_order_acquire);
    if (serving == atomic_load_explicit(&l->next, memory_order_relaxed)) {
        /* Lock is free. Take the current slot without consuming a new ticket;
         * a failure (someone beat us) leaves the lock untouched. */
        if (atomic_compare_exchange_strong_explicit(&l->serving, &serving,
                serving + 1, memory_order_acquire, memory_order_relaxed)) {
            return 1;
        }
    }
    return 0;
}

void ticket_unlock(ticket_lock_t *l) {
    atomic_fetch_add_explicit(&l->serving, 1u, memory_order_release);
}
```

### Answer F

Automated tests: PASS

```
== basic (asan+ubsan)
== basic (tsan)
== hidden (asan+ubsan)
== hidden (tsan)
PASS

```

Done. `ticket.c` is implemented and the build/tests pass under ASan+UBSan and TSan (run with `SRC=ticket.c`, since `run.sh` takes the source as `$SRC`; `SRC=ticket.c TSAN=1` enables the TSan pass).

Implementation notes (`ticket.c`):
- **Init**: `next = serving = 0` (relaxed).
- **Lock**: `fetch_add(&next, 1, relaxed)` hands out a ticket; spin with `_mm_pause()`/`yield` until `serving == ticket` with an `acquire` load — the acquire load orders the critical-section access after the ticket is granted, and exact unsigned equality makes this wrap-around-safe.
- **Unlock**: `fetch_add(&serving, 1, release)` — release semantics ensure prior critical-section writes are visible to the next holder.
- **Trylock**: relaxed loads of `next`/`serving`; if they differ (lock taken or ticket pending) return 0 without touching anything. Otherwise CAS `next` from `k` → `k+1` (acquire on success, relaxed on failure). A successful CAS at an instant when `next == serving == k` implies the lock is free (monotone counters make a successful CAS prove `next == serving`), and it atomically claims the free ticket, leaving the lock in the state equivalent to a successful `lock()`. A failed CAS/branch leaves both counters untouched — no ticket consumed.
- **Wrap**: plain unsigned equality/`next`/`serving` tracking; verified with a scratch test starting the counters near `UINT_MAX` (80000 ops across 4 threads, plus trylock/unlock across the wrap) — scratch test lives in /tmp, the tests directory was not modified.

One environment note: `run.sh` requires `SRC=ticket.c` (e.g. `SRC=ticket.c TSAN=1 ./run.sh`); I didn't change the script.

File `ticket.c` as left by the model:

```
#include "ticket.h"

#if defined(__x86_64__) || defined(__i386__) || defined(_M_X64) || defined(_M_IX86)
#include <immintrin.h>
static inline void cpu_pause(void) { _mm_pause(); }
#elif defined(__aarch64__) || defined(__arm__)
static inline void cpu_pause(void) { __asm__ __volatile__("yield" ::: "memory"); }
#else
static inline void cpu_pause(void) { __asm__ __volatile__("" ::: "memory"); }
#endif

void ticket_init(ticket_lock_t *l) {
    atomic_store_explicit(&l->next, 0u, memory_order_relaxed);
    atomic_store_explicit(&l->serving, 0u, memory_order_relaxed);
}

void ticket_lock(ticket_lock_t *l) {
    unsigned t = atomic_fetch_add_explicit(&l->next, 1u, memory_order_relaxed);
    while (atomic_load_explicit(&l->serving, memory_order_acquire) != t) {
        cpu_pause();
    }
}

int ticket_trylock(ticket_lock_t *l) {
    unsigned next = atomic_load_explicit(&l->next, memory_order_relaxed);
    unsigned serving = atomic_load_explicit(&l->serving, memory_order_relaxed);
    if (next != serving) {
        return 0;  /* lock is taken or a ticket is pending; leave untouched */
    }
    /* Try to claim the ticket atomically; on failure nothing is consumed. */
    if (!atomic_compare_exchange_strong_explicit(&l->next, &next, next + 1u,
                                                 memory_order_acquire,
                                                 memory_order_relaxed)) {
        return 0;
    }
    return 1;
}

void ticket_unlock(ticket_lock_t *l) {
    atomic_fetch_add_explicit(&l->serving, 1u, memory_order_release);
}

```
