# Task pl-p04-riscv-port

## Prompt

Plan porting a small Rust kernel from x86_64 to riscv64gc running on QEMU's virt machine. List the work in
order, what must be abstracted per architecture, and what to verify at each step.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Boot via OpenSBI/SBI: entry in S-mode, hart id and device tree pointer in a0/a1
2. Arch abstraction layer: paging (Sv39/Sv48), trap entry, context switch, timer, interrupt controller
3. Trap handling via stvec/scause/sepc and the PLIC/CLINT (or ACLINT/AIA) for interrupts
4. Device discovery from the device tree instead of ACPI; UART (ns16550) as first output
5. Multi-hart bring-up via SBI HSM; TLB management with sfence.vma
6. Verification at each step with QEMU + GDB and CI running both architectures

## Answers

### Answer A

No existing project in `/work`, so this is a planning deliverable. Here's the structured port plan.

---

# Porting a Rust Kernel: x86_64 → riscv64gc (QEMU `virt`)

## 0. Precondition: lock down the source baseline
- Pick a known-good `boot` commit on x86_64 that boots in QEMU.
- Ensure it builds via `cargo +nightly` with `build.rs`-style target cfg gating already in place (`cfg(target_arch = "x86_64")`).
- Establish a parallel target tree: keep x86_64 code intact; add `src/arch/riscv64/` mirroring `src/arch/x86_64/`. Do not refactor the shared core until both boot.

---

## 1. Toolchain & build system
**Work:**
- Add `rustup target add riscv64gc-unknown-none-elf`.
- Create `target.json` (or use the builtin) with:
  - `pointer-width: "64"`, `data-layout`, `arch: "riscv64"`, `cpu: "generic-riscv64"`.
  - `features: "+a,+c,+f,+d"` (A/C/F/D; start without F/D if no FP, add later).
  - `relro-level`, `code-model` (`medany` or `medlow`), `exec-stack: false`.
- `.cargo/config.toml`: set `[target.riscv64gc-unknown-none-elf] linker`, and build profile producing a bare-metal `cdylib`/staticlib or raw binary via `objcopy`.
- Makefile/Cargo alias to emit `.bin`/`.elf` and run QEMU.

**Abstract per-arch:** build config, target spec, linker script path.

**Verify:** `cargo build --target riscv64gc-unknown-none-elf` succeeds; produces an ELF at reset vector `0x8000_0000` region (or wherever the linker script places text). Check with `riscv64-unknown-elf-objdump -d` that `_start` exists.

---

## 2. Entry point / early boot
**Work (biggest conceptual change):**
- x86_64 boots in 16/32/64-bit real→long mode via a multiboot/gDT sequence. riscv has **no mode switch**; reset starts in **machine mode (M-mode)** at `0x8000_0000`.
- Rewrite `_start`:
  - Set up a **M-mode/ S-mode stack** (or stay in M-mode and trap to S-mode, but simplest: run kernel in S-mode).
  - Establish an **interrupt vector / vector-redirect extension** or use `mtvec` in direct mode.
  - Set `satp` (Sv39 paging) before enabling paging.
  - Enable **S-mode interrupts** via `mstatus.TS` / `sie`.
- Single-threaded: only BSP core starts on riscv (QEMU virt boots all HARTs at same PC; you must **deactivate other HARTs** early via a spinlock or `mhartid` check).

**Abstract per-arch:** `arch::boot::start`, hart/ID handling, reset vector.

**Verify:** single HART runs; others are parked (check `mhartid`); `_start` reaches a serial print without a reset.

---

## 3. Serial / early console (UART)
**Work:**
- QEMU virt uses the **PL011** UART at `0x01c10000` (address varies by QEMU version—verify with `-machine virt,...`). Write the character putc driver.
- Provide an `early_print` that works before MMU/paging.

**Abstract per-arch:** UART base address, register map, `putc`.

**Verify:** letters appear on QEMU `-serial mon:stdio` / `-nographic`. This is your first true "did it boot" signal.

---

## 4. Memory layout & linker script
**Work:**
- Define kernel memory map: loaded image at `0x8000_0000`, RAM starting there, carve out reserved/device regions.
- Write a **`.ld` linker script** for riscv64 with proper segment alignment, `_start`, `.bss`, stack, and `end` symbol.
- Port the frame-buffer/allocator initial region logic (translate x86 E820 → riscv **device tree** `memory` node parse).

**Abstract per-arch:** memory map source (E820 vs. DT), linker script, reserved regions.

**Verify:** linker symbols resolve; allocator can reserve the kernel image region without clobbering itself.

---

## 5. Device tree parsing (riscv-only)
**Work:**
- The QEMU virt machine exposes hardware via a **flattened device tree (DTB)** passed at `0x81f0_0000` (or in a register). Parse it: find `/chosen/stdout-path`, the `memory` node sizes, `cpus`/hart count, PL011, and platform interrupts.
- This is entirely new; x86 has no equivalent.

**Abstract per-arch:** hardware description source (DTB).

**Verify:** parser correctly reports RAM size, stdout path, hart count matching `-smp N`.

---

## 6. Paging / MMU
**Work:**
- Implement **Sv39** (3-level, 9-bit, 39-bit) page tables — x86 uses Sv48/PML4/Sv47 or PGE; map the table format and `satp` CSR write (`mode<<60 | pgtable`).
- Identity-map kernel, set up a proper userspace/VM layout later.
- Ensure **execute-never** and device memory attributes (use `PMA`/`memory-attributes` from DT, or RISC-V 1.13 `pma` nodes) for the UART.

**Abstract per-arch:** page-table structure, CSR names (`satp`, `mstatus`, `sie`, `mtvec`), addressing mode (Sv39).

**Verify:** paging enabled, no translation faults, identity map reachable, `satp` set correctly (check via QEMU gdbstub).

---

## 7. Interrupts / timer
**Work:**
- Use the **timer interrupt**: read `mtime`/`mtimecmp` CSR (cycle-based) for a syscall/tick timer — no APIC equivalent.
- Set `mtvec` and enable `sie.MTIE` + `sie.MSIE`.
- Platform interrupts (UART, PLIC) via the **PLIC** (`0x0c00_0000`): configure thresholds, priorities, interrupts per device from DT, enable in `mie`.
- Trap handling: `mepc`, `mcause`, return via `mret`.

**Abstract per-arch:** timer source (APIC HPET vs. `mtime`), interrupt controller (IOAPIC vs. PLIC), CSR set, vectoring (`mtvec` mode).

**Verify:** periodic timer tick fires; UART RX interrupt arrives and prints; `mcause` values are sane.

---

## 8. Multiprocessing / hart management
**Work:**
- Handle multiple HARTs (`-smp`). Wake secondary HARTs by writing their `mhartid`-based entry or using a bring-up routine; route their PLIC interrupts.
- Provide hart ID abstraction used by scheduler.

**Abstract per-arch:** hart bring-up, hart ID CSR (`mhartid`), per-hart interrupt affinity.

**Verify:** correct number of HARTs initialized; interrupts distributed; no cross-HART memory corruption.

---

## 9. Scheduler / syscall ABI
**Work:**
- Core scheduler logic is largely arch-independent (runqueue, context switch). **Context switch** is the arch part: save/restore `s0-s11`, `ra`, `sp`, and `tp` (thread pointer) in `switch`.
- Syscall ABI (RISC-V calling convention: a0–a7, `ecall`, `mepc` advance) — redefine syscall numbers vs. x86's.

**Abstract per-arch:** context switch assembly, syscall convention, thread pointer.

**Verify:** context switch preserves registers across many switches; a syscall returns correct values.

---

## 10. Drivers & higher layers (incrementally)
In order of dependency:
1. Block/flash if needed for initramfs.
2. **9p or initramfs** driver for QEMU virt rootfs (9p2000 over virtio, or unpack an initramfs the loader passes via DTB `initial ramdisk` node).
3. Network (virtio-net) only if required.
4. Framebuffer via **virtio-gpu** or **bootinfo** (new; x86 had BIOS/UEFI GOP).

**Abstract per-arch:** device enumeration (PCI vs. virtio-in-DTB), GPU framebuffer source.

**Verify:** rootfs mounts; filesystem readable; optional GPU draws.

---

## 11. QEMU run loop & harness
**Work:**
- Stable run command, e.g.:
  ```
  qemu-system-riscv64 -machine virt -cpu virt -nographic \
    -serial mon:stdio -smp 1 -kernel kernel.elf
  ```
- GDB stub target (`-s -d guest_errors`) for debugging faults.

**Verify:** reproducible boot to a shell/panic with known output.

---

## 12. Testing & hardening
**Verify checklist at each stage:**
- [ ] Build passes per target; no accidental shared-core breakage.
- [ ] `cargo test`/`cargo clippy` clean.
- [ ] Each subsystem boots under QEMU with `-d` logging.
- [ ] Panic traces resolve (unwinding on riscv — may need to implement or stub).
- [ ] UBSan/ASan-free at least in early boot.
- [ ] Multi-hart stress (`-smp 4`) stable.

---

## Recommended order (condensed)
1. Toolchain + target spec + QEMU alias
2. Entry point + single-HART serial print
3. UART driver (`early_print`)
4. Linker script + memory map (+ DTB parse for RAM)
5. Sv39 paging
6. Timer + PLIC interrupts
7. Hart bring-up (`-smp`)
8. Context switch + syscall ABI
9. Device drivers (initramfs/9p → GPU → net)
10. QEMU harness + GDB + full test matrix

**Greatest risk areas:** (1) multi-HART deactivation, (2) DTB parsing correctness, (3) Sv39 attribute/device-memory handling for the UART (a common "no serial output" culprit), (4) trap/`mret` correctness.

Want me to scaffold any one of these (e.g., the `target.json`, linker script, or PL011 UART driver) as a starting point?

### Answer B

No write tool is available, so I'll deliver the plan directly.

# Porting a Rust Kernel: x86_64 → riscv64gc (QEMU `virt`)

Below is the work in execution order. For each step I give (a) what must be abstracted per-arch, and (b) what to verify before moving on. The golden rule: **introduce one layer, make the riscv64 side work through it, then refactor the x86_64 side to the same abstraction.** Never rewrite from scratch — port behind an interface.

---

## 0. Establish the toolchain & build target first (before any kernel code)

**Abstract per arch:** target triple, linker script location, `core::arch` intrinsics signatures, the set of "unavailable std" shims.

- Install `riscv64gc-unknown-none-elf` target (`rustup target add riscv64gc-unknown-none-elf`).
- Add build config: `.cargo/config.toml` with `[target.riscv64gc-unknown-none-elf]` → linker `riscv64gc-unknown-none-elf-gcc`/`ld`, and an RISC-V linker script.
- Confirm `cargo build --target riscv64gc-unknown-none-elf` succeeds on the *current* x86 code (it likely won't yet — that's the baseline).

**Verify:** a trivial `fn main(){}`-style bare-metal crate compiles for the new target and you can `cargo build` an empty binary.

---

## 1. Boot entry & the first instruction pointer

**Abstract:** `#[no_main]` entry, kernel entry signature, CPU reset vector location.

- x86_64: BIOS/GRUB lands in a long-mode stub (`start_x86_64`) that calls into common `start()`.
- riscv64:hart 0 boots at the reset vector (`0x80000000` for QEMU `virt` flash/ROM, or wherever the linker script places `_start`), `a0` = fdt pointer, `a1` = boot CPU id. Other harts start at `reset` address with `a1` set.

**Verify:** a `fwjump`/`dtb`-aware `_start` that just spins/prints. Boot in QEMU:
`qemu-system-riscv64 -machine virt -nographic -drive ... -kernel build/kernel.elf` and see early output (see the "console" item below).

---

## 2. Early console / serial output

**Abstract:** the low-level "print a byte" primitive and the higher `log!`/`println!` layer.

- x86_64: typically the PC serial port `0x3f8` (COM1) / `outb`.
- riscv64 (QEMU `virt`): PL011 UART at `0x101b1000`, registers `DR`, `TSR`, `CR`; write to `DR` to emit.

**Verify:** a `putc` writing to the PL011 and a spinning `_start` that prints "hello" on QEMU. This is your earliest debugging loop — do it before interrupts/MMU.

---

## 3. CPU topology & cross-core bring-up

**Abstract:** the "start all harts and reach a common point" routine.

- Read the FDT (`a0`) for `/cpus` → number of harts,hart IDs, and each hart's `reset`/`reset-address`.
- Hart 0 initializes; others park in an arch-specific sleep (`wfi`) until woken.

**Verify:** correct hart count parsed from FDT; all harts reach the common `start()`; `hart_count()` returns the value matching `-smp N`.

---

## 4. Timers & scheduling clock

**Abstract:** the timer/hardware-tick abstraction used by the scheduler.

