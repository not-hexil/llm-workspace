# Task co-r07-vma

## Prompt

Implement the VMA manager in src/lib.rs (crate `vma`). The contract is in the module doc comment.
Keep the public API exactly as declared.

Files given to the model (read them under bench/): fixtures/coder/vma/src/lib.rs, fixtures/coder/vma/tests/basic.rs

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Ordered map/tree keyed by start address; split and merge implemented as small helpers
2. Overflow-safe length rounding and range arithmetic
3. protect validates the whole range before mutating (atomic failure)

## Answers

### Answer A

Automated tests: PASS

```

running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 2 tests
..
test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 3 tests
...
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.09s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

All tests pass with no warnings. 

## Summary

Implemented the VMA manager in `src/lib.rs`, keeping the public API unchanged:

**Data structure**: a single `Vec<Vma>` sorted by `start`, non-overlapping, with the invariant that adjacent VMAs never share the same `prot` (kept merged at all times). All operations use binary search (`partition_point`) plus localized edits — no per-page structures.

**Key pieces**:
- `round_up`: saturating page-rounding of lengths (overflowing lengths fail bounds checks as `NoSpace`/`Invalid`).
- `split_at(addr)`: splits the VMA containing `addr` so it becomes a boundary (used by `unmap`/`protect`).
- `coalesce_from(i)`: merges VMA `i` rightward while contiguous with equal `prot`, then with its left neighbor — maintains the merge invariant after every mutation.
- `map`: fixed (`Some(hint)`) validates alignment (`Invalid`), range within `[lo, hi)` (`NoSpace`), and overlap (`Overlap`) via binary search; `None` scans for the lowest fitting gap.
- `unmap`: validates args, splits at both bounds, drains fully-contained VMAs (holes inside the range are fine).
- `protect`: validates *before* mutating — walks contiguously from the VMA containing `start` and returns `Invalid` (leaving state untouched) if any page in the range is unmapped; otherwise splits at bounds, applies the new `prot`, and coalesces.

**Verified**: both provided tests pass, plus an extra sanity script covering VMA splits, holes, full-range unmap, protect-atomicity, and a 5000-map+unmap performance run (~3 ms in debug).

File `src/lib.rs` as left by the model:

```
//! Virtual memory area (VMA) manager for one address space, like the core of mmap/munmap/mprotect.
//!
//! Contract (all addresses in bytes, PAGE = 4096):
//! - `new(lo, hi)`: the usable range is `[lo, hi)`; both page-aligned, lo < hi.
//! - `map(hint, len, prot)`: `len` is rounded up to whole pages; `len == 0` -> `Err(Invalid)`.
//!   `hint = Some(addr)`: fixed mapping at `addr`; `addr` must be page-aligned (else `Invalid`), the
//!   range must lie inside `[lo, hi)` (else `NoSpace`) and must not overlap any mapping (else `Overlap`).
//!   `hint = None`: map at the LOWEST address in `[lo, hi)` where the range fits; `NoSpace` if none.
//!   Returns the start address.
//! - `unmap(start, len)`: `start` page-aligned and `len > 0` (else `Invalid`); `len` rounded up.
//!   Removes every mapped page in the range, splitting VMAs as needed. Unmapped holes inside the range
//!   are fine.
//! - `protect(start, len, prot)`: same argument rules; every page in the range must be mapped (else
//!   `Invalid`, and nothing changes). Changes protection, splitting VMAs as needed.
//! - `vmas()`: current mappings sorted by start; adjacent VMAs with equal `prot` are always merged
//!   into one (as if the kernel coalesced them).
//! - Must stay fast with thousands of VMAs (no per-page data structures).

