#include "ticket.h"
#include "check.h"
#include <pthread.h>

static ticket_lock_t lock;
static long counter;

static void *worker(void *arg) {
    (void)arg;
    for (int i = 0; i < 100000; i++) {
        ticket_lock(&lock);
        counter++;
        ticket_unlock(&lock);
    }
    return NULL;
}

int main(void) {
    ticket_init(&lock);
    pthread_t t[4];
    for (int i = 0; i < 4; i++) pthread_create(&t[i], NULL, worker, NULL);
    for (int i = 0; i < 4; i++) pthread_join(t[i], NULL);
    CHECK(counter == 400000);
    CHECK(ticket_trylock(&lock) == 1);
    CHECK(ticket_trylock(&lock) == 0);
    ticket_unlock(&lock);
    return 0;
}
