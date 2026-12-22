use bounded_chan::*;
use std::sync::{atomic::{AtomicBool, Ordering::SeqCst}, mpsc, Arc};
use std::{thread, time::{Duration, Instant}};
const MS: fn(u64) -> Duration = Duration::from_millis;
fn within<R: Send + 'static>(f: impl FnOnce() -> R + Send + 'static) -> R {
    let (t, r) = mpsc::channel();
    thread::spawn(move || { let _ = t.send(f()); });
    r.recv_timeout(Duration::from_secs(20)).expect("deadlock or panic")
}
#[test] fn mpmc_delivers_everything_once() {
    let mut all = within(|| {
        let (tx, rx) = channel(3);
        let ps: Vec<_> = (0..4u32).map(|p| { let tx = tx.clone(); thread::spawn(move || for i in 0..5000 { tx.send(p * 5000 + i).unwrap(); }) }).collect();
        drop(tx);
        let cs: Vec<_> = (0..4).map(|_| { let rx = rx.clone(); thread::spawn(move || { let mut v = vec![]; while let Some(x) = rx.recv() { v.push(x) } v }) }).collect();
        for p in ps { p.join().unwrap(); }
        cs.into_iter().flat_map(|c| c.join().unwrap()).collect::<Vec<_>>()
    });
    all.sort(); assert_eq!(all, (0..20000).collect::<Vec<u32>>());
}
#[test] fn blocks_when_full_and_keeps_order() {
    within(|| {
        let (tx, rx) = channel(2); let sent = Arc::new(AtomicBool::new(false)); let s = sent.clone();
        let h = thread::spawn(move || { for i in 0..3 { tx.send(i).unwrap(); } s.store(true, SeqCst); });
        thread::sleep(MS(80)); assert!(!sent.load(SeqCst), "send did not block");
        assert_eq!((rx.recv(), rx.recv(), rx.recv(), rx.recv()), (Some(0), Some(1), Some(2), None)); h.join().unwrap();
    });
}
#[test] fn blocked_sender_wakes_when_receivers_go() {
    within(|| {
        let (tx, rx) = channel(1); tx.send(1).unwrap(); let tx2 = tx.clone();
        let hs = [thread::spawn(move || tx.send(2)), thread::spawn(move || tx2.send(3))];
        thread::sleep(MS(50)); let r2 = rx.clone(); drop(rx); drop(r2);
        let [a, b] = hs.map(|h| h.join().unwrap());
        assert_eq!((a, b), (Err(SendError(2)), Err(SendError(3))));
    });
}
#[test] fn blocked_receivers_wake_when_senders_go() {
    within(|| {
        let (tx, rx) = channel::<u8>(1); let tx2 = tx.clone(); let rx2 = rx.clone();
        let hs = [thread::spawn(move || rx.recv()), thread::spawn(move || rx2.recv())];
        thread::sleep(MS(50)); drop(tx); drop(tx2);
        for h in hs { assert_eq!(h.join().unwrap(), None); }
    });
}
#[test] fn timeout_is_total_and_queue_dropped() {
    within(|| {
        let (tx, rx) = channel(4); let t = Instant::now();
        assert_eq!(rx.recv_timeout(MS(60)), Err(Timeout)); let e = t.elapsed(); assert!(e >= MS(60) && e < MS(900));
        let a = Arc::new(()); tx.send(a.clone()).unwrap(); assert!(matches!(rx.recv_timeout(MS(60)), Ok(Some(_))));
        tx.send(a.clone()).unwrap(); tx.send(a.clone()).unwrap(); drop(rx);
        assert_eq!(Arc::strong_count(&a), 1, "queued items kept after the last receiver"); drop(tx);
        let (tx, rx) = channel::<u8>(1); drop(tx); assert_eq!(rx.recv_timeout(MS(50)), Ok(None));
    });
}
#[test] fn zero_capacity_panics() { assert!(std::panic::catch_unwind(|| { let _ = channel::<u8>(0); }).is_err()); }
