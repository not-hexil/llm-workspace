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

Automated tests: FAIL

```
no changed file and no fenced code block in answer
```

Let me start by exploring the project structure.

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
#include <cstddef>

namespace ebr {

class Domain {
public:
    Domain();
    ~Domain();
    Domain(const Domain&) = delete;
    Domain& operator=(const Domain&) = delete;

    class Guard {
    public:
        Guard(Guard&& other) noexcept;
        Guard(const Guard&) = delete;
        Guard& operator=(const Guard&) = delete;
        Guard& operator=(Guard&&) = delete;
        ~Guard();

    private:
        friend class Domain;
        // add what you need
    };

    [[nodiscard]] Guard pin();
    void retire(void* p, void (*deleter)(void*));
    std::size_t collect();
    std::size_t pending() const;

private:
    // add what you need
};

}  // namespace ebr

```
