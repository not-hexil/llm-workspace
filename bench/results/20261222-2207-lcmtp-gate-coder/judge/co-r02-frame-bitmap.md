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

Automated tests: PASS

```

running 8 tests
........
test result: ok. 8 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.02s


running 3 tests
...
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 5 tests
.....
test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.01s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

Done. `src/lib.rs` now contains a working bitmap frame allocator; `tests/basic.rs` was untouched.

**Implementation** (`/work/src/lib.rs`, public API unchanged):

- **`new`** — converts each byte range `[start, end)` into a frame-index range (`div_ceil(FRAME) .. end/FRAME`), so partial frames at region edges are excluded, then sorts + merges the ranges (handles unsorted/overlapping input). Sets one bit per usable frame; holes keep their bit clear so they're never handed out and never extend a free run.
- **`alloc`** — scans a `hint` cursor with `trailing_zeros` word sweeps. Invariant: every frame below `hint` is allocated, so there's no rescan from frame 0.
- **`alloc_contig`** — finds the lowest free run of `n` frames at a frame index that's a multiple of `align_frames`; skips unaligned free frames to the next aligned one and jumps past too-short runs (rather than stepping frame by frame). The cursor is deliberately not advanced, since lower frames may still fit later.
- **`free`** — validates the *whole* range first (alignment, usability via binary search over merged ranges, and not-already-free), so a panic leaves the bitmap untouched; then sets the bits and drags `hint` back to the lowest released frame.

**Verification:**
- `cargo test`: all 3 provided integration tests pass, plus 8 unit tests I added (partial frame edges, overlapping/unsorted merge, lowest-first after free, alignment + word-boundary-spanning runs, both panic paths).
- Randomized differential fuzz vs. a naive set-based reference model (200 random region layouts × 3000 ops: 240k allocs, 180k contiguous allocs, 82k frees, 37k expected panics) — exact match, including "state unchanged after panic". Scratch harnesses removed afterwards.
- 64 GiB worst case: allocating all 16.7M frames one by one takes 23 ms (release); clippy is clean.

File `src/lib.rs` as left by the model:

```
   bitmap,
            ranges,
            free_count,
            hint: 0,
        }
    }

    /// Number of free usable frames.
    pub fn free_frames(&self) -> usize {
        self.free_count
    }

    /// Lowest free frame, or `None` when the allocator is exhausted.
    pub fn alloc(&mut self) -> Option<u64> {
        let idx = self.next_free(self.hint)?;
        self.clear_bit(idx);
        self.free_count -= 1;
        // Frames `< idx` are allocated (the ones below the old cursor by invariant, the ones in
        // between by the scan), so the cursor may move past `idx`.
        self.hint = idx.saturating_add(1);
        Some(idx * FRAME)
    }

    /// Lowest run of `frames` contiguous free frames starting at a frame number that is a
    /// multiple of `align_frames`, or `None`. `frames == 0` yields `None`.
    pub fn alloc_contig(&mut self, frames: usize, align_frames: usize) -> Option<u64> {
        let n = frames as u64;
        if n == 0 {
            return None;
        }
        let align = (align_frames as u64).max(1);
        let idx = self.find_run(self.hint, n, align)?;
        update_bits(&mut self.bitmap, idx, idx.saturating_add(n), false);
        self.free_count -= n as usize;
        // The cursor deliberately stays put: frames between it and `idx` may still be free,
        // they were simply skipped because no run of `n` fit there.
        Some(idx * FRAME)
    }

    /// Releases `frames` frames starting at `addr`.
    ///
    /// Panics if `addr` is not frame-aligned, if any frame is not usable, or if any frame is
    /// already free. Nothing is mutated when a panic happens.
    pub fn free(&mut self, addr: u64, frames: usize) {
        assert_eq!(addr % FRAME, 0, "free: address {addr:#x} is not frame-aligned");
        let start = addr / FRAME;
        let end = start
            .checked_add(frames as u64)
            .unwrap_or_else(|| panic!("free: frame range {addr:#x}+{frames} overflows"));

        // Validate the whole range first so a panic leaves the bitmap untouched.
        for i in start..end {
            assert!(
                self.is_usable(i),
                "free: frame {:#x} (index {i}) is not inside any usable region",
                i * FRAME
            );
            assert!(
                !self.is_free(i),
                "free: frame {:#x} (index {i}) is already free (double free)",
                i * FRAME
            );
        }

        for i in start..end {
            self.set_bit(i);
        }
        self.free_count += frames;

        // Releasing a frame below the cursor invalidates "everything below the cursor is
        // allocated", so drag the cursor back to the lowest released frame.
        if start < self.hint {
            self.hint = start;
        }
    }

    // --- internals -------------------------------------------------------------

    /// Frame index `i` lies entirely inside some usable region.
    fn is_usable(&self, idx: u64) -> bool {
        let at = self.ranges.partition_point(|r| r.0 <= idx);
        at > 0 && self.ranges[at - 1].1 > idx
    }

    fn is_free(&self, idx: u64) -> bool {
        let w = (idx / BITS) as usize;
        (self.bitmap[w] >> (idx % BITS)) & 1 == 1
    }

    fn set_bit(&mut self, idx: u64) {
        let w = (idx / BITS) as usize;
        self.bitmap[w] |= 1u64 << (idx % BITS);
    }

    fn clear_bit(&mut self, idx: u64) {
        let w = (idx / BITS) as usize;
        self.bitmap[w] &= !(1u64 << (idx % BITS));
    }

    /// Lowest frame index `>= from` whose bit is set, or `None`.
    fn next_free(&self, from: u64) -> Option<u64> {
        let mut w = from / BITS;
        if w >= self.bitmap.len() as u64 {
            return None;
        }
        let mut word = self.bitmap[w as usize] & (u64::MAX << (from % BITS));
        loop {
            if word != 0 {
                return Some(w * BITS + word.trailing_zeros() as u64);
            }
            w += 1;
            if w >= self.bitmap.len() as u64 {
                return None;
            }
            word = self.bitmap[w as usize];
        }
    }

    /// Length of the maximal free run starting at `from` (0 if `from` is not free).
    fn run_len(&self, from: u64) -> u64 {
        let mut w = from / BITS;
        if w >= self.bitmap.len() as u64 {
            return 0;
        }
        let mut word = self.bitmap[w as usize] >> (from % BITS);
        let mut len = 0u64;
        loop {
            let ones = (!word).trailing_zeros() as u64;
            len += ones;
            if ones < BITS {
                return len;
            }
            w += 1;
            if w >= self.bitmap.len() as u64 {
                return len;
            }
            word = self.bitmap[w as usize];
        }
    }

    /// Are the `n` frames starting at `from` all free? Out-of-range frames count as not free.
    fn range_free(&self, from: u64, n: u64) -> bool {
        let Some(end) = from.checked_add(n - 1) else {
            return false;
        };
        let first_w = from / BITS;
        let last_w = end / BITS;
        if last_w >= self.bitmap.len() as u64 {
            return false;
        }
        if first_w == last_w {
            let m = mask((from % BITS) as u32, ((end % BITS) + 1) as u32);
            return self.bitmap[first_w as usize] & m == m;
        }
        let head = mask((from % BITS) as u32, BITS as u32);
        if self.bitmap[first_w as usize] & head != head {
            return false;
        }
        for w in (first_w + 1)..last_w {
            if self.bitmap[w as usize] != u64::MAX {
                return false;
            }
        }
        let tail = mask(0, ((end % BITS) + 1) as u32);
        self.bitmap[last_w as usize] & tail == tail
    }

    /// Lowest frame index `>= from`, a multiple of `align`, starting a free run of `n` frames.
    fn find_run(&self, from: u64, n: u64, align: u64) -> Option<u64> {
        let mut pos = round_up(from, align);
        loop {
            let idx = self.next_free(pos)?;
            if idx % align != 0 {
                // Free, but not a legal run start: try the next aligned frame.
                pos = round_up(idx + 1, align);
                continue;
            }
            if self.range_free(idx, n) {
                return Some(idx);
            }
            // The run starting at `idx` is shorter than `n`, so no later start inside it can
            // be longer either: jump past it instead of stepping one frame at a time.
            pos = round_up(idx.saturating_add(self.run_len(idx)), align);
        }
    }
}

