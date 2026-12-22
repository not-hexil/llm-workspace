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

All tests pass (3/3). 

**Summary** — implemented in `src/lib.rs`:
- **`crc32`**: bitwise reflected CRC-32 (poly 0xEDB88320, init/xorout 0xFFFFFFFF); returns 0 for empty input per the vector.
- **`read_gpt`**: rejects disks with <3 sectors (`NoGpt`); validates the header at LBA 1 and the last LBA (signature, header_size 92..=sector, header CRC with the CRC field zeroed, `my_lba` match, entry size ≥128 and multiple of 8, entry array bounds, entry-array CRC). Uses the primary if valid, else the backup; if neither, returns `Corrupt` when either LBA carries the "EFI PART" signature, else `NoGpt`.
- **Entries**: skips all-zero type GUIDs, keeps table order, decodes names from UTF-16LE up to the first NUL lossily. All field reads use checked arithmetic for bounds safety.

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
    let mut c = 0xffff_ffffu32;
    for &b in data {
        c ^= b as u32;
        for _ in 0..8 {
            c = if c & 1 != 0 { (c >> 1) ^ 0xedb8_8320 } else { c >> 1 };
        }
    }
    !c
}

fn u32le(b: &[u8]) -> u32 {
    u32::from_le_bytes(b.try_into().unwrap())
}

fn u64le(b: &[u8]) -> u64 {
    u64::from_le_bytes(b.try_into().unwrap())
}

/// Validate the header at `lba` and return (disk_guid, entries slice, entry_size).
fn parse_header(disk: &[u8], lba: u64, sector: usize) -> Option<([u8; 16], &[u8], usize)> {
    let off = lba.checked_mul(sector as u64)?;
    if off + sector as u64 > disk.len() as u64 {
        return None;
    }
    let off = off as usize;
    let h = &disk[off..off + sector];
    if &h[..8] != b"EFI PART" {
        return None;
    }
    let hsize = u32le(&h[12..16]) as usize;
    if !(92..=sector).contains(&hsize) {
        return None;
    }
    let stored_crc = u32le(&h[16..20]);
    let mut copy = h[..hsize].to_vec();
    copy[16..20].copy_from_slice(&[0u8; 4]);
    if crc32(&copy) != stored_crc {
        return None;
    }
    if u64le(&h[24..32]) != lba {
        return None;
    }
    let esize = u32le(&h[84..88]);
    if esize < 128 || esize % 8 != 0 {
        return None;
    }
    let elba = u64le(&h[72..80]);
    let count = u64::from(u32le(&h[80..84]));
    let nbytes = count.checked_mul(u64::from(esize))?;
    let eoff = elba.checked_mul(sector as u64)?.checked_add(nbytes)?;
    if eoff > disk.len() as u64 {
        return None;
    }
    let eoff = elba.checked_mul(sector as u64)? as usize;
    let entries = &disk[eoff..eoff + nbytes as usize];
    if crc32(entries) != u32le(&h[88..92]) {
        return None;
    }
    Some((h[56..72].try_into().unwrap(), entries, esize as usize))
}

fn build(disk: &[u8], lba: u64, sector: usize, used_backup: bool) -> Option<Gpt> {
    let (disk_guid, entries, esize) = parse_header(disk, lba, sector)?;
    let mut partitions = Vec::new();
    for i in 0..entries.len() / esize {
        let e = &entries[i * esize..(i + 1) * esize];
        let type_guid: [u8; 16] = e[..16].try_into().unwrap();
        if type_guid == [0u8; 16] {
            continue;
        }
        let unique_guid: [u8; 16] = e[16..32].try_into().unwrap();
        let first_lba = u64le(&e[32..40]);
        let last_lba = u64le(&e[40..48]);
        let attrs = u64le(&e[48..56]);
        let mut units = Vec::new();
        let mut k = 0;
        while 56 + 2 * (k + 1) <= 128 {
            let u = u16::from_le_bytes(e[56 + 2 * k..58 + 2 * k].try_into().unwrap());
            if u == 0 {
                break;
            }
            units.push(u);
            k += 1;
        }
        partitions.push(Partition {
            type_guid,
            unique_guid,
            first_lba,
            last_lba,
            attrs,
            name: String::from_utf16_lossy(&units),
        });
    }
    Some(Gpt {
        disk_guid,
        partitions,
        used_backup,
    })
}

