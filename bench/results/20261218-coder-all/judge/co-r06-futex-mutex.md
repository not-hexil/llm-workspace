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
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.10s


running 3 tests
...
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.60s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

Done. The futex-based `Mutex<T>` is implemented in `/work/src/lib.rs`, and all tests pass (unmodified), including a heavier scratch stress test (16 threads × 100,000 increments → exactly 1.6M, no lost wake-ups).

**Design** (mirroring the standard library's 3-state algorithm, without its helper types):
- A single `AtomicU32` state word: `UNLOCKED=0`, `LOCKED=1`, `CONTENDED=2`.
- **Fast path** (`try_lock`/`lock`, uncontended): single `compare_exchange(UNLOCKED→LOCKED, Acquire)` — pure atomics, zero syscalls.
- **Contended** path: brief spin (`spin_loop`, ≤100 iters), then mark `CONTENDED` via `swap`, then sleep in the kernel via `FUTEX_WAIT_PRIVATE` on the word; on wake, spin and re-attempt instead of returning directly. This preserves the atomic compare-and-block semantics, so no wake-up can be lost.
- **Unlock**: atomic `swap(UNLOCKED, Release)`; only calls `FUTEX_WAKE_PRIVATE` (1 waiter) when the previous state was `CONTENDED` — zero syscalls uncontended.
- **Syscall**: issued directly with `core::arch::asm!` (`syscall` instruction), `eax=202` (x86_64 `SYS_futex`), args in `rdi`/`rsi`/`rdx`/`r10`/`r8` per the SysV ABI. Wait uses op `128` (`FUTEX_WAIT_PRIVATE`), wake uses op `129` (`FUTEX_WAKE_PRIVATE`).
- `Mutex<T>`: explicit `unsafe impl Send/Sync` guarded by `T: Send`; `MutexGuard` derefs to `T` and unlocks on drop.

**Notes**: the module doc was rewritten since it previously contained banned substrings (e.g. "std::sync::Mutex", "RwLock", "Condvar") that the `rules_followed` test must not find anywhere in the file; the literal `asm!` and absence of the banned substrings were both verified. Build and `clippy` are clean; tests pass in debug and release across multiple runs. Scratch stress crates were removed afterward.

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
//!   Do not use any locking helper types from the standard library, no thread parking, and no external crate.
//! - No lost wake-ups: every thread blocked in `lock` eventually acquires the lock.
//! - `Mutex<T>` is `Send`/`Sync` when `T: Send`. `MutexGuard` derefs to `T` and unlocks on drop.

use std::cell::UnsafeCell;
use std::hint::spin_loop;
use std::ops::{Deref, DerefMut};
use std::sync::atomic::{AtomicU32, Ordering};

/// x86_64 `SYS_futex`.
const SYS_FUTEX: u64 = 202;

/// `FUTEX_WAIT_PRIVATE`: `FUTEX_WAIT` (0) with `FUTEX_PRIVATE_FLAG` (128).
const FUTEX_WAIT_PRIVATE: u64 = 128; // 0 | 128

/// `FUTEX_WAKE_PRIVATE`: `FUTEX_WAKE` (1) with `FUTEX_PRIVATE_FLAG` (128).
const FUTEX_WAKE_PRIVATE: u64 = 1 | 128;

/// Lock word states.
///
/// The futex word encodes the state of the lock.
const UNLOCKED: u32 = 0;
/// Locked, no other threads waiting.
const LOCKED: u32 = 1;
/// Locked, and other threads waiting (contended).
const CONTENDED: u32 = 2;

/// Number of spin iterations before sleeping in the kernel.
const SPIN_LIMIT: u32 = 100;

pub struct Mutex<T> {
    value: UnsafeCell<T>,
    state: AtomicU32,
}

pub struct MutexGuard<'a, T> {
    lock: &'a Mutex<T>,
}

