use elf64::{Error, parse, symbols};
use std::collections::BTreeSet;
use std::process::Command;

fn dynsym_names(path: &str) -> (usize, BTreeSet<String>) {
    let out = Command::new("readelf").args(["--dyn-syms", "-W"]).arg(path).output().unwrap();
    let text = String::from_utf8_lossy(&out.stdout).into_owned();
    let rows: Vec<&str> = text.lines().filter(|l| {
        let t = l.trim_start();
        t.split(':').next().map_or(false, |n| !n.is_empty() && n.chars().all(|c| c.is_ascii_digit()))
    }).collect();
    let names = rows.iter().skip(1).filter_map(|r| r.split_whitespace().nth(7))
        .map(|n| n.split('@').next().unwrap().to_string()).filter(|n| !n.is_empty()).collect();
    (rows.len() - 1, names)
}

#[test]
fn dynamic_symbols_match_readelf() {
    let path = "/usr/bin/bash";
    let data = std::fs::read(path).unwrap();
    let elf = parse(&data).unwrap();
    let syms = symbols(&elf, &data).unwrap();
    let (count, names) = dynsym_names(path);
    assert_eq!(syms.len(), count);
    let got: BTreeSet<String> = syms.iter().map(|s| s.0.to_string()).filter(|n| !n.is_empty()).collect();
    assert_eq!(got, names);
}

#[test]
fn class_and_endianness() {
    let mut data = std::fs::read("/usr/bin/true").unwrap();
    data[4] = 1; // ELFCLASS32
    assert_eq!(parse(&data), Err(Error::Unsupported));
    data[4] = 2;
    data[5] = 2; // big-endian
    assert_eq!(parse(&data), Err(Error::Unsupported));
}

#[test]
fn mutations_never_panic() {
    let orig = std::fs::read("/usr/bin/true").unwrap();
    let shoff = u64::from_le_bytes(orig[0x28..0x30].try_into().unwrap()) as usize;
    let mut seed = 0x9e3779b97f4a7c15u64;
    let mut rnd = || {
        seed ^= seed << 13;
        seed ^= seed >> 7;
        seed ^= seed << 17;
        seed
    };
    for _ in 0..4000 {
        let mut d = orig.clone();
        for _ in 0..1 + rnd() % 6 {
            let pos = if rnd() % 2 == 0 { (rnd() % 0x400) as usize } else { shoff + (rnd() % (d.len() - shoff) as u64) as usize };
            let last = d.len() - 1;
            d[pos.min(last)] = rnd() as u8;
        }
        if let Ok(elf) = parse(&d) {
            let _ = symbols(&elf, &d);
        }
    }
    // absurd section header count/offset must not allocate or panic
    let mut d = orig.clone();
    d[0x3c..0x3e].copy_from_slice(&0xffffu16.to_le_bytes());
    d[0x28..0x30].copy_from_slice(&u64::MAX.to_le_bytes());
    assert!(parse(&d).is_err());
}
