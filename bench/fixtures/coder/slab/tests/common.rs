#![allow(dead_code)]
use slab::{PAGE, PageSource};
use std::alloc::{Layout, alloc, dealloc};
use std::collections::HashSet;
use std::ptr::NonNull;

/// Counts outstanding pages; `limit` caps how many can be outstanding.
pub struct TestPages {
    pub live: HashSet<usize>,
    pub limit: usize,
    pub total_allocs: usize,
}

impl TestPages {
    pub fn new(limit: usize) -> Self {
        TestPages { live: HashSet::new(), limit, total_allocs: 0 }
    }
}

impl PageSource for TestPages {
    fn alloc_page(&mut self) -> Option<NonNull<u8>> {
        if self.live.len() >= self.limit {
            return None;
        }
        let p = unsafe { alloc(Layout::from_size_align(PAGE, PAGE).unwrap()) };
        self.live.insert(p as usize);
        self.total_allocs += 1;
        NonNull::new(p)
    }
    fn free_page(&mut self, page: NonNull<u8>) {
        assert!(self.live.remove(&(page.as_ptr() as usize)), "freed a page that is not live");
        unsafe { dealloc(page.as_ptr(), Layout::from_size_align(PAGE, PAGE).unwrap()) };
    }
}

impl Drop for TestPages {
    fn drop(&mut self) {
        // leaked pages would show up here
        assert!(self.live.is_empty() || std::thread::panicking(), "{} pages leaked", self.live.len());
    }
}
