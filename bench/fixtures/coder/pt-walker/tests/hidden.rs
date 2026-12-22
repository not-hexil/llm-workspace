mod common;
use common::*;
use pt_walker::{Fault, translate};

#[test]
fn one_gib_page_with_pat_bit() {
    let va = 0x0000_0040_1234_5678u64; // pml4 0, pdpt 1
    let [a, b, _, _] = idx(va);
    let mut m = Mem::default();
    m.set(0x1000, a, 0x2000 | P | RW | US);
    // bit 12 (PAT for huge pages) must not leak into the address
    m.set(0x2000, b, 0x8_4000_0000 | (1 << 12) | P | RW | US | PS);
    let t = translate(0x1000, va, m.reader()).unwrap();
    assert_eq!(t.page_size, 1 << 30);
    assert_eq!(t.phys, 0x8_4000_0000 + (va & 0x3fff_ffff));
}

#[test]
fn pat_bit_at_level_one_is_not_huge() {
    let va = 0x0000_0000_0060_3000u64;
    let [a, b, c, d] = idx(va);
    let mut m = Mem::default();
    m.set(0x1000, a, 0x2000 | P | RW);
    m.set(0x2000, b, 0x3000 | P | RW);
    m.set(0x3000, c, 0x4000 | P | RW);
    m.set(0x4000, d, 0x77_7000 | P | RW | PS);
    let t = translate(0x1000, va, m.reader()).unwrap();
    assert_eq!((t.phys, t.page_size), (0x77_7000, 4096));
}

#[test]
fn ps_at_pml4_is_reserved() {
    let mut m = Mem::default();
    m.set(0x1000, 0, 0x2000 | P | PS);
    assert_eq!(translate(0x1000, 0x1234, m.reader()), Err(Fault::Reserved { level: 4 }));
}

#[test]
fn not_present_levels_and_permission_and() {
    let va = 0xffff_ffff_8020_0000u64;
    let [a, b, c, d] = idx(va);
    let mut m = Mem::default();
    m.set(0x1000, a, 0x2000 | P | RW | US);
    assert_eq!(translate(0x1000, va, m.reader()), Err(Fault::NotPresent { level: 3 }));
    m.set(0x2000, b, 0x3000 | P | US | NX); // read-only + NX high up
    assert_eq!(translate(0x1000, va, m.reader()), Err(Fault::NotPresent { level: 2 }));
    m.set(0x3000, c, 0x4000 | P | RW | US);
    assert_eq!(translate(0x1000, va, m.reader()), Err(Fault::NotPresent { level: 1 }));
    m.set(0x4000, d, 0x9000 | P | RW | US);
    let t = translate(0x1000, va | 0xff, m.reader()).unwrap();
    assert_eq!(t.phys, 0x90ff);
    assert!(!t.writable && t.user && !t.executable);
}

#[test]
fn high_address_bits_and_cr3_flags_ignored() {
    let va = 0x0000_0000_0000_5000u64;
    let mut m = Mem::default();
    m.set(0x7000, 0, 0x2000 | P | RW | (0x7ff << 52)); // available bits 52..62 set
    m.set(0x2000, 0, 0x3000 | P | RW);
    m.set(0x3000, 0, 0x4000 | P | RW);
    m.set(0x4000, 5, 0x000f_ffff_ffff_f000 | P);
    let t = translate(0x7000 | 0xfff, va, m.reader()).unwrap();
    assert_eq!(t.phys, 0x000f_ffff_ffff_f000);
}
