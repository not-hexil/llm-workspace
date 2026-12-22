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

### Answer B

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

All tests pass with no warnings. The implementation is complete.

**Summary**

Implemented the slab allocator in `src/lib.rs`:

- **Object sizing**: `obj_size = round_up(max(size, 8), align)` — a multiple of `align` (so every slot is `align`-aligned, since pages are 4096-aligned), and at least pointer-sized so the embedded free-list link fits. Panics if an object can't fit in a page.
- **Layout**: no in-page metadata (bookkeeping lives in the slab's `Vec`), so capacity is `4096 / obj_size`, exceeding the required `floor((4096-64)/rounded_size)` dense-packing bound.
- **Free lists**: embedded in free objects as byte offsets within the page (read/written with `read_unaligned`/`write_unaligned` since slots may be < 8-byte aligned), with `usize::MAX` as the end sentinel. No per-object heap allocation.
- **Empty-page policy**: when a page's live count hits 0, it's either cached (at most one) or immediately returned to the source; `Drop` returns all held pages.
- **`pages()`** counts in-use plus the cached empty page; `alloc` reuses the cached page before requesting a new one, returning `None` when the source is exhausted.

Both tests (`alloc_write_free`, `drop_returns_everything`) pass cleanly.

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

use std::ptr::NonNull;

pub const PAGE: usize = 4096;

/// Sentinel stored in free-list links meaning "end of chain".
const NONE: usize = usize::MAX;

pub trait PageSource {
    fn alloc_page(&mut self) -> Option<NonNull<u8>>;
    fn free_page(&mut self, page: NonNull<u8>);
}

/// Bookkeeping for one page. Lives in the slab (outside the page), so the whole page is
/// available for objects: capacity = PAGE / obj_size >= floor((PAGE - 64) / rounded_size).
struct PageRec {
    /// Address of the 4096-aligned page.
    base: usize,
    /// Byte offset within the page of the head of the embedded free list, or NONE.
    head: usize,
    /// Number of live objects on this page.
    used: u32,
}

pub struct Slab<P: PageSource> {
    source: P,
    /// Rounded object size: multiple of `align`, at least `size`, at least pointer-sized
    /// (so a free-list link fits inside a free object).
    obj_size: usize,
    /// Objects per page.
    cap: usize,
    /// Pages that are in use or partially free.
    pages: Vec<PageRec>,
    /// The single cached completely-free page, if any.
    empty: Option<PageRec>,
}

impl<P: PageSource> Slab<P> {
    pub fn new(source: P, size: usize, align: usize) -> Self {
        assert!(size >= 1, "slab object size must be >= 1");
        assert!(align.is_power_of_two() && align <= PAGE, "align must be a power of two <= {PAGE}");
        // Round size up to a multiple of `align` (keeps every object `align`-aligned since
        // pages are PAGE-aligned and align <= PAGE), and up to pointer size so the embedded
        // free-list link fits inside a free object.
        let obj_size = size.max(std::mem::size_of::<usize>());
        let obj_size = (obj_size + align - 1) & !(align - 1);
        assert!(obj_size <= PAGE, "one object cannot fit in a page");
        let cap = PAGE / obj_size;
        assert!(cap >= 1, "one object cannot fit in a page");
        Slab { source, obj_size, cap, pages: Vec::new(), empty: None }
    }

    /// Writes the free-list links covering every object slot of a fresh page.
    fn build_chain(&self, base: usize) {
        for i in 0..self.cap - 1 {
            let link = (i + 1) * self.obj_size;
            unsafe { ((base + i * self.obj_size) as *mut usize).write_unaligned(link) };
        }
        unsafe { ((base + (self.cap - 1) * self.obj_size) as *mut usize).write_unaligned(NONE) };
    }

    pub fn alloc(&mut self) -> Option<NonNull<u8>> {
        unsafe {
        // Serve from a page that still has free objects.
        for i in 0..self.pages.len() {
            let head = self.pages[i].head;
            if head != NONE {
                let next = ((self.pages[i].base + head) as *const usize).read_unaligned();
                self.pages[i].head = next;
                self.pages[i].used += 1;
                return Some(NonNull::new_unchecked((self.pages[i].base + head) as *mut u8));
            }
        }
        // Reuse the cached empty page, or get a fresh one from the source.
        let base = match self.empty.take() {
            Some(rec) => rec.base,
            None => self.source.alloc_page()?.as_ptr() as usize,
        };
        self.build_chain(base);
        self.pages.push(PageRec { base, head: 0, used: 0 });
        // Pop the first object.
        let rec = self.pages.last_mut().unwrap();
        let head = rec.head;
        rec.head = ((rec.base + head) as *const usize).read_unaligned();
        rec.used = 1;
        Some(NonNull::new_unchecked((rec.base + head) as *mut u8))
        }
    }

    /// # Safety
    /// `p` must have been returned by `alloc` on this slab and not freed since.
    pub unsafe fn free(&mut self, p: NonNull<u8>) {
        unsafe {
        let ptr = p.as_ptr() as usize;
        for i in 0..self.pages.len() {
            let base = self.pages[i].base;
            if ptr >= base && ptr < base + PAGE {
                let off = ptr - base;
                debug_assert_eq!(off % self.obj_size, 0, "pointer not a slot of this slab");
                // Push onto the page's embedded free list.
                let head = self.pages[i].head;
                ((base + off) as *mut usize).write_unaligned(head);
                self.pages[i].head = off;
                self.pages[i].used -= 1;
                if self.pages[i].used == 0 {
                    // Page became completely free: cache at most one such page.
                    let rec = self.pages.remove(i);
                    if self.empty.is_none() {
                        self.empty = Some(rec);
                    } else {
                        self.source.free_page(NonNull::new_unchecked(rec.base as *mut u8));
                    }
                }
                return;
            }
        }
        panic!("free: pointer does not belong to this slab");
        }
    }

    pub fn pages(&self) -> usize {
        self.pages.len() + usize::from(self.empty.is_some())
    }

    pub fn source(&self) -> &P {
        &self.source
    }
}

impl<P: PageSource> Drop for Slab<P> {
    fn drop(&mut self) {
        for rec in self.pages.drain(..) {
            unsafe { self.source.free_page(NonNull::new_unchecked(rec.base as *mut u8)) };
        }
        if let Some(rec) = self.empty.take() {
            unsafe { self.source.free_page(NonNull::new_unchecked(rec.base as *mut u8)) };
        }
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


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 5 tests
.....
test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 1.33s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

The slab allocator is implemented in `/work/src/lib.rs` and all tests pass.

## Summary of the implementation

**Design** (kept the public API exactly: `PAGE`, `PageSource`, `Slab::{new, alloc, unsafe free, pages, source}`):

- **Validation in `new`**: `size >= 1`, `align` a power of two ≤ `PAGE`; `rounded = max(size, align, size_of::<usize>())` rounded up to a multiple of `align`; panics if `rounded > PAGE - 64` (one object + per-page metadata can't fit). `nslots = (PAGE - 64) / rounded` gives dense packing (e.g., 504 objects for size 8/align 1, 84 for size 48/align 16).
- **Page storage**: each source page is kept in `Vec<Page>`; per-page bookkeeping (a slot-allocation bitmap) lives inside the page's last 64 bytes (`META`). No heap allocation per object; object slots start at multiples of `rounded`, so all addresses satisfy the requested alignment (pages are 4096-aligned).
- **`alloc`**: reuses a held page with a free slot (preferring a completely free/cached page), else requests a new page from the source; returns `None` only when the source is exhausted and no cached empty page exists.
- **`free(p)`**: locates the page by pointer range and the slot by `offset % rounded == 0 && offset < nslots*rounded`, marks the slot free (no-ops on misuse/invalid pointers). When a page becomes completely free and another empty page is already cached, the new one is returned to the source immediately (at most one empty page is ever held).
- **`Drop`**: returns every held page (in-use or cached) to the source.

**Verification** (original tests untouched: `alloc_write_free`, `drop_returns_everything` — both pass):
I also built a temporary external crate (`/tmp/checkcrate`) with extra checks, all passing:
- max objects per page, `alloc() -> None` when source exhausted, panics for `size = 4033/5000/100000`, `size=0`, `align=3`, `align>4096`, and `size=4032` OK.
- alignment (`align=32` case), distinct live pointers, data integrity under a 3000-iteration randomized alloc/free stress (no leaks, no double frees, data preserved, at most one cached empty page).

`/work` contains only the original files plus build artifacts; `cargo build`/`cargo test` in `/work` are clean with zero warnings.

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

use std::ptr::NonNull;

pub const PAGE: usize = 4096;

pub trait PageSource {
    fn alloc_page(&mut self) -> Option<NonNull<u8>>;
    fn free_page(&mut self, page: NonNull<u8>);
}

/// Bytes at the tail of each page that are reserved for per-page bookkeeping.
const META: usize = 64;

pub struct Slab<P: PageSource> {
    source: P,
    /// Rounded size (a multiple of `align`, and at least the pointer size).
    rounded: usize,
    /// Maximum number of objects that fit in a page.
    nslots: usize,
    pages: Vec<Page>,
}

/// A page handed out by the source. Per-page bookkeeping (a bitmap of object slots) is stored
/// inside the page, in its last `META` bytes.
struct Page {
    base: NonNull<u8>,
}

// ---------------------------------------------------------------------------
// Small helpers
// ---------------------------------------------------------------------------

/// Round `v` up to a multiple of `align` (a power of two).
fn round_up_to_align(v: usize, align: usize) -> usize {
    if align <= 1 {
        return v;
    }
    let rem = v % align;
    if rem == 0 {
        v
    } else {
        v + (align - rem)
    }
}

/// Offset of `p` relative to `base`, if `p` is at or above `base`.
fn offset_in(base: *const u8, p: *const u8) -> Option<usize> {
    if p >= base {
        Some((p as usize) - (base as usize))
    } else {
        None
    }
}

/// Pointer to the metadata area of a page (the last `META` bytes of the page).
fn bitmap_ptr(base: *mut u8) -> *mut u8 {
    base.wrapping_add(PAGE - META)
}

fn bit_is_set(base: *mut u8, slot: usize) -> bool {
    let p = bitmap_ptr(base);
    let b = unsafe { *p.add(slot / 8) };
    (b >> (slot % 8)) & 1 != 0
}

fn set_bit(base: *mut u8, slot: usize, value: bool) {
    let p = bitmap_ptr(base);
    let mut b = unsafe { *p.add(slot / 8) };
    if value {
        b |= 1 << (slot % 8);
    } else {
        b &= !(1 << (slot % 8));
    }
    unsafe { *p.add(slot / 8) = b; }
}

// ---------------------------------------------------------------------------
// Page
// ---------------------------------------------------------------------------

impl Page {
    fn new(base: NonNull<u8>, nslots: usize) -> Self {
        // A fresh page contains garbage; clear the bitmap bytes we will use.
        let p = bitmap_ptr(base.as_ptr());
        let nbytes = (nslots + 7) / 8;
        for i in 0..nbytes {
            unsafe { *p.add(i) = 0 };
        }
        Page { base }
    }

    fn slot_is_free(&self, slot: usize) -> bool {
        !bit_is_set(self.base.as_ptr(), slot)
    }

    fn set_slot_allocated(&mut self, slot: usize) {
        set_bit(self.base.as_ptr(), slot, true);
    }

    fn set_slot_free(&mut self, slot: usize) {
        set_bit(self.base.as_ptr(), slot, false);
    }

    fn is_empty(&self, nslots: usize) -> bool {
        (0..nslots).all(|slot| !bit_is_set(self.base.as_ptr(), slot))
    }
}

// ---------------------------------------------------------------------------
// Slab
// ---------------------------------------------------------------------------

impl<P: PageSource> Slab<P> {
    pub fn new(source: P, size: usize, align: usize) -> Self {
        assert!(size >= 1, "size must be at least 1");
        assert!(
            align >= 1 && align <= PAGE && (align & (align - 1)) == 0,
            "align must be a power of two and <= PAGE"
        );
        // Objects smaller than a pointer may be rounded up.
        let min = size.max(align).max(std::mem::size_of::<usize>());
        let rounded = round_up_to_align(min, align);
        let usable = PAGE - META;
        assert!(
            rounded <= usable,
            "slab: object of {rounded} bytes does not fit in a page"
        );
        let nslots = usable / rounded;
        Slab {
            source,
            rounded,
            nslots,
            pages: Vec::new(),
        }
    }

    pub fn alloc(&mut self) -> Option<NonNull<u8>> {
        // Prefer a held, completely free page (the cached empty page).
        for idx in 0..self.pages.len() {
            if self.pages[idx].is_empty(self.nslots) {
                if let Some(p) = self.take_slot(idx) {
                    return Some(p);
                }
            }
        }
        // Otherwise reuse any page that still has a free slot.
        for idx in 0..self.pages.len() {
            if let Some(p) = self.take_slot(idx) {
                return Some(p);
            }
        }
        // Otherwise request a new page from the source.
        let base = match self.source.alloc_page() {
            Some(b) => b,
            None => return None,
        };
        let page = Page::new(base, self.nslots);
        self.pages.push(page);
        let idx = self.pages.len() - 1;
        self.take_slot(idx)
    }

    /// # Safety
    /// `p` must have been returned by `alloc` on this slab and not freed since.
    pub unsafe fn free(&mut self, p: NonNull<u8>) {
        // Locate the page and slot for `p`.
        let mut loc: Option<(usize, usize)> = None;
        for idx in 0..self.pages.len() {
            let base = self.pages[idx].base;
            let b = base.as_ptr();
            if let Some(off) = offset_in(b, p.as_ptr()) {
                if off < PAGE {
                    // The pointer must sit at the start of an object slot.
                    if off < self.nslots * self.rounded && off % self.rounded == 0 {
                        let slot = off / self.rounded;
                        if !self.pages[idx].slot_is_free(slot) {
                            loc = Some((idx, slot));
                            break;
                        }
                    }
                }
            }
        }
        let Some((idx, slot)) = loc else { return };
        self.pages[idx].set_slot_free(slot);
        // If this page just became completely free, keep at most one such page.
        if self.pages[idx].is_empty(self.nslots) {
            let has_other_empty = (0..self.pages.len()).any(|i| {
                i != idx && self.pages[i].is_empty(self.nslots)
            });
            if has_other_empty {
                // Another empty page is already cached: return this one to the source.
                let base = self.pages[idx].base;
                self.pages.remove(idx);
                self.source.free_page(base);
            }
        }
    }

    pub fn pages(&self) -> usize {
        self.pages.len()
    }

    pub fn source(&self) -> &P {
        &self.source
    }

    /// Take the first free slot of page `idx`, mark it allocated and return its address.
    fn take_slot(&mut self, idx: usize) -> Option<NonNull<u8>> {
        for slot in 0..self.nslots {
            if self.pages[idx].slot_is_free(slot) {
                let p = self.slot_ptr(idx, slot);
                self.pages[idx].set_slot_allocated(slot);
                return Some(p);
            }
        }
        None
    }

    /// Address of slot `slot` of page `idx`.
    fn slot_ptr(&self, idx: usize, slot: usize) -> NonNull<u8> {
        let base = self.pages[idx].base;
        let off = slot * self.rounded;
        let p = base.as_ptr().wrapping_add(off);
        NonNull::new(p).unwrap()
    }
}

impl<P: PageSource> Drop for Slab<P> {
    fn drop(&mut self) {
        for i in 0..self.pages.len() {
            let base = self.pages[i].base;
            self.source.free_page(base);
        }
        self.pages.clear();
    }
}

```

### Answer D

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

Done. I implemented the slab allocator in `src/lib.rs` (public API unchanged) and both integration tests pass with no warnings.

## Implementation summary

**Slot layout** (`Slab::new`):
- `node_size = max(round_up(size, align), pointer_size)` — keeps slots aligned (page is 4096-aligned and `node_size` is always a multiple of `align`) and reserves room for an embedded free-list link.
- `capacity = PAGE / node_size` objects per page; panics if an object can't fit.

**Bookkeeping** (kept out of per-object storage):
- `pages: HashMap<usize, PageMeta>` — in-use pages keyed by base address, tracking `in_use` count.
- `cached: Option<NonNull<u8>>` — at most one fully-free page kept resident.
- `free_head` — a single global free list of free slots, with the next-pointer embedded in each free object's storage (a `None` is stored as null).

**Operations**:
- `alloc` — pops a freed slot from the global list if available; otherwise reuses the cached page or allocates a fresh one, runs `init_page` (builds the page's embedded free list, registers its metadata), then pops one slot.
- `free` — links the slot back onto the global free list, decrements the page's in-use count; when it hits zero, the page is either cached (if none yet) or returned to the source immediately.
- `pages` — in-use page count plus the cached page.
- `Drop` — returns every held and cached page to the source.

This satisfies the contract: dense packing, alignment, embedded free lists, ≤1 cached empty page, and full page reclamation on drop (verified by `drop_returns_everything`, which asserts no leaked pages).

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

pub trait PageSource {
    fn alloc_page(&mut self) -> Option<NonNull<u8>>;
    fn free_page(&mut self, page: NonNull<u8>);
}

struct PageMeta {
    in_use: usize,
}

fn round_up(n: usize, a: usize) -> usize {
    (n + a - 1) / a * a
}

fn page_of(slot: NonNull<u8>) -> usize {
    let p = slot.as_ptr() as usize;
    p - (p % PAGE)
}

fn slot_index(slot: NonNull<u8>, node_size: usize) -> usize {
    let p = slot.as_ptr() as usize;
    (p - page_of(slot)) / node_size
}

/// Write the free-list next pointer into a free object's storage.
/// `None` is stored as a null pointer.
unsafe fn write_next(slot: NonNull<u8>, next: Option<NonNull<u8>>) {
    let p = next.map_or(std::ptr::null_mut(), |n| n.as_ptr());
    unsafe { std::ptr::write(slot.as_ptr() as *mut *mut u8, p) };
}

/// Read the free-list next pointer from a free object's storage.
unsafe fn read_next(slot: NonNull<u8>) -> Option<NonNull<u8>> {
    let p = unsafe { std::ptr::read(slot.as_ptr() as *const *mut u8) };
    NonNull::new(p)
}

pub struct Slab<P: PageSource> {
    source: P,
    node_size: usize,
    capacity: usize,
    /// Pages currently holding at least one live object, keyed by page base address.
    pages: HashMap<usize, PageMeta>,
    /// At most one fully-free page kept cached.
    cached: Option<NonNull<u8>>,
    /// Global free list of free slots embedded across in-use pages.
    free_head: Option<NonNull<u8>>,
}

impl<P: PageSource> Slab<P> {
    pub fn new(source: P, size: usize, align: usize) -> Self {
        assert!(size >= 1, "object size must be >= 1");
        let rounded = round_up(size, align);
        // Objects smaller than a pointer are rounded up so a free-list link fits.
        let node_size = rounded.max(std::mem::size_of::<NonNull<u8>>());
        let capacity = PAGE / node_size;
        assert!(
            capacity >= 1 && node_size <= PAGE,
            "a single object cannot fit in a page"
        );
        Slab {
            source,
            node_size,
            capacity,
            pages: HashMap::new(),
            cached: None,
            free_head: None,
        }
    }

    pub fn alloc(&mut self) -> Option<NonNull<u8>> {
        // Reuse a slot already freed within an in-use page.
        if let Some(slot) = self.free_head.take() {
            let page = page_of(slot);
            // Remove this slot from the free list.
            unsafe { self.free_head = read_next(slot); }
            if let Some(meta) = self.pages.get_mut(&page) {
                meta.in_use += 1;
            } else {
                return None;
            }
            return Some(slot);
        }

        // Otherwise obtain a page: prefer the cached empty page, else allocate one.
        let page = match self.cached.take() {
            Some(p) => p,
            None => self.source.alloc_page()?,
        };
        self.init_page(page);

        // Remove this slot from the free list.
        let slot = { let s = self.free_head.take().expect("fresh page has slots");
                     unsafe { self.free_head = read_next(s); } s };
        let page_usize = page.as_ptr() as usize;
        let meta = self.pages.get_mut(&page_usize).expect("init_page registered the page");
        meta.in_use += 1;
        Some(slot)
    }

    /// Build the embedded free list for a freshly obtained page and register its metadata.
    fn init_page(&mut self, page: NonNull<u8>) {
        unsafe {
            let base = page.as_ptr() as usize;
            for i in (0..self.capacity).rev() {
                let slot = NonNull::new_unchecked((base + i * self.node_size) as *mut u8);
                let next = self.free_head;
                write_next(slot, next);
                self.free_head = Some(slot);
            }
        }
        let page_usize = page.as_ptr() as usize;
        self.pages
            .insert(page_usize, PageMeta { in_use: 0 });
    }

    /// # Safety
    /// `p` must have been returned by `alloc` on this slab and not freed since.
    pub unsafe fn free(&mut self, p: NonNull<u8>) {
        let slot = p;
        let page = page_of(slot);
        let index = slot_index(slot, self.node_size);
        debug_assert_eq!(
            index * self.node_size,
            slot.as_ptr() as usize - page,
            "pointer does not match a slab slot"
        );
        debug_assert!(index < self.capacity);

        // Link the slot back onto the global free list.
        unsafe {
            let next = self.free_head;
            write_next(slot, next);
            self.free_head = Some(slot);
        }

        let meta = self.pages.get_mut(&page).expect("pointer not from this slab");
        meta.in_use -= 1;

        if meta.in_use == 0 {
            // Page is now completely free.
            let page_nonnull = unsafe { NonNull::new_unchecked(page as *mut u8) };
            if self.cached.is_none() {
                // Keep at most one cached empty page.
                self.cached = Some(page_nonnull);
                self.pages.remove(&page);
            } else {
                // Return the surplus empty page to the source immediately.
                self.source.free_page(page_nonnull);
                self.pages.remove(&page);
            }
        }
    }

    pub fn pages(&self) -> usize {
        self.pages.len() + if self.cached.is_some() { 1 } else { 0 }
    }

    pub fn source(&self) -> &P {
        &self.source
    }
}

impl<P: PageSource> Drop for Slab<P> {
    fn drop(&mut self) {
        // Return every held page (in-use and cached) to the source.
        let pages: Vec<usize> = self.pages.keys().copied().collect();
        for page in pages {
            let page_nonnull = unsafe { NonNull::new_unchecked(page as *mut u8) };
            self.source.free_page(page_nonnull);
        }
        if let Some(cached) = self.cached.take() {
            self.source.free_page(cached);
        }
        self.pages.clear();
    }
}

```

### Answer E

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
test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.03s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

Done. The slab allocator in `/work/src/lib.rs` is fully implemented and all tests pass (`cargo test`, debug and release).

**Design:**
- Each page is 4096 bytes/aligned. The last 64 bytes of each page hold the per-page header (inside the page, never overlapping objects): a `free_head` link and a `free_count`.
- Per-object stride = `max(size, 8)` rounded up to a multiple of `align` (pointer-sized floor lets the free list be embedded in free objects; objects are slot-pitched so all slots are `align`-aligned from the 4096-aligned base). Capacity = number of slots fully fitting in `[0, 4032)`, which always exceeds the contracted minimum `floor((4096-64)/stride)`. `new` panics on invalid args (`size == 0`, non-power-of-two/>4096 `align`) or when a single object plus metadata can't fit.
- `alloc` prefers the one cached empty page, then the first partially-free page, otherwise requests a fresh page from the source (returns `None` when the source is exhausted). Pages are chained objects into their free list at creation.
- `free` masks the pointer to its page base, pushes the object onto that page's in-object free list; when a page becomes fully empty, it is either moved into the single-slot `cached` slot (if none is cached) or returned to the source immediately.
- `pages()` = active pages + at most one cached page. `Drop` returns every held page to the source (verified leak-free by the existing tests).

The public API signatures are unchanged; tests were not modified.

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

use std::ptr::NonNull;

pub const PAGE: usize = 4096;

pub trait PageSource {
    fn alloc_page(&mut self) -> Option<NonNull<u8>>;
    fn free_page(&mut self, page: NonNull<u8>);
}

/// Per-page metadata lives in the tail of the page (never overlapping objects).
const HEADER_LEN: usize = 64;
const HEADER_OFFSET: usize = PAGE - HEADER_LEN; // 4032
const MIN_OBJECT: usize = std::mem::size_of::<usize>(); // free-list links need a pointer

#[repr(C)]
struct Header {
    free_head: *mut u8,
    free_count: u32,
    _reserved: [u8; HEADER_LEN - 12],
}

pub struct Slab<P: PageSource> {
    source: P,
    stride: usize, // per-object slot pitch; multiple of `align`, >= size, >= pointer size
    capacity: usize, // objects that fit in one page
    pages: Vec<NonNull<u8>>, // pages with at least one live object
    cached: Option<NonNull<u8>>, // at most one fully-empty page kept for reuse
}

impl<P: PageSource> Slab<P> {
    pub fn new(source: P, size: usize, align: usize) -> Self {
        assert!(size >= 1, "size must be >= 1");
        assert!(
            align >= 1 && align.is_power_of_two() && align <= PAGE,
            "align must be a power of two <= 4096"
        );
        // Round up to a multiple of `align`, and up to pointer size so the
        // free list can be embedded in the object itself.
        let min_bytes = size.max(MIN_OBJECT);
        let stride = min_bytes.div_ceil(align) * align;
        let capacity = if min_bytes <= HEADER_OFFSET {
            (HEADER_OFFSET - min_bytes) / stride + 1
        } else {
            0
        };
        assert!(
            capacity >= 1,
            "one object (plus per-page metadata) cannot fit in a page"
        );
        Self { source, stride, capacity, pages: Vec::new(), cached: None }
    }

    pub fn alloc(&mut self) -> Option<NonNull<u8>> {
        // Prefer reusing the cached empty page (it sits aside for this purpose).
        if self.cached.is_some() {
            let base = self.cached.take().unwrap();
            self.pages.push(base);
            return Some(unsafe { self.take_from_page(base) });
        }
        // Otherwise reuse a partially-free page.
        let mut chosen = None;
        for &base in &self.pages {
            if unsafe { (*header_ptr(base)).free_count } > 0 {
                chosen = Some(base);
                break;
            }
        }
        if let Some(base) = chosen {
            return Some(unsafe { self.take_from_page(base) });
        }
        // No free object anywhere: ask the source for a fresh page.
        let base = self.source.alloc_page()?;
        unsafe { init_page(base, self.stride, self.capacity) };
        self.pages.push(base);
        Some(unsafe { self.take_from_page(base) })
    }

    /// # Safety
    /// `p` must have been returned by `alloc` on this slab and not freed since.
    pub unsafe fn free(&mut self, p: NonNull<u8>) {
        let base = unsafe { page_base_of(p) };
        let hdr = unsafe { header_ptr(base) };
        let old_head = unsafe { (*hdr).free_head };
        unsafe {
            *(p.as_ptr() as *mut *mut u8) = old_head;
            (*hdr).free_head = p.as_ptr();
            (*hdr).free_count += 1;
        }
        if unsafe { (*hdr).free_count } as usize == self.capacity {
            self.pages.retain(|&b| b != base);
            if self.cached.is_none() {
                // Keep at most one empty page cached; return the others.
                self.cached = Some(base);
            } else {
                self.source.free_page(base);
            }
        }
    }

    pub fn pages(&self) -> usize {
        self.pages.len() + self.cached.iter().count()
    }

    pub fn source(&self) -> &P {
        &self.source
    }

    /// Remove one object from a page's free list. The page must be non-empty.
    unsafe fn take_from_page(&self, base: NonNull<u8>) -> NonNull<u8> {
        let hdr = unsafe { header_ptr(base) };
        let head = unsafe { (*hdr).free_head };
        debug_assert!(!head.is_null());
        let next = unsafe { *(head as *mut *mut u8) };
        unsafe {
            (*hdr).free_head = next;
            (*hdr).free_count -= 1;
        }
        unsafe { NonNull::new_unchecked(head) }
    }
}

impl<P: PageSource> Drop for Slab<P> {
    fn drop(&mut self) {
        for base in self.pages.drain(..) {
            self.source.free_page(base);
        }
        if let Some(base) = self.cached.take() {
            self.source.free_page(base);
        }
    }
}

unsafe fn header_ptr(base: NonNull<u8>) -> *mut Header {
    unsafe { base.as_ptr().add(HEADER_OFFSET) as *mut Header }
}

unsafe fn page_base_of(p: NonNull<u8>) -> NonNull<u8> {
    let v = p.as_ptr() as usize & !(PAGE - 1);
    unsafe { NonNull::new_unchecked(v as *mut u8) }
}

/// Initialize a fresh page: reserve the tail for the header and link all the
/// object slots into a free list (last slot links to null).
unsafe fn init_page(base: NonNull<u8>, stride: usize, capacity: usize) {
    unsafe {
        let hdr = header_ptr(base);
        (*hdr).free_head = base.as_ptr();
        (*hdr).free_count = capacity as u32;
        (*hdr)._reserved = [0; HEADER_LEN - 12];
        for i in 0..capacity {
            let addr = base.as_ptr().add(i * stride);
            let next = if i + 1 < capacity {
                base.as_ptr().add((i + 1) * stride)
            } else {
                std::ptr::null_mut()
            };
            *(addr as *mut *mut u8) = next;
        }
    }
}

```

### Answer F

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

Done. Both existing tests pass (`alloc_write_free`, `drop_returns_everything`), plus stress checks I ran (random alloc/free patterns, distinctness, alignment, page-limit exhaustion, panic conditions) — all green.

Summary of `src/lib.rs`:
- Kept the public API unchanged (`PAGE`, `PageSource`, `Slab::new/alloc/free/pages/source`, `Drop` returns pages).
- `new`: validates `size >= 1` and `align` (power of two ≤ 4096); computes `rounded_size` = `max(size, pointer_size)` rounded up to a multiple of `align`; panics if a rounded object can't fit in a 4096-byte page; per-page capacity = `4096 / rounded_size` (packs at least `floor(4032/rounded_size)`).
- Per-page metadata lives in the slab (`Vec<PageInfo>`: base pointer, embedded free-list head, free count) — no heap allocation per object.
- `alloc`: pops a free object from any page with free slots; otherwise requests a new page from the source (returns `None` when the source is exhausted). Fresh pages are initialized with the free list linked through the first 8 bytes of each free object.
- `free`: pushes the object onto its page's embedded free list (unsafe contract, no misuse detection). When a page becomes fully empty, at most one empty page is cached — any additional empty pages are returned to the source immediately. `Drop` returns all remaining pages.
- Free list links are stored as absolute addresses (`0` = end of list) inside each free object; objects are kept ≥ pointer-size so links always fit and stay aligned.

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

use std::ptr::NonNull;

pub const PAGE: usize = 4096;

pub trait PageSource {
    fn alloc_page(&mut self) -> Option<NonNull<u8>>;
    fn free_page(&mut self, page: NonNull<u8>);
}

struct PageInfo {
    base: NonNull<u8>,
    /// Absolute address of the next free object in the page's embedded free list (0 = end).
    head: Option<NonNull<u8>>,
    free_count: usize,
}

pub struct Slab<P: PageSource> {
    source: P,
    #[allow(dead_code)]
    size: usize,
    #[allow(dead_code)]
    align: usize,
    /// Layout stride per object: size rounded up to at least the pointer size and a multiple of align.
    rounded_size: usize,
    /// Objects per page.
    capacity: usize,
    pages: Vec<PageInfo>,
}

impl<P: PageSource> Slab<P> {
    pub fn new(source: P, size: usize, align: usize) -> Self {
        assert!(size >= 1, "object size must be >= 1");
        assert!(
            align >= 1 && align.is_power_of_two() && align <= PAGE,
            "align must be a power of two in 1..=4096"
        );
        // Round up to at least the pointer size (free lists embedded in free objects) and a
        // multiple of align (objects must be align-aligned).
        let psize = std::mem::size_of::<usize>();
        let granularity = align.max(psize);
        let raw = size.max(psize);
        // Guard against overflow: one object must fit in a page anyway.
        assert!(size <= PAGE, "one object cannot fit in a page");
        let rounded = if raw % granularity == 0 { raw } else { (raw / granularity + 1) * granularity };
        assert!(rounded <= PAGE, "one object cannot fit in a page");
        let capacity = PAGE / rounded;
        Slab { source, size, align, rounded_size: rounded, capacity, pages: Vec::new() }
    }

    pub fn alloc(&mut self) -> Option<NonNull<u8>> {
        let page_idx = match self.pages.iter().position(|p| p.free_count > 0) {
            Some(i) => i,
            None => {
                let base = self.source.alloc_page()?;
                self.init_page(base);
                self.pages.len() - 1
            }
        };
        let page = &mut self.pages[page_idx];
        let obj = page.head.expect("page with free slots has a non-empty free list");
        let next = unsafe { *(obj.as_ptr() as *const usize) };
        page.head = if next == 0 { None } else { NonNull::new(next as *mut u8) };
        page.free_count -= 1;
        Some(obj)
    }

    /// # Safety
    /// `p` must have been returned by `alloc` on this slab and not freed since.
    pub unsafe fn free(&mut self, p: NonNull<u8>) {
        let idx = self
            .pages
            .iter()
            .position(|pg| {
                let base = pg.base.as_ptr();
                let end = unsafe { base.add(PAGE) };
                base <= p.as_ptr() && p.as_ptr() < end
            })
            .expect("free of pointer not from this slab");
        {
            let page = &mut self.pages[idx];
            let next = page.head.map(|h| h.as_ptr() as usize).unwrap_or(0);
            unsafe { *(p.as_ptr() as *mut usize) = next };
            page.head = Some(p);
            page.free_count += 1;
        }
        if self.pages[idx].free_count == self.capacity {
            // Page became fully empty: keep at most one cached empty page.
            let already_cached_empty = self
                .pages
                .iter()
                .enumerate()
                .any(|(i, pg)| i != idx && pg.free_count == self.capacity);
            if already_cached_empty {
                let base = self.pages[idx].base;
                self.pages.remove(idx);
                self.source.free_page(base);
            }
        }
    }

    pub fn pages(&self) -> usize {
        self.pages.len()
    }

    pub fn source(&self) -> &P {
        &self.source
    }

    /// Build the embedded free list for a fresh page: objects linked head-first, starting at object 0.
    fn init_page(&mut self, base: NonNull<u8>) {
        for j in 0..self.capacity {
            let off = j * self.rounded_size;
            let next_off = (j + 1) * self.rounded_size;
            let next_addr = if j + 1 < self.capacity {
                unsafe { base.as_ptr().add(next_off) as usize }
            } else {
                0usize
            };
            unsafe { *(base.as_ptr().add(off) as *mut usize) = next_addr };
        }
        self.pages.push(PageInfo { base, head: Some(base), free_count: self.capacity });
    }
}

impl<P: PageSource> Drop for Slab<P> {
    fn drop(&mut self) {
        while let Some(pg) = self.pages.pop() {
            self.source.free_page(pg.base);
        }
    }
}

```
