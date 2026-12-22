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
};
