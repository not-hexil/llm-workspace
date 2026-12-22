pub const FRAME: u64 = 4096;

pub struct FrameAllocator {
    base: u64,         // frame number of bit 0
    free: Vec<u64>,    // 1 = free
    usable: Vec<u64>,  // 1 = usable
    nfree: usize,
    hint: usize,       // word index where the lowest free frame may be
}

fn get(v: &[u64], i: usize) -> bool {
    v[i / 64] >> (i % 64) & 1 == 1
}
fn set(v: &mut [u64], i: usize, on: bool) {
    if on { v[i / 64] |= 1 << (i % 64) } else { v[i / 64] &= !(1 << (i % 64)) }
}

impl FrameAllocator {
    pub fn new(regions: &[(u64, u64)]) -> Self {
        let frames: Vec<(u64, u64)> = regions
            .iter()
            .map(|&(s, e)| (s.div_ceil(FRAME), e / FRAME))
            .filter(|&(s, e)| s < e)
            .collect();
        let base = frames.iter().map(|r| r.0).min().unwrap_or(0);
        let top = frames.iter().map(|r| r.1).max().unwrap_or(0);
        let n = (top - base) as usize;
        let words = n.div_ceil(64).max(1);
        let mut usable = vec![0u64; words];
        for &(s, e) in &frames {
            for f in s..e {
                set(&mut usable, (f - base) as usize, true);
            }
        }
        let nfree = usable.iter().map(|w| w.count_ones() as usize).sum();
        FrameAllocator { base, free: usable.clone(), usable, nfree, hint: 0 }
    }
    pub fn free_frames(&self) -> usize {
        self.nfree
    }
    pub fn alloc(&mut self) -> Option<u64> {
        for w in self.hint..self.free.len() {
            if self.free[w] != 0 {
                let i = w * 64 + self.free[w].trailing_zeros() as usize;
                set(&mut self.free, i, false);
                self.nfree -= 1;
                self.hint = w;
                return Some((self.base + i as u64) * FRAME);
            }
        }
        self.hint = self.free.len();
        None
    }
    pub fn alloc_contig(&mut self, frames: usize, align_frames: usize) -> Option<u64> {
        assert!(frames > 0 && align_frames.is_power_of_two());
        let n = self.free.len() * 64;
        let a = align_frames as u64;
        let mut f = self.base.div_ceil(a) * a;
        while ((f - self.base) as usize) + frames <= n {
            let i = (f - self.base) as usize;
            if let Some(bad) = (i..i + frames).rev().find(|&j| !get(&self.free, j)) {
                f = ((self.base + bad as u64 + 1).div_ceil(a)) * a;
                continue;
            }
            for j in i..i + frames {
                set(&mut self.free, j, false);
            }
            self.nfree -= frames;
            return Some(f * FRAME);
        }
        None
    }
    pub fn free(&mut self, addr: u64, frames: usize) {
        assert!(addr % FRAME == 0, "unaligned free");
        let f = addr / FRAME;
        assert!(f >= self.base, "not usable");
        let i = (f - self.base) as usize;
        assert!(i + frames <= self.free.len() * 64, "not usable");
        for j in i..i + frames {
            assert!(get(&self.usable, j), "not usable");
            assert!(!get(&self.free, j), "double free");
        }
        for j in i..i + frames {
            set(&mut self.free, j, true);
        }
        self.nfree += frames;
        self.hint = self.hint.min(i / 64);
    }
}
