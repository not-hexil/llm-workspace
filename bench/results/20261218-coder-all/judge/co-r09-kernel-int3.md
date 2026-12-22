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

Automated tests: FAIL

```
no changed file and no fenced code block in answer
```

I'll start by exploring the project structure.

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

pub fn init() {
    todo!()
}

pub fn print(s: &str) {
    let _ = s;
    todo!()
}

pub fn breakpoint() {
    todo!()
}

```

### Answer B

Automated tests: FAIL

```
no changed file and no fenced code block in answer
```

Let me check how the assembler handles the syntax in `global_asm!` by mimicking the boot code style, and test a memory-operand instruction.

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

pub fn init() {
    todo!()
}

pub fn print(s: &str) {
    let _ = s;
    todo!()
}

pub fn breakpoint() {
    todo!()
}

```

### Answer C

Automated tests: FAIL

```
no changed file and no fenced code block in answer
```

(no answer: empty)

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

pub fn init() {
    todo!()
}

pub fn print(s: &str) {
    let _ = s;
    todo!()
}

pub fn breakpoint() {
    todo!()
}

```

### Answer D

Automated tests: FAIL

```
no changed file and no fenced code block in answer
```

(no answer: empty)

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

pub fn init() {
    todo!()
}

pub fn print(s: &str) {
    let _ = s;
    todo!()
}

pub fn breakpoint() {
    todo!()
}

```

### Answer E

Automated tests: PASS

```
--- serial (qemu exit 33) ---
BOOT OK
INT3 #1 rip=0x1008bd
INT3 #2 rip=0x1008fd
REGS OK
RESUMED
---
PASS

```

`./run.sh` passes. Summary of what I implemented in `src/kernel.rs`:

- **`init()`**: Programs COM1 (0x3F8) for 115200 baud 8N1 with FIFO enabled, fills a 256-entry IDT with a `#BP` (vector 3) interrupt-gate entry pointing at the `bp_stub` assembly handler, loads it with `lidt`, and prints `BOOT OK`. Interrupts stay disabled throughout.
- **`print()` / helpers**: Writes bytes to COM1 polling the transmitter-empty bit in the LSR, plus lowercase hex/decimal formatting helpers with no leading zeros.
- **`breakpoint()`**: A single inline `int3`.
- **`bp_stub`** (`global_asm!`): Pushes all caller-saved registers (rax, rcx, rdx, rsi, rdi, r8–r11), loads the saved RIP from the CPU interrupt frame into `rdi` (rsp is 16-byte aligned at the `call`), calls the Rust `bp_handler`, then pops everything and `iretq`s — so the probe's registers survive intact (`REGS OK`).
- **`bp_handler`**: Prints `INT3 #<n> rip=0x<hex>` with an invocation counter.

All five expected serial lines (`BOOT OK`, two `INT3` lines with correct RIPs verified against `cc int3` in the disassembly, `REGS OK`, `RESUMED`) were produced, and QEMU exited with the expected status 33 → **PASS**.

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

use core::arch::{asm, global_asm};

const COM1: u16 = 0x3F8;
const LSR_THRE: u8 = 0x20; // line status register: transmitter holding register empty
const HEXDIGITS: &[u8; 16] = b"0123456789abcdef";

unsafe fn outb(port: u16, val: u8) {
    unsafe { asm!("out dx, al", in("dx") port, in("al") val, options(nomem, preserves_flags)) };
}

unsafe fn inb(port: u16) -> u8 {
    let val: u8;
    unsafe {
        asm!("in al, dx", out("al") val, in("dx") port, options(nomem, preserves_flags));
    }
    val
}

#[repr(C)]
#[derive(Clone, Copy)]
struct IdtGate {
    offset_low: u16,
    selector: u16,
    options: u16, // flags: P=1, DPL=0, type 0xE (32-bit interrupt gate)
    offset_mid: u16,
    offset_high: u32,
    reserved: u32,
}

impl IdtGate {
    const EMPTY: IdtGate = IdtGate {
        offset_low: 0,
        selector: 0,
        options: 0,
        offset_mid: 0,
        offset_high: 0,
        reserved: 0,
    };

    const fn handler(stub: u64) -> IdtGate {
        IdtGate {
            offset_low: stub as u16,
            selector: 0x08,
            options: 0x8E00, // present, DPL 0, interrupt gate
            offset_mid: (stub >> 16) as u16,
            offset_high: (stub >> 32) as u32,
            reserved: 0,
        }
    }
}