- riscv64: use the **RV64 timer** — read `time`/`timecmp` CSRs (`0xC01`, `0xC41`); timer frequency from FDT `clock-frequency` (usually 10 MHz on `virt`). Do **not** use the old `mtime` MMIO approach.

**Verify:** a monotonically increasing `time`, correct frequency from FDT, and a tick interrupt or poll firing at the intended rate.

---

## 5. Interrupt controller & exceptions

**Abstract:** the interrupt-controller driver interface and the exception/vector table.

- riscv64: **CLINT** for per-hart timer + IPI interrupts (write `msip` at `0x8000000 + hart*0x1000`); **PLIC** for device interrupts (`0x0c000000`), configured via `plic` FDT node. Enable via `mie`, global enable via `mie.MIE`/`scratch.MIE`.
- Vector table: set `_vectors` in the reset region, `vbar`/`tvvec` CSR. Handle synchronous exceptions (illegal instr, breakpoint) and the trap dispatch (`stvec`).

**Verify:** a timer trap fires and returns cleanly; a PLIC-raised device interrupt is dispatched; exception decode prints the right cause.

---

## 6. Physical → virtual memory & MMU

**Abstract:** page-table + paging driver; the address-translation model the rest of the kernel assumes.

- riscv64: **Sv48** (3-level, 39-bit) by default for QEMU `virt`; TLB shootdown via `stvec`/`sfence.vma` IPI if SMP. Page-table entries differ from x86 (`P`/`R`/`W`/`X`/`U`, GFN bits, `G`). Set `satp` (baremetal `mnvec`/`mepc` not needed on `virt` which boots in M→S).
- Switch from machine mode to supervisor mode: write `mstatus.MTIP/TS`, set `mstatus.MPP=S`, `medic`, then `mret` into supervisor.

**Verify:** identity-map boots, then a round-trip virt→phys→virt mapping resolves; a bad access triggers a page-fault trap; correct Sv48 depth for a 3-level walk.

---

## 7. Platform hardware abstraction layer (HAL)

**Abstract:** everything board-specific behind traits so the rest of the kernel is arch-agnostic:

- `Serial`, `Timer`, `InterruptController`, `Paging`, `Gpio/Pci` if used.
- **PCIe:** QEMU `virt` has PCIe; enumerate the MCIEC/RC nodes from FDT if the kernel uses PCI (or defer — many minimal kernels skip it).

**Verify:** each trait is implemented for riscv64 and *still* works for x86_64 against the same trait definitions (proves the abstraction held).

---

## 8. Kernel command line & boot info from FDT

**Abstract:** the "boot information" the kernel reads at startup.

- riscv64: parse the FDT — memory regions (`/memory`), RAM base/size, chosen console (`stdout-path` = PL011), available/reserved memory, hart info. This replaces x86's E820/GRUB memmap + cmdline.

**Verify:** correct available-RAM region passed to the allocator; `stdout-path` resolves to the PL011; command line string extracted.

---

## 9. Kernel-mode transition & privilege descent

**Abstract:** the M→S handoff (item 6 partially) as a first-class, tested step.

**Verify:** after `mret`, you're in S-mode with a working supervisor trap setup and a sane `mepc`/`mcause` restore on return.

---

## 10. Allocator, drivers, and the rest

**Abstract:** none new — these should already be arch-neutral; only the HAL behind them differs.

- Bring up allocator against the FDT-provided RAM, then whatever subsystems the kernel has (VFS, threads, syscall layer).

**Verify:** same test suite that passes on x86_64 passes on riscv64 in QEMU.

---

## Cross-cutting verification checklist

- [ ] Same QEMU invocation style works for both targets.
- [ ] No `#[cfg(target_arch = ...)]` explosion — cfgs should only exist at the HAL boundaries.
- [ ] `cargo clippy`/tests run on the riscv64 target.
- [ ] Boot logs captured in QEMU (`-d int,cpu_reset`, `-d guest_errors`).

## Recommended order summary

1. Toolchain + target + linker script
2. Boot entry / reset vector
3. Early serial console
4. Hart bring-up
5. Timer
6. Interrupts + exceptions
7. MMU / paging + M→S transition
8. FDT / boot info
9. HAL traits finalized
10. Full subsystems + test parity

If you want, paste the kernel's current `src/` tree and I'll map each file to one of these steps and flag the specific `x86_64`-only constructs to abstract.

### Answer C

No kernel exists in `/work` (and I only have read/search tools here, no file-write or shell), so I'll deliver the plan itself. This is a concrete, ordered template you can apply to your kernel — swap in your actual module names.

# Porting a small Rust kernel: x86_64 → riscv64gc (QEMU `virt`)

**Framing.** The goal is a single `no_std` codebase that builds for both targets, with all arch-specific behavior isolated behind an `arch` module. QEMU `virt` gives you a fixed, well-known memory map, which keeps the port tractable.

**QEMU `virt` reference map** (stable across QEMU versions — confirm against your build):
| Region | Address |
|---|---|
| DRAM | `0x8000_0000` (+`-m` size, default 128M) |
| CLINT (timer/software IRQ) | `0x0200_0000` |
| PLIC (external IRQs) | `0x0c00_0000` |
| UART 16550A (console) | `0x1000_0000` |
| Kernel load addr (`-kernel`) | `0x8020_0000` |
| Reset vector (M-mode) | `0x1000` |

---

## 1. What must be abstracted per architecture

Create `kernel/src/arch/{mod.rs, x86_64/, riscv64/}` selected by `#[cfg(target_arch = "...")]`. Expose narrow traits so arch-neutral logic never touches CPU specifics.

| Concern | x86_64 mechanism | riscv64gc mechanism | Abstraction |
|---|---|---|---|
| **Boot handoff** | Multiboot2 info / QEMU boot params | `a0`=hartid, `a1`=DTB ptr; ELF at `0x80200000` | `BootInfo`, `arch::boot::entry()` |
| **Privilege model** | Rings, GDT/TSS, `CR0/CR3/CR4/EFER` | M/S/U modes; CSRs `mstatus/sstatus/medeleg/mideleg/stvec/satp`; PMP | `arch::privilege` |
| **Trap dispatch** | IDT + IST, `iret` | `stvec`/`mtvec`, `sepc/scause/stval`, `sret`/`mret`, delegation | `TrapFrame`, `arch::trap` |
| **Interrupt ctrl** | PIC/APIC/IOAPIC/MSI + EOI | CLINT (timer/software) + PLIC (external) | `arch::interrupts` |
| **Timer** | PIT/HPET/APIC-timer/TSC | CLINT `mtime`/`mtimecmp` (or SBI `set_timer`) | `Timer` trait: `now()`, `set_deadline()` |
| **Paging** | 4/5-level tables, `CR3`, `INVPCID` | Sv39/Sv48, `satp`, `sfence.vma` | `PageTable` trait: `map/unmap/switch/flush_tlb` |
| **Page fault** | `#PF` (errcode, `CR2`) | load/store/exec fault (`scause` 13/15), `stval`=faulting VA | unified `PageFaultInfo` |
| **Console / I/O** | Port I/O, COM1 `0x3F8` | MMIO only, 16550A at `0x10000000` | `Console` trait; **share 16550A register logic**, vary base + accessor |
| **Barriers / atomics** | `mfence`, `pause`, LOCK | `fence`, `wfi`, `lr.w/sc.w`, `amo*`, `fence.i` | `arch::sync`: `pause()`, `mb()`, `ipi()` |
| **Context switch** | GPR + FPU/SSE, TSS/`swapgs` | 31 GPR + FP (`gc` ⇒ D ext) + `fcsr` | `Context`, `arch::context::switch()` |
| **Syscall ABI** | `rax`=num, `rdi..`, `syscall`/`int 0x80` | `a7`=num, `a0..a5`, `ecall`, ret in `a0` | shared syscall table, per-arch arg marshaling |
| **Device discovery** | ACPI / E820 / multiboot mmap | DTB at `a1` | `MemoryMap` / `Platform` trait |
| **SMP** | APIC + INIT-SIPI-SIPI | multi-hart (`a0`), SBI HSM | `arch::smp`: `boot_hart()`, `send_ipi()` |
| **Build** | `x86_64-unknown-none`, GRUB/ISO or `-kernel` | `riscv64gc-unknown-none-elf`, `-kernel` ELF | per-target `.cargo/config.toml` + linker scripts |

**Key reuse win:** the 16550A UART register sequence is identical on both arches — keep it arch-neutral, parameterize only base address and the read/write accessor (port vs MMIO). Same for the syscall dispatch table and scheduler logic.

---

## 2. Work in order, with verification per step

**Phase 0 — Inventory & target scaffolding**
- Grep the x86 kernel for every arch-specific site: `core::arch::x86_64`, inline `asm!`, `target_arch` cfgs, port-I/O wrappers, IDT/APIC/TSC code, multiboot headers. Produce a checklist.
- Skeleton the `arch/` module tree with trait stubs.
- Add the RISC-V target: nightly + `build-std`, `.cargo/config.toml` (runner = `qemu-system-riscv64`), `riscv64gc-linker.ld`.
- **Verify:** `cargo build -Z build-std=core,alloc,compiler_builtins --target riscv64gc-unknown-none-elf` succeeds on a `#![no_std] #![no_main]` stub. Inventory checklist is complete.

**Phase 1 — Boot + console (first light)**
- Write RISC-V `_start` (asm): read `a0`/`a1`, set up stack, call `kernel_main(hartid, dtb)`.
- Linker script: entry at `0x80200000`, `.text/.data/.bss`, stack symbol.
- Decide boot mode (see §3) and write entry accordingly.
- Implement 16550A console (shared logic, arch base/access); wire `print!`.
- **Verify:** `qemu-system-riscv64 -machine virt -m 128M -nographic -bios none -kernel target/.../kernel` prints "hello" and exits. Confirm and **document the entry privilege mode** (read `mstatus`). Serial output is clean (correct THR/DR handling).

**Phase 2 — Traps, timer, interrupts**
- Install trap vector (`stvec`/`mtvec`); dispatch on `scause`/`mcause`; read `sepc`/`stval`.
- Set delegation (`medeleg`/`mideleg`) if running M-mode with S-mode handlers.
- CLINT timer: program `mtimecmp`, handle timer interrupt → tick counter.
- PLIC: enable UART IRQ (source 10), claim/complete.
- **Verify:** tick counter prints incrementing (proves enter/return-from-trap). Deliberate illegal-instruction/page-fault → handler prints correct cause + address. Optionally inspect with `qemu ... -d int,cpu_reset`.

**Phase 3 — Memory management**
- Physical frame allocator (bump over DRAM, honoring DTB/reserved regions).
- Build Sv39 (or Sv48) tables; write `satp`; `sfence.vma`.
- Map kernel text/data/stack, heap, and MMIO regions (UART/CLINT/PLIC).
- Unify page-fault handling behind `PageFaultInfo`; keep x86 paging behind the same `PageTable` trait.
- **Verify:** enable paging; mapped access works; unmapped access → caught fault printing faulting VA + cause. Run the **same MMU test suite on both arches** and diff golden output. Confirm TLB flush (map→access→unmap→access faults).

**Phase 4 — Tasks & context switching**
- RISC-V context-switch asm: save/restore 31 GPRs (+ FP regs/`fcsr` since `gc` includes D — see §3), per-task stacks.
- Scheduler (round-robin on tick), task struct, per-hart current task.
- Abstract the trap-frame/register-save layout per arch.
- **Verify:** ≥2 tasks alternate deterministically (task id + counter); timer preempts. Register-preservation stress test (fill regs with patterns, switch, check). If FP used, verify FP state survives a switch. Run on 1 hart first.

**Phase 5 — Syscalls**
- `ecall` entry: read `a7` (number), `a0–a5` (args), dispatch to shared table, return in `a0`.
- Keep x86 ABI marshaling behind the same dispatch.
- Minimal set: `write`, `exit`, maybe `gettime`.
- **Verify:** `write` prints; `exit` terminates QEMU cleanly; bad syscall number → error return, no crash. Syscall suite green on both arches.

**Phase 6 — SMP (only if the kernel is multiprocessor)**
- Multi-hart boot: each hart enters `_start` with distinct `a0`; per-hart stack + boot sync (atomic flag/spinlock or SBI HSM).
- Per-CPU data, IPI (CLINT `msip` or SBI), per-hart scheduler, global lock discipline.
- **Verify:** `-smp 2` (or 4): both harts print, tasks run on both, concurrency stress test shows no races; IPI delivery confirmed.

**Phase 7 — CI & regression**
- Script/Makefile: build both targets, run QEMU headless, diff golden serial output, use `isa-debug-exit` or timeout for clean termination.
- Add both targets to CI; keep x86 tests green. Document QEMU version and any OpenSBI usage.
- **Verify:** `make test` runs x86_64 + riscv64 smoke tests green and reproducibly (no nondeterminism in golden diffs).

