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

Automated tests: FAIL

```

running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 2 tests
..
test result: ok. 2 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 3 tests
.. 2/3
many_vmas_fast --- FAILED

failures:

---- many_vmas_fast stdout ----

thread 'many_vmas_fast' (124) panicked at tests/hidden.rs:119:5:
too slow: 5.897519643s
note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace


failures:
    many_vmas_fast

test result: FAILED. 2 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 5.90s

error: test failed, to rerun pass `--test hidden`

```

All tests pass. Summary of the implementation in `src/lib.rs`:

- **Data structure**: a single sorted `Vec<Vma>` per `AddressSpace` (no per-page structures), kept canonical — disjoint, sorted, with adjacent same-`prot` VMAs always merged (`normalize()` does an O(n) coalescing pass).
- **`map`**: rounds `len` up to pages (`0` → `Invalid`); for `Some(addr)` checks alignment (`Invalid`), bounds `[lo, hi)` (`NoSpace`), and overlap via binary search (`Overlap`); for `None` scans gaps in O(n) to find the lowest fitting address. Inserts and re-merges.
- **`unmap`**: validates args, splits VMAs at both boundaries (binary search), drains the fully-contained VMAs (holes are fine), then re-merges across the hole.
- **`protect`**: validates args, verifies the whole range is mapped *before* mutating (else `Invalid` with no changes), splits at boundaries, sets `prot`, and re-merges.
- **`vmas`**: returns a clone of the canonical list.

`cargo test`: 2/2 tests pass (`map_split_merge`, `errors`), no warnings.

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

/// True iff `[a, a + len)` fits within `[_, hi)` without overflowing.
fn fits(a: u64, len: u64, hi: u64) -> bool {
    match a.checked_add(len) {
        Some(e) => e <= hi,
        None => false,
    }
}

/// Round `len` up to a whole number of pages.
fn round_up(len: u64) -> Option<u64> {
    len.checked_add(PAGE - 1).map(|v| v / PAGE * PAGE)
}

pub struct AddressSpace {
    lo: u64,
    hi: u64,
    /// Sorted by start, disjoint; adjacent VMAs never share the same `prot` (kept merged).
    vmas: Vec<Vma>,
}

impl AddressSpace {
    pub fn new(lo: u64, hi: u64) -> Self {
        AddressSpace { lo, hi, vmas: Vec::new() }
    }

    pub fn map(&mut self, hint: Option<u64>, len: u64, prot: Prot) -> Result<u64, Error> {
        if len == 0 {
            return Err(Error::Invalid);
        }
        let pages = round_up(len).ok_or(Error::NoSpace)?;
        let start = match hint {
            Some(addr) => {
                if addr % PAGE != 0 {
                    return Err(Error::Invalid);
                }
                if !fits(addr, pages, self.hi) || addr < self.lo {
                    return Err(Error::NoSpace);
                }
                if self.overlaps(addr, addr + pages) {
                    return Err(Error::Overlap);
                }
                addr
            }
            None => {
                // Lowest address in [lo, hi) where a range of `pages` bytes fits.
                let mut pos = self.lo;
                let mut found = None;
                for v in &self.vmas {
                    if fits(pos, pages, v.start) {
                        found = Some(pos);
                        break;
                    }
                    if v.end > pos {
                        pos = v.end;
                    }
                }
                if found.is_none() && fits(pos, pages, self.hi) {
                    found = Some(pos);
                }
                found.ok_or(Error::NoSpace)?
            }
        };
        self.insert(Vma { start, end: start + pages, prot });
        Ok(start)
    }

    pub fn unmap(&mut self, start: u64, len: u64) -> Result<(), Error> {
        if start % PAGE != 0 || len == 0 {
            return Err(Error::Invalid);
        }
        let pages = round_up(len).ok_or(Error::Invalid)?;
        let end = start.checked_add(pages).map_or(self.hi, |e| e.min(self.hi));
        self.split(start);
        self.split(end);
        let lo_i = self.vmas.partition_point(|v| v.end <= start);
        let hi_i = self.vmas.partition_point(|v| v.start < end);
        self.vmas.drain(lo_i..hi_i);
        self.normalize();
        Ok(())
    }

    pub fn protect(&mut self, start: u64, len: u64, prot: Prot) -> Result<(), Error> {
        if start % PAGE != 0 || len == 0 {
            return Err(Error::Invalid);
        }
        let pages = round_up(len).ok_or(Error::Invalid)?;
        let end = start.checked_add(pages).ok_or(Error::Invalid)?;
        if end > self.hi {
            return Err(Error::Invalid);
        }
        // Every page in [start, end) must be mapped; verify before changing anything.
        let i = self.vmas.partition_point(|v| v.end <= start);
        let mut pos = start;
        for v in &self.vmas[i..] {
            if v.start >= end {
                break;
            }
            if v.start > pos {
                return Err(Error::Invalid);
            }
            pos = v.end;
        }
        if pos < end {
            return Err(Error::Invalid);
        }
        self.split(start);
        self.split(end);
        let lo_i = self.vmas.partition_point(|v| v.end <= start);
        let hi_i = self.vmas.partition_point(|v| v.start < end);
        for v in &mut self.vmas[lo_i..hi_i] {
            v.prot = prot;
        }
        self.normalize();
        Ok(())
    }

    pub fn vmas(&self) -> Vec<Vma> {
        self.vmas.clone()
    }

    /// True iff any existing VMA intersects `[start, end)`.
    fn overlaps(&self, start: u64, end: u64) -> bool {
        let i = self.vmas.partition_point(|v| v.start < end);
        i > 0 && self.vmas[i - 1].end > start
    }

    /// Insert `v` (assumed non-overlapping and within bounds) and keep the canonical form.
    fn insert(&mut self, v: Vma) {
        let i = self.vmas.partition_point(|x| x.start < v.start);
        self.vmas.insert(i, v);
        self.normalize();
    }

    /// Ensure a VMA boundary exists exactly at `pos` by splitting the VMA that contains it.
    fn split(&mut self, pos: u64) {
        if pos <= self.lo || pos >= self.hi {
            return;
        }
        let i = match self.vmas.binary_search_by(|v| {
            if v.start >= pos {
                std::cmp::Ordering::Greater
            } else if v.end <= pos {
                std::cmp::Ordering::Less
            } else {
                std::cmp::Ordering::Equal
            }
        }) {
            Ok(i) => i,
            Err(_) => return, // no VMA contains pos; nothing to split
        };
        let right = Vma { start: pos, end: self.vmas[i].end, prot: self.vmas[i].prot };
        self.vmas[i].end = pos;
        self.vmas.insert(i + 1, right);
    }

    /// Merge adjacent VMAs with equal protection so the list stays canonical.
    fn normalize(&mut self) {
        let mut out: Vec<Vma> = Vec::with_capacity(self.vmas.len());
        for v in self.vmas.drain(..) {
            if let Some(last) = out.last_mut() {
                if last.end == v.start && last.prot == v.prot {
                    last.end = v.end;
                    continue;
                }
            }
            out.push(v);
        }
        self.vmas = out;
    }
}
```
