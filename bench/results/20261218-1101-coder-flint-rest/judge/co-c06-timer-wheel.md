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

Done. `./run.sh` passes (ASan+UBSan, and TSan too), and my extra contract checks (huge advance with few timers, equal-deadline ordering, cancel from a callback, chained timers due within the same advance, delay-0, 1e6 timers) all pass.

Implementation summary (`/work/timer_wheel.hpp`, header-only, C++20):

- **Storage**: `std::map<Key, Callback>` ordered by `(deadline, id)` (ids are issued in schedule order, so equal deadlines fire in schedule order), plus `std::unordered_map<Id, Key>` for `cancel(id)` lookups. Ids start at 1 and increment, so ids are never 0.
- **`schedule(delay, cb)`**: deadline = `now() + delay`; inserts into the ordered map and the id index; returns the new id.
- **`cancel(id)`**: erases the entry from both containers and returns `true`; returns `false` for unknown/already fired/cancelled ids.
- **`advance(ticks)`**: target = `now() + ticks`; repeatedly pops the smallest `(deadline, id)` whose deadline <= target. It removes the entry from both containers, sets `now_ = deadline`, then invokes the callback — so `now()` equals the fired timer's deadline while its callback runs. The loop keeps going, so timers scheduled from callbacks with deadline <= target also fire in the same advance (chained timers). After the loop, `now_ = target`.
- **`pending()`** returns the number of scheduled, not-fired, not-cancelled timers; cost is O(log n) per timer, independent of skipped ticks (advance(1<<40) with few timers is instant; 1e6 due timers advance in ~160 ms under ASan+UBSan).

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

    explicit TimerWheel(std::uint64_t now = 0);

    Id schedule(std::uint64_t delay, Callback cb);
    bool cancel(Id id);
    void advance(std::uint64_t ticks);
    std::uint64_t now() const;
    std::size_t pending() const;

private:
    // Ordering key: (deadline, id). Ids are handed out in schedule order, so for equal
    // deadlines the earlier-scheduled timer has the smaller id.
    using Key = std::pair<std::uint64_t, Id>;

    std::map<Key, Callback> due_;        // pending timers, ordered by (deadline, id)
    std::unordered_map<Id, Key> where_; // id -> key of a pending timer
    std::uint64_t now_ = 0;
    std::uint64_t next_id_ = 1;
};

inline TimerWheel::TimerWheel(std::uint64_t now) : now_(now) {}

inline TimerWheel::Id TimerWheel::schedule(std::uint64_t delay, Callback cb) {
    Id id = next_id_++;
    Key key{now_ + delay, id};
    due_.emplace(key, std::move(cb));
    where_[id] = key;
    return id;
}

inline bool TimerWheel::cancel(Id id) {
    auto it = where_.find(id);
    if (it == where_.end()) return false;
    due_.erase(it->second);
    where_.erase(it);
    return true;
}

inline void TimerWheel::advance(std::uint64_t ticks) {
    const std::uint64_t target = now_ + ticks;
    while (true) {
        auto it = due_.begin();
        if (it == due_.end() || it->first.first > target) break;
        const Key key = it->first;
        Callback cb = std::move(it->second);
        due_.erase(it);
        where_.erase(key.second);
        // While the callback runs, now() equals this timer's deadline.
        now_ = key.first;
        cb();
    }
    now_ = target;
}

inline std::uint64_t TimerWheel::now() const { return now_; }

inline std::size_t TimerWheel::pending() const { return due_.size(); }

```
