# Task co-r03-pt-walker

## Prompt

Implement `translate` in src/lib.rs (crate `pt_walker`): a software x86_64 4-level page-table walk.
The contract is in the module doc comment. Keep the public API exactly as declared.

Files given to the model (read them under bench/): fixtures/coder/pt-walker/src/lib.rs, fixtures/coder/pt-walker/tests/common.rs, fixtures/coder/pt-walker/tests/basic.rs

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Canonical check via sign extension of bit 47
2. PAT bit at level 1 not treated as PS; huge-page base masks drop bit 12 (PAT) correctly
3. Permissions accumulated across levels (AND of RW/US, OR of NX)

## Answers

### Answer A

Automated tests: PASS

```

running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 3 tests
...
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 5 tests
.....
test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

Implemented `translate` in `src/lib.rs` with:

- x86_64 4-level page-table walk for PML4 → PDPT → PD → PT
- Canonical VA validation
- CR3 low-bits masking
- 4 KiB, 2 MiB, and 1 GiB page support
- Correct fault handling for non-canonical, not-present, and reserved entries
- Permission combination across walked levels

Validation:

- `cargo build` passes
- `cargo test` passes: 3 tests passed, 0 failed

File `src/lib.rs` as left by the model:

```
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

const P: u64 = 1;
const RW: u64 = 1 << 1;
const US: u64 = 1 << 2;
const PS: u64 = 1 << 7;
const NX: u64 = 1 << 63;

const ADDRESS_MASK: u64 = 0x000f_ffff_ffff_f000;
const HUGE_1G_MASK: u64 = 0x000f_ffff_c000_0000;
const HUGE_2M_MASK: u64 = 0x000f_ffff_ffe0_0000;

pub fn translate(cr3: u64, va: u64, read: impl Fn(u64) -> u64) -> Result<Translation, Fault> {
    let sign = (va >> 47) & 1;
    let high = va >> 48;
    if high != if sign == 1 { 0xffff } else { 0 } {
        return Err(Fault::NonCanonical);
    }

    let pml4_index = (va >> 39) & 0x1ff;
    let pdpt_index = (va >> 30) & 0x1ff;
    let pd_index = (va >> 21) & 0x1ff;
    let pt_index = (va >> 12) & 0x1ff;

    let mut table = cr3 & ADDRESS_MASK;
    let mut writable = true;
    let mut user = true;
    let mut executable = true;

    let entry = read(table + pml4_index * 8);
    if entry & P == 0 {
        return Err(Fault::NotPresent { level: 4 });
    }
    if entry & PS != 0 {
        return Err(Fault::Reserved { level: 4 });
    }
    writable &= entry & RW != 0;
    user &= entry & US != 0;
    executable &= entry & NX == 0;
    table = entry & ADDRESS_MASK;

    let entry = read(table + pdpt_index * 8);
    if entry & P == 0 {
        return Err(Fault::NotPresent { level: 3 });
    }
    if entry & PS != 0 {
        writable &= entry & RW != 0;
        user &= entry & US != 0;
        executable &= entry & NX == 0;
        let phys = (entry & HUGE_1G_MASK) | (va & 0x0000_0000_3fff_ffff);
        return Ok(Translation {
            phys,
            page_size: 1 << 30,
            writable,
            user,
            executable,
        });
    }
    writable &= entry & RW != 0;
    user &= entry & US != 0;
    executable &= entry & NX == 0;
    table = entry & ADDRESS_MASK;

    let entry = read(table + pd_index * 8);
    if entry & P == 0 {
        return Err(Fault::NotPresent { level: 2 });
    }
    if entry & PS != 0 {
        writable &= entry & RW != 0;
        user &= entry & US != 0;
        executable &= entry & NX == 0;
        let phys = (entry & HUGE_2M_MASK) | (va & 0x0000_0000_001f_ffff);
        return Ok(Translation {
            phys,
            page_size: 2 << 20,
            writable,
            user,
            executable,
        });
    }
    writable &= entry & RW != 0;
    user &= entry & US != 0;
    executable &= entry & NX == 0;
    table = entry & ADDRESS_MASK;

    let entry = read(table + pt_index * 8);
    if entry & P == 0 {
        return Err(Fault::NotPresent { level: 1 });
    }
    writable &= entry & RW != 0;
    user &= entry & US != 0;
    executable &= entry & NX == 0;
    let phys = (entry & ADDRESS_MASK) | (va & 0x0000_0000_0000_0fff);

    Ok(Translation {
        phys,
        page_size: 4096,
        writable,
        user,
        executable,
    })
}

```
