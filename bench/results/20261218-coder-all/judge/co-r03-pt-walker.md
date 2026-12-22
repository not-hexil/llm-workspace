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

Done. All tests pass and the build is warning-free.

## Implementation summary

Implemented `translate(cr3, va, read)` in `src/lib.rs` as a software x86_64 4-level page-table walk:

1. **Canonical check** — bits 48..63 must all equal bit 47 (`va>>48 == (bit47 ? 0xffff : 0)`), else `Fault::NonCanonical`.
2. **CR3 base** — `cr3 & !0xfff` (low 12 PCID/flags bits ignored).
3. **Four-level descent** using indices `>>39/30/21/12 & 511` for levels 4→1:
   - `P=0` → `Fault::NotPresent { level }`.
   - Combines permissions across all walked levels: `writable` = all RW, `user` = all U/S, `executable` = no NX anywhere.
   - `PS` (bit 7) at level 4 → `Fault::Reserved { level: 4 }`; at level 3 → 1 GiB mapping; at level 2 → 2 MiB mapping.
   - Huge-page physical address: frame base from bits 30..51 (1 GiB) / 21..51 (2 MiB) OR'd with the low offset bits; at level 1 (PAT, not PS) → 4 KiB with frame bits 12..51 + low 12.

The public API (`Fault`, `Translation`, `translate`) is unchanged, and the existing tests in `tests/basic.rs` pass without modification.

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

// Entry bit masks.
const RW: u64 = 1 << 1;
const US: u64 = 1 << 2;
const PS: u64 = 1 << 7;
const NX: u64 = 1 << 63;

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
    // Canonical address check: bits 48..63 must all equal bit 47.
    let top = va >> 48;
    let sign = if va & (1 << 47) != 0 { 0xffff } else { 0 };
    if top != sign {
        return Err(Fault::NonCanonical);
    }

    // CR3 physical base (bits 12..51); low 12 bits (PCID/flags) are ignored.
    let cr3_base = cr3 & !0xfff;

    // Page-frame bit mask (entry address field, bits 12..51).
    const FRAME_MASK: u64 = 0x000f_ffff_ffff_f000; // bits 12..51

    let indices = [
        (va >> 39) & 511,
        (va >> 30) & 511,
        (va >> 21) & 511,
        (va >> 12) & 511,
    ];

    let mut table = cr3_base;
    let mut writable = true;
    let mut user = true;
    let mut executable = true;

    for (i, &index) in indices.iter().enumerate() {
        let level = 4 - i as u8;
        let entry = read(table + index * 8);

        if entry & 1 == 0 {
            return Err(Fault::NotPresent { level });
        }

        writable &= (entry & RW) != 0;
        user &= (entry & US) != 0;
        executable &= (entry & NX) == 0;

        let ps = entry & PS; // bit 7

        if level == 4 && ps != 0 {
            return Err(Fault::Reserved { level: 4 });
        }

        if level == 3 && ps != 0 {
            // 1 GiB page: frame base at bits 30..51, offset is the low 30 bits.
            let phys = ((entry >> 30) << 30) & FRAME_MASK | (va & ((1 << 30) - 1));
            return Ok(Translation {
                phys,
                page_size: 1 << 30,
                writable,
                user,
                executable,
            });
        }

        if level == 2 && ps != 0 {
            // 2 MiB page: frame base at bits 21..51, offset is the low 21 bits.
            let phys = ((entry >> 21) << 21) & FRAME_MASK | (va & ((1 << 21) - 1));
            return Ok(Translation {
                phys,
                page_size: 2 << 20,
                writable,
                user,
                executable,
            });
        }

        if level == 1 {
            // 4 KiB page.
            let phys = (entry & FRAME_MASK) | (va & 0xfff);
            return Ok(Translation {
                phys,
                page_size: 4096,
                writable,
                user,
                executable,
            });
        }

        // Descend to the next level using the physical base (bits 12..51).
        table = entry & FRAME_MASK;
    }

    unreachable!()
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


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 5 tests
.....
test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

