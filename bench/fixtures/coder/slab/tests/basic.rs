mod common;
use common::TestPages;
use slab::Slab;

#[test]
fn alloc_write_free() {
    let mut s = Slab::new(TestPages::new(100), 48, 16);
    let mut ptrs = Vec::new();
    for i in 0..500u32 {
        let p = s.alloc().unwrap();
        assert_eq!(p.as_ptr() as usize % 16, 0);
        unsafe { std::ptr::write_bytes(p.as_ptr(), (i % 251) as u8, 48) };
        ptrs.push(p);
    }
    for (i, p) in ptrs.iter().enumerate() {
        let b = unsafe { std::slice::from_raw_parts(p.as_ptr(), 48) };
        assert!(b.iter().all(|&x| x == (i % 251) as u8), "object {i} corrupted");
    }
    for p in ptrs {
        unsafe { s.free(p) };
    }
    assert!(s.pages() <= 1);
}

#[test]
fn drop_returns_everything() {
    let mut s = Slab::new(TestPages::new(100), 100, 8);
    for _ in 0..300 {
        s.alloc().unwrap();
    }
    drop(s); // TestPages asserts nothing leaked
}