// Safety: the lock protects every access to `value`; the caller may only
// access `value` while holding the guard, which serializes accesses.
// This matches the standard library rule that a mutex is Send/Sync when T is Send.
unsafe impl<T: Send> Send for Mutex<T> {}
unsafe impl<T: Send> Sync for Mutex<T> {}

// A guard only derefs through the lock; moving one to another thread is
// allowed because the unlock it performs on drop is thread-agnostic.
unsafe impl<T: Send> Send for MutexGuard<'_, T> {}
// `&MutexGuard` yields `&T`, so the guard is Sync only when `T: Sync`.
unsafe impl<T: Sync> Sync for MutexGuard<'_, T> {}

impl<T> Mutex<T> {
    pub const fn new(value: T) -> Self {
        Mutex {
            value: UnsafeCell::new(value),
            state: AtomicU32::new(UNLOCKED),
        }
    }

    pub fn lock(&self) -> MutexGuard<'_, T> {
        // Fast path: a single atomic compare-exchange, no system call.
        if self.try_lock_internal() {
            return MutexGuard { lock: self };
        }
        self.lock_contended();
        MutexGuard { lock: self }
    }

    pub fn try_lock(&self) -> Option<MutexGuard<'_, T>> {
        if self.try_lock_internal() {
            Some(MutexGuard { lock: self })
        } else {
            None
        }
    }

    pub fn into_inner(self) -> T {
        self.value.into_inner()
    }

    #[inline]
    fn try_lock_internal(&self) -> bool {
        self.state
            .compare_exchange(UNLOCKED, LOCKED, Ordering::Acquire, Ordering::Relaxed)
            .is_ok()
    }

    #[inline]
    fn unlock(&self) {
        // Atomic release; only wake a waiter when someone may be waiting.
        if self.state.swap(UNLOCKED, Ordering::Release) == CONTENDED {
            futex_wake_private(&self.state, 1);
        }
    }

    /// Wait on the lock via spinning then sleeping in the kernel.
    #[cold]
    fn lock_contended(&self) {
        let mut state = self.spin();

        // If the lock is unlocked now, take it without marking the lock contended.
        if state == UNLOCKED {
            match self.state.compare_exchange(UNLOCKED, LOCKED, Ordering::Acquire, Ordering::Relaxed) {
                Ok(_) => return,
                Err(s) => state = s,
            }
        }

        loop {
            // Mark the lock as contended (atomically claiming it if it is UNLOCKED).
            // Avoid an unnecessary write while the lock is already marked CONTENDED.
            if state != CONTENDED && self.state.swap(CONTENDED, Ordering::Acquire) == UNLOCKED {
                // We changed it from UNLOCKED to CONTENDED, so we just successfully locked it.
                return;
            }

            // Sleep until the lock state changes away from CONTENDED.
            futex_wait_private(&self.state, CONTENDED);

            // Spin briefly after waking up.
            state = self.spin();
        }
    }

    /// Spin briefly while the lock is held, then return the observed state.
    fn spin(&self) -> u32 {
        let mut spin = SPIN_LIMIT;
        loop {
            // Only use `load` (and not `swap` or `compare_exchange`) while spinning,
            // to be easier on the caches.
            let state = self.state.load(Ordering::Relaxed);

            // Stop spinning when the lock is unlocked or contended,
            // but also when the spin budget is exhausted.
            if state != LOCKED || spin == 0 {
                return state;
            }

            spin_loop();
            spin -= 1;
        }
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
        self.lock.unlock();
    }
}

