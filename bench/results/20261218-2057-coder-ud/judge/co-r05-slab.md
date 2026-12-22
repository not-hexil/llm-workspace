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
test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

Done. The slab allocator is implemented in `src/lib.rs` and all tests pass (`cargo test`: 2/2, plus my temporary edge-case checks which I removed afterward).

**Design:**

- **Layout**: Each 4096-byte page starts with a 64-byte in-page header (`free` list head, `in_use`, `total`, `in_partial` flag); object slots begin at offset `round_up(64, align)` with stride `round_up(max(size, 8), align)`. Objects < 8 bytes are rounded up to pointer size so the embedded free-list next-pointer always fits. `Slab::new` panics if a page can't hold one object (e.g. `align == 4096`).
- **Free lists**: Embedded in the free objects themselves — each free object stores the next free object's address in its first 8 bytes (via `read_unaligned`/`write_unaligned` for sub-pointer alignments). No per-object heap allocation.
- **Slab state**: `pages` (all held pages, kept sorted by base address), `partial` (pages with free objects), and `empty` (at most one completely-free cached page).
- **`alloc`**: reuses the cached empty page → takes from a partial page → carves a new page from the source (`None` if the source is exhausted).
- **`free`**: locates the owning page by binary search (`partition_point`) over the sorted page bases — valid because pages are 4096-aligned; pushes the object onto that page's free list. When a page becomes completely free, it's cached if the empty slot is free, otherwise returned to the source immediately.
- **`Drop`**: returns every held page (including the cached one) to the source.
- **Density**: a page holds `(4096 - start) / stride` objects, the maximum possible for the given size/alignment (≥ `floor((4096-64)/rounded_size)` when alignment doesn't force padding).

Public API is unchanged; all additions are private fields/helpers.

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

use std::mem::size_of;
use std::ptr::NonNull;

pub const PAGE: usize = 4096;

/// Bytes reserved at the start of every page for the in-page page header.
const HEADER: usize = 64;

/// Per-page metadata, stored inside the page itself (first `HEADER` bytes).
#[repr(C)]
struct PageHeader {
    /// Head of the page's embedded free list (0 = empty). Each free object stores the
    /// address of the next free object at its first 8 bytes.
    free: usize,
    /// Number of currently live objects on this page.
    in_use: u32,
    /// Total object capacity of this page.
    total: u32,
    /// Whether this page is currently in the slab's `partial` list.
    in_partial: bool,
    _pad: [u8; 47],
}

pub trait PageSource {
    fn alloc_page(&mut self) -> Option<NonNull<u8>>;
    fn free_page(&mut self, page: NonNull<u8>);
}

pub struct Slab<P: PageSource> {
    source: P,
    /// Stride between consecutive object slots (a multiple of `align`).
    stride: usize,
    /// Offset of the first object slot inside a page.
    start: usize,
    /// Number of object slots per page.
    per_page: usize,
    /// All held pages (in use or partially free), kept sorted by base address so that
    /// `free(p)` can locate the owning page via binary search. Does not include the
    /// cached empty page.
    pages: Vec<NonNull<u8>>,
    /// Pages that have at least one free object (stack; order irrelevant).
    partial: Vec<NonNull<u8>>,
    /// At most one completely free page, kept for fast reuse.
    empty: Option<NonNull<u8>>,
}

fn round_up(x: usize, a: usize) -> usize {
    (x + a - 1) & !(a - 1)
}

/// Unsafe alias for the in-page header. The page base is 4096-aligned, so the header
/// (at offset 0) is always properly aligned.
#[inline]
unsafe fn header(page: NonNull<u8>) -> &'static mut PageHeader {
    unsafe { &mut *(page.as_ptr() as *mut PageHeader) }
}

impl<P: PageSource> Slab<P> {
    pub fn new(source: P, size: usize, align: usize) -> Self {
        assert!(size >= 1, "size must be >= 1");
        assert!(
            align.is_power_of_two() && align <= PAGE,
            "align must be a power of two <= 4096"
        );
        // Objects smaller than a pointer are rounded up so the embedded free-list
        // next-pointer fits inside every free object.
        let obj_size = size.max(size_of::<usize>());
        let stride = obj_size
            .checked_add(align - 1)
            .map(|v| v & !(align - 1))
            .expect("object size overflow");
        let start = round_up(HEADER, align);
        let per_page = (PAGE - start) / stride;
        assert!(per_page >= 1, "object does not fit in a page");
        Slab {
            source,
            stride,
            start,
            per_page,
            pages: Vec::new(),
            partial: Vec::new(),
            empty: None,
        }
    }

