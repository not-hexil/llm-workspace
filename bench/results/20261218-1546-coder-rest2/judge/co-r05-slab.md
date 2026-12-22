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
