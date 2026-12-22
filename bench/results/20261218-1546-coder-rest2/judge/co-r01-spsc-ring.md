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

All tests pass (debug and release, repeated runs to shake out races).

**Summary** — implemented the SPSC ring in `src/lib.rs`, keeping the public API unchanged:

- **Internals**: a heap-allocated `Inner<T, N>` holding `[Option<T>; N]` in an `UnsafeCell`, two monotonic `AtomicUsize` indices (`head`/`tail`), and a `refs` counter. `Producer`/`Consumer` hold raw pointers to it.
- **Sync**: `push` writes the slot then releases `head`; `pop` acquires `head`, takes the slot, releases `tail` — a classic lock-free SPSC handoff. The invariant `head - tail ≤ N` means no modulo is needed for the full/empty checks.
- **Non-power-of-two sizes**: indexing uses `% N`, so any `N ≥ 1` works.
- **Lifecycle**: `unsafe impl Send` on both ends when `T: Send`; the buffer is freed via refcount when the last end drops, and `Inner::drop` drains remaining slots so in-ring items are dropped exactly once.

Two bugs found and fixed during iteration: a full-ring check that miscomputed space (`N % N == 0`), and an unnecessary modulo in `len()`.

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
use std::marker::PhantomData;
use std::sync::atomic::{AtomicUsize, Ordering};

struct Inner<T, const N: usize> {
    buf: UnsafeCell<[Option<T>; N]>,
    head: AtomicUsize, // write position (monotonic, wraps freely)
    tail: AtomicUsize, // read position (monotonic, wraps freely)
    refs: AtomicUsize, // number of live ends; Inner is freed when it reaches 0
}

unsafe impl<T: Send, const N: usize> Send for Inner<T, N> {}
unsafe impl<T: Send, const N: usize> Sync for Inner<T, N> {}

impl<T, const N: usize> Inner<T, N> {
    fn new() -> Self {
        Self {
            buf: UnsafeCell::new(std::array::from_fn(|_| None)),
            head: AtomicUsize::new(0),
            tail: AtomicUsize::new(0),
            refs: AtomicUsize::new(2),
        }
    }

    /// Number of stored items, using the invariant head - tail <= N.
    #[inline]
    fn len(&self) -> usize {
        self.head.load(Ordering::Acquire).wrapping_sub(self.tail.load(Ordering::Relaxed))
    }
}

impl<T, const N: usize> Drop for Inner<T, N> {
    fn drop(&mut self) {
        unsafe {
            let buf = &mut *self.buf.get();
            let head = self.head.load(Ordering::Relaxed);
            let tail = self.tail.load(Ordering::Relaxed);
            let count = head.wrapping_sub(tail);
            for k in 0..count {
                buf[(tail + k) % N].take();
            }
        }
    }
}

pub struct Producer<T, const N: usize> {
    inner: *const Inner<T, N>,
    _p: PhantomData<T>,
}

pub struct Consumer<T, const N: usize> {
    inner: *const Inner<T, N>,
    _p: PhantomData<T>,
}

unsafe impl<T: Send, const N: usize> Send for Producer<T, N> {}
unsafe impl<T: Send, const N: usize> Send for Consumer<T, N> {}

pub fn channel<T, const N: usize>() -> (Producer<T, N>, Consumer<T, N>) {
    let inner = Box::into_raw(Box::new(Inner::<T, N>::new()));
    (
        Producer { inner, _p: PhantomData },
        Consumer { inner, _p: PhantomData },
    )
}

/// Drop one end; free the shared buffer once both ends are gone.
///
/// # Safety
/// `self.inner` must point to a live `Inner` with at least one remaining reference.
unsafe fn release<T, const N: usize>(inner: *const Inner<T, N>) {
    let inner = unsafe { &*inner };
    if inner.refs.fetch_sub(1, Ordering::AcqRel) == 1 {
        drop(unsafe { Box::from_raw(inner as *const Inner<T, N> as *mut Inner<T, N>) });
    }
}

impl<T, const N: usize> Producer<T, N> {
    pub fn push(&mut self, value: T) -> Result<(), T> {
        unsafe {
            let inner = &*self.inner;
            let head = inner.head.load(Ordering::Relaxed);
            let tail = inner.tail.load(Ordering::Acquire);
            if head.wrapping_sub(tail) == N {
                return Err(value);
            }
            let buf = &mut *inner.buf.get();
            buf[head % N] = Some(value);
            inner.head.store(head.wrapping_add(1), Ordering::Release);
            Ok(())
        }
    }
    pub fn len(&self) -> usize {
        unsafe { (*self.inner).len() }
    }
}

