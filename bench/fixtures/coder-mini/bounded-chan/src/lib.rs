//! Bounded multi-producer multi-consumer channel, std only, no unsafe, no busy waiting.
//!
//! - `channel(cap)` panics if `cap == 0`. `Sender` and `Receiver` are both `Clone`.
//! - `send` blocks while `cap` items are queued. It returns the value back in `Err(SendError(v))` once every
//!   `Receiver` is dropped, also when it was already blocked at that moment.
//! - `recv` blocks while the queue is empty. Queued items are still delivered after every `Sender` is dropped;
//!   then it returns `None`, also when it was already blocked at that moment.
//! - `recv_timeout` is `recv` with an upper bound on the total wait: `Err(Timeout)` when it passes.
//! - Items leave in the order they were queued. When the last `Receiver` goes away, queued items are dropped.
use std::time::Duration;

#[derive(Debug, PartialEq, Eq)]
pub struct SendError<T>(pub T);
#[derive(Debug, PartialEq, Eq)]
pub struct Timeout;

pub struct Sender<T>(std::marker::PhantomData<T>);
pub struct Receiver<T>(std::marker::PhantomData<T>);

pub fn channel<T>(cap: usize) -> (Sender<T>, Receiver<T>) { todo!() }
impl<T> Sender<T> {
    pub fn send(&self, value: T) -> Result<(), SendError<T>> { todo!() }
}
impl<T> Receiver<T> {
    pub fn recv(&self) -> Option<T> { todo!() }
    pub fn recv_timeout(&self, d: Duration) -> Result<Option<T>, Timeout> { todo!() }
}
