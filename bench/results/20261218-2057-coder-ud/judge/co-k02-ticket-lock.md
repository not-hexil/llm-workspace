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