pub fn read_gpt(disk: &[u8], sector: usize) -> Result<Gpt, Error> {
    let disk_sectors = disk.len() / sector;
    if disk_sectors < 3 {
        return Err(Error::NoGpt);
    }
    let last = disk_sectors as u64 - 1;

    if let Some(g) = build(disk, 1, sector, false) {
        return Ok(g);
    }
    if let Some(g) = build(disk, last, sector, true) {
        return Ok(g);
    }

    let has_sig = |lba: u64| -> bool {
        let off = lba as usize * sector;
        disk.get(off..off + 8) == Some(&b"EFI PART"[..])
    };
    if has_sig(1) || has_sig(last) {
        Err(Error::Corrupt)
    } else {
        Err(Error::NoGpt)
    }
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


running 6 tests
......
test result: ok. 6 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

Done. The GPT reader is implemented in `src/lib.rs` and all tests pass (`cargo test`: 3/3 plus the doc-test build is clean).

What was implemented:
- `crc32`: standard reflected CRC-32 (poly 0xEDB88320, init/xorout 0xFFFFFFFF), bit-by-bit.
- `read_gpt(disk, sector)`:
  - Returns `NoGpt` when the disk has fewer than 3 sectors.
  - Locates the primary header at LBA 1 and the backup header at the last LBA; validates each: "EFI PART" signature, header_size in 92..=sector, header CRC over the first `header_size` bytes with the CRC field zeroed, `my_lba` equals the LBA it was read from, entry size ≥ 128 and a multiple of 8, the entry array (LBA + count*size) lying inside the disk, and entry-array CRC over `count*entry_size` bytes.
  - Returns primary (`used_backup = false`) if valid, else backup (`used_backup = true`); if neither is valid, `NoGpt` when neither LBA carries the signature, otherwise `Corrupt`.
  - Parses entries (type GUID 0..16, unique GUID 16..32, first/last LBA, attributes, name at 56..128 as UTF-16LE stopped at the first NUL, lossy-decoded), skipping all-zero type GUIDs and preserving table order.

Also verified with a temporary scratch test (since removed) that a 4096-sector image reads correctly and empty/tiny disks return `Err`.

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
    let mut c = 0xffff_ffffu32;
    for &b in data {
        c ^= b as u32;
        for _ in 0..8 {
            c = if c & 1 != 0 { (c >> 1) ^ 0xedb8_8320 } else { c >> 1 };
        }
    }
    !c
}

/// Result of parsing a header sector at a given LBA.
/// `signature` records whether the LBA carries the "EFI PART" signature, regardless of validity.
struct Parsed {
    signature: bool,
    valid: bool,
    disk_guid: [u8; 16],
    partitions: Vec<Partition>,
}