    pub fn alloc(&mut self) -> Option<NonNull<u8>> {
        // 1) Reuse the cached empty page, if any.
        if let Some(pg) = self.empty.take() {
            let h = unsafe { header(pg) };
            let obj = h.free;
            h.free = unsafe { std::ptr::read_unaligned(obj as *const usize) };
            h.in_use = 1;
            if h.free != 0 {
                h.in_partial = true;
                self.partial.push(pg);
            }
            self.insert_page_sorted(pg);
            return Some(self.object_ptr(obj));
        }
        // 2) Take an object from a partially free page.
        if let Some(&pg) = self.partial.last() {
            let h = unsafe { header(pg) };
            let obj = h.free;
            h.free = unsafe { std::ptr::read_unaligned(obj as *const usize) };
            h.in_use += 1;
            if h.free == 0 {
                // Page just became full; it is no longer partial.
                h.in_partial = false;
                self.partial.pop();
            }
            return Some(self.object_ptr(obj));
        }
        // 3) Carve a brand new page.
        let pg = self.source.alloc_page()?;
        let base = pg.as_ptr() as usize;
        let h = unsafe { header(pg) };
        h.in_use = 0;
        h.total = self.per_page as u32;
        h.in_partial = false;
        // Build the embedded free list covering every slot (head = first slot).
        h.free = 0;
        for i in (0..self.per_page).rev() {
            let o = base + self.start + i * self.stride;
            unsafe { std::ptr::write_unaligned(o as *mut usize, h.free) };
            h.free = o;
        }
        let obj = h.free;
        h.free = unsafe { std::ptr::read_unaligned(obj as *const usize) };
        h.in_use = 1;
        if h.free != 0 {
            h.in_partial = true;
            self.partial.push(pg);
        }
        self.insert_page_sorted(pg);
        Some(self.object_ptr(obj))
    }

    /// # Safety
    /// `p` must have been returned by `alloc` on this slab and not freed since.
    pub unsafe fn free(&mut self, p: NonNull<u8>) {
        let pa = p.as_ptr() as usize;
        // Locate the owning page: pages are sorted by base and 4096-aligned, so the
        // last page with base <= pa is exactly the page containing pa.
        let idx = self.pages.partition_point(|q| q.addr().get() <= pa);
        debug_assert!(idx >= 1);
        let pg = self.pages[idx - 1];
        let h = unsafe { header(pg) };
        debug_assert!(pa >= pg.addr().get() && pa < pg.addr().get() + PAGE);
        // Push p onto the page's embedded free list.
        unsafe { std::ptr::write_unaligned(pa as *mut usize, h.free) };
        h.free = pa;
        h.in_use -= 1;
        if h.in_use == 0 {
            // Page became completely free.
            if h.in_partial {
                let pos = self.partial.iter().position(|q| *q == pg).unwrap();
                self.partial.swap_remove(pos);
                h.in_partial = false;
            }
            let pos = self.pages.iter().position(|q| *q == pg).unwrap();
            self.pages.remove(pos);
            if self.empty.is_none() {
                // Cache at most one empty page for fast reuse.
                self.empty = Some(pg);
            } else {
                self.source.free_page(pg);
            }
        } else if !h.in_partial {
            h.in_partial = true;
            self.partial.push(pg);
        }
    }

    pub fn pages(&self) -> usize {
        self.pages.len() + usize::from(self.empty.is_some())
    }

    pub fn source(&self) -> &P {
        &self.source
    }

    #[inline]
    fn object_ptr(&self, raw: usize) -> NonNull<u8> {
        NonNull::new(raw as *mut u8).expect("object pointer must be non-null")
    }

    fn insert_page_sorted(&mut self, pg: NonNull<u8>) {
        let base = pg.as_ptr() as usize;
        let idx = self.pages.partition_point(|q| q.addr().get() < base);
        self.pages.insert(idx, pg);
    }
}

impl<P: PageSource> Drop for Slab<P> {
    fn drop(&mut self) {
        for pg in self.pages.drain(..) {
            self.source.free_page(pg);
        }
        if let Some(pg) = self.empty.take() {
            self.source.free_page(pg);
        }
    }
}
```
