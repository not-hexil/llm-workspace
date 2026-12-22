use core::sync::atomic::{AtomicU64, Ordering};

const COM1: u16 = 0x3f8;

unsafe fn outb(port: u16, v: u8) {
    unsafe { core::arch::asm!("out dx, al", in("dx") port, in("al") v, options(nomem, nostack, preserves_flags)) }
}
unsafe fn inb(port: u16) -> u8 {
    let v: u8;
    unsafe { core::arch::asm!("in al, dx", in("dx") port, out("al") v, options(nomem, nostack, preserves_flags)) };
    v
}

#[repr(C, packed)]
#[derive(Clone, Copy)]
struct Gate {
    off_lo: u16,
    sel: u16,
    ist: u8,
    attr: u8,
    off_mid: u16,
    off_hi: u32,
    zero: u32,
}

#[repr(C, align(16))]
struct Idt([Gate; 256]);

static mut IDT: Idt = Idt([Gate { off_lo: 0, sel: 0, ist: 0, attr: 0, off_mid: 0, off_hi: 0, zero: 0 }; 256]);
static COUNT: AtomicU64 = AtomicU64::new(0);

core::arch::global_asm!(
    r#"
.global int3_entry
int3_entry:
    push rax
    push rcx
    push rdx
    push rsi
    push rdi
    push r8
    push r9
    push r10
    push r11
    mov rdi, [rsp + 72]      // saved RIP: first word of the interrupt frame
    mov rbp, rsp
    and rsp, -16
    call int3_rust
    mov rsp, rbp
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
    fn int3_entry();
}

fn print_hex(mut v: u64) {
    let mut buf = [0u8; 16];
    let mut i = buf.len();
    loop {
        i -= 1;
        buf[i] = b"0123456789abcdef"[(v & 15) as usize];
        v >>= 4;
        if v == 0 {
            break;
        }
    }
    print(core::str::from_utf8(&buf[i..]).unwrap());
}

#[unsafe(no_mangle)]
extern "C" fn int3_rust(rip: u64) {
    let n = COUNT.fetch_add(1, Ordering::Relaxed) + 1;
    print("INT3 #");
    print_hex(n); // n < 10 here, so hex == decimal
    print(" rip=0x");
    print_hex(rip);
    print("\n");
}

pub fn init() {
    unsafe {
        outb(COM1 + 1, 0x00); // no interrupts
        outb(COM1 + 3, 0x80); // DLAB
        outb(COM1, 0x01); // divisor 1 = 115200
        outb(COM1 + 1, 0x00);
        outb(COM1 + 3, 0x03); // 8N1
        outb(COM1 + 2, 0xc7); // FIFO
        outb(COM1 + 4, 0x03);
        let h = int3_entry as *const () as usize as u64;
        let idt = &raw mut IDT;
        (*idt).0[3] = Gate { off_lo: h as u16, sel: 0x08, ist: 0, attr: 0x8e, off_mid: (h >> 16) as u16,
                             off_hi: (h >> 32) as u32, zero: 0 };
        #[repr(C, packed)]
        struct Ptr {
            limit: u16,
            base: u64,
        }
        let p = Ptr { limit: (core::mem::size_of::<Idt>() - 1) as u16, base: idt as u64 };
        core::arch::asm!("lidt [{}]", in(reg) &p, options(readonly, nostack));
    }
    print("BOOT OK\n");
}

pub fn print(s: &str) {
    for &b in s.as_bytes() {
        unsafe {
            while inb(COM1 + 5) & 0x20 == 0 {}
            outb(COM1, b);
        }
    }
}

pub fn breakpoint() {
    unsafe { core::arch::asm!("int3") };
}
