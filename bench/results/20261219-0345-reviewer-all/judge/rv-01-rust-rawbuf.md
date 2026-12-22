# Task rv-01-rust-rawbuf

## Prompt

Review this Rust code for soundness and correctness bugs. For each defect give the location, why it is
wrong, the consequence, and a fix. Do not report style issues.

```rust
use std::alloc::{alloc, dealloc, Layout};
use std::{ptr, slice};

/// Fixed-capacity buffer. Public API is safe.
pub struct RawBuf<T> { ptr: *mut T, cap: usize, len: usize }

impl<T> RawBuf<T> {
    pub fn with_capacity(cap: usize) -> Self {
        let layout = Layout::array::<T>(cap).unwrap();
        let ptr = unsafe { alloc(layout) as *mut T };
        RawBuf { ptr, cap, len: 0 }
    }
    pub fn push(&mut self, v: T) {
        assert!(self.len < self.cap);
        unsafe { *self.ptr.add(self.len) = v; }
        self.len += 1;
    }
    pub fn pop(&mut self) -> Option<T> {
        if self.len == 0 { return None; }
        self.len -= 1;
        Some(unsafe { ptr::read(self.ptr.add(self.len)) })
    }
    pub fn get(&self, i: usize) -> &T {
        unsafe { &*self.ptr.add(i) }
    }
    pub fn as_slice(&self) -> &[T] {
        unsafe { slice::from_raw_parts(self.ptr, self.len) }
    }
}

impl<T> Drop for RawBuf<T> {
    fn drop(&mut self) {
        unsafe { dealloc(self.ptr as *mut u8, Layout::array::<T>(self.cap).unwrap()); }
    }
}

unsafe impl<T> Send for RawBuf<T> {}
unsafe impl<T: Sync> Sync for RawBuf<T> {}
```

## Planted defects (score each 1 = found and correctly explained, 0 = not found)

1. with_capacity: alloc with a zero-size layout (cap == 0 or zero-sized T) is UB, and a null return (allocation failure) is not checked (should call handle_alloc_error / use NonNull::dangling for zero size)
2. push: `*ptr = v` assigns through uninitialised memory, which drops the old (garbage) value first: UB; must use ptr::write
3. get: no bounds check against len, so safe code can read uninitialised or out-of-bounds memory
4. Drop deallocates without dropping the len live elements (their destructors never run: leak of owned resources)
5. Send is implemented for every T; it must be bounded by T: Send (otherwise e.g. Rc can be moved across threads)

Also count false_positives: claimed defects that are not real.

## Answers

### Answer A

Here are the soundness and correctness defects found in the provided code:

### 1. Undefined Behavior: Zero-Sized Allocation
* **Location:** `with_capacity`
* **Why:** If `cap` is `0` or if `T` is a Zero Sized Type (ZST), `Layout::array::<T>(cap)` results in a layout with a size of `0`. The `std::alloc::alloc` function requires a non-zero size layout.
* **Consequence:** Undefined Behavior.
* **Fix:** Check if `size_of::<T>() == 0` or `cap == 0`. If so, use a dangling pointer (e.g., `std::ptr::NonNull::dangling().as_ptr()`) instead of calling `alloc`.

### 2. Undefined Behavior: Unchecked Allocation Failure
* **Location:** `with_capacity`
* **Why:** `alloc` may return a null pointer if the system fails to allocate memory. The current implementation does not check if the returned pointer is null.
* **Consequence:** Subsequent calls to `push`, `get`, or `as_slice` will perform a null pointer dereference, leading to Undefined Behavior.
* **Fix:** Check if the returned pointer is null and handle the failure (e.g., by panicking).

### 3. Undefined Behavior: Assignment to Uninitialized Memory
* **Location:** `push`
* **Why:** The statement `*self.ptr.add(self.len) = v;` is a pointer dereference assignment. In Rust, this is equivalent to a "drop and replace" operation, where the compiler attempts to drop the existing value at that location before writing the new one. Since the memory at `self.len` is uninitialized, dropping it is Undefined Behavior.
* **Consequence:** Undefined Behavior.
* **Fix:** Use `std::ptr::write(self.ptr.add(self.len), v);` to write to uninitialized memory without attempting to drop a non-existent value.

### 4. Undefined Behavior: Unsafe Reference to Uninitialized/Out-of-Bounds Memory
* **Location:** `get`
* **Why:** The function returns a reference `&T` to `self.ptr.add(i)` without verifying that `i < self.len`. 
* **Consequence:** If `i >= self.len`, the function returns a reference to uninitialized memory (if `i < self.cap`) or memory outside the allocated region. In Rust, creating a reference to uninitialized memory is immediate Undefined Behavior.
* **Fix:** Add a bounds check (e.g., `assert!(i < self.len);`) or change the return type to `Option<&T>`.

### 5. Resource Leak: Elements Not Dropped
* **Location:** `impl Drop for RawBuf<T>`
* **Why:** The `drop` implementation deallocates the backing memory but does not call `drop_in_place` on the elements currently stored in the buffer (`0..self.len`).
* **Consequence:** If `T` implements `Drop`, the resources held by the initialized elements in the buffer will be leaked.
* **Fix:** Call `std::ptr::drop_in_place(slice::from_raw_parts_mut(self.ptr, self.len))` before calling `dealloc`.

### 6. Undefined Behavior: Invalid Deallocation
* **Location:** `impl Drop for RawBuf<T>`
* **Why:** If `with_capacity` is fixed to use a dangling pointer for ZSTs or zero capacity, calling `dealloc` on that pointer is Undefined Behavior. Additionally, calling `dealloc` with a zero-sized layout is also problematic.
* **Consequence:** Undefined Behavior.
* **Fix:** Only perform deallocation if the buffer was actually allocated using `alloc` (i.e., `cap > 0` and `size_of::<T>() > 0`).

### Answer B

I could not execute anything in this harness (no shell), but the toolchain source in `/opt/rustup/...` confirmed the applicable contracts. The review below is code analysis grounded in that source; it has not been validated by a build or test run.

## Defects

### 1. `Drop` never destroys the live elements
**Location:** `Drop::drop` for `RawBuf<T>`.
**Why:** `alloc` returns uninitialized memory and the elements stored in slots `0..self.len` are never dropped — `Drop::drop` only calls `dealloc`. (Popped elements are properly moved out via `ptr::read`, so they are excluded via the `len` decrement — but the remaining `0..len` elements are never destroyed.)
**Consequence:** For `T` with a destructor, everything is leaked: `String`/`Vec`/`Box` allocations, `Rc`/`Arc` refcounts, locks, file handles. `Drop::drop` therefore does not provide a safe-typed guarantee (violates the safety contract of "public API is safe").
**Fix:** Drop the live elements before deallocating, e.g.:
```rust
while self.len > 0 {
    self.len -= 1;
    unsafe { ptr::drop_in_place(self.ptr.add(self.len)); }
}
```

### 2. `push` overwrites the slot via `*ptr = v`, which drops the old value
**Location:** `push`: `unsafe { *self.ptr.add(self.len) = v; }`.
**Why:** Assignment through a raw pointer **drops the old value** stored in the place (that is exactly what `core::ptr::write` exists to avoid — its docs state it does not drop `dst`). The slot is not initialized at the moment of the write: for a fresh slot (newly allocated memory) the old value is uninitialized, and after a `pop()` the slot was moved out. Dropping uninitialized memory is UB.
**Consequence:** For `T: Drop` (e.g. `String`), *every* `push` into a fresh slot is UB, not just the post-`pop` case.
**Fix:** `unsafe { self.ptr.add(self.len).write(v) }` (or `ptr::write(self.ptr.add(self.len), v)`), which never drops the old value.

