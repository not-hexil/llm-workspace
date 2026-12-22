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

Done — `./run.sh` passes cleanly with no warnings.

## Summary

Implemented `src/kernel.rs` (the only file changed; `main.rs`/`boot.rs` untouched):

- **COM1 serial**: `outb`/`inb` via inline asm; `init()` programs UART at 0x3F8 for 115200 8N1 (DLAB divisor, LCR, FCR, MCR), and `print()` polls the LSR THRE bit (0x20) before each byte.
- **IDT**: 256-entry static table of 16-byte gates (all pointing at the stub, selector 0x08, 64-bit interrupt gate `0x8E00`), loaded with `lidt` via a packed `{u16 limit, u64 base}` descriptor. Interrupts stay disabled.
- **`breakpoint()`**: single `int3` in inline asm.
- **#BP handler**: `global_asm!` stub that pushes all 9 caller-saved regs (rax, rcx, rdx, rsi, rdi, r8–r11), reads the saved RIP from the hardware frame (`rsp+72`), 16-byte-aligns the stack, calls the Rust `int3_handler(rip)` (passing RIP in rdi per SysV; uses callee-saved rbx as scratch), restores registers, and returns with `iretq`. The handler prints `INT3 #<n> rip=0x<hex>` with its own decimal/hex writers (lowercase, no leading zeros).

Two bugs found and fixed during debugging (via QEMU `-d int` and the gdbstub):
1. The IDT gate's Present bit lives in byte 5 of the attributes field (`0x8E00`), not byte 4 (`0x008E`) — the wrong encoding caused a #GP/triple fault on the first int3.
2. The hardware interrupt frame has RIP at the *lowest* address (top of stack), so the saved RIP is at `rsp+72` after the nine pushes, not `rsp+104`.

Final serial output: `BOOT OK`, `INT3 #1 rip=0x100add`, `INT3 #2 rip=0x100b1d`, `REGS OK`, `RESUMED` → **PASS**.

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

// ---------------------------------------------------------------------------
// COM1 (port 0x3F8), 115200 8N1
// ---------------------------------------------------------------------------

const COM1_DATA: u16 = 0x3F8; // THR (write) / RBR (read); DLAB=1: DLL
const COM1_IER: u16 = 0x3F9; // Interrupt enable; DLAB=1: DLM
const COM1_FCR: u16 = 0x3FA; // FIFO control (DLAB=0)
const COM1_LCR: u16 = 0x3FB; // Line control (DLAB select)
const COM1_MCR: u16 = 0x3FC; // Modem control
const COM1_LSR: u16 = 0x3FD; // Line status
const LSR_THRE: u8 = 1 << 5; // Transmitter holding register empty

#[inline]
unsafe fn outb(port: u16, val: u8) {
    unsafe { asm!("out dx, al", in("dx") port, in("al") val, options(nostack, preserves_flags)) };
}

#[inline]
unsafe fn inb(port: u16) -> u8 {
    let val: u8;
    unsafe { asm!("in al, dx", out("al") val, in("dx") port, options(nostack, preserves_flags)) };
    val
}

