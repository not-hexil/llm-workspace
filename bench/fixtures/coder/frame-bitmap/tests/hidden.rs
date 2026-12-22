use frame_bitmap::{FRAME, FrameAllocator};
use std::time::Instant;

#[test]
fn overlapping_regions_counted_once() {
    let a = FrameAllocator::new(&[(0, 8 * FRAME), (4 * FRAME, 12 * FRAME), (100, 200)]);
    assert_eq!(a.free_frames(), 12);
}

#[test]
#[should_panic]
fn free_of_hole_panics() {
    let mut a = FrameAllocator::new(&[(0, 4 * FRAME), (8 * FRAME, 12 * FRAME)]);
    for _ in 0..8 {
        a.alloc();
    }
    a.free(5 * FRAME, 1);
}

#[test]
#[should_panic]
fn unaligned_free_panics() {
    let mut a = FrameAllocator::new(&[(0, 4 * FRAME)]);
    a.alloc();
    a.free(10, 1);
}

#[test]
fn contig_never_crosses_hole() {
    let mut a = FrameAllocator::new(&[(0, 6 * FRAME), (7 * FRAME, 20 * FRAME)]);
    assert_eq!(a.alloc_contig(4, 2), Some(0));
    assert_eq!(a.alloc_contig(4, 2), Some(8 * FRAME));
}

#[test]
fn sixteen_gib_alloc_all_fast() {
    let start = 1u64 << 20;
    let end = start + (16u64 << 30);
    let mut a = FrameAllocator::new(&[(start, end)]);
    let n = ((end - start) / FRAME) as usize;
    assert_eq!(a.free_frames(), n);
    let t = Instant::now();
    let mut last = 0;
    for i in 0..n {
        let f = a.alloc().unwrap();
        if i > 0 {
            assert!(f > last);
        }
        last = f;
    }
    assert_eq!(a.alloc(), None);
    a.free(start + 12345 * FRAME, 1);
    assert_eq!(a.alloc(), Some(start + 12345 * FRAME));
    assert!(t.elapsed().as_secs_f64() < 5.0, "too slow: {:?}", t.elapsed());
}