Done. Implemented `translate` in `src/lib.rs`:

- Canonical check: bits 48..63 must all equal bit 47 → `NonCanonical` otherwise.
- Walks levels 4→1 (PML4→PDPT→PD→PT), computing indices via `va >> 39/30/21/12 & 0x1ff`.
- Entry at each level: P=0 → `NotPresent { level }`; per-level RW/U/S/NX folded into the combined permissions.
- PS at level 4 → `Reserved { level: 4 }`; PS at level 3 → 1 GiB page (frame from bits 30..51), PS at level 2 → 2 MiB page (frame from bits 21..51); at level 1 bit 7 is treated as PAT (ignored), producing a 4 KiB page (frame from bits 12..51).
- `phys` = frame base + `va & (page_size - 1)`; `cr3`/table addresses take bits 12..51 only.

`cargo test` passes (3/3) and the build is clean.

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
    // Canonical check: bits 48..63 must all equal bit 47.
    let bit47 = (va >> 47) & 1;
    if (va >> 48) != bit47 * 0xFFFF {
        return Err(Fault::NonCanonical);
    }

    // Entry/table address bits: 12..51 (40 bits).
    const ADDR_MASK: u64 = ((1u64 << 40) - 1) << 12;

    let mut table = cr3 & ADDR_MASK;
    let mut writable = true;
    let mut user = true;
    let mut executable = true;

    for level in (1u8..=4u8).rev() {
        let idx = match level {
            4 => (va >> 39) & 0x1ff,
            3 => (va >> 30) & 0x1ff,
            2 => (va >> 21) & 0x1ff,
            1 => (va >> 12) & 0x1ff,
            _ => unreachable!(),
        };
        let entry = read(table + idx * 8);
        if entry & 1 == 0 {
            return Err(Fault::NotPresent { level });
        }

        // Combine permissions over every level walked.
        writable &= entry & (1 << 1) != 0;
        user &= entry & (1 << 2) != 0;
        executable &= entry & (1 << 63) == 0;

        let ps = entry & (1 << 7) != 0;
        match level {
            4 => {
                if ps {
                    return Err(Fault::Reserved { level: 4 });
                }
                table = entry & ADDR_MASK;
            }
            3 => {
                if ps {
                    let page_size = 1u64 << 30;
                    let frame = ((entry >> 30) & ((1u64 << 22) - 1)) << 30;
                    return Ok(Translation {
                        phys: frame + (va & (page_size - 1)),
                        page_size,
                        writable,
                        user,
                        executable,
                    });
                }
                table = entry & ADDR_MASK;
            }
            2 => {
                if ps {
                    let page_size = 2u64 << 20;
                    let frame = ((entry >> 21) & ((1u64 << 31) - 1)) << 21;
                    return Ok(Translation {
                        phys: frame + (va & (page_size - 1)),
                        page_size,
                        writable,
                        user,
                        executable,
                    });
                }
                table = entry & ADDR_MASK;
            }
            1 => {
                let page_size = 4096u64;
                let frame = ((entry >> 12) & ((1u64 << 40) - 1)) << 12;
                return Ok(Translation {
                    phys: frame + (va & (page_size - 1)),
                    page_size,
                    writable,
                    user,
                    executable,
                });
            }
            _ => unreachable!(),
        }
    }
    unreachable!()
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


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 5 tests
.....
test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

All 3 tests pass. 

**Summary:** Implemented `translate` in `src/lib.rs` — a software x86_64 4-level page-table walk:

- **Canonical check**: bits 48–63 must equal bit 47 (sign-extended), else `Fault::NonCanonical`.
- **Walk**: extracts the 4 VA indices, walks PML4→PDPT→PD via `read()` on entries masked to address bits 12..51, with `cr3` masked past its low 12 PCID bits.
- **Faults**: `NotPresent { level }` when P=0 at any level; `Reserved { level: 4 }` if PS is set in a PML4 entry.
- **Huge pages**: PS at level 3 → 1 GiB page (frame base = entry bits 30..51), PS at level 2 → 2 MiB page (bits 21..51), offset OR'd from the VA; at level 1 bit 7 is PAT and ignored as a size bit.
- **Permissions**: accumulated across all levels — `writable`/`user` require RW/U/S on every entry, `executable` requires NX clear on all.

