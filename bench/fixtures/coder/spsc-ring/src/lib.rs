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

pub struct Producer<T, const N: usize> {
    _p: PhantomData<T>,
}

pub struct Consumer<T, const N: usize> {
    _p: PhantomData<T>,
}

pub fn channel<T, const N: usize>() -> (Producer<T, N>, Consumer<T, N>) {
    todo!()
}

impl<T, const N: usize> Producer<T, N> {
    pub fn push(&mut self, value: T) -> Result<(), T> {
        let _ = value;
        todo!()
    }
    pub fn len(&self) -> usize {
        todo!()
    }
}

impl<T, const N: usize> Consumer<T, N> {
    pub fn pop(&mut self) -> Option<T> {
        todo!()
    }
    pub fn len(&self) -> usize {
        todo!()
    }
}
