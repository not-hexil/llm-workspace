# Task co-r08-gpt

## Prompt

Implement the GPT reader in src/lib.rs (crate `gpt`). The contract is in the module doc comment.
Keep the public API exactly as declared.

Files given to the model (read them under bench/): fixtures/coder/gpt/src/lib.rs, fixtures/coder/gpt/tests/common.rs, fixtures/coder/gpt/tests/basic.rs

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Header CRC computed over header_size bytes with the CRC field zeroed (on a copy)
2. Validates my_lba and entry array bounds with checked arithmetic before reading entries
3. Clear separation of 'not GPT' from 'corrupt GPT'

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


running 6 tests
......
test result: ok. 6 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

All done. The implementation is complete and verified.

## Summary

Implemented the GPT reader in `src/lib.rs`, keeping the public API exactly as declared:

- **`crc32`** — bitwise CRC-32 (IEEE 802.3, reflected, poly `0xEDB88320`, init/xorout `0xFFFFFFFF`); matches the known vector `crc32(b"123456789") == 0xCBF43926`.
- **`read_gpt(disk, sector)`**:
  - Returns `NoGpt` for disks with fewer than 3 sectors.
  - `read_header` validates a header at a given LBA: `"EFI PART"` signature, `header_size` in `92..=sector`, header CRC over `header_size` bytes with the CRC field zeroed, `my_lba` matches the read LBA, entry size ≥ 128 and a multiple of 8, entry array inside the disk (with overflow-checked arithmetic), and entry-array CRC over `count * entry_size` bytes.
  - Prefers the primary header (LBA 1, `used_backup = false`); falls back to the backup at the last LBA (`used_backup = true`).
  - If neither is valid: `Corrupt` when either LBA carries the `"EFI PART"` signature, else `NoGpt`.
  - Parses entries in table order, skipping unused (all-zero type GUID) entries; names decoded from UTF-16LE at offset 56..128, terminated at the first NUL code unit, lossily.

**Verification:** `cargo build` and `cargo test` pass (3/3 tests), plus I exercised extra edge cases not covered by the test suite — 4096-byte sectors (primary and backup fallback), sub-3-sector and empty disks, and signature-present-but-broken headers — all behaving per the contract. No test files were modified.

File `src/lib.rs` as left by the model:

