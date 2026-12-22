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

Done. All tests pass with no warnings, and tests were not modified.

## Summary

Implemented the GPT reader in `src/lib.rs` (public API unchanged):

- **`crc32`** — standard reflected CRC-32 (poly `0xEDB88320`, init/xorout `0xFFFFFFFF`); verified against the known vector `0xCBF43926` and empty input `0`.
- **`read_header`** (private) — validates a header at a given LBA per the contract: `"EFI PART"` signature, `header_size` in `92..=sector`, header CRC over `header_size` bytes with the CRC field zeroed, `my_lba` matching the read LBA, entry size ≥ 128 and multiple of 8, entry array (LBA/count) lying inside the disk (with checked arithmetic against overflow), and entry-array CRC match. Returns parsed disk GUID + entry-array location.
- **`read_gpt`** — rejects disks with < 3 sectors as `NoGpt`; tries the primary header (LBA 1) first (`used_backup = false`), falls back to the backup at the last LBA (`used_backup = true`); if neither is valid, returns `NoGpt` when neither LBA carries the signature, else `Corrupt`.
- **`parse_partitions`** (private) — skips all-zero type GUIDs, keeps table order, and decodes names from UTF-16LE at bytes 56..128, truncating at the first NUL code unit with lossy decoding.

Verified with `cargo test` (3/3 pass) plus extra scratch checks for 4096-byte sectors, multi-sector entry arrays, the `Corrupt` path, backup-only fallback, and unused-entry skipping.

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

const SIG: [u8; 8] = *b"EFI PART";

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

/// Validated header info: where the entry array lives and how to interpret it.
struct HeaderInfo {
    disk_guid: [u8; 16],
    entries_off: usize,
    entry_size: usize,
    entry_count: usize,
}

/// Validate the header at `lba` and return parsed info, or `None` if invalid.
fn read_header(disk: &[u8], sector: usize, lba: u64) -> Option<HeaderInfo> {
    let off = (lba as usize).checked_mul(sector)?;
    let end = off.checked_add(sector)?;
    let h = disk.get(off..end)?;

    // Signature.
    if h[..8] != SIG {
        return None;
    }
    // header_size in 92..=sector.
    let header_size = u32::from_le_bytes(h[12..16].try_into().ok()?) as usize;
    if !(92..=sector).contains(&header_size) {
        return None;
    }
    // Header CRC over header_size bytes with the CRC field (16..20) zeroed.
    let stored_crc = u32::from_le_bytes(h[16..20].try_into().ok()?);
    let mut buf = h[..header_size].to_vec();
    buf[16..20].copy_from_slice(&0u32.to_le_bytes());
    if crc32(&buf) != stored_crc {
        return None;
    }
    // my_lba must match the LBA we read from.
    if u64::from_le_bytes(h[24..32].try_into().ok()?) != lba {
        return None;
    }
    // Entry size: >= 128 and multiple of 8.
    let entry_size = u32::from_le_bytes(h[84..88].try_into().ok()?);
    if entry_size < 128 || entry_size % 8 != 0 {
        return None;
    }
    let entry_count = u32::from_le_bytes(h[80..84].try_into().ok()?);
    let entries_lba = u64::from_le_bytes(h[72..80].try_into().ok()?);
    // Entry array must lie inside the disk.
    let entries_off = entries_lba.checked_mul(sector as u64)?;
    let entries_len = (entry_count as u64).checked_mul(entry_size as u64)?;
    if entries_off.checked_add(entries_len)? > disk.len() as u64 {
        return None;
    }
    let entries_off = entries_off as usize;
    let entries_len = entries_len as usize;
    // Entry-array CRC over count * entry_size bytes.
    let entries_crc = u32::from_le_bytes(h[88..92].try_into().ok()?);
    if crc32(&disk[entries_off..entries_off + entries_len]) != entries_crc {
        return None;
    }

    Some(HeaderInfo {
        disk_guid: h[56..72].try_into().ok()?,
        entries_off,
        entry_size: entry_size as usize,
        entry_count: entry_count as usize,
    })
}

fn parse_partitions(disk: &[u8], h: &HeaderInfo) -> Vec<Partition> {
    let mut out = Vec::new();
    for i in 0..h.entry_count {
        let base = h.entries_off + i * h.entry_size;
        let e = &disk[base..base + h.entry_size];
        let type_guid: [u8; 16] = e[..16].try_into().unwrap();
        if type_guid == [0u8; 16] {
            continue; // unused entry
        }
        let unique_guid: [u8; 16] = e[16..32].try_into().unwrap();
        let first_lba = u64::from_le_bytes(e[32..40].try_into().unwrap());
        let last_lba = u64::from_le_bytes(e[40..48].try_into().unwrap());
        let attrs = u64::from_le_bytes(e[48..56].try_into().unwrap());
        let mut units: Vec<u16> = e[56..128]
            .chunks_exact(2)
            .map(|c| u16::from_le_bytes([c[0], c[1]]))
            .collect();
        if let Some(p) = units.iter().position(|&u| u == 0) {
            units.truncate(p);
        }
        out.push(Partition {
            type_guid,
            unique_guid,
            first_lba,
            last_lba,
            attrs,
            name: String::from_utf16_lossy(&units),
        });
    }
    out
}

pub fn read_gpt(disk: &[u8], sector: usize) -> Result<Gpt, Error> {
    if sector == 0 {
        return Err(Error::NoGpt);
    }
    let sectors = disk.len() / sector;
    if sectors < 3 {
        return Err(Error::NoGpt);
    }
    let last = (sectors - 1) as u64;

    if let Some(h) = read_header(disk, sector, 1) {
        let partitions = parse_partitions(disk, &h);
        return Ok(Gpt { disk_guid: h.disk_guid, partitions, used_backup: false });
    }
    if let Some(h) = read_header(disk, sector, last) {
        let partitions = parse_partitions(disk, &h);
        return Ok(Gpt { disk_guid: h.disk_guid, partitions, used_backup: true });
    }

    // Neither header is valid: NoGpt only when neither LBA carries the signature.
    let has_sig = |lba: u64| {
        let off = (lba as usize).saturating_mul(sector);
        disk.len() >= off + 8 && disk[off..off + 8] == SIG
    };
    if !has_sig(1) && !has_sig(last) {
        Err(Error::NoGpt)
    } else {
        Err(Error::Corrupt)
    }
}

```