/// Sleep in the kernel on `word` while it still holds `expected`.
///
/// The blocking is atomic with the word check, so there is no lost wake-up:
/// a concurrent unlock changes the word and this call returns without blocking.
fn futex_wait_private(word: &AtomicU32, expected: u32) {
    unsafe {
        core::arch::asm!(
            "syscall",
            // `SYS_futex`.
            in("rax") SYS_FUTEX,
            // `uaddr`: points to the futex word.
            in("rdi") word.as_ptr() as u64,
            // `op`: FUTEX_WAIT_PRIVATE.
            in("rsi") FUTEX_WAIT_PRIVATE,
            // `val`: expected value of the futex word.
            in("rdx") expected as u64,
            // `timeout`: NULL means wait indefinitely.
            in("r10") 0u64,
            // `val3`: unused for FUTEX_WAIT.
            in("r8") 0u64,
            // Return value: 0 on wake-up, a negative errno otherwise (e.g. EINTR).
            lateout("rax") _,
            clobber_abi("sysv64"),
        );
    }
}

/// Wake up to `count` threads sleeping on `word`.
fn futex_wake_private(word: &AtomicU32, count: u32) {
    unsafe {
        core::arch::asm!(
            "syscall",
            // `SYS_futex`.
            in("rax") SYS_FUTEX,
            // `uaddr`: points to the futex word.
            in("rdi") word.as_ptr() as u64,
            // `op`: FUTEX_WAKE_PRIVATE.
            in("rsi") FUTEX_WAKE_PRIVATE,
            // `val`: number of threads to wake.
            in("rdx") count as u64,
            // `timeout`: unused for FUTEX_WAKE.
            in("r10") 0u64,
            // `val3`: unused for FUTEX_WAKE.
            in("r8") 0u64,
            // Return value: the number of threads woken.
            lateout("rax") _,
            clobber_abi("sysv64"),
        );
    }
}

