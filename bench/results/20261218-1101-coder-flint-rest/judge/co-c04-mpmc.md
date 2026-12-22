# Task co-c04-mpmc

## Prompt

Implement the bounded lock-free MPMC queue in mpmc.hpp (header-only, C++20). The contract is in the header
comment. Keep the public API; add members as needed. ./run.sh builds tests/*.cpp with ASan+UBSan and TSan.

Files given to the model (read them under bench/): fixtures/coder/mpmc/mpmc.hpp, fixtures/coder/mpmc/tests/basic.cpp

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Per-slot sequence numbers (Vyukov) or equivalent; works for non-power-of-two capacity
2. Acquire/release on slot sequence; relaxed CAS on indices with justification
3. Cache-line separation of head/tail/slots; construction/destruction of T in raw storage is correct

## Answers

### Answer A

Automated tests: FAIL

```
no changed file and no fenced code block in answer
```

I'll start by exploring the project structure and understanding the task.

File `mpmc.hpp` as left by the model:

```
// Bounded lock-free multi-producer multi-consumer queue. Header-only, C++20.
//
// Contract:
// - `MpmcQueue<T>(capacity)`: capacity >= 1, any value (not necessarily a power of two). Holds at most
//   `capacity` items. T may be move-only (e.g. std::unique_ptr) and non-default-constructible.
// - `try_push(v)` returns false if full (v is left unchanged then); `try_pop(out)` returns false if empty.
// - Linearizable FIFO: in particular, items pushed by one producer are popped in that producer's order.
// - Lock-free: no std::mutex, no spin locks, no condition variables. Correct under ThreadSanitizer.
// - The destructor destroys items still in the queue.
#pragma once
#include <cstddef>

template <class T>
class MpmcQueue {
public:
    explicit MpmcQueue(std::size_t capacity);
    ~MpmcQueue();
    MpmcQueue(const MpmcQueue&) = delete;
    MpmcQueue& operator=(const MpmcQueue&) = delete;

    bool try_push(T&& v);
    bool try_push(const T& v);
    bool try_pop(T& out);
    std::size_t capacity() const;
};

```
