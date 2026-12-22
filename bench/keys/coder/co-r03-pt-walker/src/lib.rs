#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Fault {
    NonCanonical,
    NotPresent { level: u8 },
    Reserved { level: u8 },
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Translation {
    pub phys: u64,
    pub page_size: u64,
    pub writable: bool,
    pub user: bool,
    pub executable: bool,
}

const ADDR: u64 = 0x000f_ffff_ffff_f000;

pub fn translate(cr3: u64, va: u64, read: impl Fn(u64) -> u64) -> Result<Translation, Fault> {
    if ((va as i64) << 16 >> 16) as u64 != va {
        return Err(Fault::NonCanonical);
    }
    let (mut w, mut u, mut x) = (true, true, true);
    let mut table = cr3 & ADDR;
    for level in (1..=4u8).rev() {
        let shift = 12 + 9 * (level as u64 - 1);
        let e = read(table + ((va >> shift) & 511) * 8);
        if e & 1 == 0 {
            return Err(Fault::NotPresent { level });
        }
        w &= e & 2 != 0;
        u &= e & 4 != 0;
        x &= e >> 63 == 0;
        let huge = e & (1 << 7) != 0 && level > 1;
        if huge && level == 4 {
            return Err(Fault::Reserved { level });
        }
        if huge || level == 1 {
            let size = 1u64 << shift;
            let base = e & ADDR & !(size - 1);
            return Ok(Translation { phys: base | (va & (size - 1)), page_size: size, writable: w, user: u, executable: x });
        }
        table = e & ADDR;
    }
    unreachable!()
}