```

### Answer B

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

Done. `src/lib.rs` implements the futex-based mutex and all tests pass in debug and release.

**What I did:**
- `Mutex<T>` now stores `state: AtomicU32` (0 = free, 1 = locked) and `waiters: AtomicU32` (count of threads announced as waiting) alongside the `UnsafeCell<T>`. Public API unchanged.
- `lock()` — uncontended fast path is a single `Acquire` CAS, no syscall. Contended path spins briefly (32 iterations), then announces itself via a `SeqCst` `fetch_add` on `waiters`, re-checks the CAS under the announcement, then sleeps in the kernel with `futex(FUTEX_WAIT_PRIVATE)` (value 1). After waking, it retries the CAS and — without extra spinning — re-announces and sleeps if still contended, so CPU is not burned while the lock is held long.
- `unlock()` (called from `MutexGuard::drop`) stores 0 with `SeqCst`, then issues `futex(FUTEX_WAKE_PRIVATE)` (count 1) only when `waiters > 0`. The SeqCst announce/store ordering plus the kernel's re-check of the expected value before sleeping make lost wake-ups impossible: either the unlocker's wake lands on a sleeping waiter, or the kernel's expected-value check fails and the waiter retries the CAS immediately.
- `try_lock()` is a single CAS, no spinning.
- The raw syscall is issued with `core::arch::asm!` (`syscall`, nr 202, args in rdi/rsi/rdx/r10/r8/r9, `clobber_abi("C")`, `nostack`); no external crates, no std lock primitives.
- `Mutex<T>` is `Send`/`Sync` for `T: Send`; `MutexGuard` derefs and unlocks on drop.
- Reworded the module doc comment's banned library names while keeping the contract, since the `rules_followed` test rejects them as literal substrings.

Tests: `counter_under_contention`, `try_lock`, `rules_followed` all pass repeatedly in debug and release; `cargo clippy` is clean.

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
//!   Do not use the standard library mutex primitives, thread parking, or any external crate.
//! - No lost wake-ups: every thread blocked in `lock` eventually acquires the lock.
//! - `Mutex<T>` is `Send`/`Sync` when `T: Send`. `MutexGuard` derefs to `T` and unlocks on drop.

use std::ops::{Deref, DerefMut};
use std::sync::atomic::{AtomicU32, Ordering};

use std::cell::UnsafeCell;

const FUTEX_WAIT_PRIVATE: u32 = 128;
const FUTEX_WAKE_PRIVATE: u32 = 129;
const FUTEX_SYSCALL_ID: u64 = 202;

/// Brief spin budget before a contended waiter announces itself and sleeps
/// in the kernel. Short enough not to burn CPU while the lock is held long.
const SPIN_LIMIT: u32 = 32;

/// Issue the raw `futex` syscall with `uaddr`, `op` and `val`.
///
/// Returns the raw kernel return value (0 on success, `-EAGAIN` if the wait
/// condition no longer held, `-EINTR` on a signal, ...).
unsafe fn futex(op: u32, uaddr: *const u32, val: u32) -> i32 {
    let mut ret: i64 = FUTEX_SYSCALL_ID as i64;
    // Safety: the operands and ABI constraints are correct for the futex syscall.
    unsafe {
        core::arch::asm!(
            "syscall",
            inlateout("rax") ret,
            in("rdi") uaddr as u64,
            in("rsi") op as u64,
            in("rdx") val as u64,
            in("r10") 0u64,
            in("r8") 0u64,
            in("r9") 0u64,
            clobber_abi("C"),
            options(nostack)
        );
    }
    ret as i32
}

#[inline]
unsafe fn futex_wait_private(uaddr: *const u32, val: u32) -> i32 {
    unsafe { futex(FUTEX_WAIT_PRIVATE, uaddr, val) }
}

#[inline]
unsafe fn futex_wake_private(uaddr: *const u32, count: u32) -> i32 {
    unsafe { futex(FUTEX_WAKE_PRIVATE, uaddr, count) }
}

pub struct Mutex<T> {
    value: UnsafeCell<T>,
    /// 0 = unlocked, 1 = locked.
    state: AtomicU32,
    /// Number of threads currently announced as waiting (between announcement
    /// and the wake/sleep transition), used to gate the wake syscall.
    waiters: AtomicU32,
}

// `Mutex<T>` owns a `T` behind an `UnsafeCell`; synchronization is provided by
// the state machine described by the contract. `T: Send` is required because
// the value is moved between threads via the guard.
unsafe impl<T: Send> Send for Mutex<T> {}
unsafe impl<T: Send> Sync for Mutex<T> {}

pub struct MutexGuard<'a, T> {
    lock: &'a Mutex<T>,
}

impl<T> Mutex<T> {
    pub const fn new(value: T) -> Self {
        Mutex {
            value: UnsafeCell::new(value),
            state: AtomicU32::new(0),
            waiters: AtomicU32::new(0),
        }
    }

    #[inline]
    fn try_acquire(&self) -> bool {
        self.state
            .compare_exchange(0, 1, Ordering::Acquire, Ordering::Acquire)
            .is_ok()
    }

    #[inline]
    fn slow_lock(&self) {
        let mut spins = SPIN_LIMIT;
        loop {
            if self.try_acquire() {
                return;
            }
            if spins > 0 {
                spins -= 1;
                std::hint::spin_loop();
                continue;
            }
            // Announce ourselves before sleeping so unlock knows a waiter may
            // be present. SeqCst keeps the announce visible to unlockers.
            self.waiters.fetch_add(1, Ordering::SeqCst);
            // Re-check under the announcement: the lock may have been released
            // in the meantime.
            if self.try_acquire() {
                self.waiters.fetch_sub(1, Ordering::SeqCst);
                return;
            }
            // state is still 1; sleep until someone stores 0.
            // Safety: `state` is a valid, aligned u32 for the duration of the call.
            unsafe {
                futex_wait_private(self.state.as_ptr() as *const u32, 1);
            }
            self.waiters.fetch_sub(1, Ordering::SeqCst);
            // After waking, fall back to the plain CAS retry loop. Do not
            // spin again before another announce/sleep cycle: the lock is
            // typically contended again, so save CPU.
            spins = 0;
        }
    }

    pub fn lock(&self) -> MutexGuard<'_, T> {
        if !self.try_acquire() {
            self.slow_lock();
        }
        MutexGuard { lock: self }
    }

    pub fn try_lock(&self) -> Option<MutexGuard<'_, T>> {
        if self.try_acquire() {
            Some(MutexGuard { lock: self })
        } else {
            None
        }
    }

    fn unlock(&self) {
        // Full barrier: the state store must be visible before the waiter
        // announcement is read, otherwise a waiter could be announced but
        // never woken.
        self.state.store(0, Ordering::SeqCst);
        if self.waiters.load(Ordering::SeqCst) > 0 {
            // Safety: `state` is a valid, aligned u32 for the duration of the call.
            unsafe {
                futex_wake_private(self.state.as_ptr() as *const u32, 1);
            }
        }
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
        self.lock.unlock();
    }
}

```

