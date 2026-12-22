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

### Answer B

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

### Answer C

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

### Answer D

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

### Answer E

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

### Answer F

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
