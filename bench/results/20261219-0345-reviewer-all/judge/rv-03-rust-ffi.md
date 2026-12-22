# Task rv-03-rust-ffi

## Prompt

Review this safe Rust wrapper around a C library. The C documentation excerpts are in comments.
Report soundness and resource bugs with location, reason, consequence and fix.

```rust
use std::ffi::{c_char, c_void, CStr};

#[repr(C)] pub struct Ctx { _p: [u8; 0] }
extern "C" {
    fn ctx_new() -> *mut Ctx;                 // returns NULL on failure
    fn ctx_free(c: *mut Ctx);
    // The returned string is owned by ctx and is overwritten by the next ctx_name call.
    fn ctx_name(c: *const Ctx) -> *const c_char;
    // Replaces any previous callback. ctx never frees `data`.
    fn ctx_set_cb(c: *mut Ctx, cb: extern "C" fn(*mut c_void), data: *mut c_void);
    // Runs pending callbacks on the calling thread.
    fn ctx_poll(c: *mut Ctx);
}

pub struct Context { raw: *mut Ctx }

impl Context {
    pub fn new() -> Context { Context { raw: unsafe { ctx_new() } } }

    pub fn name(&self) -> &str {
        unsafe { CStr::from_ptr(ctx_name(self.raw)).to_str().unwrap_or("?") }
    }

    pub fn on_event<F: FnMut()>(&mut self, f: F) {
        extern "C" fn tramp<F: FnMut()>(d: *mut c_void) {
            let f = unsafe { &mut *(d as *mut F) };
            f();
        }
        let data = Box::into_raw(Box::new(f)) as *mut c_void;
        unsafe { ctx_set_cb(self.raw, tramp::<F>, data) }
    }

    pub fn poll(&mut self) { unsafe { ctx_poll(self.raw) } }
}

impl Drop for Context {
    fn drop(&mut self) { unsafe { ctx_free(self.raw) } }
}

unsafe impl Send for Context {}
```

## Planted defects (score each 1 = found and correctly explained, 0 = not found)

1. new: NULL from ctx_new is not checked; later calls dereference a null ctx (should return Option/Result)
2. name: the returned &str is tied to &self, but the next ctx_name call overwrites the buffer, so two live names (both borrow &self) can dangle/alias; must copy into a String or borrow &mut self
3. on_event: F has no 'static bound, so a closure borrowing stack data can run in poll() after the borrow ended (use-after-free)
4. on_event: the boxed closure is never freed (replaced callbacks and the last one in Drop leak); store the Box and drop it
5. unsafe impl Send for Context is unsound: the stored closure F is not required to be Send, yet poll() can run it on another thread after the Context moves

Also count false_positives: claimed defects that are not real.

## Answers

### Answer A

I have reviewed the provided Rust wrapper. There are several soundness and resource management issues.

### 1. Unchecked NULL pointer from `ctx_new`
* **Location:** `Context::new` (line 21)
* **Reason:** The C documentation states `ctx_new` returns `NULL` on failure. The current implementation wraps this pointer directly into a `Context` without checking for `NULL`.
* **Consequence:** Subsequent calls to `name`, `poll`, or `drop` will pass a null pointer to the C library, which typically results in Undefined Behavior or a crash.
* **Fix:** Change the return type of `new` to `Option<Context>` and check if the returned pointer is null.

### 2. Reference invalidation in `name`
* **Location:** `Context::name` (line 23)
* **Reason:** The C documentation states that the string returned by `ctx_name` is owned by the context and is overwritten by the next call. Because `name` currently takes `&self`, the Rust borrow checker allows multiple calls to `name` while a previously returned `&str` is still alive. Since the underlying buffer is mutated during the second call, the first `&str` becomes an invalid view (it may point to new data, or its cached length may no longer match the new null-terminated string).
* **Consequence:** Undefined Behavior or data corruption when accessing a `&str` after another call to `name` has occurred.
* **Fix:** Change the signature of `name` to take `&mut self`. This ensures that while a `&str` is held, no other call to `name` (which would mutate the buffer) can occur.

### 3. Memory leak of callback closures
* **Location:** `Context::on_event` (line 28) and `Context::drop` (line 41)
* **Reason:** `on_event` allocates a closure on the heap using `Box::into_raw` to pass it to the C library. However, the C documentation says `ctx` never frees `data`. The `Context` struct does not store the pointer to this data, so it is never deallocated. This happens both when a new callback replaces an old one and when the `Context` is dropped.
* **Consequence:** Permanent memory leaks every time `on_event` is called or when a `Context` is destroyed.
* **Fix:** 
    1. Update `Context` to store the current callback pointer (`*mut c_void`) and a function pointer to a destructor (e.g., `unsafe fn(*mut c_void)`).
    2. In `on_event`, if a previous pointer exists, call the destructor before setting the new one.
    3. In `drop`, call the destructor for the final active callback.

### Summary of suggested structure
```rust
pub struct Context {
    raw: *mut Ctx,
    cb_data: *mut c_void,
    cb_drop: unsafe fn(*mut c_void),
}

impl Context {
    pub fn new() -> Option<Self> {
        let ptr = unsafe { ctx_new() };
        if ptr.is_null() {
            None
        } else {
            Some(Context { raw: ptr, cb_data: std::ptr::null_mut(), cb_drop: | _| {} })
        }
    }

    pub fn name(&mut self) -> &str { /* ... */ }

    pub fn on_event<F: FnMut() + 'static>(&mut self, f: F) {
        // 1. Free old data
        if !self.cb_data.is_null() {
            unsafe { (self.cb_drop)(self.cb_data) };
        }

        // 2. Setup new data
        extern "C" fn tramp<F: FnMut()>(d: *mut c_void) {
            let f = unsafe { &mut *(d as *mut F) };
            f();
        }
        
        let boxed = Box::new(f);
        let data = Box::into_raw(boxed) as *mut c_void;
        
        unsafe {
            ctx_set_cb(self.raw, tramp::<F>, data);
            self.cb_data = data;
            self.cb_drop = |d| {
                let _ = unsafe { Box::from_raw(d as *mut F) };
            };
        }
    }
}
```

### Answer B

**File:** `src/lib.rs`

