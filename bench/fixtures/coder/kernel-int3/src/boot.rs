// Multiboot 1 entry: 32-bit protected mode -> identity-map 1 GiB with 2 MiB pages -> long mode -> kmain.
// FIXED fixture code: do not edit.
core::arch::global_asm!(
    r#"
.section .multiboot, "a"
.align 4
.long 0x1BADB002
.long 0
.long -(0x1BADB002)

.section .text.boot, "ax"
.global _start
.code32
_start:
    cli
    mov esp, offset __boot_stack_top
    mov eax, offset __pdpt
    or eax, 3
    mov dword ptr [__pml4], eax
    mov eax, offset __pd
    or eax, 3
    mov dword ptr [__pdpt], eax
    xor ecx, ecx
2:
    mov eax, ecx
    shl eax, 21
    or eax, 0x83
    mov dword ptr [__pd + ecx*8], eax
    inc ecx
    cmp ecx, 512
    jne 2b
    mov eax, offset __pml4
    mov cr3, eax
    mov eax, cr4
    or eax, 0x20
    mov cr4, eax
    mov ecx, 0xC0000080
    rdmsr
    or eax, 0x100
    wrmsr
    mov eax, cr0
    or eax, 0x80000001
    mov cr0, eax
    lgdt [__gdt64_ptr]
    jmp fword ptr [__far_ptr]
.code64
__long_mode:
    mov ax, 0x10
    mov ds, ax
    mov es, ax
    mov ss, ax
    mov fs, ax
    mov gs, ax
    mov rsp, offset __boot_stack_top
    call kmain
4:
    hlt
    jmp 4b

.section .rodata, "a"
.balign 8
__gdt64:
    .quad 0
    .quad 0x00AF9A000000FFFF
    .quad 0x00CF92000000FFFF
__gdt64_end:
__gdt64_ptr:
    .word __gdt64_end - __gdt64 - 1
    .quad __gdt64
__far_ptr:
    .long __long_mode
    .word 0x08

.section .bss, "aw", @nobits
.balign 4096
__pml4: .skip 4096
__pdpt: .skip 4096
__pd: .skip 4096
__boot_stack: .skip 65536
__boot_stack_top:
.text
"#
);