static mut IDT: [IdtGate; 256] = [IdtGate::EMPTY; 256];

#[repr(C, packed)]
struct Idtr {
    limit: u16,
    base: u64,
}

// Assembly entry stub for the #BP handler. Saves all caller-saved registers, passes the saved RIP
// (address right after the int3, i.e. the top of the CPU-pushed interrupt frame) in rdi to the Rust
// handler, restores the registers and returns with iretq.
global_asm!(
    r#"
.section .text
.code64
.global bp_stub
bp_stub:
    push rax
    push rcx
    push rdx
    push rsi
    push rdi
    push r8
    push r9
    push r10
    push r11
    mov rdi, [rsp + 72]   # saved RIP from the CPU interrupt frame (9 pushes = 72 bytes)
    call bp_handler       # rsp is 16-byte aligned here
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
"#
);

unsafe extern "C" {
    fn bp_stub();
}

/// Rust side of the vector-3 handler: prints "INT3 #<n> rip=0x<hex>\n".
#[unsafe(no_mangle)]
unsafe extern "C" fn bp_handler(rip: u64) {
    unsafe {
        static mut COUNT: u64 = 0;
        COUNT += 1;
        print("INT3 #");
        print_u64(COUNT);
        print(" rip=0x");
        print_hex(rip);
        print("\n");
    }
}

fn print_byte(b: u8) {
    unsafe {
        while inb(COM1 + 5) & LSR_THRE == 0 {}
        outb(COM1, b);
    }
}

fn print_hex(v: u64) {
    let mut started = false;
    for i in (0..16).rev() {
        let d = ((v >> (i * 4)) & 0xF) as usize;
        if d != 0 || i == 0 {
            started = true;
        }
        if started {
            print_byte(HEXDIGITS[d]);
        }
    }
}

fn print_u64(mut v: u64) {
    let mut buf = [0u8; 20];
    let mut i = buf.len();
    if v == 0 {
        print_byte(b'0');
        return;
    }
    while v > 0 {
        i -= 1;
        buf[i] = b'0' + (v % 10) as u8;
        v /= 10;
    }
    for &b in &buf[i..] {
        print_byte(b);
    }
}

pub fn init() {
    // COM1: 115200 baud (divisor 1), 8N1, enable FIFO.
    unsafe {
        outb(COM1 + 1, 0x00); // disable interrupts
        outb(COM1 + 3, 0x80); // DLAB on
        outb(COM1 + 0, 0x01); // divisor low
        outb(COM1 + 1, 0x00); // divisor high
        outb(COM1 + 3, 0x03); // DLAB off, 8N1
        outb(COM1 + 2, 0xC7); // enable FIFO, clear, 14-byte threshold
    }

    // Build the IDT with the #BP (vector 3) handler and load it.
    let stub = bp_stub as *const () as u64;
    unsafe {
        IDT[3] = IdtGate::handler(stub);
        let idtr = Idtr {
            limit: (256 * core::mem::size_of::<IdtGate>() - 1) as u16,
            base: core::ptr::addr_of!(IDT) as u64,
        };
        asm!("lidt [{}]", in(reg) &idtr, options(readonly, preserves_flags));
    }

    print("BOOT OK\n");
}

pub fn print(s: &str) {
    for &b in s.as_bytes() {
        print_byte(b);
    }
}

pub fn breakpoint() {
    unsafe { asm!("int3", options(nostack, preserves_flags)) };
}
```

### Answer F

Automated tests: FAIL

```
error[E0605]: non-primitive cast: `IDTR` as `*const IDTR`
   --> src/kernel.rs:155:45
    |
155 |                 core::slice::from_raw_parts(IDT_DESCRIPTOR as *const IDTR as *const u8, core::mem::size_of::<IDTR>())
    |                                             ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ invalid cast
    |
help: consider borrowing the value
    |
155 |                 core::slice::from_raw_parts(&IDT_DESCRIPTOR as *const IDTR as *const u8, core::mem::size_of::<IDTR>())
    |                                             +

For more information about this error, try `rustc --explain E0605`.
error: could not compile `kernel` (bin "kernel") due to 1 previous error
BUILD FAILED

