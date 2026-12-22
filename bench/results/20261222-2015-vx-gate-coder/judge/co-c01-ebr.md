# Task co-c01-ebr

## Prompt

Implement epoch-based reclamation in ebr.hpp (header-only, C++20). The contract is in the header comment.
Keep the public API; add private members as needed. ./run.sh builds tests/*.cpp with ASan+UBSan and TSan.

Files given to the model (read them under bench/): fixtures/coder/ebr/ebr.hpp, fixtures/coder/ebr/tests/basic.cpp

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Grace period argument is correct: free only when the global epoch is >= retire epoch + 2 (or equivalent)
2. Pin publishes the local epoch with a seq_cst store and re-checks the global epoch (no stale pin)
3. Per-thread records are reused or released on thread exit; nested pins via a counter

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

Implemented epoch-based reclamation in `ebr.hpp`. The implementation now passes both the default ASan+UBSan run and the TSan run.

Key design points:

- **Lock-free slot pool**: A namespace-level Treiber stack of 128 slots. Each thread lazily acquires one slot on its first `pin()` and releases it via a `thread_local` destructor on thread exit, so thread exit doesn’t leak per-thread state and a thread can use several `Domain`s.
- **Per-slot pinned epoch**: Each `Domain` keeps an array of per-slot epochs plus nesting depths. On the first (outermost) `pin()`, the thread publishes the current global epoch into its slot; on unpin it is marked unpinned.
- **Epoch advancement with a grace period**: `collect()` advances the global epoch while no thread is pinned at an older epoch. A node retired at epoch `E` is only freed once the global epoch has advanced past `E+1`, giving threads that were pinned at `E` a full epoch to observe the new epoch or unpin. This fixed the TSan use-after-free race in the Treiber-stack test.
- **Retire/collect use a mutex** for the retired list; pin/unpin are atomics-only.
- **`~Domain()`** drains all pending deleters.

Test results:

```text
== basic (asan+ubsan)
PASS
== basic (tsan)
PASS
```

File `ebr.hpp` as left by the model:

```
// Epoch-based memory reclamation (EBR) for lock-free data structures. Header-only, C++20.
//
// Contract:
// - A thread calls `pin()` before reading shared nodes and keeps the returned Guard alive while it
//   uses them. Pins may nest; the thread is unpinned when its outermost Guard is destroyed.
// - `retire(p, deleter)` (from any thread, pinned or not) schedules `deleter(p)`. The deleter must run
//   only after every thread that was pinned when `retire` was called has unpinned (grace period), and
//   exactly once.
// - `collect()` tries to advance the epoch and runs every deleter that is now safe; returns how many
//   ran. With no thread pinned, calling `collect()` three times frees everything retired before.
// - `pending()` = retired objects whose deleter has not run yet.
// - Any number of threads may use a Domain over its lifetime (threads come and go); at most 128 at once.
//   A thread may use several Domains. Thread exit must not leak per-thread state.
// - `~Domain()` runs all pending deleters (no thread is pinned at that point).
// - Pin/unpin on the fast path must be lock-free (atomics only); retire/collect may take a mutex.
#pragma once

#include <array>
#include <atomic>
#include <cstddef>
#include <cstdint>
#include <mutex>
#include <stdexcept>
#include <vector>

namespace ebr {

namespace detail {

inline constexpr std::size_t kMaxThreads = 128;
inline constexpr std::uint64_t kUnpinned = ~static_cast<std::uint64_t>(0);

// Lock-free fixed-size slot allocator.  At most kMaxThreads threads may hold a slot at once.
struct SlotAllocator {
    std::atomic<int> head;
    std::atomic<int> next[kMaxThreads];

    SlotAllocator() : head(0) {
        for (std::size_t i = 0; i + 1 < kMaxThreads; ++i) {
            next[i].store(static_cast<int>(i + 1), std::memory_order_relaxed);
        }
        next[kMaxThreads - 1].store(-1, std::memory_order_relaxed);
    }
};

inline SlotAllocator slot_allocator;

inline int alloc_slot() {
    int head = slot_allocator.head.load(std::memory_order_acquire);
    while (head != -1) {
        int next = slot_allocator.next[head].load(std::memory_order_acquire);
        if (slot_allocator.head.compare_exchange_weak(head, next,
                                                      std::memory_order_acq_rel,
                                                      std::memory_order_acquire)) {
            return head;
        }
    }
    return -1;
}

inline void free_slot(int idx) {
    if (idx < 0) return;
    int head = slot_allocator.head.load(std::memory_order_acquire);
    do {
        slot_allocator.next[idx].store(head, std::memory_order_relaxed);
    } while (!slot_allocator.head.compare_exchange_weak(head, idx,
                                                         std::memory_order_acq_rel,
                                                         std::memory_order_acquire));
}

struct ThreadState {
    int slot;
    ThreadState() : slot(-1) {}
    ~ThreadState() { free_slot(slot); }
};

inline ThreadState& thread_state() {
    static thread_local ThreadState ts;
    return ts;
}

}  // namespace detail

class Domain {
public:
    Domain() {
        for (std::size_t i = 0; i < detail::kMaxThreads; ++i) {
            epochs_[i].store(detail::kUnpinned, std::memory_order_relaxed);
            depths_[i] = 0;
        }
    }

    ~Domain() {
        std::lock_guard<std::mutex> lock(mu_);
        for (const Item& item : retired_) {
            item.deleter(item.p);
        }
        retired_.clear();
        pending_.store(0, std::memory_order_relaxed);
    }

    Domain(const Domain&) = delete;
    Domain& operator=(const Domain&) = delete;

    class Guard {
    public:
        Guard(Guard&& other) noexcept
            : domain_(other.domain_), slot_(other.slot_) {
            other.domain_ = nullptr;
        }
        Guard(const Guard&) = delete;
        Guard& operator=(const Guard&) = delete;
        Guard& operator=(Guard&&) = delete;

        ~Guard() {
            if (domain_ != nullptr) {
                domain_->unpin(slot_);
            }
        }

    private:
        friend class Domain;
        Guard(Domain* d, int s) noexcept : domain_(d), slot_(s) {}

        Domain* domain_;
        int slot_;
    };

    [[nodiscard]] Guard pin() {
        auto& ts = detail::thread_state();
        int slot = ts.slot;
        if (slot < 0) {
            slot = detail::alloc_slot();
            if (slot < 0) {
                throw std::runtime_error("ebr::Domain::pin: too many threads (max 128)");
            }
            ts.slot = slot;
        }

        int& depth = depths_[slot];
        if (depth == 0) {
            std::uint64_t e = epoch_.load(std::memory_order_acquire);
            epochs_[slot].store(e, std::memory_order_release);
        }
        ++depth;
        return Guard(this, slot);
    }

    void retire(void* p, void (*deleter)(void*)) {
        std::uint64_t e = epoch_.load(std::memory_order_acquire);
        std::lock_guard<std::mutex> lock(mu_);
        retired_.push_back(Item{p, deleter, e});
        pending_.fetch_add(1, std::memory_order_relaxed);
    }

    std::size_t collect() {
        // Advance the global epoch while no thread is still behind.
        // A thread is "behind" when it is pinned at an epoch older than the current one.
        // Unpinned slots carry kUnpinned, which is treated as always safe.
        std::uint64_t e = epoch_.load(std::memory_order_acquire);
        while (true) {
            bool can_advance = true;
            for (std::size_t i = 0; i < detail::kMaxThreads; ++i) {
                std::uint64_t le = epochs_[i].load(std::memory_order_acquire);
                if (le != detail::kUnpinned && le < e) {
                    can_advance = false;
                    break;
                }
            }
            if (!can_advance) break;
            if (epoch_.compare_exchange_weak(e, e + 1,
                                             std::memory_order_acq_rel,
                                             std::memory_order_acquire)) {
                break;
            }
        }

        const std::uint64_t new_epoch = epoch_.load(std::memory_order_acquire);

        std::lock_guard<std::mutex> lock(mu_);
        std::size_t ran = 0;
        std::vector<Item> keep;
        keep.reserve(retired_.size());
        for (const Item& item : retired_) {
            // A node retired at epoch E is safe once the global epoch has advanced past E+1.
            // This gives every thread that was pinned at E at least one full epoch to observe
            // the new epoch (or unpin) before the node is reclaimed.
            if (item.epoch + 1 < new_epoch) {
                item.deleter(item.p);
                pending_.fetch_sub(1, std::memory_order_relaxed);
                ++ran;
            } else {
                keep.push_back(item);
            }
        }
        retired_.swap(keep);
        return ran;
    }

    std::size_t pending() const {
        return pending_.load(std::memory_order_acquire);
    }

private:
    void unpin(int slot) {
        int& depth = depths_[slot];
        if (depth > 0) {
            --depth;
        }
        if (depth == 0) {
            epochs_[slot].store(detail::kUnpinned, std::memory_order_release);
        }
    }

    struct Item {
        void* p;
        void (*deleter)(void*);
        std::uint64_t epoch;
    };

    std::atomic<std::uint64_t> epoch_{0};
    std::array<std::atomic<std::uint64_t>, detail::kMaxThreads> epochs_;
    std::array<int, detail::kMaxThreads> depths_{};
    std::mutex mu_;
    std::vector<Item> retired_;
    std::atomic<std::size_t> pending_{0};
};

}  // namespace ebr
```