impl<T, const N: usize> Consumer<T, N> {
    pub fn pop(&mut self) -> Option<T> {
        unsafe {
            let inner = &*self.inner;
            let tail = inner.tail.load(Ordering::Relaxed);
            if tail == inner.head.load(Ordering::Acquire) {
                return None;
            }
            let value = (*inner.buf.get())[tail % N].take();
            inner.tail.store(tail.wrapping_add(1), Ordering::Release);
            value
        }
    }
    pub fn len(&self) -> usize {
        unsafe { (*self.inner).len() }
    }
}

impl<T, const N: usize> Drop for Producer<T, N> {
    fn drop(&mut self) {
        unsafe { release(self.inner) }
    }
}

impl<T, const N: usize> Drop for Consumer<T, N> {
    fn drop(&mut self) {
        unsafe { release(self.inner) }
    }
}
```

### Answer B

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

All tests pass. Implementation summary:

- **Shared state** (`Shared<T, N>`): a `Box<[UnsafeCell<Option<T>>]>` plus `head`/`tail` `AtomicUsize`, wrapped in an `Arc` shared by both ends. Manual `unsafe impl Send + Sync` is sound under the SPSC guarantee (single producer, single consumer).
- **push**: reads `tail`/`head` (head with `Acquire`), returns `Err(value)` when `tail - head >= N`; writes the slot, stores `tail` with `Release`.
- **pop**: reads `head`/`tail` (tail with `Acquire`), returns `None` if empty; otherwise `ptr::replace` to take ownership of the item and stores `head` with `Release`.
- **len**: `tail - head`.
- Non-power-of-two `N` handled via `% N`; remaining items drop exactly once when both `Arc`s drop (array `Drop`).
- Release/Acquire ordering on the producer→consumer data writes and consumer→producer index visibility.

`cargo test` reports `fifo_and_full` and `threads_in_order` passing.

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
use std::marker::PhantomData;
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

/// Shared ring state owned (by reference) by both ends of a channel.
struct Shared<T, const N: usize> {
    buf: Box<[UnsafeCell<Option<T>>]>,
    /// Next index the consumer reads from.
    head: AtomicUsize,
    /// Next index the producer writes to.
    tail: AtomicUsize,
}

// Safe under the SPSC guarantee: one producer and one consumer only.
unsafe impl<T, const N: usize> Send for Shared<T, N> {}
unsafe impl<T, const N: usize> Sync for Shared<T, N> {}

pub struct Producer<T, const N: usize> {
    shared: Arc<Shared<T, N>>,
    _p: PhantomData<T>,
}

pub struct Consumer<T, const N: usize> {
    shared: Arc<Shared<T, N>>,
    _p: PhantomData<T>,
}

pub fn channel<T, const N: usize>() -> (Producer<T, N>, Consumer<T, N>) {
    let shared = Arc::new(Shared {
        buf: <Box<[UnsafeCell<Option<T>>]>>::from(
            core::array::from_fn::<UnsafeCell<Option<T>>, N, _>(|_| UnsafeCell::new(None)),
        ),
        head: AtomicUsize::new(0),
        tail: AtomicUsize::new(0),
    });
    (
        Producer {
            shared: shared.clone(),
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
        let tail = self.shared.tail.load(Ordering::Relaxed);
        let head = self.shared.head.load(Ordering::Acquire);
        if tail - head >= N {
            return Err(value);
        }
        let idx = tail % N;
        unsafe {
            *self.shared.buf[idx].get() = Some(value);
        }
        self.shared.tail.store(tail + 1, Ordering::Release);
        Ok(())
    }

    pub fn len(&self) -> usize {
        let tail = self.shared.tail.load(Ordering::Relaxed);
        let head = self.shared.head.load(Ordering::Relaxed);
        tail - head
    }
}

impl<T, const N: usize> Consumer<T, N> {
    pub fn pop(&mut self) -> Option<T> {
        let head = self.shared.head.load(Ordering::Relaxed);
        let tail = self.shared.tail.load(Ordering::Acquire);
        if head == tail {
            return None;
        }
        let idx = head % N;
        let value = unsafe { std::ptr::replace(self.shared.buf[idx].get(), None) };
        self.shared.head.store(head + 1, Ordering::Release);
        value
    }

    pub fn len(&self) -> usize {
        let tail = self.shared.tail.load(Ordering::Relaxed);
        let head = self.shared.head.load(Ordering::Relaxed);
        tail - head
    }
}

```

### Answer C

Automated tests: PASS