/// Bit mask covering bits `[from, to)` of a word, with `0 <= from <= to <= 64`.
fn mask(from: u32, to: u32) -> u64 {
    let low = if from >= BITS as u32 { 0u64 } else { u64::MAX << from };
    let high = if to >= BITS as u32 { 0u64 } else { u64::MAX << to };
    low & !high
}

/// Smallest multiple of `align` that is `>= v`.
fn round_up(v: u64, align: u64) -> u64 {
    if align <= 1 {
        return v;
    }
    v.div_ceil(align).saturating_mul(align)
}

/// Sets (`set == true`) or clears (`set == false`) every bit in the frame range `[lo, hi)`.
fn update_bits(bitmap: &mut [u64], lo: u64, hi: u64, set: bool) {
    if lo >= hi {
        return;
    }
    let first_w = lo / BITS;
    let last_w = (hi - 1) / BITS;
    let mut w = first_w;
    loop {
        // Bit range of this word covered by `[lo, hi)`, relative to the word's low bit.
        let from = if w == first_w { lo % BITS } else { 0 };
        let to = if w == last_w { (hi - w * BITS).min(BITS) } else { BITS };
        if from < to {
            let m = mask(from as u32, to as u32);
            let cell = &mut bitmap[w as usize];
            if set {
                *cell |= m;
            } else {
                *cell &= !m;
            }
        }
        if w == last_w {
            return;
        }
        w += 1;
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn single_frame_and_partial_edges() {
        // Only frame 1 is fully inside [0x1000, 0x2fff).
        let mut a = FrameAllocator::new(&[(0x1000, 0x2fff)]);
        assert_eq!(a.free_frames(), 1);
        assert_eq!(a.alloc(), Some(FRAME));
        assert_eq!(a.alloc(), None);
        a.free(FRAME, 1);
        assert_eq!(a.free_frames(), 1);
    }

    #[test]
    fn overlapping_and_unsorted_regions_are_merged() {
        // [0,8) U [2,3) U [4,12) merges into a single [0,12) range.
        let mut a = FrameAllocator::new(&[(0, 8 * FRAME), (4 * FRAME, 12 * FRAME), (2 * FRAME, 3 * FRAME)]);
        assert_eq!(a.free_frames(), 12);
        let got: Vec<u64> = std::iter::from_fn(|| a.alloc()).take(3).collect();
        assert_eq!(got, vec![0, FRAME, 2 * FRAME]);
        assert_eq!(a.free_frames(), 9);
        a.free(0, 3); // release exactly the three frames handed out above
        assert_eq!(a.free_frames(), 12);
        assert_eq!(a.alloc(), Some(0));
        assert_eq!(a.free_frames(), 11);
    }

    #[test]
    fn alloc_after_free_returns_lowest_again() {
        let mut a = FrameAllocator::new(&[(0, 16 * FRAME)]);
        for _ in 0..8 {
            assert!(a.alloc().is_some());
        }
        a.free(0, 1);
        a.free(3 * FRAME, 1);
        assert_eq!(a.alloc(), Some(0));
        assert_eq!(a.alloc(), Some(3 * FRAME));
    }

    #[test]
    fn contig_respects_alignment_and_boundaries() {
        let mut a = FrameAllocator::new(&[(0, 16 * FRAME)]);
        assert_eq!(a.alloc_contig(4, 4), Some(0));
        assert_eq!(a.alloc_contig(4, 4), Some(4 * FRAME));
        assert_eq!(a.alloc_contig(4, 4), Some(8 * FRAME));
        assert_eq!(a.alloc_contig(4, 4), Some(12 * FRAME));
        assert_eq!(a.alloc_contig(4, 4), None);
        assert_eq!(a.alloc_contig(1, 1), None);
        assert_eq!(a.free_frames(), 0);

        // Alignment pushes the search past a free-but-unaligned hole.
        let mut b = FrameAllocator::new(&[(0, 16 * FRAME)]);
        assert_eq!(b.alloc(), Some(0)); // frame 0 busy
        assert_eq!(b.alloc_contig(2, 2), Some(2 * FRAME)); // 1 is not a multiple of 2
        assert_eq!(b.alloc_contig(4, 4), Some(4 * FRAME));
        assert_eq!(b.free_frames(), 16 - 1 - 2 - 4);
    }

    #[test]
    fn contig_and_free_span_word_boundaries() {
        let mut a = FrameAllocator::new(&[(0, 200 * FRAME)]);
        // Occupy frame 0 so the 70-frame run starting at 1 crosses several bitmap words.
        assert_eq!(a.alloc(), Some(0));
        assert_eq!(a.alloc_contig(70, 1), Some(FRAME));
        assert_eq!(a.free_frames(), 200 - 71);

        a.free(FRAME, 70);
        assert_eq!(a.free_frames(), 199);
        // A 64-frame run starting at frame 1 spans words 0 and 1.
        assert_eq!(a.alloc_contig(64, 1), Some(FRAME));
        assert_eq!(a.free_frames(), 199 - 64);
        // Frames 65..199 are still free: a 135-frame run fits across two word edges.
        assert_eq!(a.alloc_contig(135, 1), Some(65 * FRAME));
        assert_eq!(a.free_frames(), 0);
        assert_eq!(a.alloc_contig(1, 1), None);
    }

    #[test]
    #[should_panic]
    fn free_unaligned_panics() {
        let mut a = FrameAllocator::new(&[(0, 16 * FRAME)]);
        a.free(FRAME + 1, 1);
    }

    #[test]
    #[should_panic]
    fn free_unusable_panics() {
        let mut a = FrameAllocator::new(&[(0x1800, 0x5000)]);
        a.free(0, 1);
    }

    #[test]
    fn large_linear_allocation_is_fast() {
        // 64 GiB == 16 Mi frames; allocating them one by one must not rescan from frame 0.
        let regions = [(0u64, 64 * 1024 * 1024 * 1024)];
        let mut a = FrameAllocator::new(&regions);
        assert_eq!(a.free_frames(), 16 * 1024 * 1024);
        let start = std::time::Instant::now();
        let mut last = None;
        while let Some(addr) = a.alloc() {
            last = Some(addr);
        }
        assert_eq!(last, Some((64 * 1024 * 1024 * 1024) - FRAME));
        assert!(start.elapsed().as_secs() < 5, "alloc too slow: {:?}", start.elapsed());
    }
}

```
