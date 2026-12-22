#![allow(dead_code)]
// Test-side disk image builder with its own CRC (independent of the crate under test).

pub fn crc(data: &[u8]) -> u32 {
    let mut c = 0xffff_ffffu32;
    for &b in data {
        c ^= b as u32;
        for _ in 0..8 {
            c = if c & 1 != 0 { (c >> 1) ^ 0xedb8_8320 } else { c >> 1 };
        }
    }
    !c
}

pub struct Part<'a> {
    pub ty: u8,
    pub first: u64,
    pub last: u64,
    pub name: &'a str,
}

pub fn guid(b: u8) -> [u8; 16] {
    [b; 16]
}

/// Disk of `sectors` sectors with primary + backup GPT.
pub fn image(sector: usize, sectors: u64, parts: &[Part], count: u32, esize: u32) -> Vec<u8> {
    let mut d = vec![0u8; sector * sectors as usize];
    let mut entries = vec![0u8; (count * esize) as usize];
    for (i, p) in parts.iter().enumerate() {
        let e = &mut entries[i * esize as usize..];
        e[..16].copy_from_slice(&guid(p.ty));
        e[16..32].copy_from_slice(&guid(0x40 + i as u8));
        e[32..40].copy_from_slice(&p.first.to_le_bytes());
        e[40..48].copy_from_slice(&p.last.to_le_bytes());
        e[48..56].copy_from_slice(&(i as u64).to_le_bytes());
        for (k, u) in p.name.encode_utf16().take(36).enumerate() {
            e[56 + 2 * k..58 + 2 * k].copy_from_slice(&u.to_le_bytes());
        }
    }
    let ecrc = crc(&entries);
    let esectors = entries.len().div_ceil(sector) as u64;
    let last = sectors - 1;
    for (my, alt, elba) in [(1u64, last, 2u64), (last, 1, last - esectors)] {
        let off = elba as usize * sector;
        d[off..off + entries.len()].copy_from_slice(&entries);
        let mut h = [0u8; 92];
        h[..8].copy_from_slice(b"EFI PART");
        h[8..12].copy_from_slice(&0x0001_0000u32.to_le_bytes());
        h[12..16].copy_from_slice(&92u32.to_le_bytes());
        h[24..32].copy_from_slice(&my.to_le_bytes());
        h[32..40].copy_from_slice(&alt.to_le_bytes());
        h[40..48].copy_from_slice(&(2 + esectors).to_le_bytes());
        h[48..56].copy_from_slice(&(last - esectors - 1).to_le_bytes());
        h[56..72].copy_from_slice(&guid(0xd1));
        h[72..80].copy_from_slice(&elba.to_le_bytes());
        h[80..84].copy_from_slice(&count.to_le_bytes());
        h[84..88].copy_from_slice(&esize.to_le_bytes());
        h[88..92].copy_from_slice(&ecrc.to_le_bytes());
        let hc = crc(&h);
        h[16..20].copy_from_slice(&hc.to_le_bytes());
        let off = my as usize * sector;
        d[off..off + 92].copy_from_slice(&h);
    }
    d
}

pub fn standard(sector: usize) -> Vec<u8> {
    image(sector, 256, &[
        Part { ty: 0xef, first: 34, last: 99, name: "EFI system" },
        Part { ty: 0x0f, first: 100, last: 200, name: "root" },
    ], 128, 128)
}
