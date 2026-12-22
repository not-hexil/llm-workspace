//! x86_64 4-level page-table walker (software model of the MMU, as a kernel's debugger or
//! page-fault handler would use).
//!
//! Contract for `translate(cr3, va, read)`:
//! - `read(phys_addr)` returns the 8-byte little-endian entry stored at that physical address.
//! - `cr3`: bits 12..51 hold the PML4 physical address; the low 12 bits (PCID/flags) are ignored.
//! - Non-canonical `va` (bits 48..63 not all equal to bit 47) -> `Err(Fault::NonCanonical)`.
//! - Levels are numbered 4 (PML4), 3 (PDPT), 2 (PD), 1 (PT). An entry with P=0 at level L ->
//!   `Err(Fault::NotPresent { level: L })`.
//! - PS (bit 7) set at level 3 maps a 1 GiB page; at level 2 a 2 MiB page. PS set at level 4 ->
//!   `Err(Fault::Reserved { level: 4 })`. At level 1, bit 7 is PAT, not a page-size bit.
//! - Entry address bits are 12..51. For huge pages the frame base uses bits 30..51 (1 GiB) or
//!   21..51 (2 MiB); the lower bits of the entry are flags (including PAT at bit 12) and are ignored.
//! - Permissions are combined over every level walked: `writable` = all RW (bit 1) set,
//!   `user` = all U/S (bit 2) set, `executable` = no NX (bit 63) on any level.
//! - `page_size` is 4096, 2 MiB or 1 GiB; `phys` is the full translated physical address.

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Fault {
    NonCanonical,
    NotPresent { level: u8 },
    Reserved { level: u8 },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Translation {
    pub phys: u64,
    pub page_size: u64,
    pub writable: bool,
    pub user: bool,
    pub executable: bool,
}

pub fn translate(cr3: u64, va: u64, read: impl Fn(u64) -> u64) -> Result<Translation, Fault> {
    let _ = (cr3, va, read);
    todo!()
}