pub const PAGE: u64 = 4096;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Prot {
    pub r: bool,
    pub w: bool,
    pub x: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Vma {
    pub start: u64,
    pub end: u64,
    pub prot: Prot,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Error {
    Invalid,
    NoSpace,
    Overlap,
}

/// Round `len` up to a whole number of pages (saturating on overflow; the
/// resulting range will simply fail the `[lo, hi)` bounds checks).
fn round_up(len: u64) -> u64 {
    len.saturating_add(PAGE - 1) / PAGE * PAGE
}

pub struct AddressSpace {
    lo: u64,
    hi: u64,
    /// Mappings sorted by `start`, non-overlapping, and never two
    /// adjacent VMAs with equal `prot` (the invariant kept by `coalesce_from`).
    vmas: Vec<Vma>,
}

impl AddressSpace {
    pub fn new(lo: u64, hi: u64) -> Self {
        debug_assert!(lo % PAGE == 0 && hi % PAGE == 0 && lo < hi);
        Self {
            lo,
            hi,
            vmas: Vec::new(),
        }
    }

    /// Merge the VMA at index `i` with following VMAs while contiguous and
    /// sharing the same `prot`, then with the preceding one.
    fn coalesce_from(&mut self, i: usize) {
        let k = i;
        while k + 1 < self.vmas.len()
            && self.vmas[k].end == self.vmas[k + 1].start
            && self.vmas[k].prot == self.vmas[k + 1].prot
        {
            self.vmas[k].end = self.vmas[k + 1].end;
            self.vmas.remove(k + 1);
        }
        if i > 0
            && self.vmas[i - 1].end == self.vmas[i].start
            && self.vmas[i - 1].prot == self.vmas[i].prot
        {
            self.vmas[i - 1].end = self.vmas[i].end;
            self.vmas.remove(i);
        }
    }

    /// Split the VMA containing `addr` (exclusive bounds) so that `addr`
    /// becomes a VMA boundary. No-op if `addr` is unmapped or already a boundary.
    fn split_at(&mut self, addr: u64) {
        let i = self.vmas.partition_point(|v| v.start <= addr);
        if i == 0 {
            return;
        }
        let (v_start, v_end, v_prot) = {
            let v = &self.vmas[i - 1];
            (v.start, v.end, v.prot)
        };
        if v_start < addr && addr < v_end {
            self.vmas[i - 1].end = addr;
            self.vmas.insert(
                i,
                Vma {
                    start: addr,
                    end: v_end,
                    prot: v_prot,
                },
            );
        }
    }

    pub fn map(&mut self, hint: Option<u64>, len: u64, prot: Prot) -> Result<u64, Error> {
        if len == 0 {
            return Err(Error::Invalid);
        }
        let len = round_up(len);
        let start = match hint {
            Some(addr) => {
                if addr % PAGE != 0 {
                    return Err(Error::Invalid);
                }
                let end = addr.checked_add(len).ok_or(Error::NoSpace)?;
                if addr < self.lo || end > self.hi {
                    return Err(Error::NoSpace);
                }
                // First VMA whose end is past `addr`; since there is no
                // overlap, it (if any) starts at or after `end`.
                let i = self.vmas.partition_point(|v| v.end <= addr);
                if i < self.vmas.len() && self.vmas[i].start < end {
                    return Err(Error::Overlap);
                }
                self.vmas.insert(
                    i,
                    Vma {
                        start: addr,
                        end,
                        prot,
                    },
                );
                self.coalesce_from(i);
                addr
            }
            None => {
                // Lowest address in [lo, hi) where a range of `len` fits.
                let mut pos = self.lo;
                let mut found: Option<u64> = None;
                for v in &self.vmas {
                    if let Some(e) = pos.checked_add(len) {
                        if e <= v.start {
                            found = Some(pos);
                            break;
                        }
                    }
                    if v.end > pos {
                        pos = v.end;
                    }
                }
                if found.is_none() {
                    if let Some(e) = pos.checked_add(len) {
                        if e <= self.hi {
                            found = Some(pos);
                        }
                    }
                }
                let start = found.ok_or(Error::NoSpace)?;
                let end = start + len;
                let i = self.vmas.partition_point(|v| v.start < start);
                self.vmas.insert(
                    i,
                    Vma {
                        start,
                        end,
                        prot,
                    },
                );
                self.coalesce_from(i);
                start
            }
        };
        Ok(start)
    }

    pub fn unmap(&mut self, start: u64, len: u64) -> Result<(), Error> {
        if start % PAGE != 0 || len == 0 {
            return Err(Error::Invalid);
        }
        let len = round_up(len);
        let end = start.checked_add(len).ok_or(Error::Invalid)?;
        self.split_at(start);
        self.split_at(end);
        let i = self.vmas.partition_point(|v| v.start < start);
        let mut j = i;
        while j < self.vmas.len() && self.vmas[j].start < end {
            j += 1;
        }
        self.vmas.drain(i..j);
        // The VMAs around the removed range are separated by a hole, so only
        // a left-neighbor merge can apply.
        if i > 0 {
            self.coalesce_from(i - 1);
        }
        Ok(())
    }

    pub fn protect(&mut self, start: u64, len: u64, prot: Prot) -> Result<(), Error> {
        if start % PAGE != 0 || len == 0 {
            return Err(Error::Invalid);
        }
        let len = round_up(len);
        let end = start.checked_add(len).ok_or(Error::Invalid)?;
        // Validate first (nothing changes on error): every page in
        // [start, end) must be covered by contiguous VMAs.
        let idx = self.vmas.partition_point(|v| v.start <= start);
        if idx == 0 || self.vmas[idx - 1].end <= start {
            return Err(Error::Invalid);
        }
        let mut j = idx;
        let mut cur = self.vmas[idx - 1].end;
        while j < self.vmas.len() && self.vmas[j].start < end {
            if self.vmas[j].start != cur {
                return Err(Error::Invalid);
            }
            cur = self.vmas[j].end;
            j += 1;
        }
        if cur < end {
            return Err(Error::Invalid);
        }
        // All mapped; now split at the range boundaries and apply the prot.
        self.split_at(start);
        self.split_at(end);
        let i = self.vmas.partition_point(|v| v.start < start);
        let j = self.vmas.partition_point(|v| v.start < end);
        for v in &mut self.vmas[i..j] {
            v.prot = prot;
        }
        self.coalesce_from(i);
        Ok(())
    }

    pub fn vmas(&self) -> Vec<Vma> {
        self.vmas.clone()
    }
}
```
