/* Ticket spinlock (C17 <stdatomic.h>). FIXED header: implement ticket.c.
 *
 * Contract:
 * - FIFO: threads acquire in the order they took a ticket.
 * - ticket_trylock returns 1 if it acquired the lock, 0 otherwise, and never blocks. A failed trylock must
 *   leave the lock exactly as it was (it must not consume a ticket).
 * - Correct across counter wrap-around (the counters are unsigned and may overflow).
 * - Memory ordering: acquiring has acquire semantics, releasing has release semantics. Clean under TSan.
 * - Waiting spins with a CPU pause hint; no syscalls, no pthread mutexes.
 */
#pragma once
#include <stdatomic.h>

typedef struct {
    _Atomic unsigned next;     /* next ticket to hand out */
    _Atomic unsigned serving;  /* ticket currently allowed in */
} ticket_lock_t;

void ticket_init(ticket_lock_t *l);
void ticket_lock(ticket_lock_t *l);
int ticket_trylock(ticket_lock_t *l);
void ticket_unlock(ticket_lock_t *l);
