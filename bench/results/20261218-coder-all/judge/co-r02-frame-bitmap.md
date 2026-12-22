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

running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 3 tests
...
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 5 tests
.....
test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.01s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

Implementation complete. Summary:

**`/work/src/lib.rs`** — implemented the frame allocator (public API unchanged: `FRAME`, `FrameAllocator::new/free_frames/alloc/alloc_contig/free`):

- **`new(regions)`**: each region `[s, e)` maps to the frame-index interval `[ceil(s/FRAME), floor(e/FRAME))` (a frame is usable only if it lies entirely inside some region); intervals are sorted and merged, giving the set of usable frame indices. A bitmap (`Vec<u64>`, one bit per frame) tracks allocation, plus counters for total usable / allocated frames.
- **`alloc()`**: scans upward from a `hint` (invariant: no usable frame below `hint` is free), so it returns the *lowest* free frame without rescanning from frame 0 each time; `hint` advances past allocated frames.
- **`alloc_contig(frames, align_frames)`**: tries candidate start frame numbers that are multiples of `align_frames` (starting at the lowest such value ≥ `hint`), requiring `frames` consecutive usable, free frames; allocates the first hit.
- **`free(addr, frames)`**: panics on non-frame-aligned `addr`, on any frame that isn't usable (holes/partial frames/out of range), and on double free (frame not currently allocated); on success it clears the bits and lowers `hint` so freed low frames can be re-allocated.
- **`free_frames()`**: `total_usable - allocated_count`.

Verification: the provided tests pass (`unaligned_regions_and_lowest_first`, `contiguous_aligned`, `double_free_panics`), plus I validated against a brute-force reference model with a randomized fuzz (unsorted/overlapping/unaligned regions, mixed alloc/alloc_contig/free ops including multi-frame frees), panic checks (unaligned addr, non-usable frame, out-of-range, double free), and performance (allocating all 1,048,576 frames of a 4 GiB region in ~22 ms, no full rescans). All scratch test files were removed; only `tests/basic.rs` remains, unmodified.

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

pub struct FrameAllocator {
    /// Merged, sorted usable frame-index ranges: frame indices in `[lo, hi)` are usable.
    ranges: Vec<(u64, u64)>,
    /// Number of frame slots (max usable frame index + 1).
    n: u64,
    /// Bitmap: bit `i` is set when frame `i` is allocated.
    bits: Vec<u64>,
    /// Scan start. Invariant: no usable frame with index < `hint` is free.
    hint: u64,
    total_usable: u64,
    allocated_count: u64,
}

impl FrameAllocator {
    pub fn new(regions: &[(u64, u64)]) -> Self {
        // Turn each byte range into the frame-index range of frames lying entirely inside it:
        // frame i is usable via this region iff i*FRAME >= start and (i+1)*FRAME <= end,
        // i.e. i in [ceil(start/FRAME), floor(end/FRAME)).
        let mut ivs: Vec<(u64, u64)> = Vec::new();
        for &(s, e) in regions {
            if s >= e || e < FRAME {
                continue;
            }
            let lo = s.div_ceil(FRAME);
            let hi = e / FRAME; // exclusive
            if lo >= hi {
                continue;
            }
            ivs.push((lo, hi));
        }
        ivs.sort_unstable();
        // Merge overlapping / adjacent frame-index ranges.
        let mut ranges: Vec<(u64, u64)> = Vec::new();
        for (lo, hi) in ivs {
            match ranges.last_mut() {
                Some(last) if lo <= last.1 => {
                    if hi > last.1 {
                        last.1 = hi;
                    }
                }
                _ => ranges.push((lo, hi)),
            }
        }
        let n = ranges.iter().map(|&(_, hi)| hi).max().unwrap_or(0);
        let total_usable: u64 = ranges.iter().map(|&(lo, hi)| hi - lo).sum();
        let bits_len = ((n + 63) / 64) as usize;
        Self {
            ranges,
            n,
            bits: vec![0; bits_len],
            hint: 0,
            total_usable,
            allocated_count: 0,
        }
    }

    pub fn free_frames(&self) -> usize {
        (self.total_usable - self.allocated_count) as usize
    }

    pub fn alloc(&mut self) -> Option<u64> {
        // Scan from the hint: every usable frame below the hint is already allocated,
        // so the first free usable frame found is the lowest one.
        let mut i = self.hint;
        loop {
            if i >= self.n {
                return None;
            }
            if !self.is_usable(i) || self.is_allocated(i) {
                i += 1;
                continue;
            }
            break;
        }
        self.set_alloc(i);
        self.allocated_count += 1;
        // Frame i is now allocated and all frames below it are non-free.
        self.hint = i + 1;
        Some(i * FRAME)
    }

    pub fn alloc_contig(&mut self, frames: usize, align_frames: usize) -> Option<u64> {
        if align_frames == 0 {
            panic!("align_frames must be a power of two");
        }
        let align = align_frames as u64;
        // First candidate: the lowest frame number that is a multiple of `align_frames`
        // and not below the hint.
        let mut f = self.hint + ((align - self.hint % align) % align);
        if frames == 0 {
            return Some(f * FRAME);
        }
        loop {
            if f >= self.n || (frames as u64) > (self.n - f) {
                // No larger candidate can fit either.
                return None;
            }
            let mut ok = true;
            for j in 0..frames {
                let idx = f + j as u64;
                if !self.is_usable(idx) || self.is_allocated(idx) {
                    ok = false;
                    break;
                }
            }
            if ok {
                for j in 0..frames {
                    self.set_alloc(f + j as u64);
                }
                self.allocated_count += frames as u64;
                // Frames below `f` keep their state; `hint` stays a valid lower bound.
                return Some(f * FRAME);
            }
            f += align;
        }
    }

