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

Done. Implemented the ticket spinlock in `ticket.c`:

- **`ticket_lock`**: `fetch_add` on `next` (acquire) takes a ticket, then spins on `serving` with a CPU pause hint (`__builtin_ia32_pause` on x86, `yield` on ARM, no-op fallback). Unsigned arithmetic handles counter wrap-around naturally.
- **`ticket_trylock`**: reads `next`/`serving`, and only if the lock is free attempts a CAS on `next`. A failed CAS returns 0 without consuming a ticket (CAS failure leaves the value untouched), satisfying the "must not consume a ticket" rule even under concurrent contention.
- **`ticket_unlock`**: `fetch_add` on `serving` with release semantics.
- `ticket_init` atomically zeroes both counters.

All tests pass under both ASan+UBSan and TSan (`TSAN=1 ./run.sh` → PASS).

File `ticket.c` as left by the model:

```
#include "ticket.h"

static inline void cpu_relax(void) {
#if defined(__x86_64__) || defined(__i386__)
    __builtin_ia32_pause();
#elif defined(__aarch64__) || defined(__arm__)
    __asm__ __volatile__("yield" ::: "memory");
#else
    /* Fallback: give the compiler a scheduling point; nothing portable in C17. */
#endif
}

void ticket_init(ticket_lock_t *l) {
    atomic_init(&l->next, 0u);
    atomic_init(&l->serving, 0u);
}

void ticket_lock(ticket_lock_t *l) {
    /* Take the next ticket. Unsigned arithmetic wraps, so the counter
     * overflow is handled naturally by the equality comparison below. */
    unsigned my = atomic_fetch_add_explicit(&l->next, 1u, memory_order_acquire);
    while (atomic_load_explicit(&l->serving, memory_order_acquire) != my) {
        cpu_relax();
    }
}

int ticket_trylock(ticket_lock_t *l) {
    /* Only attempt to take a ticket if nobody is currently being served.
     * The CAS guarantees a failed attempt never consumes a ticket. */
    unsigned next = atomic_load_explicit(&l->next, memory_order_relaxed);
    unsigned serving = atomic_load_explicit(&l->serving, memory_order_relaxed);
    if (next != serving) {
        return 0;
    }
    if (!atomic_compare_exchange_strong_explicit(&l->next, &next, next + 1u,
                                                 memory_order_acquire,
                                                 memory_order_relaxed)) {
        return 0; /* Someone else took the ticket; we consumed nothing. */
    }
    /* We hold ticket `next` (the value before the bump), which equals
     * `serving`, so we are in the critical section immediately. */
    return 1;
}

void ticket_unlock(ticket_lock_t *l) {
    atomic_fetch_add_explicit(&l->serving, 1u, memory_order_release);
}
```
