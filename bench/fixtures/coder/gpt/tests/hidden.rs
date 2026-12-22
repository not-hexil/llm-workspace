mod common;
use common::*;
use gpt::{Error, read_gpt};

#[test]
fn sector_4096() {
    let d = standard(4096);
    let g = read_gpt(&d, 4096).unwrap();
    assert_eq!(g.partitions.len(), 2);
    assert!(!g.used_backup);
}

#[test]
fn bad_primary_entries_use_backup() {
    let mut d = standard(512);
    d[2 * 512 + 60] ^= 0xff; // inside entry 0 name in the primary array
    let g = read_gpt(&d, 512).unwrap();
    assert!(g.used_backup);
    assert_eq!(g.partitions[0].name, "EFI system");
}

#[test]
fn both_corrupt() {
    let mut d = standard(512);
    let last = d.len() / 512 - 1;
    d[512 + 40] ^= 1;
    d[last * 512 + 40] ^= 1;
    assert_eq!(read_gpt(&d, 512), Err(Error::Corrupt));
}

#[test]
fn wrong_my_lba_rejected_even_with_good_crc() {
    // a primary header copied into the backup slot must not validate as backup
    let mut d = standard(512);
    let last = d.len() / 512 - 1;
    let primary: Vec<u8> = d[512..1024].to_vec();
    d[last * 512..last * 512 + 512].copy_from_slice(&primary);
    d[512 + 40] ^= 1; // break primary
    assert_eq!(read_gpt(&d, 512), Err(Error::Corrupt));
}

#[test]
fn big_entries_unicode_and_unused_slots() {
    let parts = [
        Part { ty: 0x0f, first: 40, last: 50, name: "Données-ü" },
        Part { ty: 0, first: 0, last: 0, name: "" },
        Part { ty: 0x0a, first: 60, last: 70, name: "abcdefghijklmnopqrstuvwxyz0123456789" },
    ];
    let d = image(512, 300, &parts, 8, 256);
    let g = read_gpt(&d, 512).unwrap();
    let names: Vec<&str> = g.partitions.iter().map(|p| p.name.as_str()).collect();
    assert_eq!(names, ["Données-ü", "abcdefghijklmnopqrstuvwxyz0123456789"]);
}

#[test]
fn hostile_headers_do_not_panic() {
    let base = standard(512);
    for off in [12usize, 72, 80, 84] {
        for v in [0u32, 1, 91, 93, 4096, 0x7fff_ffff, u32::MAX] {
            let mut d = base.clone();
            d[512 + off..512 + off + 4].copy_from_slice(&v.to_le_bytes());
            let _ = read_gpt(&d, 512);
        }
    }
    assert_eq!(read_gpt(&[0u8; 1000], 512), Err(Error::NoGpt));
}