pub fn init() {
    unsafe {
        // Baud rate: divisor 1 -> 115200 baud.
        outb(COM1_LCR, 0x80); // DLAB on
        outb(COM1_DATA, 0x01); // DLL = 1
        outb(COM1_IER, 0x00); // DLH = 0
        outb(COM1_LCR, 0x03); // 8 data bits, no parity, 1 stop bit, DLAB off
        outb(COM1_IER, 0x00); // no UART interrupts
        outb(COM1_FCR, 0xC7); // enable FIFO, clear RX/TX, 14-byte trigger
        outb(COM1_MCR, 0x0B); // DTR | RTS | OUT2

        // Build the 256-entry IDT, all vectors pointing at the int3 entry stub.
        let stub = int3_stub as *const () as usize as u64;
        let base = core::ptr::addr_of_mut!(IDT) as *mut IdtGate;
        for i in 0..256 {
            base.add(i).write(IdtGate {
                offset_low: stub as u16,
                selector: 0x08,
                ist_attr: 0x8E00, // byte 4: IST 0 | DPL 0; byte 5: P=1, 64-bit interrupt gate
                offset_mid: (stub >> 16) as u16,
                offset_high: (stub >> 32) as u32,
                _reserved: 0,
            });
        }
        // Load the IDT: 16-bit limit (4095 for 256 entries) + 64-bit base, packed.
        #[repr(packed)]
        #[allow(dead_code)]
        struct IdtDesc {
            limit: u16,
            base: u64,
        }
        let desc = IdtDesc { limit: 4095, base: core::ptr::addr_of!(IDT) as u64 };
        asm!("lidt [{}]", in(reg) &desc as *const IdtDesc, options(nostack));
        // Interrupts stay disabled; int3 is a trap and fires regardless of IF.
    }
    print("BOOT OK\n");
}

pub fn print(s: &str) {
    for &b in s.as_bytes() {
        unsafe {
            while inb(COM1_LSR) & LSR_THRE == 0 {}
            outb(COM1_DATA, b);
        }
    }
}

pub fn breakpoint() {
    unsafe { asm!("int3", options(nostack, preserves_flags)) };
}

// ---------------------------------------------------------------------------
// IDT
// ---------------------------------------------------------------------------

#[repr(C, packed)]
struct IdtGate {
    offset_low: u16,
    selector: u16,
    ist_attr: u16, // byte 0: IST | type (0x8E), byte 1: must be zero
    offset_mid: u16,
    offset_high: u32,
    _reserved: u32,
}

static mut IDT: [u8; 256 * 16] = [0; 256 * 16];

unsafe extern "C" {
    fn int3_stub();
}

// Assembly entry stub for vector 3 (#BP, int3).
//
// On entry the CPU has pushed the interrupt frame: SS, RSP, RFLAGS, CS, RIP
// (RIP at the top of the frame, i.e. highest of the five relative to the
// post-push rsp, 32 bytes above it). We save all caller-saved registers,
// align the stack to 16 bytes, call the Rust handler with RIP in rdi
// (System V first-integer-argument register), then restore everything and
// return with iretq. rbx is used as scratch; it is callee-saved in the SysV
// ABI, so the Rust handler preserves it for us.
global_asm!(
    r#"
.section .text, "ax"
.code64
.global int3_stub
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
    # 9 pushes = 72 bytes; hardware frame above: RIP@+72 CS@+80 RFLAGS@+88 RSP@+96 SS@+104
    mov rbx, rsp
    mov rdi, [rsp + 72]   # saved RIP (address right after the int3)
    and rsp, -16           # 16-byte align for the call
    call int3_handler
    mov rsp, rbx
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

static mut INT3_COUNT: u32 = 0;

#[unsafe(no_mangle)]
extern "C" fn int3_handler(rip: u64) {
    unsafe {
        INT3_COUNT += 1;
        print("INT3 #");
        print_dec(INT3_COUNT as u64);
        print(" rip=0x");
        print_hex(rip);
        print("\n");
    }
}

fn print_dec(mut v: u64) {
    let mut buf = [0u8; 20];
    let mut i = buf.len();
    if v == 0 {
        print("0");
        return;
    }
    while v > 0 {
        i -= 1;
        buf[i] = b'0' + (v % 10) as u8;
        v /= 10;
    }
    print(core::str::from_utf8(&buf[i..]).unwrap());
}

fn print_hex(mut v: u64) {
    const HEX: &[u8; 16] = b"0123456789abcdef";
    let mut buf = [0u8; 16];
    let mut i = buf.len();
    if v == 0 {
        print("0");
        return;
    }
    while v > 0 {
        i -= 1;
        buf[i] = HEX[(v & 0xF) as usize];
        v >>= 4;
    }
    print(core::str::from_utf8(&buf[i..]).unwrap());
}

```
