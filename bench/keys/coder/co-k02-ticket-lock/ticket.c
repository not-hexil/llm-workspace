#include "ticket.h"

static inline void cpu_relax(void) { __builtin_ia32_pause(); }

void ticket_init(ticket_lock_t *l) {
    atomic_init(&l->next, 0);
    atomic_init(&l->serving, 0);
}

void ticket_lock(ticket_lock_t *l) {
    unsigned me = atomic_fetch_add_explicit(&l->next, 1, memory_order_relaxed);
    while (atomic_load_explicit(&l->serving, memory_order_acquire) != me) cpu_relax();
}

int ticket_trylock(ticket_lock_t *l) {
    unsigned s = atomic_load_explicit(&l->serving, memory_order_relaxed);
    unsigned expect = s;
    /* only take a ticket if it would be served immediately */
    return atomic_compare_exchange_strong_explicit(&l->next, &expect, s + 1, memory_order_acquire, memory_order_relaxed);
}

void ticket_unlock(ticket_lock_t *l) {
    unsigned s = atomic_load_explicit(&l->serving, memory_order_relaxed);
    atomic_store_explicit(&l->serving, s + 1, memory_order_release);
}
