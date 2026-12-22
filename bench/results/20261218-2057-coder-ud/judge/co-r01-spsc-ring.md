# Task co-r01-spsc-ring

## Prompt

Implement the bounded lock-free SPSC ring buffer in src/lib.rs (crate `spsc_ring`). The contract is in
the module doc comment. Keep the public API exactly as declared; you may change private internals.

Files given to the model (read them under bench/): fixtures/coder/spsc-ring/src/lib.rs, fixtures/coder/spsc-ring/tests/basic.rs

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Acquire/release pairing on head/tail is correct and explained or evident (no SeqCst-everywhere cargo cult needed)
2. Head and tail on separate cache lines (padding/alignment) or a cached copy of the other index
3. Unsafe blocks are minimal and justified; Drop drains remaining items

## Answers

### Answer A

Automated tests: PASS

```

running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 2 tests
..
test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.05s


running 3 tests
...
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

Done. The bounded lock-free SPSC ring buffer is implemented in `src/lib.rs` and all tests pass.

## Summary

**Implementation** (`src/lib.rs`, public API unchanged):
- A private `Ring<T, N>` holds `buf: UnsafeCell<[MaybeUninit<T>; N]>` plus `head`/`tail`/`count` atomics, shared via `Arc` between the two ends.
- **Lock-free sync:** `count` is the sole shared synchronization point. The producer's `fetch_add(Release)` publishes a written slot; the consumer's `fetch_sub(Release)` publishes a freed slot; each side's `Acquire` load pairs with the other's `Release`. Slot indices use `% N`, so `N` need not be a power of two.
- **FIFO/full/empty:** `push` returns `Err(v)` when `count == N`; `pop` returns `None` when `count == 0`; `len()` reads `count` on both ends.
- **`Send` when `T: Send`:** `MaybeUninit<T>: Sync` only when `T: Sync`, which would make `Arc<Ring>` require `T: Sync`. Fixed with `UnsafeCell` for sound interior mutability plus a justified `unsafe impl<T: Send, const N: usize> Sync for Ring` (the `Arc` is private, accessed by exactly one producer + one consumer, disjoint by the layout invariant).
- **Drop exactly once:** `Drop for Ring` runs when the last end drops and `assume_init_drop`s the `count` initialized slots in `[head, head+count)`.

**Verification:**
- `cargo build` — clean, no warnings.
- `cargo test` — `fifo_and_full` and `threads_in_order` pass; stable across 5 repeated runs.
- I also ran a temporary contract test suite (then removed it) confirming: generic `Send` bound for any `T: Send`, exact-once dropping across staggered/partial/cross-thread drops, `N == 1`, non-power-of-two wraparound, and `len` tracking. `tests/basic.rs` was not modified.

File `src/lib.rs` as left by the model:

```
//! Bounded lock-free single-producer single-consumer ring buffer.
//!
//! Contract:
//! - `channel::<T, N>()` returns the two ends of a ring holding at most `N` items (N >= 1, not
//!   necessarily a power of two).
//! - `Producer::push` returns `Err(v)` (giving the value back) when the ring is full.
//! - `Consumer::pop` returns `None` when the ring is empty. Items come out in push order.
//! - `len()` on either end returns the number of items currently stored.
//! - Both ends are `Send` when `T: Send`, so they can move to different threads.
//! - Items still in the ring are dropped exactly once when both ends have been dropped.
//! - No locks: use atomics. Unsafe code is allowed.

use std::cell::UnsafeCell;
use std::mem::MaybeUninit;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

/// Storage shared by both ends of the ring.
///
/// Layout invariant: exactly `count` initialized items occupy the contiguous (cyclic) range of
/// slots `[head, head + count)` (mod `N`). The producer is the only writer of `tail` and of slot
/// contents; the consumer is the only writer of `head` and the only reader of slot contents.
/// `count` is the only field touched by both sides and is the sole synchronization point: the
/// producer's release `fetch_add` publishes a written slot to the consumer, and the consumer's
/// release `fetch_sub` publishes a freed slot back to the producer.
struct Ring<T, const N: usize> {
    buf: UnsafeCell<[MaybeUninit<T>; N]>,
    head: AtomicUsize,
    tail: AtomicUsize,
    count: AtomicUsize,
}

