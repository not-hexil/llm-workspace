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

### Answer B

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

### Answer C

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

### Answer D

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