Tests: `faults`, `four_k_page`, `two_mib_page` — 3 passed, 0 failed. Public API unchanged.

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
const ADDR: u64 = 0x000f_ffff_ffff_f000; // entry address bits 12..51

pub fn translate(cr3: u64, va: u64, read: impl Fn(u64) -> u64) -> Result<Translation, Fault> {
    // Canonical check: bits 48..63 must all equal bit 47.
    let sign = (va >> 47) & 1;
    if (va >> 48) != if sign == 1 { u64::MAX >> 48 } else { 0 } {
        return Err(Fault::NonCanonical);
    }

    let indices = [
        (va >> 39) & 0x1ff, // PML4 (level 4)
        (va >> 30) & 0x1ff, // PDPT (level 3)
        (va >> 21) & 0x1ff, // PD   (level 2)
        (va >> 12) & 0x1ff, // PT   (level 1)
    ];

    let mut writable = true;
    let mut user = true;
    let mut executable = true;
    let mut table = cr3 & ADDR;

    // Levels 4 (PML4), 3 (PDPT), 2 (PD).
    for (level, idx) in [4u8, 3, 2].into_iter().zip(&indices[..3]) {
        let entry = read(table + idx * 8);
        if entry & P == 0 {
            return Err(Fault::NotPresent { level });
        }
        if level == 4 {
            if entry & PS != 0 {
                return Err(Fault::Reserved { level: 4 });
            }
        } else if level == 3 && entry & PS != 0 {
            // 1 GiB page: frame base uses entry bits 30..51.
            writable &= entry & RW != 0;
            user &= entry & US != 0;
            executable &= entry & NX == 0;
            return Ok(Translation {
                phys: (entry & (ADDR & !((1u64 << 30) - 1))) | (va & ((1u64 << 30) - 1)),
                page_size: 1u64 << 30,
                writable,
                user,
                executable,
            });
        } else if level == 2 && entry & PS != 0 {
            // 2 MiB page: frame base uses entry bits 21..51.
            writable &= entry & RW != 0;
            user &= entry & US != 0;
            executable &= entry & NX == 0;
            return Ok(Translation {
                phys: (entry & (ADDR & !((1u64 << 21) - 1))) | (va & ((1u64 << 21) - 1)),
                page_size: 2u64 << 20,
                writable,
                user,
                executable,
            });
        }
        writable &= entry & RW != 0;
        user &= entry & US != 0;
        executable &= entry & NX == 0;
        table = entry & ADDR;
    }

    // Level 1 (PT): final 4 KiB page; bit 7 here is PAT, not PS.
    let pt = read(table + indices[3] * 8);
    if pt & P == 0 {
        return Err(Fault::NotPresent { level: 1 });
    }
    writable &= pt & RW != 0;
    user &= pt & US != 0;
    executable &= pt & NX == 0;

    Ok(Translation {
        phys: (pt & ADDR) | (va & 0xfff),
        page_size: 4096,
        writable,
        user,
        executable,
    })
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


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 5 tests
.....
test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

Implementation complete. Summary:

**`src/lib.rs`** — implemented `translate(cr3, va, read)` per the module contract (public API unchanged):

- **Canonicality**: `va >> 48` must be all-ones (when bit 47 is set) or all-zeros, else `Err(Fault::NonCanonical)`.
- **Walk**: starts at the PML4 base (`cr3 & ADDR_MASK`, where `ADDR_MASK` keeps entry address bits 12..51). Per level (4→3→2→1) it indexes with bits 39..47, 30..38, 21..29, 12..20 respectively, and looks up `read(table + index*8)`.
- **Faults**: entry with `P == 0` → `NotPresent { level }`; `PS` set at level 4 → `Reserved { level: 4 }`.
- **Huge pages**: `PS` at level 3 → 1 GiB page (frame base from entry bits 30..51), `PS` at level 2 → 2 MiB (frame base from entry bits 21..51); lower entry bits are treated as flags. At level 1, bit 7 is PAT, so a level-1 entry is always a 4 KiB page. Ordinary table entries descend to the next level.
- **Permissions**: `writable` = all RW bits set, `user` = all US bits set, `executable` = no NX bit on any walked level.
- **Result**: `phys = frame_base + (va & (page_size - 1))`, with `page_size` 4096 / 2 MiB / 1 GiB.

Verified: `cargo test` passes (3/3 in `tests/basic.rs`), `src/lib.rs` is rustfmt-clean, and I additionally validated 1 GiB huge at level 3, 2 MiB huge at level 2 (with junk in low entry bits), `Reserved{4}`, PAT at level 1, `NotPresent{2}`, and non-canonical variants via a temporary scratch test (since removed; the provided tests were not modified).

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

// Entry address bits are 12..51: keep bits 12..=51.
const ADDR_MASK: u64 = (1u64 << 52) - (1u64 << 12);

pub fn translate(cr3: u64, va: u64, read: impl Fn(u64) -> u64) -> Result<Translation, Fault> {
    // Non-canonical check: bits 48..63 must all equal bit 47.
    let top = va >> 48;
    let canonical_top = if (va >> 47) & 1 == 1 { 0xFFFF } else { 0 };
    if top != canonical_top {
        return Err(Fault::NonCanonical);
    }

    // PML4 base: cr3 bits 12..51.
    let mut table = cr3 & ADDR_MASK;
    let mut level: u8 = 4;
    let mut writable = true;
    let mut user = true;
    let mut executable = true;

    loop {
        // Index bits for this level: 4 -> bits 39..47, 3 -> 30..38, 2 -> 21..29, 1 -> 12..20.
        let shift = 12 + 9 * (level as usize - 1);
        let index = (va >> shift) & 0x1FF;
        let entry = read(table + index * 8);

        // P=0 -> not present at this level.
        if entry & P == 0 {
            return Err(Fault::NotPresent { level });
        }

        // Permissions are combined over every level walked.
        if entry & RW == 0 {
            writable = false;
        }
        if entry & US == 0 {
            user = false;
        }
        if entry & NX != 0 {
            executable = false;
        }

        if level == 4 && entry & PS != 0 {
            return Err(Fault::Reserved { level: 4 });
        }

        if level != 1 && entry & PS != 0 {
            // Huge page: level 3 -> 1 GiB (frame base uses bits 30..51),
            // level 2 -> 2 MiB (frame base uses bits 21..51).
            let (size, align) = if level == 3 {
                (1u64 << 30, 30u64)
            } else {
                (1u64 << 21, 21u64)
            };
            let base = entry & ADDR_MASK & !((1u64 << align) - 1);
            let phys = base + (va & (size - 1));
            return Ok(Translation {
                phys,
                page_size: size,
                writable,
                user,
                executable,
            });
        }

        if level == 1 {
            // Ordinary 4 KiB page (bit 7 at level 1 is PAT, not a page-size bit).
            let base = entry & ADDR_MASK;
            let phys = base + (va & 0xFFF);
            return Ok(Translation {
                phys,
                page_size: 4096,
                writable,
                user,
                executable,
            });
        }

        // Ordinary table entry: descend to the next level.
        table = entry & ADDR_MASK;
        level -= 1;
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


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 5 tests
.....
test result: ok. 5 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

Done. `translate` is implemented in `src/lib.rs` and all tests pass.

**What the implementation does** — walks levels 4→3→2→1 following the contract:
- Rejects non-canonical VAs first (bits 48..63 must equal bit 47).
- Masks `cr3`/entries with bits 12..51 (ignoring low bits); `P=0` at level L → `NotPresent { level: L }` (checked before PS).
- PS at level 4 → `Reserved { level: 4 }`; PS at level 3 → 1 GiB page (frame from bits 30..51, offset `va & 0x3_FFFF_FFFF`); PS at level 2 → 2 MiB page (bits 21..51, offset `va & 0x1_FFFFF`); bit 7 at level 1 is ignored (PAT).
- Combines permissions (RW, U/S, NX) across every level walked; `phys` = frame base | offset.

One notable fix during development: the huge-page address masks were originally written as hex literals and had a bit-placement typo. I rewrote them as computed constants (`((1u64 << 52) - 1) & !((1u64 << 30) - 1)` and similarly for 21/12), verified against explicit bit arithmetic, then exercised the 1 GiB path, Reserved/NotPresent at levels 4/3, upper-half canonical VA, 2 MiB permission combination, and an NX-on-level-4 case via a temporary test (deleted afterward). Final `cargo test`: 3/3 tests pass, `tests/` and `src/` unchanged except `src/lib.rs`; public API untouched.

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

const P: u64 = 1 << 0;
const RW: u64 = 1 << 1;
const US: u64 = 1 << 2;
const PS: u64 = 1 << 7;
const NX: u64 = 1 << 63;

const TABLE_MASK: u64 = ((1u64 << 52) - 1) & !((1u64 << 12) - 1); // bits 12..51
const PAGE1GIB_MASK: u64 = ((1u64 << 52) - 1) & !((1u64 << 30) - 1); // bits 30..51
const PAGE2MIB_MASK: u64 = ((1u64 << 52) - 1) & !((1u64 << 21) - 1); // bits 21..51

fn combine(entry: u64, writable: &mut bool, user: &mut bool, executable: &mut bool) {
    *writable &= entry & RW != 0;
    *user &= entry & US != 0;
    *executable &= entry & NX == 0;
}

pub fn translate(cr3: u64, va: u64, read: impl Fn(u64) -> u64) -> Result<Translation, Fault> {
    // Non-canonical check: bits 48..63 must equal bit 47.
    let sign = (va >> 47) & 1;
    if (va >> 48) != sign * 0xFFFF {
        return Err(Fault::NonCanonical);
    }

    let mut writable = true;
    let mut user = true;
    let mut executable = true;

    // Level 4 (PML4)
    let e4 = read((cr3 & TABLE_MASK) + (((va >> 39) & 0x1FF) * 8));
    if e4 & P == 0 {
        return Err(Fault::NotPresent { level: 4 });
    }
    if e4 & PS != 0 {
        return Err(Fault::Reserved { level: 4 });
    }
    combine(e4, &mut writable, &mut user, &mut executable);

    // Level 3 (PDPT)
    let e3 = read((e4 & TABLE_MASK) + (((va >> 30) & 0x1FF) * 8));
    if e3 & P == 0 {
        return Err(Fault::NotPresent { level: 3 });
    }
    combine(e3, &mut writable, &mut user, &mut executable);
    if e3 & PS != 0 {
        let phys = (e3 & PAGE1GIB_MASK) | (va & 0x3_FFFF_FFFF);
        return Ok(Translation { phys, page_size: 1 << 30, writable, user, executable });
    }

    // Level 2 (PD)
    let e2 = read((e3 & TABLE_MASK) + (((va >> 21) & 0x1FF) * 8));
    if e2 & P == 0 {
        return Err(Fault::NotPresent { level: 2 });
    }
    combine(e2, &mut writable, &mut user, &mut executable);
    if e2 & PS != 0 {
        let phys = (e2 & PAGE2MIB_MASK) | (va & 0x1_FFFFF);
        return Ok(Translation { phys, page_size: 2 << 20, writable, user, executable });
    }

    // Level 1 (PT)
    let e1 = read((e2 & TABLE_MASK) + (((va >> 12) & 0x1FF) * 8));
    if e1 & P == 0 {
        return Err(Fault::NotPresent { level: 1 });
    }
    combine(e1, &mut writable, &mut user, &mut executable);

    let phys = (e1 & TABLE_MASK) | (va & 0xFFF);
    Ok(Translation { phys, page_size: 4096, writable, user, executable })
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
