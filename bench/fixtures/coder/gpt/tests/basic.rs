mod common;
use common::*;
use gpt::{Error, crc32, read_gpt};

#[test]
fn crc_known_vector() {
    assert_eq!(crc32(b"123456789"), 0xcbf4_3926);
    assert_eq!(crc32(b""), 0);
}

#[test]
fn reads_primary() {
    let d = standard(512);
    let g = read_gpt(&d, 512).unwrap();
    assert!(!g.used_backup);
    assert_eq!(g.disk_guid, guid(0xd1));
    let names: Vec<&str> = g.partitions.iter().map(|p| p.name.as_str()).collect();
    assert_eq!(names, ["EFI system", "root"]);
    assert_eq!((g.partitions[1].first_lba, g.partitions[1].last_lba, g.partitions[1].attrs), (100, 200, 1));
    assert_eq!(g.partitions[0].type_guid, guid(0xef));
}

#[test]
fn falls_back_to_backup_and_reports_no_gpt() {
    let mut d = standard(512);
    d[512 + 30] ^= 1; // corrupt primary header (my_lba field) -> CRC mismatch
    assert!(read_gpt(&d, 512).unwrap().used_backup);
    assert_eq!(read_gpt(&vec![0u8; 512 * 64], 512), Err(Error::NoGpt));
}
