use futex_mutex::Mutex;
use std::sync::Arc;
use std::time::{Duration, Instant};

fn cpu_seconds() -> f64 {
    let s = std::fs::read_to_string("/proc/self/stat").unwrap();
    let rest = &s[s.rfind(')').unwrap() + 2..];
    let f: Vec<&str> = rest.split_whitespace().collect();
    // fields after ")" start at index 3 (state) -> utime is field 14 -> f[11], stime f[12]
    (f[11].parse::<f64>().unwrap() + f[12].parse::<f64>().unwrap()) / 100.0
}

#[test]
fn waiters_sleep_instead_of_spinning() {
    let m = Arc::new(Mutex::new(0));
    let g = m.lock();
    let before = cpu_seconds();
    let threads: Vec<_> = (0..4)
        .map(|_| {
            let m = m.clone();
            std::thread::spawn(move || {
                *m.lock() += 1;
            })
        })
        .collect();
    std::thread::sleep(Duration::from_millis(600));
    drop(g);
    for t in threads {
        t.join().unwrap();
    }
    let used = cpu_seconds() - before;
    assert_eq!(*m.lock(), 4);
    assert!(used < 0.5, "waiters burned {used:.2}s of CPU in 0.6s: spinning instead of futex wait");
}

#[test]
fn handoff_storm_no_lost_wakeup() {
    // many short critical sections with many sleepers; a lost wake-up hangs this test
    let m = Arc::new(Mutex::new(Vec::new()));
    let t0 = Instant::now();
    let threads: Vec<_> = (0..16)
        .map(|i| {
            let m = m.clone();
            std::thread::spawn(move || {
                for k in 0..5_000 {
                    let mut g = m.lock();
                    g.push(i * 10_000 + k);
                    if k % 1000 == 0 {
                        std::thread::sleep(Duration::from_micros(200));
                    }
                }
            })
        })
        .collect();
    for t in threads {
        t.join().unwrap();
    }
    assert_eq!(m.lock().len(), 80_000);
    assert!(t0.elapsed() < Duration::from_secs(60));
}

#[test]
fn guard_across_threads_types() {
    fn is_sync<T: Sync + Send>() {}
    is_sync::<Mutex<Vec<u8>>>();
    let m = Mutex::new(String::from("a"));
    m.lock().push('b');
    assert_eq!(m.into_inner(), "ab");
}
