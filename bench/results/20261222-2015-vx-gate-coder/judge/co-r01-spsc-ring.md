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

Done. Both tests pass (`fifo_and_full`, `threads_in_order` — a 1M-item cross-thread transfer).

**Summary of the implementation in `src/lib.rs`:**

- **Data layout**: a heap-allocated `Shared` struct holding monotonically increasing `head`/`tail` `AtomicUsize` counters, a `[MaybeUninit<T>; N]` slot array wrapped in `UnsafeCell`, and an `ends` counter (starts at 2). Slot access uses `% N`, so non-power-of-two `N` works.
- **`push`**: loads `tail` (Relaxed) and `head` (Acquire); returns `Err(value)` when `tail - head == N`; otherwise writes into `tail % N` and publishes with a Release store on `tail`.
- **`pop`**: loads `head` (Relaxed) and `tail` (Acquire); returns `None` when empty; otherwise reads `head % N` and advances `head` with a Release store. FIFO order and the full/empty contract follow from the Acquire/Release pairing.
- **`len`** on both ends: `tail - head` with Acquire loads.
- **Ownership/drop**: both ends hold raw `*mut Shared` pointers; each `Drop` decrements `ends`, and the last end drops any remaining items exactly once and frees the allocation via `Box::from_raw`.
- **`Send`**: `unsafe impl Send` for both ends when `T: Send` (sync is provided by the atomics; exclusivity of each end by `&mut self`).

Public API is unchanged; all unsafe is confined to the private slot access and deallocation, with SAFETY comments.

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
use std::mem::MaybeUninit;
use std::sync::atomic::{AtomicUsize, Ordering};

struct Shared<T, const N: usize> {
    /// Consumer read position (monotonic, taken modulo N for slot access).
    head: AtomicUsize,
    /// Producer write position (monotonic, taken modulo N for slot access).
    tail: AtomicUsize,
    slots: UnsafeCell<[MaybeUninit<T>; N]>,
    /// Number of ends still alive; ring storage is freed when it reaches 0.
    ends: AtomicUsize,
}

impl<T, const N: usize> Shared<T, N> {
    /// Drops any items still stored (exactly once) and frees the allocation.
    ///
    /// # Safety
    /// Both ends must already be dropped; no other reference to the ring exists.
    unsafe fn free(shared_ptr: *mut Shared<T, N>) {
        // SAFETY: caller guarantees both ends are dropped and this is the only reference.
        let shared = unsafe { &*shared_ptr };
        let head = shared.head.load(Ordering::Relaxed);
        let tail = shared.tail.load(Ordering::Relaxed);
        let mut i = head;
        while i != tail {
            // SAFETY: single-threaded at this point, and slots in [head, tail)
            // hold initialized, owned items.
            unsafe {
                let slot = &mut (*shared.slots.get())[i % N];
                std::ptr::drop_in_place(slot.as_mut_ptr());
            }
            i += 1;
        }
        // SAFETY: last reference to this allocation.
        unsafe {
            drop(Box::from_raw(shared_ptr));
        }
    }
}

pub struct Producer<T, const N: usize> {
    shared: *mut Shared<T, N>,
    _p: PhantomData<T>,
}

pub struct Consumer<T, const N: usize> {
    shared: *mut Shared<T, N>,
    _p: PhantomData<T>,
}

pub fn channel<T, const N: usize>() -> (Producer<T, N>, Consumer<T, N>) {
    let shared: *mut Shared<T, N> = Box::leak(Box::new(Shared {
        head: AtomicUsize::new(0),
        tail: AtomicUsize::new(0),
        slots: UnsafeCell::new(std::array::from_fn(|_| MaybeUninit::uninit())),
        ends: AtomicUsize::new(2),
    }));
    (
        Producer { shared, _p: PhantomData },
        Consumer { shared, _p: PhantomData },
    )
}

impl<T, const N: usize> Producer<T, N> {
    pub fn push(&mut self, value: T) -> Result<(), T> {
        // SAFETY: this Producer uniquely owns its share of the ring; the Shared
        // allocation outlives this call.
        let shared = unsafe { &*self.shared };
        let tail = shared.tail.load(Ordering::Relaxed);
        let head = shared.head.load(Ordering::Acquire);
        if tail.wrapping_sub(head) == N {
            return Err(value);
        }
        // SAFETY: exclusive producer; slot at tail % N is free (full check above),
        // and the consumer cannot read it until tail is published below.
        unsafe {
            let slot = &mut (*shared.slots.get())[tail % N];
            slot.write(value);
        }
        shared.tail.store(tail.wrapping_add(1), Ordering::Release);
        Ok(())
    }
    pub fn len(&self) -> usize {
        // SAFETY: same as push; Shared outlives the borrow.
        let shared = unsafe { &*self.shared };
        let tail = shared.tail.load(Ordering::Acquire);
        let head = shared.head.load(Ordering::Acquire);
        tail.wrapping_sub(head)
    }
}

impl<T, const N: usize> Consumer<T, N> {
    pub fn pop(&mut self) -> Option<T> {
        // SAFETY: this Consumer uniquely owns its share of the ring; the Shared
        // allocation outlives this call.
        let shared = unsafe { &*self.shared };
        let head = shared.head.load(Ordering::Relaxed);
        let tail = shared.tail.load(Ordering::Acquire);
        if head == tail {
            return None;
        }
        // SAFETY: exclusive consumer; slot at head % N holds an initialized item
        // (non-empty check above), and the producer cannot overwrite it until
        // head is advanced below.
        let value = unsafe {
            let slot = &(*shared.slots.get())[head % N];
            std::ptr::read(slot.as_ptr())
        };
        shared.head.store(head.wrapping_add(1), Ordering::Release);
        Some(value)
    }
    pub fn len(&self) -> usize {
        // SAFETY: same as pop; Shared outlives the borrow.
        let shared = unsafe { &*self.shared };
        let tail = shared.tail.load(Ordering::Acquire);
        let head = shared.head.load(Ordering::Acquire);
        tail.wrapping_sub(head)
    }
}

impl<T, const N: usize> Drop for Producer<T, N> {
    fn drop(&mut self) {
        // SAFETY: the Shared allocation is still alive here (Drop runs before the
        // pointer field is dropped).
        let ends = unsafe { (*self.shared).ends.fetch_sub(1, Ordering::AcqRel) };
        if ends == 1 {
            // SAFETY: this was the last end; no other references remain.
            unsafe { Shared::free(self.shared) };
        }
    }
}

impl<T, const N: usize> Drop for Consumer<T, N> {
    fn drop(&mut self) {
        // SAFETY: the Shared allocation is still alive here (Drop runs before the
        // pointer field is dropped).
        let ends = unsafe { (*self.shared).ends.fetch_sub(1, Ordering::AcqRel) };
        if ends == 1 {
            // SAFETY: this was the last end; no other references remain.
            unsafe { Shared::free(self.shared) };
        }
    }
}

// SAFETY: the raw pointer is only dereferenced through atomically synchronized
// accesses (Acquire/Release on head/tail) and exclusive `&mut` access on each
// end, so there is no data race. `T: Send` guarantees the ring contents can be
// moved to another thread.
unsafe impl<T: Send, const N: usize> Send for Producer<T, N> {}
unsafe impl<T: Send, const N: usize> Send for Consumer<T, N> {}

```
