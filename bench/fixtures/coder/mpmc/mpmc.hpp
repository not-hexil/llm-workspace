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
