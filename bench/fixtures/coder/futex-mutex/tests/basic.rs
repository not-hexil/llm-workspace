use futex_mutex::Mutex;
use std::sync::Arc;

#[test]
fn counter_under_contention() {
    let m = Arc::new(Mutex::new(0u64));
    let threads: Vec<_> = (0..8)
        .map(|_| {
            let m = m.clone();
            std::thread::spawn(move || {
                for _ in 0..200_000 {
                    *m.lock() += 1;
                }
            })
        })
        .collect();
    for t in threads {
        t.join().unwrap();
    }
    assert_eq!(*m.lock(), 1_600_000);
}

#[test]
fn try_lock() {
    let m = Mutex::new(5);
    let g = m.lock();
    assert!(m.try_lock().is_none());
    drop(g);
    assert_eq!(*m.try_lock().unwrap(), 5);
}

#[test]
fn rules_followed() {
    let src = include_str!("../src/lib.rs");
    assert!(src.contains("asm!"), "must issue the futex syscall with asm!");
    for banned in ["std::sync::Mutex", "RwLock", "Condvar", "park(", "parking_lot", "libc::"] {
        assert!(!src.contains(banned), "uses banned {banned}");
    }
}
