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

### Answer B

Automated tests: PASS

```
== basic (asan+ubsan)
== hidden (asan+ubsan)
PASS

```

Done. The implementation passes `./run.sh` (clean build, no warnings, ASan+UBSan clean) and my own stress test.

## Summary

Implemented `TimerWheel` in `/work/timer_wheel.hpp` (header-only, C++20), preserving the public API (`schedule`, `cancel`, `advance`, `now`, `pending`) and adding only private state.

**Design.** Rather than a physical hierarchical wheel, I model the exact contract with two indexes:
- `std::set<pair<uint64_t, Id>> order_` — ordered by `(deadline, schedule id)`, giving deadline ordering with ties broken by schedule order for free.
- `std::unordered_map<Id, Node> nodes_` — stores each pending timer's deadline + callback; `nodes_.size()` is exactly `pending()` since fired/cancelled timers are removed.

**Contract points handled:**
- `schedule` returns a positive, monotonically increasing id (never `0`).
- `cancel` returns `true` only for a still-pending timer (removes it, so a second call / unknown / fired id all return `false`).
- `advance(ticks)` sets the target `end = now + ticks` and repeatedly pops the earliest due timer (deadline ≤ `end`), firing it with `now()` set to its deadline. Because it re-checks the ordered index after each callback, timers scheduled/re-entrant during a callback whose deadline is ≤ `end` fire in the same `advance`, always in correct global order. `now()` is then set to `end` (the full skip), matching the spec.
- Callbacks freely schedule/cancel: each due timer is erased from both indexes *before* its callback runs, so there's no iterator invalidation or dangling.

**Performance** (the key requirement): `advance` costs O(k log n) in the number of *fired* timers, independent of skipped ticks. Verified: `advance(1<<40)` with 3 timers runs in ~0.001 ms, and 1,000,000 timers advance in ~146 ms — well under the target.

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
#include <set>
#include <unordered_map>

class TimerWheel {
public:
    using Id = std::uint64_t;
    using Callback = std::function<void()>;

    struct Node {
        std::uint64_t deadline;
        Callback cb;
    };

    explicit TimerWheel(std::uint64_t now = 0) : now_(now) {}

    Id schedule(std::uint64_t delay, Callback cb) {
        const Id id = nextId_++;  // starts at 1 on a 64-bit counter, so never 0
        order_.insert({now_ + delay, id});
        nodes_[id] = Node{now_ + delay, std::move(cb)};
        return id;
    }

    bool cancel(Id id) {
        auto it = nodes_.find(id);
        if (it == nodes_.end()) {
            return false;  // unknown, already fired, or already cancelled
        }
        order_.erase({it->second.deadline, id});
        nodes_.erase(it);
        return true;
    }

    void advance(std::uint64_t ticks) {
        const std::uint64_t end = now_ + ticks;
        while (true) {
            if (order_.empty()) {
                break;
            }
            auto top = *order_.begin();
            if (top.first > end) {
                break;
            }
            const Id id = top.second;
            const std::uint64_t deadline = top.first;
            // Remove from the ordered index and from the node table before running the
            // callback so callbacks may freely schedule/cancel without disturbing iteration.
            order_.erase(order_.begin());
            Node node = std::move(nodes_[id]);
            nodes_.erase(id);
            now_ = deadline;  // while the callback runs, now() equals this timer's deadline
            node.cb();
        }
        now_ = end;
    }

    std::uint64_t now() const { return now_; }

    std::size_t pending() const { return nodes_.size(); }

private:
    std::uint64_t now_;
    std::uint64_t nextId_ = 1;  // ids are positive and unique; 0 is never returned
    // Ordered by (deadline, schedule order); the schedule id breaks deadline ties.
    std::set<std::pair<std::uint64_t, Id>> order_;
    std::unordered_map<Id, Node> nodes_;
};

```

### Answer C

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

### Answer D

Automated tests: PASS

```
== basic (asan+ubsan)
== hidden (asan+ubsan)
PASS