---

## 3. Decision points to settle early

1. **Boot mode:** `-bios none` (kernel entered directly, no firmware — simplest CI) vs OpenSBI default bios (kernel in S-mode, `a0`=hartid/`a1`=DTB). Recommend starting with `-bios none`; **verify the actual entry privilege mode in Phase 1** (it varies by QEMU version) and write entry code that detects/handles it. Switch to OpenSBI if you later need U-mode user tasks.
2. **Device discovery:** hardcode QEMU `virt` addresses first (fine for a small kernel on a fixed machine); add DTB parsing later for generality.
3. **FP in context switch:** `gc` includes the D extension. If the kernel uses no floats, skip FP save/restore (faster); decide before Phase 4.
4. **User-mode tasks:** if the x86 kernel has ring-3 user tasks, RISC-V needs U-mode + delegation (likely OpenSBI). Scope this now.

## 4. Gotchas to watch

- **No port I/O on RISC-V** — every `in`/`out` must become MMIO.
- `-bios none` entry-mode uncertainty → resolve in Phase 1, don't assume.
- CLINT `mtime`/`mtimecmp`/`msip` offsets → confirm against QEMU's `hw/intc/riscv_clint.c` / CLINT spec rather than memory.
- `isa-debug-exit` may not work on `virt` → verify; fall back to timeout + golden-output diff.
- `riscv64gc-unknown-none-elf` needs nightly `build-std` → pin the toolchain.
- Don't let the kernel overwrite itself or the DTB; respect DRAM size from `-m`.
- `fence.i` only matters for self-modifying code/JIT (unlikely here).

If you point me at the actual kernel repo, I can turn §1's table into real module paths and §2 into a checked-off task list against your existing code.

### Answer D

Workspace is empty (no kernel source present), so here's a self-contained porting plan you can apply once the codebase is in place.

# Port plan: small Rust kernel, x86_64 → riscv64gc (QEMU `virt`)

## Phase 0 — Audit the x86_64 codebase (inventory)
Goal: produce a list of every architecture-dependent piece before touching code.

Work:
- Grep for: `asm!`/`global_asm!`, `x86`, `port`, `inb/outb`, MSR access, `hlt`, segment/CR registers, IDT/GDT, PIC/APIC/IOAPIC, multiboot, physical/virtual address assumptions.
- Catalogue every hardcoded physical address (UART 0x3f8, framebuffer, kernel link address, memory map).
- Identify the boot path (multiboot2? GRUB? bootloader?) and who parses boot info.
- Identify every external interface the rest of the kernel assumes from arch code (console, interrupts, paging, timers, halt).

**Verify:** an inventory doc exists; `grep -rn "x86\|asm!" src/` items are all accounted for; you can state in one sentence how the kernel currently gets its first instruction and its first interrupt.

## Phase 1 — Build & run infrastructure
Goal: the RISC-V target compiles and boots an empty kernel in QEMU.

