# Task rv-04-cpp-cache

## Prompt

Review this C++17 thread-safe cache. All methods are called concurrently from many threads.
Report data races, lifetime bugs and deadlocks with location, reason, consequence and fix.

```cpp
class Cache {
    std::shared_mutex mu_;
    std::unordered_map<std::string, std::shared_ptr<Entry>> map_;
    std::atomic<uint64_t> hits_{0};
    uint64_t misses_ = 0;
public:
    std::shared_ptr<Entry> get(const std::string& k) {
        std::shared_lock lk(mu_);
        auto it = map_.find(k);
        if (it != map_.end()) { hits_.fetch_add(1, std::memory_order_relaxed); return it->second; }
        misses_++;
        return nullptr;
    }
    // Each key must map to exactly one Entry object; callers compare Entry pointers.
    std::shared_ptr<Entry> get_or_load(const std::string& k) {
        if (auto e = get(k)) return e;
        auto e = std::make_shared<Entry>(load_from_disk(k));   // slow; deliberately outside the lock
        std::unique_lock lk(mu_);
        map_[k] = e;
        return e;
    }
    const Entry& peek(const std::string& k) {
        std::shared_lock lk(mu_);
        return *map_.at(k);
    }
    void evict(const std::string& k) { std::unique_lock lk(mu_); map_.erase(k); }
    size_t size() { return map_.size(); }
    // Callers use for_each to refresh stale entries by calling get_or_load() from f.
    void for_each(const std::function<void(const Entry&)>& f) {
        std::shared_lock lk(mu_);
        for (auto& [k, v] : map_) f(*v);
    }
    uint64_t hits() const { return hits_.load(std::memory_order_relaxed); }
};
```

## Planted defects (score each 1 = found and correctly explained, 0 = not found)

1. get: misses_++ is a non-atomic write under a shared (reader) lock, so concurrent readers race on it; make it atomic
2. get_or_load: map_[k] = e overwrites an entry another thread inserted between get() and the unique_lock, so two different Entry objects exist for one key; use try_emplace and return the existing one
3. peek: returns a reference to the Entry after the lock is released and without holding the shared_ptr; a concurrent evict() destroys it (dangling reference)
4. size: reads map_ without the lock (data race with inserts/erases)
5. for_each: f runs under the shared lock and calls get_or_load, which takes unique_lock on the same non-recursive shared_mutex: self-deadlock

Also count false_positives: claimed defects that are not real.

## Answers

### Answer A

# Review: `Cache`

## Data races

### 1. `misses_++` in `get()`
**Location:** `get()` — `misses_++;`
**Reason:** `misses_` is a plain `uint64_t`. `get()` is called concurrently under a **shared** lock, which permits many threads to be inside at once. The increment is a read-modify-write with no synchronization (unlike `hits_`, which is `std::atomic`).
**Consequence:** Undefined behavior. Lost updates, corrupted counter, and the compiler is free to assume the value never changes between load and store (e.g., hoist the read, duplicate the increment, optimize the write away).
**Fix:** Make it atomic, matching `hits_`:
```cpp
std::atomic<uint64_t> misses_{0};
// ...
misses_.fetch_add(1, std::memory_order_relaxed);
```
(Alternative: a dedicated atomic `Counter` for both, but the point is: plain `++` is the race.)

### 2. `size()` reads `map_` without any lock
**Location:** `size()` — `return map_.size();`
**Reason:** No lock is acquired at all, while `get_or_load()` (insert) and `evict()` (erase) mutate `map_` concurrently. `unordered_map::size()` is not thread-safe against concurrent modification.
**Consequence:** Undefined behavior — torn/corrupted internal state read (hash table buckets, node count), possible crash or a nonsense size.
**Fix:**
```cpp
size_t size() {
    std::shared_lock lk(mu_);
    return map_.size();
}
```

## Lifetime bugs

### 3. `peek()` returns a dangling reference
**Location:** `peek()` — `return *map_.at(k);`
**Reason:** The returned `const Entry&` escapes the scope of `shared_lock`. The entry object is kept alive **only** by the `shared_ptr` stored in `map_`. The moment the caller holds the reference, another thread can:
- `evict(k)` → drops the map's `shared_ptr`; if the caller had no other reference, the `Entry` is destroyed → **use-after-free**; or
- `get_or_load(k)` → `map_[k] = e` replaces the map's `shared_ptr` with a *different* entry, dropping the old one.