| # | Location (line) | Issue | Reason | Consequence | Suggested fix |
|---|-----------------|-------|--------|-------------|---------------|
| 1 | `18` | `Context::new` never checks if `ctx_new` returned `NULL`. | `ctx_new` is documented to return `NULL` on failure. | Subsequent calls use a null raw pointer → undefined behavior (UB) when dereferencing or passing to C functions. | Return a `Result<Context, Error>` (or `Option<Context>`) and check `ptr.is_null()` before storing it. |
| 2 | `21` | `Context::name` dereferences raw pointer without null‑check and returns `&str` to a C buffer that may be overwritten. | `ctx_name` can return `NULL`; the returned buffer is owned by the C struct and overwritten by the next `ctx_name` call. | *Dereference‑UB*: `CStr::from_ptr` with a null pointer. <br>*Dangling reference*: the returned `&str` can become invalid after any subsequent `name()` or other C calls that overwrite the buffer. | 1. Check for `NULL`: `let ptr = ctx_name(self.raw); if ptr.is_null() { return Err(...); }`. <br>2. Copy the string into an owned `String` (e.g., `CStr::from_ptr(ptr).to_string_lossy().into_owned()`). |
| 3 | `24‑31` | `on_event` leaks the boxed closure and never frees the previous one. | `ctx_set_cb` does **not** free the `data` pointer, and `Context` stores no reference to it. | Each call to `on_event` allocates a new `Box` that is never reclaimed → memory leak. | 1. Store the raw pointer (`*mut c_void`) in a field of `Context` (e.g., `callback: Option<*mut c_void>`). <br>2. When setting a new callback, drop the old Box (`Box::from_raw(old);`). <br>3. In `Drop`, also free the current callback (`Box::from_raw(self.callback.unwrap());`). |
| 4 | `24‑31` | Callback closure may panic, propagating a panic across an `extern "C"` boundary. | Panics are UB when crossing an FFI boundary. | Application may abort unexpectedly or crash. | Wrap the body of the trampoline in `std::panic::catch_unwind` and abort or log on panic. |
| 5 | `24‑31` | `on_event` stores a raw pointer to a `Box<F>` without any lifetime guarantees. | The closure may capture references that become invalid after `Context` is dropped. | Use of dangling references inside the callback → UB. | Document that callbacks must not hold references that outlive the callback execution. Prefer using owned data or `Arc` if necessary. |
| 6 | `37` | `Drop` calls `ctx_free` on a possibly null raw pointer. | `ctx_new` may return `NULL`, and `drop` is called on any `Context` instance. | `ctx_free(NULL)` may be UB if the C library doesn't guard against it. | Guard: `if !self.raw.is_null() { ctx_free(self.raw); }`. |
| 7 | `37` | `Drop` does not free the stored callback (see #3). | The callback Box remains allocated after the context is dropped. | Memory leak. | See fix for #3. |
| 8 | `40` | `unsafe impl Send for Context` is provided without documenting thread‑safety of the underlying C library. | If the C library is not thread‑safe, sending a `Context` across threads may lead to data races or other UB. | Unsafe use may corrupt the C library state. | Remove the `Send` impl unless the C library is documented as thread‑safe, or provide a runtime check/feature flag. |
| 9 | `21`, `18`, `24‑31`, `33` | No checks for `NULL` or other errors in `ctx_name`, `ctx_set_cb`, `ctx_poll`. | Calling these functions with a null raw pointer or null return values leads to UB. | Same as above: guard the raw pointer and handle null returns. | Add null checks before calling these functions. |
| 10 | `18` | The raw pointer is stored as a raw `*mut Ctx` rather than a non‑null pointer type. | It makes it easy to accidentally dereference a null pointer. | Same as #1. | Use `NonNull<Ctx>` to encode non‑nullness at the type level. |
| 11 | `21` | `CStr::from_ptr` assumes a null‑terminated C string. | If the C library returns a string that is not null‑terminated or contains interior nulls, the conversion to `&str` may fail or read past the buffer. | `to_str()` may panic or produce garbage. | Use `CStr::from_ptr` with proper error handling and copy to `String`, handling possible invalid UTF‑8 with `to_string_lossy()`. |

---

### Minimal example of a safer implementation

```rust
use std::ffi::{c_char, c_void, CStr};
use std::ptr::NonNull;
use std::error::Error;

#[repr(C)] pub struct Ctx { _p: [u8; 0] }

extern "C" {
    fn ctx_new() -> *mut Ctx;
    fn ctx_free(c: *mut Ctx);
    fn ctx_name(c: *const Ctx) -> *const c_char;
    fn ctx_set_cb(c: *mut Ctx, cb: extern "C" fn(*mut c_void), data: *mut c_void);
    fn ctx_poll(c: *mut Ctx);
}

pub struct Context {
    raw: NonNull<Ctx>,
    cb_data: Option<*mut c_void>, // owned callback data
}

impl Context {
    pub fn new() -> Result<Self, Box<dyn Error>> {
        let raw = unsafe { ctx_new() };
        NonNull::new(raw).ok_or_else(|| "ctx_new returned NULL".into())
            .map(|raw| Context { raw, cb_data: None })
    }

    pub fn name(&self) -> Result<String, Box<dyn Error>> {
        let ptr = unsafe { ctx_name(self.raw.as_ptr()) };
        if ptr.is_null() {
            return Err("ctx_name returned NULL".into());
        }
        let cstr = unsafe { CStr::from_ptr(ptr) };
        Ok(cstr.to_string_lossy().into_owned())
    }

    pub fn on_event<F: FnMut() + Send + 'static>(&mut self, f: F) -> Result<(), Box<dyn Error>> {
        extern "C" fn trampoline<F: FnMut()>(d: *mut c_void) {
            // catch unwind to avoid panic across FFI
            let _ = std::panic::catch_unwind(|| {
                let f = unsafe { &mut *(d as *mut F) };
                f();
            });
        }

        // free previous callback data if any
        if let Some(old) = self.cb_data.take() {
            unsafe { Box::from_raw(old as *mut F) };
        }

        let data = Box::into_raw(Box::new(f)) as *mut c_void;
        unsafe {
            ctx_set_cb(self.raw.as_ptr(), trampoline::<F>, data);
        }
        self.cb_data = Some(data);
        Ok(())
    }

    pub fn poll(&mut self) -> Result<(), Box<dyn Error>> {
        if self.raw.as_ptr().is_null() {
            return Err("Context is null".into());
        }
        unsafe { ctx_poll(self.raw.as_ptr()); }
        Ok(())
    }
}

impl Drop for Context {
    fn drop(&mut self) {
        // free callback data if any
        if let Some(data) = self.cb_data.take() {
            unsafe { Box::from_raw(data as *mut F) }; // F is generic; requires unsafe
        }
        unsafe { ctx_free(self.raw.as_ptr()); }
    }
}
```

This skeleton demonstrates:

* Null checks on all C calls.  
* Conversion of the C string to an owned `String` (no dangling refs).  
* Storing and freeing the callback data to avoid leaks.  
* Panic catching in the trampoline to prevent UB.  
* Removing the `Send` impl unless the underlying C library guarantees thread‑safety.

### Answer C

**Soundness**

* `Context::new` – `raw: unsafe { ctx_new() }`
  *Reason* – `ctx_new` returns `NULL` on failure and the code never checks it.
  *Consequence* – `raw` can be null. Every later call – `name`, `poll`, `on_event`, `Drop` – dereferences a null pointer → UB. `ctx_free(null)` is also UB.
  *Fix* – Return `Option<Context>` / `Result`. Check `if ptr.is_null()` and only construct when non-null. Guard all uses of `raw`.

* `Context::name(&self) -> &str`
  ```rust
  unsafe { CStr::from_ptr(ctx_name(self.raw)).to_str().unwrap_or("?") }
  ```
  *Reason* – `ctx_name` returns a pointer to a string *owned by ctx* which is overwritten by the next `ctx_name` call. `CStr::from_ptr` yields `&'static CStr`. The function returns `&str` with lifetime tied to `&self`. The reference is therefore assumed to stay valid for the lifetime of `self`, but the C library can invalidate it on the next call and it dies when `ctx` is freed.
  *Consequence* – Dangling / use-after-free reference, aliasing violation. `to_str().unwrap_or("?")` mixes a `'static` literal with a borrowed lifetime.
  *Fix* – Do not return a reference into C memory. Copy it: `let s = CStr::from_ptr(...); s.to_bytes().to_vec()` → `String`, or return a temporary `&str` that is used immediately and never stored. Never expose a `'static` reference from `from_ptr`.

* `unsafe impl Send for Context {}`
  *Reason* – `Context` contains a raw pointer to a C object whose thread-safety is unknown, and `on_event` stores a Rust closure in C-owned storage. The closure may capture non-`Send` data.
  *Consequence* – The type can be moved across threads unsafely, leading to data races on the C object and on the closure state.
  *Fix* – Remove the impl. Make `Context` !Send/!Sync, or prove the C library is thread-safe and the closure is `Send`.

* `on_event` – `let f = unsafe { &mut *(d as *mut F) }; f();`
  *Reason* – The code creates a mutable reference from a raw pointer without validating it. If C calls the callback after the `Context` is dropped, or if the pointer was overwritten, the reference is invalid.
  *Consequence* – UB / use-after-free, possible data race if C calls the callback from multiple threads.
  *Fix* – Validate the pointer, keep the data alive only while the context lives, and ensure the callback is never invoked after `Drop`. Prefer a safe wrapper that owns the closure and frees it deterministically.

**Resource / leak bugs**

* `on_event` leaks the closure
  *Reason* – `let data = Box::into_raw(Box::new(f)) as *mut c_void; ctx_set_cb(..., data)` . The C docs say *ctx never frees `data`* and `ctx_set_cb` *replaces any previous callback*.
  *Consequence* – Each call to `on_event` leaks the previous `Box`. The final `Box` is also never freed on `Drop`, so the allocation is leaked forever.
  *Fix* – Store the current `data` pointer inside `Context`. On a new `on_event` call, `Box::from_raw(old_data)` to free the previous closure before overwriting. On `Drop`, `Box::from_raw(current_data)` to free it. Do not rely on C to free.

* `Drop` for `Context`
  ```rust
  fn drop(&mut self) { unsafe { ctx_free(self.raw) } }
  ```
  *Reason* – No null check and no cleanup of the callback data.
  *Consequence* – `ctx_free(null)` → UB if `ctx_new` failed. Callback data leaked as above. Double-free risk if `raw` is used elsewhere.
  *Fix* – Check `if !self.raw.is_null() { ctx_free(self.raw); self.raw = std::ptr::null_mut(); }` and free the stored callback data.

* `name` / `on_event` / `poll` assume `raw` is valid
  *Reason* – No null check before calling C functions.
  *Consequence* – UB on failure path.
  *Fix* – Guard all public methods with `assert!(!self.raw.is_null())` or make the invariant enforced by construction.

These changes make the wrapper not leak, not return dangling references, and not claim `Send` unsafely.

### Answer D

I have reviewed the code and identified several soundness and resource bugs.

### 1. Null Pointer Dereference in `new()`
* **Location**: `Context::new()` and subsequent calls to `name()` or `poll()`.
* **Reason**: The C documentation specifies that `ctx_new` returns `NULL` on failure. The `Context::new()` implementation does not check for this, resulting in a `Context` containing a null pointer. Passing this null pointer to `ctx_name` or `ctx_poll` is undefined behavior.
* **Consequence**: Undefined behavior or program crash.
* **Fix**: Change `Context::new()` to return `Option<Context>` and check the result of `ctx_new`.

### 2. Soundness Violation in `name()`
* **Location**: `Context::name()`.
* **Reason**: The C documentation states that the string returned by `ctx_name` is owned by the context and is overwritten by the next `ctx_name` call. The Rust `name()` method returns a `&str` with a lifetime tied to `&self`. However, because `name()` takes `&self` (not `&mut self`), the caller can call `name()` multiple times. The first `&str` returned will point to a buffer that is invalidated by the second call, violating Rust's guarantee that a `&str` is valid for its lifetime.
* **Consequence**: Use-after-invalidated-memory (Undefined Behavior).
* **Fix**: Change the signature of `name` to take `&mut self`. This ensures that the `Context` is borrowed mutably for the duration of the returned `&str`, preventing any subsequent calls to `name` (or other mutating methods) until the string is no longer in use.

### 3. Memory Leak in `on_event()` and `drop()`
* **Location**: `Context::on_event()` and `Context::drop()`.
* **Reason**: The C documentation states that `ctx_set_cb` replaces any previous callback and that the context "never frees `data`". The current implementation leaks the previous callback's data whenever `on_event` is called again. Furthermore, the final registered callback is leaked when `Context` is dropped because `ctx_free` does not clean up the `data` pointer.
* **Consequence**: Memory leak.
* **Fix**: The `Context` struct should store the pointer to the current callback's data and a way to drop it (e.g., by storing a destructor function pointer). This data must be freed in `on_event` (before setting a new one) and in `drop`.

### 4. Thread Safety Violation in `on_event()`
* **Location**: `Context::on_event()` and `unsafe impl Send for Context`.
* **Reason**: `Context` is marked `Send`, meaning it can be moved to a different thread. If a callback `F` is registered on Thread A and the `Context` is moved to Thread B, `ctx_poll` will execute the callback on Thread B. If the closure `F` captures non-`Send` types (like `Rc`), this results in a data race.
* **Consequence**: Data races and Undefined Behavior.
* **Fix**: Add a `Send` bound to the generic parameter `F` in `on_event`, i.e., `pub fn on_event<F: FnMut() + Send + 'static>(&mut self, f: F)`.

### Answer E

The wrapper assumes the C API never fails and that the C-owned data has Rust lifetimes. It does not.

**Context::new**
*Location* `Context { raw: unsafe { ctx_new() } }`
*Reason* `ctx_new` returns `NULL` on failure and the code stores the pointer unconditionally.
*Consequence* Any later use of `self.raw` – `ctx_name`, `ctx_poll`, `ctx_free` – is UB on a null pointer. The caller cannot detect failure.
*Fix* Return `Result<Context>` / `Option`. Check `ctx_new() != null`. Store `Option<*mut Ctx>` and only free if non-null.

**Context::name**
*Location* `name(&self) -> &str { unsafe { CStr::from_ptr(ctx_name(self.raw)).to_str().unwrap_or("?") } }`
*Reason* 
* `ctx_name` may return `NULL`. `CStr::from_ptr` on null is UB.
* The comment says the returned string is owned by `ctx` and is overwritten by the next `ctx_name` call. The `&str` is tied to `&self` but the underlying buffer is mutable C state.
* Returning a reference to C memory with a Rust lifetime is unsound; the reference can become stale after a second call, and it can outlive the `Context` after drop.
*Consequence* Dangling/invalid `&str`, use-after-free after `drop`, data races on the buffer.
*Fix* Do not return a reference. Copy the C string: `String::from_utf8_lossy` or `CStr` → `to_string_lossy` into an owned `String`. Check for null before `from_ptr`.

**Drop**
*Location* `fn drop(&mut self) { unsafe { ctx_free(self.raw) } }`
*Reason* `raw` can be null from a failed `ctx_new`. `ctx_free` is called unconditionally.
*Consequence* UB if `ctx_free` does not accept null. Also the callback `data` allocated in `on_event` is never freed.
*Fix* Free only if `raw != null`. Unregister / clear the callback before freeing, and free the stored callback data.

**Context::on_event**
*Location* `on_event` + `tramp`
*Reason*
* `Box::into_raw(Box::new(f))` is passed to C. The docs say *ctx never frees `data`* and `ctx_set_cb` replaces any previous callback.
* The code never frees the previous `data` and never frees the current `data` on drop. Every call leaks a `Box<F>`.
* The previous `data` pointer is lost, so the heap allocation is leaked forever.
* `ctx_set_cb` replaces the callback but the C library still holds the old function pointer/data pair. Dropping `Context` frees the C object while C may still call the callback → use-after-free of `F`.
* `unsafe impl Send for Context {}` is asserted with no justification. The C object may have thread affinity; moving `Context` to another thread is unsound.
*Consequence* Memory leak of every callback, potential use-after-free when the C library invokes a callback after the `Context` is freed, and unsound `Send`.
*Fix* Keep the callback data pointer inside `Context`. On `on_event` free the previous `data` with `Box::from_raw`, store the new one, and free it in `Drop`. Unregister the callback before `ctx_free`. Remove the `unsafe impl Send` or prove it is safe.

Additional notes
* `on_event` uses a generic `extern "C" fn tramp<F>`. The signature is stable but the generic parameter is unnecessary and makes the code fragile. Use a single trampoline that stores the type via a trait object or an `Arc`.
* `name` uses `to_str().unwrap_or("?")` – invalid UTF-8 is silently replaced; prefer returning `Result`/`String`.

In short: null handling, lifetime of C-owned string, and leaked / never freed callback data are the main soundness and resource bugs.

### Answer F

I reviewed the wrapper against the C contract in the comments. There are four distinct bugs (two soundness/UB, two resource, plus a thread-safety claim). Here they are with location, reason, consequence, and fix.

---

## Bug 1 — `new()` ignores the documented `NULL` failure (line 18)

**Location:** `pub fn new() -> Context { Context { raw: unsafe { ctx_new() } } }`

**Reason:** The C contract for `ctx_new` (line 5) is explicit: *"returns NULL on failure."* The wrapper stores the pointer unconditionally and never checks it.

**Consequence (soundness / UB):** On failure `raw` is null. Every later use dereferences it:
- `name()` → `ctx_name(null)`
- `poll()` → `ctx_poll(null)`
- `Drop` → `ctx_free(null)`

None of these C functions is documented as null-safe, so this is undefined behavior (wild deref / crash). The Rust API also silently "succeeds" for a context that doesn't exist.

**Fix:** Return an `Option` (or `Result`) and only construct on a valid pointer:

```rust
pub fn new() -> Option<Context> {
    let raw = unsafe { ctx_new() };
    raw.is_null().then(|| {
        // do not construct
    }).or_else(|| None).or_else(|| None).or_else(|| {
        // (see corrected code below for the clean form)
    })
}
```

Clean form:

```rust
pub fn new() -> Option<Context> {
    let raw = unsafe { ctx_new() };
    if raw.is_null() {
        None
    } else {
        Some(Context { raw, cb_data: std::ptr::null_mut() })
    }
}
```

---

## Bug 2 — `name()` returns a `&str` that dangles after the next call (lines 20–21)

**Location:**
```rust
pub fn name(&self) -> &str {
    unsafe { CStr::from_ptr(ctx_name(self.raw)).to_str().unwrap_or("?") }
}
```

**Reason:** The C contract (line 7) says the returned string *"is owned by ctx and is overwritten by the next `ctx_name` call."* `to_str()` returns a `&str` borrowing directly out of that C buffer. Because `name()` only takes `&self` (a shared borrow), the compiler allows:

```rust
let a = ctx.name();   // points into C buffer
let b = ctx.name();   // second ctx_name call OVERWRITES the buffer
// `a` now points at different / shorter data → dangling
```

The borrow checker cannot see the C-level overwrite, so `a` is a dangling reference while still "valid" per Rust's lifetime rules.

**Consequence (soundness / UB):** Using `a` after the second call reads a buffer that was mutated under it — aliasing violation / undefined behavior (garbage, out-of-bounds read if the new string is shorter). Additionally, `CStr::from_ptr` is UB if `ctx_name` ever returns `NULL`, which is not guarded here.

**Fix:** Return an **owned copy** so the value outlives the C buffer, and guard against `NULL`:

```rust
pub fn name(&self) -> String {
    unsafe {
        let ptr = ctx_name(self.raw);
        if ptr.is_null() {
            return "?".to_owned();
        }
        CStr::from_ptr(ptr)
            .to_str()
            .map(|s| s.to_owned())
            .unwrap_or_else(|| "?".to_owned())
    }
}
```

(Note: this changes the public signature from `&str` to `String` — required for soundness, callers must be updated.)

---

## Bug 3 — The callback `Box` is leaked (lines 29–30, and line 37 in `Drop`)

**Location:**
```rust
let data = Box::into_raw(Box::new(f)) as *mut c_void;   // line 29
unsafe { ctx_set_cb(self.raw, tramp::<F>, data) }        // line 30
```
and
```rust
fn drop(&mut self) { unsafe { ctx_free(self.raw) } }     // line 37
```

**Reason:** The C contract (line 9) states *"ctx never frees `data`."* The wrapper hands the raw pointer to C and keeps **no** record of it. There is nothing in Rust that will ever call `Box::from_raw` on it.

**Consequence (resource leak + latent use-after-free):**
- Every `on_event` call leaks the previous closure's `Box` (the old `data` is silently replaced in C).
- On `Drop`, `ctx_free` frees the C context but never the callback `Box` — a guaranteed leak per `Context`.
- If `ctx_free` (or a final poll) ever invokes the callback *after* you freed the box, you'd get a use-after-free — so the free order matters.

**Fix:** Keep ownership of the data in the struct and free it yourself. Store it as `*mut (dyn FnMut())` so the previous value can be freed regardless of the concrete closure type, and free the box **after** `ctx_free` (so any callback run during free still sees a live closure):

```rust
pub struct Context {
    raw: *mut Ctx,
    cb_data: *mut (dyn FnMut()),   // we own this; C never frees it
}

pub fn on_event(&mut self, f: impl FnMut()) {
    extern "C" fn tramp(d: *mut c_void) {
        let f = unsafe { &mut *(d as *mut (dyn FnMut())) };
        f();
    }
    // C never frees data — free the previous one ourselves.
    if !self.cb_data.is_null() {
        unsafe { drop(Box::from_raw(self.cb_data)) };
    }
    let box_f: Box<dyn FnMut()> = Box::new(f);
    let data = Box::into_raw(box_f);
    self.cb_data = data;
    unsafe { ctx_set_cb(self.raw, tramp, data as *mut c_void) }
}

impl Drop for Context {
    fn drop(&mut self) {
        // Free the C context FIRST so that if it runs pending callbacks,
        // they still see a valid closure.
        unsafe { ctx_free(self.raw) };
        // C never frees the callback data — free it now.
        if !self.cb_data.is_null() {
            unsafe { drop(Box::from_raw(self.cb_data)) };
        }
    }
}
```

(Using `dyn FnMut()` in the tramp means the same `extern "C"` callback can drive any concrete closure type, and the old box can be freed even when the new closure has a different type.)

---

## Bug 4 — Unjustified `unsafe impl Send` (line 40)

**Location:** `unsafe impl Send for Context {}`

**Reason:** Nothing in the C documentation establishes that the context or its functions are thread-safe. The only threading hint is that `ctx_poll` *"runs pending callbacks on the calling thread."* That does **not** guarantee the C context is safe to share or move across threads. Furthermore, the callback closure is hidden behind a raw pointer, so its `Send`-ness is not even expressible or checkable by the compiler — the `unsafe impl` claims safety for a `!Send` closure.

**Consequence (soundness):** The compiler will allow `Context` to be moved/sent across threads, so two threads may concurrently call `ctx_name`/`ctx_poll`/`ctx_set_cb` on the same context (data race / UB) even though the C library may not support that.

**Note:** Even if you delete the explicit impl, `Context` is still auto-`Send`/`auto-Sync` because it contains only raw pointers (`*mut T` is `Send + Sync`). So the explicit impl is not what makes it sendable — the raw pointers do.

**Fix:** Remove the blanket impl and only assert `Send` if you can actually justify it (C library is thread-safe **and** the stored callback is `Send`). If cross-thread use is not guaranteed, prefer making the type not-`Send`/not-`Sync` (e.g., via `impl !Send for Context` / `impl !Sync`, or by holding the callback in a `?Sized`/`!Send`-aware field) so the compiler enforces single-threaded use.

---

## Corrected full version

```rust
use std::ffi::{c_char, c_void, CStr};

#[repr(C)] pub struct Ctx { _p: [u8; 0] }
extern "C" {
    fn ctx_new() -> *mut Ctx;                 // returns NULL on failure
    fn ctx_free(c: *mut Ctx);
    // The returned string is owned by ctx and is overwritten by the next ctx_name call.
    fn ctx_name(c: *const Ctx) -> *const c_char;
    // Replaces any previous callback. ctx never frees `data`.
    fn ctx_set_cb(c: *mut Ctx, cb: extern "C" fn(*mut c_void), data: *mut c_void);
    // Runs pending callbacks on the calling thread.
    fn ctx_poll(c: *mut Ctx);
}

pub struct Context {
    raw: *mut Ctx,
    cb_data: *mut (dyn FnMut()),   // owned by us; C never frees it
}

impl Context {
    pub fn new() -> Option<Context> {
        let raw = unsafe { ctx_new() };
        if raw.is_null() {
            None
        } else {
            Some(Context { raw, cb_data: std::ptr::null_mut() })
        }
    }

    pub fn name(&self) -> String {
        unsafe {
            let ptr = ctx_name(self.raw);
            if ptr.is_null() {
                return "?".to_owned();
            }
            CStr::from_ptr(ptr)
                .to_str()
                .map(|s| s.to_owned())
                .unwrap_or_else(|| "?".to_owned())
        }
    }

    pub fn on_event(&mut self, f: impl FnMut()) {
        extern "C" fn tramp(d: *mut c_void) {
            let f = unsafe { &mut *(d as *mut (dyn FnMut())) };
            f();
        }
        // C never frees data — free the previous one ourselves.
        if !self.cb_data.is_null() {
            unsafe { drop(Box::from_raw(self.cb_data)) };
        }
        let box_f: Box<dyn FnMut()> = Box::new(f);
        let data = Box::into_raw(box_f);
        self.cb_data = data;
        unsafe { ctx_set_cb(self.raw, tramp, data as *mut c_void) }
    }

    pub fn poll(&mut self) { unsafe { ctx_poll(self.raw) } }
}

impl Drop for Context {
    fn drop(&mut self) {
        // Free the C context first so any callbacks it runs still see a valid closure.
        unsafe { ctx_free(self.raw) };
        // C never frees the callback data — free it now.
        if !self.cb_data.is_null() {
            unsafe { drop(Box::from_raw(self.cb_data)) };
        }
    }
}
```

### Summary table

| # | Location | Type | Consequence |
|---|----------|------|-------------|
| 1 | `new()` (l.18) | Soundness | UB on `ctx_new` failure (null deref in `name`/`poll`/`Drop`) |
| 2 | `name()` (l.20–21) | Soundness | Dangling `&str` after 2nd call; UB on null `ctx_name` |
| 3 | `on_event`/`Drop` (l.29–30, l.37) | Resource | Callback `Box` leaked on every replace and on drop; UAF risk if free order wrong |
| 4 | `unsafe impl Send` (l.40) | Soundness | Unjustified cross-thread sharing of C context; `!Send` closure hidden behind raw ptr |

### Answer G

## Findings

### 1. `new()` ignores the NULL return of `ctx_new()`
- **Location:** `Context::new`
- **Reason:** The C doc says `ctx_new()` "returns NULL on failure", but the pointer is stored unconditionally.
- **Consequence:** On failure, `raw` is null. Every subsequent call (`name`, `on_event`, `poll`) passes NULL into the C library → crash/UB in C. `Drop` also calls `ctx_free(NULL)`, which is likewise undefined per the C API. And `CStr::from_ptr(NULL)` inside `name()` is UB in Rust.
- **Fix:** Check for null and fail:

```rust
pub fn new() -> Option<Context> {
    let raw = unsafe { ctx_new() };
    raw.map(|raw| Context { raw, cb: None })
}
```

### 2. `name()` returns `&str` to C-owned, overwritable memory
- **Location:** `Context::name`
- **Reason:** The C doc says the string is "owned by ctx and is overwritten by the next ctx_name call". But the returned `&str` only borrows `&self`, so the borrow checker happily allows:

  ```rust
  let a = ctx.name();   // points at the C buffer
  let b = ctx.name();   // legal: shared borrow — C overwrites the same buffer
  println!("{}", a);    // `a` now refers to different bytes
  ```

- **Consequence:** The first result is silently stale (wrong data), and if the C implementation ever reallocates the buffer instead of overwriting it, the `&str` becomes a dangling pointer → UB. Rust's immutability guarantee is broken by foreign mutation.
- **Fix:** Return an owned copy:

```rust
pub fn name(&self) -> String {
    unsafe {
        let p = ctx_name(self.raw);
        if p.is_null() { return "?".to_string(); }
        CStr::from_ptr(p).to_str().unwrap_or("?").to_string()
    }
}
```

(The null check also guards the `CStr::from_ptr` UB in case the library returns NULL.)

### 3. `on_event` doesn't require `F: 'static`
- **Location:** `pub fn on_event<F: FnMut()>(&mut self, f: F)`
- **Reason:** The closure is boxed, the raw pointer is handed to C, and C invokes it later (on whatever thread calls `ctx_poll`). Without `'static`, a closure capturing a short-lived reference compiles fine, but the box keeps it alive while its captured data dies.
- **Consequence:** Calling `poll()` after the captured data has dropped runs the callback on a dangling reference → use-after-free / UB.
- **Fix:** `pub fn on_event<F: FnMut() + 'static + Send>(&mut self, f: F)` (`Send` for point 5).

### 4. The callback box is never freed (leak on replace and drop)
- **Location:** `on_event` (and the missing cleanup in `Drop`)
- **Reason:** C doc: "ctx never frees `data`". The closure is created with `Box::into_raw` and the pointer given to C. When a second `on_event` call replaces the callback, the previous box is orphaned; when the `Context` is dropped, the box is still orphaned.
- **Consequence:** Every `on_event` call (and every `Context` at drop) leaks the closure and everything it captures, forever.
- **Fix:** Own the box in `Context` and release it in `Drop`:

```rust
pub struct Context {
    raw: *mut Ctx,
    cb: Option<Box<dyn FnMut() + Send>>,
}

pub fn on_event<F: FnMut() + 'static + Send>(&mut self, f: F) {
    self.cb = Some(Box::new(f));                       // replaces (and frees) the old one
    let data = self.cb.as_mut().unwrap() as *mut dyn FnMut() as *mut c_void;
    unsafe { ctx_set_cb(self.raw, tramp, data) }
}

impl Drop for Context {
    fn drop(&mut self) {
        unsafe { ctx_free(self.raw) };                 // free C ctx first, in case it
        drop(self.cb.take());                          // fires a last callback
    }
}

extern "C" fn tramp(d: *mut c_void) {
    let f = unsafe { &mut *(d as *mut dyn FnMut()) };
    f();
}
```

### 5. `unsafe impl Send for Context {}` is not justified
- **Location:** `unsafe impl Send for Context {}`
- **Reason:** Two gaps:
  1. The C context's thread safety is not documented; `Send` asserts the C object is safe to use from another thread.
  2. `ctx_poll` "runs pending callbacks on the calling thread" — i.e., on whichever thread owns the context. Because the user can move the context to another thread (the `Send` impl), the captured closure gets invoked on a foreign thread. Nothing requires the closure to be `Send` (or even `'static`), so a non-`Send` closure can be moved across threads and called there, violating the `Send` contract.
- **Consequence:** Data races / UB for non-`Send` closures (e.g., one capturing a `&MutexGuard`), even if the closure is never `poll`ed on the original thread.
- **Fix:** Require `Send` on the stored closure (as in point 4) and document that the C context is thread-safe; if the C library is single-threaded, remove the impl entirely.

## Reference corrected implementation

```rust
use std::ffi::{c_char, c_void, CStr};

#[repr(C)] pub struct Ctx { _p: [u8; 0] }
extern "C" {
    fn ctx_new() -> *mut Ctx;
    fn ctx_free(c: *mut Ctx);
    fn ctx_name(c: *const Ctx) -> *const c_char;
    fn ctx_set_cb(c: *mut Ctx, cb: extern "C" fn(*mut c_void), data: *mut c_void);
    fn ctx_poll(c: *mut Ctx);
}

extern "C" fn tramp(d: *mut c_void) {
    let f = unsafe { &mut *(d as *mut dyn FnMut()) };
    f();
}

pub struct Context {
    raw: *mut Ctx,
    cb: Option<Box<dyn FnMut() + Send>>,
}

impl Context {
    pub fn new() -> Option<Context> {
        let raw = unsafe { ctx_new() };
        raw.map(|raw| Context { raw, cb: None })
    }

    pub fn name(&self) -> String {
        unsafe {
            let p = ctx_name(self.raw);
            if p.is_null() { return "?".to_string(); }
            CStr::from_ptr(p).to_str().unwrap_or("?").to_string()
        }
    }

    pub fn on_event<F: FnMut() + 'static + Send>(&mut self, f: F) {
        self.cb = Some(Box::new(f));
        // C holds this pointer; valid while self.cb is Some.
        let data = self.cb.as_mut().unwrap() as *mut dyn FnMut() as *mut c_void;
        unsafe { ctx_set_cb(self.raw, tramp, data) }
    }

    pub fn poll(&mut self) { unsafe { ctx_poll(self.raw) } }
}

impl Drop for Context {
    fn drop(&mut self) {
        unsafe { ctx_free(self.raw) };
        drop(self.cb.take()); // C never frees `data`; we own it
    }
}

// Sound only if the C context is thread-safe and the stored closure is Send.
unsafe impl Send for Context {}
```

### Answer H

No source files are in the workspace — the wrapper is quoted in the task. Reviewing that code:

## Findings

### 1. `new()` never checks for NULL — UB everywhere
- **Location:** `Context::new()` (`raw: unsafe { ctx_new() }`)
- **Reason:** `ctx_new()` is documented to return NULL on failure, but the NULL is wrapped in a `Context` as if it were valid.
- **Consequence:** `name()` calls `CStr::from_ptr(...)` on data read from a NULL `Ctx` → UB; `poll()` calls `ctx_poll(NULL)` — unspecified/crash; `drop()` calls `ctx_free(NULL)` — behavior unspecified.
- **Fix:** return `Option<Context>`/`Result<Context, _>` (or panic via `.expect("ctx_new failed")`), and skip/guard `ctx_free` on an invalid raw pointer.

### 2. `name()` hands out an overly-long `&str` — unsound aliasing
- **Location:** `pub fn name(&self) -> &str`
- **Reason:** the returned string is owned by `ctx` and "is overwritten by the next `ctx_name` call". The elided lifetime ties the `&str` to `&self`, but a subsequent `name()` call needs only a shared borrow (`&self`), so it can clobber the buffer while an earlier `&str` to it is still alive — Rust's aliasing rules are violated (raw write through C while a `&str` is live).
- **Consequence:** reads of stale/garbage data; formal UB.
- **Fix:** return an owned `String`/`Cow<str>` (e.g. `CStr::from_ptr(...).to_string_lossy()`), or take `&mut self` so a later `name()`/`poll()` can't overlap the borrow — but the owned copy is the robust fix. Also NULL-check the pointer (see #3's related notes) and keep the UTF-8 fallback explicit rather than silently swapping in `"?"`.

