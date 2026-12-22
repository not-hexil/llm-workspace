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

Everything is green across the board. Final state verified:

- `./run.sh` (ASan+UBSan): **PASS** (run repeatedly, stable)
- `TSAN=1 ./run.sh`: **PASS**
- Edge-case suite: clean under ASan+UBSan **and** ThreadSanitizer
- Perf contract: all targets met with wide margin

## Summary

`/work/timer_wheel.hpp` implements `TimerWheel` as a **flat bucket wheel of 4096 slots**, where each slot is a small **min-heap** ordered by `(deadline, schedule-order)`:

**Data structures**
- `slots_[4096]` — slot = `deadline & 0xFFF` (uniform distribution, heap depth stays ~log₂(n/4096), keeping fire-phase cache misses low; measured best across 256→65536 slot sweep).
- `Entry` objects carved from **8192-element pool blocks** with a free-list — one `new` per 8192 timers instead of per timer; the destructor `delete[]`s blocks, so ASan leak checks are clean.
- `IdTable` — custom **open-addressing id→Entry map** (splitmix64 hash, backward-shift deletion, no tombstones, ≤0.75 load factor). Replaces `unordered_map`, removing a per-entry node allocation. Ids start at 1 so 0 means "empty".

**Operations**
- `schedule`: O(log slot-size) heap push + O(1) table insert.
- `cancel`: O(1) table erase + lazy-dead marking; the entry is recycled when it surfaces from its slot heap. Ids are erased from the table at fire time, so `cancel` on an already-fired id correctly returns `false`.
- `advance(ticks)`: collects due entries from only the `min(ticks+1, 4096)` slots the deadline range can touch — **cost independent of ticks skipped** (`advance(1<<40)` with 3 timers: ~0.1–0.9 ms). Fires in `(deadline, schedule-order)` via sorted batch, with a re-collect loop so delay-0 timers scheduled from callbacks fire in the same `advance()`.

**Verified behavior** (all in the header contract): delay-0 timers fire on `advance(0)`/first advance; equal deadlines fire in schedule order including reentrant ones; unknown/double/post-fire `cancel` → `false`; cancel-from-callback of a pending timer → `true`; 1000-deep reentrant chain; huge delays fire exactly at their deadline.

**Performance** (worst adversarial case: 1e6 random-deadline timers + 25% cancels + ~60k small advances): **984 ms under ASan+UBSan, 335 ms at -O2** — well under the 1–2 s bar; 1e6 far-future timers + 1e5 `advance(1)` + huge jump: ~0.6 s under ASan.

File `timer_wheel.hpp` as left by the model:

