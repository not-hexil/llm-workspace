use vma::{AddressSpace, Error, PAGE, Prot, Vma};
use std::time::Instant;

const PROTS: [Prot; 3] = [
    Prot { r: true, w: false, x: false },
    Prot { r: true, w: true, x: false },
    Prot { r: true, w: false, x: true },
];

struct Model {
    lo: u64,
    pages: Vec<Option<Prot>>,
}

impl Model {
    fn idx(&self, a: u64) -> usize {
        ((a - self.lo) / PAGE) as usize
    }
    fn vmas(&self) -> Vec<Vma> {
        let mut out: Vec<Vma> = Vec::new();
        for (i, p) in self.pages.iter().enumerate() {
            if let Some(p) = p {
                let s = self.lo + i as u64 * PAGE;
                match out.last_mut() {
                    Some(v) if v.end == s && v.prot == *p => v.end += PAGE,
                    _ => out.push(Vma { start: s, end: s + PAGE, prot: *p }),
                }
            }
        }
        out
    }
    fn lowest_fit(&self, n: usize) -> Option<usize> {
        let mut run = 0;
        for (i, p) in self.pages.iter().enumerate() {
            run = if p.is_none() { run + 1 } else { 0 };
            if run == n {
                return Some(i + 1 - n);
            }
        }
        None
    }
}

#[test]
fn random_ops_match_page_model() {
    let (lo, npages) = (0x4000_0000u64, 256usize);
    let mut a = AddressSpace::new(lo, lo + npages as u64 * PAGE);
    let mut m = Model { lo, pages: vec![None; npages] };
    let mut seed = 0xdeadbeefu64;
    let mut rnd = |n: u64| {
        seed = seed.wrapping_mul(6364136223846793005).wrapping_add(1);
        (seed >> 33) % n
    };
    for step in 0..20_000 {
        let start = lo + rnd(npages as u64 + 4) * PAGE;
        let len = rnd(12 * PAGE) + 1;
        let n = len.div_ceil(PAGE) as usize;
        let prot = PROTS[rnd(3) as usize];
        match rnd(4) {
            0 => {
                let want = m.lowest_fit(n);
                let got = a.map(None, len, prot);
                match want {
                    Some(i) => {
                        assert_eq!(got, Ok(lo + i as u64 * PAGE), "step {step}");
                        for p in &mut m.pages[i..i + n] { *p = Some(prot) }
                    }
                    None => assert_eq!(got, Err(Error::NoSpace), "step {step}"),
                }
            }
            1 => {
                let got = a.map(Some(start), len, prot);
                let i = m.idx(start);
                if i + n > npages {
                    assert_eq!(got, Err(Error::NoSpace), "step {step}");
                } else if m.pages[i..i + n].iter().any(|p| p.is_some()) {
                    assert_eq!(got, Err(Error::Overlap), "step {step}");
                } else {
                    assert_eq!(got, Ok(start), "step {step}");
                    for p in &mut m.pages[i..i + n] { *p = Some(prot) }
                }
            }
            2 => {
                a.unmap(start, len).unwrap();
                let i = m.idx(start);
                for p in m.pages.iter_mut().skip(i).take(n) { *p = None }
            }
            _ => {
                let got = a.protect(start, len, prot);
                let i = m.idx(start);
                if i + n <= npages && m.pages[i..i + n].iter().all(|p| p.is_some()) {
                    assert_eq!(got, Ok(()), "step {step}");
                    for p in &mut m.pages[i..i + n] { *p = Some(prot) }
                } else {
                    assert_eq!(got, Err(Error::Invalid), "step {step}");
                }
            }
        }
        assert_eq!(a.vmas(), m.vmas(), "state differs after step {step}");
    }
}

#[test]
fn many_vmas_fast() {
    let lo = 0x1000_0000u64;
    let n = 50_000u64;
    let mut a = AddressSpace::new(lo, lo + 2 * n * PAGE + PAGE);
    let t = Instant::now();
    for i in 0..n {
        a.map(Some(lo + 2 * i * PAGE), PAGE, PROTS[(i % 3) as usize]).unwrap();
    }
    for i in 0..n {
        a.protect(lo + 2 * i * PAGE, PAGE, PROTS[0]).unwrap();
    }
    for i in (0..n).step_by(2) {
        a.unmap(lo + 2 * i * PAGE, PAGE).unwrap();
    }
    assert_eq!(a.vmas().len(), (n / 2) as usize);
    assert!(t.elapsed().as_secs_f64() < 5.0, "too slow: {:?}", t.elapsed());
}

#[test]
fn huge_lengths_do_not_overflow() {
    let mut a = AddressSpace::new(0x1000, 0x10000);
    let p = PROTS[1];
    assert_eq!(a.map(Some(0x2000), u64::MAX - 0x1000, p), Err(Error::NoSpace));
    assert_eq!(a.map(None, u64::MAX, p), Err(Error::NoSpace));
    a.map(Some(0x2000), PAGE, p).unwrap();
    assert_eq!(a.unmap(0x1000, u64::MAX - 0x2000), Ok(()));
    assert!(a.vmas().is_empty());
}