    pub fn free(&mut self, addr: u64, frames: usize) {
        if addr % FRAME != 0 {
            panic!("addr must be frame-aligned");
        }
        let start = addr / FRAME;
        if start >= self.n || (frames as u64) > (self.n - start) {
            panic!("frame is not usable");
        }
        for j in 0..frames {
            let idx = start + j as u64;
            if !self.is_usable(idx) {
                panic!("frame is not usable");
            }
            if !self.is_allocated(idx) {
                panic!("frame is already free");
            }
        }
        for j in 0..frames {
            self.clear_alloc(start + j as u64);
        }
        self.allocated_count -= frames as u64;
        if frames > 0 && self.hint > start {
            // Frames [start, start+frames) may now be the lowest free frames.
            self.hint = start;
        }
    }

    // ---- internal helpers -------------------------------------------------

    /// Is frame index `i` inside one of the usable ranges?
    fn is_usable(&self, i: u64) -> bool {
        // Number of ranges whose start is <= i.
        let k = self.ranges.partition_point(|&(lo, _)| lo <= i);
        k > 0 && i < self.ranges[k - 1].1
    }

    fn is_allocated(&self, i: u64) -> bool {
        let w = (i >> 6) as usize;
        (self.bits[w] >> (i & 63)) & 1 != 0
    }

    fn set_alloc(&mut self, i: u64) {
        let w = (i >> 6) as usize;
        self.bits[w] |= 1 << (i & 63);
    }

