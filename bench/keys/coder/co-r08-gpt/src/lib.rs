#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Partition {
    pub type_guid: [u8; 16],
    pub unique_guid: [u8; 16],
    pub first_lba: u64,
    pub last_lba: u64,
    pub attrs: u64,
    pub name: String,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Gpt {
    pub disk_guid: [u8; 16],
    pub partitions: Vec<Partition>,
    pub used_backup: bool,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Error {
    NoGpt,
    Corrupt,
}

pub fn crc32(data: &[u8]) -> u32 {
    static TABLE: std::sync::OnceLock<[u32; 256]> = std::sync::OnceLock::new();
    let t = TABLE.get_or_init(|| {
        let mut t = [0u32; 256];
        for i in 0..256u32 {
            let mut c = i;
            for _ in 0..8 {
                c = if c & 1 != 0 { (c >> 1) ^ 0xedb8_8320 } else { c >> 1 };
            }
            t[i as usize] = c;
        }
        t
    });
    !data.iter().fold(!0u32, |c, &b| t[((c ^ b as u32) & 0xff) as usize] ^ (c >> 8))
}

fn u32_at(b: &[u8], o: usize) -> u32 { u32::from_le_bytes(b[o..o + 4].try_into().unwrap()) }
fn u64_at(b: &[u8], o: usize) -> u64 { u64::from_le_bytes(b[o..o + 8].try_into().unwrap()) }

fn try_header(disk: &[u8], sector: usize, lba: u64) -> Option<Gpt> {
    let off = (lba as usize).checked_mul(sector)?;
    let h = disk.get(off..off.checked_add(sector)?)?;
    if &h[..8] != b"EFI PART" {
        return None;
    }
    let hsize = u32_at(h, 12) as usize;
    if !(92..=sector).contains(&hsize) {
        return None;
    }
    let mut copy = h[..hsize].to_vec();
    copy[16..20].fill(0);
    if crc32(&copy) != u32_at(h, 16) || u64_at(h, 24) != lba {
        return None;
    }
    let (elba, count, esize) = (u64_at(h, 72), u32_at(h, 80) as u64, u32_at(h, 84) as u64);
    if esize < 128 || esize % 8 != 0 {
        return None;
    }
    let start = elba.checked_mul(sector as u64)?;
    let len = count.checked_mul(esize)?;
    let end = start.checked_add(len)?;
    if end > disk.len() as u64 {
        return None;
    }
    let arr = &disk[start as usize..end as usize];
    if crc32(arr) != u32_at(h, 88) {
        return None;
    }
    let mut partitions = Vec::new();
    for e in arr.chunks_exact(esize as usize) {
        if e[..16].iter().all(|&b| b == 0) {
            continue;
        }
        let units: Vec<u16> = e[56..128].chunks_exact(2).map(|c| u16::from_le_bytes([c[0], c[1]]))
            .take_while(|&u| u != 0).collect();
        partitions.push(Partition {
            type_guid: e[..16].try_into().unwrap(),
            unique_guid: e[16..32].try_into().unwrap(),
            first_lba: u64_at(e, 32),
            last_lba: u64_at(e, 40),
            attrs: u64_at(e, 48),
            name: String::from_utf16_lossy(&units),
        });
    }
    Some(Gpt { disk_guid: h[56..72].try_into().unwrap(), partitions, used_backup: false })
}

pub fn read_gpt(disk: &[u8], sector: usize) -> Result<Gpt, Error> {
    let n = disk.len() / sector;
    if n < 3 {
        return Err(Error::NoGpt);
    }
    let last = (n - 1) as u64;
    if let Some(g) = try_header(disk, sector, 1) {
        return Ok(g);
    }
    if let Some(mut g) = try_header(disk, sector, last) {
        g.used_backup = true;
        return Ok(g);
    }
    let sig = |lba: u64| &disk[lba as usize * sector..lba as usize * sector + 8] == b"EFI PART";
    if sig(1) || sig(last) { Err(Error::Corrupt) } else { Err(Error::NoGpt) }
}