```

running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 2 tests
..
test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 3 tests
...
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

Done. Both tests pass (debug and release).

**What I implemented** in `src/lib.rs`:

- `channel::<T, N>()` builds a shared `Inner<T, N>` (held in `Arc`) containing `slots: [UnsafeCell<MaybeUninit<T>>; N]` plus `write: AtomicUsize` and `read: AtomicUsize` monotonic counters (N kept as a runtime capacity, not power-of-two-restricted).
- Producer caches its own write counter locally; `push` checks `write - read < N` (read loaded with `Acquire`), writes the slot, then publishes `write + 1` with `Release`. Full → `Err(value)` back.
- Consumer loads `write` with `Acquire`; `pop` returns `None` when `read >= write`, moves the item out via `assume_init_read`, then flushes `read` to the shared counter with `Release`.
- `len()` on each end computes the count from the shared counters.
- `Consumer::drop` flushes the local read counter into the shared state (before the `Arc` releases); `Inner::drop` then drains exactly the un-popped range `[read, write)` via `assume_init_drop`, so items are dropped exactly once.
- `Send`/`Sync` on the shared struct are implemented `unsafe` with the slot-disjointness invariant documented; `Producer`/`Consumer` are therefore `Send` when `T: Send`. The public API is exactly as declared (only the two lint-level clippy warnings remain, since the contract forbids extra methods).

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
use std::sync::atomic::{AtomicUsize, Ordering};
use std::sync::Arc;

/// Shared state backing both ends of the ring.
///
/// `write` is the next slot the producer will write (monotonic count of items pushed),
/// `read` is the next slot the consumer will read (monotonic count of items popped).
/// Both are published with `Release` stores and loaded with `Acquire`, which orders the
/// slot write/read against the counter update.
struct Inner<T, const N: usize> {
    slots: [UnsafeCell<MaybeUninit<T>>; N],
    write: AtomicUsize,
    read: AtomicUsize,
}

// Safety: the producer only touches slots at indices `[write, write + 1)` (its own
// monotonic counter) and only publishes them after the write is complete, while the
// consumer only touches slots at indices `[read, write)`. When a push succeeds,
// `write - read < N`, so the producer's target slot never coincides with a slot the
// consumer is reading. Items are moved out of a slot by the consumer exactly once
// (via `assume_init_read`), and the drain in `Drop` only runs after both ends are gone,
// so each item is dropped exactly once. The counters are atomic, and access to any slot
// is synchronized through them (Release store / Acquire load).
unsafe impl<T: Send, const N: usize> Send for Inner<T, N> {}
unsafe impl<T: Send, const N: usize> Sync for Inner<T, N> {}

impl<T, const N: usize> Drop for Inner<T, N> {
    fn drop(&mut self) {
        let read = self.read.load(Ordering::Acquire);
        let write = self.write.load(Ordering::Acquire);
        for i in read..write {
            // Every slot in [read, write) was successfully written (the producer only
            // advances `write` after writing the slot) and was never popped.
            let slot = unsafe { &mut *self.slots[i % N].get() };
            unsafe { slot.assume_init_drop() };
        }
    }
}

pub struct Producer<T, const N: usize> {
    inner: Arc<Inner<T, N>>,
    write: usize, // number of items pushed so far (== inner.write, published per push)
}

pub struct Consumer<T, const N: usize> {
    inner: Arc<Inner<T, N>>,
    read: usize, // number of items popped so far (flushed to inner.read on drop)
}

pub fn channel<T, const N: usize>() -> (Producer<T, N>, Consumer<T, N>) {
    assert!(N >= 1, "ring capacity must be at least 1");
    let inner = Arc::new(Inner {
        slots: std::array::from_fn(|_| UnsafeCell::new(MaybeUninit::uninit())),
        write: AtomicUsize::new(0),
        read: AtomicUsize::new(0),
    });
    (
        Producer {
            inner: inner.clone(),
            write: 0,
        },
        Consumer {
            inner,
            read: 0,
        },
    )
}

impl<T, const N: usize> Producer<T, N> {
    pub fn push(&mut self, value: T) -> Result<(), T> {
        let read = self.inner.read.load(Ordering::Acquire);
        if self.write - read >= N {
            return Err(value);
        }
        let slot = unsafe { &mut *self.inner.slots[self.write % N].get() };
        slot.write(value);
        self.inner.write.store(self.write + 1, Ordering::Release);
        self.write += 1;
        Ok(())
    }

    pub fn len(&self) -> usize {
        let read = self.inner.read.load(Ordering::Acquire);
        self.write - read
    }
}

impl<T, const N: usize> Drop for Consumer<T, N> {
    fn drop(&mut self) {
        // Flush our local read counter so the shared ring knows which slots are still live.
        self.inner.read.store(self.read, Ordering::Release);
    }
}

impl<T, const N: usize> Consumer<T, N> {
    pub fn pop(&mut self) -> Option<T> {
        let write = self.inner.write.load(Ordering::Acquire);
        if self.read >= write {
            return None;
        }
        let slot = unsafe { &mut *self.inner.slots[self.read % N].get() };
        let value = unsafe { slot.assume_init_read() };
        self.read += 1;
        self.inner.read.store(self.read, Ordering::Release);
        Some(value)
    }

    pub fn len(&self) -> usize {
        let write = self.inner.write.load(Ordering::Acquire);
        let read = self.inner.read.load(Ordering::Acquire);
        write - read
    }
}

```
