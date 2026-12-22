# Task smoke-rubric

## Prompt

In 3 bullets, explain why a ticket spinlock is fairer than a test-and-set spinlock.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Mentions FIFO ordering of waiters via next/serving counters
2. Mentions that test-and-set lets a waiter starve
3. No incorrect claims

## Answers

### Answer A

- **First‑in‑first‑out order:**  
  A ticket spinlock uses a “next‑ticket” counter that each thread increments atomically, then a “now‑serving” counter that indicates whose turn it is. Because the ticket numbers are assigned sequentially, threads acquire the lock strictly in the order they requested it, eliminating the possibility that a late‑arriving thread is repeatedly pre‑empted by an already‑waiting one.

- **No starvation of any thread:**  
  With a test‑and‑set spinlock, a thread that repeatedly attempts the atomic test may keep spinning while other threads get the lock; the busy‑waiting thread can be effectively starved if the lock is constantly contended. The ticket mechanism guarantees that every thread will eventually have its ticket number equal to the “now‑serving” counter and will acquire the lock, so no thread can be perpetually denied progress.

- **Predictable waiting time and load balancing:**  
  Because each thread knows its exact position in the queue, it can estimate how long it must wait (e.g., by checking the distance between its ticket and the serving counter). This predictability allows better load distribution and prevents one thread from monopolizing the critical section, a problem that can occur with the random back‑off or busy‑spin nature of test‑and‑set spinlocks.

### Answer B

- **FIFO by construction.** A ticket lock hands out a monotonically increasing "now serving" number and gives each arriving thread a unique "ticket"; a thread waits until `now_serving == my_ticket`. So service order exactly matches arrival order, whereas test-and-set's winner is determined by an arbitrary race (scheduler timing, cache state, interrupts).

- **Bounded waiting / no starvation.** With a ticket lock, a waiter is guaranteed to be served after at most the *N−1* tickets ahead of it. Under test-and-set, a thread can be repeatedly beaten out by "bargers" — threads arriving later that grab the lock between the moment you observe it free and the moment you set it — so an unlucky thread may spin forever (the reason test-and-set needs extra machinery like MCS queues to be fair).

- **Deterministic, cache-friendly handoff.** Because the lock passes predictably from the releaser to the next ticket holder, the lock's cache line is typically transferred directly to exactly one waiting core. Test-and-set triggers a thundering herd of all spinners contending for the same line, which both wastes memory bandwidth and randomizes who wins — reinforcing the starvation problem rather than avoiding it.

### Answer C

Here are three reasons why a ticket spinlock is fairer than a test-and-set spinlock:

*   **First-Come, First-Served (FCFS) Ordering:** Ticket spinlocks function like a deli counter where each thread takes a numbered ticket; the lock is granted strictly in the order that threads arrived, whereas test-and-set is a "free-for-all" race where the winner is determined by hardware speed.
*   **Elimination of Starvation:** In a test-and-set lock, a "lucky" thread could repeatedly grab the lock while another thread is bypassed indefinitely; a ticket lock prevents this because a thread's position in the queue is fixed the moment it acquires its ticket.
*   **Predictable Wait Times:** Because every thread has a guaranteed position in the sequence, a thread's maximum wait time is bounded by the number of threads ahead of it, rather than being subject to the random and unpredictable outcome of a memory-access race.