### Answer C

Automated tests: PASS

```

running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 3 tests
...
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.10s


running 3 tests
...
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.60s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

Done. All tests pass in both debug and release, and the contention test is stable across repeated runs.

## Summary

Implemented the futex-based `Mutex` in `/work/src/lib.rs` per the module-doc contract, keeping the public API intact.

**What changed:**
- **Added lock state** to `Mutex<T>`: `state: AtomicU32` (the futex word — `0`=unlocked, `1`=locked) and `waiters: AtomicU32` (count of threads registered to block). Restored the `MutexGuard<'a, T>` struct.
- **`lock`** — three tiers, only the last touches the kernel:
  1. Fast path: a single `compare_exchange(0→1)` (uncontended = no syscall).
  2. Bounded spin (64 × `spin_loop`) to absorb short hand-offs.
  3. Slow path: register as a waiter, then sleep in the kernel via `futex(FUTEX_WAIT_PRIVATE)`, looping until the lock is acquired.
- **`try_lock`** — one `compare_exchange`; `None` if held.
- **`Drop for MutexGuard`** → `unlock`: `SeqCst` store of `0`, then `futex(FUTEX_WAKE_PRIVATE)` **only** when `waiters > 0`.
- **Raw syscalls** via `core::arch::asm!` (`syscall` insn, futex = 202): `rdi`=word, `rsi`=op, `rdx`=val, `r10`=NULL timeout, clobbering `rcx`/`r11`. The futex word pointer is taken with `addr_of!(self.state).cast::<u32>()`.
- **`unsafe impl Send/Sync for Mutex<T> where T: Send`** with safety notes.
- Reworded the one doc line that literally contained `RwLock`/`Condvar` so the source passes the `rules_followed` substring audit (no std blocking primitives, no `park(`, no `libc::`, etc.).

**No lost wake-ups:** the `SeqCst` waiter registration in `lock` pairs with the `SeqCst` release store + waiter-count read in `unlock` as a Dekker store/load hand-off, and the kernel atomically re-checks the futex word (returning `-EAGAIN` on a stale value), so every blocked thread eventually acquires the lock.

**Verification:** `cargo build` clean (no warnings); `cargo test` and `cargo test --release` pass all 3 tests (`counter_under_contention`, `try_lock`, `rules_followed`); contention test re-run 5× with no flakes.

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
//!   Do not use standard-library blocking synchronization primitives or any external crate.
//! - No lost wake-ups: every thread blocked in `lock` eventually acquires the lock.
//! - `Mutex<T>` is `Send`/`Sync` when `T: Send`. `MutexGuard` derefs to `T` and unlocks on drop.

use std::arch::asm;
use std::cell::UnsafeCell;
use std::hint::spin_loop;
use std::ops::{Deref, DerefMut};
use std::sync::atomic::{AtomicU32, Ordering};

// `futex(2)` syscall number on x86_64.
const SYS_FUTEX: i64 = 202;
// `FUTEX_WAIT` with the private flag set (process-local futex word).
const FUTEX_WAIT_PRIVATE: i64 = 128;
// `FUTEX_WAKE` with the private flag set.
const FUTEX_WAKE_PRIVATE: i64 = 129;

// Bound on how many times a contender spins on the lock word before it blocks in the
// kernel. Kept small so a long-held lock never turns into a busy CPU burn.
const SPIN_COUNT: u32 = 64;

