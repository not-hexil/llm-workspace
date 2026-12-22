# Task co-r09-kernel-int3

## Prompt

Write src/kernel.rs for a tiny x86_64 kernel (no_std, target x86_64-unknown-none): COM1 serial output,
an IDT, and an int3 (#BP) handler with an assembly entry stub. The requirements are in the module doc
comment of src/kernel.rs; src/main.rs and src/boot.rs are fixed. `./run.sh` builds the kernel, boots it
in QEMU and checks the serial output.

Files given to the model (read them under bench/): fixtures/coder/kernel-int3/src/kernel.rs, fixtures/coder/kernel-int3/src/main.rs, fixtures/coder/kernel-int3/run.sh

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Entry stub saves/restores all caller-saved registers and aligns the stack before the call
2. IDT gate built correctly: selector 0x08, type 0xE (interrupt gate) present, 64-bit offset split
3. Serial init sets DLAB/divisor/8N1 and print polls the THR-empty bit

## Answers

### Answer A

Automated tests: PASS

```
--- serial (qemu exit 33) ---
BOOT OK
INT3 #1 rip=0x100add
INT3 #2 rip=0x100b1d
REGS OK
RESUMED
---
PASS

```

Done. `./run.sh` passes with the expected serial output (`BOOT OK`, two `INT3 #n rip=0x...` lines, `REGS OK`, `RESUMED`).

## Summary

I implemented `src/kernel.rs` (the only file I touched) for the tiny x86_64 `no_std` kernel:

- **COM1 serial** — `serial_init()` programs port `0x3F8` for 115200 8N1 (divisor 1, FIFO on, DTR/RTS/OUT2). `print()` spins on the LSR transmitter-empty bit (0x20) and writes each byte to the THR. Added small `print_dec`/`print_hex` helpers for the handler output.
- **IDT** — a 256-entry static array of 16-byte 64-bit interrupt gates. `init()` fills vector 3 with the address of the assembly stub (selector `0x08`, `0x8E` = present/DPL3/interrupt gate), then loads it with `lidt`. Interrupts are never enabled (`int3` delivers regardless of IF).
- **`breakpoint()`** — a single `int3`.
- **#BP handler** — a `global_asm!` entry stub (`int3_stub`) that pushes all nine caller-saved registers (rax, rcx, rdx, rsi, rdi, r8–r11), loads the CPU-saved RIP into `rdi` (`[rsp+72]`), calls the Rust `int3_handler` with the stack 16-byte aligned, then pops and `iretq`s. The Rust side increments an `AtomicU64` counter and prints `INT3 #<n> rip=0x<hex>` in lowercase hex without leading zeros.

Notable gotchas I hit and fixed: this target's rustc integrated assembler uses **Intel syntax** (not AT&T) for `global_asm!`/inline asm, and it rejects `;`/`#` comments, so the stub is written in Intel syntax with no inline comments. Edition 2024 also required `unsafe extern` blocks, explicit `unsafe` around inline asm, and avoiding shared references to the `static mut` IDT.

File `src/kernel.rs` as left by the model:

```
//! Your code: COM1 serial output, an IDT, and a #BP (int3, vector 3) handler for a long-mode kernel.
//! The boot code (src/boot.rs) enters `kmain` (src/main.rs) in 64-bit mode with a GDT whose code
//! segment selector is 0x08, interrupts disabled, and an identity map of the first 1 GiB.
//! The target is x86_64-unknown-none (no std, no SSE, no red zone). No external crates.
//!
//! Required behaviour (checked over the serial port by run.sh):
//! - `init()`: initialise COM1 (I/O port 0x3F8) for 115200 baud, 8N1, then build a 256-entry IDT with a
//!   handler for vector 3, load it with `lidt`, and print "BOOT OK\n". Keep interrupts disabled.
//! - `print(s)`: write the string to COM1 (wait for the transmitter-empty bit in the line status register).
//! - `breakpoint()`: execute `int3` once.
//! - The vector-3 handler: an assembly entry stub (global_asm! or a naked function) that saves every
//!   caller-saved register (rax, rcx, rdx, rsi, rdi, r8-r11), keeps the stack 16-byte aligned for the
//!   call, calls a Rust function, restores the registers and returns with `iretq`. The Rust function
//!   prints "INT3 #<n> rip=0x<hex>\n", where n counts handler invocations from 1 and rip is the RIP saved
//!   in the interrupt stack frame (the address right after the int3 instruction), in lowercase hex
//!   without leading zeros.
//!
//! Expected serial output for the whole run:
//!   BOOT OK
//!   INT3 #1 rip=0x...
//!   INT3 #2 rip=0x...
//!   REGS OK
//!   RESUMED

use core::arch::asm;
use core::ptr::addr_of;
use core::sync::atomic::{AtomicU64, Ordering};

const COM1: u16 = 0x3F8;

const LSR_THRE: u8 = 0x20; // line status register: transmitter holding register empty

// ---------------------------------------------------------------------------
// COM1 serial
// ---------------------------------------------------------------------------

#[inline]
unsafe fn outb(port: u16, val: u8) {
    unsafe {
        asm!(
            "out dx, al",
            in("dx") port,
            in("al") val,
            options(nomem, nostack, preserves_flags),
        );
    }
}

#[inline]
unsafe fn inb(port: u16) -> u8 {
    let val: u8;
    unsafe {
        asm!(
            "in al, dx",
            out("al") val,
            in("dx") port,
            options(nomem, nostack),
        );
    }
    val
}

fn serial_init() {
    unsafe {
        outb(COM1 + 1, 0x00); // disable all interrupts
        outb(COM1 + 3, 0x80); // DLAB on: access divisor latches
        outb(COM1 + 0, 0x01); // divisor low: 115200 baud -> 1
        outb(COM1 + 1, 0x00); // divisor high
        outb(COM1 + 3, 0x03); // DLAB off, 8 data bits, no parity, 1 stop bit (8N1)
        outb(COM1 + 2, 0xC7); // enable FIFO, clear it, 14-byte trigger level
        outb(COM1 + 4, 0x0B); // DTR | RTS | OUT2
    }
}

pub fn print(s: &str) {
    for b in s.bytes() {
        unsafe {
            while inb(COM1 + 5) & LSR_THRE == 0 {} // wait for transmitter to be ready
            outb(COM1, b);
        }
    }
}

fn print_dec(n: u64) {
    let mut buf = [0u8; 20];
    let mut i = buf.len();
    let mut n = n;
    if n == 0 {
        print("0");
        return;
    }
    while n > 0 {
        i -= 1;
        buf[i] = b'0' + (n % 10) as u8;
        n /= 10;
    }
    print(unsafe { core::str::from_utf8_unchecked(&buf[i..]) });
}

fn print_hex(n: u64) {
    const DIGITS: &[u8; 16] = b"0123456789abcdef";
    let mut buf = [0u8; 16];
    let mut i = buf.len();
    let mut n = n;
    if n == 0 {
        print("0");
        return;
    }
    while n > 0 {
        i -= 1;
        buf[i] = DIGITS[(n & 0xf) as usize];
        n >>= 4;
    }
    print(unsafe { core::str::from_utf8_unchecked(&buf[i..]) });
}

// ---------------------------------------------------------------------------
// IDT
// ---------------------------------------------------------------------------

/// 64-bit interrupt gate descriptor (16 bytes).
#[repr(C)]
struct IdtGate {
    offset_low: u16,
    selector: u16,
    ist: u8,      // bits 0-2: IST index
    type_attr: u8, // P=1, DPL=3, type 0xE (32/64-bit interrupt gate)
    offset_mid: u16,
    offset_high: u32,
    _reserved: u32,
}

const EMPTY_GATE: IdtGate = IdtGate {
    offset_low: 0,
    selector: 0,
    ist: 0,
    type_attr: 0,
    offset_mid: 0,
    offset_high: 0,
    _reserved: 0,
};

static mut IDT: [IdtGate; 256] = [EMPTY_GATE; 256];

#[repr(C, packed)]
struct IdtPtr {
    limit: u16,
    base: u64,
}

// Assembly entry stub for vector 3: saves all caller-saved registers, calls
// `int3_handler(rip)` with the stack 16-byte aligned, restores and `iretq`s.
// Interrupt frame (pushed by the CPU): rip, cs, rflags, rsp, ss; rip sits at
// [rsp+72] after the nine register pushes below (9 * 8 = 72).
core::arch::global_asm!(
    r#"
    .section .text
    .code64
    .globl int3_stub
    int3_stub:
        push rax
        push rcx
        push rdx
        push rsi
        push rdi
        push r8
        push r9
        push r10
        push r11
        mov rdi, [rsp+72]
        call {handler}
        pop r11
        pop r10
        pop r9
        pop r8
        pop rdi
        pop rsi
        pop rdx
        pop rcx
        pop rax
        iretq
    "#,
    handler = sym int3_handler,
);

unsafe extern "C" {
    fn int3_stub();
}

static INT3_COUNT: AtomicU64 = AtomicU64::new(0);

#[unsafe(no_mangle)]
extern "C" fn int3_handler(rip: u64) {
    let n = INT3_COUNT.fetch_add(1, Ordering::Relaxed) + 1;
    print("INT3 #");
    print_dec(n);
    print(" rip=0x");
    print_hex(rip);
    print("\n");
}

pub fn init() {
    serial_init();

    let stub = int3_stub as *const () as u64;
    unsafe {
        IDT[3] = IdtGate {
            offset_low: stub as u16,
            selector: 0x0008, // kernel code segment from the boot GDT
            ist: 0,
            type_attr: 0x8E, // present, DPL 3, 64-bit interrupt gate
            offset_mid: (stub >> 16) as u16,
            offset_high: (stub >> 32) as u32,
            _reserved: 0,
        };
        let ptr = IdtPtr {
            limit: (256 * core::mem::size_of::<IdtGate>() - 1) as u16,
            base: addr_of!(IDT) as u64,
        };
        asm!(
            "lidt [{ptr}]",
            ptr = in(reg) &ptr as *const IdtPtr as u64,
            options(nostack, preserves_flags),
        );
    }
    // Interrupts stay disabled (no `sti` anywhere); int3 is delivered regardless of IF.
    print("BOOT OK\n");
}

pub fn breakpoint() {
    unsafe {
        asm!("int3", options(nostack, preserves_flags));
    }
}
```
