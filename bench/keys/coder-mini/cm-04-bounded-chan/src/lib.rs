use std::{collections::VecDeque, sync::{Arc, Condvar, Mutex}, time::{Duration, Instant}};
#[derive(Debug, PartialEq, Eq)]
pub struct SendError<T>(pub T);
#[derive(Debug, PartialEq, Eq)]
pub struct Timeout;
struct St<T> { q: VecDeque<T>, tx: usize, rx: usize }
struct Sh<T> { m: Mutex<St<T>>, cap: usize, not_full: Condvar, not_empty: Condvar }
pub struct Sender<T>(Arc<Sh<T>>);
pub struct Receiver<T>(Arc<Sh<T>>);
pub fn channel<T>(cap: usize) -> (Sender<T>, Receiver<T>) {
    assert!(cap > 0);
    let s = Arc::new(Sh { m: Mutex::new(St { q: VecDeque::new(), tx: 1, rx: 1 }), cap, not_full: Condvar::new(), not_empty: Condvar::new() });
    (Sender(s.clone()), Receiver(s))
}
impl<T> Sender<T> {
    pub fn send(&self, value: T) -> Result<(), SendError<T>> {
        let mut g = self.0.not_full.wait_while(self.0.m.lock().unwrap(), |s| s.rx > 0 && s.q.len() >= self.0.cap).unwrap();
        if g.rx == 0 { return Err(SendError(value)); }
        g.q.push_back(value); drop(g); self.0.not_empty.notify_one(); Ok(())
    }
}
impl<T> Receiver<T> {
    pub fn recv(&self) -> Option<T> {
        let mut g = self.0.not_empty.wait_while(self.0.m.lock().unwrap(), |s| s.tx > 0 && s.q.is_empty()).unwrap();
        let v = g.q.pop_front(); drop(g); self.0.not_full.notify_one(); v
    }
    pub fn recv_timeout(&self, d: Duration) -> Result<Option<T>, Timeout> {
        let end = Instant::now() + d; let mut g = self.0.m.lock().unwrap();
        while g.tx > 0 && g.q.is_empty() {
            let left = end.saturating_duration_since(Instant::now());
            if left.is_zero() { return Err(Timeout); }
            g = self.0.not_empty.wait_timeout(g, left).unwrap().0;
        }
        let v = g.q.pop_front(); drop(g); self.0.not_full.notify_one(); Ok(v)
    }
}
impl<T> Clone for Sender<T> { fn clone(&self) -> Self { self.0.m.lock().unwrap().tx += 1; Sender(self.0.clone()) } }
impl<T> Clone for Receiver<T> { fn clone(&self) -> Self { self.0.m.lock().unwrap().rx += 1; Receiver(self.0.clone()) } }
impl<T> Drop for Sender<T> { fn drop(&mut self) { let mut g = self.0.m.lock().unwrap(); g.tx -= 1; if g.tx == 0 { drop(g); self.0.not_empty.notify_all(); } } }
impl<T> Drop for Receiver<T> { fn drop(&mut self) {
    let mut g = self.0.m.lock().unwrap(); g.rx -= 1;
    if g.rx == 0 { let q = std::mem::take(&mut g.q); drop(g); drop(q); self.0.not_full.notify_all(); } } }
