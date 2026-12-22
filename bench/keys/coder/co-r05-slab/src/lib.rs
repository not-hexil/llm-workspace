use std::ptr::NonNull;

pub const PAGE: usize = 4096;

pub trait PageSource {
    fn alloc_page(&mut self) -> Option<NonNull<u8>>;
    fn free_page(&mut self, page: NonNull<u8>);
}

/// Header at the start of every page.
#[repr(C)]
struct Head {
    free: *mut u8,      // embedded free list
    inuse: usize,
    prev: *mut Head,
    next: *mut Head,    // doubly linked list of partial/full pages
}

pub struct Slab<P: PageSource> {
    source: P,
    size: usize,
    first: usize,       // offset of first object
    per_page: usize,
    partial: *mut Head, // pages with at least one free object
    pages: usize,
    empty: Option<*mut Head>,
    all: Vec<NonNull<u8>>, // every page held, for Drop
}

impl<P: PageSource> Slab<P> {
    pub fn new(source: P, size: usize, align: usize) -> Self {
        assert!(size >= 1 && align.is_power_of_two() && align <= PAGE);
        let align = align.max(std::mem::align_of::<*mut u8>());
        let size = size.max(std::mem::size_of::<*mut u8>()).next_multiple_of(align);
        let first = std::mem::size_of::<Head>().next_multiple_of(align);
        assert!(first + size <= PAGE, "object does not fit in a page");
        let per_page = (PAGE - first) / size;
        Slab { source, size, first, per_page, partial: std::ptr::null_mut(), pages: 0, empty: None, all: Vec::new() }
    }

    unsafe fn unlink(&mut self, h: *mut Head) {
        unsafe {
            if !(*h).prev.is_null() { (*(*h).prev).next = (*h).next } else if self.partial == h { self.partial = (*h).next }
            if !(*h).next.is_null() { (*(*h).next).prev = (*h).prev }
            (*h).prev = std::ptr::null_mut();
            (*h).next = std::ptr::null_mut();
        }
    }
    unsafe fn push_partial(&mut self, h: *mut Head) {
        unsafe {
            (*h).prev = std::ptr::null_mut();
            (*h).next = self.partial;
            if !self.partial.is_null() { (*self.partial).prev = h }
            self.partial = h;
        }
    }

    fn new_page(&mut self) -> Option<*mut Head> {
        let nn = self.source.alloc_page()?;
        self.all.push(nn);
        let page = nn.as_ptr();
        self.pages += 1;
        let h = page as *mut Head;
        unsafe {
            let mut free = std::ptr::null_mut();
            for i in (0..self.per_page).rev() {
                let obj = page.add(self.first + i * self.size);
                (obj as *mut *mut u8).write(free);
                free = obj;
            }
            h.write(Head { free, inuse: 0, prev: std::ptr::null_mut(), next: std::ptr::null_mut() });
        }
        Some(h)
    }

    pub fn alloc(&mut self) -> Option<NonNull<u8>> {
        if self.partial.is_null() {
            let h = match self.empty.take() { Some(h) => h, None => self.new_page()? };
            unsafe { self.push_partial(h) };
        }
        let h = self.partial;
        unsafe {
            let obj = (*h).free;
            (*h).free = (obj as *mut *mut u8).read();
            (*h).inuse += 1;
            if (*h).free.is_null() {
                self.unlink(h);
            }
            NonNull::new(obj)
        }
    }

    /// # Safety
    /// `p` must have been returned by `alloc` on this slab and not freed since.
    pub unsafe fn free(&mut self, p: NonNull<u8>) {
        let obj = p.as_ptr();
        let h = (obj as usize & !(PAGE - 1)) as *mut Head;
        unsafe {
            let was_full = (*h).free.is_null();
            (obj as *mut *mut u8).write((*h).free);
            (*h).free = obj;
            (*h).inuse -= 1;
            if was_full {
                self.push_partial(h);
            }
            if (*h).inuse == 0 {
                self.unlink(h);
                if let Some(old) = self.empty.replace(h) {
                    let nn = NonNull::new_unchecked(old as *mut u8);
                    let i = self.all.iter().position(|&q| q == nn).unwrap();
                    self.all.swap_remove(i);
                    self.source.free_page(nn);
                    self.pages -= 1;
                }
            }
        }
    }

    pub fn pages(&self) -> usize {
        self.pages
    }
    pub fn source(&self) -> &P {
        &self.source
    }
}

impl<P: PageSource> Drop for Slab<P> {
    fn drop(&mut self) {
        for p in std::mem::take(&mut self.all) {
            self.source.free_page(p);
        }
    }
}