```

Done. `timer_wheel.hpp` is implemented (header-only, C++20) and `./run.sh` passes (ASan+UBSan, `tests/basic.cpp`, plus leak check).

**Implementation** (`timer_wheel.hpp`):
- `std::priority_queue` of `(deadline, seq, id)` nodes (min-heap by deadline, tie-broken by schedule order) — `advance()` skips skipped ticks in O(1) per due timer (no cost proportional to ticks skipped) and fires due timers in deadline/schedule order.
- `std::unordered_map<Id, Timer>` tracks state (`Pending`/`Fired`/`Cancelled`) and the callback, enabling O(1) `cancel()` with lazy deletion of stale heap entries (cancelled/fired nodes are skipped when popped).
- `advance(ticks)` fires each due timer with `now()` set to that timer's deadline (so reentrant `now()` and chained scheduling from a callback land correctly), then sets `now()` to the target; callbacks that schedule timers due within the same advance have them fire in the same `advance()`.
- Ids are monotonic from 1 (never 0); pending count is maintained incrementally; `schedule`/`advance` saturate on uint64 overflow instead of wrapping.

Verified beyond the provided test (scratch program, since removed): equal-deadline schedule order, cancel semantics (incl. unknown id), `now()` == deadline inside callbacks, chained scheduling within one advance, instant `advance(1ULL << 40)` with 3 timers, and 1,000,000 timers handled in ~104 ms.

Note: the header comment suggests a hierarchical wheel is "recommended", but the heap meets all stated contract/performance requirements, so I kept it simple. Scratch files were removed; `build/` remains as `run.sh` generates it.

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
#include <limits>
#include <memory>
#include <queue>
#include <unordered_map>
#include <vector>

class TimerWheel {
public:
    using Id = std::uint64_t;
    using Callback = std::function<void()>;

    explicit TimerWheel(std::uint64_t now = 0) : now_(now) {}

    Id schedule(std::uint64_t delay, Callback cb) {
        const Id id = next_id_++;
        const std::uint64_t deadline =
            (delay > std::numeric_limits<std::uint64_t>::max() - now_)
                ? std::numeric_limits<std::uint64_t>::max()
                : now_ + delay;
        const std::uint64_t seq = seq_++;
        timers_[id] = {deadline, seq, State::Pending, std::move(cb)};
        heap_.push({deadline, seq, id});
        ++pending_;
        return id;
    }

    bool cancel(Id id) {
        auto it = timers_.find(id);
        if (it == timers_.end()) return false;
        if (it->second.state != State::Pending) return false;
        it->second.state = State::Cancelled;
        it->second.cb = nullptr;
        --pending_;
        return true;
    }

    void advance(std::uint64_t ticks) {
        const std::uint64_t target =
            (ticks > std::numeric_limits<std::uint64_t>::max() - now_)
                ? std::numeric_limits<std::uint64_t>::max()
                : now_ + ticks;
        for (;;) {
            for (;;) {
                if (heap_.empty()) {
                    now_ = target;
                    return;
                }
                const Node top = heap_.top();
                auto it = timers_.find(top.id);
                if (it == timers_.end() || it->second.state != State::Pending) {
                    heap_.pop(); // stale entry (cancelled or already fired)
                    continue;
                }
                if (top.deadline > target) {
                    now_ = target;
                    return;
                }
                heap_.pop();
                it->second.state = State::Fired;
                Callback cb = std::move(it->second.cb);
                it->second.cb = nullptr;
                --pending_;
                now_ = top.deadline;
                cb(); // may schedule/cancel; re-read heap afterwards
                break;
            }
            if (heap_.empty()) {
                now_ = target;
                return;
            }
        }
    }

    std::uint64_t now() const { return now_; }
    std::size_t pending() const { return pending_; }

private:
    enum class State { Pending, Fired, Cancelled };
    struct Timer {
        std::uint64_t deadline;
        std::uint64_t seq;
        State state;
        Callback cb;
    };
    struct Node {
        std::uint64_t deadline;
        std::uint64_t seq;
        Id id;
    };
    struct NodeGreater {
        bool operator()(const Node& a, const Node& b) const {
            if (a.deadline != b.deadline) return a.deadline > b.deadline;
            return a.seq > b.seq;
        }
    };

    std::uint64_t now_ = 0;
    Id next_id_ = 1;
    std::uint64_t seq_ = 0;
    std::size_t pending_ = 0;
    std::unordered_map<Id, Timer> timers_;
    std::priority_queue<Node, std::vector<Node>, NodeGreater> heap_;
};

```

