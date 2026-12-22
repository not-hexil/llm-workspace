use std::cell::UnsafeCell;
use std::mem::MaybeUninit;
use std::sync::Arc;
use std::sync::atomic::{AtomicUsize, Ordering::*};

#[repr(align(64))]
struct Pad(AtomicUsize);

struct Ring<T, const N: usize> {
    head: Pad, // next index to pop (monotonic)
    tail: Pad, // next index to push (monotonic)
    buf: [UnsafeCell<MaybeUninit<T>>; N],
}
unsafe impl<T: Send, const N: usize> Sync for Ring<T, N> {}
unsafe impl<T: Send, const N: usize> Send for Ring<T, N> {}

impl<T, const N: usize> Drop for Ring<T, N> {
    fn drop(&mut self) {
        let (mut h, t) = (*self.head.0.get_mut(), *self.tail.0.get_mut());
        while h != t {
            unsafe { (*self.buf[h % N].get()).assume_init_drop() };
            h = h.wrapping_add(1);
        }
    }
}

pub struct Producer<T, const N: usize> {
    ring: Arc<Ring<T, N>>,
}
pub struct Consumer<T, const N: usize> {
    ring: Arc<Ring<T, N>>,
}

pub fn channel<T, const N: usize>() -> (Producer<T, N>, Consumer<T, N>) {
    assert!(N >= 1);
    let ring = Arc::new(Ring {
        head: Pad(AtomicUsize::new(0)),
        tail: Pad(AtomicUsize::new(0)),
        buf: std::array::from_fn(|_| UnsafeCell::new(MaybeUninit::uninit())),
    });
    (Producer { ring: ring.clone() }, Consumer { ring })
}

impl<T, const N: usize> Producer<T, N> {
    pub fn push(&mut self, value: T) -> Result<(), T> {
        let r = &*self.ring;
        let t = r.tail.0.load(Relaxed);
        let h = r.head.0.load(Acquire);
        if t.wrapping_sub(h) == N {
            return Err(value);
        }
        unsafe { (*r.buf[t % N].get()).write(value) };
        r.tail.0.store(t.wrapping_add(1), Release);
        Ok(())
    }
    pub fn len(&self) -> usize {
        let r = &*self.ring;
        r.tail.0.load(Acquire).wrapping_sub(r.head.0.load(Acquire))
    }
}

impl<T, const N: usize> Consumer<T, N> {
    pub fn pop(&mut self) -> Option<T> {
        let r = &*self.ring;
        let h = r.head.0.load(Relaxed);
        let t = r.tail.0.load(Acquire);
        if h == t {
            return None;
        }
        let v = unsafe { (*r.buf[h % N].get()).assume_init_read() };
        r.head.0.store(h.wrapping_add(1), Release);
        Some(v)
    }
    pub fn len(&self) -> usize {
        let r = &*self.ring;
        r.tail.0.load(Acquire).wrapping_sub(r.head.0.load(Acquire))
    }
}