The function gives the caller no way to extend the entry's lifetime — it's an implicit, unbounded promise that holds no guarantee.
**Consequence:** Read of freed memory / UB in the caller, often a crash deep in `Entry` usage or a silent memory corruption.
**Fix:** Return ownership so the caller keeps the entry alive:
```cpp
std::shared_ptr<Entry> peek(const std::string& k) {
    std::shared_lock lk(mu_);
    auto it = map_.find(k);
    if (it == map_.end()) return nullptr;   // or throw, by design choice
    return it->second;
}
```
(Also note: `map_.at(k)` throws `std::out_of_range` for missing keys — decide explicitly whether that's intended.)

### 4. `for_each()` passes references that dangle after the call
**Location:** `for_each()` — `f(*v)`
**Reason:** The callback receives `const Entry&` valid only while the shared lock is held. If the callback stores the reference (e.g., to process asynchronously, or to pass into another function that outlives the call), the entry can be evicted/overwritten after `for_each` returns.
**Consequence:** Dangling reference → UB, same as #3.
**Fix:** Pass `shared_ptr<Entry>` so the callback can retain the entry:
```cpp
void for_each(const std::function<void(const std::shared_ptr<Entry>)>& f) {
    std::shared_lock lk(mu_);
    for (auto& [k, v] : map_) f(v);
}
```

### 5. `get_or_load()` violates the "one Entry per key" invariant (double-load / overwrite)
**Location:** `get_or_load()` — the load outside the lock + unconditional `map_[k] = e;`
**Reason:** Thread A and thread B both miss, both call the slow `load_from_disk(k)` **without** the lock, then both acquire the unique lock and both write `map_[k] = e` with their own distinct `Entry` objects. The second write clobbers the first, but the first thread returns its own (now-obsolete) pointer.
**Consequence:**
- The invariant "each key maps to exactly one Entry; callers compare Entry pointers" is broken: two different `Entry` objects exist for one key, and callers holding the discarded pointer compare unequal to `get(k)`'s result.
- Cache stampede: N threads each do a full disk load for the same key.
- The discarded entry is kept alive by the caller's returned `shared_ptr`, so the memory cost is paid, but the identity guarantee is destroyed.
**Fix:** Re-check under the lock (simple, correct, but still allows duplicate loads):
```cpp
std::shared_ptr<Entry> get_or_load(const std::string& k) {
    if (auto e = get(k)) return e;
    auto e = std::make_shared<Entry>(load_from_disk(k));
    {
        std::unique_lock lk(mu_);
        auto it = map_.find(k);
        if (it != map_.end()) return it->second;   // someone beat us; discard ours
        map_.insert({k, e});
        return e;
    }
}
```
For the cache-stampede case itself, use a single-flight pattern (a `key → pending future/shared_ptr` map under the lock, so only one thread loads while others wait on a condition variable), but the re-check above is the minimum correct fix.

## Deadlocks

### 6. `for_each()` callback calling `get_or_load()` — re-entrancy on `shared_mutex`
**Location:** `for_each()` (the documented usage: "callers use for_each to refresh stale entries by calling get_or_load() from f")
**Reason:** `for_each` invokes `f` while still holding a `shared_lock` on `mu_`. When the callback calls `get_or_load()` → `get()`, it tries to acquire a **second** `shared_lock` on the same mutex. Re-acquiring a shared lock from the same thread is undefined behavior on `std::shared_mutex` (it is not re-entrant); in practice this self-deadlocks. Even if `get()` returned, `get_or_load()` then needs a `unique_lock` while the thread still holds its `shared_lock` — a `unique_lock` can never be acquired while any shared lock is held, and the same thread can never release it → guaranteed deadlock.
**Consequence:** Deadlock of the calling thread (and potentially the whole cache, since the thread holds a shared lock that also blocks all writers).
**Fix:** Do the re-loading **outside** the lock — snapshot keys/entries, release, then act:
```cpp
void for_each(const std::function<void(const std::shared_ptr<Entry>)>& f) {
    std::vector<std::shared_ptr<Entry>> snap;
    {
        std::shared_lock lk(mu_);
        for (auto& [k, v] : map_) snap.push_back(v);
    }
    for (auto& e : snap) f(e);
}
```
This also fixes the lifetime issue in #4 in one stroke. Alternatively, document the constraint that callbacks must not call back into the cache — but the design the comment implies requires the lock-free callback form.

## Summary table

| # | Method | Class | Issue |
|---|--------|-------|-------|
| 1 | `get()` | Data race | `misses_++` on non-atomic field |
| 2 | `size()` | Data race | Unlocked read of `map_` |
| 3 | `peek()` | Lifetime | Returns reference to entry whose lifetime the caller doesn't control → dangling after `evict`/overwrite |
| 4 | `for_each()` | Lifetime | `const Entry&` in callback dangles after lock release |
| 5 | `get_or_load()` | Lifetime/Invariant | Double load + unconditional overwrite → two Entry objects per key, stale pointers |
| 6 | `for_each()` → `get_or_load()` | Deadlock | Re-entrant `shared_lock` (UB/self-deadlock) and `unique_lock` while holding `shared_lock` |

The single most consequential combination is **#6 + #4 + #3**: the documented refresh pattern deadlocks, and if re-entrancy were "fixed" by some other means, the references handed to the callback would still dangle once the lock dropped. The clean fix is one unified design: `for_each` snapshots `shared_ptr`s, releases the lock, and callbacks receive ownership; `peek` returns `shared_ptr<Entry>`; `get_or_load` re-checks under the lock (or uses single-flight); `misses_` becomes atomic; `size()` takes the shared lock.

### Answer B

The working directory contains no project files (just `.home/.pi`), so I'm reviewing the snippet as given. Below is the full analysis.

## Data races

**1. `misses_++` in `get()` — data race (the clear UB one)**
- Location: `get()`, the `misses_++;` line (while holding a `shared_lock`).
- Reason: `misses_` is a plain `uint64_t`, and `get()` is called concurrently from many reader threads under a *shared* (read) lock. Multiple threads read-modify-write the same memory concurrently — not synchronized, not atomic. Note the asymmetry with `hits_` (atomic).
- Consequence: undefined behavior; lost increments; garbage miss stats.
- Fix: make it atomic and fetch-add, e.g. `std::atomic<uint64_t> misses_{0};` + `misses_.fetch_add(1, std::memory_order_relaxed);`. (And consider exposing a `misses()` accessor — there is currently no way to read it.)

**2. `size()` — unsynchronized read of `map_`**
- Location: `size()` (`return map_.size();`, no lock at all).
- Reason: concurrent `evict()` / `get_or_load()` insert/overwrite (`map_[k]`, `erase()`) run under `unique_lock`, so this reads the map's internals without synchronization.
- Consequence: data race on the `unordered_map` → UB, possibly a torn size, crash.
- Fix: `std::shared_lock lk(mu_); return map_.size();`

**3. `get_or_load()` — duplicate-Entry race (logic race, not a C++ data race)**
- Location: `get_or_load()`, the `if (auto e = get(k)) return e; ... map_[k] = e; return e;` sequence.
- Reason: two threads both miss, both call the slow `load_from_disk(k)` outside the lock, both then take the unique lock. Thread A stores its `e_A`; thread B then *overwrites* with `e_B` — but both return their own local `e`. The map ends up holding `e_B` while callers hold `e_A`.
- Consequence: the key maps to **two distinct `Entry` objects** in the same cache, violating the stated invariant and breaking callers that compare `Entry*`. Also causes a wasted disk load per racing thread (benign, but the pointer-identity break is not).
- Fix: double-check under the unique lock:

```cpp
if (auto e = get(k)) return e;
auto e = std::make_shared<Entry>(load_from_disk(k));
std::unique_lock lk(mu_);
if (auto it = map_.find(k); it != map_.end())   // someone else won the race
    return it->second;                          // return the winner's object
map_[k] = e;
return e;
```
(Duplicate disk loads may still happen — accepted, per the comment; correctness is restored by the re-check.)

## Lifetime bugs

**1. `peek()` returns a reference that outlives the lock — dangling.**
- Location: `peek()` (`return *map_.at(k);`).
- Reason: the returned `const Entry&` is bound into the `Entry` owned by the map's `shared_ptr`. The lock is released at return, so a concurrent `evict(k)` (or a replaced entry, or the last holder dropping) destroys the `Entry` **while the caller still holds the reference**.
- Consequence: use-after-free.
- Fix: return `std::shared_ptr<Entry>` by value (copy the `shared_ptr` from the map, or `nullptr` when absent). This keeps the `Entry` alive for the caller. (Changing the signature is unavoidable — a non-owning `const Entry&` cannot be made safe across a released shared lock.)

**2. `for_each()` — iterating and handing out references without keeping entries alive.**
- Location: `for_each()` (`for (auto& [k, v] : map_) f(*v);`).
- Reason: the caller's callback (`f`) is the documented way to refresh stale entries by calling `get_or_load()`, but the callback can also call `evict()` / `size()` / `get_or_load()` on the *same* map. Two lifetime-class problems:
  - `f` erasing `k` mutates `map_` mid-iteration → iterator invalidation → UB.
  - An erased/replaced entry's `Entry` is destroyed, so any `const Entry&` held in/after the callback dangles.
- Consequence: iterator-invalidation UB and dangling references.
- Fix: take a snapshot of the shared pointers under the lock, release the lock, then call `f(*entry)` on the snapshot. The snapshot keeps every `Entry` alive for the whole loop even if the map changes concurrently.

## Deadlocks

**1. `for_each()` + documented callback usage — self-deadlock / UB.**
- Location: `for_each()`, holding `shared_lock lk(mu_)` while invoking `f`, where the comment says callers call `get_or_load()` (or `evict()`) from `f`.
- Reason: the thread already holds the shared lock, then:
  - `get()` inside `get_or_load()` acquires a **second shared lock** on the same `std::shared_mutex` — re-entrant shared locking is undefined behavior (practically a self-deadlock).
  - After a miss, `get_or_load()` acquires a **unique lock while the same thread holds a shared lock** — undefined behavior, practically an immediate self-deadlock (you can't be granted exclusive access while you are a reader).
  - A callback calling `evict()` hits the same unique-lock-while-holding-shared problem.
- Consequence: any caller doing what the comment instructs hangs its own thread (or worse).
- Fix: release the lock before calling `f` — snapshot the entries (e.g. `std::vector<std::shared_ptr<Entry>>`), copy the lock, then iterate the snapshot and call `f`. This also fixes the iterator-invalidation problem above.

**2. `for_each()` long-held shared lock → writer starvation (liveness).**
- Location: same `for_each()`.
- Reason: the shared lock is held for the entire duration of every callback, including slow callbacks / nested calls into the cache. Writers (`evict()`, `get_or_load()` final insertion) then block for an unbounded time.
- Consequence: evict/load latency grows with callback duration; writers can be starved indefinitely.
- Fix: same snapshot fix — hold the lock only to copy the `shared_ptr`s (microseconds), never across user code.

**3. `peek()` short lock but returned reference — not a deadlock, but flagged under lifetime above.**

## Minor observations (not races)

- `peek()` uses `map_.at(k)` → throws `std::out_of_range` for absent keys. Fine if intentional, but it makes the lifetime fix the natural place to switch to a find-based version.
- No `misses()` accessor exists; the miss counter (once atomic) is invisible.
- `get_or_load()`'s initial `get(k)` miss still counts a miss even when another thread is about to make this a hit; acceptable.
- `hits_`/`misses_` stats are not strongly consistent across each other (relaxed ordering) — fine for stats, don't rely on exact cross-counter consistency.

## Corrected skeleton

```cpp
class Cache {
    std::shared_mutex mu_;
    std::unordered_map<std::string, std::shared_ptr<Entry>> map_;
    std::atomic<uint64_t> hits_{0};
    std::atomic<uint64_t> misses_{0};

public:
    std::shared_ptr<Entry> get(const std::string& k) {
        std::shared_lock lk(mu_);
        auto it = map_.find(k);
        if (it != map_.end()) { hits_.fetch_add(1, std::memory_order_relaxed); return it->second; }
        misses_.fetch_add(1, std::memory_order_relaxed);
        return nullptr;
    }

    std::shared_ptr<Entry> get_or_load(const std::string& k) {
        if (auto e = get(k)) return e;
        auto e = std::make_shared<Entry>(load_from_disk(k));
        std::unique_lock lk(mu_);
        if (auto it = map_.find(k); it != map_.end())   // someone else won the race
            return it->second;
        map_[k] = e;
        return e;
    }

    std::shared_ptr<Entry> peek(const std::string& k) {  // was: const Entry&
        std::shared_lock lk(mu_);
        auto it = map_.find(k);
        return it == map_.end() ? nullptr : it->second;
    }

    void evict(const std::string& k) { std::unique_lock lk(mu_); map_.erase(k); }

    size_t size() { std::shared_lock lk(mu_); return map_.size(); }

    void for_each(const std::function<void(const Entry&)>& f) {
        std::vector<std::shared_ptr<Entry>> snapshot;
        {
            std::shared_lock lk(mu_);
            snapshot.reserve(map_.size());
            for (auto& [k, v] : map_) snapshot.push_back(v);
        }
        for (auto& e : snapshot) f(*e);   // lock released; entries kept alive
    }

    uint64_t hits() const { return hits_.load(std::memory_order_relaxed); }
    uint64_t misses() const { return misses_.load(std::memory_order_relaxed); }
};
```

**Key takeaways:** (a) `misses_` and `size()` are genuine data races; (b) `get_or_load()` violates the one-Entry-per-key invariant under concurrent misses — the double-check under the unique lock is the required fix; (c) `peek()` returning a reference into a lock-guarded container is a use-after-free; (d) `for_each()` must not hold the shared lock across user callbacks — snapshot under the lock, then invoke `f` lock-free.

### Answer C

**Thread‑Safety & Lifetime Checklist**

| Location | What’s wrong | Why it matters | Consequence | Fix |
|----------|--------------|----------------|--------------|-----|
| **`misses_++` in `Cache::get()`** | `misses_` is a plain `uint64_t`, not atomic. | Concurrent threads can update it at the same time → data race. | Lost miss counts; undefined behaviour (UB). | Make `misses_` atomic (`std::atomic<uint64_t>`), or protect it with `mu_`. |
| **`size()`** | Calls `map_.size()` without holding `mu_`. | Map may be modified while `size()` reads the counter → data race. | UB / wrong size. | Acquire `std::shared_lock lk(mu_)` before `return map_.size();`. |
| **`peek()`** | Returns a raw `Entry&` that can outlive the object. | If another thread `evict`s the key, the `shared_ptr` in the map is destroyed → the reference dangles. | Use-after-free. | Return `std::shared_ptr<Entry>` (or keep the lock while using the reference). |
| **`for_each()`** | Holds a `std::shared_lock` while iterating, but calls `f(*v)` which may invoke any cache method. | `f` can call `get_or_load`, `evict`, etc. These methods try to acquire `mu_` again (shared or unique). This causes a **deadlock** (shared lock is non‑recursive). | The thread blocks forever. | 1. Document that `f` **must not** use the cache. **OR** 2. Iterate over a snapshot: copy all `shared_ptr<Entry>` into a local vector while holding the lock, release the lock, then invoke `f`. |
| **`get_or_load()`** | Double‑checked pattern without re‑checking after acquiring the lock. | Between the initial `get(k)` and the `unique_lock`, another thread may insert the same key. The first thread loads the entry, inserts it, and overwrites the entry from the second thread. The caller receives a pointer (`e1`) that is **not** the one in the map (`e2`). | Caller holds a stale or duplicate entry; violates “each key maps to exactly one Entry”. | After acquiring `unique_lock`, re‑check: `<br>``auto it = map_.find(k);`<br>`if (it != map_.end()) return it->second;`<br>`map_[k] = e;` |
| **`for_each()` & `peek()` lifetime** | The `Entry` objects are owned by `std::shared_ptr`s stored in the map. | Even if `peek()` returns a `shared_ptr`, other threads might evict the key, dropping the last reference and destroying the object while callers still hold the `shared_ptr`. | Callers may observe a destroyed object (use‑after‑free). | Return `std::shared_ptr<Entry>` and keep it alive; or protect usage with the lock. |
| **`get_or_load()` load‑time exception** | `load_from_disk(k)` may throw. The exception propagates while the lock is **not** held. | No race here, but if `load_from_disk` leaks resources or leaves the cache partially updated, callers may see inconsistent state. | Not a data race, but a potential resource leak. | Wrap the load in a try/catch, and if an exception occurs, do **not** modify the map; ensure no side‑effects. |
| **`hits_`** | Uses `memory_order_relaxed`. | For simple counters this is fine; no ordering with `misses_` required. | N/A | No change needed. |
| **`evict()`** | Acquires `unique_lock` correctly. | None. | N/A | N/A |

---

### Quick‑Fix Summary

```cpp
class Cache {
    std::shared_mutex mu_;
    std::unordered_map<std::string, std::shared_ptr<Entry>> map_;
    std::atomic<uint64_t> hits_{0};
    std::atomic<uint64_t> misses_{0};        // ← atomic

public:
    std::shared_ptr<Entry> get(const std::string& k) {
        std::shared_lock lk(mu_);
        auto it = map_.find(k);
        if (it != map_.end()) {
            hits_.fetch_add(1, std::memory_order_relaxed);
            return it->second;
        }
        misses_.fetch_add(1, std::memory_order_relaxed);
        return nullptr;
    }

    std::shared_ptr<Entry> get_or_load(const std::string& k) {
        if (auto e = get(k)) return e;
        auto e = std::make_shared<Entry>(load_from_disk(k));
        std::unique_lock lk(mu_);
        // re‑check
        if (auto it = map_.find(k); it != map_.end())
            return it->second;
        map_[k] = e;
        return e;
    }

    std::shared_ptr<Entry> peek(const std::string& k) {
        std::shared_lock lk(mu_);
        return map_.at(k);   // returns shared_ptr, not raw ref
    }

    void evict(const std::string& k) {
        std::unique_lock lk(mu_);
        map_.erase(k);
    }

    size_t size() const {
        std::shared_lock lk(mu_);
        return map_.size();
    }

    void for_each(const std::function<void(const Entry&)>& f) {
        // snapshot copy to avoid deadlock & iterator invalidation
        std::vector<std::shared_ptr<Entry>> snapshot;
        {
            std::shared_lock lk(mu_);
            snapshot.reserve(map_.size());
            for (auto& kv : map_) snapshot.emplace_back(kv.second);
        }
        for (auto& p : snapshot) f(*p);
    }

    uint64_t hits() const { return hits_.load(std::memory_order_relaxed); }
    uint64_t misses() const { return misses_.load(std::memory_order_relaxed); }
};
```

With these changes all data races are eliminated, the lifetime of returned entries is safe, and the deadlock risk in `for_each` is removed. The cache now guarantees a single `Entry` per key and consistent statistics.

### Answer D

**Cache is not safe for concurrent use**

### 1. Data race on `misses_`
*Location*: `Cache::get` – `misses_++;`
*Reason*: `misses_` is a plain `uint64_t`. `get` holds a `std::shared_lock`. A shared lock allows many readers concurrently, so `misses_++` is executed concurrently by several threads. `hits_` is atomic, `misses_` is not.
*Consequence*: undefined behaviour, lost updates, torn writes.
*Fix*: make it `std::atomic<uint64_t> misses_{0}` or protect the increment with an exclusive lock. The same counter should be updated under the same synchronisation as `hits_`.

### 2. Unsynchronised read of the map
*Location*: `size()` – `return map_.size();`
*Reason*: no lock is taken. `map_` is mutated by `evict`/`get_or_load` under `unique_lock`.
*Consequence*: data race on `unordered_map`, UB.
*Fix*: acquire a shared lock:
```cpp
size_t size() const { std::shared_lock lk(mu_); return map_.size(); }
```

### 3. Duplicate load / non-unique Entry in `get_or_load`
*Location*: `Cache::get_or_load`
*Reason*: check-then-act outside the exclusive lock.
```
if (auto e = get(k)) return e;          // shared lock released
auto e = std::make_shared<Entry>(load_from_disk(k)); // slow, no lock
std::unique_lock lk(mu_);
map_[k] = e;
```
Between the `get` and the `unique_lock` another thread can insert the same key. `map_[k]=e` overwrites an existing entry without re-checking.
*Consequence*: two different `Entry` objects for the same key can exist, duplicate expensive loads, callers comparing pointers will see different objects, invariant “one Entry per key” is broken.
*Fix*: do the whole check-load-insert under exclusive access or re-check under the exclusive lock:
```cpp
std::unique_lock lk(mu_);
auto it = map_.find(k);
if (it != map_.end()) return it->second;
auto e = std::make_shared<Entry>(load_from_disk(k));
map_[k] = std::move(e);
return map_[k];
```
If loading must stay outside the lock, re-check after acquiring `unique_lock` and return the existing entry if it appeared.

### 4. Lifetime bug – `peek` returns a reference
*Location*: `peek(const std::string& k)` – `return *map_.at(k);`
*Reason*: the lock is released before the caller can use the reference. The `Entry` is owned by a `shared_ptr` stored in `map_`. If `evict` removes the entry, the `shared_ptr` is destroyed. If no other references exist the `Entry` is destroyed while the caller still holds `const Entry&`.
*Consequence*: dangling reference / use-after-free.
*Fix*: return a `shared_ptr<Entry>` or a copy, not a reference. `std::shared_ptr<Entry> peek(...)` with the lock held, or return `*map_.at(k)` only while the lock is held.

### 5. Deadlock / re-entrancy in `for_each`
*Location*: `for_each(const std::function<void(const Entry&)>& f)`
*Reason*: the method holds a `shared_lock` for the whole iteration and calls user code `f(*v)` while the lock is held. `f` may call any `Cache` method. `get`/`get_or_load` try to acquire the same `shared_mutex` again. `shared_mutex` is not recursive, so the same thread deadlocks on a second acquisition. Even from another thread the shared lock blocks the exclusive lock needed by `get_or_load`/`evict`.
*Consequence*: deadlock / writer starvation.
*Fix*: snapshot under lock, release, then invoke callbacks:
```cpp
std::vector<std::shared_ptr<Entry>> snapshot;
{ std::shared_lock lk(mu_); for (auto& p: map_) snapshot.push_back(p.second); }
for (auto& e : snapshot) f(*e);
```
Pass a `shared_ptr`/`Entry` by value, not a reference that outlives the lock.

### 6. Lifetime of references passed to `f`
*Location*: `for_each` – `f(*v)`
*Reason*: `f` receives `const Entry&` that refers to an object owned by the map. After `for_each` returns the lock is released and the entry can be evicted.
*Consequence*: dangling reference if the caller stores it.
*Fix*: pass a `shared_ptr<Entry>` to the callback, or copy the object.

Additional notes
* `peek` uses `map_.at(k)` which throws if the key is absent. Check existence first.
* `size()` is not `const`.
* `for_each` holding the lock for the whole user callback is a bad practice – it prevents writers and invites deadlock.

These changes make the cache truly thread-safe and preserve the “exactly one Entry per key” invariant.

### Answer E

## Data races

**1. `misses_` — non-atomic counter in `get()`**
- **Location:** `uint64_t misses_ = 0;` and `misses_++;` in `get()`
- **Reason:** `get()` only takes a `shared_lock`, so many threads execute `misses_++` concurrently. A read-modify-write on a non-atomic variable is a data race. (The lock is irrelevant here — shared locks don't exclude other readers.)
- **Consequence:** Undefined behavior; in practice lost increments and corrupted counts.
- **Fix:** `std::atomic<uint64_t> misses_{0};` with `misses_.fetch_add(1, std::memory_order_relaxed);`

**2. `size()` reads `map_` unlocked**
- **Location:** `size_t size() { return map_.size(); }`
- **Reason:** `get_or_load` inserts and `evict` erases while other threads call `size()`. Reading the map while it is mutated is a data race on the map's internals.
- **Consequence:** UB — crashes or inconsistent sizes under concurrent mutation.
- **Fix:** `std::shared_lock lk(mu_); return map_.size();`

## Lifetime bugs

**3. `peek()` returns a reference whose lifetime is not guaranteed**
- **Location:** `const Entry& peek(const std::string& k)`
- **Reason:** The reference escapes the lock scope. The entry is kept alive only by the map's `shared_ptr`; after `peek` returns, a concurrent `evict(k)` (or the replacement write in `get_or_load`) drops the map's reference. If the caller holds no other `shared_ptr`, the `Entry` is destroyed and the returned reference dangles.
- **Consequence:** Use-after-free in callers (UB, heap corruption, crashes).
- **Fix:** Return `std::shared_ptr<Entry>` so the caller owns the lifetime (or return a copy). Never return a reference to an object you don't keep alive.

**4. `for_each` passes raw references into the callback**
- **Location:** `for (auto& [k, v] : map_) f(*v);`
- **Reason:** Same class of bug: the callback may store the `const Entry&`; after the loop the lock is released and another thread can `evict` the entry, destroying it.
- **Consequence:** Dangling references in the callback if it uses them after the call.
- **Fix:** Pass `const std::shared_ptr<Entry>&` (or by value) so the callback owns the lifetime, or at minimum document that the reference is only valid during the call.

**5. `get_or_load` breaks the "one Entry per key" invariant (check-then-act race)**
- **Location:** `get_or_load()` — between `get(k)` and `std::unique_lock lk(mu_)`
- **Reason:** Two threads can both miss, each load from disk (slow, deliberately outside the lock — wide window), and then both execute `map_[k] = e`. The last writer wins in the map, but each caller gets a *different* `Entry*`.
- **Consequence:** Two live `Entry` objects for one key; the loser leaks (no one holds it); callers comparing `Entry` pointers for the same key see different pointers, violating the documented invariant; the pre-existing entry is destroyed by the replacement.
- **Fix:** Single-flight per key. Simplest correct version (load under the write lock; serializes loads but is safe):

```cpp
std::shared_ptr<Entry> get_or_load(const std::string& k) {
    std::unique_lock lk(mu_);
    if (auto it = map_.find(k)) return it->second;
    auto e = std::make_shared<Entry>(load_from_disk(k));
    map_[k] = e;
    return e;
}
```

  For performance, use a per-key in-flight marker (e.g., a placeholder `shared_ptr` or per-key `std::future`/mutex) so concurrent loaders for the same key wait for the first loader's result instead of duplicating work.

## Deadlocks

**6. `for_each` + callback calling `get_or_load` / `evict` — self-deadlock**
- **Location:** `for_each()` (holds `std::shared_lock` while calling `f`) + the documented usage of calling `get_or_load()` from `f`
- **Reason:** The callback runs while the thread holds a *shared* lock. On a miss, `get_or_load` tries to acquire a `unique_lock` (exclusive) on the same mutex. A thread cannot upgrade shared → exclusive: it waits for the shared lock *it itself* to release. (The standard defines this re-entrant exclusive lock as UB; in practice it is an infinite self-wait.) `f` calling `evict()` deadlocks the same way. The hit path is safe (shared_lock is re-entrant), so the deadlock only fires on a miss — a time bomb.
- **Consequence:** The callback thread hangs forever, and because it still holds the shared lock, every other thread blocked on the mutex also stalls — the whole cache freezes.
- **Fix:** Never call locking cache methods from inside `for_each`. Take a snapshot under the lock, then invoke the callback outside of it:

```cpp
void for_each(const std::function<void(const std::shared_ptr<Entry>)>& f) {
    std::shared_lock lk(mu_);
    std::vector<std::shared_ptr<Entry>> snapshot;
    for (auto& [k, v] : map_) snapshot.push_back(v);
    lk.unlock();
    for (auto& v : snapshot) f(v);
}
```

Note the intended "refresh stale entries" pattern is broken twice over: besides the deadlock on a miss, `get_or_load` on an *existing* key simply returns the cached entry and never actually reloads it — so the documented refresh never works. A proper refresh needs an explicit `reload()`/`refresh()` API that replaces the entry while the caller's `shared_ptr` copy keeps the old one alive.

### Answer F

I reviewed the snippet. There's no source file in `/work`, so this is based on the code you pasted. Here's the full set of findings.

## Data races

**1. `misses_` incremented under the shared lock (`get()`)**
- Location: `misses_++;` in `get()`
- Reason: `get()` holds only a `shared_lock`, and any number of threads can be inside it simultaneously. `misses_` is a plain `uint64_t`, so concurrent increments race (read–modify–write).
- Consequence: lost/garbage increments — undefined behavior, and the count is unreliable.
- Fix: `std::atomic<uint64_t> misses_{0};` with `misses_.fetch_add(1, std::memory_order_relaxed);`

**2. `size()` reads `map_` with no lock**
- Location: `size_t size() { return map_.size(); }`
- Reason: unsynchronized read of an `unordered_map` while concurrent `get_or_load`/`evict` mutate it (find/insert/erase can rehash and free nodes).
- Consequence: data race, torn/stale `size()`, or crash/UB inside `unordered_map`.
- Fix: take a `std::shared_lock` before reading.

## Lifetime bugs

**3. `peek()` returns a reference to a map-owned `Entry`**
- Location: `peek()`
- Reason: the `shared_lock` is released on return. The caller keeps `const Entry&` after the function returns. If another thread calls `evict(k)`, the entry is destroyed and the reference dangles → use-after-free.
- Also: `map_.at(k)` throws `std::out_of_range` for absent keys (undocumented).
- Fix: return `std::shared_ptr<Entry>` (copy out the shared_ptr); keep the reference only while the lock is held if you truly need an `Entry&`, or document the constraint.

**4. `for_each()` iterates under a lock but calls user `f` while holding it**
- Location: `for_each()`
- Reason: `f` receives `*v` and is told to refresh entries via `get_or_load()`. Because the lock is held across the call, see the deadlock below; the API also invites reentrancy that can't be supported safely.
- Fix: snapshot `{k, v}` (or just the `shared_ptr`s) under the lock, release the lock, then invoke `f` on the snapshot. That also removes the `misses_`/`hits_` reentrancy concern.

## Invariant / correctness bug

**5. `get_or_load()` breaks the "one Entry per key" contract**
- Location: `get_or_load()` — `map_[k] = e; return e;`
- Reason: two threads both miss the same key; both skip the first `get()` guard (both see absent), both `load_from_disk(k)`, then race through the unique lock. The second thread overwrites the entry, so the map no longer contains the first thread's `Entry` and the two callers get two different `Entry*`s for the same key.
- Consequence: callers comparing `Entry*` disagree; the "each key maps to exactly one Entry object" invariant is broken; the first entry is silently discarded.
- Fix: double-check under the lock:
  ```cpp
  auto e = get(k);
  if (e) return e;
  auto e2 = std::make_shared<Entry>(load_from_disk(k));
  std::unique_lock lk(mu_);
  auto it = map_.find(k);
  if (it != map_.end()) return it->second;   // another thread won
  map_[k] = e2;
  return e2;
  ```
  (Also note the deliberate outside-the-lock load means duplicated disk loads across racing threads — a per-key "in-flight" placeholder or single-flight loader would serialize that; not a correctness bug after the double-check.)

## Deadlocks

**6. `for_each()` + `f` calling `get_or_load()` on a missing key → self-deadlock**
- Location: `for_each()` / `get_or_load()`
- Reason: `for_each` holds `shared_lock`; `get_or_load` on a miss eventually needs `std::unique_lock lk(mu_)`. A thread holding a shared lock cannot acquire the unique lock (it waits for all shared holders, including itself) → the thread blocks forever. The comment says this is the intended usage.
- Consequence: permanent hang of that thread; if it is on a thread pool, the pool wedges.
- Fix: don't hold the lock while calling `f` (snapshot first), or make `f`'s contract forbid lock-needing calls (e.g., only `peek`/`get`), or have `for_each` collect keys and let callers re-enter `get_or_load` after release.

**7. `for_each()` + `f` calling `evict()` (or any unique-lock path) → self-deadlock**
- Location: `for_each()` / `evict()`
- Reason: same mechanism as #6 — unique lock while the same thread holds a shared lock.
- Fix: same as #6.

**8. `for_each()` holds the lock across slow user code generally**
- Location: `for_each()`
- Reason: holding a `shared_lock` across a call to `f` blocks every `evict()` and (post-fix) every `size()`/`evict(k)` for the duration of `f`; slow `f` serializes the whole cache. Not a hard deadlock, but a liveness/latency problem.
- Fix: snapshot and call `f` outside the lock.

A note on the benign case: the hit path of `get_or_load()` inside `for_each` is safe — acquiring an additional *shared* lock while already holding one is legal for `shared_mutex` (recursive shared locking is allowed; only the unique upgrade deadlocks).

## Minor

- `hits_` is incremented under `shared_lock` in `get()` — unnecessary; it's already atomic and usable without the lock. Harmless but redundant.
- `misses_` has no getter; if you keep it, make it atomic and add a `misses()` getter.
- `hits_`/`hits()` use `memory_order_relaxed` — fine for a counter, but be aware `hits()` may observe a slightly stale value.

## Suggested corrected skeleton

```cpp
class Cache {
    std::shared_mutex mu_;
    std::unordered_map<std::string, std::shared_ptr<Entry>> map_;
    std::atomic<uint64_t> hits_{0};
    std::atomic<uint64_t> misses_{0};
public:
    std::shared_ptr<Entry> get(const std::string& k) {
        std::shared_lock lk(mu_);
        auto it = map_.find(k);
        if (it != map_.end()) {
            hits_.fetch_add(1, std::memory_order_relaxed);
            return it->second;
        }
        misses_.fetch_add(1, std::memory_order_relaxed);
        return nullptr;
    }
    std::shared_ptr<Entry> get_or_load(const std::string& k) {
        if (auto e = get(k)) return e;
        auto e = std::make_shared<Entry>(load_from_disk(k));
        std::unique_lock lk(mu_);
        auto it = map_.find(k);
        if (it != map_.end()) return it->second;
        map_[k] = e;
        return e;
    }
    std::shared_ptr<Entry> peek(const std::string& k) {
        std::shared_lock lk(mu_);
        auto it = map_.find(k);
        return it == map_.end() ? nullptr : it->second;
    }
    void evict(const std::string& k) { std::unique_lock lk(mu_); map_.erase(k); }
    size_t size() { std::shared_lock lk(mu_); return map_.size(); }
    void for_each(const std::function<void(const Entry&)>& f) {
        std::shared_lock lk(mu_);
        std::vector<std::reference_wrapper<Entry>> snap; // or copy shared_ptrs
        for (auto& [k, v] : map_) snap.emplace_back(*v);
        lk.unlock();
        for (const auto& v : snap) f(v);
    }
    uint64_t hits() const { return hits_.load(std::memory_order_relaxed); }
};
```

(For the snapshot in `for_each`, copying `shared_ptr<Entry>`s is safer than `reference_wrapper` if `f` must not run while the map changes; the entry itself stays alive via the shared_ptr regardless of `evict`.)

The headline issues are **#5** (two entries per key), **#6/#7** (self-deadlock from `for_each` → `get_or_load`/`evict`), **#1/#2** (races on `misses_` and unguarded `size()`), and **#3** (dangling reference in `peek()`).

### Answer G

I have the code to review (the repo contains no source — the snippet in the prompt is the entire subject). The harness has no shell/exec tool, so this review is by careful inspection rather than TSan runs. Findings, ordered by severity:

## Summary

| # | Category | Location | Severity |
|---|----------|----------|----------|
| 1 | Data race | `get()` — `misses_++` under `shared_lock` | Critical |
| 2 | Data race | `size()` — reads `map_` with no lock | Critical |
| 3 | Deadlock / writer starvation | `for_each()` — runs `f` under a shared lock | Critical |
| 4 | Lifetime bug (use-after-free) | `peek()` — returns `const Entry&` | Critical |
| 5 | Invariant violation + duplicate load | `get_or_load()` — unconditional `map_[k] = e` | Critical |
| 6 | Semantic bug (no refresh, no invariant) | `get_or_load()` fast path / `for_each` usage pattern | Medium |

---

### 1. Data race on `misses_` — `get()`, miss branch

```cpp
// in get():
std::shared_lock lk(mu_);
...
misses_++;            // plain uint64_t, executed under a *shared* lock
```

**Reason:** `misses_` is a plain `uint64_t` (member of the class, no `std::atomic`). The miss branch executes while *only* a shared lock is held, and shared locks do not exclude other readers — many threads miss the same key concurrently and execute `misses_++` (read-modify-write, no atomicity) simultaneously. `hits_` was correctly made atomic; `misses_` was not.

**Consequence:** Data race → undefined behavior; counter loses increments (or worse). Any future `misses()` getter races too.

**Fix:**
```cpp
std::atomic<uint64_t> misses_{0};
...
misses_.fetch_add(1, std::memory_order_relaxed);   // mirror hits_
```

### 2. Data race on `map_` — `size()`

```cpp
size_t size() { return map_.size(); }   // no lock at all
```

**Reason:** `map_` is an unsynchronized `std::unordered_map`. Reading `.size()` lock-free is concurrent with `map_[k] = e` / `map_.emplace` / `map_.erase` in other threads that hold the unique lock — a genuine data race (unordered_map is *not* internally synchronized; `.size()` reads internal state).

**Consequence:** UB — arbitrary (possibly garbage) size, crashes, or silently stale results.

**Fix:**
```cpp
size_t size() {
    std::shared_lock lk(mu_);
    return map_.size();
}
```

### 3. Deadlock (+ writer starvation) — `for_each()`

```cpp
void for_each(const std::function<void(const Entry&)>& f) {
    std::shared_lock lk(mu_);
    for (auto& [k, v] : map_) f(*v);     // documented: f calls get_or_load()
}
```

**Reason:** the comment states `f` calls `get_or_load()`, which touches the same mutex:

- `f` → `get_or_load(k)` → `get()` → nested `std::shared_lock lk(mu_)` while the same thread already holds a shared lock. The standard does **not** guarantee nested shared locks succeed; writer-preferring implementations block new shared acquisitions once a writer is pending. If another thread is queued on `unique_lock` (e.g. `evict()` or `get_or_load()`'s insert), this blocks forever → deadlock (thread holds lock #1, stuck in lock #2; writer behind #1).
- Worse: if the key is missing, `get_or_load()` falls through to `std::unique_lock lk(mu_)` — a *unique* lock on a mutex this thread already holds as *shared* — an **unconditional self-deadlock** (no other thread can ever release the held shared lock because this thread is the one waiting on the unique lock).
- Even when it doesn't deadlock immediately, holding the lock across an arbitrary user callback means `evict()` and `get_or_load()` inserts block for the entire duration of `f` (unbounded) — writer starvation/latency.

**Consequence:** hangs/deadlocks; all writers stall. This is the single most dangerous bug, and it is in the documented usage pattern.

**Fix:** never call user code under the lock. Snapshot, release, then iterate:
```cpp
void for_each(const std::function<void(const Entry&)>& f) {
    std::vector<std::shared_ptr<Entry>> snap;
    {
        std::shared_lock lk(mu_);
        snap.reserve(map_.size());
        for (auto& kv : map_) snap.push_back(kv.second);
    }
    for (auto& v : snap) f(*v);
}
```
(If `f` is required to run with cache consistency, impose a contract instead — but the documented usage makes snapshotting the correct choice. Note `f` receives a reference that must **not** be retained past the call.)

### 4. Use-after-free — `peek()`

```cpp
const Entry& peek(const std::string& k) {
    std::shared_lock lk(mu_);
    return *map_.at(k);     // lock released on return; reference escapes
}
```

**Reason:** returns a reference into a `shared_ptr<Entry>` owned by the map. The moment the function returns, the shared lock is gone, but the caller keeps the reference. A concurrent `evict(k)` can erase the entry, dropping the last reference → the `Entry` is destroyed → the caller's stored `const Entry&` dangles → use-after-free. (`for_each` has the same hazard if `f` is allowed to stash the reference; at minimum it must be documented.)

**Consequence:** Undefined behavior — dangling-reference dereference, garbage reads, heap corruption.

**Fix:** keep the entry alive through the hand-off:
```cpp
std::shared_ptr<Entry> peek(const std::string& k) {
    std::shared_lock lk(mu_);
    auto it = map_.find(k);
    if (it == map_.end()) return nullptr;   // or throw, as the API intends
    return it->second;
}
```
(Returning a value/copy is also valid if the `Entry` is cheap to copy.)

### 5. Invariant violation + duplicate work — `get_or_load()`

```cpp
std::shared_ptr<Entry> get_or_load(const std::string& k) {
    if (auto e = get(k)) return e;
    auto e = std::make_shared<Entry>(load_from_disk(k));   // slow, outside lock
    std::unique_lock lk(mu_);
    map_[k] = e;          // unconditional overwrite — breaks the contract
    return e;             // unbounded: may return an entry not in the map
}
```

**Reason:** two threads race to miss the same key. Both load from disk (duplicate, expensive `load_from_disk`). Thread A inserts entry `A` into the map and returns it. Thread B then acquires the unique lock and unconditionally does `map_[k] = e`, **replacing** `A` with `B`. The documented contract — "Each key must map to exactly one Entry object; callers compare Entry pointers" — is broken: `A`'s caller holds a pointer to an `Entry` no longer in the map; callers that compare pointers `A->B` see different objects for the same key. The loser `B` was returned, but the map now points at a *different* entry the loser's caller never sees — silent divergence.

**Consequence:** broken `Entry` identity invariant; wasted duplicated loads (perf + disk pressure); "exactly one Entry per key" never holds.

**Fix:**
```cpp
std::shared_ptr<Entry> get_or_load(const std::string& k) {
    if (auto e = get(k)) return e;
    auto e = std::make_shared<Entry>(load_from_disk(k));
    std::unique_lock lk(mu_);
    auto [it, inserted] = map_.emplace(k, e);
    if (!inserted) return it->second;   // someone else won; discard our load
    return e;
}
```
This preserves the identity invariant (only one `Entry` per key, and it's the one in the map). If duplicate `load_from_disk` calls for the same key are costly, deduplicate the load itself (e.g. per-key `std::promise`/`std::future` or a loading-in-progress slot), keeping the single-writer emplace as the final gate. Note the fast path still returns the existing entry on a hit — which is why the "refresh" below doesn't happen.

### 6. Semantic bug (no refresh) — `for_each` + `get_or_load` combination

The comment on `for_each` says callers use it to refresh stale entries by calling `get_or_load()` from `f`. But `get_or_load()` only loads on a *miss* — for a stale-but-present entry it hits and returns the existing `Entry` unchanged. So:

- The described refresh pattern performs nothing.
- No fresh entry is ever installed; pointer identity stays the same.

**Fix:** if refresh is intended, replace the entry explicitly (under a unique lock, with the load done outside the lock), e.g. add a `refresh(k)`/`replace(k)` path that loads, then inserts/overrides under the lock — with the `emplace`/`insert` winner-keeps discipline from #5, not an unconditional overwrite — and have callers use that from `f` rather than `get_or_load`.

---

## Minor / notes

- **`hits_` / `misses_` ordering:** relaxed `fetch_add`/`load` is fine for statistics — no change needed. Relaxing `hits_` is not a bug.
- **`peek` throws:** `map_.at(k)` throws `std::out_of_range` on a miss; if a "not found" signal is the intended semantic, use `find` + `nullptr` like `get()`.
- **`get_or_load` fast path double-counts correctly** (`get()` bumps `hits_`) — harmless; no change.
- **`load_from_disk` is called concurrently for the same key** (from two losers of the race) with no memoization — wasteful and possibly non-idempotent; see #5 for the dedupe option. It is at least called outside the lock, which is correct and should be preserved.
- **`evict()` itself** (unique lock, `map_.erase`) is correct by inspection — no code change needed beyond what #4/#3 fix around it.
- **`get()`** is otherwise sound: shared lock, `shared_ptr` returned (keep-alive), atomic hits.

## What's correct

`hits_` is atomic (mirror this for `misses_`); `get()` returns `shared_ptr<Entry>` so callers hold a keep-alive; `evict()` and `get_or_load()`'s critical section are under proper locks; `load_from_disk()` is deliberately outside the mutex (right call) — the remaining problems are the ones above.

The three highest-leverage fixes: make `misses_` atomic (#1), add the lock in `size()` (#2), and stop calling `f` under the lock in `for_each` (#3) — each is a one- to two-line change with large payoff, and without #3/#5 the "refresh" and pointer-identity features can never be reliable as written.

### Answer H

I've reviewed the pasted code (no source files exist in the workspace; the snippet is the artifact under review). The code has several concurrency defects. Below is the full report, then a corrected implementation.

## Findings

### 1. Data race — `misses_++` in `get()` (line 12)
- **Reason**: `misses_` is a plain `uint64_t`, mutated while holding only a `std::shared_lock`. Concurrent readers on other keys each execute `misses_++`; the read–modify–write is unsynchronized. (`hits_` is `std::atomic` — the correct pattern — but `misses_` is not.)
- **Consequence**: lost updates and undefined behavior; the miss counter is garbage. There is also no `misses()` accessor to even read it.
- **Fix**: make it `std::atomic<uint64_t> misses_{0}`, increment with `misses_.fetch_add(1, std::memory_order_relaxed)`, and add a `uint64_t misses() const` getter.

### 2. Data race — `size()` (line 28)
- **Reason**: `size()` reads `map_.size()` with **no lock**, while `get_or_load()` inserts and `evict()` erases concurrently. An `unordered_map` read concurrent with structural modification is a data race.
- **Consequence**: undefined behavior / torn size.
- **Fix**: take a `std::shared_lock` before reading `map_.size()` (make it `const`).

### 3. Lifetime bug — `peek()` (lines 23–25)
- **Reason**: returns `const Entry&` into a `map_` element. The shared lock is released when the function returns, so the caller's reference outlives the map. A concurrent `evict(k)` (or a `get_or_load()` that overwrites `map_[k]`) can destroy the `Entry` (the map's `shared_ptr` drops to zero) → dangling reference.
- **Consequence**: use-after-free / crashes.
- **Fix**: return `std::shared_ptr<Entry>` (e.g., `auto it = map_.find(k); ... return it->second;`) so the object stays alive as long as the caller holds the result. Do not return a reference out of a locked structure.

### 4. Deadlock — `for_each()` (lines 30–32)
- **Reason**: `f(*v)` is invoked **while holding the shared lock**. The documented usage is that `f` calls `get_or_load()` to refresh stale entries:
  - Miss path: `get_or_load()` → `std::unique_lock lk(mu_)` while the thread already holds a *shared* lock on the same mutex — exclusive acquisition while owning a shared lock on that mutex cannot succeed; the thread waits forever (deadlock, unconditional).
  - Even on the hit path, `get_or_load()` → `get()` takes another `shared_lock`: recursive shared locking can block indefinitely once another thread is queued for an exclusive lock (e.g., an `evict`), so it can also hang.
  - If `f` calls `evict()`, it takes `unique_lock` while holding `shared_lock` — the same unconditional deadlock.
- **Consequence**: the documented use pattern deadlocks; the cache hangs.
- **Fix**: snapshot entries under the lock, then release it and iterate the snapshot:
  ```cpp
  void for_each(const std::function<void(const Entry&)>& f) {
      std::vector<std::shared_ptr<Entry>> snapshot;
      {
          std::shared_lock lk(mu_);
          snapshot.reserve(map_.size());
          for (auto& [k, v] : map_) snapshot.push_back(v);
      }
      for (auto& v : snapshot) f(*v);   // entries kept alive by the snapshot
  }
  ```

### 5. Writer starvation / long critical section — `for_each()` (lines 31–32)
- **Reason**: the shared lock is held across an arbitrary, possibly slow user callback. All `evict()` calls wait for the callback to finish.
- **Consequence**: eviction (and any writer) is serialized behind a slow `f`; effectively a global stall.
- **Fix**: as above — hold the lock only for the snapshot, not the callback.

### 6. Race — `get_or_load()` TOCTOU / duplicate entry (lines 16–21)
- **Reason**: two threads can both miss (`get()` returns nullptr), both run `load_from_disk(k)` (slow), both acquire the unique lock, and both write `map_[k] = e`. The map retains whichever insert wins, but the two callers receive **different** `Entry` objects for the same key, violating "each key must map to exactly one Entry object; callers compare Entry pointers." It also doubles disk loads.
- **Consequence**: callers comparing pointers see the same key with different `Entry` objects; broken invariant.
- **Fix**: re-check after acquiring the lock (double-checked locking):
  ```cpp
  std::unique_lock lk(mu_);
  auto it = map_.find(k);
  if (it != map_.end()) return it->second;   // lost the race: return the stored entry
  map_[k] = e;
  return e;
  ```

### 7. Secondary semantic race — `evict()` vs in-flight `get_or_load()` (lines 27, 18)
- **Reason**: thread A misses and starts a slow disk load; thread B calls `evict(k)` and erases the entry; thread A finishes the load and inserts the loaded entry afterward — the key is silently resurrected after eviction. All map accesses are synchronized, so this is not a data race, but the update is a lost/resurrected update.
- **Consequence**: eviction may be silently undone.
- **Fix**: the re-check in `get_or_load()` fixes the duplicate-entry case but cannot fully order this race; if it matters, guard the insert with a generation/epoch counter or re-verify existence under the lock and accept that the insert wins (document this). Note that `load_from_disk` happening outside the lock is deliberate and fine for perf; the bug is the unguarded insert, not the placement of the load.

### 8. Minor issues
- `get()` holds the `shared_lock` just to do `hits_.fetch_add` — harmless but unnecessary (atomic counter, no lock needed).
- No `misses()` accessor — add one as part of fix #1.
- `size()` is non-`const` while `hits()` is `const` — cosmetic inconsistency.
- `get()` correctly returns a `shared_ptr` (safe lifetime even if the entry is evicted concurrently); `evict()` correctly takes a `unique_lock`; `hits_` is atomic and `hits()` is fine — these are the parts that are right.

## Corrected implementation

```cpp
class Cache {
    std::shared_mutex mu_;
    std::unordered_map<std::string, std::shared_ptr<Entry>> map_;
    std::atomic<uint64_t> hits_{0};
    std::atomic<uint64_t> misses_{0};
public:
    std::shared_ptr<Entry> get(const std::string& k) {
        std::shared_lock lk(mu_);
        auto it = map_.find(k);
        if (it != map_.end()) {
            hits_.fetch_add(1, std::memory_order_relaxed);
            return it->second;
        }
        misses_.fetch_add(1, std::memory_order_relaxed);
        return nullptr;
    }
    std::shared_ptr<Entry> get_or_load(const std::string& k) {
        if (auto e = get(k)) return e;
        auto e = std::make_shared<Entry>(load_from_disk(k));
        std::unique_lock lk(mu_);
        auto it = map_.find(k);
        if (it != map_.end()) return it->second;  // another thread populated it
        map_[k] = e;
        return e;
    }
    std::shared_ptr<Entry> peek(const std::string& k) {
        std::shared_lock lk(mu_);
        auto it = map_.find(k);
        if (it == map_.end()) throw std::out_of_range(k);
        return it->second;                        // keeps the Entry alive
    }
    void evict(const std::string& k) { std::unique_lock lk(mu_); map_.erase(k); }
    size_t size() const { std::shared_lock lk(mu_); return map_.size(); }
    void for_each(const std::function<void(const Entry&)>& f) {
        std::vector<std::shared_ptr<Entry>> snapshot;
        {
            std::shared_lock lk(mu_);
            snapshot.reserve(map_.size());
            for (auto& [k, v] : map_) snapshot.push_back(v);
        }
        for (auto& v : snapshot) f(*v);
    }
    uint64_t hits() const { return hits_.load(std::memory_order_relaxed); }
    uint64_t misses() const { return misses_.load(std::memory_order_relaxed); }
};
```

Note the `peek()` API change: callers must now cope with `shared_ptr` (and throwing/returning `nullptr` on a miss) instead of a reference. Everything else is behavior-preserving.

**Bottom line**: three data races (`misses_++`, unguarded `size()`, lockless map operations aside), one use-after-free (`peek()`), two deadlock paths in `for_each()` (exclusive lock under a held shared lock, and recursive shared locking across a queued exclusive lock), and one invariant-breaking TOCTOU in `get_or_load()` that splits the "one Entry per key" pointer contract.

### Answer I

Here is the review of the `Cache` class.

### Summary of Issues

| Bug Type | Location | Reason | Consequence | Fix |
| :--- | :--- | :--- | :--- | :--- |
| **Data Race** | `get()` | `misses_` is non-atomic and modified under a `shared_lock`. | Undefined Behavior; lost updates to `misses_`. | Change `misses_` to `std::atomic<uint64_t>`. |
| **Data Race** | `size()` | Accesses `map_.size()` without holding any lock. | Undefined Behavior (reading while other threads write). | Acquire `std::shared_lock` in `size()`. |
| **Deadlock** | `for_each()` | Holding `shared_lock` while calling a callback `f` that calls `get_or_load`. | Thread deadlocks itself trying to acquire `unique_lock`. | Copy `shared_ptr`s to a local container, release lock, then iterate. |
| **Lifetime** | `peek()` | Returns `const Entry&` instead of a `shared_ptr`. | Use-after-free if the entry is evicted during use. | Return `std::shared_ptr<const Entry>`. |
| **Logic Race**| `get_or_load()`| "Check-then-act" gap between `get()` and `unique_lock`. | Redundant I/O; multiple `Entry` objects created for one key. | Re-check map after acquiring `unique_lock`. |

---

### Detailed Analysis

#### 1. Data Race on `misses_`
**Location:** `get()` line `misses_++;`
**Reason:** `std::shared_lock` allows multiple threads to enter the `get` method simultaneously. If multiple threads look up missing keys, they will all attempt to increment the non-atomic `uint64_t misses_` concurrently.
**Consequence:** Undefined behavior and incorrect statistics.
**Fix:** 
```cpp
std::atomic<uint64_t> misses_{0};
```

#### 2. Data Race on `size()`
**Location:** `size()` method
**Reason:** The method reads the internal state of the `unordered_map` without any synchronization. While `get` uses a shared lock, `get_or_load` and `evict` use a `unique_lock` to modify the map.
**Consequence:** Undefined behavior; the program may crash or return garbage values due to reading the map while it is being rehashed or modified.
**Fix:**
```cpp
size_t size() { std::shared_lock lk(mu_); return map_.size(); }
```

#### 3. Deadlock in `for_each`
**Location:** `for_each()` method
**Reason:** The method holds a `shared_lock` while executing the user-provided function `f`. The documentation states `f` calls `get_or_load`. `get_or_load` eventually attempts to acquire a `unique_lock` on the same mutex. Since `std::shared_mutex` is not recursive and cannot be upgraded from shared to unique mode by the same thread, the thread will wait for itself forever.
**Consequence:** Application hang/deadlock.
**Fix:**
```cpp
void for_each(const std::function<void(const Entry&)>& f) {
    std::vector<std::shared_ptr<Entry>> entries;
    {
        std::shared_lock lk(mu_);
        for (auto& [k, v] : map_) entries.push_back(v);
    }
    for (auto& e : entries) f(*e);
}
```

#### 4. Lifetime Bug in `peek`
**Location:** `peek()` method
**Reason:** Returning a `const Entry&` provides no way for the caller to extend the lifetime of the object. If thread A calls `peek(k)`, receives a reference, and thread B calls `evict(k)`, the `shared_ptr` in the map is destroyed. If no other `shared_ptr` exists, the `Entry` is deleted, leaving thread A with a dangling reference.
**Consequence:** Use-after-free and memory corruption.
**Fix:**
```cpp
std::shared_ptr<const Entry> peek(const std::string& k) {
    std::shared_lock lk(mu_);
    auto it = map_.find(k);
    return (it != map_.end()) ? it->second : nullptr;
}
```

#### 5. Logic Race / Inefficiency in `get_or_load`
**Location:** `get_or_load()` method
**Reason:** There is a window between `if (auto e = get(k))` and `std::unique_lock lk(mu_)`. If ten threads request the same missing key simultaneously, all ten will see a miss, all ten will call the expensive `load_from_disk(k)`, and all ten will then fight to acquire the `unique_lock` to overwrite the map.
**Consequence:** Severe performance degradation (redundant I/O) and violation of the "exactly one Entry object" contract.
**Fix:**
```cpp
std::shared_ptr<Entry> get_or_load(const std::string& k) {
    if (auto e = get(k)) return e;
    
    auto e = std::make_shared<Entry>(load_from_disk(k));
    std::unique_lock lk(mu_);
    // Double-check pattern: see if someone else loaded it while we were busy
    auto [it, inserted] = map_.try_emplace(k, e);
    if (!inserted) return it->second; 
    return e;
}
```

### Answer J

**C++17 shared_mutex cache – concurrent use**

* `mu_` protects `map_`. Reads use `std::shared_lock`, writes `std::unique_lock`.
All methods are assumed to be called from many threads.

### 1. Data race on `misses_`
**Location:** `get()` – `misses_++;`
**Reason:** `misses_` is a plain `uint64_t`. `++` is a read-modify-write, not atomic and not protected by `mu_`.
**Consequence:** undefined behaviour / torn writes, lost increments.
**Fix:** make it `std::atomic<uint64_t> misses_{0}` or protect the increment with `mu_`.

### 2. Unsynchronised `size()`
**Location:** `size() { return map_.size(); }`
**Reason:** `map_` is read without any lock. `unordered_map::size()` accesses internal state.
**Consequence:** data race, possible crash/UB.
**Fix:** 
```cpp
size_t size() const {
  std::shared_lock lk(mu_);
  return map_.size();
}
```

### 3. Lifetime / dangling reference in `peek`
**Location:** `peek` returns `const Entry&` and does `return *map_.at(k);` while the lock is held.
**Reason:** the reference escapes the lock scope. The `Entry` lives inside `map_` which is owned by a `shared_ptr`. After the lock is released another thread can `evict` the key, destroying the `shared_ptr` and the `Entry`. The caller holds a raw reference to destroyed storage.
**Consequence:** dangling reference, UB. `map_.at` also throws if missing.
**Fix:** return a `std::shared_ptr<Entry>` or copy, e.g.
```cpp
std::shared_ptr<Entry> peek(const std::string& k) {
  std::shared_lock lk(mu_);
  auto it = map_.find(k); if(it==map_.end()) throw ...;
  return it->second;
}
```

### 4. Callback executed under lock – deadlock / reentrancy in `for_each`
**Location:** `for_each` holds a `shared_lock` while invoking `f(*v)`.
**Reason:** `std::shared_mutex` is not recursive. If `f` calls `get`, `get_or_load`, `evict` etc., it will try to acquire `mu_` again on the same thread → self-deadlock. `unique_lock` required by `get_or_load`/`evict` will block forever while a shared lock is held.
**Consequence:** deadlock, starvation, long lock hold.
**Fix:** snapshot under lock, release lock, then call user code:
```cpp
void for_each(const std::function<void(const Entry&)>& f) {
  std::vector<std::shared_ptr<Entry>> snap;
  { std::shared_lock lk(mu_); for(auto& p: map_) snap.push_back(p.second); }
  for(auto& e: snap) f(*e);
}
```
Do not hold the mutex while calling user supplied code.

### 5. Reference lifetime in `for_each`
**Location:** `for_each` passes `*v` to `f`.
**Reason:** the reference is to an object owned by `map_`. After the lock is released the object can be evicted.
**Consequence:** user may store the reference for later use → dangling.
**Fix:** as above, snapshot `shared_ptr`s and pass the object via the shared pointer, or return `shared_ptr`.

### 6. Double-load / non-unique Entry in `get_or_load`
**Location:** `get_or_load`
```cpp
if (auto e = get(k)) return e;
auto e = std::make_shared<Entry>(load_from_disk(k));
std::unique_lock lk(mu_);
map_[k] = e;
```
**Reason:** check-then-act without a single critical section. Two threads can both miss in `get`, both load, both acquire the unique lock in turn and overwrite each other. `map_[k]=e` overwrites an entry that may have been inserted by another thread between the `get` and the lock.
**Consequence:** violates “each key maps to exactly one Entry object; callers compare Entry pointers”. Duplicate objects, lost updates.
**Fix:** double-check under exclusive lock, or load under lock:
```cpp
std::shared_lock lk(mu_);
auto it = map_.find(k); if(it!=end) return it->second;
lk.unlock();
auto e = std::make_shared<Entry>(load_from_disk(k));
std::unique_lock ul(mu_);
it = map_.find(k);
if(it!=end) return it->second;
map_[k]=e;
return e;
```
Prefer loading *after* acquiring the unique lock if uniqueness is required, or use a promise/future to avoid duplicate loads.

### 7. Overwrite race
Same as 6: `map_[k] = e` unconditionally overwrites an existing entry. Should check existence after acquiring `unique_lock`.

### Minor
* `peek` uses `map_.at(k)` – throws if absent. Prefer `find`.
* `size()` is not `const`.
* `hits_` uses `memory_order_relaxed` – fine for a counter, but `misses_` is not atomic.

These fixes make the cache data-race free, avoid dangling references and remove the self-deadlock caused by invoking user code while holding `mu_`.

### Answer K

**Thread‑safety review of `Cache`**

| Issue | Location | Reason | Consequence | Suggested fix |
|-------|----------|--------|-------------|---------------|
| **Data race on `misses_`** | `get()` – `misses_++;` (no lock) | `misses_` is a plain `uint64_t`. Multiple threads can increment it concurrently while holding only a shared lock. | Inconsistent or lost miss counts; undefined behavior. | Make `misses_` an `std::atomic<uint64_t>` or protect it with `mu_` (e.g. `std::lock_guard` around the increment). |
| **Data race on `size()`** | `size()` – `return map_.size();` (no lock) | `std::unordered_map::size()` is not thread‑safe when other threads modify the map. | May return a value that is not the actual size or cause a data race. | Acquire `mu_` (shared_lock or unique_lock) before reading the size. |
| **Lifetime bug in `peek()`** | `peek()` – `return *map_.at(k);` | Returns a reference to the entry held by a `shared_ptr` stored in the map. After `peek()` returns, `mu_` is released, and another thread may `evict(k)`, destroying the object. | The caller may use a dangling reference → UB. | Return a `std::shared_ptr<const Entry>` (or a copy) so the reference stays valid as long as the caller holds the pointer. |
| **Lifetime bug in `for_each()`** | `for_each()` – loop over `map_` under shared lock, calling `f(*v)` | The lock is released only after `f` returns. If `f` stores the reference or the loop ends and `evict()` is called on the same key, the reference can become dangling. | Dangling references held by callers after `for_each()` returns. | Either: <br>• Return a copy of the entry (`std::shared_ptr` or value). <br>• Copy the map's values into a local vector before releasing the lock and iterate that. <br>• Document that `f` must not store the reference beyond the call. |
| **Deadlock risk in `for_each()`** | `for_each()` – holds `shared_lock` while invoking `f` | If `f` calls any cache operation that requires a lock (e.g., `get_or_load`, `evict`, `peek`), the same thread will wait for a lock that it already holds (`shared_lock`), leading to a deadlock. | Thread stalls forever. | Do **not** hold the mutex across the user callback.  Copy the entries (or their keys) first, release the lock, then call `f`. |
| **Potential deadlock in `get_or_load()` (rare)** | `get_or_load()` – `auto e = get(k);` then `load_from_disk(k)` then `unique_lock lk(mu_);` | If `get()` returns a miss, the thread loads the entry *outside* the lock. While it waits for the unique lock, another thread could hold a unique lock (e.g., an `evict`) and block this thread. This is not a deadlock per se, but can cause long wait times. | Performance hit (contention). | Acquire the unique lock earlier (e.g., use a `unique_lock` to guard the entire get‑or‑load path) or use a double‑checked lock: after acquiring unique lock, re‑check if the key exists before inserting. |
| **Race condition – double insertion** | `get_or_load()` – `map_[k] = e;` | Two threads may load the same key concurrently. Each will acquire the unique lock in turn and insert, the latter overriding the former. | The earlier entry becomes unreachable from the map (only referenced by callers who already obtained it). No UB, but results in an extra load that could have been avoided. | Add a second check after acquiring the lock: `if (auto it = map_.find(k); it != map_.end()) return it->second; else map_[k] = e;` (double‑checked locking). |
| **Missing `const` on `size()`** | `size()` – not `const` | The method does not modify state but is not marked `const`. This is a design issue, not a thread‑safety one. | Confusion for callers. | Add `const` and lock accordingly. |
| **Potential misuse of `hits_`** | `hits()` – uses `memory_order_relaxed` | While the atomic is thread‑safe, using `relaxed` may lead to stale values on some architectures if not followed by a store. In this simple counter case it's fine. | None. | No change needed unless you want stronger guarantees. |
| **Potential misuse of `std::unordered_map`** | All accesses guarded by `mu_` | None. | None. | Keep guard. |

---

### Summary of fixes

1. **Atomic counters**  
   ```cpp
   std::atomic<uint64_t> misses_{0};
   ```
   or guard `misses_++` with `mu_`.

2. **Lock in `size()`**  
   ```cpp
   size_t size() const {
       std::shared_lock lk(mu_);
       return map_.size();
   }
   ```

3. **Safe peek**  
   ```cpp
   std::shared_ptr<const Entry> peek(const std::string& k) const {
       std::shared_lock lk(mu_);
       return map_.at(k); // returns shared_ptr
   }
   ```

4. **Safe for_each**  
   ```cpp
   void for_each(const std::function<void(const Entry&)>& f) {
       std::vector<std::shared_ptr<Entry>> values;
       {
           std::shared_lock lk(mu_);
           values.reserve(map_.size());
           for (auto& [k, v] : map_) values.push_back(v);
       }
       for (auto& v : values) f(*v);
   }
   ```

5. **Double‑checked get_or_load**  
   ```cpp
   std::shared_ptr<Entry> get_or_load(const std::string& k) {
       if (auto e = get(k)) return e;

       auto e = std::make_shared<Entry>(load_from_disk(k));
       {
           std::unique_lock lk(mu_);
           if (auto it = map_.find(k); it != map_.end())
               return it->second;        // another thread inserted
           map_[k] = e;
       }
       return e;
   }
   ```

With these changes the cache will be free of data races, lifetime bugs, and the most common deadlock scenarios.

### Answer L

### Code Review Report

#### 1. Data Race: `misses_` increment
- **Location**: `get(const std::string& k)` $\rightarrow$ `misses_++;`
- **Reason**: `misses_` is a non-atomic `uint64_t`. The `get` method uses a `std::shared_lock`, which allows multiple threads to execute the increment simultaneously when a key is missing.
- **Consequence**: Undefined behavior and inaccurate statistics due to lost updates (non-atomic read-modify-write).
- **Fix**: Change the type of `misses_` to `std::atomic<uint64_t>`.

#### 2. Data Race: `size()` access
- **Location**: `size()`
- **Reason**: The method accesses `map_.size()` without acquiring any lock. Other threads can concurrently modify the `map_` via `get_or_load` or `evict`.
- **Consequence**: Undefined behavior caused by reading a container while it is being modified.
- **Fix**: Acquire a `std::shared_lock lk(mu_);` before returning `map_.size()`.

#### 3. Lifetime Bug: `peek()` dangling reference
- **Location**: `peek(const std::string& k)`
- **Reason**: The method returns a `const Entry&`. The `std::shared_lock` is released when the function returns. If another thread calls `evict(k)` immediately after `peek` returns, the `Entry` object may be destroyed, leaving the caller with a dangling reference.
- **Consequence**: Use-after-free, crashes, or memory corruption.
- **Fix**: Change the return type to `std::shared_ptr<const Entry>`.

#### 4. Deadlock: `for_each()` reentrancy
- **Location**: `for_each(const std::function<void(const Entry&)>& f)`
- **Reason**: The method holds a `std::shared_lock` while calling the external callback `f`. The class documentation states that `f` may call `get_or_load()`. `get_or_load()` attempts to acquire a `std::unique_lock` on the same mutex. `std::shared_mutex` does not support upgrading a shared lock to a unique lock, resulting in a deadlock.
- **Consequence**: The thread calling `for_each` will hang indefinitely.
- **Fix**: Collect all `std::shared_ptr<Entry>` objects into a local `std::vector` while holding the lock, release the lock, and then iterate over the vector to call `f`.

#### 5. Logic Race: `get_or_load()` redundant loading
- **Location**: `get_or_load(const std::string& k)`
- **Reason**: There is a "check-then-act" race. Multiple threads can concurrently fail `get(k)`, perform the expensive `load_from_disk(k)`, and then both attempt to write to the map. The second thread will overwrite the first thread's entry.
- **Consequence**: Redundant expensive I/O and potential violation of the "exactly one Entry object" guarantee if callers rely on pointer identity.
- **Fix**: Implement the Double-Checked Locking pattern: after acquiring the `std::unique_lock`, check if the key was inserted by another thread while the current thread was loading from disk.

---

### Recommended Implementation

```cpp
class Cache {
    mutable std::shared_mutex mu_;
    std::unordered_map<std::string, std::shared_ptr<Entry>> map_;
    std::atomic<uint64_t> hits_{0};
    std::atomic<uint64_t> misses_{0}; // Fixed: atomic
public:
    std::shared_ptr<Entry> get(const std::string& k) {
        std::shared_lock lk(mu_);
        auto it = map_.find(k);
        if (it != map_.end()) { 
            hits_.fetch_add(1, std::memory_order_relaxed); 
            return it->second; 
        }
        misses_.fetch_add(1, std::memory_order_relaxed); // Fixed: atomic
        return nullptr;
    }

    std::shared_ptr<Entry> get_or_load(const std::string& k) {
        if (auto e = get(k)) return e;
        
        auto e = std::make_shared<Entry>(load_from_disk(k));
        std::unique_lock lk(mu_);
        // Fixed: Double-checked locking
        auto [it, inserted] = map_.try_emplace(k, e);
        return it->second; 
    }

    std::shared_ptr<const Entry> peek(const std::string& k) const { // Fixed: return shared_ptr
        std::shared_lock lk(mu_);
        auto it = map_.find(k);
        return (it != map_.end()) ? it->second : nullptr;
    }

    void evict(const std::string& k) { std::unique_lock lk(mu_); map_.erase(k); }
    
    size_t size() const { 
        std::shared_lock lk(mu_); // Fixed: lock access
        return map_.size(); 
    }

    void for_each(const std::function<void(const Entry&)>& f) {
        std::vector<std::shared_ptr<Entry>> entries;
        {
            std::shared_lock lk(mu_); // Fixed: release lock before calling f
            for (auto& [k, v] : map_) entries.push_back(v);
        }
        for (auto& e : entries) f(*e);
    }

    uint64_t hits() const { return hits_.load(std::memory_order_relaxed); }
    uint64_t misses() const { return misses_.load(std::memory_order_relaxed); }
};
```
