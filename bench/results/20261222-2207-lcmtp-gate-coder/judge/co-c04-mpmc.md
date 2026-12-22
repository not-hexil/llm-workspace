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

Automated tests: PASS

```
== basic (asan+ubsan)
== basic (tsan)
== hidden (asan+ubsan)
== hidden (tsan)
PASS

```

Done. I implemented the bounded lock-free MPMC queue in `/work/mpmc.hpp` (public API preserved, only private members added).

## Approach
A Vyukov-style bounded MPMC queue using two monotonic cursors (`enqueue_pos_`, `dequeue_pos_`) and a per-slot atomic sequence number. Slots are indexed by `position % capacity`, so **any** capacity works (not just powers of two).

**Key design choice — even/odd sequence encoding.** Each slot's `seq` encodes its state for logical position `p`:
- `seq == 2*p` → empty, ready for a producer to fill position `p`
- `seq == 2*p + 1` → filled with data for `p`, ready to pop

A naive `pos`/`pos+1` encoding aliases "filled at `p-1`" with "empty at `p`" when `capacity == 1`, letting a producer overwrite an unconsumed item. The odd/even split makes those states provably distinct, so capacity 1 is correct.

**Correctness properties:**
- **Linearizable FIFO:** position assignment via CAS on `enqueue_pos_` totally orders pushes; pops consume strictly in position order, so a single producer's items pop in that producer's order.
- **Lock-free:** only atomics + CAS retry loops — no mutex, spinlock, or condition variable. Monotonic counters + per-slot sequence make it ABA-free.
- **Move-only / non-default-constructible `T`:** raw `std::byte` storage with placement-new on push and explicit `~T()` on pop; `T` is never default-constructed. `try_pop` uses move-assignment when available, else falls back to destroy-and-reconstruct (supports move-constructible-but-not-assignable types too).
- **Destructor** destroys the items still in the queue (`[dequeue_pos, enqueue_pos)`).

