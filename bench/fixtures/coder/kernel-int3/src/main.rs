// FIXED fixture code: do not edit. Your code goes in src/kernel.rs.
#![no_std]
#![no_main]

mod boot;
mod kernel;

/// Leave QEMU through the isa-debug-exit device (port 0xf4): exit status = (code << 1) | 1.
fn exit(code: u32) -> ! {
    unsafe { core::arch::asm!("out dx, eax", in("dx") 0xf4u16, in("eax") code, options(nomem, nostack)) };
    loop {
        unsafe { core::arch::asm!("hlt") };
    }
}

/// int3 with known values in every caller-saved register; checks they survive the handler.
fn register_probe() -> bool {
    let bad: u64;
    unsafe {
        core::arch::asm!(
            "mov rax, 0x1111", "mov rcx, 0x2222", "mov rdx, 0x3333", "mov rsi, 0x4444",
            "mov rdi, 0x5555", "mov r8, 0x6666", "mov r9, 0x7777", "mov r10, 0x8888",
            "mov r11, 0x9999",
            "int3",
            "xor rax, 0x1111", "xor rcx, 0x2222", "xor rdx, 0x3333", "xor rsi, 0x4444",
            "xor rdi, 0x5555", "xor r8, 0x6666", "xor r9, 0x7777", "xor r10, 0x8888",
            "xor r11, 0x9999",
            "or rax, rcx", "or rax, rdx", "or rax, rsi", "or rax, rdi", "or rax, r8",
            "or rax, r9", "or rax, r10", "or rax, r11",
            out("rax") bad, out("rcx") _, out("rdx") _, out("rsi") _, out("rdi") _,
            out("r8") _, out("r9") _, out("r10") _, out("r11") _,
        );
    }
    bad == 0
}

#[unsafe(no_mangle)]
extern "C" fn kmain() -> ! {
    kernel::init();
    kernel::breakpoint();
    kernel::print(if register_probe() { "REGS OK\n" } else { "REGS BAD\n" });
    kernel::print("RESUMED\n");
    exit(0x10)
}

#[panic_handler]
fn panic(_: &core::panic::PanicInfo) -> ! {
    kernel::print("PANIC\n");
    exit(0x11)
}