fn parse_header(disk: &[u8], sector: usize, lba: u64) -> Parsed {
    let offset = lba as usize * sector;
    if offset + sector > disk.len() {
        return Parsed {
            signature: false,
            valid: false,
            disk_guid: [0u8; 16],
            partitions: Vec::new(),
        };
    }
    let sector_bytes = &disk[offset..offset + sector];
    let signature = sector_bytes[..8] == *b"EFI PART";

    let empty = Parsed {
        signature,
        valid: false,
        disk_guid: [0u8; 16],
        partitions: Vec::new(),
    };

    let header_size = u32::from_le_bytes(sector_bytes[12..16].try_into().unwrap()) as usize;
    if !signature || header_size < 92 || header_size > sector {
        return empty;
    }

    // Header CRC over header_size bytes with the CRC field zeroed.
    let stored_header_crc = u32::from_le_bytes(sector_bytes[16..20].try_into().unwrap());
    let mut buf = sector_bytes[..header_size].to_vec();
    buf[16..20].fill(0);
    if crc32(&buf) != stored_header_crc {
        return empty;
    }

    let my_lba = u64::from_le_bytes(sector_bytes[24..32].try_into().unwrap());
    if my_lba != lba {
        return empty;
    }

    let entry_size = u32::from_le_bytes(sector_bytes[84..88].try_into().unwrap());
    if entry_size < 128 || entry_size % 8 != 0 {
        return empty;
    }
    let entries_lba = u64::from_le_bytes(sector_bytes[72..80].try_into().unwrap());
    let entry_count = u32::from_le_bytes(sector_bytes[80..84].try_into().unwrap());

    let array_len = entry_count as u64 * entry_size as u64;
    let array_start = match entries_lba.checked_mul(sector as u64) {
        Some(v) => v,
        None => return empty,
    };
    let array_end = match array_start.checked_add(array_len) {
        Some(v) => v,
        None => return empty,
    };
    if array_end > disk.len() as u64 {
        return empty;
    }
    let array = &disk[array_start as usize..array_end as usize];

    let stored_array_crc = u32::from_le_bytes(sector_bytes[88..92].try_into().unwrap());
    if crc32(array) != stored_array_crc {
        return empty;
    }

    let disk_guid: [u8; 16] = sector_bytes[56..72].try_into().unwrap();
    let mut partitions = Vec::new();
    for i in 0..entry_count as usize {
        let entry = &array[i * entry_size as usize..(i + 1) * entry_size as usize];
        let type_guid: [u8; 16] = entry[0..16].try_into().unwrap();
        if type_guid.iter().all(|&b| b == 0) {
            continue;
        }
        let unique_guid: [u8; 16] = entry[16..32].try_into().unwrap();
        let first_lba = u64::from_le_bytes(entry[32..40].try_into().unwrap());
        let last_lba = u64::from_le_bytes(entry[40..48].try_into().unwrap());
        let attrs = u64::from_le_bytes(entry[48..56].try_into().unwrap());
        let units: Vec<u16> = entry[56..128]
            .chunks_exact(2)
            .map(|c| u16::from_le_bytes([c[0], c[1]]))
            .take_while(|&u| u != 0)
            .collect();
        let name = String::from_utf16_lossy(&units);
        partitions.push(Partition {
            type_guid,
            unique_guid,
            first_lba,
            last_lba,
            attrs,
            name,
        });
    }

    Parsed {
        signature,
        valid: true,
        disk_guid,
        partitions,
    }
}

