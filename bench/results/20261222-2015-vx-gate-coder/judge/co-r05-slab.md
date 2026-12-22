# Task co-r05-slab

## Prompt

Implement the slab allocator in src/lib.rs (crate `slab`). The contract is in the module doc comment.
Keep the public API exactly as declared; add private fields and helpers as needed.

Files given to the model (read them under bench/): fixtures/coder/slab/src/lib.rs, fixtures/coder/slab/tests/common.rs, fixtures/coder/slab/tests/basic.rs

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. free() finds the owning page in O(1) (page-aligned header or address masking), not by searching
2. Partial/full/empty page lists or equivalent so alloc is O(1); at most one empty page cached
3. Object size rounded up to pointer size and alignment; header offset aligned

## Answers

### Answer A

Automated tests: PASS

```

running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 2 tests
..
test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 5 tests
.....
test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.01s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

All tests pass. Summary of the implementation in `src/lib.rs`:

**Design**
- **Slots**: objects packed densely at offsets `i * stride` within each 4096-aligned page, where `stride = round_up(max(size, 4), align)`. Rounding to ≥4 lets a `u32` free-list link live inside free objects; keeping no in-page header means any alignment up to 4096 works (slots start at offset 0). Panics if `stride > PAGE`.
- **Per-page bookkeeping** (`head`, `free_count`) lives in a `HashMap<usize, PageMeta>` keyed by page base — outside the page, so the whole page is usable for objects (the contract allows this: "per-page bookkeeping *may* live inside the page").
- **Free lists** are embedded in the free objects themselves (first word = index of next free slot), with the head/count tracked per page. No per-object heap allocation.
- **`alloc`**: pops from the active page's free list; when exhausted, reuses the cached empty page or requests a new page (initializing its full free chain), returning `None` if the source is dry.
- **`free`**: finds the owning page by masking `p` down to the page boundary, pushes the slot onto that page's free list. When a page becomes completely free, the first such page is cached (`cached_empty`); any further empty page is returned to the source immediately — so at most one empty page is ever held.
- **`pages()`** = count of held pages (in use + cached); **`Drop`** returns every held page to the source.

**Verification**: `cargo test` (both tests in `tests/basic.rs`) passes, build is warning-free, clippy is clean, and a temporary sanity example confirmed edge cases (align=4096, 1-byte objects, source exhaustion) before being removed.

File `src/lib.rs` as left by the model:

```
//! Fixed-size object slab allocator on top of a page source (kernel-style kmem_cache).
//!
//! Contract:
//! - `PageSource` hands out 4096-byte, 4096-aligned pages.
//! - `Slab::new(source, size, align)`: objects of `size` bytes (size >= 1) aligned to `align`
//!   (a power of two <= 4096). Objects smaller than a pointer may be rounded up. Panics if one
//!   object (plus any per-page metadata you keep inside the page) cannot fit in a page.
//! - `alloc()` returns a pointer to `size` writable bytes with the requested alignment, distinct from
//!   every other live object, or `None` if the source is out of pages.
//! - `free(p)`: `p` must come from this slab and be live (unsafe contract; no need to detect misuse).
//! - Free objects are tracked with free lists embedded in the free objects themselves (or per-page
//!   bitmaps); no heap allocation per object. Per-page bookkeeping may live inside the page.
//! - When a page becomes completely free, keep at most ONE such empty page cached; return the others
//!   to the source immediately. `Drop` returns every page to the source.
//! - `pages()` = number of pages currently held (in use or cached).
//! - Pack objects densely: a page holds at least floor((4096 - 64) / rounded_size) objects.

use std::collections::HashMap;
use std::ptr::NonNull;

pub const PAGE: usize = 4096;

/// Per-page bookkeeping kept by the slab (outside the page, so object slots can use the
/// whole page and honour any alignment up to 4096).
struct PageMeta {
    /// Index of the first free slot in the page's embedded free list, or `NONE`.
    head: u32,
    /// Number of free slots.
    free_count: u32,
}

const NONE: u32 = u32::MAX;

/// Round `n` up to a multiple of `a` (`a` is a power of two).
fn round_up(n: usize, a: usize) -> usize {
    (n + a - 1) & !(a - 1)
}

pub trait PageSource {
    fn alloc_page(&mut self) -> Option<NonNull<u8>>;
    fn free_page(&mut self, page: NonNull<u8>);
}

