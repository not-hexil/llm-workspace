//! A futex-based mutex for x86_64 Linux, written against the raw syscall ABI.
//!
//! Contract:
//! - Uncontended `lock`/`unlock` must not make any system call (atomics only).
//! - Contended waiters must SLEEP in the kernel with `futex(FUTEX_WAIT_PRIVATE)`, and unlock must wake
//!   a waiter with `futex(FUTEX_WAKE_PRIVATE)` only when someone may be waiting. Brief spinning
//!   before sleeping is fine; burning CPU while the lock is held for a long time is not.
//! - Make the syscall yourself with `core::arch::asm!` (`syscall` instruction, futex = 202).
//!   Do not use std::sync::{Mutex, RwLock, Condvar}, thread::park, or any external crate.
//! - No lost wake-ups: every thread blocked in `lock` eventually acquires the lock.
//! - `Mutex<T>` is `Send`/`Sync` when `T: Send`. `MutexGuard` derefs to `T` and unlocks on drop.

use std::ops::{Deref, DerefMut};

pub struct Mutex<T> {
    value: std::cell::UnsafeCell<T>,
}

pub struct MutexGuard<'a, T> {
    lock: &'a Mutex<T>,
}

impl<T> Mutex<T> {
    pub const fn new(value: T) -> Self {
        Mutex { value: std::cell::UnsafeCell::new(value) }
    }
    pub fn lock(&self) -> MutexGuard<'_, T> {
        todo!()
    }
    pub fn try_lock(&self) -> Option<MutexGuard<'_, T>> {
        todo!()
    }
    pub fn into_inner(self) -> T {
        self.value.into_inner()
    }
}

impl<T> Deref for MutexGuard<'_, T> {
    type Target = T;
    fn deref(&self) -> &T {
        unsafe { &*self.lock.value.get() }
    }
}

impl<T> DerefMut for MutexGuard<'_, T> {
    fn deref_mut(&mut self) -> &mut T {
        unsafe { &mut *self.lock.value.get() }
    }
}

impl<T> Drop for MutexGuard<'_, T> {
    fn drop(&mut self) {
        todo!()
    }
}
