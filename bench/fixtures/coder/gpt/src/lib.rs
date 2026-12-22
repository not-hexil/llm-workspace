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
    let _ = data;
    todo!()
}

pub fn read_gpt(disk: &[u8], sector: usize) -> Result<Gpt, Error> {
    let _ = (disk, sector);
    todo!()
}
