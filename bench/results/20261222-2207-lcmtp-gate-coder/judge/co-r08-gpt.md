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

Automated tests: FAIL

```

running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 3 tests
...
test result: ok. 3 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 0 tests

test result: ok. 0 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s


running 6 tests
..... 5/6
hostile_headers_do_not_panic --- FAILED

failures:

---- hostile_headers_do_not_panic stdout ----

thread 'hostile_headers_do_not_panic' (156) panicked at src/lib.rs:79:20:
range end index 93 out of range for slice of length 92
note: run with `RUST_BACKTRACE=1` environment variable to display a backtrace


failures:
    hostile_headers_do_not_panic

test result: FAILED. 5 passed; 1 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s

error: test failed, to rerun pass `--test hidden`

```

Done. All 3 tests pass and `tests/basic.rs` is restored to its original content.

## Summary

Implemented the GPT reader in `src/lib.rs`, keeping the public API (`crc32`, `read_gpt`, `Partition`, `Gpt`, `Error`) exactly as declared:

- **`crc32`** — bitwise CRC-32 (reflected, poly `0xEDB88320`, init/xorout `0xFFFFFFFF`); verified against the `123456789` vector.
- **`read_gpt(disk, sector)`** — rejects disks with fewer than 3 sectors as `NoGpt`; tries the primary header (LBA 1), then the backup (last LBA).
- **Header validation** (`parse_header`) — checks the `EFI PART` signature, `header_size` in `92..=sector`, header CRC over `header_size` bytes with the CRC field zeroed, `my_lba` matching the read LBA, entry size ≥ 128 and a multiple of 8, the entry array lying inside the disk (with checked arithmetic), and the entry-array CRC.
- **Selection semantics** — primary if valid (`used_backup = false`), else backup (`used_backup = true`); if neither is valid, `Corrupt` when either LBA carries the `EFI PART` signature, else `NoGpt`.
- **Entry parsing** — skips all-zero type GUIDs, preserves table order, decodes the UTF-16LE name (NUL-terminated, lossy) from bytes 56..128, and extracts LBAs/attributes/GUIDs at the specified offsets.

One bug caught during testing: the entry-array bounds check initially conflated the array's start offset with its end (panicking on the backup fallback path); fixed by computing start and end separately. Also smoke-tested the 4096-byte-sector path (temporary test removed afterward).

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

fn le32(b: &[u8]) -> u32 {
    u32::from_le_bytes(b.try_into().unwrap())
}

fn le64(b: &[u8]) -> u64 {
    u64::from_le_bytes(b.try_into().unwrap())
}

/// Validate and parse the header at `lba`. Returns None if the header is invalid.
fn parse_header(disk: &[u8], sector: usize, lba: u64, backup: bool) -> Option<Gpt> {
    let off = (lba as usize).checked_mul(sector)?;
    if disk.len() < off + 92 {
        return None;
    }
    let h = &disk[off..off + 92];
    if &h[..8] != b"EFI PART" {
        return None;
    }
    // Header size must be in 92..=sector.
    let hsize = le32(&h[12..16]) as usize;
    if hsize < 92 || hsize > sector {
        return None;
    }
    // Header CRC over hsize bytes with the CRC field zeroed.
    let hc = le32(&h[16..20]);
    let mut buf = h[..hsize].to_vec();
    buf[16..20].copy_from_slice(&[0u8; 4]);
    if crc32(&buf) != hc {
        return None;
    }
    // my_lba must match the LBA we read from.
    if le64(&h[24..32]) != lba {
        return None;
    }
    let elba = le64(&h[72..80]);
    let count = le32(&h[80..84]) as u128;
    let esize = le32(&h[84..88]) as usize;
    if esize < 128 || esize % 8 != 0 {
        return None;
    }
    // The entry array must lie inside the disk.
    let eoff = (elba as u128).checked_mul(sector as u128)?;
    let eend = eoff.checked_add(count.checked_mul(esize as u128)?)?;
    if eend > disk.len() as u128 {
        return None;
    }
    let entries = &disk[eoff as usize..eend as usize];
    if crc32(entries) != le32(&h[88..92]) {
        return None;
    }

    let disk_guid: [u8; 16] = h[56..72].try_into().unwrap();
    let mut partitions = Vec::new();
    for i in 0..count as usize {
        let e = &entries[i * esize..(i + 1) * esize];
        let type_guid: [u8; 16] = e[..16].try_into().unwrap();
        if type_guid == [0u8; 16] {
            continue; // unused entry
        }
        // Name: UTF-16LE at 56..128, terminated by the first NUL.
        let mut units = Vec::new();
        let mut k = 0;
        while k + 2 <= 72 {
            let u = u16::from_le_bytes([e[56 + 2 * k], e[57 + 2 * k]]);
            if u == 0 {
                break;
            }
            units.push(u);
            k += 1;
        }
        partitions.push(Partition {
            type_guid,
            unique_guid: e[16..32].try_into().unwrap(),
            first_lba: le64(&e[32..40]),
            last_lba: le64(&e[40..48]),
            attrs: le64(&e[48..56]),
            name: String::from_utf16_lossy(&units),
        });
    }
    Some(Gpt {
        disk_guid,
        partitions,
        used_backup: backup,
    })
}

pub fn read_gpt(disk: &[u8], sector: usize) -> Result<Gpt, Error> {
    let total = disk.len() / sector;
    if total < 3 {
        return Err(Error::NoGpt);
    }
    let last = total as u64 - 1;
    if let Some(gpt) = parse_header(disk, sector, 1, false) {
        return Ok(gpt);
    }
    if let Some(gpt) = parse_header(disk, sector, last, true) {
        return Ok(gpt);
    }
    // Neither valid: distinguish "no GPT at all" from corruption.
    let has_sig = |lba: u64| {
        let off = (lba as usize) * sector;
        disk.len() >= off + 8 && &disk[off..off + 8] == b"EFI PART"
    };
    if has_sig(1) || has_sig(last) {
        Err(Error::Corrupt)
    } else {
        Err(Error::NoGpt)
    }
}

```