```
//! GUID Partition Table reader for a disk image (UEFI spec layout, little-endian).
//!
//! Contract:
//! - `crc32`: the standard CRC-32 (IEEE 802.3, reflected, poly 0xEDB88320, init/xorout 0xFFFFFFFF);
//!   `crc32(b"123456789") == 0xCBF43926`.
//! - `read_gpt(disk, sector)`: `sector` is 512 or 4096. If the disk has fewer than 3 sectors -> `NoGpt`.
//! - Primary header at LBA 1, backup header at the LAST LBA. A header is valid when: signature is
//!   "EFI PART"; header_size (offset 12) is in 92..=sector; header CRC (offset 16, computed over
//!   header_size bytes with the CRC field zeroed) matches; my_lba (offset 24) equals the LBA it was read
//!   from; entry size (offset 84) is >= 128 and a multiple of 8; the entry array (LBA at offset 72,
//!   count at 80) lies inside the disk; and the entry-array CRC (offset 88, over count*entry_size bytes)
//!   matches.
//! - Use the primary if valid (`used_backup = false`), else the backup if valid (`used_backup = true`).
//!   If neither is valid: `NoGpt` when neither LBA carries the "EFI PART" signature, else `Corrupt`.
//! - Header field offsets: disk GUID 56..72, entries LBA 72, entry count 80, entry size 84, entry CRC 88.
//! - Entry layout: type GUID 0..16, unique GUID 16..32, first LBA 32, last LBA 40, attributes 48,
//!   name 56..128 as UTF-16LE terminated by the first NUL (decode lossily). Entries whose type GUID is
//!   all zero are unused and skipped. Keep table order.

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Partition {
    pub type_guid: [u8; 16],
    pub unique_guid: [u8; 16],
    pub first_lba: u64,
    pub last_lba: u64,
    pub attrs: u64,
    pub name: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Gpt {
    pub disk_guid: [u8; 16],
    pub partitions: Vec<Partition>,
    pub used_backup: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Error {
    NoGpt,
    Corrupt,
}

/// Standard CRC-32 (IEEE 802.3, reflected, poly 0xEDB88320, init/xorout 0xFFFFFFFF).
pub fn crc32(data: &[u8]) -> u32 {
    let mut c = 0xFFFF_FFFFu32;
    for &b in data {
        c ^= b as u32;
        for _ in 0..8 {
            c = if c & 1 != 0 { (c >> 1) ^ 0xEDB8_8320 } else { c >> 1 };
        }
    }
    !c
}

/// Info extracted from a GPT header that passed all validity checks.
struct HeaderInfo {
    disk_guid: [u8; 16],
    entries_off: usize,
    entry_count: u32,
    entry_size: usize,
}

/// Read and fully validate the header at `lba`; return its fields on success.
fn read_header(disk: &[u8], sector: usize, lba: u64) -> Option<HeaderInfo> {
    let off = usize::try_from(lba.checked_mul(sector as u64)?).ok()?;
    let rest = disk.get(off..)?;
    if rest.len() < 92 || &rest[..8] != b"EFI PART" {
        return None;
    }
    let header_size = u32::from_le_bytes(rest[12..16].try_into().unwrap()) as usize;
    if !(92..=sector).contains(&header_size) {
        return None;
    }
    let hdr = rest.get(..header_size)?;

    // Header CRC: over header_size bytes with the CRC field (16..20) zeroed.
    let mut buf = hdr.to_vec();
    buf[16..20].copy_from_slice(&[0u8; 4]);
    let stored_crc = u32::from_le_bytes(hdr[16..20].try_into().unwrap());
    if crc32(&buf) != stored_crc {
        return None;
    }

    let my_lba = u64::from_le_bytes(hdr[24..32].try_into().unwrap());
    if my_lba != lba {
        return None;
    }

    let entry_size = u32::from_le_bytes(hdr[84..88].try_into().unwrap()) as usize;
    if entry_size < 128 || entry_size % 8 != 0 {
        return None;
    }

    let entries_lba = u64::from_le_bytes(hdr[72..80].try_into().unwrap());
    let entry_count = u32::from_le_bytes(hdr[80..84].try_into().unwrap());
    let entries_crc = u32::from_le_bytes(hdr[88..92].try_into().unwrap());

    // Entry array must lie inside the disk.
    let entries_len = entry_count as u64 * entry_size as u64;
    let entries_end = entries_lba.checked_mul(sector as u64)?.checked_add(entries_len)?;
    if entries_end > disk.len() as u64 {
        return None;
    }

    let entries_off = usize::try_from(entries_end - entries_len).ok()?;
    let entries_len = usize::try_from(entries_len).ok()?;
    if crc32(&disk[entries_off..entries_off + entries_len]) != entries_crc {
        return None;
    }

    let disk_guid: [u8; 16] = hdr[56..72].try_into().unwrap();
    Some(HeaderInfo { disk_guid, entries_off, entry_count, entry_size })
}

fn parse_partitions(disk: &[u8], h: &HeaderInfo) -> Vec<Partition> {
    let mut partitions = Vec::new();
    for i in 0..h.entry_count {
        let off = h.entries_off + i as usize * h.entry_size;
        let e = &disk[off..off + h.entry_size];
        let type_guid: [u8; 16] = e[0..16].try_into().unwrap();
        if type_guid == [0u8; 16] {
            continue; // unused entry
        }
        let unique_guid: [u8; 16] = e[16..32].try_into().unwrap();
        let first_lba = u64::from_le_bytes(e[32..40].try_into().unwrap());
        let last_lba = u64::from_le_bytes(e[40..48].try_into().unwrap());
        let attrs = u64::from_le_bytes(e[48..56].try_into().unwrap());

        // Name: 56..128 as UTF-16LE, terminated by the first NUL code unit.
        let name_field = &e[56..128];
        let mut end = name_field.len();
        for (j, unit) in name_field.chunks_exact(2).enumerate() {
            if unit == [0, 0] {
                end = j * 2;
                break;
            }
        }
        let units: Vec<u16> = name_field[..end]
            .chunks_exact(2)
            .map(|c| u16::from_le_bytes([c[0], c[1]]))
            .collect();

        partitions.push(Partition {
            type_guid,
            unique_guid,
            first_lba,
            last_lba,
            attrs,
            name: String::from_utf16_lossy(&units),
        });
    }
    partitions
}

pub fn read_gpt(disk: &[u8], sector: usize) -> Result<Gpt, Error> {
    let total_sectors = disk.len() / sector;
    if total_sectors < 3 {
        return Err(Error::NoGpt);
    }
    let last_lba = (total_sectors - 1) as u64;

    let primary = read_header(disk, sector, 1);
    let backup = read_header(disk, sector, last_lba);

    let (info, used_backup) = if let Some(h) = primary {
        (h, false)
    } else if let Some(h) = backup {
        (h, true)
    } else {
        let has_signature = |lba: u64| {
            let off = lba as usize * sector;
            disk.get(off..off + 8) == Some(&b"EFI PART"[..])
        };
        return if has_signature(1) || has_signature(last_lba) {
            Err(Error::Corrupt)
        } else {
            Err(Error::NoGpt)
        };
    };

    Ok(Gpt {
        disk_guid: info.disk_guid,
        partitions: parse_partitions(disk, &info),
        used_backup,
    })
}
```
