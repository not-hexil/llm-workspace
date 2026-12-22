#![allow(dead_code)]
use std::collections::HashMap;

pub const P: u64 = 1;
pub const RW: u64 = 1 << 1;
pub const US: u64 = 1 << 2;
pub const PS: u64 = 1 << 7;
pub const NX: u64 = 1 << 63;

#[derive(Default)]
pub struct Mem(pub HashMap<u64, u64>);

impl Mem {
    pub fn set(&mut self, table: u64, index: u64, entry: u64) {
        self.0.insert(table + index * 8, entry);
    }
    pub fn reader(&self) -> impl Fn(u64) -> u64 + '_ {
        |a| *self.0.get(&a).unwrap_or(&0)
    }
}

pub fn idx(va: u64) -> [u64; 4] {
    [(va >> 39) & 511, (va >> 30) & 511, (va >> 21) & 511, (va >> 12) & 511]
}
