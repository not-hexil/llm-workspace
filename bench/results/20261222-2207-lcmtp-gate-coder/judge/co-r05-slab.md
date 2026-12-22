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

Automated tests: FAIL

```
no changed file and no fenced code block in answer
```

(no answer: empty)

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

pub struct Slab<P: PageSource> {
    source: P,
}

impl<P: PageSource> Slab<P> {
    pub fn new(source: P, size: usize, align: usize) -> Self {
        let _ = (size, align);
        let _ = Slab { source };
        todo!()
    }
    pub fn alloc(&mut self) -> Option<NonNull<u8>> {
        todo!()
    }
    /// # Safety
    /// `p` must have been returned by `alloc` on this slab and not freed since.
    pub unsafe fn free(&mut self, p: NonNull<u8>) {
        let _ = p;
        todo!()
    }
    pub fn pages(&self) -> usize {
        todo!()
    }
    pub fn source(&self) -> &P {
        &self.source
    }
}

```
