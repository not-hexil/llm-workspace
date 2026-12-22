use frame_bitmap::{FRAME, FrameAllocator};

#[test]
fn unaligned_regions_and_lowest_first() {
    // [0x1800, 0x5000) -> frames 0x2000, 0x3000, 0x4000 ; [0x10000, 0x12fff) -> 0x10000, 0x11000
    let mut a = FrameAllocator::new(&[(0x10000, 0x12fff), (0x1800, 0x5000)]);
    assert_eq!(a.free_frames(), 5);
    let got: Vec<u64> = std::iter::from_fn(|| a.alloc()).collect();
    assert_eq!(got, vec![0x2000, 0x3000, 0x4000, 0x10000, 0x11000]);
    assert_eq!(a.free_frames(), 0);
    a.free(0x3000, 1);
    assert_eq!(a.alloc(), Some(0x3000));
}

#[test]
fn contiguous_aligned() {
    let mut a = FrameAllocator::new(&[(0, 64 * FRAME)]);
    assert_eq!(a.alloc(), Some(0));
    // 4 frames aligned to 4 frames: frame 4 is the first candidate
    assert_eq!(a.alloc_contig(4, 4), Some(4 * FRAME));
    assert_eq!(a.alloc_contig(8, 8), Some(8 * FRAME));
    assert_eq!(a.alloc(), Some(FRAME));
    assert_eq!(a.alloc_contig(64, 1), None);
    a.free(4 * FRAME, 4);
    assert_eq!(a.alloc_contig(3, 1), Some(2 * FRAME));
}

#[test]
#[should_panic]
fn double_free_panics() {
    let mut a = FrameAllocator::new(&[(0, 16 * FRAME)]);
    let f = a.alloc().unwrap();
    a.free(f, 1);
    a.free(f, 1);
}
