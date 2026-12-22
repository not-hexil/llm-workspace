# Task co-r06-futex-mutex

## Prompt

Implement the futex-based Mutex in src/lib.rs (crate `futex_mutex`) for x86_64 Linux. The contract is in
the module doc comment. Keep the public API exactly as declared.

Files given to the model (read them under bench/): fixtures/coder/futex-mutex/src/lib.rs, fixtures/coder/futex-mutex/tests/basic.rs

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Three-state protocol (unlocked/locked/contended) or equivalent so unlock only calls FUTEX_WAKE when needed
2. Correct syscall asm: rax=202, args in rdi/rsi/rdx/r10, rcx and r11 clobbered
3. Acquire on lock, Release on unlock; FUTEX_WAIT re-checks the value (handles EAGAIN/spurious wakeups)

## Answers

### Answer A

Automated tests: PASS

```

running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 3 tests
...
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.11s


running 3 tests
...
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.60s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

Now let me empirically verify the futex syscall arguments with a probe program (copying the syscall wrappers):

File `src/lib.rs` as left by the model:

```
//! A futex-based mutex for x86_64 Linux, written against the raw syscall ABI.
//!
//! Contract:
//! - Uncontended `lock`/`unlock` must not make any system call (atomics only).
//! - Contended waiters must SLEEP in the kernel with `futex(FUTEX_WAIT_PRIVATE)`, and unlock must wake
//!   a waiter with `futex(FUTEX_WAKE_PRIVATE)` only when someone may be waiting. Brief spinning
//!   before sleeping is fine; burning CPU while the lock is held for a long time is not.
//! - Make the syscall yourself with `core::arch::asm!` (`syscall` instruction, futex = 202).
//!   Do not use the standard synchronization machinery, or any external crate.
//! - No lost wake-ups: every thread blocked in `lock` eventually acquires the lock.
//! - `Mutex<T>` is `Send`/`Sync` when `T: Send`. `MutexGuard` derefs to `T` and unlocks on drop.

use std::ops::{Deref, DerefMut};
use std::sync::atomic::{AtomicBool, AtomicU32, AtomicUsize, Ordering};

// x86_64 Linux futex syscall number.
const SYS_FUTEX: usize = 202;
// futex commands, with the process-private flag (FUTEX_PRIVATE_FLAG = 128).
const FUTEX_WAIT_PRIVATE: usize = 128;
const FUTEX_WAKE_PRIVATE: usize = 129;
// How many uncontended attempts to grab the lock before sleeping in the kernel.
const SPIN_COUNT: usize = 16;

pub struct Mutex<T> {
    value: std::cell::UnsafeCell<T>,
    locked: AtomicBool,
    futex_word: AtomicU32,
    waiters: AtomicUsize,
}

pub struct MutexGuard<'a, T> {
    lock: &'a Mutex<T>,
}

impl<T> Mutex<T> {
    pub const fn new(value: T) -> Self {
        Mutex {
            value: std::cell::UnsafeCell::new(value),
            locked: AtomicBool::new(false),
            futex_word: AtomicU32::new(0),
            waiters: AtomicUsize::new(0),
        }
    }

    pub fn lock(&self) -> MutexGuard<'_, T> {
        loop {
            // Fast path: uncontended acquisition (atomics only, no syscall).
            if let Some(g) = self.try_acquire() {
                return g;
            }
            // Brief spin: try a few times to grab the lock before sleeping.
            let mut spins = 0;
            while spins < SPIN_COUNT {
                if let Some(g) = self.try_acquire() {
                    return g;
                }
                spins += 1;
            }
            // Wait for the lock in the kernel. First become a waiter so that
            // `unlock` wakes us: register in the waiter count, then re-check.
            self.waiters.fetch_add(1, Ordering::SeqCst);
            let expected = self.futex_word.load(Ordering::Relaxed);
            if let Some(g) = self.try_acquire() {
                // The lock became free while we were registering: take it.
                self.waiters.fetch_sub(1, Ordering::SeqCst);
                return g;
            }
            // Sleep on the futex word until it changes or we are woken.
            // If the word changed first, the syscall returns immediately.
            let addr = futex_word_addr(&self.futex_word);
            let _ = unsafe { futex_wait(addr, expected) };
            self.waiters.fetch_sub(1, Ordering::SeqCst);
            // Loop and retry the acquisition.
        }
    }

    pub fn try_lock(&self) -> Option<MutexGuard<'_, T>> {
        self.try_acquire()
    }

    pub fn into_inner(self) -> T {
        self.value.into_inner()
    }

    // Atomically acquire the lock if it is free.
    fn try_acquire(&self) -> Option<MutexGuard<'_, T>> {
        match self.locked.compare_exchange_weak(false, true, Ordering::Acquire, Ordering::Relaxed) {
            Ok(_) => Some(MutexGuard { lock: self }),
            Err(_) => None,
        }
    }

    // Release the lock, advance the futex word, and wake a waiter if any.
    fn unlock(&self) {
        self.locked.store(false, Ordering::Release);
        // Advance the futex word so a waiter with a stale expected value
        // fails immediately instead of sleeping.
        self.futex_word.fetch_add(1, Ordering::SeqCst);
        // Wake a waiter if someone may be waiting.
        let n = self.waiters.load(Ordering::SeqCst);
        if n > 0 {
            let addr = futex_word_addr(&self.futex_word);
            let _ = unsafe { futex_wake(addr, n) };
        }
    }
}

// syscall wrappers for x86_64: syscall number in rax, args in rdi, rsi, rdx, r10.
unsafe fn syscall3(n: usize, a1: usize, a2: usize, a3: usize) -> isize {
    let ret: isize;
    unsafe {
        core::arch::asm!(
            "syscall",
            in("rax") n as isize,
            in("rdi") a1 as isize,
            in("rsi") a2 as isize,
            in("rdx") a3 as isize,
            lateout("rax") ret,
            out("rcx") _,
            out("r11") _,
        );
    }
    ret
}

unsafe fn syscall4(n: usize, a1: usize, a2: usize, a3: usize, a4: usize) -> isize {
    let ret: isize;
    unsafe {
        core::arch::asm!(
            "syscall",
            in("rax") n as isize,
            in("rdi") a1 as isize,
            in("rsi") a2 as isize,
            in("rdx") a3 as isize,
            in("r10") a4 as isize,
            lateout("rax") ret,
            out("rcx") _,
            out("r11") _,
        );
    }
    ret
}

fn futex_word_addr(word: &AtomicU32) -> *const u32 {
    word as *const AtomicU32 as *const u32
}

// futex(uaddr, FUTEX_WAIT_PRIVATE, expected)
unsafe fn futex_wait(addr: *const u32, expected: u32) -> isize {
    unsafe { syscall4(SYS_FUTEX, addr as usize, FUTEX_WAIT_PRIVATE, expected as usize, 0) }
}

// futex(uaddr, FUTEX_WAKE_PRIVATE, count)
unsafe fn futex_wake(addr: *const u32, count: usize) -> isize {
    unsafe { syscall3(SYS_FUTEX, addr as usize, FUTEX_WAKE_PRIVATE, count) }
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
        self.lock.unlock();
    }
}

unsafe impl<T: Send> Send for Mutex<T> {}
unsafe impl<T: Send> Sync for Mutex<T> {}

```