```

The loaded IDTR shows garbage (limit 0x17, not 0xfff). Let me print the in-memory IDTR values (before load) to see if build_idt's writes are even correct. Let me view build_idt.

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

use core::arch::global_asm;

const COM1: u16 = 0x3F8;
const LSR_TEM: u8 = 0x20; // transmitter empty

#[inline]
unsafe fn outb(port: u16, val: u8) {
    unsafe {
        core::arch::asm!("out dx, eax", in("dx") port, in("eax") (val as u32));
    }
}

#[inline]
unsafe fn inb(port: u16) -> u8 {
    let v: u8;
    unsafe {
        core::arch::asm!("in al, dx", out("al") v, in("dx") port);
    }
    v
}

/// Initializes COM1 for 115200 baud, 8N1 and prints "BOOT OK".
pub fn init() {
    unsafe {
        // Disable all interrupts.
        outb(COM1 + 1, 0x00);
        // Enable DLAB to set the divisor.
        outb(COM1 + 3, 0x80);
        // Divisor = 1 -> 115200 baud (1.8432 MHz / 16 / 115200 = 1).
        outb(COM1 + 0, 0x01);
        outb(COM1 + 1, 0x00);
        // 8 bits, no parity, 1 stop bit; clear DLAB.
        outb(COM1 + 3, 0x03);
        // Enable and clear the FIFO.
        outb(COM1 + 2, 0xC7);
        // Set the modem control register.
        outb(COM1 + 4, 0x0B);
    }

    build_idt();

    // Diagnostic: dump the *loaded* IDTR (via hardware sgdt) as raw hex to COM1.
    {
        let mut buf: [u8; 6] = [0u8; 6];
        unsafe { core::arch::asm!("sgdt [{}]", in(reg) buf.as_mut_ptr()); }
        for &b in &buf {
            let hi = (b >> 4) as u8;
            let lo = (b & 0xf) as u8;
            let hc = if hi < 10 { b'0' + hi } else { b'A' + (hi - 10) };
            let lc = if lo < 10 { b'0' + lo } else { b'A' + (lo - 10) };
            unsafe { outb(COM1, hc); outb(COM1, lc); }
        }
    }

    print("BOOT OK\n");
}

/// Writes `s` to COM1.
pub fn print(s: &str) {
    for b in s.bytes() {
        print_byte(b);
    }
}

fn print_byte(b: u8) {
    unsafe {
        while inb(COM1 + 5) & LSR_TEM == 0 {}
        outb(COM1, b);
    }
}

/// Executes a single `int3`.
pub fn breakpoint() {
    unsafe { core::arch::asm!("int3") };
}

// ---------------------------------------------------------------------------
// IDT
// ---------------------------------------------------------------------------

#[repr(C, align(16))]
struct IDTEntry {
    offset_low: u16,
    selector: u16,
    zero: u8,
    type_attrs: u8,
    offset_mid: u16,
    offset_high: u32,
}

#[repr(C)]
struct IDTR {
    limit: u16,
    _pad: u16,
    base: u32,
}

static mut IDT: [IDTEntry; 256] = [CONST_IDT_ENTRY; 256];

const CONST_IDT_ENTRY: IDTEntry = IDTEntry {
    offset_low: 0,
    selector: 0x08,
    zero: 0,
    type_attrs: 0x8E, // interrupt gate, ring 0, present
    offset_mid: 0,
    offset_high: 0,
};

static mut IDT_DESCRIPTOR: IDTR = IDTR {
    limit: 0,
    _pad: 0,
    base: 0,
};

fn build_idt() {
    let stub = bp_stub_addr_val();
    unsafe {
        let idt = &mut *core::ptr::addr_of_mut!(IDT);
        for e in idt.iter_mut() {
            e.offset_low = (stub & 0xFFFF) as u16;
            e.selector = 0x08;
            e.zero = 0;
            e.type_attrs = 0x8E; // interrupt gate, ring 0, present
            e.offset_mid = ((stub >> 16) & 0xFFFF) as u16;
            e.offset_high = (stub >> 32) as u32;
        }
        IDT_DESCRIPTOR.limit = (256 * core::mem::size_of::<IDTEntry>() - 1) as u16;
        IDT_DESCRIPTOR.base = core::ptr::addr_of!(IDT) as *const _ as u32;
        {
            let raw: &[u8] = unsafe {
                core::slice::from_raw_parts(IDT_DESCRIPTOR as *const IDTR as *const u8, core::mem::size_of::<IDTR>())
            };
            print(" IN=");
            for &b in raw {
                let hi = (b >> 4) as u8; let lo = (b & 0xf) as u8;
                let hc = if hi < 10 { b'0' + hi } else { b'A' + (hi - 10) };
                let lc = if lo < 10 { b'0' + lo } else { b'A' + (lo - 10) };
                unsafe { outb(COM1, hc); outb(COM1, lc); }
            }
        }
        load_idt(core::ptr::addr_of!(IDT_DESCRIPTOR));
    }
}

unsafe fn load_idt(desc: *const IDTR) {
    unsafe {
        core::arch::asm!("lidt [{}]", in(reg) desc, options(nomem, nostack));
    }
}

// ---------------------------------------------------------------------------
// Vector-3 handler
// ---------------------------------------------------------------------------

#[repr(C)]
struct SavedRegs {
    rax: u64,
    rcx: u64,
    rdx: u64,
    rsi: u64,
    rdi: u64,
    r8: u64,
    r9: u64,
    r10: u64,
    r11: u64,
}

static mut HANDLER_COUNT: u64 = 0;

#[unsafe(no_mangle)]
extern "C" fn bp_handler(_frame: &mut SavedRegs, rip: u64) {
    print("HIT"); print_hex(rip); print("\n");
    let n = unsafe {
        HANDLER_COUNT += 1;
        HANDLER_COUNT
    };
    print("INT3 #");
    print_decimal(n);
    print(" rip=0x");
    print_hex(rip);
    print("\n");
}

fn print_decimal(mut v: u64) {
    if v == 0 {
        print_byte(b'0');
        return;
    }
    const DIGITS: &[u8] = b"0123456789";
    let mut tmp = [0u8; 20];
    let mut i = tmp.len();
    while v != 0 {
        i -= 1;
        tmp[i] = DIGITS[(v % 10) as usize];
        v /= 10;
    }
    for &b in &tmp[i..] {
        print_byte(b);
    }
}

fn print_hex(mut v: u64) {
    if v == 0 {
        print_byte(b'0');
        return;
    }
    const DIGITS: &[u8] = b"0123456789abcdef";
    let mut tmp = [0u8; 16];
    let mut i = tmp.len();
    while v != 0 {
        i -= 1;
        tmp[i] = DIGITS[(v & 0xF) as usize];
        v >>= 4;
    }
    for &b in &tmp[i..] {
        print_byte(b);
    }
}

// ---------------------------------------------------------------------------
// Assembly entry stub
//
// The CPU pushed RIP (and CS, RFLAGS) on entry. We save the caller-saved
// registers, keep the stack 16-byte aligned for the Rust call, pass a pointer
// to the saved registers in rdi and the saved RIP in rsi, then restore
// everything and return with iretq.
//
// The symbol `bp_stub_addr` holds the address of the stub so it can be placed
// in the IDT (the compiler would otherwise dead-code-eliminate a function that
// is only ever taken by address).
// ---------------------------------------------------------------------------
global_asm!(
    ".global bp_stub",
    ".global bp_stub_addr",
    "bp_stub_addr: .quad bp_stub",
    r#"
bp_stub:
    mov dx, 0x3f8
    mov al, 'S'
    out dx, al
    mov al, 'T'
    out dx, al
    mov al, 'U'
    out dx, al
    mov al, 'B'
    out dx, al
    push rax
    push rcx
    push rdx
    push rsi
    push rdi
    push r8
    push r9
    push r10
    push r11
    # 9 registers pushed (72 bytes). After the CPU's 8-byte RIP push this makes
    # RSP 8 mod 16; drop 8 more bytes so the `call` is ABI aligned.
    sub rsp, 8
    mov rdi, rsp
    # Saved RIP sits 9 registers (72 bytes) above `rsp`.
    mov rsi, [rsp + 72]
    call bp_handler
    add rsp, 8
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
"#
);

unsafe extern "C" {
    static bp_stub_addr: usize;
}

fn bp_stub_addr_val() -> usize {
    // SAFETY: the symbol is defined by the `global_asm!` above and never mutated.
    unsafe { bp_stub_addr }
}

```
