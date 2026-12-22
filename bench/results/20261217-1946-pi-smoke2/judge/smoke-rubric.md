# Task smoke-rubric

## Prompt

In 3 bullets, explain why a ticket spinlock is fairer than a test-and-set spinlock.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Mentions FIFO ordering of waiters via next/serving counters
2. Mentions that test-and-set lets a waiter starve
3. No incorrect claims

## Answers

### Answer A

- **Queue‑like waiting order**: In a ticket spinlock each thread receives a unique, increasing ticket number and then spins only until its ticket becomes the current turn. This guarantees that threads are serviced in the exact order they requested the lock, preventing starvation and giving each thread a predictable position in line.

- **No re‑tries for others**: A test‑and‑set spinlock continually attempts to acquire the lock by writing to the same memory location. A thread that misses the test can keep spinning forever while others repeatedly try, causing high contention and potential priority inversion. The ticket system eliminates this by allowing each thread to spin on its own simple comparison, avoiding repeated writes and reducing unfairness.

- **Reduced contention and cache coherency traffic**: Because each thread only reads its own ticket and the global counter, the hardware cache lines are less frequently invalidated. Test‑and‑set causes all waiting threads to constantly ping the same lock variable, leading to heavy bus traffic and cache thrashing, which can bias lock acquisition toward threads that happen to hit the cache first. The ticket lock’s orderly progression distributes access more evenly.
