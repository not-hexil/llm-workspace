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

Done. All tests pass with a clean build and no clippy warnings.

## Summary

Implemented `translate` in `src/lib.rs` — a software x86_64 4-level page-table walk per the module-doc contract. The public API is unchanged.

**Walk logic:**
- **Canonical check**: `va >> 47` must be `0` or `0x1_FFFF` (bits 48..63 all equal bit 47), else `Fault::NonCanonical`.
- **CR3**: masked to bits 12..51 (`ADDR_MASK = 0x000F_FFFF_FFFF_F000`), ignoring low 12 bits (PCID/flags).
- **Levels 4→2** in a loop: index each level with shift `12 + (level-1)*9` (39/30/21), read the 8-byte entry, return `NotPresent { level }` if P=0, and `Reserved { level: 4 }` if PS is set at the PML4. PS at level 3 yields a 1 GiB page (frame = bits 30..51), PS at level 2 a 2 MiB page (frame = bits 21..51).
- **Level 1** handled after the loop as a 4 KiB page (bit 7 treated as PAT, not page size).
- **Permissions** combined across every level walked: `writable` = all RW, `user` = all U/S, `executable` = no NX on any level.
- `phys` = frame base OR'd with the relevant VA offset bits.

**Bug caught during testing:** my first index-shift formula used `* 12` instead of `* 9` per level (indices are 9 bits / 512 entries), which mis-addressed levels 3 and 2. Fixed to `12 + (level-1)*9`.

Test results: `four_k_page`, `two_mib_page`, and `faults` all pass.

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

pub fn translate(cr3: u64, va: u64, read: impl Fn(u64) -> u64) -> Result<Translation, Fault> {
    // Canonical check: bits 48..63 must all equal bit 47, i.e. bits 47..63 are all 0 or all 1.
    let top = va >> 47;
    if top != 0 && top != 0x1_FFFF {
        return Err(Fault::NonCanonical);
    }

    // Bits 12..51 hold the frame address; the rest are flags.
    const ADDR_MASK: u64 = 0x000F_FFFF_FFFF_F000;

    let mut table = cr3 & ADDR_MASK;
    let mut writable = true;
    let mut user = true;
    let mut executable = true;

    for level in (2..=4u8).rev() {
        let shift = 12 + (level as u32 - 1) * 9; // 39, 30, 21
        let index = (va >> shift) & 0x1FF;
        let entry = read(table + index * 8);

        if entry & 1 == 0 {
            return Err(Fault::NotPresent { level });
        }
        // PS at level 4 is reserved.
        let ps = entry & (1 << 7) != 0;
        if level == 4 && ps {
            return Err(Fault::Reserved { level: 4 });
        }

        writable &= entry & (1 << 1) != 0;
        user &= entry & (1 << 2) != 0;
        executable &= entry & (1 << 63) == 0;

        if level == 3 && ps {
            // 1 GiB page: frame uses bits 30..51.
            let frame = entry & 0x000F_FFFF_C000_0000;
            return Ok(Translation {
                phys: frame | (va & 0x3FFF_FFFF),
                page_size: 1 << 30,
                writable,
                user,
                executable,
            });
        }
        if level == 2 && ps {
            // 2 MiB page: frame uses bits 21..51.
            let frame = entry & 0x000F_FFFF_FFE0_0000;
            return Ok(Translation {
                phys: frame | (va & 0x1F_FFFF),
                page_size: 2 << 20,
                writable,
                user,
                executable,
            });
        }

        table = entry & ADDR_MASK;
    }

    // Level 1: 4 KiB page. Bit 7 here is PAT, not a page size.
    let entry = read(table + ((va >> 12) & 0x1FF) * 8);
    if entry & 1 == 0 {
        return Err(Fault::NotPresent { level: 1 });
    }
    writable &= entry & (1 << 1) != 0;
    user &= entry & (1 << 2) != 0;
    executable &= entry & (1 << 63) == 0;
    Ok(Translation {
        phys: (entry & ADDR_MASK) | (va & 0xFFF),
        page_size: 4096,
        writable,
        user,
        executable,
    })
}

```
