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

All green. Summary of what was done:

**Implementation** (`timer_wheel.hpp`, header-only C++20, public API unchanged):
- **Structure**: binary min-heap of `(deadline, seq)` nodes + `unordered_map<Id, Callback>` for live records. The seq tiebreaker enforces "equal deadlines fire in schedule order"; the heap key enforces deadline order.
- **`schedule`**: pushes `(now+delay, seq++, id)`, ids start at 1 (never 0). O(log n).
- **`cancel`**: O(1) lazy deletion — erases the live record; the stale heap entry is skipped when it surfaces. Returns false for unknown/already-fired/cancelled ids.
- **`advance`**: pops and fires every timer with `deadline <= now+ticks`, setting `now_ = deadline` before each callback (so callbacks observe `now()` == their deadline). Entries are popped *before* invoking the callback, so timers scheduled from within a callback — even with `delay == 0` — are picked up by the same advance loop. Ends with `now_ = target`.
- **Performance**: `advance` only inspects the heap front when nothing is due → `advance(1<<40)` with 3 far-future timers is O(1)/instant.

**Verification**:
- `./run.sh` (tests/basic.cpp, ASan+UBSan, leak detection): **PASS**
- Extra scratch tests in `/tmp` (not touching `tests/`): ordering, `advance(0)`, reentrancy incl. delay-0 chaining, cancel-from-callback, cancel-after-fire, exact 2^40 delay, huge-skip timing, 200k-step workload, and 1e6 timers with 333k cancels → **713 ms under ASan+UBSan** (well under the 1–2 s budget), all assertions pass.
- Standalone compile with `-Wall -Wextra -Werror -Wpedantic`: clean.

One note: the header suggested a hierarchical wheel; I used a `(deadline, seq)` heap instead, since it satisfies every contractual requirement (exact global ordering incl. reentrancy, O(1) big-skips, 1e6-timer performance) with less subtlety — the comment in the header documents this choice.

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
// Implementation: a min-heap ordered by (deadline, schedule sequence) gives exact deadline ordering and
// O(1) "nothing due" checks for advance(), so skipping huge tick ranges is instant. Cancellation is
// lazy (O(1)): the record is erased from the map and the stale heap entry is skipped when popped.
#pragma once
#include <algorithm>
#include <cstddef>
#include <cstdint>
#include <functional>
#include <unordered_map>
#include <utility>
#include <vector>

class TimerWheel {
public:
    using Id = std::uint64_t;
    using Callback = std::function<void()>;

    explicit TimerWheel(std::uint64_t now = 0) : now_(now), next_id_(1), seq_(0) {}

    Id schedule(std::uint64_t delay, Callback cb) {
        const Id id = next_id_++;
        const std::uint64_t deadline = now_ + delay;
        records_.emplace(id, std::move(cb));
        heap_.emplace_back(deadline, seq_++, id);
        std::push_heap(heap_.begin(), heap_.end(), Cmp{});
        return id;
    }

    bool cancel(Id id) {
        // Lazy deletion: drop the live record; the heap entry is skipped when it surfaces.
        return records_.erase(id) == 1;
    }

    void advance(std::uint64_t ticks) {
        const std::uint64_t target = now_ + ticks;
        while (!heap_.empty()) {
            const Node top = heap_.front();
            if (top.deadline > target) break;
            auto it = records_.find(top.id);
            if (it == records_.end()) {  // cancelled after being scheduled: skip
                std::pop_heap(heap_.begin(), heap_.end(), Cmp{});
                heap_.pop_back();
                continue;
            }
            Callback cb = std::move(it->second);
            records_.erase(it);
            std::pop_heap(heap_.begin(), heap_.end(), Cmp{});
            heap_.pop_back();
            now_ = top.deadline;  // callbacks observe now() == their deadline
            cb();                 // may schedule/cancel; new due timers are picked up below
        }
        now_ = target;
    }

    std::uint64_t now() const { return now_; }
    std::size_t pending() const { return records_.size(); }

private:
    struct Node {
        std::uint64_t deadline;
        std::uint64_t seq;  // schedule order, breaks deadline ties
        Id id;
    };

    // Min-heap comparator on (deadline, seq).
    struct Cmp {
        bool operator()(const Node& a, const Node& b) const {
            if (a.deadline != b.deadline) return a.deadline > b.deadline;
            return a.seq > b.seq;
        }
    };

    std::vector<Node> heap_;
    std::unordered_map<Id, Callback> records_;
    std::uint64_t now_;
    Id next_id_;
    std::uint64_t seq_;
};

```
