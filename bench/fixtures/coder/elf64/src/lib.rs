//! Bounds-checked ELF64 parser (as used by a kernel's program loader, so it must never panic on
//! hostile input).
//!
//! Contract:
//! - Only ELFCLASS64 + little-endian files are supported; others -> `Error::Unsupported`.
//!   Wrong magic -> `Error::BadMagic`. Input shorter than a structure it needs -> `Error::Truncated`.
//!   Any other inconsistency (bad entry sizes, string index out of range, invalid UTF-8 name,
//!   offsets that overflow) -> `Error::Malformed` or `Error::Truncated`. NEVER panic, for any input.
//! - `parse` reads the file header, all program headers and all section headers. Section names come
//!   from the section-header string table (`e_shstrndx`). A file with `e_shnum == 0` has no sections.
//! - `symbols` returns `(name, value)` for every entry of `.symtab` if present, else `.dynsym`,
//!   skipping index 0, in table order. Names come from the string table named by the section's
//!   `sh_link`. Returns an empty Vec if neither table exists.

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

pub fn parse(data: &[u8]) -> Result<Elf<'_>, Error> {
    let _ = data;
    todo!()
}

pub fn symbols<'a>(elf: &Elf<'a>, data: &'a [u8]) -> Result<Vec<(&'a str, u64)>, Error> {
    let _ = (elf, data);
    todo!()
}
