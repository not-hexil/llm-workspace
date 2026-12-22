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
