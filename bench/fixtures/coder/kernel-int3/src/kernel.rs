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