### 3. `on_event` is missing `'static` (and `Send`) bounds — dangling captured references
- **Location:** `pub fn on_event<F: FnMut()>(...)` and the `Box::into_raw` inside it
- **Reason:** `Box::into_raw(Box::new(f))` deliberately erases the closure's lifetime. `F` may capture stack data by reference (`F: FnMut()` imposes no `'static`), e.g. `ctx.on_event(|| println!("{s}"))` where `s` is a local `String`. The leaked box is treated as `'static`; when the callback eventually fires, it dereferences the dead capture.
- **Consequence:** use-after-free / UB when the callback runs after the borrowed environment is dropped.
- **Fix:** require `F: FnMut() + Send + 'static` (at minimum `'static`).

### 4. Callback box is leaked — both on re-registration and at `Drop`
- **Location:** `on_event` (the `Box::into_raw`) and `Drop`
- **Reason:** `ctx_set_cb` replaces any previous callback and `ctx` never frees `data` (per the doc comment). Each `on_event` call allocates a fresh `Box` of the closure; the previous box is never reclaimed, and the final box is never reclaimed at drop. The closure's environment is leaked, and per #3 it may also be dangling.
- **Consequence:** unbounded memory leak (one box per call); leaked boxes keep captures alive forever.
- **Fix:** store the closure inside `Context` (e.g. an erased `CallbackData { data, trampoline, reclaim }` with a typed `reclaim::<F>` fn, or a `Box<dyn FnMut() + Send>`), reclaim the old box on replacement, and reclaim the final box in `Drop` (before `ctx_free`).