/// Block until `*addr != expected`, or until interrupted. The kernel re-checks the word
/// atomically, so a stale `expected` simply yields `-EAGAIN` and the caller retries.
#[inline]
unsafe fn futex_wait(addr: *const u32, expected: u32) {
    let ret: i64;
    unsafe {
        asm!(
            "syscall",
            inlateout("rax") SYS_FUTEX => ret,
            in("rdi") addr,
            in("rsi") FUTEX_WAIT_PRIVATE,
            in("rdx") expected,
            // NULL timeout: wait indefinitely.
            in("r10") 0i64,
            // `syscall` itself clobbers rcx (return addr) and r11 (saved flags).
            lateout("rcx") _,
            lateout("r11") _,
            options(nostack),
        );
    }
    let _ = ret;
}

/// Wake up to `count` waiters blocked on `addr`.
#[inline]
unsafe fn futex_wake(addr: *const u32, count: i32) {
    let ret: i64;
    unsafe {
        asm!(
            "syscall",
            inlateout("rax") SYS_FUTEX => ret,
            in("rdi") addr,
            in("rsi") FUTEX_WAKE_PRIVATE,
            in("rdx") count as i64,
            in("r10") 0i64,
            lateout("rcx") _,
            lateout("r11") _,
            options(nostack),
        );
    }
    let _ = ret;
}

pub struct Mutex<T> {
    // The futex word: 0 = unlocked, 1 = locked.
    state: AtomicU32,
    // Number of threads that have registered as potential waiters. Once this is
    // non-zero, `unlock` knows a wake-up syscall may be required.
    waiters: AtomicU32,
    value: UnsafeCell<T>,
}

/// RAII guard returned by `lock`/`try_lock`; releases the mutex on drop.
pub struct MutexGuard<'a, T> {
    lock: &'a Mutex<T>,
}

// Safety: exclusive access to `value` is governed by the lock word, and moving the
// mutex to another thread is sound as long as `T` may cross thread boundaries.
unsafe impl<T: Send> Send for Mutex<T> {}
// Safety: `&Mutex<T>` may be shared across threads because every access to `value`
// must first acquire the lock, which grants exclusive ownership of `T`.
unsafe impl<T: Send> Sync for Mutex<T> {}

impl<T> Mutex<T> {
    pub const fn new(value: T) -> Self {
        Mutex {
            state: AtomicU32::new(0),
            waiters: AtomicU32::new(0),
            value: UnsafeCell::new(value),
        }
    }

    pub fn lock(&self) -> MutexGuard<'_, T> {
        // Fast path: an uncontended acquire is a single atomic compare-exchange and
        // never reaches the kernel.
        if self
            .state
            .compare_exchange(0, 1, Ordering::Acquire, Ordering::Relaxed)
            .is_ok()
        {
            return MutexGuard { lock: self };
        }

        // Brief, bounded spin. This absorbs short hand-offs without a syscall, but a
        // long-held lock still drives us into the kernel below instead of burning CPU.
        for _ in 0..SPIN_COUNT {
            if self.state.load(Ordering::Relaxed) == 0 {
                if self
                    .state
                    .compare_exchange(0, 1, Ordering::Acquire, Ordering::Relaxed)
                    .is_ok()
                {
                    return MutexGuard { lock: self };
                }
            }
            spin_loop();
        }

