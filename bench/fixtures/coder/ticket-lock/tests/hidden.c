#define _POSIX_C_SOURCE 200809L
#include "ticket.h"
#include "check.h"
#include <limits.h>
#include <pthread.h>
#include <stdatomic.h>
#include <time.h>

static ticket_lock_t lock;
static atomic_int stage;

static void *holder(void *arg) {
    (void)arg;
    ticket_lock(&lock);
    atomic_store(&stage, 1);
    while (atomic_load(&stage) != 2) {}
    ticket_unlock(&lock);
    return NULL;
}

static void *locker(void *arg) {
    (void)arg;
    ticket_lock(&lock); /* hangs forever if failed trylocks consumed tickets */
    ticket_unlock(&lock);
    atomic_store(&stage, 3);
    return NULL;
}

int main(void) {
    ticket_init(&lock);
    pthread_t h, l;
    pthread_create(&h, NULL, holder, NULL);
    while (atomic_load(&stage) != 1) {}
    for (int i = 0; i < 1000; i++) CHECK(ticket_trylock(&lock) == 0);
    atomic_store(&stage, 2);
    pthread_join(h, NULL);
    pthread_create(&l, NULL, locker, NULL);
    struct timespec t0, t1;
    clock_gettime(CLOCK_MONOTONIC, &t0);
    while (atomic_load(&stage) != 3) {
        clock_gettime(CLOCK_MONOTONIC, &t1);
        CHECK(t1.tv_sec - t0.tv_sec < 10); /* lock() must succeed after failed trylocks */
    }
    pthread_join(l, NULL);

    /* wrap-around */
    atomic_store(&lock.next, UINT_MAX - 3);
    atomic_store(&lock.serving, UINT_MAX - 3);
    for (int i = 0; i < 10; i++) {
        ticket_lock(&lock);
        CHECK(ticket_trylock(&lock) == 0);
        ticket_unlock(&lock);
        CHECK(ticket_trylock(&lock) == 1);
        ticket_unlock(&lock);
    }
    return 0;
}
