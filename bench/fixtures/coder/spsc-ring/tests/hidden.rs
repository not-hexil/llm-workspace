use spsc_ring::channel;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering};

struct D(Arc<AtomicUsize>);
impl Drop for D {
    fn drop(&mut self) {
        self.0.fetch_add(1, Ordering::SeqCst);
    }
}

#[test]
fn leftovers_dropped_exactly_once() {
    let n = Arc::new(AtomicUsize::new(0));
    {
        let (mut p, mut c) = channel::<D, 5>();
        for _ in 0..5 {
            assert!(p.push(D(n.clone())).is_ok());
        }
        let rejected = p.push(D(n.clone()));
        assert!(rejected.is_err());
        drop(rejected); // dropped here: 1
        drop(c.pop()); // 2
        drop(p);
        assert_eq!(n.load(Ordering::SeqCst), 2);
    } // consumer dropped: remaining 4 items
    assert_eq!(n.load(Ordering::SeqCst), 6);
}

#[test]
fn odd_capacity_wraps() {
    let (mut p, mut c) = channel::<usize, 3>();
    for round in 0..10_000 {
        for k in 0..3 {
            p.push(round * 3 + k).unwrap();
        }
        assert!(p.push(0).is_err());
        for k in 0..3 {
            assert_eq!(c.pop(), Some(round * 3 + k));
        }
        assert_eq!(c.pop(), None);
    }
}

#[test]
fn capacity_one_threads() {
    let (mut p, mut c) = channel::<String, 1>();
    let t = std::thread::spawn(move || {
        for i in 0..20_000 {
            let mut v = i.to_string();
            while let Err(back) = p.push(v) {
                v = back;
                std::thread::yield_now();
            }
        }
    });
    for i in 0..20_000 {
        loop {
            if let Some(s) = c.pop() {
                assert_eq!(s, i.to_string());
                break;
            }
            std::thread::yield_now();
        }
    }
    t.join().unwrap();
}