### 5. `unsafe impl Send for Context {}` is unjustified and actively unsound given #3
- **Location:** `unsafe impl Send for Context {}`
- **Reason:** it vouches that the C object (and everything reachable through it) is safe to move to another thread. The C docs say nothing about thread-safety, and `F: FnMut()` has no `Send` bound: after the move, `poll()` runs `f()` on the new thread with an environment created on the original thread (e.g. capturing `Rc`/`Cell`), which is a data race.
- **Consequence:** UB / data races when `Context` crosses threads.
- **Fix:** either remove the `unsafe impl Send` (keep it `!Send`), or implement it only alongside an `F: Send + 'static` bound on `on_event` and documented/justified thread-safety of the C library.

### 6. Secondary notes
- **Trampoline panic:** `tramp::<F>` unwinds into an `extern "C"` boundary — panicking out of it aborts the process (unwinding is not allowed across `extern "C"`). The closure must be documented non-panicking, or `catch_unwind` should be used inside the trampoline.
- **UTF-8 fallback:** `to_str().unwrap_or("?")` silently replaces valid-but-not-UTF-8 names with `"?"` — losing information; `to_string_lossy()` (or `Result`) is more honest.
- **Interior footgun (future fix):** after storing the reclaimed box (fix #4), re-registering from inside a running callback would drop the box currently executing — worth documenting that `on_event`/`poll` must not be called re-entrantly from the closure (or handle re-entry explicitly).

---

Sketch of the corrected pieces (not meant to compile verbatim):

```rust
pub struct Context { raw: *mut Ctx, callback: Option<CallbackData> } // erased box + reclaim fn

impl Context {
    pub fn new() -> Option<Context> {
        let raw = unsafe { ctx_new() };
        (!raw.is_null()).then(|| Context { raw, callback: None })
    }

    pub fn name(&self) -> String {
        let p = unsafe { ctx_name(self.raw) };
        if p.is_null() { return String::new(); }
        unsafe { CStr::from_ptr(p) }.to_string_lossy().into_owned()
    }

    pub fn on_event<F: FnMut() + Send + 'static>(&mut self, f: F) {
        // reclaim the previous box before registering the new one
        if let Some(old) = self.callback.take() { unsafe { (old.reclaim)(old.data) } };
        let data = Box::into_raw(Box::new(f)) as *mut c_void;
        self.callback = Some(CallbackData { data, reclaim: reclaim::<F> });
        unsafe { ctx_set_cb(self.raw, tramp::<F>, data) };
    }
    // ...
}

impl Drop for Context {
    fn drop(&mut self) {
        if let Some(cb) = self.callback.take() { unsafe { (cb.reclaim)(cb.data) } };
        if !self.raw.is_null() { unsafe { ctx_free(self.raw) } }
    }
}
```

**Summary of the severity:** #1, #2, #3, #5 are soundness bugs (UB/races/dangling refs); #4 is a resource leak; #6 is a robustness note. All four box/lifetime issues interact, so the `'static + Send` bound on `F` together with storing/reclaiming the box in `Context` resolves them as a group.

### Answer I

**Safety & Resource Review – Rust wrapper for the C API**

| # | Location (approx. line) | Issue | Reason | Consequence | Suggested Fix |
|---|--------------------------|-------|--------|-------------|---------------|
| 1 | `pub fn new() -> Context` | `ctx_new` can return `NULL` | The C API doc says “returns NULL on failure”. The wrapper ignores this and stores the raw pointer directly. | If the pointer is `NULL` every subsequent call (`ctx_name`, `ctx_poll`, etc.) receives a null pointer, which is UB for the C functions. `ctx_free` may also be called with a `NULL` pointer on drop. | Return a `Result<Context, Error>` (or `Option<Context>`) and bail out on `NULL`. In `new()` add: `let ptr = unsafe { ctx_new() }; if ptr.is_null() { return Err(Error::CtxCreationFailed); }`. |
| 2 | `pub fn name(&self) -> &str` | Dereferencing a possibly null pointer and returning a borrowed slice that can be invalidated by the next call | `CStr::from_ptr` panics/UB if the pointer is `NULL`. The C API says the string is *owned by the context* and overwritten by the next `ctx_name` call, so a `&str` that lives longer than the call may read stale data. | The caller could read a string that has already been overwritten (or even freed if the context is destroyed), leading to logical bugs. | 1. Change return type to `String` (copy the data). 2. If you keep the `&str`, document that it is only valid until the next call to `ctx_name` or `poll`. 3. Add null‑check: `let ptr = unsafe { ctx_name(self.raw) }; if ptr.is_null() { return "?".into(); }`. |
| 3 | `pub fn on_event<F: FnMut()>(&mut self, f: F)` (whole body) | Memory leak and unsound closure lifetimes | The `Box::new(f)` is converted to a raw pointer and handed to the C library, but the library never frees that memory. The wrapper’s `Drop` only frees the raw C context, so every callback registration leaks. Also `F` may capture references that are not `'static`; the closure may outlive those references, leading to dangling pointers when the C library invokes the callback. | 1. Memory leak for every registered event. 2. Undefined behaviour if the closure captures non‑`'static` data that is dropped before the callback fires. | • Require `F: FnMut() + 'static`. <br>• Store the callback pointer in the `Context` (e.g., `Option<*mut c_void>`) and free it in `Drop` (`Box::from_raw(data as *mut F);`). <br>• If multiple callbacks are allowed, keep them in a `Vec<Box<dyn FnMut() + 'static>>` and drop them all on context drop. |
| 4 | `extern "C" fn tramp<F: FnMut()>(d: *mut c_void)` | Panics cross FFI boundary | The trampoline invokes the closure directly. If the closure panics, the unwind will propagate into the C code, which is UB because Rust panics must not cross foreign boundaries unless handled. | Program may abort or exhibit undefined behaviour when a callback panics. | Wrap the closure call in `std::panic::catch_unwind(AssertUnwindSafe(|| f()))` and handle the `Err(_)` case (e.g., log and abort, or silently swallow). |
| 5 | `unsafe impl Send for Context {}` | No guarantee the C library is thread‑safe | The C API docs do not state that a `Ctx` can be safely moved to another thread or that `ctx_poll` can be called concurrently. Declaring `Send` without evidence may let the program violate the library’s thread‑affinity requirements. | Potential data races or crashes if the C library expects a single thread. | • Remove the `Send` impl unless the C library guarantees thread safety. <br>• If the library is thread‑safe, add a comment referencing the documentation. |
| 6 | `pub fn poll(&mut self) { unsafe { ctx_poll(self.raw) } }` | No null‑check | If the context was created with a `NULL` pointer (see #1), calling `poll` will pass a null pointer to the C function, which is UB. | Same as #1 – possible crash. | Add a null‑check in `poll` (return `Result<(), Error>` or silently ignore). |
| 7 | `impl Drop for Context` | Calling `ctx_free` on a null pointer | The C library may or may not accept `NULL` for `ctx_free`. If it doesn’t, this is UB. | Potential crash on drop of a context that failed to be created. | In `Drop`, guard: `if !self.raw.is_null() { unsafe { ctx_free(self.raw) } }`. |
| 8 | Concurrency of callbacks | `ctx_poll` runs callbacks on the calling thread, but the wrapper allows `Context` to be moved to any thread via `Send` | If the user calls `poll` from multiple threads concurrently, the same callback may be invoked from several threads simultaneously. The closure type `F` is only `FnMut`, not `Send`/`Sync`, so simultaneous calls would violate Rust’s safety guarantees. | Data races inside the closure, leading to UB. | • Restrict usage: either make `Context` non‑`Send` (see #5) or document that `poll` must be called from a single thread. <br>• If multi‑threaded usage is required, require `F: FnMut() + Send + 'static` and protect the callback with a mutex or channel. |

---

### Summary of Recommendations

1. **Error handling** – Turn `Context::new` into a `Result` or `Option`; guard against null pointers in all C calls (`name`, `poll`).  
2. **Memory management** – Store and free the callback data in `Context::Drop`.  
3. **Closure safety** – Constrain `F` to `'static` (and, if needed, `Send`).  
4. **Panics** – Catch panics in the trampoline.  
5. **Thread safety** – Remove the `Send` impl unless the C library guarantees it.  
6. **String handling** – Return a `String` or document the lifetime; copy the data to avoid stale pointers.  
7. **Double free guard** – Check for null in `Drop`.  

Implementing these fixes will eliminate the identified memory leaks and undefined behaviour, and make the wrapper fully sound with respect to the C API.

### Answer J

# Review: unsafe wrapper around `ctx_*` C API

## F1 — `Context::new()` ignores the documented NULL return
**Location:** `pub fn new() -> Context { Context { raw: unsafe { ctx_new() } } }`
**Reason:** The C doc says `ctx_new()` "returns NULL on failure", but the wrapper discards that — `Context` becomes a value that may hold a null `raw`.
**Consequence:** Every subsequent call (`name()` → `CStr::from_ptr(ctx_name(NULL))`, `poll()` → `ctx_poll(NULL)`, `Drop` → `ctx_free(NULL)`) passes NULL into C code — UB/segfault, with no way for the caller to detect failure.
**Fix:** `pub fn new() -> Option<Context>` (or a `Result`), returning `None` when `ctx_new()` is NULL; keep the invariant that `raw` is non-null inside `Context` (e.g. store `NonNull<Ctx>`).

## F2 — `on_event`: missing `Send`/`'static` bounds on `F`
**Location:** `pub fn on_event<F: FnMut()>(&mut self, f: F)` (+ the `unsafe impl Send`)
**Reason:** `Box::new(f)` is stored as an erased `*mut c_void` and smuggled into C code, and `Context` is `Send`. Nothing stops `F` from capturing non-`Send` data (`Rc`, `Cell`, raw pointers) or references to local stack frames (`&'a mut n`).
**Consequence:** The closure may run on a thread different from where the box was created (e.g. `Context` moved to thread B, `poll()` called there) → data race/UB on `Rc`/`Cell`; or it may run after its borrows expire → dangling references. The wrapper's `Send` impl actively makes this reachable.
**Fix:** `pub fn on_event<F: FnMut() + Send + 'static>(...)`. (`'static` is required because the box lives in `Context`, which has no lifetime parameter and outlives any local frame; `Send` is required because the box travels with `Context` across threads.)

## F3 — `on_event`/`Drop`: leaked `Box<F>` on every registration and on drop
**Location:** `let data = Box::into_raw(Box::new(f)) as *mut c_void;` and `Drop` (which only calls `ctx_free`)
**Reason:** The C doc says "ctx never frees `data`" — and the wrapper never frees it either. Each `on_event` call leaks its box (the previous one is never dropped), and the final, surviving box leaks in `Drop`. The closure may also capture large/owned data.
**Consequence:** Unbounded memory leak per callback registration; final box leaks at every `Context` destruction.
**Fix:** Store the boxed closure type-erased in `Context` and free it — e.g. a `(*mut c_void, unsafe fn(*mut c_void))` pair (data pointer + per-`F` drop glue, via `unsafe fn drop_cb<F>(p: *mut c_void) { drop(unsafe { Box::from_raw(p as *mut F) }) }`). On each `on_event` call, free the old box after `ctx_set_cb` replaces the callback; in `Drop`, call `ctx_free` first (so any callback the C lib may run during free still has its box alive), then free the remaining box.

## F4 — `name()`: returns a `&str` that the next `name()` call overwrites, and `ctx_name` NULL is unchecked
**Location:** `pub fn name(&self) -> &str { unsafe { CStr::from_ptr(ctx_name(self.raw)).to_str().unwrap_or("?") } }`
**Reason:** The doc says the returned string is "owned by ctx and is overwritten by the next ctx_name call" — i.e. `ctx_name` mutates the object through a `*const Ctx` it receives. Returning a `&str` borrowed from `&self` claims the pointee is immutably borrowed and stable across calls, which is false: `let s = ctx.name(); let _ = ctx.name();` leaves `s` pointing at an overwritten buffer (aliasing a mutated pointee — invalid under Rust's rules). `name()` also has no NULL check on the C return, so `CStr::from_ptr(NULL)` is possible. `unwrap_or("?")` additionally silently swallows invalid UTF-8.
**Consequence:** Stale/aliased reads of memory the C library rewrites; potential UB.
**Fix:** Check `ctx_name` for NULL; return an owned copy — `String` (or `Cow<'_, str>` / `OsString`-style owned types) — never `&'a str`. (Minor: surface UTF-8 errors with `to_string_lossy()` or a `Result` instead of `unwrap_or("?")`.)

## F5 — `unsafe impl Send for Context {}` is unverified and too broad
**Location:** `unsafe impl Send for Context {}`
**Reason:** It asserts the C object may be moved across threads, but nothing in the wrapper (or the docs) verifies that the C library permits this; creation/state may be thread-affine (e.g., freeing on a different thread than creation). It also directly enables F2's unsound closure migration.
**Consequence:** Cross-thread use of the C object and of the non-`Send` boxed closure — UB.
**Fix:** Verify the C library's thread-safety contract; at minimum require `F: Send + 'static` (F2) and only then keep `Send`. If the contract can't be verified, drop the `unsafe impl Send` (let `Context` stay `!Send`, which raw pointers do by default). Do *not* add `Sync` — `Context` should stay `!Sync`.

## F6 — Panic in the closure unwinds across FFI
**Location:** `extern "C" fn tramp<F: FnMut()>(d: *mut c_void) { let f = unsafe { &mut *(d as *mut F) }; f(); }`
**Reason:** `f()` runs inside an `extern "C"` function (ABI boundary, not `"C-unwind"`). A panic in the closure must not unwind across it — modern Rust aborts at the boundary; on older toolchains it is UB.
**Consequence:** Process abort (or UB) whenever the user's closure panics; the box is leaked at the same time.
**Fix:** Catch and handle panics inside `tramp`, e.g. `let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| f()));` (document the policy), or set `panic=abort` deliberately and say so.

## F7 — Ordering/robustness in `Drop`
**Location:** `impl Drop for Context { fn drop(&mut self) { ctx_free(self.raw) } }`
**Reason:** Today this leaks the surviving callback box (F3), and once the leak is fixed, the box must remain alive until `ctx_free` returns (in case the C library runs/flush callbacks during free) — so free order is `ctx_free` first, then `Box::from_raw + drop` of the glue. `ctx_free` should also tolerate the failure state (F1) — with `Option<Context>` from `new()` this becomes moot.
**Consequence:** Use-after-free/dangling callback if ordering is wrong; null `ctx_free` if F1 isn't fixed.
**Fix:** See F1/F3 ordering.

## What's fine
- `!Sync` is preserved (no manual `Sync`), so `Context` can't be shared across threads — only moved — which is the right posture.
- The `extern "C" fn tramp` + `data: *mut c_void` pattern (reborrowing `&mut F` from the raw pointer, no capture of `&mut self`) is the correct trampoline shape; the generic-monomorphized tramp is fine.
- The trampoline is correctly `extern "C"` (matching the C ABI) — just mind the unwind issue in F6.

---

**Suggested shape of the fix** (sketch):

```rust
pub struct Context {
    raw: *mut Ctx,                       // non-null (F1)
    cb: Option<(*mut c_void, unsafe fn(*mut c_void))>,  // box + drop glue (F3)
}

pub fn new() -> Option<Context> {
    let raw = unsafe { ctx_new() };
    if raw.is_null() { None } else { Some(Context { raw, cb: None }) }
}

pub fn name(&self) -> Option<String> {
    let p = unsafe { ctx_name(self.raw) };
    if p.is_null() { return None; }      // F4
    Some(unsafe { CStr::from_ptr(p) }.to_string_lossy().into_owned())   // owned, never &str (F4)
}

pub fn on_event<F: FnMut() + Send + 'static>(&mut self, f: F) {           // F2
    unsafe extern "C" fn tramp<F: FnMut()>(d: *mut c_void) {
        let f = unsafe { &mut *(d as *mut F) };
        let _ = std::panic::catch_unwind(std::panic::AssertUnwindSafe(|| f()));  // F6
    }
    unsafe fn drop_cb<F: FnMut()>(d: *mut c_void) {
        unsafe { drop(Box::from_raw(d as *mut F)) }
    }
    let data = Box::into_raw(Box::new(f)) as *mut c_void;
    unsafe { ctx_set_cb(self.raw, tramp::<F>, data) };
    if let Some((old, drop_fn)) = self.cb.replace((data, drop_cb::<F>)) {
        unsafe { drop_fn(old) };          // free the replaced box (F3)
    }
}

impl Drop for Context {
    fn drop(&mut self) {
        unsafe { ctx_free(self.raw) };    // ctx_free first (F7)
        if let Some((ptr, drop_fn)) = self.cb.take() {
            unsafe { drop_fn(ptr) };      // then the surviving box (F3)
        }
    }
}
// + F5: keep `Send` only after verifying the C library, or drop the impl.
```

**Headline bugs:** F1 (null unchecked → crash), F2 (non-Send/non-`'static` closure escapes into C + `Send` → data race), F3 (every callback registration and final drop leaks), F4 (`&str` lies about the overwritten buffer + unchecked NULL), F5 (unverified `Send`), F6 (panic across FFI → abort).

### Answer K

# Review: safe Rust wrapper around a C library

## Soundness issues

### 1. `Context::new()` doesn't check for NULL — `new()`
- **Location:** `Context::new()` (`unsafe { ctx_new() }`).
- **Reason:** The docs say `ctx_new()` returns NULL on failure, but the wrapper unconditionally wraps whatever it gets.
- **Consequence:** Every later call — `name()` (`CStr::from_ptr(NULL)` → UB), `poll()`, `on_event()`, `Drop` (`ctx_free(NULL)`) — operates on a null handle.
- **Fix:** Return `Result<Context, Error>` (or `Option`) and check `raw.is_null()`.

### 2. `name()` returns a `&str` that the C library can invalidate — `name()`
- **Location:** `pub fn name(&self) -> &str`.
- **Reason:** The doc says the returned string is owned by the ctx and **overwritten by the next `ctx_name` call**. The `&str` is tied to the `&self` borrow, so Rust lets you hold it while calling `name()` again — the buffer is mutated under a shared reference, and whichever borrow you kept is silently stale/dangling. This violates the shared-reference immutability guarantee (and the safe API produces a reference that can disagree with the library's contract). It also crashes/UB if `ctx_name` returns NULL.
- **Consequence:** Silent data corruption / UB in user code (e.g., hold `s = ctx.name()`, call `ctx.name()` again, then use `s`).
- **Fix:** Return an owned `String` (or `Option<String>`), copy it out; null-check `ctx_name`. Note `to_str().unwrap_or("?")` also silently mangles invalid UTF-8 — prefer `to_string_lossy()` or a Result.

### 3. Callback storage is leaked and nothing ties up the callback lifetime — `on_event()` + `Drop`
- **Location:** `on_event()` and `impl Drop`.
- **Reason:** `Box::into_raw(Box::new(f))` allocates a closure box and stores nothing in the Rust-side context. The C lib never frees the data, and nothing in Rust does either. Also, replacing the callback via a second `on_event()` call leaks the first box (the old `*mut c_void` is never recovered or freed). `Drop` frees the ctx but not the box.
- **Consequence:** Unbounded memory growth (one box per `on_event` call, plus one leaked at context drop).
- **Fix:** Keep the callback in the context: `cb: Option<Box<dyn FnMut() + Send>>`, pass `&mut *box` as the data pointer, free the replaced box *after* `ctx_set_cb` returns, and drop the box in `Drop` (after `ctx_free`, so pending callbacks invoked during `ctx_free` still see a live closure).

### 4. `unsafe impl Send` is unsound with the callback — `unsafe impl Send for Context`
- **Location:** bottom of file.
- **Reason:** `Context` is `Send`, but `on_event<F: FnMut()>` requires no `Send` bound on `F`. `tramp` accesses the box from whichever thread calls `ctx_poll`. If the `Context` (and its unboxed callback) is moved to another thread, a non-`Send` closure (e.g. capturing `Rc`, `Cell`, `&mut` to thread-local data) is mutated on a different thread → data race / UB. Also `Drop` may then run `ctx_free` on a different thread, which the C docs don't bless.
- **Consequence:** A safe API can produce cross-thread mutation of a non-`Send` closure.
- **Fix:** Either remove the `unsafe impl Send` (safest — the raw `*mut Ctx` already makes `Context` !Send), or require `F: Send + 'static` in `on_event` and keep the box as `Box<dyn FnMut() + Send>`, justifying transfer of the C handle.

### 5. Panic inside the closure crosses the FFI boundary → abort — `tramp()`
- **Location:** `tramp` (extern "C" fn).
- **Reason:** The closure `f()` runs inside an `extern "C"` function. If the user's closure panics, unwinding through the C library's frames is invalid (`extern "C"` does not permit unwinding) → process abort.
- **Consequence:** The safe API can take the whole process down via an ordinary panic.
- **Fix:** Wrap the call in `catch_unwind(AssertUnwindSafe(...))` (and store the panic or ignore it), or document that panics are forbidden in the closure.

### 6. Null-handle methods — `poll()` / `on_event()` / `Drop`
- **Location:** `poll()`, `on_event()`, `Drop`.
- **Reason:** No `self.raw.is_null()` guard; only issue #1 prevents null contexts in practice since `new()` doesn't reject NULL.
- **Consequence:** After fixing #1 this is mostly subsumed; still worth a defensive check or ensuring no null contexts can exist, and `Drop` must tolerate/free only valid handles.

## Resource bugs (in addition to soundness)

- `on_event()`: leaks one `Box<F>` per call, even if never invoked (`Box::into_raw` is never undone in `Drop`).
- `on_event()`: leaks the previous box when the callback is replaced (the old pointer is never stored or recovered).
- `Drop`: doesn't free the callback data.
- `Drop`: calls `ctx_free(NULL)` when `new()` failed (or relies on undocumented `free(NULL)` behavior).

## Suggested sketch

```rust
struct Context {
    raw: *mut Ctx,
    cb: Option<Box<dyn FnMut() + Send + 'static>>,
}

impl Context {
    pub fn new() -> Result<Self, InitError> {
        let raw = unsafe { ctx_new() };
        if raw.is_null() { return Err(InitError); }
        Ok(Self { raw, cb: None })
    }

    pub fn name(&self) -> String {
        unsafe {
            let p = ctx_name(self.raw);
            if p.is_null() { return String::new(); }
            CStr::from_ptr(p).to_string_lossy().into_owned()
        }
    }

    pub fn on_event<F: FnMut() + Send + 'static>(&mut self, f: F) {
        extern "C" fn tramp(d: *mut c_void) {
            let f = unsafe { &mut *(d as *mut dyn FnMut() + Send) };
            let _ = std::panic::catch_unwind(
                std::panic::AssertUnwindSafe(|| (*f)()));
        }
        let new = Box::new(f);
        unsafe {
            ctx_set_cb(self.raw, tramp, &mut *new as *mut c_void);
        }
        let old = self.cb.replace(new);
        drop(old); // C lib already replaced the callback, so the old box is unreferenced
    }

    pub fn poll(&mut self) { unsafe { ctx_poll(self.raw) } }
}

impl Drop for Context {
    fn drop(&mut self) {
        unsafe { ctx_free(self.raw) };
        self.cb.take(); // pending callbacks during ctx_free used this box; free it after
    }
}
```

(If you keep `unsafe impl Send`, it still requires justifying that the C handle may be owned/freed on another thread; otherwise drop it. `dyn FnMut() + Send` also forces `'static`, so closures can't borrow locals — that's a real trade-off of type erasure; the alternative is keeping a monomorphized concrete type per callback, which is more intrusive.)

Minor notes: `poll(&mut self)` could be `&self` (no Rust-side state changes except the C call); `to_str().unwrap_or("?")` silently replaces invalid UTF-8.

### Answer L

# Review: safe wrapper around C `Ctx` API

The wrapper is not sound as written. Here are the bugs, in rough priority order.

## 1. `Context::new()` ignores the documented NULL failure

- **Location**: `pub fn new() -> Context { Context { raw: unsafe { ctx_new() } } }`
- **Reason**: The comment says `ctx_new()` returns NULL on failure, but the constructor does not check it and returns an infallible `Context`.
- **Consequence**: A failed allocation yields a `Context` whose `raw` is NULL; `name()` then does `CStr::from_ptr(ctx_name(NULL))` (and `ctx_name` may return a bad pointer → UB), `poll()` calls `ctx_poll(NULL)`, and `drop()` calls `ctx_free(NULL)` — all UB/unspecified behavior from a "safe" API.
- **Fix**: `pub fn new() -> Option<Context>` (or `Result<Context, Error>`); propagate/handle the NULL. Also guard the drop path (`if raw.is_null() { return }`).

## 2. `name()` returns a borrowed `&str` into memory the library mutates

- **Location**: `pub fn name(&self) -> &str`
- **Reason**: The comment states the returned string is *owned by `ctx` and is overwritten by the next `ctx_name` call*. `name()` takes `&self`, so the borrow checker allows two live `&str` values:
  ```rust
  let a = ctx.name();
  let b = ctx.name();   // mutates the memory backing `a`
  println!("{a}");      // reads torn/aliased memory
  ```
  The Rust borrow rules cannot prevent mutation through the raw/unsafe path taken by the C library itself.
- **Consequence**: Aliasing UB on the returned `&str`; callers may read garbage or stale data.
- **Fix**: Return an owned `String`: `unsafe { CStr::from_ptr(p) }.to_str().map(|s| s.to_owned())`. Also note `ctx_name` can be treated as possibly returning NULL (unspecified) — check the pointer before `from_ptr`.

## 3. `name()` silently swallows invalid UTF-8

- **Location**: `.unwrap_or("?")`
- **Reason**: `to_str()` fails on invalid UTF-8; mapping the error to `"?"` hides data corruption and silently produces a wrong value.
- **Consequence**: Callers can't detect or distinguish corruption; results look plausible but are wrong.
- **Fix**: Return `Result<String, FromUtf8Error>` (or `Option<String>`) and let the caller handle the error.

## 4. `on_event` stores an unrestricted closure — dangling lifetime

- **Location**: `pub fn on_event<F: FnMut()>`
- **Reason**: No `'static` bound. `F` may capture stack references (e.g., `|_| println!("{&x}")`); `Box::new(f)` then leaks them into a heap allocation that outlives the stack frame. When `poll()` later invokes the callback, the trampoline dereferences the dangling pointer.
- **Consequence**: UB (use-after-free) from an otherwise safe call.
- **Fix**: Bound the closure: `F: FnMut() + Send + 'static` (the `Send` part is needed for bug 6).

## 5. `on_event` leaks the previous callback box on every re-registration

- **Location**: `pub fn on_event` — `Box::into_raw(Box::new(f))`
- **Reason**: The comment says `ctx_set_cb` "Replaces any previous callback. ctx never frees `data`." Each re-registration boxes a new closure and throws away the old one's raw pointer → unbounded memory leak.
- **Consequence**: Growing leak; also if the library discarded the old closure, nothing ever frees it.
- **Fix**: Keep the box pointer (and its drop function) in `Context`; after `ctx_set_cb` returns, free the *old* box (`unsafe { drop(Box::from_raw(old)) }`).

## 6. `Drop` leaks the callback box

- **Location**: `impl Drop for Context`
- **Reason**: `drop()` calls `ctx_free` but never frees the callback data box — which is the only heap allocation `on_event` makes.
- **Consequence**: Every registered callback permanently leaks its closure (plus whatever it owns).
- **Fix**: Store `cb_data: *mut c_void` (and a type-erased drop function) in `Context`; in `Drop`: call `ctx_free` **first** (so that if `ctx_free` fires pending callbacks, the data pointer remains valid), then free the box after it returns. The old-callback fix and this fix share the same stored pointer.

## 7. `unsafe impl Send for Context` is unjustified

- **Location**: bottom of the file
- **Reason**: `Context` holds a raw pointer; `Send` asserts the underlying C object may be used/polled/freed from another thread — this is unspecified in the docs and never checked. Moreover the leaked callback box is not owned by `Context` but is invoked by the C library on whatever thread calls `ctx_poll`; if `F` is `!Send` (e.g., captures `Rc`), the closure runs on a non-owning thread → data race / UB.
- **Consequence**: Unsound cross-thread use.
- **Fix**: Require `F: FnMut() + Send + 'static` at the API level, document/verify the C library's cross-thread thread-safety (or remove the `Send` impl), and only then keep the manual `Send` impl. (Do **not** add `Sync` — `poll()`/`on_event()` mutate state and `name()` returns library-owned memory.)

## 8. Edge cases worth noting

- **Re-entrancy**: if a callback invokes `ctx_poll`/`ctx_set_cb` again, the trampoline's `&mut *(d as *mut F)` can create overlapping `&mut F` references → aliasing UB. If re-entrancy is possible, the closure should be accessed through a `RefCell`/atomic, or the API should forbid it.
- **`name()` truncation**: if the C string contains embedded NULs, `CStr::from_ptr` truncates silently.
- Minor: `poll()` could take `&self`; and `CTX` being zero-sized (`_p: [u8; 0]`) is fine as an opaque type but consider making it a real opaque `Ctx` typedef.

## Suggested corrected skeleton

```rust
pub struct Context {
    raw: *mut Ctx,
    cb_data: *mut c_void,                          // NULL if no callback
    cb_drop: Option<unsafe extern "C" fn(*mut c_void)>, // drops the F box
}

impl Context {
    pub fn new() -> Option<Context> {
        let raw = unsafe { ctx_new() };
        if raw.is_null() { return None; }
        Some(Context { raw, cb_data: std::ptr::null_mut(), cb_drop: None })
    }

    pub fn name(&self) -> std::result::Result<String, std::ffi::NulError> {
        let p = unsafe { ctx_name(self.raw) };
        if p.is_null() { return Err(std::ffi::NulError::new()); }
        unsafe { CStr::from_ptr(p) }.to_str().map(|s| s.to_owned())
            .map_err(|_| std::ffi::NulError::new()) // or a dedicated error type
    }

    pub fn on_event<F: FnMut() + Send + 'static>(&mut self, f: F) {
        extern "C" fn tramp<F: FnMut()>(d: *mut c_void) {
            let f = unsafe { &mut *(d as *mut F) };
            f();
        }
        unsafe extern "C" fn drop_box<F>(p: *mut c_void) {
            unsafe { drop(Box::from_raw(p as *mut F)) }
        }

        let data = Box::into_raw(Box::new(f)) as *mut c_void;
        unsafe { ctx_set_cb(self.raw, tramp::<F>, data) };
        let (old, old_drop) = (self.cb_data, self.cb_drop.take());
        self.cb_data = data;
        self.cb_drop = Some(drop_box::<F>);
        if !old.is_null() { if let Some(d) = old_drop { unsafe { d(old) } } }
    }

    pub fn poll(&mut self) { if !self.raw.is_null() { unsafe { ctx_poll(self.raw) } } }
}

impl Drop for Context {
    fn drop(&mut self) {
        if !self.raw.is_null() { unsafe { ctx_free(self.raw) } }  // data still valid if free fires callbacks
        if !self.cb_data.is_null() {
            if let Some(d) = self.cb_drop { unsafe { d(self.cb_data) } }
        }
    }
}

// unsafe impl Send for Context {} // only after verifying cross-thread safety of the C API
```

Key design change: callback ownership (`Box<F>`) is tracked in `Context` and reclaimed both on re-registration and on drop, after `ctx_free`.