pub fn read_gpt(disk: &[u8], sector: usize) -> Result<Gpt, Error> {
    let sectors = disk.len() / sector;
    if sectors < 3 {
        return Err(Error::NoGpt);
    }
    let last = (sectors - 1) as u64;

    let primary = parse_header(disk, sector, 1);
    if primary.valid {
        return Ok(Gpt {
            disk_guid: primary.disk_guid,
            partitions: primary.partitions,
            used_backup: false,
        });
    }

    let backup = parse_header(disk, sector, last);
    if backup.valid {
        return Ok(Gpt {
            disk_guid: backup.disk_guid,
            partitions: backup.partitions,
            used_backup: true,
        });
    }

    if !primary.signature && !backup.signature {
        Err(Error::NoGpt)
    } else {
        Err(Error::Corrupt)
    }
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


running 6 tests
......
test result: ok. 6 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


```

Implemented the GPT reader in `src/lib.rs`. All tests pass and the build is clean.

**What I implemented:**

- `crc32`: standard IEEE CRC-32 (reflected, poly `0xEDB88320`, init/xorout `0xFFFFFFFF`). Verified against the known vector `crc32(b"123456789") == 0xCBF43926` and empty input.
- `read_gpt`:
  - Returns `NoGpt` if the disk has fewer than 3 sectors.
  - Computes the last LBA as `disk.len().div_ceil(sector) - 1` for the backup header.
  - Validates primary (LBA 1) then backup (last LBA); returns the first valid one, setting `used_backup` accordingly.
  - `validate` checks, per the contract: "EFI PART" signature, `header_size` in `92..=sector`, header CRC (over `header_size` bytes with the CRC field zeroed), `my_lba` matching the LBA read from, `entry_size >= 128` and a multiple of 8, entry array lying inside the disk, and entry-array CRC.
  - Skips all-zero type GUID entries, keeps table order, decodes UTF-16LE names lossily until the first NUL.
  - Falls back to `Corrupt` if a header is invalid but an "EFI PART" signature is present at some location; otherwise `NoGpt`.

Public API (`Partition`, `Gpt`, `Error`, `crc32`, `read_gpt`) is unchanged. Tests: 3/3 passing.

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
    let mut c: u32 = 0xffff_ffff;
    for &b in data {
        c ^= b as u32;
        for _ in 0..8 {
            c = if c & 1 != 0 { (c >> 1) ^ 0xedb8_8320 } else { c >> 1 };
        }
    }
    !c
}

const HEADER_LEN: usize = 92;

fn read_name(bytes: &[u8]) -> String {
    let mut chars: Vec<u16> = Vec::new();
    let mut i = 0;
    while i + 2 <= bytes.len() {
        let u = u16::from_le_bytes([bytes[i], bytes[i + 1]]);
        if u == 0 {
            break;
        }
        chars.push(u);
        i += 2;
    }
    String::from_utf16_lossy(&chars)
}

/// Validate the GPT header located at `lba`. `expected_lba` is what `my_lba` must equal.
fn validate(disk: &[u8], sector: usize, lba: u64, expected_lba: u64) -> Option<Gpt> {
    let off = lba.checked_mul(sector as u64)? as usize;
    if off + HEADER_LEN > disk.len() {
        return None;
    }
    let h = &disk[off..off + HEADER_LEN];
    if &h[..8] != b"EFI PART" {
        return None;
    }
    let header_size = u32::from_le_bytes(h[12..16].try_into().unwrap()) as usize;
    if header_size < 92 || header_size > sector {
        return None;
    }
    let mut buf = disk[off..off + header_size].to_vec();
    buf[16..20].copy_from_slice(&0u32.to_le_bytes());
    if crc32(&buf) != u32::from_le_bytes(h[16..20].try_into().unwrap()) {
        return None;
    }
    let my_lba = u64::from_le_bytes(h[24..32].try_into().unwrap());
    if my_lba != expected_lba {
        return None;
    }
    let mut disk_guid = [0u8; 16];
    disk_guid.copy_from_slice(&h[56..72]);
    let entries_lba = u64::from_le_bytes(h[72..80].try_into().unwrap());
    let count = u32::from_le_bytes(h[80..84].try_into().unwrap()) as usize;
    let entry_size = u32::from_le_bytes(h[84..88].try_into().unwrap()) as usize;
    if entry_size < 128 || entry_size % 8 != 0 {
        return None;
    }
    let entries_len = count.checked_mul(entry_size)?;
    // Ensure the entry array lies inside the disk without overflowing usize.
    if entries_lba as u128 * sector as u128 > disk.len() as u128 {
        return None;
    }
    let eoff = entries_lba as usize * sector;
    let eend = eoff + entries_len;
    if eend > disk.len() {
        return None;
    }
    if crc32(&disk[eoff..eend]) != u32::from_le_bytes(h[88..92].try_into().unwrap()) {
        return None;
    }
    let mut partitions = Vec::new();
    for i in 0..count {
        let eo = eoff + i * entry_size;
        let e = &disk[eo..eo + 128];
        let mut type_guid = [0u8; 16];
        type_guid.copy_from_slice(&e[..16]);
        if type_guid == [0u8; 16] {
            continue;
        }
        let mut unique_guid = [0u8; 16];
        unique_guid.copy_from_slice(&e[16..32]);
        let first_lba = u64::from_le_bytes(e[32..40].try_into().unwrap());
        let last_lba = u64::from_le_bytes(e[40..48].try_into().unwrap());
        let attrs = u64::from_le_bytes(e[48..56].try_into().unwrap());
        let name = read_name(&e[56..128]);
        partitions.push(Partition {
            type_guid,
            unique_guid,
            first_lba,
            last_lba,
            attrs,
            name,
        });
    }
    Some(Gpt {
        disk_guid,
        partitions,
        used_backup: lba != 1,
    })
}

fn has_sig(disk: &[u8], sector: usize, lba: u64) -> bool {
    let off = lba as usize * sector;
    disk.get(off..off + 8) == Some(&b"EFI PART"[..])
}

pub fn read_gpt(disk: &[u8], sector: usize) -> Result<Gpt, Error> {
    if disk.len() < 3 * sector {
        return Err(Error::NoGpt);
    }
    let last_lba = (disk.len().div_ceil(sector) - 1) as u64;

    if let Some(g) = validate(disk, sector, 1, 1) {
        return Ok(g);
    }
    if let Some(g) = validate(disk, sector, last_lba, last_lba) {
        return Ok(g);
    }

    if !has_sig(disk, sector, 1) && !has_sig(disk, sector, last_lba) {
        Err(Error::NoGpt)
    } else {
        Err(Error::Corrupt)
    }
}

```
