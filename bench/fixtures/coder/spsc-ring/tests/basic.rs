use spsc_ring::channel;

#[test]
fn fifo_and_full() {
    let (mut p, mut c) = channel::<u32, 4>();
    assert_eq!(c.pop(), None);
    for i in 0..4 {
        p.push(i).unwrap();
    }
    assert_eq!(p.push(99), Err(99));
    assert_eq!(p.len(), 4);
    assert_eq!(c.pop(), Some(0));
    p.push(4).unwrap();
    let got: Vec<u32> = std::iter::from_fn(|| c.pop()).collect();
    assert_eq!(got, vec![1, 2, 3, 4]);
    assert_eq!(c.len(), 0);
}

#[test]
fn threads_in_order() {
    const COUNT: u64 = 1_000_000;
    let (mut p, mut c) = channel::<u64, 64>();
    let t = std::thread::spawn(move || {
        for i in 0..COUNT {
            let mut v = i;
            loop {
                match p.push(v) {
                    Ok(()) => break,
                    Err(back) => {
                        v = back;
                        std::hint::spin_loop();
                    }
                }
            }
        }
    });
    let mut next = 0;
    while next < COUNT {
        if let Some(v) = c.pop() {
            assert_eq!(v, next);
            next += 1;
        } else {
            std::hint::spin_loop();
        }
    }
    t.join().unwrap();
}