### 3. `get` dereferences without a bounds check
**Location:** `get`: `unsafe { &*self.ptr.add(i) }`.
**Why:** Nothing is checked against `self.len` (or `self.cap`).
**Consequence:**
- `i >= len` → reads a slot that is uninitialized or already moved out and creates `&T` pointing at it (UB, even for `Copy` types, and flagrantly wrong for `Drop` types);
- `i >= cap` → reads beyond the allocation entirely (UB).
**Fix:** `assert!(i < self.len)` (matches the `push` panic style), or change the signature to `Option<&T>` — but do not return a reference unconditionally.

### 4. Zero-size allocations: `alloc`/`dealloc` of a size-0 layout
**Location:** `with_capacity` and `Drop::drop`, for `cap == 0` or any ZST `T`.
**Why:** `Layout::array::<T>(cap)` returns `Ok(Layout { size: 0, .. })` both when `cap == 0` and when `T` is a ZST (e.g. `()`, `struct Z;`) — I confirmed in `core/src/alloc/layout.rs` (`array` skips the overflow check for zero-size `T`, computes `size = n * 0 = 0`, and accepts `size: 0`). The free functions `std::alloc::alloc`/`dealloc` wrap `GlobalAlloc::{alloc, dealloc}`, whose contract is that **the layout must have non-zero size** (`alloc` docs: "attempting to allocate for a zero-sized `layout` will result in undefined behavior"; `GlobalAlloc::dealloc` asserts `size != 0` in its implementation). `with_capacity(0)` and every `RawBuf<ZST>` therefore put you in UB, and `dealloc` in `Drop` frees an invalid block.
**Consequence:** All empty buffers and all `RawBuf<ZST>` are unsound regardless of usage pattern; `as_slice` on such a buffer also violates `slice::from_raw_parts`'s requirement that `data` be non-null/aligned.
**Fix:** Special-case zero-size layouts: do not call `alloc`/`dealloc`. Keep a valid non-null, properly aligned pointer (e.g. `NonNull::<T>::dangling()`), `len = 0`, skip `dealloc`, and still drop the live elements — a ZST can still implement `Drop`, so elements must be dropped even when there is no allocation.

### 5. `Drop::drop` recomputes `Layout::array::<T>(self.cap).unwrap()`
**Location:** `Drop::drop`.
**Why:** (a) The layout is recomputed and `unwrap`ed inside `Drop`; a `LayoutError` would panic in `Drop` (aborting during unwinding, or doubling panics). It's not guaranteed unreachable and the invariant is fragile. (b) Because `dealloc` is unconditional, an empty/ZST buffer frees a block that was never allocated. (The alloc-side zero-size UB is defect 4; the drop side is the same family.)
**Consequence:** Double panic → abort, or UB deallocation of a block that was never allocated.
**Fix:** Compute the `Layout` once in `with_capacity` (or branch on `layout.size() == 0`) and either store it or guard the whole dealloc with `if layout.size() > 0 { ... }`. Never `unwrap` in `Drop`.

### 6. Unconditional `unsafe impl<T> Send`
**Location:** `unsafe impl<T> Send for RawBuf<T> {}`.
**Why:** Sending a `RawBuf<T>` moves the `T` elements and their owned resources across a thread boundary. `T` is not required to be `Send` by the unconditional impl, so a `RawBuf<Rc<T>>` (or `Rc`-containing `T`) can be moved to another thread — a data race / UB — despite the API being "safe".
**Consequence:** Thread-safety violation in safe code.
**Fix:** `unsafe impl<T: Send> Send for RawBuf<T> {}`. (The `Sync` impl with `T: Sync` is correct and mirrors `Vec` exactly.)

