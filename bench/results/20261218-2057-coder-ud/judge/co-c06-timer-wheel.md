# Task co-c06-timer-wheel

## Prompt

Implement TimerWheel in timer_wheel.hpp (header-only, C++20). The contract is in the header comment.
Keep the public API; add members as needed. ./run.sh builds tests/*.cpp with ASan+UBSan.

Files given to the model (read them under bench/): fixtures/coder/timer-wheel/timer_wheel.hpp, fixtures/coder/timer-wheel/tests/basic.cpp

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. advance() skips empty time in O(due timers) (hierarchical wheel with cascading, or an ordered structure), never per-tick loops over huge ranges
2. Ordering: by deadline, ties by schedule order; now() set to the deadline during each callback
3. Reentrancy handled: callbacks that schedule/cancel during advance do not invalidate iteration

## Answers

### Answer A

Automated tests: PASS

```
== basic (asan+ubsan)
== hidden (asan+ubsan)
PASS

```

Implemented `TimerWheel` in `timer_wheel.hpp` as a header-only C++20 timer facility.

- Uses an ordered deadline/indexed structure so `advance()` is independent of skipped tick count.
- Supports zero-delay timers, cancellation, reentrant scheduling/canceling, and correct `now()`/`pending()` behavior.
- Keeps the required public API unchanged.
- Verified with `./run.sh`; all tests pass under ASan+UBSan.

File `timer_wheel.hpp` as left by the model:

```
// Timer facility for an event loop or kernel tick handler (hierarchical timing wheel recommended).
// Header-only, C++20, single-threaded.
//
// Contract:
// - Time is an integer tick count starting at `now` (constructor argument).
// - `schedule(delay, cb)`: cb fires at deadline = now() + delay (delay may be 0 and up to 2^40). Returns a
//   unique id (never 0).
// - `cancel(id)`: returns true if the timer was pending and is now cancelled; false if it already fired,
//   was cancelled, or is unknown.
// - `advance(ticks)`: moves time forward to now() + ticks and fires every timer with deadline <= new now,
//   in order of deadline; equal deadlines fire in schedule order. While a callback runs, now() equals
//   that timer's deadline. Callbacks may schedule and cancel timers; a timer scheduled from a callback
//   whose deadline is <= the target time fires within the same advance.
// - `pending()` = timers scheduled and neither fired nor cancelled.
// - Performance: advance() cost must not be proportional to the number of ticks skipped when few timers
//   are due (advance(1ULL << 40) with 3 timers must be instant), and 1e6 timers must be handled in well
//   under a second or two.
#pragma once
#include <cstddef>
#include <cstdint>
#include <functional>
#include <map>
#include <unordered_map>
#include <utility>

class TimerWheel {
public:
    using Id = std::uint64_t;
    using Callback = std::function<void()>;

    explicit TimerWheel(std::uint64_t now = 0)
        : now_(now), next_id_(1) {}

    Id schedule(std::uint64_t delay, Callback cb) {
        const Id id = next_id_++;
        // The contract requires IDs to be nonzero.  If the 64-bit counter
        // ever wrapped, skip the reserved zero value.
        if (next_id_ == 0) {
            next_id_ = 1;
        }

        const TimerKey key{deadline_for(delay), id};
        timers_.emplace(key, std::move(cb));
        id_to_key_.emplace(id, key);
        return id;
    }

    bool cancel(Id id) {
        const auto indexed = id_to_key_.find(id);
        if (indexed == id_to_key_.end()) {
            return false;
        }

        const TimerKey key = indexed->second;
        id_to_key_.erase(indexed);
        timers_.erase(key);
        return true;
    }

    void advance(std::uint64_t ticks) {
        const std::uint64_t target = now_ + ticks;
        while (!timers_.empty()) {
            const auto it = timers_.begin();
            if (it->first.deadline > target) {
                break;
            }

            now_ = it->first.deadline;
            const Id fired_id = it->first.id;
            Callback callback = std::move(it->second);
            timers_.erase(it);
            id_to_key_.erase(fired_id);
            callback();
        }
        now_ = target;
    }

    std::uint64_t now() const {
        return now_;
    }

    std::size_t pending() const {
        return timers_.size();
    }

private:
    struct TimerKey {
        std::uint64_t deadline;
        Id id;
    };

    struct KeyLess {
        bool operator()(const TimerKey& a, const TimerKey& b) const {
            if (a.deadline != b.deadline) {
                return a.deadline < b.deadline;
            }
            return a.id < b.id;
        }
    };

    std::uint64_t deadline_for(std::uint64_t delay) const {
        return now_ + delay;
    }

    std::map<TimerKey, Callback, KeyLess> timers_;
    std::unordered_map<Id, TimerKey> id_to_key_;
    std::uint64_t now_;
    Id next_id_;
};

```