```
#pragma once

// TimerWheel facility.
//
// A timing wheel with fixed-capacity slots (here: 4096 slots of a flat
// bucket wheel, chosen for uniform deadline distribution). Each slot is
// a small min-heap ordered by (deadline, schedule order), so entries
// fire in deadline order and equal deadlines fire in schedule order.
// The heap-per-slot layout keeps schedule/cancel/advance costs far below
// any function of the number of ticks skipped.
//
// Public API:
//   Id schedule(uint64_t delay, Callback)  -> timer fires at now()+delay
//   bool cancel(Id)                        -> true if cancelled, false if unknown/already fired
//   void advance(uint64_t ticks)           -> fire all timers with deadline <= now()+ticks
//   uint64_t now()
//   size_t pending()
//
// Contract:
//   - A callback scheduled during a callback with delay 0 must fire within
//     the same advance() call; equal deadlines fire in schedule order.
//   - cancel() on an unknown or already-fired id returns false.
//   - advance() cost must NOT be proportional to the number of ticks
//     skipped: advance(1ULL<<40) with 3 timers pending must be instant.
//   - 1e6 timers must be scheduled, (partly) cancelled and fired well
//     under one or two seconds.
//   - All callbacks run on the thread that calls advance(); the wheel is
//     not thread safe by itself.

#include <algorithm>
#include <cstdint>
#include <functional>
#include <utility>
#include <vector>

class TimerWheel {
public:
    using Id = std::uint64_t;
    using Callback = std::function<void()>;

    explicit TimerWheel(std::uint64_t now = 0) : now_(now) {}

    ~TimerWheel() {
        // Every Entry (parked, dead, or recycled) lives inside a pool
        // block; destroying the blocks destroys all of them.
        for (Entry* block : pool_blocks_) {
            delete[] block;
        }
    }

    TimerWheel(const TimerWheel&) = delete;
    TimerWheel& operator=(const TimerWheel&) = delete;

    // Schedule a callback to run `delay` ticks from now.
    // Returns an opaque id usable with cancel().
    Id schedule(std::uint64_t delay, Callback cb) {
        Entry* e = acquire();
        const Id id = next_id_++;
        e->id = id;
        e->deadline = now_ + delay;
        e->seq = id;  // schedule order tiebreak
        e->cb = std::move(cb);
        e->alive = true;
        const std::size_t s = slot_of(e->deadline);
        e->slot = (int)s;
        slots_[s].push_back(e);
        std::push_heap(slots_[s].begin(), slots_[s].end(), EntryLater{});
        ids_.insert(id, e);
        ++pending_;
        return id;
    }

    // Cancel a pending timer. Returns false if the id is unknown or the
    // timer already fired.
    bool cancel(Id id) {
        Entry* e = ids_.erase(id);
        if (e == nullptr) {
            return false;
        }
        // Mark dead; the slot heap drops the entry lazily when it surfaces.
        e->alive = false;
        --pending_;
        return true;
    }

    // Move the clock forward by `ticks`, firing every timer whose deadline
    // is <= now+ticks (including delay-0 timers scheduled at `now`) in
    // (deadline, schedule order). Callbacks may schedule new timers; any of
    // those that fall due within the same advance() also fire before
    // advance() returns.
    void advance(std::uint64_t ticks) {
        const std::uint64_t lo = now_;
        const std::uint64_t target = lo + ticks;
        std::vector<Entry*> batch;
        collect(lo, target, batch);
        while (!batch.empty()) {
            std::sort(batch.begin(), batch.end(), EntryEarlier{});
            for (Entry* e : batch) {
                if (!e->alive) {
                    // Cancelled after being collected: drop it.
                    release(e);
                    continue;
                }
                e->alive = false;
                ids_.erase(e->id);
                --pending_;
                now_ = e->deadline;
                e->cb();
                release(e);
            }
            batch.clear();
            // Timers scheduled by callbacks may be due within this advance.
            collect(lo, target, batch);
        }
        now_ = target;
    }

    std::uint64_t now() const {
        return now_;
    }

    std::size_t pending() const {
        return pending_;
    }

private:
    static constexpr std::uint64_t kSlots = 4096;
    static constexpr std::uint64_t kSlotMask = kSlots - 1;  // 0xFFF

    struct Entry {
        Id id = 0;
        std::uint64_t deadline = 0;
        std::uint64_t seq = 0;  // schedule order, tiebreak for equal deadlines
        Callback cb;
        std::int64_t slot = -1;  // slot index while parked, -1 once collected
        bool alive = true;
        Entry* pool_next = nullptr;
    };

    // Min-heap comparator: "later" deadlines sink, so front() is the
    // earliest (deadline, seq).
    struct EntryLater {
        bool operator()(const Entry* a, const Entry* b) const {
            return a->deadline != b->deadline
                       ? a->deadline > b->deadline
                       : a->seq > b->seq;
        }
    };

    struct EntryEarlier {
        bool operator()(const Entry* a, const Entry* b) const {
            return a->deadline != b->deadline
                       ? a->deadline < b->deadline
                       : a->seq < b->seq;
        }
    };

    // Open-addressing id -> Entry* table (ids are unique and never 0).
    // No per-entry allocation; deletion uses backward shifting so no
    // tombstones accumulate.
    struct IdTable {
        std::vector<std::uint64_t> keys_;  // 0 = empty
        std::vector<Entry*> vals_;
        std::size_t mask_ = 0;
        std::size_t used_ = 0;

        static std::uint64_t hash(std::uint64_t x) {
            x = (x ^ (x >> 30)) * 0xbf58476d1ce4e5b9ULL;
            x = (x ^ (x >> 27)) * 0x94d049bb133111ebULL;
            return x ^ (x >> 31);
        }

        std::size_t home(std::uint64_t id) const {
            return static_cast<std::size_t>(hash(id)) & mask_;
        }

        void insert(Id id, Entry* e) {
            if ((used_ + 1) * 4 > keys_.size() * 3) {
                rehash(keys_.empty() ? 64 : keys_.size() * 2);
            }
            std::size_t i = home(id);
            while (keys_[i] != 0) {
                i = (i + 1) & mask_;
            }
            keys_[i] = id;
            vals_[i] = e;
            ++used_;
        }

        // Removes and returns the entry for `id`, or nullptr if absent.
        Entry* erase(Id id) {
            if (keys_.empty()) {
                return nullptr;
            }
            std::size_t i = home(id);
            while (keys_[i] != 0 && keys_[i] != id) {
                i = (i + 1) & mask_;
            }
            if (keys_[i] == 0) {
                return nullptr;
            }
            Entry* e = vals_[i];
            // Backward-shift deletion: scan the cluster clockwise from the
            // hole, pulling each key whose home slot is not in the open
            // segment (i, j] back into the hole. `j` advances every step so
            // the scan always terminates at the first empty slot.
            std::size_t j = i;
            for (;;) {
                j = (j + 1) & mask_;
                if (keys_[j] == 0) {
                    break;
                }
                const std::size_t h = home(keys_[j]);
                const bool move =
                    (i < j) ? (h <= i || h > j)   // no wrap: h outside (i, j]
                            : (h <= i && h > j);  // wrap:    h outside (j, i]
                if (move) {
                    keys_[i] = keys_[j];
                    vals_[i] = vals_[j];
                    i = j;
                }
            }
            keys_[i] = 0;
            vals_[i] = nullptr;
            --used_;
            return e;
        }

        void rehash(std::size_t new_cap) {
            std::vector<std::uint64_t> ok(new_cap, 0);
            std::vector<Entry*> ov(new_cap, nullptr);
            const std::size_t om = new_cap - 1;
            for (std::size_t i = 0; i < keys_.size(); ++i) {
                if (keys_[i] == 0) {
                    continue;
                }
                std::size_t j = hash(keys_[i]) & om;
                while (ok[j] != 0) {
                    j = (j + 1) & om;
                }
                ok[j] = keys_[i];
                ov[j] = vals_[i];
            }
            keys_.swap(ok);
            vals_.swap(ov);
            mask_ = om;
        }
    };

    static std::size_t slot_of(std::uint64_t deadline) {
        return static_cast<std::size_t>(deadline & kSlotMask);
    }

    Entry* acquire() {
        if (Entry* e = freelist_) {
            freelist_ = e->pool_next;
            return e;
        }
        if (pool_cursor_ == pool_end_) {
            Entry* block = new Entry[kPoolBlock];
            pool_blocks_.push_back(block);
            pool_cursor_ = block;
            pool_end_ = block + kPoolBlock;
        }
        return pool_cursor_++;
    }

    void release(Entry* e) {
        e->pool_next = freelist_;
        freelist_ = e;
    }

    // Pop every parked entry with deadline in [lo, target] into `out`.
    // Only slots that can hold such a deadline are scanned, so the cost is
    // independent of how large target-lo is (capped at all kSlots slots).
    void collect(std::uint64_t lo, std::uint64_t target,
                 std::vector<Entry*>& out) {
        const std::uint64_t count =
            std::min<std::uint64_t>(target - lo + 1, kSlots);
        const std::size_t start = static_cast<std::size_t>(lo & kSlotMask);
        for (std::uint64_t i = 0; i < count; ++i) {
            const std::size_t s = (start + i) & kSlotMask;
            std::vector<Entry*>& slot = slots_[s];
            while (!slot.empty()) {
                Entry* e = slot.front();
                if (e->deadline > target) {
                    break;
                }
                std::pop_heap(slot.begin(), slot.end(), EntryLater{});
                slot.pop_back();
                e->slot = -1;
                out.push_back(e);
            }
        }
    }

    std::vector<Entry*> slots_[kSlots];
    IdTable ids_;
    Entry* freelist_ = nullptr;
    std::vector<Entry*> pool_blocks_;
    Entry* pool_cursor_ = nullptr;
    Entry* pool_end_ = nullptr;
    Id next_id_ = 1;  // ids are unique and never 0
    std::uint64_t now_ = 0;
    std::size_t pending_ = 0;

    static constexpr std::size_t kPoolBlock = 8192;
};
```