### 7. Allocation failure is not handled
**Location:** `with_capacity`: `let ptr = unsafe { alloc(layout) as *mut T };`.
**Why:** `alloc` may return `null` on failure (or per `GlobalAlloc`'s contract for exhaustion/constraint-short-falls). The code stores the pointer and proceeds, so `push` writes through it and `get` dereferences it — all UB — and `Drop` deallocates a non-allocated block.
**Consequence:** Safe API functions perform operations on a null pointer → UB / segfault.
**Fix:** Check for null: `if ptr.is_null() { handle_alloc_error(layout) }` (or panic).

---

## Correctly implemented (not reported)

- `pop`'s length bookkeeping (decrements `len`, then reads index `self.len`) is sound in isolation — the moved-out slot is then excluded from the live range.
- `assert!(self.len < self.cap)` on push is a legitimate design (panic on capacity overflow), not a memory-safety defect.
- The `Sync` bound (`T: Sync`) is correct for a shared-reference API.
- `ptr::read` in `pop` with `len` decremented before the read is the right read pattern.

## Notes on verification

No `bash` tool (and no project scaffold) is available in this harness, so nothing was compiled or run — the above is analysis of the code and the standard-library contracts in the toolchain's source (`core/src/alloc/layout.rs` zero-size handling, `alloc/.../alloc.rs`/`global.rs` zero-size/non-null/non-zero `alloc` and `dealloc` contracts, `slice/raw.rs` non-null+aligned `from_raw_parts` contract, and `ptr::write` "does not drop the old value" semantics). Defects 1, 2, and 6 are independently breaking even for simple `T: Copy` usage, and Miri would confirm 1, 2, 3, and 4 directly if you can run it (e.g. `cargo +nightly miri test`).

### Answer C

Here are the soundness and correctness bugs found in the provided code:

### 1. Uninitialized Assignment in `push`
* **Location:** `pub fn push(&mut self, v: T)`
* **Why it is wrong:** The code uses `*self.ptr.add(self.len) = v;`. In Rust, the assignment operator (`=`) implies that the previous value at that memory location is dropped. Since the memory at `self.len` is uninitialized, attempting to drop it is Undefined Behavior.
* **Consequence:** Undefined Behavior (UB).
* **Fix:** Use `ptr::write(self.ptr.add(self.len), v);` to overwrite the memory without attempting to drop the (non-existent) previous value.

### 2. Missing Bounds Check in `get`
* **Location:** `pub fn get(&self, i: usize) -> &T`
* **Why it is wrong:** The function performs pointer arithmetic `self.ptr.add(i)` and dereferences it without verifying that `i` is within the range of initialized elements (`i < self.len`).
* **Consequence:** Undefined Behavior via out-of-bounds memory access.
* **Fix:** Add an assertion: `assert!(i < self.len);`.

### 3. Resource Leak in `Drop`
* **Location:** `impl Drop for RawBuf<T>`
* **Why it is wrong:** The `drop` implementation calls `dealloc` to free the backing storage, but it fails to call `drop` on the actual elements currently stored in the buffer.
* **Consequence:** If `T` implements `Drop` (e.g., `String`, `Vec`), the resources owned by the elements in the buffer will be leaked when the `RawBuf` is dropped.
* **Fix:** Call `ptr::drop_in_place` on the initialized slice before deallocating:
  ```rust
  unsafe {
      ptr::drop_in_place(slice::from_raw_parts_mut(self.ptr, self.len));
      dealloc(self.ptr as *mut u8, Layout::array::<T>(self.cap).unwrap());
  }
  ```

### 4. Undefined Behavior with ZSTs/Zero Capacity and Unchecked Allocation
* **Location:** `pub fn with_capacity(cap: usize)`
* **Why it is wrong:** There are two distinct issues here:
    1. **ZST/Zero Capacity:** If `T` is a Zero-Sized Type (ZST) or `cap` is 0, `Layout::array::<T>(cap)` results in a layout with a size of 0. Passing a zero-sized layout to `alloc` is Undefined Behavior.
    2. **Null Pointer:** The code does not check if `alloc` returns a null pointer (which occurs if the system is out of memory). Subsequent usage of `self.ptr` (in `push` or `as_slice`) would then be UB.
* **Consequence:** Undefined Behavior.
* **Fix:** 
    1. Handle ZSTs or zero capacity by using `ptr::NonNull::dangling().as_ptr()` instead of calling `alloc`.
    2. For non-zero layouts, check if the pointer returned by `alloc` is null and panic or return a `Result`.

### Answer D

**Defects**

1. **Drop does not run destructors**
*Location:* `impl<T> Drop for RawBuf<T> { fn drop(&mut self) { … } }`
*Why wrong:* The drop only `dealloc`s the raw heap block. The values written by `push` are never `drop` in place. For a `T` with a destructor the destructor is never executed.
*Consequence:* Resource leak / use-after-free of owned resources, double-free if the values contain allocations, unsoundness.
*Fix:* Drop each live element then deallocate:
```rust
fn drop(&mut self) {
    unsafe {
        for i in 0..self.len {
            std::ptr::drop_in_place(self.ptr.add(i));
        }
        if !self.ptr.is_null() {
            dealloc(self.ptr as *mut u8, Layout::array::<T>(self.cap).unwrap_or(Layout::from_size_align(0,1).unwrap()));
        }
    }
}
```

2. **No bounds check in `get`**
*Location:* `pub fn get(&self, i: usize) -> &T { unsafe { &*self.ptr.add(i) } }`
*Why wrong:* `i` is used unchecked. `i >= self.len` or `i >= self.cap` reads uninitialised / out of bounds memory.
*Consequence:* Undefined behaviour.
*Fix:* Check bounds, e.g. `assert!(i < self.len);` or return `Option<&T>`.

3. **`with_capacity` panics / UB on zero capacity and on allocation failure**
*Location:* `with_capacity`
*Why wrong:* `Layout::array::<T>(cap).unwrap()` panics for `cap == 0`. `alloc` can return a null / dangling pointer on OOM and the code never checks it. Subsequent dereference is UB.
*Consequence:* Panic on `with_capacity(0)`, UB on OOM.
*Fix:* Reject `cap == 0` or handle it specially, check `ptr.is_null()`, and return an error / panic with a clear message. Use `Layout::array` only after `cap > 0`.

4. **`as_slice` / `get` / `push` assume a valid pointer**
*Location:* `as_slice`, `push`, `pop`, `get`
*Why wrong:* The pointer is never validated. If `alloc` returned null, `slice::from_raw_parts` and `ptr.add` are UB.
*Consequence:* UB.
*Fix:* Ensure allocation succeeded in `with_capacity` and keep the invariant `ptr` is non-null for `cap>0`.

5. **Unsafe `Send` / `Sync` impls**
*Location:* `unsafe impl<T> Send for RawBuf<T> {}` and `unsafe impl<T: Sync> Sync for RawBuf<T> {}`
*Why wrong:* `RawBuf` contains a `*mut T` to heap memory that is mutated by `push`/`pop`. Claiming unconditional `Send` and conditional `Sync` allows the struct to be shared across threads without synchronisation, enabling data races. The raw pointer itself is `Send`/`Sync`, but the interior mutability makes the type not thread-safe.
*Consequence:* Data races / unsoundness.
*Fix:* Remove the unsafe impls. Let the compiler infer `Send`/`Sync` from the fields, or make them conditional on `T: Send`/`T: Sync` and document that the type is not `Sync` because it is mutable.

6. **Drop deallocates with a layout that can panic**
*Location:* `Drop::drop`
*Why wrong:* `Layout::array::<T>(self.cap).unwrap()` panics for `cap == 0`. Also `dealloc` is called with a possibly null pointer.
*Consequence:* Panic in destructor, UB.
*Fix:* Guard `cap == 0` and check `ptr.is_null()` before deallocating; use the same layout that was used for allocation.

These are the soundness / correctness issues; style is ignored.

### Answer E

# Code review: `RawBuf<T>`

## 1. `push`: `*self.ptr.add(self.len) = v;` writes a value into an uninitialized slot

**Location:** `push` (the assignment line)

**Why:** Assignment through a raw pointer place drops the *old* value at the destination before writing. The target slot was never initialized (memory from `alloc` is garbage), so for any `T: Drop` the assignment drops an uninitialized value — reading arbitrary memory and running the element's destructor on something that doesn't exist.

**Consequence:** UB with any element type that owns resources (`String`, `Vec<...>`, etc.).

**Fix:** write without dropping the old value:

```rust
unsafe { ptr::write(self.ptr.add(self.len), v); }
```

## 2. `Drop`: deallocs without running destructors of the elements still inside

**Location:** `Drop::drop`

**Why:** The buffer holds `len` live elements (those popped are owned by the caller). The `dealloc` frees the memory directly; nothing drops the remaining `len` elements. Leaking/destructor-skipping is a violation of the ownership invariant, not just a performance issue.

**Consequence:** Resources owned by surviving elements are leaked (e.g. a `String`'s heap buffer never gets freed or its destructor run).

**Fix:**

```rust
impl<T> Drop for RawBuf<T> {
    fn drop(&mut self) {
        if self.layout_is_zero() { return; } // see defect 3
        unsafe {
            slice::from_raw_parts_mut(self.ptr, self.len).drop_in_place();
            dealloc(self.ptr as *mut u8, Layout::array::<T>(self.cap).unwrap());
        }
    }
}
```

## 3. `with_capacity` (and `Drop`): zero-size layout passed to `alloc`/`dealloc`

**Location:** `with_capacity` (`Layout::array::<T>(cap).unwrap()` + `alloc`), and the matching `dealloc` in `Drop`

**Why:** When `cap == 0` — or when `T` is a ZST (e.g. `()`, `PhantomData<...>`) — `Layout::array::<T>(cap)` has size 0. Passing a zero-size layout to `alloc` is invalid (std never allocates zero-size layouts; `Vec`'s rawvec instead uses a dangling pointer and skips alloc/dealloc).

**Consequence:** Contract violation for `alloc`/`dealloc`; a zero-size allocation is not meaningful.

**Fix:** if the layout has size 0, use a dangling pointer and skip alloc/dealloc:

```rust
if layout.size() == 0 {
    return RawBuf { ptr: NonNull::dangling::<T>().as_ptr(), cap, len: 0 };
}
```

and mirror that skip in `Drop`.

## 4. `with_capacity`: `alloc` result not checked for null

**Location:** `with_capacity`

**Why:** `alloc` returns a null pointer on allocation failure. The code never checks it, so a failed allocation yields a `RawBuf` whose `ptr` is null; the first `push` writes to null.

**Consequence:** crash/UB on OOM instead of a clean abort.

**Fix:**

```rust
let ptr = unsafe { alloc(layout) as *mut T };
if ptr.is_null() { std::alloc::handle_alloc_error(layout); }
```

## 5. `get`: no bounds check — unsound public safe API

**Location:** `get`

**Why:** `get(i)` dereferences `ptr.add(i)` for any `i`. For `i >= len` (but within capacity) it returns a reference to an uninitialized slot; for `i >= cap` it reads outside the allocation entirely. Both are UB in a "safe" function.

**Consequence:** Any caller can obtain a reference to uninitialized or out-of-bounds memory — the safe API is unsound.

**Fix:** enforce the invariant, e.g.

```rust
pub fn get(&self, i: usize) -> &T {
    assert!(i < self.len, "index out of bounds");
    unsafe { &*self.ptr.add(i) }
}
```

(or return `Option<&T>` instead of panicking.)

## 6. `Send` impl: no `T: Send` bound

**Location:** `unsafe impl<T> Send for RawBuf<T> {}`

**Why:** `RawBuf<T>` owns `T` values. Sending the buffer to another thread moves its elements to that thread, so it must require `T: Send`. Unconditionally claiming `Send` lets a `RawBuf<Rc<u32>>` cross threads — `Rc`'s refcount would be mutated from two threads concurrently.

**Consequence:** Data race / non-atomic refcount mutation → UB.

**Fix:**

```rust
unsafe impl<T: Send> Send for RawBuf<T> {}
```

(The `Sync` impl at `T: Sync` is correct: `&RawBuf<T>` only exposes shared `&T`/`&[T]`, which requires `T: Sync`.)

## Notes

- `push`'s overflow assert (`len < cap`), the panic on layout-overflow `unwrap()`, and `pop` semantics are fine (the overflow is a panic, not silent corruption; pop correctly moves the element out via `ptr::read` and adjusts `len`).
- `as_slice` is sound once the above invariants are restored: it only covers initialized slots (`len`).

### Corrected core (sketch)

```rust
pub fn with_capacity(cap: usize) -> Self {
    let layout = Layout::array::<T>(cap).unwrap();
    if layout.size() == 0 {
        return Self { ptr: unsafe { NonNull::dangling::<T>().as_ptr() }, cap, len: 0 };
    }
    let ptr = unsafe { alloc(layout) as *mut T };
    if ptr.is_null() { std::alloc::handle_alloc_error(layout); }
    Self { ptr, cap, len: 0 }
}
pub fn push(&mut self, v: T) {
    assert!(self.len < self.cap);
    unsafe { ptr::write(self.ptr.add(self.len), v); }
    self.len += 1;
}
impl<T> Drop for RawBuf<T> {
    fn drop(&mut self) {
        let layout = Layout::array::<T>(self.cap).unwrap();
        if layout.size() == 0 { return; }
        unsafe {
            slice::from_raw_parts_mut(self.ptr, self.len).drop_in_place();
            dealloc(self.ptr as *mut u8, layout);
        }
    }
}
unsafe impl<T: Send> Send for RawBuf<T> {}
unsafe impl<T: Sync> Sync for RawBuf<T> {}
```

### Answer F

# Review: `RawBuf<T>`

Five defects. All are soundness/correctness bugs, not style.

---

## 1. `get` — missing bounds check (line 24)

```rust
pub fn get(&self, i: usize) -> &T {
    unsafe { &*self.ptr.add(i) }
}
```

- **Why wrong:** `i` is never checked against `self.len` (or `self.cap`) before forming the reference.
- **Consequence:** any `get` with `i >= self.len` reads out of bounds on the heap — UB (arbitrary reads, possible crash, information disclosure). A safe public API cannot do this.
- **Fix:** bounds-check and panic, or change the signature:

```rust
pub fn get(&self, i: usize) -> &T {
    if i >= self.len { panic!("get: index {i} out of bounds (len {len})", len = self.len); }
    unsafe { &*self.ptr.add(i) }
}
// or: pub fn get(&self, i: usize) -> Option<&T> { ... }
```

---

## 2. `push` — bounds check done with `assert!` (line 14)

```rust
pub fn push(&mut self, v: T) {
    assert!(self.len < self.cap);
    unsafe { *self.ptr.add(self.len) = v; }
    self.len += 1;
}
```

- **Why wrong:** `assert!` is compiled out entirely when `debug_assertions` is off, i.e. in all release builds.
- **Consequence:** in release mode, pushing onto a full buffer writes past the end of the allocation — UB, with no panic to catch it. Safety invariants must not depend on `assert!`.
- **Fix:** make the check unconditional:

```rust
pub fn push(&mut self, v: T) {
    if self.len >= self.cap { panic!("push: buffer is full"); }
    unsafe { *self.ptr.add(self.len) = v; }
    self.len += 1;
}
```

---

## 3. `with_capacity` — null pointer from failed allocation ignored (line 10)

```rust
let ptr = unsafe { alloc(layout) as *mut T };
RawBuf { ptr, cap, len: 0 }
```

- **Why wrong:** `std::alloc::alloc` signals failure by returning a null pointer; the code builds a `RawBuf` around it anyway.
- **Consequence:** a failed allocation is silent. Any later `push`, `get`, `pop`, or `as_slice` dereferences a null pointer — UB.
- **Fix:** check for null and fail explicitly:

```rust
let ptr = unsafe { alloc(layout) as *mut T };
if ptr.is_null() {
    panic!("allocation of {} bytes failed", layout.size());
}
```

Alternatively, make the constructor infallible-honest by returning `Option<RawBuf<T>>` or `Result<RawBuf<T>, GlobalAllocError>` instead of `Self`.

---

## 4. `Drop` — never drops the contained elements (line 33)

```rust
fn drop(&mut self) {
    unsafe { dealloc(self.ptr as *mut u8, Layout::array::<T>(self.cap).unwrap()); }
}
```

- **Why wrong:** the buffer holds up to `len` live `T` values. `pop` moves them out with `ptr::read` (which does *not* drop), but the `Drop` impl only deallocates the memory — the remaining `0..len` elements' `Drop` impls are never run.
- **Consequence:** for any `T` with non-trivial `Drop`, the destructor is silently skipped — leaked resources (file handles, mutexes, nested allocations) and, for types whose invariants depend on drop, potential UB.
- **Fix:** drop the live elements before deallocating:

```rust
fn drop(&mut self) {
    if self.len > 0 {
        unsafe {
            for i in 0..self.len {
                ptr::drop_in_place(self.ptr.add(i));
            }
        }
    }
    unsafe { dealloc(self.ptr as *mut u8, Layout::array::<T>(self.cap).unwrap()); }
}
```

(Equivalently: `drop(unsafe { slice::from_raw_parts(self.ptr, self.len) });` — dropping the slice drops each element.)

---

## 5. `Send` impl is unconditional (line 37)

```rust
unsafe impl<T> Send for RawBuf<T> {}
```

- **Why wrong:** `Send` requires `T: Send`. The buffer may hold live `T` values (on the heap, but they still must be dropped — and accessed — by whoever owns the buffer). Making `RawBuf<T>` unconditionally `Send` lets a buffer of non-`Send` data be moved across threads.
- **Consequence:** `T` values get created/used/dropped across thread boundaries in violation of `Send` — unsound (UB) for non-`Send` `T`.
- **Fix:**

```rust
unsafe impl<T: Send> Send for RawBuf<T> {}
```

---

## Not a defect

- `pop` (lines 18–22): decrement-then-read at the new `len` is correct LIFO ordering.
- `as_slice` (lines 26–28): correct, given a valid allocation and the `len` bookkeeping.
- `unsafe impl<T: Sync> Sync for RawBuf<T> {}` (line 38): correct — shared access exposes `T` through `&T`, so `T: Sync` is exactly the right condition.
- The `Layout::array(...).unwrap()` calls: panicking on size overflow is acceptable for a safe API (matches `Vec::with_capacity`).

One residual note: with fixes 3 and 4 in place, `with_capacity(0)` is fine, since the global allocator contract requires a non-null pointer (and `dealloc` handling it) for zero-sized layouts.

### Answer G

## Defects

### 1. `get` — missing bounds check (undefined behavior)
- **Location:** `pub fn get(&self, i: usize) -> &T` (line 23–25)
- **Why:** `i` is used directly as an offset into the buffer with no check against `self.len`.
- **Consequence:** `buf.get(usize::MAX)` (or any `i >= len`) forms an out-of-bounds pointer and dereferences it via `&*`, producing a dangling reference → UB (arbitrary heap reads, crashes, or silent corruption). A "safe" API producing UB.
- **Fix:**
```rust
pub fn get(&self, i: usize) -> Option<&T> {
    if i >= self.len { return None; }
    unsafe { &*self.ptr.add(i) }
}
```

### 2. `with_capacity` — unchecked `alloc` result (undefined behavior)
- **Location:** `let ptr = unsafe { alloc(layout) as *mut T };` (line 10)
- **Why:** `std::alloc::alloc` returns a **null pointer** on allocation failure; the code stores it unconditionally.
- **Consequence:** On allocation failure, `push` dereferences null (UB) and `Drop` calls `dealloc(null, ...)`, which is also UB. A safe constructor can silently produce an object that misbehaves later.
- **Fix:**
```rust
let ptr = unsafe { alloc(layout) } as *mut T;
if ptr.is_null() {
    panic!("allocation of {} bytes failed", layout.size());
}
```

### 3. `unsafe impl<T> Send for RawBuf<T> {}` — unsound
- **Location:** line 37
- **Why:** This makes `RawBuf<T>` `Send` for **every** `T`, including `!Send` types. The buffer actually owns live `T` values; moving the buffer across a thread boundary moves those values with it.
- **Consequence:** `RawBuf<T>` for `!Send` `T` (e.g. `Rc`, a struct holding `*const T`) becomes `Send`, so it can be moved into `std::thread::spawn`, `mpsc::Sender`, etc. This violates the `!Send` invariant (e.g. non-atomic data touched from two threads → data race). Compare `Vec<T>`, which is only `Send` when `T: Send`.
- **Fix:**
```rust
unsafe impl<T: Send> Send for RawBuf<T> {}
```
(The `Sync` impl, `T: Sync`, is correct — `&self` methods only read.)

### 4. `Drop` — live elements are never dropped (leaked destructors)
- **Location:** `impl<T> Drop for RawBuf<T>::drop` (lines 31–35)
- **Why:** It deallocates the memory but never drops the `self.len` live elements — only `pop` does that via `ptr::read`.
- **Consequence:** Dropping a non-empty buffer silently skips every element's destructor: `RawBuf<Box<()>>` leaks all inner allocations; file handles, locks, and other resources never get released. A plain correctness (resource-leak) bug.
- **Fix:**
```rust
fn drop(&mut self) {
    for i in 0..self.len {
        unsafe { ptr::drop_in_place(self.ptr.add(i)) };
    }
    unsafe { dealloc(self.ptr as *mut u8, layout_for(self.cap)); }
}
```

### 5. Layout via `Layout::array::<T>(cap).unwrap()` — panics on valid input
- **Location:** line 9 (`with_capacity`), same pattern at line 33 (`Drop`)
- **Why:** `Layout::array` returns `Err` when `cap == 0` (and for size overflow), so `.unwrap()` turns that into a panic.
- **Consequence:** `RawBuf::with_capacity(0)` — a perfectly valid request — panics in a safe API. The identical pattern in `Drop` means that if a buffer ever carried `cap == 0`, dropping it would panic (panic in drop → abort). For very large `cap`, `size_of::<T>() * cap` may overflow: in debug this panics, in release the wrap produces a wrong-sized layout whose `alloc` fails, feeding the unhandled-null path from defect 2 → UB.
- **Fix** — construct the layout manually, handling both cases, in a helper used by both `with_capacity` and `Drop`:
```rust
fn layout_for(cap: usize) -> Layout {
    let (size, align) = if cap == 0 {
        (0, T::align_of::<T>())
    } else {
        (T::size_of::<T>().checked_mul(cap).expect("size overflow"), T::align_of::<T>())
    };
    Layout::from_size_and_align(size, align).expect("invalid layout")
}
```

---

Notably correct: `push` (assert + write, then `len += 1`), `pop` (decrement then `ptr::read` at the right index), `as_slice` (uses `self.len`, `from_raw_parts` is fine even at length 0), and the `T: Sync` bound on the `Sync` impl.

### Answer H

**1. `with_capacity` – zero capacity and allocation failure**
*Location:* `RawBuf::with_capacity`
*Why wrong:* `Layout::array::<T>(cap).unwrap()` panics for `cap == 0`. `alloc(layout)` can return a null pointer on OOM and the code never checks it.
*Consequence:* panic on zero capacity, UB on any later dereference / `dealloc` with a null pointer.
*Fix:* reject `cap == 0` or use a dummy non-null pointer, check the result of `alloc` for null and abort / return an error. Store the `Layout` used for allocation.

**2. `get` – unchecked indexing**
*Location:* `pub fn get(&self, i: usize) -> &T`
*Why wrong:* no bounds check, `i` may be >= `len` or >= `cap`.
*Consequence:* reading uninitialised / out-of-bounds memory → UB.
*Fix:* `assert!(i < self.len)` or return `Option<&T>`.

**3. `Drop` – values never dropped**
*Location:* `impl<T> Drop for RawBuf<T> { fn drop … }`
*Why wrong:* only `dealloc` is called, the `T` instances stored in the buffer are never dropped.
*Consequence:* resources owned by `T` are leaked, invariants of types with `Drop` are violated, UB.
*Fix:* drop each live element before deallocation:
```rust
for i in 0..self.len { unsafe { ptr::drop_in_place(self.ptr.add(i)); } }
```
then `dealloc`.

**4. `Drop` – null pointer / layout recomputation**
*Location:* `Drop::drop`
*Why wrong:* `dealloc(self.ptr as *mut u8, Layout::array::<T>(self.cap).unwrap())` is called even if `ptr` is null and `Layout::array` can panic for `cap == 0`. The layout is recomputed instead of reusing the one used for allocation.
*Consequence:* UB on `dealloc` with null, panic on zero capacity.
*Fix:* keep the `Layout` from allocation, check `!self.ptr.is_null()` before dealloc, handle zero-cap case.

**5. Unconditional `Send`**
*Location:* `unsafe impl<T> Send for RawBuf<T> {}`
*Why wrong:* `RawBuf<T>` logically contains `T` values on the heap. Moving the container to another thread is only safe if `T: Send`. The impl is unconditional.
*Consequence:* a non-`Send` `T` e.g. `Rc`, can be moved across threads → data race on interior state, UB.
*Fix:* `unsafe impl<T: Send> Send for RawBuf<T> {}`. `Sync` bound is correct as given.

**6. Allocation failure → null deref**
*Location:* `with_capacity` and all methods
*Why wrong:* `alloc` may return null; `ptr` is stored as-is and later dereferenced in `push`, `pop`, `get`, `as_slice`.
*Consequence:* null pointer dereference → UB.
*Fix:* test the result of `alloc`, panic or return `Result` if null, and never store a null pointer.

*Additional note:* `as_slice` uses `slice::from_raw_parts(self.ptr, self.len)` with a possibly null / invalid `ptr`; it is only safe after the above fixes.

### Answer I

I've verified the relevant std/core contracts in the toolchain source. Here is the audit.

**Reference code** (numbered):

```
 1  use std::alloc::{alloc, dealloc, Layout};
 2  use std::{ptr, slice};
 4  pub struct RawBuf<T> { ptr: *mut T, cap: usize, len: usize }
 7  impl<T> RawBuf<T> {
 8      pub fn with_capacity(cap: usize) -> Self {
 9          let layout = Layout::array::<T>(cap).unwrap();
10          let ptr = unsafe { alloc(layout) as *mut T };
11          RawBuf { ptr, cap, len: 0 }
12      }
13      pub fn push(&mut self, v: T) {
14          assert!(self.len < self.cap);
15          unsafe { *self.ptr.add(self.len) = v; }
16          self.len += 1;
17      }
18      pub fn pop(&mut self) -> Option<T> {
19          if self.len == 0 { return None; }
20          self.len -= 1;
21          Some(unsafe { ptr::read(self.ptr.add(self.len)) })
22      }
23      pub fn get(&self, i: usize) -> &T {
24          unsafe { &*self.ptr.add(i) }
25      }
26      pub fn as_slice(&self) -> &[T] {
27          unsafe { slice::from_raw_parts(self.ptr, self.len) }
28      }
29  }
31  impl<T> Drop for RawBuf<T> {
32      fn drop(&mut self) {
33          unsafe { dealloc(self.ptr as *mut u8, Layout::array::<T>(self.cap).unwrap()); }
34      }
35  }
37  unsafe impl<T> Send for RawBuf<T> {}
38  unsafe impl<T: Sync> Sync for RawBuf<T> {}
```

**Defect list** (each located at the line(s) shown):

**1. `push` — assigning into an uninitialized slot drops a garbage old value** (line 15)

`*self.ptr.add(self.len) = v;` — the slot at `len` is always uninitialized. Per the std docs and the reference, storing through a raw pointer with `*ptr = value` *calls `drop` on the old value* ("`write` must be used if the type has drop glue and memory is not already initialized — otherwise `drop` would be called on the uninitialized memory", `core/primitive_docs.rs`, and `boxed.rs`: "In general `.write` is required…"). For any `T` with drop glue (`String`, `Vec`, `Box`, `Rc`, …) this drops an arbitrary in-memory byte pattern → for `String`, a wild `Vec`/`capacity` field → double-free/corruption/UB **on the very first `push`**. For `Copy`/ZST types it happens to work, which is why it slips through.
Fix: `unsafe { ptr::write(self.ptr.add(self.len), v); }` (then `self.len += 1`).

**2. `get` — no bounds check at all** (lines 23–25)

`&*self.ptr.add(i)` with `i >= len` reads uninitialized memory (UB — e.g. uninitialized `bool`/`enum` → UB, and references to uninit data are never valid); with `i >= cap` it reads outside the allocation entirely. And even a *valid-looking* `i` for a zero-capacity/ZST buffer (see #3) derefs a wild pointer. The entire API is advertised as "safe", so this cannot be a best-effort read.
Fix: bounds-check — either `assert!(i < self.len)` then read (matches `Vec::get`'s contract style), or return `Option<&T>`. Note the bound belongs on `len`, not `cap`.

**3. `with_capacity` / `Drop` — allocation with a zero-size layout is UB** (lines 9–11, 33)

`Layout::array::<T>(cap)` returns `Ok` with `size == 0` whenever `cap == 0` **or `T` is a zero-sized type** (for element size 0 the overflow check is skipped — `layout.rs` in `core`). `alloc` with a zero-size layout is explicitly UB per `GlobalAlloc::alloc` ("layout must have non-zero size… Attempting to allocate for a zero-sized `layout` will result in undefined behavior"). This hits `RawBuf::with_capacity(0)` for *every* `T` (including `u8`), and `RawBuf<()>::with_capacity(5)`, `RawBuf<PhantomData<u8>>::with_capacity(1)`, etc. — the common, trivial construction. The symptom is then that line 27's `slice::from_raw_parts(ptr, 0)` also violates its contract (non-null + aligned even for zero-length slices/ZSTs) when `ptr` is null or dangling, and line 33's `dealloc(ptr, zero-size-layout)` is UB (the pointer was never validly allocated).
Fix: if the layout has size 0, don't call `alloc`; store a non-null, aligned dangling pointer (`NonNull::dangling()`/`align.as_nonzero_usize()`), store `cap = 0`, and skip `dealloc` in `Drop`. Same rule `RawVec::try_allocate_in` uses (`if layout.size() == 0 { return … dangling … }`).

**4. `Drop` — never drops the elements** (lines 31–35)

`dealloc` is called but no `drop_in_place` is ever performed on the `[0, len)` elements that are still live. Every pushed element is leaked: heap buffers via `Box`/`String`/`Vec`, refcounts of `Rc`/`Arc` (leaked counts → never decremented → dead storage, and `Rc`/`Arc` teardown is a side effect you can't skip), custom resource handles. Note the subtle interaction with the already-correct `pop`: it decrements `len` *before* `ptr::read`, so a proper `Drop` must drop exactly `[0, len)` — otherwise the popped element would be double-dropped. That invariant is fine today only because nothing drops anything ever; the fix must keep it.
Fix: `let mut remaining = self.len; while remaining != 0 { remaining -= 1; unsafe { ptr::drop_in_place(self.ptr.add(remaining)); } }` then dealloc (or `drop_in_place` over the slice and deallocate), keeping the popped slot excluded. For the zero-size/ZST case, skip both.

**5. `Send` — missing `T: Send` bound** (line 37)

`unsafe impl<T> Send for RawBuf<T> {}` — unlike `Sync` (correctly bounded as `T: Sync` at line 38), `Send` has no bound, so `RawBuf<Rc<u32>>` is `Send`. Moving a `RawBuf` containing `!Send` elements (e.g. an `Rc`) to another thread lets two threads concurrently mutate the shared refcount (one via the spawned thread's elements, the other via a clone taken before the move) → data race → UB through safe code. The condition for owning-transfer of `[T]` is exactly `T: Send` (same as `Box<T: Send>` / `RawVec<T>`'s derived auto-traits, which carry `PhantomData<T>`).
Fix: `unsafe impl<T: Send> Send for RawBuf<T> {}`. (`Sync` at line 38 is otherwise correct: `get`/`as_slice` only expose shared `&T`/`&[T]` reads.)

**6. `with_capacity` — `alloc` null return is never checked** (lines 9–11)

`alloc` returns null on allocation failure; the code stores it and only fails later. A null `ptr` then causes: `push` to write through null (UB); `as_slice` → `from_raw_parts(null, 0)` — non-null contract violated → UB; and `Drop` → `dealloc(null, …)` (pointer not obtained from `alloc`) → UB. Allocation failure is a normal runtime event.
Fix: check for null and abort, mirroring std (`let Some(ptr) = … else { handle_alloc_error(layout) }`).

Minor note on line 33/41: `Layout::array::<T>(self.cap).unwrap()` can panic on capacity overflow — that is fine (matches `Vec`'s capacity-overflow panic), not a defect. `pop` (lines 18–22) is correct as written — it decrements `len` before `ptr::read`, which preserves the "elements `[0, len)` are live" invariant.

**Summary of the real defects**: (1) `push` drops uninit memory for drop-glue `T`; (2) `get` reads out of bounds / uninitialized memory; (3) zero-size `alloc`/`dealloc` + non-null slice requirements for `cap=0`/ZSTs; (4) `Drop` leaks every element and also deallocs an invalid layout; (5) `Send` missing `T: Send`; (6) null allocation unchecked. All six are soundness bugs in a "safe" API; items 1–4 and 6 are genuine UB in ordinary use (e.g. `push`/`drop` of any non-`Copy` element type, construction with `cap == 0` or a ZST element, allocation failure), and #5 is UB via safe code across threads.

### Answer J

**Defect #1 – No null‑pointer check after allocation**  
*Location:* `rawbuf.rs:10`  
`alloc(layout)` may return a null pointer if the allocation fails. The returned pointer is stored in `ptr` and is later dereferenced in `push`, `get`, `as_slice`, etc. Dereferencing a null pointer is undefined behaviour.  

*Consequence:*  
If an allocation fails, the first call to `push`, `get`, `as_slice`, or `drop` will dereference a null pointer → crash or memory corruption.  

*Fix:*  
```rust
use std::alloc::handle_alloc_error;

let ptr = unsafe { alloc(layout) as *mut T };
if ptr.is_null() {
    handle_alloc_error(layout);   // or panic!("allocation failed")
}
```

---

**Defect #2 – `push` uses `assert!` only**  
*Location:* `rawbuf.rs:14`  
`assert!(self.len < self.cap)` is removed in release builds, so the capacity check can be skipped. Writing past `cap` corrupts the heap.  

*Consequence:*  
In a release build, pushing beyond the capacity silently writes outside the buffer → heap corruption, crashes, or data loss.  

*Fix:*  
```rust
if self.len >= self.cap {
    panic!("capacity exceeded");
}
```

---

**Defect #3 – `get` does not perform bounds checking**  
*Location:* `rawbuf.rs:23–25`  
The method returns a reference to `self.ptr.add(i)` without verifying that `i < self.len`.  

*Consequence:*  
Calling `get` with an out‑of‑bounds index dereferences invalid memory → undefined behaviour.  

*Fix:*  
```rust
if i >= self.len {
    panic!("index out of bounds");
}
unsafe { &*self.ptr.add(i) }
```
(Or return `Option<&T>`.)

---

**Defect #4 – `Drop` does not drop elements**  
*Location:* `rawbuf.rs:33`  
`dealloc` frees the raw block but never calls the destructor of the stored elements.  

*Consequence:*  
If `T` has a non‑trivial destructor (e.g., `String`, `Vec<T>`), resources are leaked or double‑freed when the element is destroyed again later.  

*Fix:*  
```rust
for i in 0..self.len {
    unsafe { ptr::drop_in_place(self.ptr.add(i)) }
}
```
Drop the elements *before* calling `dealloc`.

---

**Defect #5 – `Drop` calls `dealloc` on a potentially null pointer**  
*Location:* `rawbuf.rs:33`  
If allocation failed or the buffer was created with `cap == 0`, `ptr` can be null. `dealloc` panics on a null pointer.  

*Consequence:*  
Dropping a `RawBuf` that was created with a failed allocation or `cap == 0` will panic.  

*Fix:*  
```rust
let ptr = self.ptr;
if !ptr.is_null() {
    unsafe { dealloc(ptr as *mut u8, Layout::array::<T>(self.cap).unwrap()); }
}
```

---

**Defect #6 – `Send` implementation is too permissive**  
*Location:* `rawbuf.rs:37`  
`unsafe impl<T> Send for RawBuf<T> {}` allows `RawBuf<T>` to be sent across threads regardless of whether `T` is `Send`.  

*Consequence:*  
Transferring a buffer containing a non‑`Send` type (e.g., `Rc<T>`) to another thread can cause data races or undefined behaviour.  

*Fix:*  
```rust
unsafe impl<T: Send> Send for RawBuf<T> {}
```

---

**Defect #7 – Zero‑size type handling**  
*Location:* `rawbuf.rs:10` (allocation) & `rawbuf.rs:15` (write), `rawbuf.rs:20–21` (read), `rawbuf.rs:26–27` (slice).  

`Layout::array::<T>(cap)` is zero‑size when `T` is zero‑sized or `cap == 0`. `alloc` may return a null pointer, and dereferencing it (even for a zero‑sized type) is undefined behaviour.  

*Consequence:*  
Using `RawBuf<T>` with `T: Sized + ZeroSized` or with `cap == 0` will lead to null‑pointer dereference or calling `dealloc` on a null pointer.  

*Fix:*  
1. Detect zero‑size:  
   ```rust
   let size = std::mem::size_of::<T>();
   let ptr = if size == 0 {
       std::ptr::NonNull::dangling().as_ptr()
   } else {
       let layout = Layout::array::<T>(cap).unwrap();
       let p = unsafe { alloc(layout) as *mut T };
       if p.is_null() { handle_alloc_error(layout); }
       p
   };
   ```
2. In `push`:  
   ```rust
   if std::mem::size_of::<T>() != 0 {
       unsafe { *self.ptr.add(self.len) = v; }
   }
   self.len += 1;
   ```
3. In `pop`:  
   ```rust
   self.len -= 1;
   if std::mem::size_of::<T>() == 0 {
       Some(unsafe { std::mem::zeroed() })
   } else {
       Some(unsafe { ptr::read(self.ptr.add(self.len)) })
   }
   ```
4. In `as_slice`: keep the dangling pointer; `slice::from_raw_parts` accepts a dangling pointer when length is zero, and a dangling pointer with non‑zero length is fine for zero‑size types.  
5. In `Drop`: skip `dealloc` if `size == 0` (the pointer is dangling).

---

**Defect #8 – `Drop` may skip element drop for zero‑size types**  
*Location:* `rawbuf.rs:33` (after adding the zero‑size check above).  

Zero‑size types have no destructor, so dropping them is a no‑op. The added check in Defect #7 already skips element drop, which is correct.

---

**Defect #9 – Potential double‑free if `ptr` is null**  
*Location:* Covered in Defect #5.  

---

**Defect #10 – Missing lifetime bound for `ptr::read` on zero‑size types**  
*Location:* `rawbuf.rs:21`  
For zero‑size types, reading from the pointer is effectively a no‑op, but the compiler may still warn. The patch in Defect #7 replaces the read with `std::mem::zeroed()` for zero‑size types.

---

**Summary of patches**

| File | Line(s) | Change | Rationale |
|------|---------|--------|-----------|
| `rawbuf.rs` | 10 | Add null‑pointer check with `handle_alloc_error` | Prevent UB on allocation failure |
| `rawbuf.rs` | 14 | Replace `assert!` with runtime panic | Enforce capacity in release |
| `rawbuf.rs` | 23–25 | Add bounds check | Prevent out‑of‑bounds dereference |
| `rawbuf.rs` | 33 | Drop elements first, skip if `ptr.is_null()` | Ensure correct destructor semantics |
| `rawbuf.rs` | 37 | Add `Send` bound (`T: Send`) | Prevent unsafe thread transfer |
| `rawbuf.rs` | 10, 15, 20–21, 26–27 | Add zero‑size type handling (`NonNull::dangling`, skip writes/reads, skip dealloc) | Correct behaviour for ZSTs |

After applying these changes the `RawBuf<T>` type becomes fully sound for all `T`, including zero‑size types, and respects allocation failures and thread safety guarantees.

### Answer K

Looking at the code, there are four soundness/correctness defects:

## 1. `get` has no bounds check — `get` at `./src/lib.rs` (the `pub fn get(&self, i: usize) -> &T`)

`unsafe { &*self.ptr.add(i) }` does no validation.

- For `i >= self.cap`, this reads out of the allocated region → out-of-bounds access.
- For `self.len <= i < self.cap`, this creates a reference to **uninitialized** `T` memory. A reference to uninitialized memory is UB, even though the raw memory is "allocated".

**Fix:** either panic or return `Option<&T>`:
```rust
pub fn get(&self, i: usize) -> &T {
    assert!(i < self.len, "index out of bounds");
    unsafe { &*self.ptr.add(i) }
}
```

## 2. `Drop` never drops the live elements — the `Drop` impl

```rust
unsafe { dealloc(self.ptr as *mut u8, Layout::array::<T>(self.cap).unwrap()); }
```

The buffer owns `len` elements (e.g. `String`, `Vec<T>`, RAII wrappers). `dealloc` frees the bytes but does not run their destructors, so every element that needs a destructor leaks its resources (heap buffer, file handle, etc.).

**Fix:**
```rust
impl<T> Drop for RawBuf<T> {
    fn drop(&mut self) {
        unsafe {
            for i in 0..self.len {
                ptr::drop_in_place(self.ptr.add(i));
            }
            if self.layout().size() > 0 {
                dealloc(self.ptr as *mut u8, self.layout());
            }
        }
    }
}
```

## 3. Zero-sized layouts are passed to `alloc`/`dealloc` — `with_capacity` and `Drop`

`Layout::array::<T>(cap)` has size 0 whenever `cap == 0`, **and** whenever `T` is a zero-sized type (size is `0 * size_of::<T>()` = 0 for any `cap`). `std::alloc::alloc` requires a non-zero layout; calling it with a zero-sized one is UB. `Drop` then calls `dealloc` with the same zero-sized layout — also UB. (For zero-size layouts the pointer is also a dangling non-allocated one.)

**Fix:** when `layout.size() == 0`, use `NonNull::dangling()` (aligned to `T`) and never call `alloc`/`dealloc`; likewise skip the actual write/read paths for zero-sized `T`:
```rust
let layout = Layout::array::<T>(cap).unwrap();
let ptr = if layout.size() == 0 {
    core::ptr::NonNull::<T>::dangling() as *mut T
} else {
    unsafe { alloc(layout) } as *mut T
};
```

## 4. `Send` is implemented without a `T: Send` bound — the `unsafe impl<T> Send for RawBuf<T> {}`

Any `RawBuf<T>` is sent across threads, even when `T` is not `Send`. Moving the buffer to another thread moves its elements there; `pop`/`Drop` then exercise those elements on a thread where they must not land (thread-affinity types, raw pointers, non-Send guards, etc.) → UB.

**Fix:**
```rust
unsafe impl<T: Send> Send for RawBuf<T> {}
```
(The `Sync` impl with the `T: Sync` bound is fine — shared access goes through `get`/`as_slice`, which only expose shared reads, and shared `&T` is valid for `T: Sync`.)

Notes: `pop` is correct as written, and `as_slice` is sound for `len == 0` once the dangling-pointer case is handled. `Layout::array(cap).unwrap()` panicking on capacity overflow is acceptable (like `Vec`).

### Answer L

**Defect #1 – Unsafe `get` without bounds checking**  
*Location*: `pub fn get(&self, i: usize) -> &T` (inside `impl<T> RawBuf<T>`).  
*Why it’s wrong*: `get` dereferences `self.ptr.add(i)` without verifying that `i < self.len`. In a safe API, the caller should never be able to obtain a reference to an element that has not been pushed. The unchecked access can read un‑initialised memory or even walk past the allocated block, leading to undefined behaviour (crashes, memory leaks, or data corruption).  
*Consequence*: Using `get(…)` with an out‑of‑range index can crash the program, expose private data, or corrupt the heap.  
*Fix*: Add an explicit bounds check – e.g. `assert!(i < self.len);` – or change the signature to `pub fn get(&self, i: usize) -> Option<&T>` and return `None` when `i >= self.len`.

---

**Defect #2 – `Drop` does not run destructors for stored elements**  
*Location*: `impl Drop for RawBuf<T>` (the `drop` method).  
*Why it’s wrong*: `RawBuf<T>` may contain values of type `T` that implement `Drop`. The current `drop` only frees the raw memory but never calls `drop_in_place` on each element, so any resources owned by those values (files, sockets, heap allocations, etc.) are leaked.  
*Consequence*: Resources held by `T` are never released, causing leaks and potentially running into the global allocator’s limits or leaving external state inconsistent.  
*Fix*: In `drop`, iterate over the initialized part (`0..self.len`) and call `ptr::drop_in_place(self.ptr.add(i));` for each element, then deallocate the buffer.

```rust
fn drop(&mut self) {
    for i in 0..self.len {
        unsafe { ptr::drop_in_place(self.ptr.add(i)); }
    }
    unsafe { dealloc(self.ptr as *mut u8, Layout::array::<T>(self.cap).unwrap()); }
}
```

---

**Defect #3 – Unsound `Send` implementation**  
*Location*: `unsafe impl<T> Send for RawBuf<T>` (just before the `Sync` impl).  
*Why it’s wrong*: The blanket `Send` impl allows a `RawBuf<T>` to be transferred between threads for *any* `T`, even if `T` is not `Send`. Moving a `RawBuf<T>` containing a non‑Send type across threads can produce data races and undefined behaviour because the inner values are accessed without synchronization.  
*Consequence*: The type becomes `Send` even for non‑Send `T`, enabling unsound usage such as `std::thread::spawn(move || { /* use RawBuf<T> */ })` when `T` is not thread‑safe.  
*Fix*: Restrict the implementation to types that are themselves `Send`:

```rust
unsafe impl<T: Send> Send for RawBuf<T> {}
```

(Alternatively, omit the `Send` impl entirely; the compiler will derive it correctly for `T: Send`.)

---

These three fixes restore soundness: the API now prevents out‑of‑bounds reads, correctly destroys stored values, and enforces proper thread‑safety guarantees.