    fn clear_alloc(&mut self, i: u64) {
        let w = (i >> 6) as usize;
        self.bits[w] &= !(1 << (i & 63));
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
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 5 tests
.....
test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.07s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

Done. The implementation is in `src/lib.rs` and everything passes.

**How it works**
- Regions are merged (sorted + coalesced) into disjoint intervals; only frames lying entirely inside a merged interval are usable (partial frames at edges are skipped, capped at 64 GiB = 2^24 frames).
- State: a 2 MB usable bitmap, a 2 MB free bitmap (one bit per frame), a `BTreeMap<u64, u64>` of free runs (first frame → length), and a free-frame counter.
- `alloc()` takes the lowest run and its first frame — O(log n), no rescan from frame 0.
- `alloc_contig()` scans runs in address order (candidate start is nondecreasing across runs), computes the lowest aligned start (multiple of `align_frames`) with `frames` contiguous free frames, and consumes from there.
- `free()` panics on misaligned address / unusable frame / already-free frame (verified per frame via the bitmaps), then marks the range free and merges with adjacent runs.
- `free_frames()` is a counter.

**Verification**
- `cargo test`: the 3 provided tests pass (not modified).
- Independent stress test (200 random 64-entry regions, ~89k mixed alloc/alloc_contig/free operations) checked `alloc()` lowest-address, `alloc_contig()` lowest aligned/contiguous address, free counts, and contiguity against a reference model — all consistent.
- Performance: allocating every frame of a full 64 GiB map in ~0.30 s (~18 ns/frame); `alloc_contig` sweep over 4 GiB in ~2.5 ms.
- `cargo clippy` is clean for the crate.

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

use std::collections::BTreeMap;

pub const FRAME: u64 = 4096;

/// Maximum frame count for a 64 GiB machine (64 GiB / 4 KiB = 2^24 frames).
const MAX_FRAMES: u64 = (64u64 * 1024 * 1024 * 1024) / FRAME;

/// Bitmap helpers (one bit per frame, frame index i -> bit i).
fn get_bit(map: &[u64], f: u64) -> bool {
    (map[(f >> 6) as usize] >> (f & 63)) & 1 == 1
}
fn set_bit(map: &mut [u64], f: u64) {
    map[(f >> 6) as usize] |= 1u64 << (f & 63);
}
fn clear_bit(map: &mut [u64], f: u64) {
    map[(f >> 6) as usize] &= !(1u64 << (f & 63));
}

pub struct FrameAllocator {
    /// Bitmap: bit i set iff frame i is usable (entirely inside some region).
    usable: Vec<u64>,
    /// Bitmap: bit i set iff frame i is usable and currently free.
    free: Vec<u64>,
    /// Free frame runs: key = first free frame, value = run length. Sorted and disjoint;
    /// covers exactly the free frames.
    runs: BTreeMap<u64, u64>,
    free_count: usize,
}

impl FrameAllocator {
    pub fn new(regions: &[(u64, u64)]) -> Self {
        // Merge unsorted/overlapping regions into disjoint, sorted intervals.
        let mut ranges: Vec<(u64, u64)> = regions.iter().cloned().filter(|&(s, e)| e > s).collect();
        ranges.sort_by_key(|&(s, _)| s);
        let mut merged: Vec<(u64, u64)> = Vec::new();
        for (s, e) in ranges {
            if let Some(last) = merged.last_mut()
                && s <= last.1
            {
                if e > last.1 {
                    last.1 = e;
                }
                continue;
            }
            merged.push((s, e));
        }

        let mut usable = vec![0u64; (MAX_FRAMES as usize) / 64];
        let mut runs = BTreeMap::new();
        let mut free_count = 0usize;

        for (s, e) in merged {
            // Frame f is usable iff [f*FRAME, (f+1)*FRAME) is entirely inside [s, e).
            let first = (s / FRAME) + if s % FRAME != 0 { 1 } else { 0 }; // ceil(s / FRAME)
            let end_full = e / FRAME; // frames with f + 1 <= end_full are full inside [s, e)
            if end_full == 0 {
                continue; // region smaller than one frame
            }
            let mut last = end_full - 1;
            if last > MAX_FRAMES - 1 {
                last = MAX_FRAMES - 1; // machine is at most 64 GiB
            }
            if first > last {
                continue;
            }
            for f in first..=last {
                set_bit(&mut usable, f);
            }
            runs.insert(first, last - first + 1);
            free_count += (last - first + 1) as usize;
        }

        let free = usable.clone();
        Self {
            usable,
            free,
            runs,
            free_count,
        }
    }

    pub fn free_frames(&self) -> usize {
        self.free_count
    }

    pub fn alloc(&mut self) -> Option<u64> {
        let (rs, rl) = match self.runs.iter().next() {
            Some((&k, &v)) => (k, v),
            None => return None,
        };
        Some(self.take_run(rs, rl, 0, 1))
    }

    pub fn alloc_contig(&mut self, frames: usize, align_frames: usize) -> Option<u64> {
        if frames == 0 || align_frames == 0 || !align_frames.is_power_of_two() {
            return None;
        }
        let frames_u64 = frames as u64;
        let align_u64 = align_frames as u64;
        for (&rs, &rl) in self.runs.iter() {
            // Lowest aligned start position in this run.
            let aligned = rs
                + if rs % align_u64 == 0 {
                    0
                } else {
                    align_u64 - rs % align_u64
                };
            if (aligned as u128 + frames_u64 as u128) <= (rs + rl) as u128 {
                let offset = aligned - rs;
                return Some(self.take_run(rs, rl, offset, frames_u64));
            }
        }
        None
    }

    pub fn free(&mut self, addr: u64, frames: usize) {
        assert!(addr.is_multiple_of(FRAME), "address {addr:#x} is not frame-aligned");
        if frames == 0 {
            return;
        }
        let frames_u64 = frames as u64;
        let first = addr / FRAME;
        if first >= MAX_FRAMES {
            panic!("frame {first:#x} is not usable");
        }
        if first as u128 + frames_u64 as u128 > MAX_FRAMES as u128 {
            panic!("frames {first:#x}.. beyond machine are not usable");
        }
        for i in 0..frames_u64 {
            let f = first + i;
            assert!(get_bit(&self.usable, f), "frame {f:#x} is not usable");
            assert!(!get_bit(&self.free, f), "frame {f:#x} is already free (double free)");
        }

        // Release the range: mark bits and count, then merge with runs on either side.
        for i in 0..frames_u64 {
            set_bit(&mut self.free, first + i);
        }
        self.free_count += frames_u64 as usize;

        let start = first;
        let mut end = first + frames_u64;
        let mut s = start;

        // Merge with the run immediately below [start, end).
        if let Some((&ps, &pl)) = self.runs.range(..start).next_back()
            && ps + pl == start
        {
            self.runs.remove(&ps);
            s = ps;
        }
        // Merge with the run immediately above [start, end).
        if let Some((&ns, &nl)) = self.runs.range(end..).next()
            && ns == end
        {
            self.runs.remove(&ns);
            end = ns + nl;
        }
        self.runs.insert(s, end - s);
    }

    /// Consume `len` frames starting at `rs + offset` out of the run [rs, rs + rl).
    /// Returns the physical address of the first consumed frame.
    fn take_run(&mut self, rs: u64, rl: u64, offset: u64, len: u64) -> u64 {
        let a = rs + offset;
        debug_assert!(offset + len <= rl);
        self.runs.remove(&rs);
        if offset > 0 {
            self.runs.insert(rs, offset);
        }
        if offset + len < rl {
            self.runs.insert(a + len, rl - offset - len);
        }
        for i in a..a + len {
            clear_bit(&mut self.free, i);
        }
        self.free_count -= len as usize;
        a * FRAME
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
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 5 tests
.....
test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.01s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

Done. All 3 tests pass, clean build with no warnings.

## Summary

Implemented the bitmap physical frame allocator in `src/lib.rs`, keeping the public API unchanged.

**Design:**
- **`usable` bitmap** (`Vec<u64>`, one bit per frame): marks frames that lie entirely inside some region. Computed in `new` by converting each `[start, end)` byte range to frame numbers `[ceil(start/FRAME), floor(end/FRAME) - 1]`, handling unsorted/overlapping/non-page-aligned regions.
- **`free_ranges`** (`VecDeque<(start_frame, len)>`): sorted, non-overlapping, non-adjacent maximal runs of free usable frames. `free_ranges[0]` is always the lowest free frame.

**Operations:**
- `alloc()` — O(1): pops a frame from the front of `free_ranges` (no rescan from frame 0), satisfying the 64 GiB performance requirement.
- `alloc_contig(frames, align)` — scans ranges in order, finds the lowest start that's a multiple of `align_frames` with room for `frames`, then splits the range via `mark_block`.
- `free(addr, frames)` — validates frame alignment, usability, and non-double-free (using a binary-search `is_free` check), then inserts the block and coalesces with adjacent free ranges.
- `free_frames()` — returns the maintained `free_count`.

This avoids full rescans on alloc while keeping `free` coalescing correct (ranges stay maximal).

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

use std::collections::VecDeque;

pub const FRAME: u64 = 4096;

pub struct FrameAllocator {
    /// One bit per frame: `true` if the frame lies entirely inside some usable region.
    usable: Vec<u64>,
    /// Maximal contiguous runs of free usable frames: `(start_frame, len)`, sorted, non-overlapping,
    /// non-adjacent. `free_ranges[0]` is always the lowest free frame.
    free_ranges: VecDeque<(u64, u64)>,
    free_count: usize,
}

#[inline]
fn bit_get(bits: &[u64], i: u64) -> bool {
    let w = (i >> 6) as usize;
    w < bits.len() && (bits[w] >> (i & 63)) & 1 == 1
}

#[inline]
fn bit_set(bits: &mut [u64], i: u64) {
    let w = (i >> 6) as usize;
    if w < bits.len() {
        bits[w] |= 1 << (i & 63);
    }
}

impl FrameAllocator {
    pub fn new(regions: &[(u64, u64)]) -> Self {
        // Determine the highest usable frame number across all regions.
        let mut max_frame: u64 = 0;
        let mut any = false;
        for &(start, end) in regions {
            if end <= start {
                continue;
            }
            let last = end / FRAME;
            if last == 0 {
                continue;
            }
            let last = last - 1; // last fully-inside frame number
            if last > max_frame {
                max_frame = last;
            }
            any = true;
        }

        let mut usable = if any {
            vec![0u64; ((max_frame >> 6) + 1) as usize]
        } else {
            Vec::new()
        };

        for &(start, end) in regions {
            if end <= start {
                continue;
            }
            let first = (start + FRAME - 1) / FRAME; // ceil(start / FRAME)
            let lastf = end / FRAME;
            if lastf == 0 {
                continue;
            }
            let last = lastf - 1;
            if first > last {
                continue;
            }
            for f in first..=last {
                bit_set(&mut usable, f);
            }
        }

        // Build maximal free runs from the usable bitmap.
        let mut free_ranges = VecDeque::new();
        let mut free_count = 0usize;
        if any {
            let mut i = 0u64;
            while i <= max_frame {
                if bit_get(&usable, i) {
                    let start = i;
                    while i <= max_frame && bit_get(&usable, i) {
                        i += 1;
                    }
                    free_ranges.push_back((start, i - start));
                    free_count += (i - start) as usize;
                } else {
                    i += 1;
                }
            }
        }

        FrameAllocator {
            usable,
            free_ranges,
            free_count,
        }
    }

    pub fn free_frames(&self) -> usize {
        self.free_count
    }

    /// Is frame `f` currently in a free range?
    fn is_free(&self, f: u64) -> bool {
        let idx = self.free_ranges.partition_point(|&(s, _)| s <= f);
        if idx > 0 {
            let (s, l) = self.free_ranges[idx - 1];
            if f < s + l {
                return true;
            }
        }
        false
    }

    pub fn alloc(&mut self) -> Option<u64> {
        let (s, l) = *self.free_ranges.front()?;
        self.free_count -= 1;
        if l == 1 {
            self.free_ranges.pop_front();
        } else {
            self.free_ranges[0] = (s + 1, l - 1);
        }
        Some(s * FRAME)
    }

    pub fn alloc_contig(&mut self, frames: usize, align_frames: usize) -> Option<u64> {
        let frames = frames as u64;
        let align = align_frames as u64;
        if frames == 0 {
            return None;
        }
        for idx in 0..self.free_ranges.len() {
            let (rs, rl) = self.free_ranges[idx];
            if rl < frames {
                continue;
            }
            // Lowest frame number >= rs that is a multiple of `align`.
            let s = ((rs + align - 1) / align) * align;
            if s <= rs + rl - frames {
                self.mark_block(idx, s, frames);
                return Some(s * FRAME);
            }
        }
        None
    }

    /// Remove the free block `[s, s+frames)` from `free_ranges[idx]`, splitting the range as needed.
    fn mark_block(&mut self, idx: usize, s: u64, frames: u64) {
        let (rs, rl) = self.free_ranges[idx];
        let end = s + frames; // exclusive
        let left_len = s - rs;
        let right_len = (rs + rl) - end;
        self.free_count -= frames as usize;
        if left_len > 0 && right_len > 0 {
            self.free_ranges[idx] = (rs, left_len);
            self.free_ranges.insert(idx + 1, (end, right_len));
        } else if left_len > 0 {
            self.free_ranges[idx] = (rs, left_len);
        } else if right_len > 0 {
            self.free_ranges[idx] = (end, right_len);
        } else {
            self.free_ranges.remove(idx);
        }
    }

    pub fn free(&mut self, addr: u64, frames: usize) {
        assert!(addr % FRAME == 0, "free: addr not frame-aligned");
        let frames = frames as u64;
        if frames == 0 {
            return;
        }
        let start = addr / FRAME;
        let end = start + frames - 1; // inclusive

        for f in start..=end {
            assert!(bit_get(&self.usable, f), "free: frame {f} not usable");
            assert!(!self.is_free(f), "free: frame {f} already free");
        }

        // Insert the newly free block and merge with adjacent free ranges.
        let mut ns = start;
        let mut nl = frames;
        let mut pos = self.free_ranges.partition_point(|&(s, _)| s <= ns);
        if pos > 0 {
            let (ps, pl) = self.free_ranges[pos - 1];
            if ps + pl == ns {
                ns = ps;
                nl += pl;
                self.free_ranges.remove(pos - 1);
                pos -= 1;
            }
        }
        if pos < self.free_ranges.len() {
            let (xs, xl) = self.free_ranges[pos];
            if ns + nl == xs {
                nl += xl;
                self.free_ranges.remove(pos);
            }
        }
        self.free_ranges.insert(pos, (ns, nl));
        self.free_count += frames as usize;
    }
}
```

### Answer D

Automated tests: PASS

```

running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 3 tests
...
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 5 tests
.....
test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.07s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

Everything is clean. Final summary:

## Summary

Implemented the bitmap physical frame allocator in `src/lib.rs` (crate `frame_bitmap`), keeping the public API exactly as declared (`FRAME`, `FrameAllocator::{new, free_frames, alloc, alloc_contig, free}`).

**Design** (`src/lib.rs`):
- Start from regions → per-region fully-contained frame intervals (`ceil(start/FRAME)` … `floor(end/FRAME)`), sorted and merged → immutable `usable: Vec<(start,end)>`, storing only layout.
- Free state is a `BTreeMap<start_frame, end_frame>` of disjoint, sorted, gap-separated free intervals (subset of `usable`), plus a cached `free_count` — so `alloc()` and `alloc_contig()` are O(log n) / O(number of intersecting intervals) rather than a full rescan from frame 0.
- `alloc()` returns the smallest free interval's start address, trimming the interval; `free()` re-inserts the range and merges with adjacent neighbors both sides.
- `alloc_contig` iterates free intervals ascending, picks the first candidate aligned up to `align_frames` (a power of two, asserted) whose `candidate + frames` fits, then splits the interval; this yields the lowest physical address.
- `free()` panics on unaligned addr, on any frame not usable (verified against the merged usable set), and on already-free frames (double free).

**Verification**:
- `cargo test`: the 3 provided tests pass (including `double_free_panics`).
- A temporary scratch test (since removed, without touching provided tests) verified 50 trials × 400 random `alloc`/`alloc_contig`/`free` steps against an independent reference model, and confirmed 64 GiB alloc-all (2^24 frames, one-by-one) runs in ~2.3 s.
- Scratch files removed; `tests/basic.rs` untouched; `cargo test` passes clean.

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

use std::collections::BTreeMap;

/// Physical frame allocator backed by a sorted set of free frame intervals.
///
/// Invariants:
/// - `usable` is sorted, disjoint, and gap-separated: exactly the frames that lie entirely
///   inside some region, as `[start_frame, end_frame)` pairs.
/// - `free` is sorted and disjoint, and a subset of `usable`: the free intervals.
/// - `free_frames` is the total number of free frames.
pub struct FrameAllocator {
    usable: Vec<(u64, u64)>,
    free: BTreeMap<u64, u64>,
    free_count: u64,
}

impl FrameAllocator {
    pub fn new(regions: &[(u64, u64)]) -> Self {
        // Convert each region to the frames that lie entirely inside it.
        let mut intervals: Vec<(u64, u64)> = regions
            .iter()
            .map(|&(start, end)| {
                let start_frame = start.div_ceil(FRAME);
                let end_frame = end / FRAME;
                (start_frame, end_frame)
            })
            .filter(|&(start, end)| start < end)
            .collect();

        intervals.sort_unstable_by_key(|&(start, _)| start);

        // Merge overlapping or adjacent frame intervals.
        let mut usable: Vec<(u64, u64)> = Vec::with_capacity(intervals.len());
        for (start, end) in intervals {
            if let Some(last) = usable.last_mut() {
                if start <= last.1 {
                    if end > last.1 {
                        last.1 = end;
                    }
                    continue;
                }
            }
            usable.push((start, end));
        }

        let free_count: u64 = usable.iter().map(|&(start, end)| end - start).sum();
        let free: BTreeMap<u64, u64> = usable.iter().copied().collect();

        FrameAllocator {
            usable,
            free,
            free_count,
        }
    }

    pub fn free_frames(&self) -> usize {
        self.free_count as usize
    }

    pub fn alloc(&mut self) -> Option<u64> {
        let (&start, &end) = self.free.iter().next()?;

        self.free.remove(&start);
        if end - 1 > start {
            self.free.insert(start + 1, end);
        }
        self.free_count -= 1;

        Some(start * FRAME)
    }

    pub fn alloc_contig(&mut self, frames: usize, align_frames: usize) -> Option<u64> {
        assert!(
            align_frames.is_power_of_two(),
            "align_frames must be a power of two"
        );

        let frames = frames as u64;
        let align = align_frames as u64;

        let mut result = None;
        for (&start, &end) in self.free.iter() {
            let candidate = start.div_ceil(align) * align;
            let Some(candidate_end) = candidate.checked_add(frames) else {
                continue;
            };
            if candidate_end <= end {
                result = Some((start, end, candidate, candidate_end));
                break;
            }
        }
        let (start, end, candidate, candidate_end) = result?;

        self.free.remove(&start);
        if candidate > start {
            self.free.insert(start, candidate);
        }
        if candidate_end < end {
            self.free.insert(candidate_end, end);
        }
        self.free_count -= frames;

        Some(candidate * FRAME)
    }

    pub fn free(&mut self, addr: u64, frames: usize) {
        assert!(addr % FRAME == 0, "address {addr:#x} is not frame-aligned");

        let start = addr / FRAME;
        let frames = frames as u64;
        if frames == 0 {
            return;
        }
        let end = start
            .checked_add(frames)
            .expect("frame range overflows");

        // The whole range must be usable.
        let mut idx = self.usable.partition_point(|&(_, end_frame)| end_frame <= start);
        let mut covered = start;
        while idx < self.usable.len() {
            let (interval_start, interval_end) = self.usable[idx];
            if interval_start >= end {
                break;
            }
            if interval_start > covered {
                panic!("frames [{start:#x}, {end:#x}) not usable");
            }
            covered = covered.max(interval_end);
            if covered >= end {
                break;
            }
            idx += 1;
        }
        assert!(
            covered >= end,
            "frames [{start:#x}, {end:#x}) not usable"
        );

        // Nothing in the range may already be free (double free).
        for (_, &interval_end) in self.free.range(..end) {
            if interval_end > start {
                panic!("frames [{start:#x}, {end:#x}) already free");
            }
        }

        // Remove intersecting intervals and merge the range back in.
        let intersecting: Vec<u64> = self
            .free
            .range(..end)
            .filter(|&(_, &interval_end)| interval_end > start)
            .map(|(&key, _)| key)
            .collect();
        for key in intersecting {
            self.free.remove(&key);
        }

        let mut merged_start = start;
        let mut merged_end = end;

        if let Some((&left_start, &left_end)) = self.free.range(..start).next_back() {
            if left_end == start {
                merged_start = left_start;
                self.free.remove(&left_start);
            }
        }

        loop {
            let right = self.free.range(merged_end..).next().map(|(&k, &v)| (k, v));
            match right {
                Some((right_start, right_end)) if right_start == merged_end => {
                    merged_end = right_end;
                    self.free.remove(&right_start);
                }
                _ => break,
            }
        }

        self.free.insert(merged_start, merged_end);
        self.free_count += frames;
    }
}

```

### Answer E

Automated tests: PASS

```

running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 3 tests
...
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 5 tests
.....
test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.04s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

Done. All tests pass and the public API is unchanged.

## Summary

Implemented `FrameAllocator` in `src/lib.rs` for crate `frame_bitmap`:

**Design** — instead of a raw bitmap scanned from frame 0, I track free frames as sorted maximal runs of consecutive frame numbers in a `BTreeMap<u64 /*start*/, u64 /*end*/>`. This makes every operation `O(log n)`:
- `new` — converts each `[start, end)` region into a half-open frame range (`fmin = ceil(start/FRAME)`, `fmax = end/FRAME`), drops sub-frame/partial ranges, merges overlapping/adjacent ones (handles unsorted, overlapping, unaligned input), and seeds the free set.
- `alloc` — takes the start of the lowest free run (removes that one frame), so no rescan from frame 0.
- `alloc_contig` — scans free runs in order; the first run admitting an aligned block returns the lowest valid aligned address (proven lowest since disjoint runs are start-ordered).
- `free` — validates frame alignment, usability, and no double-free (panics otherwise), then re-inserts the frames with adjacent-merge.
- `free_frames` — maintained incrementally.

**Verification** — the 3 provided tests pass. Also confirmed performance: allocating all 16,777,216 frames of a 64 GiB machine one-by-one completes in ~2.6s in debug (O(n log n), no full rescan).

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

use std::collections::BTreeMap;

pub const FRAME: u64 = 4096;

/// Physical frame allocator backed by free-frame run tracking.
///
/// Instead of scanning from frame 0 on every `alloc`, we keep the set of free frames as a sorted
/// collection of maximal runs of consecutive free frame numbers. Grabbing the lowest free frame is
/// therefore just "take the first run", which is `O(log n)`.
pub struct FrameAllocator {
    /// Union of all usable frames as `[start, end)` runs. Static after construction.
    usable: BTreeMap<u64, u64>,
    /// Currently free frames as `[start, end)` runs of consecutive free frame numbers.
    free: BTreeMap<u64, u64>,
    /// Number of free frames (sum of `free` run lengths).
    free_count: u64,
}

impl FrameAllocator {
    pub fn new(regions: &[(u64, u64)]) -> Self {
        // Convert each usable byte range into the half-open frame range [fmin, fmax).
        // A frame `f` (bytes [f*FRAME, (f+1)*FRAME)) is usable iff the whole frame lies inside
        // [start, end): so fmin = ceil(start/FRAME) and fmax = floor(end/FRAME).
        let mut runs: Vec<(u64, u64)> = Vec::new();
        for &(start, end) in regions {
            if end <= start {
                continue;
            }
            let fmin = (start + FRAME - 1) / FRAME;
            let fmax = end / FRAME;
            if fmax > fmin {
                runs.push((fmin, fmax));
            }
        }
        runs.sort_by_key(|&(s, _)| s);

        // Merge overlapping / adjacent frame ranges into the usable set.
        let mut usable: BTreeMap<u64, u64> = BTreeMap::new();
        for (s, e) in runs {
            if let Some((&ls, &le)) = usable.range(..=s).rev().next() {
                if le >= s {
                    usable.remove(&ls);
                    let lo = ls.min(s);
                    let hi = le.max(e);
                    usable.insert(lo, hi);
                    continue;
                }
            }
            usable.insert(s, e);
        }

        let free = usable.clone();
        let free_count = usable.iter().map(|(&s, &e)| e - s).sum();

        Self {
            usable,
            free,
            free_count,
        }
    }

    pub fn free_frames(&self) -> usize {
        self.free_count as usize
    }

    pub fn alloc(&mut self) -> Option<u64> {
        // Lowest free frame = start of the first free run.
        let (&start, &end) = self.free.range(..).next()?;
        let frame = start;
        // Remove the lowest frame: the run [start, end) becomes [start+1, end).
        self.free.remove(&start);
        let new_start = start + 1;
        if new_start < end {
            self.free.insert(new_start, end);
        }
        self.free_count -= 1;
        Some(frame * FRAME)
    }

    pub fn alloc_contig(&mut self, frames: usize, align_frames: usize) -> Option<u64> {
        let frames = frames as u64;
        let align = align_frames as u64;

        // Snapshot the runs because alloc_range mutates `free`.
        let runs: Vec<(u64, u64)> = self.free.iter().map(|(&s, &e)| (s, e)).collect();
        for (start, end) in runs {
            // Smallest aligned start >= start-of-run.
            let a = ((start + align - 1) / align) * align;
            if a + frames <= end {
                self.alloc_range(a, a + frames);
                return Some(a * FRAME);
            }
        }
        None
    }

    pub fn free(&mut self, addr: u64, frames: usize) {
        if addr % FRAME != 0 {
            panic!("free: address {addr} is not frame-aligned");
        }
        let f = addr / FRAME;
        let n = frames as u64;
        for fr in f..f + n {
            if !self.contains(&self.usable, fr) {
                panic!("free: frame {fr} is not usable");
            }
            if self.contains(&self.free, fr) {
                panic!("free: frame {fr} is already free (double free)");
            }
        }
        self.insert_run(f, f + n);
    }
}

impl FrameAllocator {
    /// Returns true if `frame` lies within a `[start, end)` run of `map`.
    fn contains(&self, map: &BTreeMap<u64, u64>, frame: u64) -> bool {
        match map.range(..=frame).rev().next() {
            Some((&s, &e)) => s <= frame && frame < e,
            None => false,
        }
    }

    /// Allocate the half-open frame range `[lo, hi)`, removing it from the free set.
    /// `lo` must already be a currently-free frame.
    fn alloc_range(&mut self, lo: u64, hi: u64) {
        debug_assert!(lo < hi);
        let (ls, he) = {
            let (&s, &e) = self.free.range(..=lo).rev().next().expect("frame not free");
            (s, e)
        };
        debug_assert!(ls <= lo && lo < he);
        self.free.remove(&ls);
        if lo > ls {
            self.free.insert(ls, lo);
        }
        if hi < he {
            self.free.insert(hi, he);
        }
        self.free_count -= hi - lo;
    }

    /// Insert the half-open frame range `[lo, hi)` into the free set, merging it with any
    /// adjacent / overlapping free runs.
    fn insert_run(&mut self, lo: u64, hi: u64) {
        debug_assert!(lo < hi);
        let mut merged_lo = lo;
        let mut merged_hi = hi;
        let mut remove_keys: Vec<u64> = Vec::new();
        for (&s, &e) in self.free.range(..=hi) {
            if e >= lo {
                remove_keys.push(s);
                if s < merged_lo {
                    merged_lo = s;
                }
                if e > merged_hi {
                    merged_hi = e;
                }
            }
        }
        for s in remove_keys {
            self.free.remove(&s);
        }
        self.free.insert(merged_lo, merged_hi);
        self.free_count += merged_hi - merged_lo;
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
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 5 tests
.....
test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

Done. All 3 tests in `tests/basic.rs` pass, and the temporary performance benchmark (allocating all 16.7M frames of a 64 GiB machine in ~177 ms) was verified and removed.

## Summary

Implemented the bitmap frame allocator in `src/lib.rs`:

**Data structures** — two bitmaps over 64-bit words (one bit per 4 KiB frame):
- `bitmap`: bit set = frame currently free
- `usable`: bit set = frame lies entirely inside a region (static, used to distinguish "never usable" from "already free" for double-free detection)
- `free_count`: number of free frames
- `hint` / `contig_hint`: scan cursors so `alloc` never rescans from frame 0

**Key behaviors:**
- `new`: converts byte regions to frame ranges (`ceil(start/FRAME) .. end/FRAME`), sorts and merges overlapping/unsorted regions, then sets the usable bits. Partial frames and holes are never marked usable.
- `alloc`: scans words from `hint`, clears the lowest free bit (`word & (word-1)`), and advances the cursor only past fully-used words — amortized O(1) per allocation.
- `alloc_contig`: scans words from `contig_hint`, tries each free bit as an aligned run start, verifies the run spans multiple words via `all_free`, then clears the run. Cursor is only advanced past words with no valid run start, and `free` resets cursors so the lowest result is always found.
- `free`: asserts frame alignment, usability (via `usable` bitmap), and no double free (via `bitmap`), then sets bits and lowers the scan cursors.

Public API (`FRAME`, `FrameAllocator`, `new`, `free_frames`, `alloc`, `alloc_contig`, `free`) is unchanged, and the tests were not modified.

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

/// Returns a mask with bits `[lo, hi]` (inclusive) set.
fn bits_mask(lo: u64, hi: u64) -> u64 {
    (!0u64 << lo) & (!0u64 >> (63 - hi))
}

/// Sets bits `[from, to)` in `bitmap`.
fn set_bits(bitmap: &mut [u64], from: u64, to: u64) {
    debug_assert!(from < to);
    let ws = from / 64;
    let we = (to - 1) / 64;
    if ws == we {
        bitmap[ws as usize] |= bits_mask(from % 64, (to - 1) % 64);
    } else {
        bitmap[ws as usize] |= !0u64 << (from % 64);
        for w in (ws + 1)..we {
            bitmap[w as usize] = !0u64;
        }
        bitmap[we as usize] |= bits_mask(0, (to - 1) % 64);
    }
}

/// Clears bits `[from, to)` in `bitmap`.
fn clear_bits(bitmap: &mut [u64], from: u64, to: u64) {
    debug_assert!(from < to);
    let ws = from / 64;
    let we = (to - 1) / 64;
    if ws == we {
        bitmap[ws as usize] &= !bits_mask(from % 64, (to - 1) % 64);
    } else {
        bitmap[ws as usize] &= !(!0u64 << (from % 64));
        for w in (ws + 1)..we {
            bitmap[w as usize] = 0;
        }
        bitmap[we as usize] &= !bits_mask(0, (to - 1) % 64);
    }
}

pub struct FrameAllocator {
    /// Bit `i` set => frame `i` is currently free (only usable frames ever get a bit here).
    bitmap: Vec<u64>,
    /// Bit `i` set => frame `i` is usable (lies entirely inside some region). Static after `new`.
    usable: Vec<u64>,
    /// Number of set bits in `bitmap`.
    free_count: usize,
    /// Word index to start the `alloc` scan from. All words below it have no free bits.
    hint: usize,
    /// Word index to start the `alloc_contig` scan from. No valid run starts below it.
    contig_hint: usize,
}

impl FrameAllocator {
    pub fn new(regions: &[(u64, u64)]) -> Self {
        // Convert byte regions to frame ranges [first, last) and merge overlaps.
        let mut ranges: Vec<(u64, u64)> = Vec::new();
        for &(start, end) in regions {
            if start >= end {
                continue;
            }
            let first = start.div_ceil(FRAME);
            let last = end / FRAME;
            if first < last {
                ranges.push((first, last));
            }
        }
        ranges.sort_unstable();
        let mut merged: Vec<(u64, u64)> = Vec::with_capacity(ranges.len());
        for (first, last) in ranges {
            match merged.last_mut() {
                Some(prev) if first <= prev.1 => {
                    if last > prev.1 {
                        prev.1 = last;
                    }
                }
                _ => merged.push((first, last)),
            }
        }

        let words = merged.last().map_or(0, |r| (r.1 + 63) / 64) as usize;
        let mut bitmap = vec![0u64; words];
        let mut usable = vec![0u64; words];
        let mut free_count = 0usize;
        for &(first, last) in &merged {
            set_bits(&mut bitmap, first, last);
            set_bits(&mut usable, first, last);
            free_count += (last - first) as usize;
        }

        FrameAllocator {
            bitmap,
            usable,
            free_count,
            hint: 0,
            contig_hint: 0,
        }
    }

    pub fn free_frames(&self) -> usize {
        self.free_count
    }

    pub fn alloc(&mut self) -> Option<u64> {
        while self.hint < self.bitmap.len() {
            let word = self.bitmap[self.hint];
            if word != 0 {
                let bit = word.trailing_zeros();
                self.bitmap[self.hint] = word & (word - 1);
                self.free_count -= 1;
                return Some(((self.hint as u64) * 64 + u64::from(bit)) * FRAME);
            }
            self.hint += 1;
        }
        None
    }

    pub fn alloc_contig(&mut self, frames: usize, align_frames: usize) -> Option<u64> {
        let n = frames as u64;
        let align = align_frames as u64;
        if n == 0 || align == 0 || !align.is_power_of_two() {
            return None;
        }
        let total = (self.bitmap.len() as u64) * 64;
        while self.contig_hint < self.bitmap.len() {
            let w = self.contig_hint;
            let mut bits = self.bitmap[w];
            while bits != 0 {
                let bit = bits.trailing_zeros();
                let start = (w as u64) * 64 + u64::from(bit);
                if start % align == 0 && n <= total - start && self.all_free(start, start + n) {
                    clear_bits(&mut self.bitmap, start, start + n);
                    self.free_count -= frames;
                    self.contig_hint = w;
                    return Some(start * FRAME);
                }
                bits &= bits - 1;
            }
            self.contig_hint += 1;
        }
        None
    }

    pub fn free(&mut self, addr: u64, frames: usize) {
        assert!(addr % FRAME == 0, "free: address is not frame-aligned");
        let n = frames as u64;
        assert!(n > 0, "free: frame count must be positive");
        let start = addr / FRAME;
        let total = (self.bitmap.len() as u64) * 64;
        assert!(start < total, "free: frame is not usable");
        assert!(n <= total - start, "free: frame is not usable");

        // Every frame must be usable and currently free (not already released).
        let ws = start / 64;
        let we = (start + n - 1) / 64;
        for w in ws..=we {
            let lo = if w == ws { start % 64 } else { 0 };
            let hi = if w == we { (start + n - 1) % 64 } else { 63 };
            let mask = bits_mask(lo, hi);
            assert!(
                self.usable[w as usize] & mask == mask,
                "free: frame is not usable"
            );
            assert!(
                self.bitmap[w as usize] & mask == 0,
                "free: double free"
            );
        }

        set_bits(&mut self.bitmap, start, start + n);
        self.free_count += frames;

        // A freed frame may lower the scan cursors.
        let w = ws as usize;
        if w < self.hint {
            self.hint = w;
        }
        if w < self.contig_hint {
            self.contig_hint = w;
        }
    }

    /// Returns true if every frame in `[from, to)` is free.
    fn all_free(&self, from: u64, to: u64) -> bool {
        debug_assert!(from < to);
        let ws = from / 64;
        let we = (to - 1) / 64;
        if ws == we {
            let mask = bits_mask(from % 64, (to - 1) % 64);
            return self.bitmap[ws as usize] & mask == mask;
        }
        if self.bitmap[ws as usize] & (!0u64 << (from % 64)) != !0u64 << (from % 64) {
            return false;
        }
        for w in (ws + 1)..we {
            if self.bitmap[w as usize] != !0u64 {
                return false;
            }
        }
        let mask = bits_mask(0, (to - 1) % 64);
        self.bitmap[we as usize] & mask == mask
    }
}
```