## Verification
- `./run.sh` (ASan+UBSan): **PASS**
- `TSAN=1 ./run.sh`: **PASS** (repeated multiple times — stable under the 4-producer/4-consumer, 200k-item contention test)
- No compiler warnings under `-Wall -Wextra`
- Additional throwaway checks (outside `tests/`, since tests can't be modified) confirmed capacity-1, non-power-of-two capacity, and move-only non-assignable types under both sanitizers.

`tests/` and `run.sh` were left untouched.

File `mpmc.hpp` as left by the model:

```
// Bounded lock-free multi-producer multi-consumer FIFO queue.
//
// Contract:
// - MpmcQueue<T>(capacity): capacity >= 1, any value (not necessarily a power of two).
//   Holds at most `capacity` items. T may be move-only (e.g. std::unique_ptr)
//   and non-default-constructible.
// - try_push(v) returns false if full (v left unchanged); try_pop(out) false if empty.
// - Linearizable FIFO; items pushed by one producer are popped in that producer's order.
// - Lock-free: no std::mutex, no spin locks, no condition variables. TSan-clean.
// - Destructor destroys items still in the queue.
#pragma once

#include <atomic>
#include <cstddef>
#include <cstdint>
#include <new>
#include <type_traits>
#include <utility>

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

private:
    // One slot. `seq` encodes the slot's state for the current "logical position"
    // p (the global push/pop cursor value modulo capacity):
    //   seq == 2*p       -> empty, ready for a producer to fill position p
    //   seq == 2*p + 1   -> filled with data for position p, ready to be popped
    // Using even/odd encoding keeps "filled at p-1" (2*(p-1)+1 = 2p-1) distinct from
    // "empty at p" (2p), which a naive pos/pos+1 encoding conflates when capacity==1.
    struct Cell {
        std::atomic<std::uint64_t> seq;
        alignas(alignof(T)) std::byte storage[sizeof(T)];
    };

    static T* data_of(Cell& c) {
        return reinterpret_cast<T*>(static_cast<void*>(c.storage));
    }
    static const T* data_of(const Cell& c) {
        return reinterpret_cast<const T*>(static_cast<const void*>(c.storage));
    }

    std::size_t capacity_;
    Cell* cells_;
    alignas(64) std::atomic<std::uint64_t> enqueue_pos_;
    alignas(64) std::atomic<std::uint64_t> dequeue_pos_;
};

template <class T>
MpmcQueue<T>::MpmcQueue(std::size_t capacity)
    : capacity_(capacity),
      enqueue_pos_(0),
      dequeue_pos_(0) {
    cells_ = new Cell[capacity_];
    for (std::size_t i = 0; i < capacity_; ++i) {
        cells_[i].seq.store(static_cast<std::uint64_t>(i) * 2, std::memory_order_relaxed);
    }
}

template <class T>
MpmcQueue<T>::~MpmcQueue() {
    // Quiescent: destroy every item still held in the queue. Positions in
    // [dequeue_pos, enqueue_pos) are exactly the filled, not-yet-popped slots.
    const std::uint64_t begin = dequeue_pos_.load(std::memory_order_relaxed);
    const std::uint64_t end = enqueue_pos_.load(std::memory_order_relaxed);
    for (std::uint64_t p = begin; p < end; ++p) {
        Cell& c = cells_[static_cast<std::size_t>(p % capacity_)];
        data_of(c)->~T();
    }
    delete[] cells_;
}

template <class T>
bool MpmcQueue<T>::try_push(T&& v) {
    std::uint64_t pos = enqueue_pos_.load(std::memory_order_relaxed);
    for (;;) {
        Cell& c = cells_[static_cast<std::size_t>(pos % capacity_)];
        const std::uint64_t seq = c.seq.load(std::memory_order_acquire);
        const std::uint64_t want = pos * 2; // "empty for position pos"
        if (seq == want) {
            if (enqueue_pos_.compare_exchange_weak(
                    pos, pos + 1, std::memory_order_acquire, std::memory_order_relaxed)) {
                // Reserved position `pos`; no other producer can use this slot now.
                new (static_cast<void*>(c.storage)) T(std::move(v));
                c.seq.store(pos * 2 + 1, std::memory_order_release);
                return true;
            }
            // Lost the race: `pos` was refreshed by the CAS; retry.
        } else if (seq < want) {
            return false; // full
        } else {
            // Stale `pos`; reload the cursor.
            pos = enqueue_pos_.load(std::memory_order_relaxed);
        }
    }
}

template <class T>
bool MpmcQueue<T>::try_push(const T& v) {
    std::uint64_t pos = enqueue_pos_.load(std::memory_order_relaxed);
    for (;;) {
        Cell& c = cells_[static_cast<std::size_t>(pos % capacity_)];
        const std::uint64_t seq = c.seq.load(std::memory_order_acquire);
        const std::uint64_t want = pos * 2;
        if (seq == want) {
            if (enqueue_pos_.compare_exchange_weak(
                    pos, pos + 1, std::memory_order_acquire, std::memory_order_relaxed)) {
                new (static_cast<void*>(c.storage)) T(v);
                c.seq.store(pos * 2 + 1, std::memory_order_release);
                return true;
            }
        } else if (seq < want) {
            return false; // full
        } else {
            pos = enqueue_pos_.load(std::memory_order_relaxed);
        }
    }
}

template <class T>
bool MpmcQueue<T>::try_pop(T& out) {
    std::uint64_t pos = dequeue_pos_.load(std::memory_order_relaxed);
    for (;;) {
        Cell& c = cells_[static_cast<std::size_t>(pos % capacity_)];
        const std::uint64_t seq = c.seq.load(std::memory_order_acquire);
        const std::uint64_t want = pos * 2 + 1; // "filled for position pos"
        if (seq == want) {
            if (dequeue_pos_.compare_exchange_weak(
                    pos, pos + 1, std::memory_order_acquire, std::memory_order_relaxed)) {
                // Reserved position `pos`; only we consume this slot.
                T* p = data_of(c);
                // Deliver the value into `out`. Prefer move-assignment; for
                // move-constructible-but-not-move-assignable types, end `out`'s
                // lifetime and reconstruct it in place.
                if constexpr (std::is_move_assignable_v<T>) {
                    out = std::move(*p);
                } else {
                    out.~T();
                    new (static_cast<void*>(&out)) T(std::move(*p));
                }
                p->~T();
                // Slot becomes empty for the next round: position pos + capacity.
                c.seq.store((pos + capacity_) * 2, std::memory_order_release);
                return true;
            }
        } else if (seq < want) {
            return false; // empty
        } else {
            pos = dequeue_pos_.load(std::memory_order_relaxed);
        }
    }
}

template <class T>
std::size_t MpmcQueue<T>::capacity() const {
    return capacity_;
}

```