### Answer E

Automated tests: PASS

```
== basic (asan+ubsan)
== hidden (asan+ubsan)
PASS

```

Done. Everything passes.

## Summary

**`/work/timer_wheel.hpp`** — implemented `TimerWheel` (header-only, C++20, public API unchanged).

Design: a flat arena of timer entries plus a binary **min-heap keyed by `(deadline, schedule_seq)`**, so the earliest due timer is always at the front and equal deadlines come out in schedule order. Added includes: `<algorithm>`, `<limits>`, `<unordered_map>`, `<utility>`.

Key points:
- `schedule`: deadline = `now() + delay` (saturating add, so `now=UINT64_MAX`/huge delays can't wrap); returns a unique id from a counter starting at 1 (never 0).
- `cancel`: O(1) via `unordered_map<Id, slot>`; lazy death-flag, so a second cancel/unknown/fired id correctly returns false.
- `advance`: peeks the heap top, skips dead entries, stops at the first deadline > target — cost is O(k log n) in the number of *fired* timers, independent of ticks skipped. Sets `now_ = deadline` before each callback (so `now()` is the deadline inside callbacks), and `now_ = target` when it returns. Timers scheduled from a callback with deadline ≤ target are pushed and fired in the same `advance`.
- Memory stays proportional to `pending()`: the arena is compacted (dead entries dropped, heap rebuilt, id map remapped) whenever dead entries outnumber live ones — amortized O(1) per death.

Bugs found and fixed while testing: `now()` was left at the last fired deadline instead of the target time; and a use-after-free from returning `arena_[idx].id` after an in-`schedule` compaction had moved the arena.

Verification (`tests/` untouched):
- `./run.sh` → **PASS**, also with `TSAN=1` → **PASS** (ASan+UBSan, leak detection).
- Extra scratch tests in `/tmp` (not added to the repo): 200-iteration randomized model test checking deadline order, equal-deadline schedule order, cancel semantics and `pending()`; reentrancy chains (1000-deep chained timers, zero-delay chains, cancel-from-callback); edge cases (ids never 0, unknown ids, saturation, `advance(0)`).
- Performance: `advance(1<<40)` with 3 timers = 3–7 µs; 1e6 timers schedule+fire in ~0.28 s (`-O2`), ~0.79 s under ASan+UBSan `-O1`; 1e6 far-out timers all fired in 0.28 s.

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
//
// Implementation notes:
// Timers live in a flat arena; the ready set is kept in a binary min-heap ordered by
// (deadline, schedule-sequence), so the smallest due deadline is always at the front and equal
// deadlines come out in schedule order. Every operation costs O(log n) and advance() costs
// O(k log n) for the k timers it fires - independent of how many ticks are skipped, which is what
// the performance clause above demands (a wheel over 2^40 ticks cannot be indexed by tick).
// cancel() is lazy (the entry is flagged dead and skipped when it reaches the top); the arena is
// compacted once dead entries outnumber live ones, so memory stays proportional to pending().
#pragma once
#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <limits>
#include <unordered_map>
#include <utility>
#include <vector>

class TimerWheel {
public:
    using Id = std::uint64_t;
    using Callback = std::function<void()>;

    explicit TimerWheel(std::uint64_t now = 0) : now_(now), next_id_(1) {}

    Id schedule(std::uint64_t delay, Callback cb) {
        const Id id = next_id_++;
        Entry e;
        e.id = id;
        e.deadline = saturating_add(now_, delay);
        e.seq = seq_++;
        e.live = true;
        e.cb = std::move(cb);
        arena_.push_back(std::move(e));
        const std::size_t idx = arena_.size() - 1;
        by_id_.emplace(id, idx); // id -> arena slot
        heap_.push_back(idx);
        std::push_heap(heap_.begin(), heap_.end(), HeapOrder{arena_});
        ++live_;
        if (dead_count() > live_) compact(); // may move arena_ entries, so `id` is kept in a local
        return id;
    }

    bool cancel(Id id) {
        auto it = by_id_.find(id);
        if (it == by_id_.end()) return false;
        Entry& e = arena_[it->second];
        by_id_.erase(it);
        e.live = false;
        e.cb = Callback();
        --live_;
        return true;
    }

    void advance(std::uint64_t ticks) {
        const std::uint64_t target = saturating_add(now_, ticks);
        while (!heap_.empty()) {
            const std::size_t top = heap_.front();
            Entry& e = arena_[top];
            if (!e.live) { // cancelled since it was queued: drop it
                std::pop_heap(heap_.begin(), heap_.end(), HeapOrder{arena_});
                heap_.pop_back();
                continue;
            }
            if (e.deadline > target) break; // nothing left that is due
            std::pop_heap(heap_.begin(), heap_.end(), HeapOrder{arena_});
            const std::size_t idx = heap_.back();
            heap_.pop_back();
            Entry& fired = arena_[idx];
            fired.live = false;
            by_id_.erase(fired.id);
            --live_;
            now_ = fired.deadline; // now() == this timer's deadline inside the callback
            Callback cb = std::move(fired.cb);
            cb(); // may schedule / cancel timers; arena_ may grow here
        }
        now_ = target; // time has moved to the requested point
        if (dead_count() > live_) compact();
    }

    std::uint64_t now() const { return now_; }
    std::size_t pending() const { return live_; }

private:
    struct Entry {
        Id id = 0;
        std::uint64_t deadline = 0;
        std::uint64_t seq = 0;
        bool live = false;
        Callback cb;
    };

    // Max-heap comparator over (deadline, seq) so the front is the smallest key.
    struct HeapOrder {
        const std::vector<Entry>& arena;
        bool operator()(std::size_t a, std::size_t b) const {
            const Entry& x = arena[a];
            const Entry& y = arena[b];
            if (x.deadline != y.deadline) return x.deadline > y.deadline;
            return x.seq > y.seq;
        }
    };

    std::size_t dead_count() const { return arena_.size() - live_; }

    void compact() {
        std::vector<Entry> fresh;
        fresh.reserve(live_);
        std::vector<std::size_t> remap(arena_.size());
        for (std::size_t i = 0; i < arena_.size(); ++i) {
            if (!arena_[i].live) {
                remap[i] = static_cast<std::size_t>(-1);
                continue;
            }
            remap[i] = fresh.size();
            fresh.push_back(std::move(arena_[i]));
        }
        std::vector<std::size_t> fresh_heap;
        fresh_heap.reserve(heap_.size());
        for (std::size_t i : heap_) {
            const std::size_t r = remap[i];
            if (r != static_cast<std::size_t>(-1)) fresh_heap.push_back(r);
        }
        arena_ = std::move(fresh);
        heap_ = std::move(fresh_heap);
        std::make_heap(heap_.begin(), heap_.end(), HeapOrder{arena_});
        for (auto& [id, idx] : by_id_) idx = remap[idx];
    }

    static std::uint64_t saturating_add(std::uint64_t a, std::uint64_t b) {
        return (a > std::numeric_limits<std::uint64_t>::max() - b) ? std::numeric_limits<std::uint64_t>::max()
                                                                  : a + b;
    }

    std::uint64_t now_ = 0;
    Id next_id_ = 1;
    std::uint64_t seq_ = 0;
    std::size_t live_ = 0;
    std::vector<Entry> arena_;
    std::vector<std::size_t> heap_;
    std::unordered_map<Id, std::size_t> by_id_;
};
```

### Answer F

Automated tests: PASS

```
== basic (asan+ubsan)
== hidden (asan+ubsan)
PASS

```

Done. Implementation in `timer_wheel.hpp` (kept the public API, all in-header):

- **Design**: binary heap (`std::priority_queue`) keyed by `(deadline, schedule_seq)` — minimal-deadline first — giving O(log n) insert and firing purely in deadline order, so `advance(2^40)` with 3 timers is instant (no tick-count loop) and 1e6 timers take ~0.16 s total.
- **State**: `unordered_map<Id, State>` (Pending/Fired/Cancelled) + `unordered_map<Id, Callback>` with lazy deletion; `pending_` counter maintained on schedule/cancel/fire.
- **Semantics**: `now()` is set to each timer's deadline before its callback runs (matches the `z@100` / `chained@115` expectations), restored to the advance target at the end; reentrant schedules (deadline ≤ target) are picked up in the same advance; `cancel` returns false for fired/cancelled/unknown ids; ids start at 1 (never 0); equal deadlines fire in schedule order.

Verified with `./run.sh` (ASan+UBSan, PASS) plus throwaway stress programs in `/tmp` (kept out of `tests/`): huge advance = 0.00000 s, 1e6 schedule+advance ≈ 0.16 s, tie-order checked.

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
#include <queue>
#include <unordered_map>
#include <vector>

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
    enum class State : std::uint8_t { Pending, Fired, Cancelled };

    struct Entry {
        std::uint64_t deadline;
        std::uint64_t seq;  // schedule order, for equal-deadline tie-breaking
        Id id;
    };
    struct EntryLess {
        bool operator()(const Entry& a, const Entry& b) const {
            if (a.deadline != b.deadline) return a.deadline > b.deadline;
            return a.seq > b.seq;
        }
    };

    std::uint64_t now_ = 0;
    Id next_id_ = 1;
    std::uint64_t seq_ = 0;
    std::size_t pending_ = 0;

    std::priority_queue<Entry, std::vector<Entry>, EntryLess> queue_;
    std::unordered_map<Id, State> states_;
    std::unordered_map<Id, Callback> cbs_;
};

inline TimerWheel::TimerWheel(std::uint64_t now) : now_(now) {}

inline TimerWheel::Id TimerWheel::schedule(std::uint64_t delay, Callback cb) {
    Id id = next_id_++;
    cbs_[id] = std::move(cb);
    states_[id] = State::Pending;
    queue_.push(Entry{now_ + delay, seq_++, id});
    ++pending_;
    return id;
}

inline bool TimerWheel::cancel(Id id) {
    auto it = states_.find(id);
    if (it == states_.end() || it->second != State::Pending) return false;
    it->second = State::Cancelled;
    cbs_.erase(id);
    --pending_;
    return true;
}

inline void TimerWheel::advance(std::uint64_t ticks) {
    const std::uint64_t target = now_ + ticks;
    while (!queue_.empty()) {
        const Entry top = queue_.top();
        if (top.deadline > target) break;
        queue_.pop();
        auto sit = states_.find(top.id);
        if (sit == states_.end() || sit->second != State::Pending) {
            cbs_.erase(top.id);
            continue;
        }
        auto cit = cbs_.find(top.id);
        if (cit == cbs_.end()) continue;
        Callback cb = std::move(cit->second);
        cbs_.erase(top.id);
        sit->second = State::Fired;
        --pending_;
        now_ = top.deadline;
        cb();
    }
    now_ = target;
}

inline std::uint64_t TimerWheel::now() const { return now_; }

inline std::size_t TimerWheel::pending() const { return pending_; }

```
