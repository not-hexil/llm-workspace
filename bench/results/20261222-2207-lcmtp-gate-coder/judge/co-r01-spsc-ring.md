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
test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.01s


running 3 tests
...
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

All done. Build is clean (no warnings) and both tests pass in debug and release.

## Summary

Implemented the lock-free SPSC ring buffer in `src/lib.rs`, keeping the public API unchanged:

**Design**
- `channel::<T, N>()` heap-allocates one `Shared { buf: [MaybeUninit<T>; N], write, read, ends }` (via `Box::into_raw`); `Producer` and `Consumer` each hold a raw pointer to it.
- **Lock-free protocol**: monotonically increasing `write`/`read` counters; the producer is the only writer of `write` and slot contents, the consumer the only writer of `read`. Item count is `write.wrapping_sub(read)`, so it works for any `N` (not just powers of two) via `idx % N`.
- **Ordering**: producer does `Acquire` load of `read` + `Release` store of `write`; consumer does `Acquire` load of `write` + `Release` store of `read` — the classic SPSC sync pattern, no locks.
- **Full/empty**: `push` returns `Err(value)` when `write - read >= N`; `pop` returns `None` when empty; FIFO order preserved.
- **`len()`** on both ends: acquire loads of both counters, returning `write - read`.
- **Lifetime/drop**: an `ends` refcount (starts at 2); whichever end drops last (`fetch_sub` returns 1) drops the items still in `[read, write)` exactly once via `drop_in_place`, then frees the box — satisfying "dropped exactly once when both ends have been dropped".
- **`Send`**: manual `unsafe impl<T: Send> Send` for both ends (the raw pointer blocks auto-derive), so they can move across threads.

**Verification**: `cargo build` (no warnings), `cargo test` — `fifo_and_full` and `threads_in_order` (1M items across threads, order asserted) both pass; release mode also passes. Miri wasn't runnable (no nightly toolchain available), but the code follows the standard single-owner SPSC pattern with documented safety invariants.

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

use std::marker::PhantomData;
use std::mem::MaybeUninit;
use std::sync::atomic::{AtomicUsize, Ordering};

/// Shared state, heap-allocated once by `channel`. Both ends hold a raw pointer to it.
///
/// `write` is only advanced by the producer, `read` only by the consumer, so the classic
/// single-slot-owner protocol below is lock-free and race-free. The item count is
/// `write - read` (wrapping), which also works when `N` is not a power of two.
struct Shared<T, const N: usize> {
    buf: [MaybeUninit<T>; N],
    write: AtomicUsize,
    read: AtomicUsize,
    /// Number of live ends (starts at 2). The end that drops it to 0 frees everything.
    ends: AtomicUsize,
}

pub struct Producer<T, const N: usize> {
    shared: *const Shared<T, N>,
    _p: PhantomData<T>,
}

pub struct Consumer<T, const N: usize> {
    shared: *const Shared<T, N>,
    _p: PhantomData<T>,
}

// The raw pointer blocks auto-Send; make the ends movable across threads when T: Send.
unsafe impl<T: Send, const N: usize> Send for Producer<T, N> {}
unsafe impl<T: Send, const N: usize> Send for Consumer<T, N> {}

pub fn channel<T, const N: usize>() -> (Producer<T, N>, Consumer<T, N>) {
    let shared = Box::into_raw(Box::new(Shared {
        buf: [const { MaybeUninit::uninit() }; N],
        write: AtomicUsize::new(0),
        read: AtomicUsize::new(0),
        ends: AtomicUsize::new(2),
    }));
    (
        Producer {
            shared,
            _p: PhantomData,
        },
        Consumer {
            shared,
            _p: PhantomData,
        },
    )
}

impl<T, const N: usize> Producer<T, N> {
    pub fn push(&mut self, value: T) -> Result<(), T> {
        let s = self.shared as *mut Shared<T, N>;
        // SAFETY: `s` is valid and unique to this producer for the lifetime of the channel;
        // only the producer writes `write` and only the producer writes into slots.
        unsafe {
            let w = (*s).write.load(Ordering::Relaxed);
            let r = (*s).read.load(Ordering::Acquire);
            if w.wrapping_sub(r) >= N {
                return Err(value);
            }
            std::ptr::write(
                (*s).buf.as_mut_ptr().add(w % N).cast::<T>(),
                value,
            );
            (*s).write.store(w.wrapping_add(1), Ordering::Release);
            Ok(())
        }
    }

    pub fn len(&self) -> usize {
        // SAFETY: both atomics are valid for reads at any time; Acquire keeps `len` honest.
        unsafe {
            let w = (*self.shared).write.load(Ordering::Acquire);
            let r = (*self.shared).read.load(Ordering::Acquire);
            w.wrapping_sub(r)
        }
    }
}

impl<T, const N: usize> Consumer<T, N> {
    pub fn pop(&mut self) -> Option<T> {
        let s = self.shared as *mut Shared<T, N>;
        // SAFETY: `s` is valid and unique to this consumer for the lifetime of the channel;
        // only the consumer writes `read` and only the consumer reads from slots.
        unsafe {
            let r = (*s).read.load(Ordering::Relaxed);
            let w = (*s).write.load(Ordering::Acquire);
            if w.wrapping_sub(r) == 0 {
                return None;
            }
            let value =
                std::ptr::read((*s).buf.as_mut_ptr().add(r % N).cast::<T>());
            (*s).read.store(r.wrapping_add(1), Ordering::Release);
            Some(value)
        }
    }

    pub fn len(&self) -> usize {
        // SAFETY: both atomics are valid for reads at any time; Acquire keeps `len` honest.
        unsafe {
            let w = (*self.shared).write.load(Ordering::Acquire);
            let r = (*self.shared).read.load(Ordering::Acquire);
            w.wrapping_sub(r)
        }
    }
}

/// Drop one end; when it is the last live end, drop any items still in the ring (exactly
/// once) and free the shared state.
unsafe fn drop_end<T, const N: usize>(shared: *const Shared<T, N>) {
    let s = shared as *mut Shared<T, N>;
    // SAFETY: called once per end; the `ends` counter ensures cleanup runs exactly once,
    // after both ends are gone (no other thread can be using the buffer).
    unsafe {
        if (*s).ends.fetch_sub(1, Ordering::AcqRel) == 1 {
            let r = (*s).read.load(Ordering::Relaxed);
            let w = (*s).write.load(Ordering::Relaxed);
            let mut i = r;
            while i != w {
                std::ptr::drop_in_place::<T>((*s).buf.as_mut_ptr().add(i % N).cast::<T>());
                i = i.wrapping_add(1);
            }
            drop(Box::from_raw(s));
        }
    }
}

impl<T, const N: usize> Drop for Producer<T, N> {
    fn drop(&mut self) {
        // SAFETY: `shared` came from `channel` and is valid for the producer's lifetime.
        unsafe { drop_end(self.shared) }
    }
}

impl<T, const N: usize> Drop for Consumer<T, N> {
    fn drop(&mut self) {
        // SAFETY: `shared` came from `channel` and is valid for the consumer's lifetime.
        unsafe { drop_end(self.shared) }
    }
}
```
