# Task co-r02-frame-bitmap

## Prompt

Implement the bitmap physical frame allocator in src/lib.rs (crate `frame_bitmap`). The contract is in the
module doc comment. Keep the public API exactly as declared.

Files given to the model (read them under bench/): fixtures/coder/frame-bitmap/src/lib.rs, fixtures/coder/frame-bitmap/tests/basic.rs

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Separate notion of usable vs free (holes can never be allocated or freed)
2. Word-at-a-time scanning with a next-free hint (not bit-by-bit from frame 0 on every alloc)
3. alloc_contig skips ahead past the blocking frame instead of retrying every offset

## Answers

### Answer A

Automated tests: FAIL

```
no changed file and no fenced code block in answer
```

(no answer: empty)

File `src/lib.rs` as left by the model:

```
//! Physical frame allocator for a kernel, backed by a bitmap (one bit per 4 KiB frame).
//!
//! Contract:
//! - `new(regions)`: `regions` are usable physical byte ranges `[start, end)` from the boot memory
//!   map. They may be unsorted, overlapping, and not page-aligned. Only frames that lie entirely
//!   inside some region are usable. Everything else (holes, partial frames) must never be handed out.
//! - `alloc()` returns the LOWEST free frame's physical address, or `None`.
//! - `alloc_contig(frames, align_frames)` returns the lowest physical address of `frames` contiguous
//!   free frames whose first frame number is a multiple of `align_frames` (a power of two), or `None`.
//! - `free(addr, frames)` releases frames. It panics if `addr` is not frame-aligned, if any frame is
//!   not usable, or if any frame is already free (double free).
//! - `free_frames()` is the number of free usable frames.
//! - Machines have up to 64 GiB: allocating every frame one by one must stay fast
//!   (no full rescan from frame 0 on every `alloc`).

pub const FRAME: u64 = 4096;

pub struct FrameAllocator {}

impl FrameAllocator {
    pub fn new(regions: &[(u64, u64)]) -> Self {
        let _ = regions;
        todo!()
    }
    pub fn free_frames(&self) -> usize {
        todo!()
    }
    pub fn alloc(&mut self) -> Option<u64> {
        todo!()
    }
    pub fn alloc_contig(&mut self, frames: usize, align_frames: usize) -> Option<u64> {
        let _ = (frames, align_frames);
        todo!()
    }
    pub fn free(&mut self, addr: u64, frames: usize) {
        let _ = (addr, frames);
        todo!()
    }
}

```
