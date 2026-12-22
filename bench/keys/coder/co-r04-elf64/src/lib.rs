#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum Error {
    Truncated,
    BadMagic,
    Unsupported,
    Malformed,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Segment {
    pub kind: u32,
    pub flags: u32,
    pub offset: u64,
    pub vaddr: u64,
    pub filesz: u64,
    pub memsz: u64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Section<'a> {
    pub name: &'a str,
    pub kind: u32,
    pub addr: u64,
    pub offset: u64,
    pub size: u64,
    pub link: u32,
    pub entsize: u64,
}

#[derive(Debug, Clone, PartialEq, Eq)]
pub struct Elf<'a> {
    pub kind: u16,
    pub machine: u16,
    pub entry: u64,
    pub segments: Vec<Segment>,
    pub sections: Vec<Section<'a>>,
}

fn slice(d: &[u8], off: u64, len: u64) -> Result<&[u8], Error> {
    let off = usize::try_from(off).map_err(|_| Error::Truncated)?;
    let len = usize::try_from(len).map_err(|_| Error::Truncated)?;
    let end = off.checked_add(len).ok_or(Error::Malformed)?;
    d.get(off..end).ok_or(Error::Truncated)
}
fn u16_(d: &[u8], o: usize) -> u16 { u16::from_le_bytes(d[o..o + 2].try_into().unwrap()) }
fn u32_(d: &[u8], o: usize) -> u32 { u32::from_le_bytes(d[o..o + 4].try_into().unwrap()) }
fn u64_(d: &[u8], o: usize) -> u64 { u64::from_le_bytes(d[o..o + 8].try_into().unwrap()) }

fn cstr(d: &[u8], table_off: u64, table_size: u64, idx: u32) -> Result<&str, Error> {
    let t = slice(d, table_off, table_size)?;
    let s = t.get(idx as usize..).ok_or(Error::Malformed)?;
    let end = s.iter().position(|&b| b == 0).ok_or(Error::Malformed)?;
    std::str::from_utf8(&s[..end]).map_err(|_| Error::Malformed)
}

pub fn parse(data: &[u8]) -> Result<Elf<'_>, Error> {
    if data.len() < 16 {
        return Err(if data.len() >= 4 && &data[..4] != b"\x7fELF" { Error::BadMagic } else { Error::Truncated });
    }
    if &data[..4] != b"\x7fELF" {
        return Err(Error::BadMagic);
    }
    if data[4] != 2 || data[5] != 1 {
        return Err(Error::Unsupported);
    }
    let h = slice(data, 0, 64)?;
    let (phoff, shoff) = (u64_(h, 0x20), u64_(h, 0x28));
    let (phentsize, phnum) = (u16_(h, 0x36) as u64, u16_(h, 0x38) as u64);
    let (shentsize, shnum, shstrndx) = (u16_(h, 0x3a) as u64, u16_(h, 0x3c) as u64, u16_(h, 0x3e) as u64);
    let mut segments = Vec::new();
    if phnum > 0 {
        if phentsize < 56 {
            return Err(Error::Malformed);
        }
        let tab = slice(data, phoff, phentsize.checked_mul(phnum).ok_or(Error::Malformed)?)?;
        for i in 0..phnum as usize {
            let p = &tab[i * phentsize as usize..];
            segments.push(Segment { kind: u32_(p, 0), flags: u32_(p, 4), offset: u64_(p, 8), vaddr: u64_(p, 16),
                                    filesz: u64_(p, 32), memsz: u64_(p, 40) });
        }
    }
    let mut sections = Vec::new();
    if shnum > 0 {
        if shentsize < 64 {
            return Err(Error::Malformed);
        }
        let tab = slice(data, shoff, shentsize.checked_mul(shnum).ok_or(Error::Malformed)?)?;
        let ent = |i: u64| &tab[(i * shentsize) as usize..];
        if shstrndx >= shnum {
            return Err(Error::Malformed);
        }
        let st = ent(shstrndx);
        let (str_off, str_size) = (u64_(st, 0x18), u64_(st, 0x20));
        for i in 0..shnum {
            let s = ent(i);
            sections.push(Section { name: cstr(data, str_off, str_size, u32_(s, 0))?, kind: u32_(s, 4),
                                    addr: u64_(s, 0x10), offset: u64_(s, 0x18), size: u64_(s, 0x20),
                                    link: u32_(s, 0x28), entsize: u64_(s, 0x38) });
        }
    }
    Ok(Elf { kind: u16_(h, 0x10), machine: u16_(h, 0x12), entry: u64_(h, 0x18), segments, sections })
}

pub fn symbols<'a>(elf: &Elf<'a>, data: &'a [u8]) -> Result<Vec<(&'a str, u64)>, Error> {
    let tab = elf.sections.iter().find(|s| s.kind == 2).or_else(|| elf.sections.iter().find(|s| s.kind == 11));
    let Some(tab) = tab else { return Ok(Vec::new()) };
    if tab.entsize < 24 {
        return Err(Error::Malformed);
    }
    let strs = elf.sections.get(tab.link as usize).ok_or(Error::Malformed)?;
    let raw = slice(data, tab.offset, tab.size)?;
    let n = tab.size / tab.entsize;
    let mut out = Vec::new();
    for i in 1..n {
        let e = &raw[(i * tab.entsize) as usize..];
        out.push((cstr(data, strs.offset, strs.size, u32_(e, 0))?, u64_(e, 8)));
    }
    Ok(out)
}
