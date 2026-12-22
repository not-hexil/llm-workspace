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

### Answer B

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

### Answer C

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