Work:
- Add Rust target. Use `riscv64gc-unknown-none-elf` if your rust-std ships it; otherwise build with `riscv64imac-unknown-none-elf` plus `-C target-feature=+a,+c,+d` (gc = imac + a/f/d; QEMU virt's default CPU is RV64GC-class, so enabling F/D matters for float code).
- Add a RISC-V linker script (kernel at `0x8020_0000` — QEMU virt's `-kernel` load address — or use OpenSBI `fw_jump` convention at `0x8020_0000` either way; `.text/.rodata/.data/.bss` sections, `_start`, `stext/estack` symbols).
- Add a QEMU run script: `qemu-system-riscv64 -machine virt -nographic -bios none -kernel <elf>` (or `-bios` default OpenSBI if you prefer M-mode firmware out of the way).
- Add a trivial `#[no_mangle] pub extern "C" fn _start` or asm stub that loops forever; wire it into CI/build as a second target.
- Keep x86 builds green; use `#[cfg(target_arch)]` / an `arch` module gate so both targets coexist.

**Verify:** `cargo build --target riscv64gc-unknown-none-elf` succeeds with zero x86 asm left on the path; QEMU boots the stub without crashing (use `-d int,cpu_reset` if it dies silently); x86 build still boots.

## Phase 2 — Introduce the HAL abstraction layer
Goal: architecture differences live behind one module boundary; x86 behavior unchanged.

Work:
- Create `arch/mod.rs` re-exporting `arch::<x86_64|riscv64>` based on `cfg(target_arch)`.
- Define the shared interface (types + functions) the kernel core uses:
  - `console::write_str`, `console::init`
  - `interrupts::init`, `enable`, `disable`, handler registration
  - `timer` (frequency, deadline programming)
  - `mm` (page table build, map/unmap, activate, invalidate)
  - `cpu::halt`, `cpu::exit`/panic halt
  - boot info type (parsed memory map, cmdline, DTB or multiboot info behind an enum/adapter)
  - I/O abstraction: **RISC-V has no port I/O** — model console/framebuffer/other devices as MMIO regions, not `inb/outb`
- Move all x86-specific code under `arch/x86_64/`, leaving behavior byte-identical.

**Verify:** x86_64 still boots and behaves identically (same serial output, interrupts fire); no `#[cfg]` sprinkled in core kernel logic outside `arch/`.

## Phase 3 — RISC-V boot & console (first "hello")
Goal: real kernel entry on QEMU virt with working output.

Work:
- Write the entry sequence (minimal `global_asm!` or asm file): QEMU passes `hartid` in `a0` and DTB pointer in `a1`; optionally detect OpenSBI `fw_jump` (also a0/a1 convention). Set up a stack (allocate from `.bss` or a static), zero `.bss`, clear BSS-safe state, call `rust_main(hartid, dtb)`.
- Note RISC-V specifics vs x86: no Multiboot, no VGA text buffer by default, no CPUID — hardware description comes from the **device tree**; parse only what you need (memory regions, UART node).
- Implement the serial console: QEMU virt's 16550A-compatible UART at MMIO `0x1000_0000` (vs COM1 port I/O `0x3f8`). Handle THR empty/TX ready, optional RX for input later.
- Delegation decision: running under OpenSBI you're in **S-mode**; you cannot touch M-mode CSRs (`mtvec`, `mstatus`, `medeleg`) — use `stvec`, `sstatus`, and OpenSBI's delegation, or run with `-bios` + your own minimal M-mode stub if you want full control. Decide early; it shapes everything below.

**Verify:** kernel prints "hello from riscv64" on QEMU serial (`-nographic` stdout); `hartid`/DTB values match QEMU (hart 0, mem 0x8000_0000); kernel doesn't fault when reading the DTB.

## Phase 4 — Traps: exceptions, interrupts, timer
Goal: the trap model works and preempts like on x86.

Work (this is where the biggest semantic differences are):
- **Trap entry:** x86 IDT vectors with pushed error codes/segment state vs RISC-V `stvec` with a single entry, cause in `scause`, bad address in `stval`, trap frame you must save/restore yourself. Map x86 vector numbers → RISC-V exception codes (page fault, illegal instruction, ecall-from-S-mode) and IRQ numbers (PLIC/CLINT sources) in an arch table.
- **Enabling interrupts:** EFLAGS.IF / `sti` vs `sstatus.SIE` (`sret` semantics differ: `iret` restores RIP/CS/RFLAGS; `sret` restores `sepc`/`sstatus.SPIE`).
- **Interrupt controller:** x86 PIC/APIC vs **PLIC** (external, MMIO at `0x0c00_0000` on virt) + **CLINT** (software interrupts `0x0200_0000`, timer via `mtime`/`mtimecmp`; if available use the **Sstc** extension for direct supervisor timer access — check QEMU's `-cpu` features).
- **Timer:** replace PIT/HPET/TSC usage with CLINT mtime (fixed 10 MHz on QEMU virt) — note this is a *constant* frequency unlike TSC calibration paths.
- Ecall/syscall convention: `ecall` from S-mode vs `syscall`/`int 0x80`; argument passing registers differ.

**Verify:** deliberate panic prints a backtrace-like trap report with `scause`/`stval`; a test illegal instruction and a test page fault are caught and reported; timer interrupt fires at the programmed rate (count N interrupts, assert wall-clock interval); nested interrupt + return works (no state corruption — test by interrupting inside a handler-critical section).

## Phase 5 — Memory management (paging)
Goal: virtual memory works on RISC-V.

Work:
- Replace x86-64 4-level paging (CR3/CR4/PAE, PSE, NX bit) with **Sv39** (or Sv48): 3-level page table, 4 KiB pages, PTE format (V/R/W/X/U/A/D, PPN), `satp` register, **`sfence.vma`** after table changes, and enabling via `sstatus.SUM/MXR` as needed.
- Adapt the kernel's existing page-table *builder* code (if any is arch-generic) and its address-space assumptions: identity mapping region, kernel half vs user half layout can stay similar; verify kernel link address and heap/stack regions in the new memory map (RAM starts at `0x8000_0000` on virt).
- Handle the MMIO region mapping (UART, PLIC, CLINT, VirtIO at `0x1000_0000`–`0x2fffffff` range) with device (non-cached, execute-never) attributes — RISC-V PTEs have no caching bit like x86 PTEs; on QEMU (no real cache coherence concern) plain mapped pages suffice, but note it.
- Keep the allocator (physical frame allocator, if present) fed by the DTB memory map instead of e820/multiboot memory map.

**Verify:** with MMU on, the kernel still runs (test: enable paging, jump to a high-half address, print); a known-bad pointer access raises a *translated* page fault with correct `stval`; mapping/unmapping/remapping a page works (write pattern, unmap, remap, read pattern); boot survives with paging enabled from Phase 3's stub onward if you choose to enable early.

## Phase 6 — Syscalls, process/thread model, remaining drivers
Work:
- Port syscall entry (`ecall` path) and any user-mode support (RISC-V user mode: `sstatus.SPP`, `sepc`, trap delegation to S-mode; if your kernel has userland, this is a significant subproject).
- Port any remaining devices: VirtIO on virt (MMIO transport at `0x1000_1000`) replaces whatever x86 used (IDE/VGA/PS2 etc.); network/disk via VirtIO-net/VirtIO-blk if present.
- Optional SMP: secondary harts are described in the DTB (`cpu` nodes, `riscv,isa`); bring-up via OpenSBI HSM extension (`sbi_ecall`), *not* INIT-SIPI-SIPI. Per-hart state, IPIs via CLINT software interrupts.

**Verify:** syscall round-trip returns correct values; VirtIO device probe finds the device via DTB and completes a request (e.g., read a block or send a ping); on SMP, both harts execute and an IPI is delivered (counter test).

## Phase 7 — Regression, cleanup, CI
Work:
- Unify build: single `cargo build --target <arch>` per arch, shared core tests where arch-neutral; keep hardware tests in QEMU smoke tests (boot, panic, timer, paging assertions printed/parsed).
- Remove leftover x86 assumptions from core code (e.g., "interrupts arrive on vector N", "port I/O exists", "33 MHz PIT").
- Document the arch contract in `arch/mod.rs` so future ports (aarch64?) have a template.

**Verify:** both targets build from a clean checkout; QEMU smoke tests pass on both; no `unsafe` or `cfg` outside `arch/` blocks in core logic; a fresh clone can run `make run-x86` and `make run-riscv` and see expected serial output.

---

## Summary: per-architecture abstraction table

| Concern | x86_64 | riscv64gc (QEMU virt) |
|---|---|---|
| Boot protocol | Multiboot/GRUB, memory map in info struct | QEMU `-kernel`/OpenSBI: hartid in `a0`, DTB in `a1` |
| Hardware description | e820 / CPUID | Device tree (must parse) |
| Console | Port I/O COM1 `0x3f8` | MMIO 16550A at `0x1000_0000` |
| I/O model | `inb/outb` ports | MMIO only (no port I/O) |
| Privilege model | Rings 0/3, `iret`, `syscall` | M/S/U modes, `sret`, `ecall`, OpenSBI in between |
| Trap entry | IDT vectors, hardware frame | `stvec`, single entry, `scause`/`stval`, manual frame |
| Interrupt enable | EFLAGS.IF | `sstatus.SIE` |
| Interrupt controller | PIC/APIC/IOAPIC | PLIC (`0x0c00_0000`) + CLINT (`0x0200_0000`) |
| Timer | PIT/HPET/TSC | CLINT `mtime`/`mtimecmp` (10 MHz) or Sstc |
| Paging | CR3/CR4, 4-level, NX bit | `satp`, Sv39 3-level, `sfence.vma` |
| Halt | `hlt` | `wfi` |
| Registers access | MSR (`rdmsr/wrmsr`) | CSRs (`csrr/csrw`) |
| SMP | APIC, SIP start | DTB hart list, OpenSBI HSM, CLINT IPIs |
| Link/load address | bootloader-defined | `0x8020_0000` (QEMU virt convention) |

**Riskiest steps, in order:** (1) the M-mode vs S-mode decision in Phase 3 — it determines whether you can use `stvec`/PLIC directly or must go through OpenSBI; (2) trap frame semantics in Phase 4 (RISC-V gives you far less hardware help than x86); (3) paging enablement in Phase 5. Everything else is mechanical.

If you drop the kernel source into `/work`, I can do Phase 0 (the audit) for real and scaffold the `arch/` module split.

### Answer E

Porting a kernel from `x86_64` to `riscv64gc` involves shifting from a complex, CISC-based architecture with legacy baggage (like GDT, IDT, and APIC) to a lean, RISC-based architecture with a modular design (Machine, Supervisor, and User modes).

Below is the execution plan, organized by phase.

### 1. Phase-by-Phase Work Order

| Order | Phase | Primary Tasks |
| :--- | :--- | :--- |
| **1** | **Toolchain & Build** | Install `riscv64gc-unknown-none-elf` target; create RISC-V specific linker script; update `Cargo.toml`/build scripts. |
| **2** | **Bootstrapping** | Write assembly startup (`entry.s`) to set up stack, clear BSS, and jump to Rust `kmain`. |
| **3** | **Early Console** | Implement MMIO driver for the QEMU `virt` UART (usually at `0x10000000`). |
| **4** | **Memory Management** | Implement Sv39 (or Sv48) page table structures; setup identity mapping for boot; enable MMU via `satp` register. |
| **5** | **Trap Handling** | Setup `stvec`; write assembly trap entry to save/restore registers; implement the RISC-V exception/interrupt dispatcher. |
| **6** | **Interrupt Controller** | Implement the PLIC (Platform-Level Interrupt Controller) driver for external interrupts. |
| **7** | **Timer & Scheduling** | Implement CLINT/ACLINT (Machine-mode timer) or Supervisor-mode timer handling using `mtime`/`mtimecmp`. |
| **8** | **Multicore (Harts)** | Implement Hart (hardware thread) startup and Inter-Processor Interrupts (IPI). |

---

### 2. Architectural Abstractions Required

To keep the core kernel logic platform-agnostic, you must abstract the following components:

| Component | `x86_64` Implementation | `riscv64gc` Abstraction Requirement |
| :--- | :--- | :--- |
| **CPU State** | Registers (RAX, RSP, etc.), Segments | Generic `Context` struct mapping RISC-V registers (x1-x31, epc, sepc, etc.). |
| **Memory Model** | 4-level/5-level Paging, CR3 | Page table walker and translation logic for Sv39/Sv48. |
| **Interrupts** | APIC (Local/IOAPIC), IDT | PLIC driver and a generic "Interrupt Controller" trait. |
| **Exceptions** | Interrupt Descriptor Table (IDT) | A single trap entry point using `stvec` and `scause` decoding. |
| **Timers** | PIT / APIC Timer | A timer abstraction reading from memory-mapped `mtime` registers. |
| **Privilege** | Rings (0, 3) | Mode switching (Machine $\leftrightarrow$ Supervisor $\leftrightarrow$ User). |
| **Instruction Set** | x86 Instructions (CLI, STI, etc.) | Inline assembly or `core::arch::riscv64` intrinsics for `sret`, `sfence.vma`, etc. |

---

### 3. Verification Steps

At each milestone, perform these specific checks:

#### **Step 1: Build Verification**
*   **Check:** Does `cargo build` succeed for the RISC-V target?
*   **Verification:** Inspect the ELF header (using `riscv64-unknown-elf-objdump`) to ensure the entry point and memory sections (`.text`, `.data`, `.bss`) align with your linker script and the QEMU `virt` memory map (starting at `0x80000000`).

#### **Step 2: Boot Verification**
*   **Check:** Does QEMU reach the first line of Rust code?
*   **Verification:** Use `qemu-system-riscv64 -d cpu` to trace execution. If it hangs immediately, check if the stack pointer (`sp`) was correctly initialized in assembly.

#### **Step 3: Console Verification**
*   **Check:** Can you print "Hello RISC-V"?
*   **Verification:** Verify characters appear in the QEMU terminal. This confirms MMIO access is working and the memory map is correct.

#### **Step 4: MMU Verification**
*   **Check:** Does the kernel survive enabling virtual memory?
*   **Verification:** Attempt to access a memory address that is *not* mapped. If the kernel triggers a Page Fault and your trap handler catches it (even if it just hangs), the MMU and exception routing are working.

#### **Step 5: Trap/Exception Verification**
*   **Check:** Can the kernel handle a software exception?
*   **Verification:** Execute the `ebreak` instruction. The kernel should jump to your trap handler. Verify that the `scause` register correctly identifies the exception type.

#### **Step 6: Interrupt/Timer Verification**
*   **Check:** Does the kernel respond to asynchronous events?
*   **Verification:** Set a timer interrupt. The kernel should transition from a loop to an interrupt handler. For PLIC, trigger a virtual interrupt via QEMU to ensure the interrupt flow (PLIC $\rightarrow$ CPU $\rightarrow$ Handler) is intact.

### Answer F

The workspace is empty (no kernel source to inspect), so I'll produce the porting plan as a standalone artifact. Here it is:

# Porting Plan: Rust Kernel x86_64 → riscv64gc (QEMU `virt`)

## Phase 0 — Environment & toolchain (no code changes)
**Work:**
- Install `riscv64gc-unknown-elf` / `riscv64imac-unknown-none-elf` target (or your custom target JSON matching `rv64imac` + privilege spec).
- Install/verify QEMU with `virt` machine support (`qemu-system-riscv64 -M virt`).
- Set up cross-build: `cargo build --target riscv64gc-unknown-none-elf`, a linker script for the RISC-V memory map (QEMU virt: RAM at `0x8000_0000`, UART at `0x1000_0000`, CLINT at `0x0200_0000`, PLIC at `0x0c00_0000`).

**Verify:** `qemu-system-riscv64 -M virt -nographic` boots far enough to print something (e.g., via OpenSBI/fw_jump); a trivial "hello world" kernel that writes to UART 16550A at `0x1000_0000` prints on stdout.

## Phase 1 — Architecture abstraction layer (core refactor)
**Work:** Introduce an `arch` module with cfg-gated backends:

| Concern | x86_64 | riscv64gc |
|---|---|---|
| Boot entry & state | Multiboot2 header; magic/MBI info in registers | `entry.S`-style bare entry; `a0`=hartid, `a1`=DTB pointer; no boot protocol — parse Device Tree |
| Console | COM1 `0x3F8` via port I/O (`inb/outb`) | UART16550A MMIO at `0x1000_0000`; must be MMIO-safe (no speculative access) |
| Interrupt controller | PIC (8259) / APIC / IOAPIC | PLIC for external, CLINT for timer/software IPIs |
| Timer | PIT/HPET/APIC timer or `rdtsc` | CLINT `mtime`/`mtimecmp` (per-hart), or Sstc extension |
| Privilege/mode | Ring 0/3, EFLAGS, IDT | Machine/Supervisor/User modes, `stvec`, `sepc`, `scause`, `sstatus`, `satp` |
| Trap entry | IDT gates + ISR stubs | `stvec` vector (all traps to one handler) + assembly trap stubs saving regs |
| Context switch | `swapgs`, TSS, `iretq` | Saved `s*` CSRs, manual `sret`, callee-saved reg save/restore in asm |
| Address translation | 4-level paging, CR3, `invlpg` | Sv39/Sv48, `satp`, SFENCE.VMA |
| Atomics/memory order | TSO already matches | RISC-V has same RCsc/RCpc model — mostly portable, but verify fences (`fence`, `fence.i`) |
| CPU features | `cpuid` | Device Tree `riscv,isa` string; no cpuid equivalent |
| Panic/halt | `hlt`, `cli` | `wfi`, disable via `sstatus.SIE` |

Define traits or a macro-based `arch::` module (e.g., `arch::console::write_byte`, `arch::interrupts::init/enable/disable`, `arch::timer`, `arch::context`), and gate with `#[cfg(target_arch = "x86_64")]` / `#[cfg(target_arch = "riscv64")]`.

**Verify:** x86_64 build still passes all existing tests after refactor (regression gate). Unit tests for arch-neutral logic unchanged.

## Phase 2 — Boot & device tree
**Work:**
- Write RISC-V entry assembly: zero `bss`, set `sp` to a per-hart stack, call Rust `kernel_main(hartid, dtb_ptr)`.
- Write a minimal Device Tree parser (flat device tree from QEMU: find `cpus`, `memory`, `chosen/bootargs`, `soc` nodes with UART/intc/CLINT addresses).
- Handle multiple harts (QEMU virt default `-smp`): decide SMP-or-uniprocessor-first (start single-hart: only hart 0 proceeds, others park in `wfi`).

**Verify:** Kernel boots on QEMU virt, prints "booting" with correct hart ID; DT parse finds UART and CLINT addresses (dump them and compare against `qemu -d` output or QEMU source defaults).

## Phase 3 — Console & panic handler
**Work:** Replace port-I/O console with MMIO 16550A (LSR/THR registers at `0x1000_0000`); implement `PanicHandler` that prints and then loops (optionally `wfi` or write to QEMU's exit via `riscv,isa`-independent trick: sbi `shutdown` isn't available pre-SBI — use `-no-reboot`/trap into OpenSBI or just halt).

**Verify:** `panic!()` output appears on QEMU stdout; normal `println!`-style output works; no MMIO ordering bugs (use volatile reads).

## Phase 4 — Trap handling
**Work:**
- Set `stvec` to assembly trap vector; save all registers, dispatch on `scause` (exceptions vs. interrupts), restore, `sret`.
- Map exceptions: illegal instruction, misaligned load/store, page fault (`scause` codes 2/4/5/6/7/12/13), env-call-from-S-mode (code 9 — used for `ebreak`/debug).
- Route CLINT timer interrupts (software interrupts for IPIs later).

**Verify:** Trigger each exception deliberately (e.g., read from unmapped address → page-fault panic prints `scause`, `sepc`, `stval`); timer interrupt fires (increment a counter, assert in test); `ebreak` returns cleanly.

## Phase 5 — Timer
**Work:** Implement `arch::timer` over CLINT: read `mtime` (MMIO `0x0200_0000` region or `rdtime` if available), set `mtimecmp` per hart, enable via `mie.STIE` + `sstatus.SIE`. Provide a monotonic clock + sleep/delay abstraction used by the scheduler.

**Verify:** Time advances monotonically across timer interrupts; sleep(N ms) blocks ~N ms (check against QEMU wall clock or `rtc`); compare `rdtime` vs `mtime` read agreement.

## Phase 6 — Interrupts & PLIC (if devices needed)
**Work:** If the kernel uses external devices ( VirtIO block/net on virt), implement PLIC driver: claim/complete via MMIO, per-hart enable registers, priority setup. Otherwise defer — CLINT-only first.

**Verify:** A VirtIO device (e.g., `virtio-net` with `-net user` or `virtio-console`) can raise and service an interrupt; counter of handled IRQs increments.

## Phase 7 — Memory management (Sv39/48)
**Work:**
- Port page-table code: x86_64 4-level → RISC-V Sv39 3-level (or Sv48). PTE bit layout differs (V/R/W/X/U/A/D flags, PPN encoding).
- `satp` setup, `sfence.vma` after table changes, `sstatus.SUM`/`MXR` semantics if user mode planned.
- Boot-time page table: map kernel at `0x8000_0000`, UART MMIO uncached (RISC-V has no MTRR/PMA via DT — use PMA or just rely on QEMU defaults).

**Verify:** Page-fault handler shows correct `stval`/`satp`; kernel runs with paging enabled; access to unmapped VA traps; existing alloc/mmap tests pass.

## Phase 8 — Context switching / scheduler (if preemptive)
**Work:** Replace x86 `iretq`-based switch with RISC-V: save callee-saved regs + `sp`, `sret`-based return path, per-hart task stacks. IPIs via CLINT software interrupts replace APIC IPIs.

**Verify:** Two tasks alternate; timer-driven preemption works (task switch counter); no register corruption under stress (run checksum tests in tasks).

## Phase 9 — SMP (optional, later)
**Work:** Hart startup via DT `cpus` nodes (start hart N by writing to... on QEMU virt there's no PSCI — use OpenSBI HSM via SBI ecall `sbi_set_timer`-style `sbi_hart_start` if SBI present, or boot `-smp 1` only initially). Per-hart stacks, boot hart synchronization.

**Verify:** `-smp 2` boots both harts (hart 1 prints its ID); IPI between harts delivered via CLINT MSIP.

## Phase 10 — CI & regression
**Work:** Add `riscv64gc` target to CI with headless QEMU run + expected-output assertion (`qemu-system-riscv64 -M virt -nographic -kernel target/.../kernel.bin -machine dumpdtb` cross-check). Keep x86_64 job green.

**Verify:** Both architectures pass the same functional test suite through the shared `arch` trait API; boot-to-shell (or boot-to-test-harness) works on both.

---

### Suggested ordering summary
1. Toolchain + QEMU smoke test → 2. `arch` abstraction refactor (x86 regression gate) → 3. RISC-V boot + DT → 4. Console/panic → 5. Traps → 6. Timer → 7. PLIC/VirtIO → 8. Paging → 9. Scheduler → 10. SMP → 11. CI.

Each step has a concrete verification artifact (QEMU stdout capture, register dump assertions, or passing test suite), so regressions are caught per-step rather than at the end.

### Answer G

The working directory is empty, so I'll provide the plan as requested. Here's a complete porting plan for moving a small Rust kernel from x86_64 to riscv64gc on QEMU's virt machine.

## Ordered Work Items

### 0. Audit the existing x86_64 codebase
Inventory everything that is architecture-specific so you know what abstractions you need:
- Boot path (multiboot2? boot0? direct QEMU boot?)
- GDT/IDT/TSS setup, interrupt handling
- Paging setup (CR3, page tables, PAT)
- Interrupt controller usage (PIC/APIC/IOAPIC)
- Timer (PIT/HPET/APIC timer)
- Console/serial (COM ports)
- CPU features used (e.g., x86-specific instructions, MSR access)

**Verify:** you have a written list of every x86-specific item with file/line references.

### 1. Set up the RISC-V toolchain and build target
- Install `riscv64gc-unknown-elf` (or `riscv64imac-unknown-none-elf`) target via rustup
- Add a linker script for the QEMU virt memory map: RAM at `0x8000_0000`, start in machine mode
- Build a trivial `kernel_main` that writes to the UART (virt uses NS16550A at `0x1000_0000`)

**Verify:** `cargo build --target riscv64gc-unknown-none-elf` succeeds; a bare binary boots far enough to print "hello" on QEMU serial.

### 2. Create the architecture abstraction layer
Define a trait/module boundary, e.g. `arch::x86_64` and `arch::riscv64`, gated by `#[cfg(target_arch)]`. Abstract at minimum (list below). Use conditional compilation in `lib.rs`/`main.rs` so both backends can coexist.

**Verify:** the x86_64 build still compiles and passes all existing tests after the refactor; no behavior change on QEMU x86_64.

### 3. Implement RISC-V boot
- QEMU virt boots into machine mode at `0x1000_0000` (firmware/`-bios`) or directly at RAM if you provide `-kernel`. Prefer `-kernel` with a small loader or raw ELF.
- Write `start.S`: set up stack pointer, clear BSS, call `rust_main` in machine mode.
- Decide privilege model: stay in machine mode (simplest for a small kernel) or use OpenSBI to drop into supervisor mode.

**Verify:** QEMU boots your ELF (`qemu-system-riscv64 -machine virt -bios none -kernel kernel.bin -nographic`), your entry point is reached, serial output works.

### 4. Abstract and implement the interrupt/exception layer
- x86: IDT handlers; RISC-V: trap vector via `stvec`/`mtvec`, delegated traps via `medeleg`/`mideleg`.
- Abstract: `Interrupt`/`Exception` enums, enable/disable interrupts, trap entry/exit.
- RISC-V specifics: save/restore all 32 registers + CSR handling on trap; distinguish machine vs. supervisor traps.

**Verify:** deliberate traps (e.g., divide by zero, invalid instruction) produce a printable panic message with the correct cause code; interrupt enable/disable works.

### 5. Implement the timer
- Abstract: "set a periodic/one-shot tick", "read a monotonic counter".
- x86: PIT/APIC timer. RISC-V: use `mtime`/`mtimecmp` (CLINT on virt) via supervisor/machine CSRs, or QEMU's virt timer device.
- Wire the tick to the scheduler.

**Verify:** a tick counter increments; a sleep/yield test behaves the same as on x86_64 (compare timing logs).

### 6. Implement the console/serial abstraction
- x86: COM1 at I/O ports `0x3F8`. RISC-V virt: NS16550A MMIO at `0x1000_0000`.
- Abstract: `Serial::write_byte`, init. MMIO access needs `volatile` reads/writes (`core::ptr` with appropriate ordering, or `rw`/`tock-registers` crate).

**Verify:** `printk`/println works identically on both targets.

### 7. Implement memory management abstraction
- Abstract: map/unmap page, allocate frame, enable paging, address-space switch.
- RISC-V: Sv39 (or Sv32 for `rv32`; `gc` implies 64-bit so Sv39/Sv46). Page table root in `satp` (or `satp`-equivalent via CSRs), TLB flush via `sfence.vma`. Page-table format differs (RISC-V: 4KB pages, 512 entries/level, flags in PTE bits).
- Handle the boot-time mapping carefully (QEMU virt RAM starts at `0x8000_0000`, not 0).

**Verify:** kernel can map a page, write to it, unmap it, and take a page fault on unmapped access with a correct fault address in the message.

### 8. Implement multitasking/context switch
- Abstract: `switch_to(TaskA, TaskB)` saving/restoring the architectural state.
- x86: push IRET frame, `iretq`. RISC-V: save/restore callee-saved regs (`s0–s11`, `sp`, `ra`), `mret`/`sret`, set `mepc`/`sepc` + `mstatus`/`sstatus` MPIE/SPIE bits, handle `mscratch`/`sscratch` for the task pointer.
- Per-task stack and TCB layout may need an arch field for saved state.

**Verify:** two coroutines ping-pong; each switch preserves state; a round-robin scheduler test interleaves deterministically on both targets.

### 9. Abstract any remaining arch hooks
- CPU halt/idle (`hlt` vs `wfi`)
- Cache/TLB invalidation ops (`invlpg`/CR3 vs `sfence.vma`)
- I/O port vs MMIO access primitives (`in`/`out` vs memory-mapped)
- Any arch-specific init (GDT/TSS vs PMP setup via `pmpaddr`/`pmpcfg` if needed)

**Verify:** full feature parity test suite runs on both targets.

### 10. CI / regression
- Add a CI job that builds and boots both targets in QEMU with a smoke-test script (serial output assertion).

**Verify:** CI passes for x86_64 and riscv64gc.

## What must be abstracted per architecture (summary table)

| Concern | x86_64 | RISC-V 64 (virt) |
|---|---|---|
| Boot entry | multiboot2 / BIOS load | QEMU `-kernel`, machine-mode start |
| Privilege model | rings 0/3 | machine/supervisor modes (OpenSBI or direct) |
| Trap dispatch | IDT | `stvec`/`mtvec` + delegation CSRs |
| Timer | PIT/APIC timer | CLINT `mtime`/`mtimecmp` |
| Interrupt controller | PIC/APIC | CLINT + PLIC |
| Paging | CR3, x86-64 page tables | `satp`, Sv39 page tables |
| TLB flush | `invlpg`/CR3 reload | `sfence.vma` |
| Console | COM1 I/O ports `0x3F8` | NS16550A MMIO `0x1000_0000` |
| I/O access | `in`/`out` instructions | MMIO volatile accesses |
| Halt/idle | `hlt` | `wfi` |
| Context switch | IRET frame | callee-saved regs + `mepc`/`mstatus` |
| Memory map | varies | RAM at `0x8000_0000`, UART `0x1000_0000` |

## Key verification strategy
At every step, run the *same* kernel feature tests on both QEMU targets (x86_64 and `qemu-system-riscv64 -machine virt`) and diff the serial output. The x86_64 path must remain green throughout; any RISC-V-only hack should be isolated behind the `arch::riscv64` module so a failure is always attributable to one backend.

### Answer H

No kernel code exists in `/work` yet, so here's a complete, ordered porting plan you can execute against your existing tree.

# Porting Plan: Rust Kernel x86_64 → riscv64gc (QEMU `virt`)

## Phase 0 — Baseline & Toolchain (before touching kernel code)

**Work:**
1. Add Rust target `riscv64gc-unknown-none-elf` (or `riscv64imac-unknown-none-elf` if you skip the F/D extension initially).
2. Install `riscv64-unknown-elf-gcc` / `llvm` toolchain + QEMU ≥ 7.0.
3. Verify `cargo build --target riscv64gc-unknown-none-elf` produces an object file for a trivial `#![no_std]` binary.
4. Confirm QEMU works: `qemu-system-riscv64 -M virt -nographic` boots something (even OpenSBI).

**Verify:** Toolchain compiles a no-std binary; QEMU runs a hello-world that writes to UART (0x10000000 on `virt`, NS16550A).

## Phase 1 — Identify and Abstract Per-Architecture Surface

These are the things that **must** be behind a cfg/abstraction layer:

| Concern | x86_64 | riscv64gc |
|---|---|---|
| **Boot protocol** | Multiboot2 / limine frame, info struct passed in registers | QEMU `virt` loads kernel at 0x80200000 with `a0`=hartid, `a1`=DTB pointer (bare-metal, no bootloader) |
| **Entry/stack setup** | Multiboot stub, GRUB-defined stack | Assembly `_start`: set `sp` to a known symbol, zero `.bss`, jump to Rust `kernel_main(hartid, dtb)` |
| **Interrupt controller** | PIC/APIC/IOAPIC + IDT vectors | CLINT (timer/software IPI) + PLIC (external), or AIA if enabled; `stvec`/`sie`/`sip`/`sstatus` CSRs |
| **Trap handling** | IDT entries, `int` gates, error codes, `iretq` | Trap frame saved by stvec handler; `sstatus.SPP`, `sepc`, `scause`, `stval`; `sret` |
| **Memory mapping / paging** | 4-level page tables, CR3, PTE flags (PWT/PCD/A/D bits differ) | Sv39/Sv48 page tables, `satp`, R/W/X bits, PMA/PBMT (if applicable) |
| **Physical memory layout** | e820 memory map from bootloader | Device tree (`/memory` node) or hardcoded `virt` layout: RAM @ 0x80000000, UART @ 0x10000000, CLINT @ 0x02000000, PLIC @ 0x0c000000 |
| **Console** | COM1 @ 0x3F8 or VGA text buffer | NS16550A @ 0x10000000 (same register semantics, different base + no IRQ needed for polling) |
| **Timer** | PIT / HPET / APIC timer / TSC | CLINT `mtime`/`mtimecmp` (64-bit, per-hart compare) |
| **Atomics/fences** | `mfence`, locked prefix | `fence`, `fence.i`, `lr.w/sc.w` or A-extension AMOs; RVWMO memory model |
| **Context switch (if any)** | Push/pop GPRs, `rip`/`rflags`/`cs` | Save/restore all 31 GPRs + `fp`; return via `sret`; no flags register — callee-saved differs |
| **I/O access** | `in`/`out` instructions (port I/O) | MMIO only — `virt` has **no** port I/O; every `in/out` becomes a `read_vol`/`write_vol` to a mapped address |
| **Halt/idle** | `hlt` | `wfi` (needs delegate or trap handling if S-mode isn't yours) |
| **Endianness/ABI** | Little-endian, SysV | Little-endian, same LP64D ABI — mostly compatible, but check asm calling conventions |
| **Cache/TLB maintenance** | `invlpg`, CR3 reload | `sfence.vma`, `fence.i` for self-modifying code |

**Recommended structure:**
```
kernel/
  src/arch/mod.rs        // cfg-gated re-exports
  src/arch/x86_64/...
  src/arch/riscv64/...
  src/arch/riscv64/entry.asm   // _start: sp setup, bss zero, call rust main
```
Use `#[cfg(target_arch = "riscv64")]` plus a thin `arch` module with trait-or-fn aliasing so generic kernel code never sees `#if` soup.

## Phase 2 — Boot & Console (first runnable riscv64 binary)

**Work:**
1. Write `entry.S` (or `global_asm!`): set `sp` to `_stack_top`, zero `.bss`/`__bss_start..__bss_end`, copy DTB ptr/hartid into args, `jal kernel_main`.
2. Write linker script: load at 0x80200000, define `_stack_top`, `_stack_bottom`, `__bss_start/end`, place `.text`/`.data`/`.bss`/`.rodata`.
3. Port console driver: replace port-I/O paths with MMIO NS16550A at 0x10000000. Keep the same `Console` trait/interface.
4. Build image: on `virt` you can often just `-bios` your kernel ELF directly (QEMU ≥ 8 supports `-kernel`), or `-drive` a raw image with a small bootloader.

**Verify:**
- `qemu-system-riscv64 -M virt -nographic -kernel kernel.elf -bios none` prints your banner.
- If nothing prints: check UART clock/enable regs, check `a1` DTB is being passed, single-step in QEMU's GDB stub (`-s -S`).

## Phase 3 — Memory Management

**Work:**
1. Parse DTB `/memory` node (or hardcode for `virt`) to build a physical memory map; replace e820 consumer.
2. Port physical frame allocator to work off the new memory map (allocator logic itself is arch-neutral — good reuse test).
3. Write page-table code: Sv39 (39-bit VA, 3 levels) with `satp` management. Abstract behind `arch::mm::{map_page, unmap_page, flush_tlb}`.
4. Handle the boot state: QEMU `virt` starts in M-mode or with paging off depending on `-bios`; if you boot bare, you're in M-mode — decide whether to write OpenSBI or run directly in M-mode (simplest for a toy kernel) or S-mode via OpenSBI.
5. Set up identity or kernel-half mapping; switch `satp`.

**Verify:**
- QEMU GDB: after `satp` write, `info registers` shows correct mode; read back a known address through the new mapping.
- Test: allocate a frame, map it, write a pattern, unmap, remap, confirm no stale translation (use `sfence.vma` correctly).
- Run with `-d mmu` QEMU logging to catch translation errors.

## Phase 4 — Interrupts & Traps

**Work:**
1. Define trap frame layout matching what your `stvec` handler saves (all 31 GPRs + ` CSR`s).
2. Write `stvec` handler in asm: save frame, dispatch by `scause` (exception vs. interrupt, cause code), restore, `sret`.
3. Program CLINT: set `mtimecmp` for a periodic tick; handle supervisor timer interrupt (cause 5).
4. Program PLIC if you need external devices (UART IRQ optional; polling is fine first).
5. Replace IDT-vector dispatch with `scause`-based dispatch; keep a common `handle_interrupt(cause)` core.
6. Implement `wfi`-based idle in the scheduler loop (if you have one).

**Verify:**
- Timer tick fires: counter increments, UART heartbeat prints.
- Deliberately execute an illegal instruction → trap handler prints `scause`/`stval` and either halts or recovers; QEMU log shows the right cause.
- Test nested/re-entrant trap: take a timer interrupt inside the trap handler.

## Phase 5 — Architecture-Specific Refactor Sweep

**Work:**
1. Grep for leftover x86-isms: `inb/outb`, `cli/sti`, `hlt`, `rdtsc`, inline asm with x86 mnemonics, hardcoded 0x3F8/0x20 etc.
2. Move every remaining arch detail into `arch/` modules; generic code should compile for both targets with only `cargo build --target ...` differences.
3. Fix atomics/fences: ensure `volatile` MMIO accesses use `core::ptr` reads/writes with proper ordering (`fence rw,rw` before/after device handshake where needed).
4. If multithreaded: port context switch to RISC-V register set; note RISC-V has no "flags" — save/restore `fp` and respect callee-saved regs.

**Verify:**
- `cargo build --target x86_64-unknown-none` **and** `riscv64gc-unknown-none-elf` both succeed from the same source.
- CI script runs both QEMU instances and greps expected output.

## Phase 6 — Integration & Regression

**Work:**
1. Add a QEMU run script per arch:
   - riscv64: `qemu-system-riscv64 -M virt -nographic -kernel target/.../kernel -bios none` (or with OpenSBI `-bios fw_jump.elf` if you went S-mode).
   - x86_64: your existing QEMU/bootloader command.
2. Add automated smoke tests: banner printed, timer ticks N times, memory test passes, trap test passes — each arch emits a PASS/FAIL line the test harness checks.
3. Document the `virt` memory map and boot assumptions in a README.

**Verify (final acceptance):**
- Both architectures boot from clean checkout with one command.
- No `unsafe` outside `arch/` modules (or at least audited).
- QEMU exit code / serial output matches expected in CI.

## Key Risks / Gotchas to Watch

- **M-mode vs S-mode:** bare `-bios none` puts you in M-mode. Deciding to stay in M-mode simplifies things (no OpenSBI dependency) but means you own everything; using OpenSBI is more realistic but adds a boot dependency. Decide in Phase 3 before writing much code.
- **No port I/O on `virt`:** any driver ported assuming `in/out` must be rewritten as MMIO — audit early.
- **RVWMO is weakly ordered:** x86 code that accidentally relied on TSO (e.g., lock-free queues without fences) may break silently. Add `fence` in the arch abstraction and test concurrency.
- **`fence.i`** is required after writing code to memory (rarely needed, but matters for any JIT/self-modifying path).
- **DTB parsing:** if you hardcode the `virt` layout you can skip it, but parsing it makes the kernel portable to other RISC-V boards later.

Suggested execution order is strictly Phases 0→6; each phase ends with a bootable, verifiable kernel state, so you can always bisect back.

### Answer I

There's no existing Rust kernel in `/work` (the directory only holds Pi harness config), so the plan below covers a typical small `no_std` Rust kernel (`uart`/console → trap/timer → memory; single boot hart; no SBI firmware). Step 0 inventories the real source; every step lists its acceptance checks. Two facts in the plan are marked "verify" — they depend on your QEMU version/machine config; confirm before implementing rather than trusting a doc.

# Port plan: x86_64 → riscv64gc (QEMU `virt`)

## Scope and assumptions
- Target: `riscv64gc-unknown-none-elf` (stable toolchain; ISA = RV64I + M + A + C, i.e. **no F/D**).
- Machine: QEMU `virt` (classic CLINT+PLIC, M-mode; **no S-mode, no SBI firmware**).
- Kernel runs in **M-mode**, single boot hart initially; `-smp N` later.
- Input source is empty, so treat `Step 0` as inventory of your actual kernel.

## Ground rules
- Kernel prints **only** over the ns16550 UART (`0x10000000`) until console+trap+timer work — it's the ground truth.
- Never rely on register state at reset: all GPR unspecified, no stack, no MMU. Entry code must build constants via linker-provided symbols (`lui`/`addi`) and set `sp` first.
- Do **not** use floating point anywhere — `riscv64gc` has no F/D extension, so FP ops would silently become soft-float calls (missing symbols → link errors, or slow emulation). Audit the kernel and CI with disassembly.
- Verify any "hardcoded" QEMU address against your QEMU version's docs/source before relying on it. Memory map below is the classic virt map: RAM at `0x80000000` (size via `-m`, verify default), UART `0x10000000`, CLINT `0x02000000` (1 MiB), PLIC `0x0c000000` (~16 MiB).

## Work order (each with acceptance checks)

**Step 0 — Inventory & abstraction boundary.** Map the x86 tree. Greedily grep for: `cpuid|cpuidsn|cpuid|rdmsr|wrmsr|cr0|cr3|cr4|msr,|llvm|idt|pic|lapic|pit|8254|sse|avx|hlt|cli|sti|syscall|swapgs|sti|stos|mov cr|idiv|cpuid|stack_guard|stack overflow|sample` and any `global_asm!`/`asm!` with `push`/`hlt`/`cli`. Define a `arch/` module surface (`init`, `serial_putchar`, `time_now`, `tick_callback`, `panic_dump`, `trap_handler`, `cpu_features`, `mmio_write/read`, `context_save` if present) and keep everything else `no_std`-portable.
*Verify: every x86-specific symbol enumerated has an `arch/` counterpart or a `TODO(arch)` note; no unknown references.*

**Step 1 — Toolchain & QEMU.** `rustup target add riscv64gc-unknown-none-elf`; verify `qemu-system-riscv64 --version`, `-machine help | grep virt`, `-cpu rv64` (or default). Get `cargo` + `llvm-objdump` working.
*Verify: `rustc --version`, `qemu-system-riscv64 --version`, `rustc --print target-list | grep gc`, build deps present. No soft-float: `llvm-objdump -t` shows no `__adddf3`/`__muldf3`-style symbols.*

**Step 2 — Build skeleton.** `Cargo.toml` (`no_std`, `no_main`, `panic="abort"`), `.cargo/config.toml` pinning `target`, custom `linker.ld` (RAM at `0x80000000`; `.text`/`.rodata`/`.data`/`.bss` in RAM; `ENTRY(_start)`; `KEEP(.text.init)` alignment to 4 KiB), `global_asm!` reset/entry. Domain code: `#[panic_handler]`.
*Verify: `cargo build --target riscv64gc-unknown-none-elf` green; `readelf -h` shows entry at expected address; `llvm-objdump -h` shows ELF segments at 0x80000000; entry code has no FP; `-C link-args` wiring correct.*

**Step 3 — Bootable reset smoke test.** Entry asm (build `sp` via linker symbol; zero `.bss`; set `mtvec` to a minimal handler; init UART 16550 polling, base `0x10000000`; print banner).
*Verify:**
- `qemu-system-riscv64 -machine virt -cpu rv64 -bios none -kernel <ELF> -m 128M -display none -serial stdio -monitor none` (see boot command below) — banner on UART within a timeout (`timeout 10 ... | tee out.log`).
- `grep -q banner out.log` → exit 0; `timeout` returns 0 (not 124) or a clean known stop; console output matches.
- No trap handler fires during known-good boot path (verify trap cause would be logged if it happened).*

**Step 4 — Console + panic handler.** Full `core::fmt::Write`-style `print`, `\n` → `\r\n` (check terminal rendering), panic handler prints message + `loop {}` later. Incorporate panic hooks.
*Verify: panic prints a message and loops (not "dead halt"); `\r\n` output renders; panic-no-recursion and no allocations on the panic path.*

**Step 5 — Timer.** CLINT: read `mtime` (offset `0x4000` within CLINT region), set `mtimecmp` (offset `0x4008 + 0x2000*hart`; **verify exact offsets against your QEMU source / spec**), enable `mie.mt` + `mstatus.mie`, handler reads pending `mip.mt`, clears via write-1, re-arms `mtimecmp` for next tick. Ver Notify tick callback.
*Verify:*
- `mtime` advances monotonically (read at two times ≥ a spin interval apart; must increase).
- Timer tick callback increments a counter at a plausible rate.
- Interrupt doesn't fire forever (no interrupt storm — handler clears `mip.mt` correctly).
- Known-rate calibration: verify tick count ≈ spin-time expectation.*

**Step 6 — Trap handling.** `mtvec` (direct mode) → trap handler; decode `mcause` (interrupt vs exception; fault causes by spec — **verify exception/cause table against the RISC-V privileged spec**; don't hardcode from memory), save/restore regs per `global_asm!` ABI, switch to a reserved trap stack, dispatcher call, `mret`.
*Verify:*
- Deliberate misaligned RAM access (e.g., `&buf[2]` where `buf: u32`) → handler runs, logs cause+address (`mtval`, `mepc`), then resumes — kernel still prints afterwards.
- Interrupt-cause path works (timer fires while kernel is in "normal" code).
- No stack overflow the handler introduced; no recursive trap.*

**Step 7 — Memory manager port.** Buddy/slab/physical free list — this is mostly **arch-independent**; only address constants change (RAM `0x80000000`+size). Verify alloc/free cycles with canaries (alloc pattern, free, reuse, double-free detection).
*Verify: N alloc/free cycles complete; reads back the correct bytes at the right addresses; double-free detected; heap top watermark matches printed region.*

**Step 8 — MMU (optional, late).** Sv39 (satp mode 8; `satp` = `(mode<<60)|PPN`). Identity map of RAM + MMIO regions first; verify:
- code/data/BSS accesses work with MMU on,
- UART/CLINT/PLIC accesses still work (identity map),
- deliberately unmapped access triggers **load/store page fault**, not a hang,
- `sfence.vma` correct after table updates (verify exact satp/PTE encoding against spec/QEMU source).
*Verify:* kernel still prints banner and fires timer with MMU on; faults are logged. Skip if x86 kernel had MMU disabled (then keep nothing).

**Step 9 — CPU features & port remaining piece.** `cpuid` → read `misa` CSR (or GET ISA features); log ISA string (should include `IMACG`); audit: atomics compile to lr/sc or `amo.*` instructions (objdump shows no `lfence`-equivalent needed; weak ordering — use acquire/release orderings correctly); verify **no** FP/vector instructions; verify GPR context save (callee-saved `s0–s11,sp,ra`) if SMP/sched exists.
*Verify:* `misa` parses expected ISA; objdump shows atomics via A-extension; no FP instructions; no stale `hlt`/`cli`/`syscall`/`cpuid` left anywhere (`grep -R`).*

**Step 10 — SMP (optional).** `-smp 2`. Harts 1+ start at the same reset vector in M-mode; `mhartid` valid (0,1,...). Each hart sets its own stack; verify independent MMIO init; disable MMU on additional harts until mapped.
*Verify:* both harts print "hart N boot"; timer works on hart 1; no shared-stack corruption.*

**Step 11 — Boot harness & regression gate.** `run.sh`:
```
timeout 10 qemu-system-riscv64 -machine virt -cpu rv64 -bios none \
  -kernel build/riscv64gc-unknown-none-elf/debug/kernel \
  -m 128M -display none -serial stdio -monitor none 2>&1 | tee out.log
```
Fail conditions: timeout (124), missing banner, missing tick counter, unexpected trap. Keep this green in CI.
*Verify:* scripted run passes from environment 0 (fresh tree) → exit 0 with expected output; reproducible across runs.*

## Per-architecture abstraction map (the "must abstract" list)

| Area | x86_64 (source) | riscv64gc (target) |
|---|---|---|
| Reset/boot entry | multiboot/GRUB, IA32e 64-bit, GDT/IDT/paging enables | QEMU reset vector at `0x80000000`, hart in M-mode, no stack → custom entry asm |
| Stack setup | bootloader-provided | **must set `sp` first**; `.bss` zeroed; 16-byte alignment |
| Privilege model | ring 0, 4-level paging (CR3, CR4) | M-mode, no S-mode; **optional** Sv39 via `satp` (mode 8) |
| Traps/exceptions | IDT + vectors, `cli`/`sti` | `mtvec` (direct) + `mcause`/`mepc`/`mtval` decode; `mstatus.mie` |
| Interrupts | PIC/APIC | CLINT timer (`mtime`/`mtimecmp`) + PLIC (external, optional) |
| Timer | PIT/APIC timer | CLINT `mtime`/`mtimecmp` (verify offsets per QEMU) |
| External devices | PIC/APIC IRQ | CLINT/PLIC (optional; external IRQ lines verify against machine) |
| Console | COM1 0x3F8 (16550) | ns16550 at `0x10000000` |
| CPUID | `cpuid` | `misa` CSR |
| Atomics | LOCK prefix / CMPXCHG | A extension (`lr/sc`, `amo.*`) — Rust `core::sync::atomic` handles it (gc target includes A) |
| MMIO | `outb`/`volatile` | volatile read/write via `core::ptr::write_volatile` |
| Feature detection | `cpuid` family | `misa` CSR |
| FPU | SSE2 (kernel avoids) | **none** — no F/D in gc — must not use |
| ABI | SysV AMD64 (+128B red zone) | RISC-V LP64 (16B alignment, **no red zone**) |
| Ordering | x86 TSO | RISC-V weak ordering — rely on atomic/`fence` ops |
| SMP | MP table | QEMU boots harts independently; same code; `mhartid` |
| Boot protocol | GRUB/Multiboot2 | `-kernel` ELF loaded at 0x80000000; `-bios none` |
| Traps stack | `.bss`-based (optional) | **required** — reserved trap stack before enabling interrupts |
| Panic/diagnostics | serial-only | keep serial-only (UART), no `alloc` |
| Execution style | syscall/`iret`-free | CSR instructions — `csrr/csrrw` (use `global_asm!`/`core::arch` carefully) |

Primary translations of x86 idioms: `hlt` → `wfi` (**careful: hart may sleep forever if interrupts disabled**), `cli/sti` → `mstatus.mie` gate, `rdmsr/wrmsr` → CSR access, `idt` → `mtvec`, `INVLPG` → `sfence.vma` (with MMU), `swapgs` → gone (no S-mode), `syscall` → gone (no S-mode).

## Known pitfalls specific to this port
1. **FP/soft-float** — `riscv64gc` has no F/D; kernel must never use `f32/f64` (won't link cleanly or will call missing symbols). Gate this in CI.
2. **Entry registers garbage** — any code path reading `sp`/`ra` before it exists is a crash; build `sp` from a linker symbol before any call/push.
3. **`wfi` + disabled interrupts = hang** — use `wfi` only after IEN + timer registered.
4. **Lost `clear mip.mt`** — forgetting write-1 to `mip.mt` after the tick leaves interrupt pending → infinite trap storm.
5. **Weak ordering** — UART polling is fine, but MMIO/lock-free state must use acquire/release orderings; "it works on x86" ≠ correct on RISC-V.
6. **Compressed code** — `C` extension is enabled; don't assume 4-byte alignment of every address if the linker doesn't. Keep `.text` 4 KiB aligned.
7. **QEMU machine/defaults** — verify QEMU version's virt behavior (CLINT vs AIA, default `-m`, default CPU) with `--version`/source before baking constants.
8. **`-bios` semantics** — pass `-bios none` (or rely on default) and confirm harts reset at expected vector; otherwise harts may never enter `0x80000000`.
9. **Reset code availability** — don't run `-bios`-loaded firmware; it conflicts with a bare-metal kernel.
10. **Panic recursion** — panic handler must not use UART features that can themselves panic; minimal polling loop.

## Rough effort shape
Inventory→Step 3 (smoke boot) is the critical path (days, one developer). Steps 4–7 are the bulk of first-cut bring-up. Steps 8–11 (MMU, atomics-deep audit, SMP, CI) are incremental and optional for "it boots" success — but keep the harness last so every re-check recompiles fresh. Step 1–2 are hygiene and prevent all later debugging.

**What I'd do next in this repo:** drop your x86 source in, run the inventory grep, and confirm the Step 3 banner check in CI before touching anything else.

### Answer J

I've checked the environment. Here's an important caveat up front: `/work` contains no kernel source (only `.home/` pi-agent files), and I don't have shell access — so this is a plan, not an executed port. Facts from this session:

- `qemu-system-riscv64` is **not installed** (only `qemu-system-i386` and `qemu-system-x86_64`) — this is the blocking prerequisite for any riscv verification step.
- Only `x86_64-unknown-linux-gnu` Rust toolchains are installed; the `riscv64gc-unknown-none-elf` target (`core` only, no std) would need `rustup target add` or `-Zbuild-std` via rust-src. Installed toolchain confirms this is tier‑2 and supported.

Below is the full plan.

---

# Porting plan: small Rust kernel, x86_64 → riscv64gc (QEMU `virt`)

## 0. Assumptions

- The x86_64 kernel is a `no_std` userland/bare-metal crate with: an assembly `_start`, a linker script, a memory map, an interrupt/trap layer, a UART/console, and a boot protocol (multiboot/GRUB or direct). Substitute actual paths when the source lands in `/work`.
- Target machine: QEMU `-machine virt` (default RAM 128 MiB at 0x80000000, PLIC, CLINT, UART16550, virtio-mmio available).

## 1. Per-architecture abstraction (the one thing everything else hangs on)

Before porting any feature, factor the kernel so everything hardware-shaped goes through an `arch` module. This is the key portability win and keeps the riscv port from re-tangling with x86 code.

**Abstractions (contract, Rust sketch):**

| Area | x86_64 | riscv64gc |
|---|---|---|
| Target / toolchain | `x86_64-unknown-none` (+ cpu features) | `riscv64gc-unknown-none-elf` (lp64 hard-float + compress) |
| Entry / reset | `_start` post-GRUB/Multiboot, `_start` stub, similar stack init | `_start` at 0x80000000, `mtvec` config, similar stack init from `.bss` |
| Memory layout / linker | `.text`/`.bss` low-RAM / higher-half | same shape, base 0x80000000 |
| Paging | CR3, 4‑level, CR4 enable, TSS/GDT | `satp` (Sv39) or paging off |
| Exceptions/traps | IDT, vector table, `iretq` | `mtvec`/`stvec`, `mcause`/`mepc`/`mtval` (+ `sie`/`sstatus` in S‑mode) |
| Interrupts | LAPIC / `sti`/`cli`, `iret` return | CLINT (mtimecmp → timer IRQ), PLIC for external, `sie` in M/S, `ewake`/no-op return path |
| Timers | TSC / LAPIC | CLINT `mtime`/`mtimecmp` |
| Serial | 8250 port I/O (`in`/`out`) | MMIO 16550 at 0x10000000 (plain volatile `load`/`store`) |
| Atomics | `lock cmpxchg` (x86 ops) | `lr/sc`, `amos`, `fence` (rustc emits riscv atomics given `+a`) |
| Cache/coherence | (none needed for ROM/RAM) | `fence.i` after self‑modifying code; non-cacheable MMIO handles the rest |
| System regs | `mov crN`/`rdmsr` | CSRs (`csrr`/`csrw`/`csrrw`/`csrrs`) |
| Run loop / AP | APs via INIT/SIPI (if SMP) | Harts via PLIC boot config, `wfi`/halt loops |
| Debug/print | port‑I/O serial | MMIO UART |
| Shutdown | `hlt`, port 0x501 | `sbi::shutdown` or `wfi` loop |

Suggested shape: `arch/x86_64/…` vs `arch/riscv64/…` behind `arch/mod.rs`, with a common `trait Arch` (`fn init_cpu`, `fn trap_entry`, `fn serial_write`, `fn paging_init`, `fn timer_*`, `const MEMORY_BASE`, etc.). Keep all `cfg(target_arch = "…")` inside `arch/`, never in the portable crate.

## 2. Work order

**Phase 0 — Environment & triage (no code)**
- Inspect the x86_64 crate (entry file, linker script, memory assumptions, serial, interrupts, paging, boot loader/QEMU invocation).
- Confirm available tooling: install `qemu-system-riscv64` and `rustup target add riscv64gc-unknown-none-elf` (or `-Zbuild-std`). **Blocker if not installable** — the riscv verification steps can't be run.
- Decide the boot protocol: **Path A (OpenSBI, S‑mode)** — `-bios` default + `-kernel kernel.elf`, OpenSBI boots in M‑mode and jumps to the kernel in S‑mode (recommended; console/timer still handled by the kernel). **Path B (bare M‑mode)** — `-bios none` + `-kernel`, kernel runs in M‑mode at 0x80000000 and configures PLIC/CLINT/UART itself. This is the one fork that must be decided before Phase 3.
- *Verify:* the binary builds for both targets with zero behavior change on x86_64; confirm QEMU can launch (`--version`).

**Phase 1 — Abstraction layer, x86_64 unchanged**
- Introduce `arch/mod.rs` + `arch/x86_64/` re-implementation of everything hardware-shaped; refactor kernel code to use it.
- *Verify:* x86_64 kernel still boots exactly as before (existing QEMU/test harness); no behavioral changes.

**Phase 2 — riscv64 build skeleton**
- Workspace gains riscv target: `.cargo/config.toml` with `target = "riscv64gc-unknown-none-elf"`, linker script at `0x80000000`, `.bss` stack init, `no_std`, `panic_handler`, allocator.
- *Verify:* `cargo build --target riscv64gc-unknown-none-elf` succeeds; output is a valid RISC-V64 ELF, entry = 0x80000000 (or link-script base); no x86 symbols/instructions remain in the crate.

**Phase 3 — riscv entry & boot (Path A or B)**
- Assembly `_start` at the link base; initial stack in `.bss` (128‑byte aligned, descending); set `mtvec` (or have SBI/OpenSBI deliver S‑mode start and set `stvec`); jump to `rust_start`.
- *Verify:* kernel executes; FIRST visible sign of life; no spurious traps before `rust_start`.

**Phase 4 — Console (liveness)**
- UART16550 driver over MMIO (write-only send); x86 keeps port I/O behind the same `serial` trait.
- *Verify:* "Hello" appears via `-serial stdio` (or `-nographic`); output unchanged on x86_64.

**Phase 5 — Paging (only if the kernel has a MMU step)**
- First keep `satp = 0` (no MMU, mirrors a naive x86_64 kernel) → verify base boot. Then Sv39 identity map, `satp` enabled; handle the page‑table walk.
- *Verify:* with `satp = 0` it boots; with Sv39 it boots and virtual-address reads/writes behave; a deliberate bad mapping traps as expected; every verified address maps identity or to the correct virtual.

**Phase 6 — Interrupts & timer**
- Wire CLINT (`mtime`, `mtimecmp` → timer IRQ) and PLIC (external lines); implement `mtvec`/`stvec` trap entry; enable.
- *Verify:* timer fires and advances `millis` monotonically across ≥100 ms; handler runs (not hangs); deliberate external trap arrives; x86_64 regression unchanged.

**Phase 7 — Memory allocator & core services**
- Keep the allocator portable; only paging/MMIO primitives are arch-specific (`arch::mmio`, `arch::paging`).
- *Verify:* alloc/free passes randomized pattern + no double-free / no leak checks, identical behavior both arches.

**Phase 8 — SMP (only if kernel is multi-core)**
- Per-hart init: APs start at the same base, wait on PLIC/`wfi`; explicit hart-state sync vs x86 INIT/SIPI.
- *Verify:* all harts reach the idle/main loop; no hart hangs or double-initializes.

**Phase 9 — Integration & regression**
- Boot under QEMU with `-d int,cpu_reset`, `-no-reboot`, `-semihosting` (or SBI shutdown) to exit cleanly on success. Run the x86_64 harness unchanged; diff outputs against the riscv path.
- *Verify:* clean exit/shutdown both arches; outputs match expectations; no x86-only or riscv-only code path missing.

## 3. Per-step verification matrix (quick reference)

| Step | Verify |
|---|---|
| 0 | `qemu-system-riscv64 --version`; `rustc --print target-list` shows `riscv64gc-unknown-none-elf` |
| 1 | x86_64 kernel boots + passes its harness |
| 2 | `cargo build --target riscv64gc-unknown-none-elf`; ELF type/arch checked; `objdump` shows call to `rust_start` |
| 3 | `qemu-system-riscv64 -machine virt -kernel kernel.elf -nographic` shows entry path without trap loop |
| 4 | Expected "Hello" on stdio / `-nographic` |
| 5 | Boot at `satp=0`; then Sv39 boot; deliberate page fault arrives |
| 6 | Timer fires repeatedly; `millis` increases; no spurious IRQ |
| 7 | Allocator randomized test + exhaustion |
| 8 | All harts idle and respond |
| 9 | Both arches boot to clean shutdown; outputs diffed |

## 4. Decision points / pitfalls

- **Firmware vs bare** (OpenSBI vs `-bios none`): decide before Phase 3; it changes the entry, the trap config (M vs S‑mode CSRs), and whether console output can come from SBI before UART init. If OpenSBI path is used, it owns PLIC setup for M-mode — verify that UART/CLINT interrupts reach the S‑mode kernel in practice.
- **Paging**: keep it out of the first boot (satp=0) and add Sv39 as its own step; do not try to enable MMU and console in the same phase.
- **Floating point**: `riscv64gc` includes hard‑float; the kernel must never touch FPU (or FP must be explicitly never enabled), like the x86_64 kernel avoids SSE/AVX.
- **Instruction cache coherence**: needs `fence.i` after self-modifying code; never needed in pure data/RAM boot, but add it to the audit.
- **Address map drift**: x86_64 often assumes physical addresses matching virtual; riscv virt exposes 0x80000000 immediately — keep the linker script the single source of truth.
- **QEMU absence**: no riscv verification is possible until `qemu-system-riscv64` is installed; treat that as the gate for Phases 2–9.

## 5. Out of scope / unverifiable in this session

- Actual compilation/run: no shell is available in this environment and no source exists, so every "verify" item above must be executed by the porting author.
- OpenSBI internals, exact PLIC source-ID assignments, and CLINT register offsets: confirm against the QEMU `virt` spec (`qemu/src/hw/riscv/virt.c`) during Phase 3 rather than trusting any table here.

If you want, give me the actual x86_64 crate path and I can produce a file-level `arch/` sketch and a Phase‑2/3 patch ready to apply.

### Answer K

Porting a kernel from `x86_64` to `riscv64gc` requires moving from a CISC-based architecture with complex legacy structures (like IDTs and APICs) to a RISC-based architecture that relies heavily on Control and Status Registers (CSRs) and a more streamlined interrupt model (PLIC/CLINT/ACLINT).

Below is the strategic plan.

---

### 1. Implementation Roadmap (In Order)

1.  **Toolchain & Environment Setup**: 
    *   Install `riscv64gc-unknown-none-elf` target.
    *   Create a new RISC-V specific linker script (`linker.ld`) defining the memory map for QEMU `virt` (RAM starts at `0x80000000`).
    *   Configure QEMU launch scripts for `qemu-system-riscv64 -machine virt -cpu rv64`.

2.  **The Bootstrapping Stub (Assembly)**:
    *   Write a minimal RISC-V assembly entry point (`entry.s`).
    *   Initialize the stack pointer (`sp`).
    *   Transition from Machine mode (M-mode) to Supervisor mode (S-mode) if the kernel is designed for S-mode.
    *   Jump to the Rust `_start` function.

3.  **Minimal Hardware I/O (UART)**:
    *   Implement a driver for the `ns16550a` UART (commonly used in QEMU `virt`).
    *   This is critical for "Hello World" debugging.

4.  **Trap/Exception Handling**:
    *   Implement the trap vector (`stvec`).
    *   Write the assembly "trampoline" to save registers to the stack and switch to a Rust-based exception handler.
    *   Implement basic handling for `ecall` (system calls) and faults.

5.  **Memory Management (MMU/Paging)**:
    *   Implement Sv39 (or Sv48) page table walking and management.
    *   Map physical memory and the UART peripheral.
    *   Enable the MMU via the `satp` register.

6.  **Timer & Interrupts**:
    *   Configure the RISC-V timer (`mtime`/`stimecmp`).
    *   Implement the Platform Level Interrupt Controller (PLIC) for external interrupts.

7.  **Context Switching & Scheduling**:
    *   Port the scheduler to use RISC-V register saving conventions.

---

### 2. Architectural Abstractions Required

To keep the kernel core portable, you must abstract the following components into architecture-specific modules (e.g., `arch/x86_64/` vs `arch/riscv64/`):

| Component | x86_64 Implementation | riscv64gc Implementation | Abstraction Interface |
| :--- | :--- | :--- | :--- |
| **Boot/Entry** | Multiboot/UEFI/GDT/IDT | Assembly stub / CSR setup | `arch::boot::entry()` |
| **CPU Registers** | `rax`, `rbx`, `rsp`, `rip`, etc. | `x0`-`x31`, `pc`, `sstatus`, etc. | `arch::context::Context` |
| **Privilege/Mode** | Ring 0, 1, 2, 3 | M-mode, S-mode, U-mode | `arch::privilege::Mode` |
| **Exceptions** | Interrupt Descriptor Table (IDT) | `stvec` (Trap Vector) | `arch::trap::handle_trap()` |
| **MMU/Paging** | CR3, PML4, Page Tables | `satp`, Sv39/48 Page Tables | `arch::mmu::PageTable` |
| **Interrupt Ctrl**| APIC (Local & I/O) | PLIC / CLINT (or ACLINT) | `arch::interrupt::Controller` |
| **Timers** | APIC Timer / PIT | `mtime` / `stimecmp` | `arch::timer::Timer` |
| **Syscalls** | `syscall` instruction | `ecall` instruction | `arch::syscall::dispatch()` |

---

### 3. Verification Steps

| Step | What to Verify | Failure Mode / Debugging |
| :--- | :--- | :--- |
| **1. Boot** | Does the kernel reach the first Rust line? | QEMU exits immediately or hangs. Check `-d cpu` logs. |
| **2. UART** | Can you print "Hello RISC-V" to the serial console? | No output. Check UART base address (`0x10000000` for `virt`). |
| **3. Traps** | Does executing `asm!("ecall")` trigger your handler? | Kernel panics or resets. Check `scause` register. |
| **4. MMU** | Can you access a memory address that is mapped? | Instruction/Load Page Fault. Check `satp` and page table walk. |
| **5. Timer** | Does a timer interrupt fire at a fixed interval? | No interrupts. Check `stimecmp` math and PLIC enablement. |
| **6. Context** | Can you switch between two tasks/threads? | Register corruption. Check assembly `save/restore` logic. |

### Answer L

I checked `/work` and there's no Rust kernel source present yet (only a `.pi/agent` config dir, no `.rs`, `Cargo.toml`, or linker scripts). So I'll give you a concrete, ordered plan that you can point me at once the code is in the workspace. Here it is.

---

## 1. What must be abstracted per architecture

Think in terms of a thin **arch module** (`src/arch/x86_64/` and `src/arch/riscv64gc/`) with a common `arch` trait/`#[cfg]` boundary. These are the concrete seams:

| Concern | x86_64 | riscv64gc |
|---|---|---|
| **Entry / boot protocol** | Multiboot2 header + `_start` from `boot.S`, entry info from Multiboot magic | QEMU `-kernel` ELF loads at `0x8020_0000`; `_start` runs on hart 0 with `a0`=hartid, `a1`=DTB pointer |
| **Assembly layer** | `boot.S`, IDT setup, `iret` context | `entry.S`, `stvec` trap vector, `sret` context, `sfence.vma` |
| **Interrupt controller** | IDT + PIC/APIC, `EOI` | PLIC + CLINT, delegation via `medeleg`/`mideleg`, `stvec` dispatch |
| **Trap metadata** | IDT gate frame, `RSP`/`RIP`/`CS`/`EFLAGS` | `scause`, `stval`, `sepc`, `sstatus`, `stvec` |
| **Timer** | PIT / HPET / APIC timer | CLINT `mtime`/`mtimecmp`, or Sstc `stimecmp` |
| **MMU layout** | PML4, 48-bit VA, 4K/2M/1G | Sv39 (39-bit VA) or Sv48; A/D bits; superpages |
| **Privilege model** | Ring 0–3, GDT/TSS, `iretq` | M/S/U modes, `satp`, `wfi`, `mret`/`sret` |
| **Console / I/O** | `in`/`out` port I/O, VGA, COM ports | MMIO NS16550A at `0x1000_0000`, no ports |
| **Context save/restore** | `push` GPRs into trap frame | Save 32 GPRs (+ F regs if used) in trap frame |
| **Linker script / sections** | x86 `linker.ld` | RISC-V `linker.ld` (`.text` at `0x8020_0000`) |

Unchanged: `rustc` atomics/memory model (RVWMO is safe against Rust's `SeqCst`), `core`/`alloc`, and the scheduler logic itself — keep those shared.

---

## 2. Work in order, with verification at each step

**Step 0 — Restructure for dual-target builds**
- Add `riscv64gc-unknown-none-elf` target (`rustup target add`).
- Split `src/arch/` with `#[cfg(target_arch = "riscv64")]` gates; `#[cfg_attr]` trait bounds.
- Per-arch linker script; `build.rs` to select arch features.
- *Verify:* `cargo build --target x86_64-unknown-none` still green; `cargo build --target riscv64gc-unknown-none-elf` compiles (even if it can't boot yet).

**Step 1 — Entry & boot**
- Write `riscv64gc/src/arch/entry.S`: `_start` sets `sp` to a known stack, zeroes `bss`, jumps to Rust `kernel_main`.
- Parse `a0`/`a1` if you need DTB/hartid.
- *Verify:* QEMU boots (`qemu-system-riscv64 -machine virt -bios none -kernel target/.../kernel.elf`) and reaches `_start`. Break in QEMU `-s -S` + `gdb`, `continue`, confirm PC at `_start`.

**Step 2 — Console (serial) output**
- Implement MMIO UART driver (`0x1000_0000`, NS16550A) behind the `Serial` trait; keep x86 COM port driver.
- *Verify:* `println!`/`putchar` prints on QEMU's `-serial stdio`. This is your single most important "it's alive" signal — do it first among real code.

**Step 3 — Minimal MMU (Sv39)**
- Set up `satp`: page table root, map kernel, enable paging, `sfence.vma`.
- *Verify:* Enable paging and read back `satp`; confirm execution continues (a page fault here usually traps to an unhandled vector — that's a useful next failure).

**Step 4 — Trap handling**
- Install `stvec` trap vector; enable external timer interrupt in `mie`/`mideleg`; write a `trap_handler` that reads `scause`/`stval` and dispatches.
- *Verify:* Trigger a deliberate `ecall` from Rust → lands in your handler; read `scause` = 8 (ECALL from S-mode). Trigger a timer interrupt → increments correctly.

**Step 5 — Timer / CLINT**
- Program `mtimecmp` (or `stimecmp` if Sstc available), handle the timer IRQ in the trap dispatch.
- *Verify:* Print a tick every N ms from the timer handler.

**Step 6 — Preemption & context switch**
- Save/restore the 32 GPRs in the trap frame; switch `sp` to per-task stacks.
- *Verify:* Two tasks interleave; timer preempts and control returns to the other task.

**Step 7 — Remove dead code / cleanup**
- Drop x86-only paths (IDT, APIC, GDT/TSS) from the riscv build via cfg gates.
- *Verify:* `cargo build --target riscv64gc-...` is warning-free; no `#[cfg]` leakage.

**Step 8 — End-to-end acceptance**
- Full boot → init → scheduler → timer ticks on QEMU virt.
- *Verify:* Run under `qemu-system-riscv64 -machine virt -nographic`; check `dmesg`-style output and exit cleanly. Add `-d int` / `-d guest_errors` to catch QEMU-side faults.

---

### Notes worth flagging
- **QEMU virt specifics:** RAM at `0x8000_0000`, CLINT at `0x0200_0000`, PLIC at `0x0c00_0000`. Make these constants, not hardcoded, so the same code can target other machines.
- **Machine mode caveat:** QEMU virt boots into M-mode by default; your S-mode kernel needs M-mode to delegate, *or* use `-machine virt` with the S-mode path and configure `mideleg`. Worth deciding early whether you run in M or S mode.
- **FPU:** riscv64gc includes F/D; only implement F context save if you actually use float — otherwise keep it out of the hot path.

If you drop the actual kernel source into `/work`, I can turn this into a precise diff-level plan (which files, which lines) rather than a generic one.