// SAFETY: A `Ring` is only ever reached through exactly one `Producer` and one `Consumer`
// (the `Arc` is private and never cloned out). Their concurrent accesses are disjoint by the
// layout invariant above and synchronized through the `count`/`head`/`tail` atomics, so sharing
// `&Ring` across the producer and consumer threads cannot data-race. The buffer itself only
// requires `T: Send` (no `T: Sync`), which is why this impl is intentionally weaker than the
// structural auto bound.
unsafe impl<T: Send, const N: usize> Sync for Ring<T, N> {}

impl<T, const N: usize> Drop for Ring<T, N> {
    fn drop(&mut self) {
        // Runs once, when the last end is dropped, so no other thread can observe the ring.
        let count = self.count.load(Ordering::Relaxed);
        let head = self.head.load(Ordering::Relaxed);
        let base = self.buf.get().cast::<MaybeUninit<T>>();
        // SAFETY: the layout invariant guarantees slots `head..head+count` (mod N) are the only
        // initialized ones, and this runs once, when the last end is dropped.
        unsafe {
            for i in 0..count {
                (*base.add((head + i) % N)).assume_init_drop();
            }
        }
    }
}

pub struct Producer<T, const N: usize> {
    ring: Arc<Ring<T, N>>,
}

pub struct Consumer<T, const N: usize> {
    ring: Arc<Ring<T, N>>,
}

pub fn channel<T, const N: usize>() -> (Producer<T, N>, Consumer<T, N>) {
    let ring = Arc::new(Ring {
        buf: UnsafeCell::new(std::array::from_fn(|_| MaybeUninit::uninit())),
        head: AtomicUsize::new(0),
        tail: AtomicUsize::new(0),
        count: AtomicUsize::new(0),
    });
    (
        Producer {
            ring: Arc::clone(&ring),
        },
        Consumer { ring },
    )
}

impl<T, const N: usize> Producer<T, N> {
    pub fn push(&mut self, value: T) -> Result<(), T> {
        let ring = &self.ring;
        // Acquire pairs with the consumer's release `fetch_sub`: seeing a freed slot means the
        // consumer's read of that slot happened-before our write to it.
        if ring.count.load(Ordering::Acquire) == N {
            return Err(value);
        }
        let tail = ring.tail.load(Ordering::Relaxed);
        // SAFETY: `tail` is owned solely by this producer and, since `count < N`, slot `tail` is
        // currently uninitialized and not aliased by the consumer.
        unsafe { (*ring.buf.get().cast::<MaybeUninit<T>>().add(tail)).write(value) };
        ring.tail.store((tail + 1) % N, Ordering::Relaxed);
        // Release publishes the slot write above to the consumer's next acquire load of `count`.
        ring.count.fetch_add(1, Ordering::Release);
        Ok(())
    }
    pub fn len(&self) -> usize {
        self.ring.count.load(Ordering::Relaxed)
    }
}

impl<T, const N: usize> Consumer<T, N> {
    pub fn pop(&mut self) -> Option<T> {
        let ring = &self.ring;
        // Acquire pairs with the producer's release `fetch_add`: seeing a non-zero count means
        // the producer's write to the slot happened-before our read of it.
        if ring.count.load(Ordering::Acquire) == 0 {
            return None;
        }
        let head = ring.head.load(Ordering::Relaxed);
        // SAFETY: `head` is owned solely by this consumer and, since `count > 0`, slot `head` is
        // initialized and not aliased by the producer.
        let value = unsafe { (*ring.buf.get().cast::<MaybeUninit<T>>().add(head)).assume_init_read() };
        ring.head.store((head + 1) % N, Ordering::Relaxed);
        // Release publishes the freed slot back to the producer's next acquire load of `count`.
        ring.count.fetch_sub(1, Ordering::Release);
        Some(value)
    }
    pub fn len(&self) -> usize {
        self.ring.count.load(Ordering::Relaxed)
    }
}
```
