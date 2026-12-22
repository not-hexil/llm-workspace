mod common;
use common::TestPages;
use slab::Slab;
use std::collections::HashSet;

#[test]
fn tiny_objects_dense_and_distinct() {
    let mut s = Slab::new(TestPages::new(4), 1, 1);
    let mut seen = HashSet::new();
    // a page must hold at least (4096-64)/8 = 504 objects even when rounded up to a pointer
    for _ in 0..504 * 2 {
        let p = s.alloc().unwrap();
        assert!(seen.insert(p.as_ptr() as usize));
    }
    assert!(s.pages() <= 2);
}

#[test]
fn big_objects_and_exhaustion() {
    let mut s = Slab::new(TestPages::new(3), 2000, 64);
    let mut v = Vec::new();
    while let Some(p) = s.alloc() {
        assert_eq!(p.as_ptr() as usize % 64, 0);
        v.push(p);
        assert!(v.len() <= 6);
    }
    assert!(v.len() >= 3, "only {} objects from 3 pages", v.len()); // 2048-byte rounded objects: 1-2 per page
    for p in v.drain(..) {
        unsafe { s.free(p) };
    }
    assert!(s.pages() <= 1);
}

#[test]
fn keeps_only_one_empty_page() {
    let mut s = Slab::new(TestPages::new(1000), 512, 8);
    let ptrs: Vec<_> = (0..7 * 50).map(|_| s.alloc().unwrap()).collect();
    let held = s.pages();
    assert!(held <= 50 + 1 && held >= 44, "held {held}");
    for p in ptrs {
        unsafe { s.free(p) };
    }
    assert_eq!(s.pages(), 1);
    assert_eq!(s.source().live.len(), 1);
}

#[test]
fn reuse_after_free_interleaved() {
    let mut s = Slab::new(TestPages::new(1000), 24, 8);
    let mut live: Vec<(std::ptr::NonNull<u8>, u8)> = Vec::new();
    let mut seed = 12345u64;
    for step in 0..200_000u32 {
        seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1442695040888963407);
        if live.is_empty() || (seed >> 33) % 3 != 0 {
            let p = s.alloc().unwrap();
            let tag = step as u8;
            unsafe { std::ptr::write_bytes(p.as_ptr(), tag, 24) };
            live.push((p, tag));
        } else {
            let i = (seed >> 40) as usize % live.len();
            let (p, tag) = live.swap_remove(i);
            let b = unsafe { std::slice::from_raw_parts(p.as_ptr(), 24) };
            assert!(b.iter().all(|&x| x == tag));
            unsafe { s.free(p) };
        }
    }
    let total_live = live.len();
    assert!(s.pages() <= total_live / ((4096 - 64) / 24) + 2 + total_live / 10);
}

#[test]
#[should_panic]
fn object_too_big_panics() {
    let _ = Slab::new(TestPages::new(4), 5000, 8);
}
