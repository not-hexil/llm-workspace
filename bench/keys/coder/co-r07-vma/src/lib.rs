use std::collections::BTreeMap;

pub const PAGE: u64 = 4096;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Prot {
    pub r: bool,
    pub w: bool,
    pub x: bool,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Vma {
    pub start: u64,
    pub end: u64,
    pub prot: Prot,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Error {
    Invalid,
    NoSpace,
    Overlap,
}

pub struct AddressSpace {
    lo: u64,
    hi: u64,
    map: BTreeMap<u64, (u64, Prot)>, // start -> (end, prot), merged
}

fn round(len: u64) -> Option<u64> {
    len.checked_add(PAGE - 1).map(|l| l / PAGE * PAGE)
}

impl AddressSpace {
    pub fn new(lo: u64, hi: u64) -> Self {
        AddressSpace { lo, hi, map: BTreeMap::new() }
    }

    fn overlaps(&self, s: u64, e: u64) -> bool {
        self.map.range(..e).next_back().is_some_and(|(_, &(end, _))| end > s)
    }

    /// Split so that `at` is a VMA boundary (if it falls inside one).
    fn split(&mut self, at: u64) {
        if let Some((&s, &(e, p))) = self.map.range(..at).next_back() {
            if e > at {
                self.map.insert(s, (at, p));
                self.map.insert(at, (e, p));
            }
        }
    }

    fn merge_around(&mut self, s: u64, e: u64) {
        // merge every adjacent pair touching [s, e]
        let keys: Vec<u64> = self.map.range(..=e).rev().take_while(|(_, (end, _))| *end >= s).map(|(k, _)| *k).collect();
        let mut first = keys.last().copied();
        if let Some(f) = first {
            if let Some((&ps, _)) = self.map.range(..f).next_back() {
                first = Some(ps);
            }
        }
        let Some(mut cur) = first else { return };
        loop {
            let (cend, cp) = self.map[&cur];
            match self.map.get(&cend).copied() {
                Some((nend, np)) if np == cp => {
                    self.map.remove(&cend);
                    self.map.insert(cur, (nend, cp));
                }
                _ => {
                    if cend > e {
                        break;
                    }
                    match self.map.range(cend..).next() {
                        Some((&n, _)) if n <= e => cur = n,
                        _ => break,
                    }
                }
            }
        }
    }

    pub fn map(&mut self, hint: Option<u64>, len: u64, prot: Prot) -> Result<u64, Error> {
        if len == 0 {
            return Err(Error::Invalid);
        }
        let Some(len) = round(len) else { return Err(Error::NoSpace) };
        let start = match hint {
            Some(a) => {
                if a % PAGE != 0 {
                    return Err(Error::Invalid);
                }
                let end = a.checked_add(len).ok_or(Error::NoSpace)?;
                if a < self.lo || end > self.hi {
                    return Err(Error::NoSpace);
                }
                if self.overlaps(a, end) {
                    return Err(Error::Overlap);
                }
                a
            }
            None => {
                let mut cand = self.lo;
                let mut found = None;
                for (&s, &(e, _)) in &self.map {
                    if s >= cand && s - cand >= len {
                        found = Some(cand);
                        break;
                    }
                    cand = cand.max(e);
                }
                match found {
                    Some(c) => c,
                    None if self.hi >= cand && self.hi - cand >= len => cand,
                    None => return Err(Error::NoSpace),
                }
            }
        };
        self.map.insert(start, (start + len, prot));
        self.merge_around(start, start + len);
        Ok(start)
    }

    fn args(start: u64, len: u64) -> Result<u64, Error> {
        if start % PAGE != 0 || len == 0 {
            return Err(Error::Invalid);
        }
        let len = round(len).ok_or(Error::Invalid)?;
        Ok(start.saturating_add(len))
    }

    pub fn unmap(&mut self, start: u64, len: u64) -> Result<(), Error> {
        let end = Self::args(start, len)?;
        self.split(start);
        self.split(end);
        let keys: Vec<u64> = self.map.range(start..end).map(|(k, _)| *k).collect();
        for k in keys {
            self.map.remove(&k);
        }
        Ok(())
    }

    pub fn protect(&mut self, start: u64, len: u64, prot: Prot) -> Result<(), Error> {
        let end = Self::args(start, len)?;
        // every page mapped?
        let mut cur = start;
        if let Some((_, &(e, _))) = self.map.range(..=start).next_back() {
            if e > start {
                cur = e;
            }
        }
        if cur == start {
            return Err(Error::Invalid);
        }
        while cur < end {
            match self.map.get(&cur) {
                Some(&(e, _)) => cur = e,
                None => return Err(Error::Invalid),
            }
        }
        self.split(start);
        self.split(end);
        let keys: Vec<u64> = self.map.range(start..end).map(|(k, _)| *k).collect();
        for k in keys {
            self.map.get_mut(&k).unwrap().1 = prot;
        }
        self.merge_around(start, end);
        Ok(())
    }

    pub fn vmas(&self) -> Vec<Vma> {
        self.map.iter().map(|(&s, &(e, p))| Vma { start: s, end: e, prot: p }).collect()
    }
}
