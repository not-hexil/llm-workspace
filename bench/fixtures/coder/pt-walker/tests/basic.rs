mod common;
use common::*;
use pt_walker::{Fault, Translation, translate};

#[test]
fn four_k_page() {
    let va = 0x0000_7f3a_1234_5678u64;
    let [a, b, c, d] = idx(va);
    let mut m = Mem::default();
    m.set(0x1000, a, 0x2000 | P | RW | US);
    m.set(0x2000, b, 0x3000 | P | RW | US);
    m.set(0x3000, c, 0x4000 | P | RW | US);
    m.set(0x4000, d, 0xabc_d000 | P | US | NX);
    let t = translate(0x1000 | 0x5, va, m.reader()).unwrap();
    assert_eq!(t, Translation { phys: 0xabc_d678, page_size: 4096, writable: false, user: true, executable: false });
}

#[test]
fn two_mib_page() {
    let va = 0xffff_8000_0040_1234u64;
    let [a, b, c, _] = idx(va);
    let mut m = Mem::default();
    m.set(0x1000, a, 0x2000 | P | RW);
    m.set(0x2000, b, 0x3000 | P | RW);
    m.set(0x3000, c, 0x4000_0000 | P | RW | PS);
    let t = translate(0x1000, va, m.reader()).unwrap();
    assert_eq!(t.phys, 0x4000_0000 + (va & 0x1f_ffff));
    assert_eq!(t.page_size, 2 << 20);
    assert!(t.writable && !t.user && t.executable);
}

#[test]
fn faults() {
    assert_eq!(translate(0x1000, 0x0000_8000_0000_0000, |_| 0), Err(Fault::NonCanonical));
    assert_eq!(translate(0x1000, 0x1000, |_| 0), Err(Fault::NotPresent { level: 4 }));
}