pub struct Slab<P: PageSource> {
    source: P,
    /// Distance between object slots (rounded object size, a multiple of `align`, >= 4).
    stride: usize,
    /// Object slots per page.
    capacity: usize,
    /// Per-page state, keyed by page base address.
    meta: HashMap<usize, PageMeta>,
    /// Every page currently held (in use or cached); `Drop` returns them all.
    held: Vec<NonNull<u8>>,
    /// Base address of the page `alloc` currently hands out from, if it has free slots.
    active: Option<usize>,
    /// Base address of the at-most-one cached, completely empty page.
    cached_empty: Option<usize>,
}

impl<P: PageSource> Slab<P> {
    pub fn new(source: P, size: usize, align: usize) -> Self {
        // Round tiny objects up so the embedded free-list link (a u32) fits in a free object.
        let stride = round_up(size.max(4), align);
        assert!(
            stride <= PAGE,
            "slab: object of {stride} bytes cannot fit in a page"
        );
        let capacity = PAGE / stride;
        debug_assert!(capacity >= (PAGE - 64) / stride);
        Slab {
            source,
            stride,
            capacity,
            meta: HashMap::new(),
            held: Vec::new(),
            active: None,
            cached_empty: None,
        }
    }

    pub fn alloc(&mut self) -> Option<NonNull<u8>> {
        if let Some(base) = self.active {
            if self.meta[&base].head != NONE {
                return Some(self.pop(base));
            }
            // Active page exhausted; pick the next page below.
            self.active = None;
        }
        let base = match self.cached_empty.take() {
            // The cached page is completely free; its embedded free list is still intact.
            Some(base) => base,
            None => {
                let page = self.source.alloc_page()?;
                let base = page.as_ptr() as usize;
                self.init_page(page);
                self.held.push(page);
                base
            }
        };
        self.active = Some(base);
        Some(self.pop(base))
    }

    /// # Safety
    /// `p` must have been returned by `alloc` on this slab and not freed since.
    pub unsafe fn free(&mut self, p: NonNull<u8>) {
        // Pages are PAGE-aligned, so the owning page is just `p` rounded down.
        let base = (p.as_ptr() as usize) & !(PAGE - 1);
        let meta = self.meta.get_mut(&base).unwrap();
        let slot = ((p.as_ptr() as usize - base) / self.stride) as u32;
        debug_assert!((slot as usize) < self.capacity);

        // Embed the free list: the first word of a free object holds the next free slot index.
        let slot_ptr = (base + slot as usize * self.stride) as *mut u32;
        unsafe {
            *slot_ptr = meta.head;
        }
        meta.head = slot;
        meta.free_count += 1;

        if meta.free_count == self.capacity as u32 {
            // Page became completely free.
            self.active = None;
            if self.cached_empty.is_none() {
                self.cached_empty = Some(base);
            } else {
                // At most one empty page is cached; return this one to the source now.
                self.held.retain(|h| h.as_ptr() as usize != base);
                self.meta.remove(&base);
                // SAFETY: `base` was handed out by the source and is no longer referenced.
                unsafe { self.source.free_page(NonNull::new_unchecked(base as *mut u8)) };
            }
        }
    }

    pub fn pages(&self) -> usize {
        self.held.len()
    }

    pub fn source(&self) -> &P {
        &self.source
    }

    /// Initialize a freshly obtained page: every slot free, chained 0 -> 1 -> ... -> NONE.
    fn init_page(&mut self, page: NonNull<u8>) {
        let base = page.as_ptr() as usize;
        let mut head = 0u32;
        unsafe {
            for i in 0..self.capacity as u32 {
                let slot = (base + i as usize * self.stride) as *mut u32;
                *slot = if i + 1 < self.capacity as u32 { i + 1 } else { NONE };
                if i == 0 {
                    head = 0;
                }
            }
        }
        self.meta.insert(base, PageMeta { head, free_count: self.capacity as u32 });
    }

    /// Pop one free slot from the page at `base` (which must have at least one).
    fn pop(&mut self, base: usize) -> NonNull<u8> {
        let meta = self.meta.get_mut(&base).unwrap();
        let slot = meta.head;
        debug_assert!(slot != NONE);
        let slot_ptr = (base + slot as usize * self.stride) as *mut u8;
        // SAFETY: `slot` is a free slot of a live page; its first word holds the next index.
        meta.head = unsafe { *(slot_ptr as *const u32) };
        meta.free_count -= 1;
        // SAFETY: the slot lies inside a live, PAGE-aligned page and is stride-aligned.
        unsafe { NonNull::new_unchecked(slot_ptr) }
    }
}

impl<P: PageSource> Drop for Slab<P> {
    fn drop(&mut self) {
        for page in self.held.drain(..) {
            self.source.free_page(page);
        }
    }
}

```
