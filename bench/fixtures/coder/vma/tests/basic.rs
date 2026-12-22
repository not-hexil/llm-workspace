use vma::{AddressSpace, Error, PAGE, Prot, Vma};

const RW: Prot = Prot { r: true, w: true, x: false };
const RX: Prot = Prot { r: true, w: false, x: true };

#[test]
fn map_split_merge() {
    let mut a = AddressSpace::new(0x10000, 0x100000);
    assert_eq!(a.map(None, 3 * PAGE, RW), Ok(0x10000));
    assert_eq!(a.map(None, 1, RW), Ok(0x13000)); // rounded to one page, merged with the first
    assert_eq!(a.vmas(), vec![Vma { start: 0x10000, end: 0x14000, prot: RW }]);
    a.protect(0x11000, PAGE, RX).unwrap();
    assert_eq!(a.vmas().len(), 3);
    a.unmap(0x12000, PAGE).unwrap();
    assert_eq!(a.vmas(), vec![
        Vma { start: 0x10000, end: 0x11000, prot: RW },
        Vma { start: 0x11000, end: 0x12000, prot: RX },
        Vma { start: 0x13000, end: 0x14000, prot: RW },
    ]);
    assert_eq!(a.map(None, PAGE, RW), Ok(0x12000)); // lowest gap
    a.protect(0x11000, PAGE, RW).unwrap();
    assert_eq!(a.vmas(), vec![Vma { start: 0x10000, end: 0x14000, prot: RW }]);
}

#[test]
fn errors() {
    let mut a = AddressSpace::new(0x10000, 0x20000);
    assert_eq!(a.map(None, 0, RW), Err(Error::Invalid));
    assert_eq!(a.map(Some(0x10001), PAGE, RW), Err(Error::Invalid));
    a.map(Some(0x15000), 2 * PAGE, RW).unwrap();
    assert_eq!(a.map(Some(0x16000), PAGE, RW), Err(Error::Overlap));
    assert_eq!(a.map(Some(0x1f000), 2 * PAGE, RW), Err(Error::NoSpace));
    assert_eq!(a.protect(0x14000, 2 * PAGE, RX), Err(Error::Invalid));
    assert_eq!(a.vmas().len(), 1);
}
