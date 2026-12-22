use elf64::{Error, parse};
use std::process::Command;

fn readelf(args: &[&str], path: &str) -> String {
    let out = Command::new("readelf").args(args).arg(path).output().expect("readelf");
    String::from_utf8_lossy(&out.stdout).into_owned()
}

fn field(text: &str, key: &str) -> String {
    text.lines().find(|l| l.trim_start().starts_with(key)).unwrap().split(':').nth(1).unwrap().trim()
        .split_whitespace().next().unwrap().to_string()
}

#[test]
fn matches_readelf_header() {
    for path in ["/usr/bin/true", "/usr/bin/bash"] {
        let data = std::fs::read(path).unwrap();
        let elf = parse(&data).unwrap();
        let h = readelf(&["-h", "-W"], path);
        let entry = u64::from_str_radix(field(&h, "Entry point address").trim_start_matches("0x"), 16).unwrap();
        assert_eq!(elf.entry, entry, "{path}");
        assert_eq!(elf.segments.len(), field(&h, "Number of program headers").parse::<usize>().unwrap());
        assert_eq!(elf.sections.len(), field(&h, "Number of section headers").parse::<usize>().unwrap());
        assert!(elf.sections.iter().any(|s| s.name == ".text"));
        assert_eq!(elf.machine, 62);
    }
}

#[test]
fn prefixes_never_panic() {
    let data = std::fs::read("/usr/bin/true").unwrap();
    for n in 0..data.len().min(8192) {
        let _ = parse(&data[..n]);
    }
    assert_eq!(parse(&data[..10]), Err(Error::Truncated));
    assert_eq!(parse(b"\x7fELG................................................................"), Err(Error::BadMagic));
}