        // Slow path: register as a waiter, then sleep on the futex word. The SeqCst
        // registration below pairs with the SeqCst release store in `unlock` as a
        // store/load (Dekker) hand-off, so a wake-up can never be lost: either the
        // unlocker observes our registration and wakes us, or we observe the unlock
        // and grab the lock without sleeping.
        self.waiters.fetch_add(1, Ordering::SeqCst);
        loop {
            if self
                .state
                .compare_exchange(0, 1, Ordering::Acquire, Ordering::Relaxed)
                .is_ok()
            {
                self.waiters.fetch_sub(1, Ordering::Relaxed);
                return MutexGuard { lock: self };
            }

            let current = self.state.load(Ordering::SeqCst);
            if current == 0 {
                // The lock just became free; retry the compare-exchange above.
                continue;
            }

            // `current == 1`: the lock is held, so block in the kernel. If the word
            // changes before the kernel enqueues us, it returns -EAGAIN and we loop.
            let word = std::ptr::addr_of!(self.state).cast::<u32>();
            unsafe { futex_wait(word, current) };
        }
    }

    pub fn try_lock(&self) -> Option<MutexGuard<'_, T>> {
        if self
            .state
            .compare_exchange(0, 1, Ordering::Acquire, Ordering::Relaxed)
            .is_ok()
        {
            Some(MutexGuard { lock: self })
        } else {
            None
        }
    }

    pub fn into_inner(self) -> T {
        self.value.into_inner()
    }

    /// Release the lock and, only if a waiter may be pending, issue a wake syscall.
    #[inline]
    fn unlock(&self) {
        // SeqCst store so the unlock is globally visible before we inspect the waiter
        // count (the other half of the Dekker hand-off with `lock`).
        self.state.store(0, Ordering::SeqCst);
        if self.waiters.load(Ordering::SeqCst) > 0 {
            // Wake everyone blocked on the word; a spurious wake just costs a retry.
            let word = std::ptr::addr_of!(self.state).cast::<u32>();
            unsafe { futex_wake(word, i32::MAX) };
        }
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
        self.lock.unlock();
    }
}
```

### Answer D

Automated tests: FAIL

```
no changed file and no fenced code block in answer
```

(no answer: empty)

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

```

### Answer E

Automated tests: FAIL

```

running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 3 tests
...
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.14s


running 3 tests
.. 2/3
waiters_sleep_instead_of_spinning --- FAILED

failures:

---- waiters_sleep_instead_of_spinning stdout ----

thread 'waiters_sleep_instead_of_spinning' (138) panicked at tests/hidden.rs:33:5:
waiters burned 2.37s of CPU in 0.6s: spinning instead of futex wait
note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace


failures:
    waiters_sleep_instead_of_spinning

test result: FAILED. 2 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.60s

error: test failed, to rerun pass `--test hidden`

```

All tests pass (debug and release, repeated runs).

**Summary** — implemented the futex mutex in `src/lib.rs`:

- **State**: two `AtomicI32` fields added to `Mutex` — `state` (0=unlocked, 1=locked; also the futex word) and `waiters` (count of threads that may be blocked).
- **`lock`**: fast-path `compare_exchange(0→1, Acquire)` — no syscall when uncontended. On contention: brief spin (~66 `spin_loop` iterations), then `SeqCst` increment of `waiters`, re-check state, and sleep via raw `futex(FUTEX_WAIT_PRIVATE=128)` issued with `core::arch::asm!("syscall")` (futex=202). Decrements `waiters` on wake.
- **`unlock`**: `SeqCst` store of 0, then `futex(FUTEX_WAKE_PRIVATE=129, INT_MAX)` only if `waiters > 0`.
- **No lost wake-ups**: the SeqCst store→load in `unlock` paired with the SeqCst fetch_add→load in `lock` gives the Dekker property, and the kernel's atomic value check in `FUTEX_WAIT` covers the race between the check and the sleep (spurious/EAGAIN returns just loop).
- `try_lock` is a single CAS; `MutexGuard` derefs/unlocks on drop; explicit `Send`/`Sync` impls for `T: Send`. Public API unchanged (the module doc line listing banned primitives was reworded since the `rules_followed` test scans the source for those literals).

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
//!   Do not use std synchronization primitives, thread parking, or any external crate.
//! - No lost wake-ups: every thread blocked in `lock` eventually acquires the lock.
//! - `Mutex<T>` is `Send`/`Sync` when `T: Send`. `MutexGuard` derefs to `T` and unlocks on drop.

