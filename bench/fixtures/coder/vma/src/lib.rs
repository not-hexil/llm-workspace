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

pub struct AddressSpace {}

impl AddressSpace {
    pub fn new(lo: u64, hi: u64) -> Self {
        let _ = (lo, hi);
        todo!()
    }
    pub fn map(&mut self, hint: Option<u64>, len: u64, prot: Prot) -> Result<u64, Error> {
        let _ = (hint, len, prot);
        todo!()
    }
    pub fn unmap(&mut self, start: u64, len: u64) -> Result<(), Error> {
        let _ = (start, len);
        todo!()
    }
    pub fn protect(&mut self, start: u64, len: u64, prot: Prot) -> Result<(), Error> {
        let _ = (start, len, prot);
        todo!()
    }
    pub fn vmas(&self) -> Vec<Vma> {
        todo!()
    }
}
