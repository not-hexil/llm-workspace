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

All tests pass. Summary of the implementation in `src/lib.rs`:

- **`crc32`**: standard reflected CRC-32 (poly `0xEDB88320`, init/xorout `0xFFFFFFFF`) — verified against the `123456789` vector.
- **`read_gpt`**:
  - Rejects disks with fewer than 3 sectors (`NoGpt`).
  - Parses the primary header at LBA 1 and the backup at the last LBA; a header is valid only if signature is `"EFI PART"`, `header_size` (offset 12) is in `92..=sector`, the header CRC (offset 16, computed over `header_size` bytes with the CRC field zeroed) matches, `my_lba` (offset 24) equals its LBA, entry size (offset 84) is `>= 128` and a multiple of 8, the entry array (LBA at 72, count at 80) lies inside the disk, and the entry-array CRC (offset 88, over `count*entry_size` bytes) matches.
  - Uses the primary if valid, otherwise the backup (`used_backup = true`); if neither is valid, returns `NoGpt` when neither LBA carries the signature, otherwise `Corrupt`.
  - Entries are read in table order; all-zero type GUIDs are skipped; names are decoded from UTF-16LE up to the first NUL, lossily.

Verified with the provided tests (3/3 pass) plus temporary edge-case checks (too-few-sectors, corrupt header CRC, bad header_size/entry_size, out-of-disk entry array, missing signatures, 4096-byte sectors) — all behaved per contract; temp test files were removed.

Public API (`Partition`, `Gpt`, `Error`, `crc32`, `read_gpt`) is unchanged.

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

pub fn crc32(data: &[u8]) -> u32 {
    let mut crc: u32 = 0xFFFF_FFFF;
    for &b in data {
        crc ^= b as u32;
        for _ in 0..8 {
            crc = if crc & 1 != 0 {
                (crc >> 1) ^ 0xEDB8_8320
            } else {
                crc >> 1
            };
        }
    }
    !crc
}

fn rd_u32(d: &[u8], off: usize) -> u32 {
    u32::from_le_bytes([d[off], d[off + 1], d[off + 2], d[off + 3]])
}

fn rd_u64(d: &[u8], off: usize) -> u64 {
    u64::from_le_bytes(d[off..off + 8].try_into().unwrap())
}

fn has_signature(disk: &[u8], sector: usize, lba: u64) -> bool {
    let off = lba as usize * sector;
    off + 8 <= disk.len() && &disk[off..off + 8] == b"EFI PART"
}

struct Header {
    disk_guid: [u8; 16],
    entries_lba: u64,
    count: u32,
    entry_size: u32,
}

/// Parse and validate the GPT header located at `lba`.
fn parse_header(disk: &[u8], sector: usize, lba: u64) -> Option<Header> {
    let off = lba as usize * sector;
    if off + 92 > disk.len() {
        return None;
    }
    if &disk[off..off + 8] != b"EFI PART" {
        return None;
    }
    let header_size = rd_u32(disk, off + 12);
    if header_size < 92 || header_size as u64 > sector as u64 {
        return None;
    }
    let stored_crc = rd_u32(disk, off + 16);
    let mut buf = disk[off..off + header_size as usize].to_vec();
    buf[16..20].fill(0);
    if crc32(&buf) != stored_crc {
        return None;
    }
    if rd_u64(disk, off + 24) != lba {
        return None;
    }
    let entry_size = rd_u32(disk, off + 84);
    if entry_size < 128 || entry_size % 8 != 0 {
        return None;
    }
    let entries_lba = rd_u64(disk, off + 72);
    let count = rd_u32(disk, off + 80);
    let total = (count as u64).checked_mul(entry_size as u64)?;
    let arr_off = entries_lba.checked_mul(sector as u64)? as u64;
    if arr_off.checked_add(total)? > disk.len() as u64 {
        return None;
    }
    let data = &disk[arr_off as usize..arr_off as usize + total as usize];
    if crc32(data) != rd_u32(disk, off + 88) {
        return None;
    }
    let mut disk_guid = [0u8; 16];
    disk_guid.copy_from_slice(&disk[off + 56..off + 72]);
    Some(Header {
        disk_guid,
        entries_lba,
        count,
        entry_size,
    })
}

fn parse_entry(disk: &[u8], base: usize, entry_size: usize) -> Partition {
    let e = &disk[base..base + entry_size];
    let mut name_chars: Vec<u16> = Vec::new();
    for k in 0..64 {
        let u = u16::from_le_bytes([e[56 + 2 * k], e[57 + 2 * k]]);
        if u == 0 {
            break;
        }
        name_chars.push(u);
    }
    Partition {
        type_guid: e[0..16].try_into().unwrap(),
        unique_guid: e[16..32].try_into().unwrap(),
        first_lba: rd_u64(e, 32),
        last_lba: rd_u64(e, 40),
        attrs: rd_u64(e, 48),
        name: String::from_utf16_lossy(&name_chars),
    }
}

pub fn read_gpt(disk: &[u8], sector: usize) -> Result<Gpt, Error> {
    if sector == 0 || disk.len() / sector < 3 {
        return Err(Error::NoGpt);
    }
    let nsectors = disk.len() / sector;
    let last_lba = (nsectors - 1) as u64;

    let primary = parse_header(disk, sector, 1);
    let backup = parse_header(disk, sector, last_lba);
    let (header, used_backup) = match (primary, backup) {
        (Some(h), _) => (h, false),
        (None, Some(h)) => (h, true),
        (None, None) => {
            if !has_signature(disk, sector, 1) && !has_signature(disk, sector, last_lba) {
                return Err(Error::NoGpt);
            }
            return Err(Error::Corrupt);
        }
    };

    let esize = header.entry_size as usize;
    let arr_off = (header.entries_lba as usize) * sector;
    let mut partitions = Vec::new();
    for i in 0..header.count {
        let base = arr_off + (i as usize) * esize;
        let e = &disk[base..base + esize];
        if e[..16].iter().all(|&b| b == 0) {
            continue;
        }
        partitions.push(parse_entry(disk, base, esize));
    }

    Ok(Gpt {
        disk_guid: header.disk_guid,
        partitions,
        used_backup,
    })
}

```
