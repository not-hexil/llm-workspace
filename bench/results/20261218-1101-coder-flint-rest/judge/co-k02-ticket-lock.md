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