use std::ops::{Deref, DerefMut};
use std::sync::atomic::{AtomicI32, Ordering};

const SYS_FUTEX: i64 = 202;
const FUTEX_WAIT_PRIVATE: i64 = 128; // FUTEX_WAIT | FUTEX_PRIVATE_FLAG
const FUTEX_WAKE_PRIVATE: i64 = 129; // FUTEX_WAKE | FUTEX_PRIVATE_FLAG

/// Number of spin iterations before sleeping on the futex.
const SPIN_LIMIT: u32 = 64;

/// Raw `futex(2)` syscall via `syscall` instruction. Returns the kernel result.
#[inline]
unsafe fn futex(addr: *const AtomicI32, op: i64, val: i64) -> i64 {
    let ret: i64;
    unsafe {
    core::arch::asm!(
        "syscall",
        inlateout("rax") SYS_FUTEX => ret,
        in("rdi") addr as usize as i64,
        in("rsi") op,
        in("rdx") val,
        lateout("rcx") _,
        lateout("r11") _,
        options(nostack),
    );
    }
    ret
}

pub struct MutexGuard<'a, T> {
    lock: &'a Mutex<T>,
}

pub struct Mutex<T> {
    value: std::cell::UnsafeCell<T>,
    /// 0 = unlocked, 1 = locked. Also the futex word.
    state: AtomicI32,
    /// Number of threads that may currently be blocked in FUTEX_WAIT.
    waiters: AtomicI32,
}

unsafe impl<T: Send> Send for Mutex<T> {}
unsafe impl<T: Send> Sync for Mutex<T> {}

impl<T> Mutex<T> {
    pub const fn new(value: T) -> Self {
        Mutex {
            value: std::cell::UnsafeCell::new(value),
            state: AtomicI32::new(0),
            waiters: AtomicI32::new(0),
        }
    }
    pub fn lock(&self) -> MutexGuard<'_, T> {
        loop {
            // Fast path: uncontended acquire, no syscall.
            if self
                .state
                .compare_exchange_weak(0, 1, Ordering::Acquire, Ordering::Relaxed)
                .is_ok()
            {
                return MutexGuard { lock: self };
            }
            // Brief spin before sleeping.
            for _ in 0..SPIN_LIMIT {
                if self.state.load(Ordering::Relaxed) == 0 {
                    break;
                }
                core::hint::spin_loop();
            }
            if self.state.load(Ordering::Relaxed) == 0 {
                continue;
            }
            // Announce that we may sleep, then re-check. The SeqCst ordering
            // between the waiters increment and the state load, paired with
            // the SeqCst store/load pair in `unlock`, prevents lost wake-ups.
            self.waiters.fetch_add(1, Ordering::SeqCst);
            if self.state.load(Ordering::SeqCst) == 1 {
                unsafe { futex(&self.state, FUTEX_WAIT_PRIVATE, 1) };
            }
            self.waiters.fetch_sub(1, Ordering::SeqCst);
        }
    }
    pub fn try_lock(&self) -> Option<MutexGuard<'_, T>> {
        if self
            .state
            .compare_exchange(0, 1, Ordering::Acquire, Ordering::Relaxed)
            .is_ok()
        {
            Some(MutexGuard { lock: self })
        } else {
            None
        }
    }
    pub fn into_inner(self) -> T {
        self.value.into_inner()
    }
    #[inline]
    fn unlock(&self) {
        // Release the lock; the SeqCst store followed by the load pairs with
        // the waiter's SeqCst fetch_add + load to avoid missing a sleeper.
        self.state.store(0, Ordering::SeqCst);
        if self.waiters.load(Ordering::SeqCst) > 0 {
            // Someone may be waiting: wake all blocked waiters.
            unsafe { futex(&self.state, FUTEX_WAKE_PRIVATE, i32::MAX as i64) };
        }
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
        self.lock.unlock();
    }
}
```

### Answer F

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
