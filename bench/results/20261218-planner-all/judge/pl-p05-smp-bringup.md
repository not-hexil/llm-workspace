# Task pl-p05-smp-bringup

## Prompt

A single-core x86_64 hobby kernel must start using all cores. Plan SMP bring-up and the kernel changes it
forces, in order, including what breaks first and how to detect it.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Discover CPUs via ACPI MADT; start APs with INIT-SIPI-SIPI and a real-mode trampoline below 1 MiB
2. Per-CPU data (GS base) and per-CPU stacks, GDT/TSS/IDT per core
3. Local APIC timer per core and IPIs; TLB shootdown protocol when page tables change
4. Audit global state and locks: spinlocks that disable interrupts, no lock held across sleep
5. Scheduler run-queues per CPU (or a locked global queue first) and load balancing later
6. Detection: lock-order checking/lockdep-style tooling, stress tests, QEMU -smp with multiple counts

## Answers

### Answer A

No kernel source exists here — `/work` is empty, so this is a planning exercise. I'll assume a typical hobby-kernel starting point (you wrote your own boot asm, long mode, GDT, IDT, a `kmain` that runs on BSP, a serial driver, a basic allocator) and plan the SMP bring-up on top of it. If your kernel differs (e.g. you use APIC vs IPI-only, pagetables shared or per-cpu), tell me and I'll adjust.

# SMP Bring-up Plan for a Single-Core x86_64 Hobby Kernel

## The core idea
The BIOS/UEFI/GRUB leaves **all CPUs in the same physical memory**, the BSP (bootstrap processor) running at 0x1000 (or wherever your entry is), and the APs (application processors) reset and starting at `0xFFFFFFF0` in real mode, waiting for an IPI to jump into protected/long mode. Bring-up = convince the APs to run your long-mode code, give each a per-CPU area, and hand them into the scheduler.

---

## 1. Discover the CPUs (breaks nothing yet — pure read)
**Change:** enumerate cores via the two legal paths, in priority order:
- **ACPI MADT** (Linux-style, most hobby kernels use this): read the FADT → MADT, walk the local APIC entries, the I/O APIC entries, and the `CPU_ID` structures. Count `!DISABLED` processors.
- **SMBIOS type 4** (UEFI/legacy fallback) if MADT is absent.
- **UEFI `EFI_MP_SERVICE_PROTOCOL`** if you boot in UEFI mode (cleanest — it does the work for you).

**Detect:** print "Found N CPUs" to serial. Assert MADT checksum (`sum == 0`) and the MADT/extended-table length sanity. If the count is 1, you can early-assert "SMP disabled" — but don't compile it out; keep the path alive.

**First thing that can break:** ACPI tables lying about CPU IDs, or a BSP listed as `DISABLED`. Validate `local_apic_id == APIC id` mapping carefully — a wrong mapping is the #1 SMP bug.

---

## 2. Per-CPU area + the first hard requirement: no more global mutable state
**This is the change that forces everything else.** Before you can run a second core, every bit of global mutable state must either be (a) per-CPU or (b) locked. The moment a second core runs, the following break:
- **Your single "current task/thread" pointer.** It's now one per CPU. → Add `percpu` storage; `current = percpu_read(current)`.
- **The heap / page allocator.** Two allocators racing. → Make the allocator lockable or partition per-cpu; add a spinlock.
- **The timer / IDT dispatch state** (TSS, stack switching, IRQ enable flags, per-cpu TPR).
- **The console/serial tx** — actually safe if it's a single FIFO, but logging macros using a single `current` will mislabel which CPU printed.

**Deliverable:** a `percpu` mechanism. For x86_64 use `GS` base (via `MSR_GS_BASE`, `0xC0000101`, `wrmsr`), or `FS`. Point it at a per-cpu region and set it in the AP long-mode entry. Define a macro like `percpu(ptr)` and a `percpu_init(cpu, addr)`.

**Detect:** after setting `GS`, read `MSR_GS_BASE` back and confirm it's sane.

---

## 3. Per-cpu GDT / IDT / TSS (the "each CPU needs its own" set)
**Change:** your single GDT and single IDT must become per-CPU:
- **GDT:** each CPU needs a GDT whose TSE (TSS entry) points at *that CPU's* TSS, and whose kernel data selector is used with the right `FS/GS`. Load with `lgdt` from a per-cpu buffer.
- **IDT:** the vectors can be shared, but the *handler* that switches to kernel stack must switch to **this CPU's** TSS/stack. The `iret`/`pop` sequence must be per-cpu.
- **TSS:** one `task_state_struct` per CPU (this is why you need the per-cpu `GS`). Register it with `wrtmsr` / `ia32_tss_base`.

**Detect:** AP IDT interrupt (e.g., a spurious timer IRQ) routing to the BSP instead of the AP, or a triple-fault. A broken TSS base = instant GP fault on first interrupt.

---

## 4. Local APIC bring-up
**Change:** program the **Local APIC** on each CPU:
- `APIC_LVR` — verify enable bit.
- **Spurious IRQ vector** (usually 0xF), **timer vector**, **IPI vector** (e.g. 0x61 for call IPIs, 0x62 for shutdown).
- **LVT** (local vector table): set timer LVT, error LVT, spurious LVT.
- **Timer (APIC_TTCR):** set a modest initial period (e.g. 10 ms) so the AP has time to enter its idle loop and the BSP can still fire I/O APIC timer for IPIs.

**Detect:** read back LAR/LSR (`APIC_ID`, `LPR`, `SPR`) to confirm the APIC is live. A zero/unset spurious-vector = broken LVT programming.

---

## 5. The startup sequence (the actual IPI wake)
Standard protocol (Linux-style, simplified):

1. BSP writes `ap_startup` (your long-mode entry, placed in low/mem-mapped code, not in the reset vector) to a well-known location.
2. BSP sets a per-CPU "pending start" flag in the per-cpu area.
3. BSP sends an **IPI** with the startup vector to the AP's logical/apic ID → AP jumps into long-mode `ap_startup`.
4. `ap_startup` on the AP: sets up per-cpu `GS`, loads per-cpu GDT, sets up per-cpu IDT + TSS, enables APIC, then signals BSP ("I'm up") via a per-CPU flag or a spinlock-protected shared "ready" bitmap, and spins in `cpu_idle()`.
5. BSP **waits** for each AP's ready flag (with a timeout) before proceeding.

**Detect:** a BSP that hangs waiting for AP ready → AP never set its flag. Fix ordering: AP must set flag *before* entering idle, BSP must time out (else a single dead AP hangs the boot forever). Add a serial print in the AP right after it sets `GS` and right before idle, so you can see exactly where it dies.

**Classic failure:** AP sends the ready IPI/flag while BSP hasn't yet initialized the shared flag memory or the APIC I/O region → deadlock. Order matters.

---

## 6. Timer + IPIs (the real SMP problem)
**This is where most hobby kernels break.** Your BSP timer now fires on every CPU simultaneously — but:
- Your **timer handler likely reads/writes global "current", runqueues, and the scheduler** — all must be per-cpu or locked.
- You need **I/O APIC** (or PIC) reprogramming so timer interrupts are delivered to APs too, or rely on local APIC timer + IPI-based reschedule.
- You need a **cross-CPU scheduler IPI** to trigger preemption/reschedule on other cores (for load balancing and `preempt()`).

**Change:** make the timer handler per-cpu (per-cpu jiffies, per-cpu runqueues), add scheduler spinlocks (but watch for lock ordering), and implement `ipi_send(cpu, vector)` using the local APIC `IRR`/`ICR`.

**Detect:** SMP deadlock from **lock-ordering inversion** (e.g., timer lock held while acquiring the allocator lock, while another CPU does the reverse). Add a lock validator (simple lockdep: record lock order, detect cycles) or at minimum serial-dump the two stacks when you suspect a deadlock.

---

## 7. Scheduler changes
**Change:** runqueues per CPU; `schedule()` operates on `current`'s CPU queue; add:
- `resched()` — set per-cpu "need reschedule" + send scheduler IPI to that CPU if not current.
- **Load balancing** — optional for v1; implement a coarse cross-cpu migration later.
- Ensure the BSP's idle task and AP idle tasks are distinct.

**Detect:** a CPU stuck in `cpu_idle` while work is queued → load-balance IPI not delivered or resched flag not cleared.

---

## 8. Locking audit across the rest of the kernel
After the above, systematically audit: **every** global mutable thing. Common breakages:
- **Framebuffer/graphics** driver shared between cores → lock it.
- **Filesystem / device drivers** with global caches → per-cpu or lock.
- **Interrupt enable/disable** — on SMP you can't just `cli` to guard; you need spinlocks (which do `cli` *locally* plus memory barriers).
- **The `cli`-based critical sections** you already have — they're correct for local-cpu atomicity but *not* for cross-cpu. Replace with spinlocks.

**Detect:** rare, timing-dependent crashes — i.e., nondeterministic. Reproduce by running more work / higher APIC timer frequency. Add `BUG_ON`/`panic` on lock-already-held and on detecting a corrupted global.

---

## 9. Debugging + verification infrastructure (build this early)
- **Serial print per CPU:** prefix every log with `[cpu%d]`.
- **Panics** that dump per-cpu `RSP/RBP`, RIP, and the APIC IDs.
- **QEMU `-smp N`** to test (e.g. `-smp 4`). Use `-s -S` + gdb to attach and see which CPU is wedged.
- **`apic_id` dump** at boot to catch MADT mapping bugs immediately.
- A self-test that forces context switches on all CPUs in lockstep.

---

## Ordered checklist (what breaks first)
1. **CPU discovery** — breaks if MADT checksum/IDs invalid → detect via checksum + `apic_id` dump.
2. **Per-cpu `GS`/`FS` + per-cpu area** — breaks first real code (`current` wrong) → detect by mislabeled logs / crashes.
3. **Per-cpu GDT/IDT/TSS** — breaks on first AP interrupt (GP/triple-fault) → detect by AP crashing on IRQ.
4. **APIC programming + wake IPI** — breaks as a boot hang → detect by AP serial prints / BSP ready-timeout.
5. **Timer handler global state** — breaks under load as lock-ordering deadlock → detect by lock validator / stack dump.
6. **Scheduler IPIs + reschedule** — breaks as a wedged idle CPU → detect by per-cpu runqueue inspection.
7. **Whole-kernel locking audit** — breaks as rare nondeterministic panics → detect by high-frequency timing + panic dumps.

**Recommended order of implementation:** (1) discovery → (2) per-cpu framework + `GS` → (3) per-cpu GDT/IDT/TSS → (4) APIC + wake → (5) per-cpu timer + scheduler IPI → (6) locking audit → (7) load balance later.

Want me to turn any single section into concrete code (e.g., the AP wake + per-cpu `GS` setup, or the APIC IPI send)? If you drop your actual source in `/work` I can adapt this to your real layout.

### Answer B

I have no write tool in this environment, so I'll deliver the plan directly in the response. Since no hobby-kernel source exists anywhere in this environment (`/work`, `/`, `/opt` are all empty or `.pi`-only), this plan is written against a *typical* single-core x86_64 hobby kernel: 64-bit long mode entered via GRUB/BIOS, GDT/IDT, 8259 PIC or PIT for the timer, a bitmap physical allocator, one stack, and code that implicitly assumes CPU 0 runs it. Where a step must be checked against real source, I flag it.

---

# SMP Bring-up Plan — single-core x86_64 hobby kernel → all cores

## 0. First, inventory (do this before touching anything)

Enumerate every place the kernel assumes exactly one CPU. These are the assumptions that break:

- **One stack** — BSP kernel stack only.
- **One GS/per-CPU context** — implicit "I am CPU 0", no per-CPU data.
- **One interrupt path** — 8259 PIC EOI (PIC EOI register) and the PIT/8259 timer, not the local APIC.
- **One timer** — deadline/interval set for the BSP only.
- **Global mutable state** — allocator free lists, console, "current task", bool flags, no locking.
- **Shared IDT/GDT loaded only on BSP** — APs would start with whatever they had post-SIPI.
- **Boot code** — `kernel_main()` runs on BSP and must never be re-entered on APs.
- **Memory reservations** — nothing pins the low physical pages (trampoline, stacks, ACPI tables).

Take the inventory, add serial-log CPU-ID prefixes, and only then start changing. Do not enable SMP before the pinning/locking exists — every failure below is cheaper to find in phase 1–2 than after the first SIPI.

## 1. Phase order (each step is gated on the previous one passing its check)

### Phase 1 — Topology discovery (no hardware change)

- Goal: know *how many* logical CPUs exist and *their LAPIC IDs*.
- Prefer **ACPI MADT** over CPUID alone: parse the RSDP (found by scanning for the `"RSD PTR "` signature or passed by the boot loader), walk FACS → MADT, iterate Local-APIC entries (type 0), collecting 8-bit LAPIC IDs.
- Fallback if the kernel can't parse ACPI: `CPUID.0x1` (initial APIC ID in UPPER EBX bytes, plus family/model) and `CPUID.0xB` (core/thread/package counts if available), plus the assumption that LAPIC IDs are sequential (true in QEMU and most hobby targets). **Log the topology and record that it is an assumption** — this is the first thing that can silently be wrong on real hardware.
- Detection: BSP prints "CPUs found: N (APIC IDs: 0, 1, ...)". No hardware change, nothing can break.

### Phase 2 — Reservations & per-CPU skeleton (before any AP is ever sent)

- Reserve pages so the allocator can never hand them out:
  - **0x8000** — the SIPI trampoline page. *This is the classic first failure*: if the allocator hands 0x8000 to a heap allocation, the AP executes garbage → triple fault → reset/hang. Pin it explicitly (a "reserved range" list the allocator refuses).
  - Per-CPU stacks (e.g. 64 KiB each, N CPUs) and the trampoline-page and RSDP/MADT pages.
- Add a **spinlock** (`lock cmpxchg` / `xchg` + compiler barrier, acquire/release semantics).
- Add a **per-CPU data struct** (logical index → APIC ID, stack pointer, tick counter, ready flag, LAPIC base) plus GS base setup (`wrgsbase`/GS_BASE MSR, or a fixed per-CPU-array indexed by logical index if GS machinery doesn't exist yet).
- Add an AP entry point and the trampoline. **Important:** the trampoline and the current page-table walker must not depend on state the AP can't see — the trampoline runs at physical 0x8000 with paging still as-shipped (verify the exact post-SIPI state against the SDM before writing; commonly described as 32-bit with paging off).
- Detection: BSP prints topology; an allocator self-test prints that `0x8000` and the per-CPU stacks are out of bounds for allocation.

### Phase 3 — Local APIC on the BSP (before any SIPI)

- Enable the LAPIC on the BSP: set MSR `IA32_APIC_BASE` (0x1B) enable bit; ensure the kernel maps `0xFEE00000` at a fixed kernel virtual address so BSP **and APs** can read/write LAPIC registers.
- **Mask the 8259 PIC** (IMR 0x21 / IMR2 0xA1 → all masked) so the legacy timer/IRQ path can't conflict with APIC delivery.
- Switch the timer from PIT/8259 → **per-CPU LAPIC timer** (initial-count or TSC-deadline mode), and the interrupt handler from PIC-EOI → **LAPIC EOI** (write the EOI register, offset 0x0B0).
- Detection: **per-CPU tick counter must keep advancing on the BSP.** If the kernel has no timer, this phase is trivially satisfied.

> **What breaks first:** the BSP loses its tick (or the handler storms and hangs the CPU) the moment LAPIC enable + PIC mask + EOI switch happen. This happens *before any SIPI* — it is the first forced break and it is fully detectable by the ready/level tick counter plus spurious-vector logging. Fix: verify the tick before proceeding; do **not** send SIPI until the BSP's own timer demonstrably fires on the LAPIC.

### Phase 4 — SIPI & rendezvous (the SMP transition itself)

- Write the trampoline into reserved page `0x8000`. Sequence per target:
  - **INIT** (demote), wait ~10–20 ms;
  - **SIPI** — ICR write with destination = target's **APIC ID** from MADT (never sequential index), vector per the usual convention, then wait ~10 ms;
  - **SIPI again** — a second SIPI with delay (documented workaround for APs that miss the first SIPI; Linux sends this too);
  - **poll the AP's ready flag** with a timeout and a serial log.
- The AP, inside the trampoline, in order: fix segments/GDT, set a temporary stack, enter long mode via the same shared page tables, identify itself (read its LAPIC "current APIC ID" register after paging is up), load its GS base/per-CPU struct, print "AP N alive", set its ready flag, set up its own LAPIC timer, and drop into the idle loop.
- BSP never re-enters `kernel_main()` from APs.
- Detection:
  - Ready flag never set within timeout → **first SMP-specific failure.** Serial log should read "AP N not ready, retrying"; don't hang forever — degrade gracefully (continue with fewer CPUs) or abort with a clear print.
  - Trampoline overwritten / corrupt → triple fault → reboot loop or silently dead AP. Mitigation is the Phase-2 reservation; detection is the timeout + lack of AP output.
  - Wrong vector/destination → target never wakes; the readiness poll times out even though the BSP did everything right.

### Phase 5 — Per-CPU timers on the APs

- Each AP programs its own LAPIC timer and runs its own tick; tick counters are per-CPU now (`Ticks[cpu]`, not a global `tick`).
- Detection: poll all per-CPU tick counters after bring-up; every one must advance. A stuck counter = AP timer not initialized (AP jumped to the AP entry but never got to timer setup).

### Phase 6 — Make remaining global state SMP-safe

Everything else still touching shared mutable state:
- Bitmap allocator → protect with the spinlock (or per-CPU arenas; a hobby kernel's first step is the spinlock).
- Console/UART → take the spinlock for output (or accept interleaved output in the bring-up phase; don't ship it that way).
- IDT/GDT: keep shared/read-only after the first SIPI — do **not** install dynamic interrupt handlers after APs are live (or gate installation behind the spinlock).
- The interrupt gate and exception handlers must be per-CPU-safe: no globals, no implicit "CPU 0", no PIC EOI.
- Page tables: remain static after bring-up. If the kernel later changes them, you need a TLB shootdown IPI — impose this as an explicit rule rather than discovering it.
- Detection: an allocation-ownership tag (owner CPU + id) that trips if the same frame is handed out twice; a debug build printing `alloc(cpu=)` on each borrow.

### Phase 7 — Work distribution (only after Phases 1–6 pass)

- Decide the AP role: the pragmatic first step is "all CPUs up, all idle, BSP does the work" — legitimate for a hobby kernel.
- If you want real scheduling later: per-CPU run queues, per-CPU "current task", and a work-stealing or round-robin policy. This phase must not begin before the primitives in Phase 2 exist.

## 2. What breaks first — the short answer

| # | Expected break | Detected by |
|---|---|---|
| 1 | **BSP loses the timer right after LAPIC enable + PIC mask + EOI switch** (the very first SMP-forced change) | Per-CPU tick counter frozen / handler storm; serial log shows nothing after "enabling LAPIC" |
| 2 | **First SIPI: AP never starts** | Ready flag never set → BSP timeout log "AP N not ready" |
| 3 | **AP enters the kernel but has no GS/stack** (trampoline page clobbered or wrong target) | No "AP N alive" output; AP fault → triple-fault/reset loop |
| 4 | **AP up but never ticks** | Its tick counter stuck (timer never initialized) |
| 5 | **Allocator races / duplicate frame handed out** | Ownership tag or duplicate-allocation assert fires |

## 3. Bring-up verification checklist (before declaring SMP "done")

- Topology logged (N CPUs, LAPIC IDs from MADT or stated assumption).
- `0x8000` and all per-CPU stacks provably reserved.
- BSP tick advancing on LAPIC timer; PIC masked; EOI via LAPIC.
- Every AP: ready flag set (poll with timeout), GS base/per-CPU struct correct, timer ticking.
- Tick counters: all equal/advancing (allow small skew).
- Console output shows no interleaved corruption from concurrent UART writes.
- Allocator: no duplicate frame (ownership tags / counters).
- A kernel crash still triple-faults to a clean reboot, not an infinite handler loop.

## 4. Honest limitations of this plan

- **No kernel source exists in this environment** — every step above is against a canonical single-core hobby kernel, not your actual tree. Before implementation, run the inventory (Section 0) against the real code and adjust.
- Exact post-SIPI processor state (mode, what the SDM says the AP starts in) must be checked against the SDM; treat phase 1–2 findings as expected-but-unverified.
- The SIPI vector used is a convention, not a requirement — don't hardcode it without checking the SDM/Linux convention.
- This plan assumes a plain xAPIC / xAPIC-like setup. If the hobby kernel ever targets x2APIC, the LAPIC programming changes (MSR base, ICR encoding). Worth deciding now.

If you point me at the actual hobby-kernel source (or allow me to create one in `/work`), I can turn each phase into a code-level change list — starting with the inventory scan, then Phase 2 reservations, then Phase 3 LAPIC/timer wiring.

### Answer C

The working directory is empty, so I'll treat this as a design/planning task: a concrete, ordered SMP bring-up plan for a hobby x86_64 kernel, with the failure modes it forces you to confront and how to detect each.

---

## Phase 0 — Inventory what assumes one core

Before writing any SMP code, grep your kernel for single-core assumptions. This list *is* your work plan:

- **Global mutable state**: bump/kmalloc allocator, page allocator, `current_task`, runqueue, printk buffer, `cpu_online_count`, timer lists.
- **One GDT/TSS/IDT**: TSS `RSP0` is a single stack; `current_task` is a single global.
- **Interrupts**: only the BSP's local APIC is programmed; no IPI path exists.
- **Boot state**: no per-CPU structures, no AP trampoline, no APIC discovery.

Nothing breaks *yet*, but this tells you the order of surgery.

---

## Phase 1 — Discovery: find the other cores

**Changes:** Parse the ACPI MADT (or legacy MP float-point/MPS table) at boot to enumerate Local APIC IDs and which are enabled. Store in a `cpu_info[MAX_CPUS]` array.

**What breaks first:** *Nothing functional*, but a malformed/missing table will silently give you "0 APs" and you'll think your bring-up code is broken when it was never invoked.

**Detection:** Print every MADT entry found (type, APIC ID, enabled flag, lapic address) to the serial console. If the count is wrong, stop here — don't debug bring-up yet.

---

## Phase 2 — Per-CPU foundation

**Changes (this is the big refactor):**
1. `struct cpu_info` per core: stack, TSS, GDT, `current_task`, runqueue, APIC state, online flag.
2. TSS `RSP0` becomes per-CPU — the AP must not reuse the BSP's kernel stack.
3. `current_task` becomes per-CPU (a `__thread`-style accessor or `gs`-based per-CPU area).
4. Make the allocator and any boot-time shared structure reentrant *or* freeze it during bring-up (see Phase 4).

**What breaks first:** If you skip this and bring up an AP anyway, the second core corrupts the BSP's stack or `current_task` → immediate triple fault or silent corruption on the *BSP*, which is maximally confusing because the new code "worked."

**Detection:** Build must fail on the first shared global you miss — add `static_assert`/compile-time guards, or an audit script. Runtime: fill each CPU's stack with a canary pattern and verify after each phase.

---

## Phase 3 — The AP trampoline

**Changes:** Write a small real-mode trampoline in low memory (<1MB) that the AP enters after SIPI. It must:
1. Enable A20, switch to protected mode.
2. Load a GDT, set up its own stack.
3. Enter long mode (set `EFER.LME`, paging) — the AP starts in real mode even if the BSP is in long mode.
4. Jump to the 64-bit kernel AP entry, which registers itself in `cpu_info[]` and sets an **atomic online flag with release semantics**.

**What breaks first:** The AP enters at `CS:IP = SIPI_vector * 0x1000` in **real mode**. If your trampoline assumes long mode or a populated page table, it dies instantly with no output. Also: the second SIPI after a delay is required by many chipsets/QEMU — send `INIT → SIPI → delay → SIPI`.

**Detection:** The trampoline writes a byte to a known serial port / magic memory location *before* doing anything clever. If you see nothing, the AP never executed your code — suspect the SIPI vector, not the kernel. Use QEMU `-d int,cpu_reset` to trace AP resets.

---

## Phase 4 — Bring-up handshake (BSP side)

**Changes:**
1. BSP sends INIT to the target AP, then SIPI (twice, with ~200µs gap).
2. BSP **polls the AP's online flag with an acquire load**, with a timeout.
3. During bring-up, **freeze shared state**: no allocations from the AP yet; the AP does only its own per-CPU init. This avoids the allocator race until you've hardened it.
4. After the AP is up, bring up the next one (serial, or parallel with a barrier).

**What breaks first:** Two classic failures:
- **Memory ordering**: the AP sets `online=1` before its per-CPU structures are visible to the BSP (store reordering). BSP proceeds, AP crashes on first interrupt. *Symptom: intermittent, load-dependent hang.*
- **Timeout with no diagnostic**: APIC ID mismatch → IPI goes to the wrong core → nobody acknowledges → BSP hangs forever looking fine.

**Detection:** 
- Use atomic load/store with explicit fences (`mfence`/C11 atomics), never plain stores for the handshake.
- BSP timeout prints: target APIC ID, last APIC state register value, and whether the trampoline's magic byte was seen. This distinguishes "AP never ran" from "AP ran but died."
- A **triple-fault handler that records the APIC ID** of the faulting core — otherwise a dying AP looks identical to a BSP hang.

---

## Phase 5 — Interrupts and timers per core

**Changes:**
1. Initialize the Local APIC on each AP: APIC ID, spurious-interrupt vector, TPR.
2. IPI path: BSP→AP for shutdown/stop, AP→AP for TLB shootdown later.
3. Start the Local APIC timer per core so each has a tick.
4. I/O APIC routing if you need external interrupts on multiple cores.

**What breaks first:** The AP enables interrupts before its IDT/GDT/TSS are fully consistent → triple fault on the AP. Or the APIC isn't enabled → the AP is "online" but deaf to IPIs, and your first IPI-based operation (e.g., TLB shootdown) hangs the BSP.

**Detection:** 
- Enable interrupts on the AP only as the *last* step of its init, after a console "AP n: interrupts armed" message.
- Echo-test: BSP sends a self-IPI to each AP and waits for an ack counter. A missing ack pinpoints a broken IPI path vs. a dead core.
- QEMU: `-d int` shows whether the AP ever takes an interrupt.

---

## Phase 6 — Concurrency hardening (what actually breaks *after* boot "works")

**Changes:** Now that multiple cores run real code, harden:
- Allocator (spinlock or per-CPU caches), printk (lock or per-CPU buffers), page table updates + TLB shootdown via IPI.
- Scheduler: per-CPU runqueues, migration, load balancing.
- Any `if (x == 0) x = alloc();` pattern → needs a lock or atomics.

**What breaks first:** This is where you'll see **heisenbugs**: corruption under load that vanishes when you add `printf` (timing changes). The first symptom is usually a panic in the allocator or a corrupted list, *long after* SMP "boots fine."

**Detection:**
- **Lockdep-style assertions** (even a hobby version: "hold this lock, verify no recursion").
- A **boot-time self-test**: both cores write checkerboard patterns to disjoint memory, verify, then run an IPI echo loop — *before* enabling the scheduler. Catches ordering and coherence bugs deterministically-ish.
- Run the kernel under QEMU with `-accel tcg,thread=single` vs `thread=multi` and compare; multi-threaded TCG exposes races single-threaded TCG hides.
- Stress test: spawn N threads pinned to each core hammering the allocator for a minute; any corruption shows up as a checksum failure.

---

## Order summary (the one-line version)

1. **Audit** single-core assumptions → 2. **MADT discovery** → 3. **Per-CPU structs (TSS/GDT/stack/current)** → 4. **AP trampoline (real→long mode)** → 5. **INIT/SIPI + atomic handshake with timeout** → 6. **Per-core APIC/timers/IPI** → 7. **Harden shared state, self-test, stress**.

**The three things that break first, in order:**
1. The **allocator/shared globals** the moment a second core runs (Phase 2/6) — fix by freezing during boot, then locking.
2. The **handshake/memory-ordering** between BSP and AP (Phase 4) — fix with atomics + fences and a timeout with rich diagnostics.
3. The **AP's interrupt entry** before its per-CPU state is consistent (Phase 5) — fix by ordering APIC/interrupt enable last and logging every step to serial with a CPU prefix.

**Universal detection rule:** every phase must produce a serial-console message prefixed with the CPU ID, and every wait must have a timeout that prints *why* it's stuck. A hobby SMP kernel is debuggable almost entirely through "which core printed what, and in what order."

### Answer D

The working directory is empty, so this is a design/planning task. Here's the SMP bring-up plan for a single-core x86_64 hobby kernel.

# SMP Bring-Up Plan: Single-Core → All Cores

## Mental model
On x86_64 there is one **BSP** (Bootstrap Processor — the core that starts at reset) and all other cores are **APs** (Application Processors). APs are asleep and must be *woken* by the BSP via the local APIC: an **INIT** IPI followed by two **STARTUP (SIPI)** IPIs. The SIPI carries a vector; the AP begins executing real-mode code at physical address `vector << 12` (typically `0x8000`, vector `0x08`). Everything below flows from that.

---

## Phase 0 — Audit single-core assumptions (do this first, it changes nothing yet)
Before touching AP code, inventory every piece of global mutable state that silently assumes one CPU:
- `current` task pointer / "the" kernel stack
- The TSS + its IST entries
- The GDT (per-CPU stacks/TSS fields)
- The runqueue / scheduler state
- The memory allocator's free lists
- Timer/tick state, lapic state
- Any `static` non-atomic globals

This list *is* the work queue for later phases. Detection now: grep for globals, and note that none of them are safe yet.

## Phase 1 — Discover the cores (MADT)
Parse ACPI: RSDP → RSDT/XSDT → **MADT** (Multiple APIC Description Table). Extract each entry's **LAPIC ID** and (optionally) LAPIC address. This tells you how many cores exist and their IDs.
- Breaks first: nothing yet, but if MADT parsing is wrong you'll wake the wrong count.
- Detect: print the parsed CPU count and each LAPIC ID to the serial/COM port; compare against QEMU `-smp N`.

## Phase 2 — Per-CPU data infrastructure
Introduce a per-CPU structure: `{ current, kernel_stack, tss, gdt, lapic_id, apic_base, runqueue, tick, ... }`. Provide `this_cpu()` via the **GS base** (`wrmsrl(MSR_GS_BASE, ...)`) or a per-CPU offset. Migrate the Phase-0 globals into it.
- Breaks first: the BSP itself, if you migrate `current`/stacks incorrectly — the kernel may not even boot single-core.
- Detect: boot single-core and confirm `this_cpu()` returns the right struct; add a per-CPU "canary" field and verify it's not clobbered.

## Phase 3 — Local APIC on the BSP
Enable the LAPIC (set `IA32_APIC_BASE` MSR), program the **spurious-interrupt vector**, set TPR, choose xAPIC (memory-mapped `0xFEE00000`) vs x2APIC. Add an IDT entry for the spurious vector.
- Breaks first: spurious interrupts firing before the IDT entry exists → triple fault on the BSP.
- Detect: enable the spurious vector and confirm no stray interrupts; check the LAPIC ID readback matches MADT.

## Phase 4 — Trampoline + AP wakeup (the hard part)
1. Copy a **real-mode trampoline** to a page below 1MB (e.g. `0x8000`) and **mark it reserved** in the memory map so the allocator never touches it.
2. Trampoline sequence: real mode → protected mode → enable PAE (`CR4`) → set up paging that maps itself and the high-half kernel → enable long mode (`EFER`) → far jump to a 64-bit kernel entry point.
3. BSP sends **INIT** IPI to each AP, then **two SIPIs** with vector `0x08`.
4. AP runs the trampoline, reaches the 64-bit entry, and signals "I'm up."

This is where most kernels die first.
- Breaks first: **the trampoline itself.** A fault here (bad paging, wrong GDT, real-mode memory not reserved, AP executing garbage) causes the AP to **triple-fault**, which on QEMU resets/reboots the whole machine or hangs it.
- Detect: QEMU `-d int` / `-d cpu` tracing; watch for a reset right after the first SIPI. Use `-no-shutdown` so a triple fault doesn't silently reboot. Serial output from the trampoline's earliest possible point.

## Phase 5 — Synchronization & handshake
APs must not run kernel code until the kernel is fully initialized. Use an **atomic counter + spinlock** barrier: BSP waits (or APs wait) until all expected APs have checked in. Never assume execution order between BSP and APs.
- Breaks first: race between BSP finishing init and an AP entering kernel code → AP uses half-initialized state.
- Detect: a startup **watchdog** — if an AP doesn't check in within a timeout, panic with the LAPIC ID of the straggler.

## Phase 6 — Per-CPU interrupts
Each AP needs its own **interrupt stack** (via TSS/IST or per-CPU stacks) and must enable interrupts (`STI`) only after its per-CPU state is ready. Add a **per-CPU timer** (APIC timer, or PIT for a first pass) so each core gets a tick.
- Breaks first: shared IDT + shared interrupt stack → AP and BSP clobber each other's stacks → corruption that may not fault immediately.
- Detect: per-CPU canary values around interrupt handlers; QEMU `-d int` to confirm each CPU takes its own ticks.

## Phase 7 — SMP-aware scheduler
Make `current` and the runqueue per-CPU. Start with a **global scheduler lock** for correctness, then add per-CPU runqueues + load balancing. Context switch must save/restore the correct per-CPU state.
- Breaks first: two cores scheduling the same global runqueue → corruption, infinite loops, or `current` pointing at the wrong task.
- Detect: run a stress test with N CPUs preempting each other; add lockdep-style assertions (e.g. "current->cpu == this_cpu()").

## Phase 8 — Memory management & TLB
Share kernel page tables; keep per-CPU `CR3` for user address spaces. Implement **TLB shootdown** (`INVPCID`/`INVLPG` IPIs) when page tables change. Make the allocator SMP-safe (per-CPU caches or a lock).
- Breaks first: stale TLB entries on one core after another modifies page tables → subtle, hard-to-reproduce faults.
- Detect: enable paging-modifying stress tests; compare behavior with TLB shootdown on vs off.

## Phase 9 — Locking & atomicity
Add spinlocks, atomic ops, and memory barriers. Audit every shared datum from Phase 0 and protect it.
- Breaks first: data races that only manifest under load — the hardest class of bug to find.
- Detect: run with a race detector / canaries; vary `-smp` and workload to shake out rare interleavings.

## Phase 10 — Validation
Stress-test at `-smp 1, 2, 4, 8`. Verify each core runs, preempts, and that no core corrupts another.

---

## What breaks first, in order
1. **Trampoline fault → AP triple fault → QEMU reset/hang** (Phase 4) — the most common first failure.
2. **Global state corruption** when an AP enters kernel code and overwrites `current`/stacks (Phases 2/6).
3. **Interrupt-stack / IDT sharing** → stack corruption (Phase 6).
4. **Scheduler races** on the shared runqueue (Phase 7).
5. **Allocator races** → heap corruption (Phase 8).
6. **Stale TLB / missing shootdown** → rare faults (Phase 8).
7. **Data races** under load (Phase 9).

## How to detect, concretely
- **Serial/COM prints** with per-CPU IDs at every milestone (trampoline entry, long-mode entry, checkin, first tick).
- **QEMU tracing:** `-d int`, `-d cpu`, `-d in_asm`; use `-no-shutdown` so triple faults are visible instead of silently rebooting.
- **GDB multi-core:** launch QEMU with `-s -S`, attach, `info threads`, inspect each core's RIP/stack.
- **Per-CPU canaries:** fill per-CPU structs with known patterns and verify they survive across cores.
- **Watchdog:** panic with the offending LAPIC ID if an AP fails to check in.
- **MADT readback:** confirm parsed CPU count and LAPIC IDs match `-smp N`.
- **Sweep `-smp`:** test 1, 2, 4, 8 — many races only appear at higher core counts or under specific interleavings.

The single most important ordering rule: **get the trampoline and the handshake correct before adding interrupts, scheduling, or locking** — otherwise you'll be debugging stack corruption on top of a core that never actually reached long mode.

### Answer E

# SMP Bring-Up Plan for a Hobby x86_64 Kernel

No existing kernel code is in `/work`, so this is a design plan you can apply to your tree. Everything below assumes a single-core kernel that already boots to long mode with a working IDT, a kernel virtual memory map, and basic interrupt handling.

---

## Phase 0 — Prerequisites the single-core kernel must change first

These are the changes forced by SMP even before any second core exists:

1. **Fixed, shared virtual addresses** — the IDT, kernel page tables, and console must be reachable at identical virtual addresses on every core. Audit anything that caches "the" current stack, "the" GDT, or global mutable state.
2. **Local APIC enabled on the BSP in xAPIC mode** before you attempt bring-up (the MP spec requires the BSP's APIC to be up for INIT-SIPI-SIPI to work). Enable the spurious-interrupt vector (bits 8–11 of LVT register) so spurious vectors don't wedge the core.
3. **Serial/POST logging at every stage** — you will be debugging blind without it.

## Phase 1 — Topology discovery

- Parse **ACPI MADT**: count processors, extract LAPIC IDs, and skip the bootstrap processor entry. Fallback to the legacy **MPC table** only if MADT is missing (broken BIOSes exist).
- Store a `cpu_info[MAXCPU]` array and a CPU bitmap. Detect x2APIC via CPUID but keep the BSP in xAPIC mode for compatibility.

## Phase 2 — Per-CPU data model (the biggest forced change)

- Introduce a per-CPU area: own stack, own TSS (with IST entries for NMI/DF), own GDT, idle thread state, and a `current` pointer.
- Index it by LAPIC ID. Access it either via a simple `per_cpu(id)` array or GS-segment-relative addressing.
- Make every global "current state" variable per-CPU or explicitly shared with a lock. This is where you'll find most of the latent single-core assumptions.

## Phase 3 — The real-mode trampoline

- Write minimal position-independent code that runs **before paging is on**: it lives in the 4KB page at the SIPI vector (e.g. physical `0x1000`), or at the address from MADT's wakeup vector.
- Its job: set up a GDT, switch to protected mode (and PAE/long mode if your kernel needs it), load the target page table, then jump to a kernel entry stub that receives the APIC ID.
- Put a serial POST code at each instruction group. This code is where you will spend the most debugging time.

## Phase 4 — Bring-up sequence

For each non-BSP LAPIC ID:

1. Broadcast **INIT** (all-including-self or per-CPU), wait ~10 ms.
2. Send **SIPI** with vector = trampoline_phys >> 8, wait ~200 µs, send SIPI again.
3. AP signals arrival by setting a shared, volatile "started" flag; BSP polls with a timeout (e.g. 1 s) and retries once, then marks the CPU dead.

## Phase 5 — AP common init

- Read LAPIC ID register → pick per-CPU area.
- **Immediately switch to the per-CPU stack** (first thing after the jump — see failure #1 below).
- Load the shared kernel page tables (kernel mapping is identical on all cores), reload GDT/TR, load per-CPU TSS.
- Enable the local APIC with the spurious vector; acknowledge any pending interrupts.
- Mark the CPU online so the scheduler may run tasks on it.

## Phase 6 — Interrupts and timers

- Shared IDT works as-is (same address). Per-core: route the IOAPIC (or legacy PIC if you haven't moved to APIC), start the **local APIC timer** per core (preferred over broadcast PIT), EOI correctly on every interrupt.
- Convert the console/driver locks to **interrupt-safe spinlocks** (disable IRQs while held) — otherwise the first tick on an AP deadlocks on a lock held by a preempted context.

## Phase 7 — SMP primitives and scheduling

- Atomic ops (`lock`-prefixed) for refcounts; spinlocks with IRQ save; memory barriers around lock/unlock.
- Per-CPU runqueue (or one global with a lock), IPI-based wakeups, HLT-based idle loop.
- Load balancing/migration is a *later* milestone — get stable first-core+second-core execution before touching it.

---

## What breaks first, in order, and how to detect it

| # | What breaks | Symptom | Detection |
|---|------------|---------|-----------|
| 1 | **AP runs on the BSP's stack** (no per-CPU switch yet) | BSP silently corrupts/hangs the instant core 2 enters the kernel | Canaries around the BSP stack; verify AP's first action is a stack switch; POST code right at the kernel entry stub |
| 2 | **Trampoline/SIPI vector wrong** | AP never appears; timeout | Serial POST codes in the trampoline; confirm the 4KB page at the SIPI vector contains your code |
| 3 | **APIC mode mismatch** (BSP not in xAPIC, or x2APIC confusion) | INIT/SIPI ignored, or LAPIC MMIO access faults | Read back the LAPIC ID register from both cores; verify ICR/Spurious bits |
| 4 | **Kernel high-half mapping** — AP faults touching kernel VAs before page tables are set | Triple fault on AP only | Trap #PF in the trampoline path; print CR2/CS on the serial line |
| 5 | **Interrupt races on shared devices** (UART, allocator) once APs enable IRQs | Garbled console, intermittent hangs *only under load* | Baseline single-core stress test; re-enable per-feature and bisect; IRQ-safe locks |
| 6 | **Timer/IOAPIC misrouting** | Hang on the second tick, or tick storm | Count ticks per CPU; verify each core receives its own APIC timer interrupt |
| 7 | **Non-atomic refcounts / lock-ordering bugs** | Corruption or deadlock under concurrency, Heisenbugs | Stress tests with checksums; spinlock owner tracking (panic with holder's CPU ID); enable compiler/kernel sanitizers if available |

**Rule of thumb:** the first failure is always #1 or #2 (the AP never reaches a sane kernel state), and the later failures are all data races that single-core testing cannot catch. So the detection strategy is: POST codes for bring-up, canaries for the stack transition, then stress-and-bisect for everything after the APs are online.

**Testing tip:** develop and validate the whole sequence in QEMU (`-smp 2, -machine q35`) first — it gives you deterministic MP tables, GDB attachment per vCPU, and fast iteration before you meet real hardware's MADT quirks.

### Answer F

There's no existing kernel in `/work` (the directory is empty), so this is a design task. Here's the plan.

# SMP Bring-Up Plan for a Single-Core x86_64 Hobby Kernel

## The core idea

You don't "add cores." You make one core the *bootstrap* core and teach the kernel how to safely start *other* cores. Everything below assumes you already boot to a working single-core kernel (protected-mode-ish, or long-mode with a basic GDT/IDT, paging, and probably a UART).

## Phase 0 — What you must already have working

Before SMP can even be attempted, these must be in place, because SMP stresses all of them:

- **Long mode** with a working GDT, and enough of a GDT that you can later add per-CPU state.
- **An IDT** with at least one working handler — this is what you'll detect breakage *with*.
- **Paging enabled**, with identity or kernel mappings that will survive being reused by a second core.
- **A per-CPU area concept.** This is the single most important prerequisite and the thing people skip. On one core it doesn't matter; on N cores everything becomes a race.

> **Breaks first / detection:** Nothing "breaks" yet, but you should verify now that your interrupt and stack setup is per-CPU-clean. If your current kernel uses a single global "current stack pointer" or a global `current_thread`, that's the first landmine.

## Phase 1 — Detect the topology (what cores exist?)

Use **ACPI MADT** (Multiple APIC Description Table). Parse the MADT for:
- Local APIC addresses (`APIC` structure)
- IO APICs
- Interrupt source overrides
- Processor Local SAPIC entries (the list of application processors to wake)

**Why first:** you can't wake cores you don't know exist, and you need the LAPIC MMIO base and IDs to address them.

**Detection of breakage here:** MADT is ACPI 2.0+ and lives in extended BIOS data. If you only parsed legacy ACPI 1.0 (RSDT) you'll miss it. Detect by checking the RSDP revision: if `revision >= 2`, use the **XSDT** (64-bit) to find MADT. If you blindly use the 32-bit RSDT pointer you'll read garbage and "no cores found" or crash on a bogus MMIO address. Add a sanity check that the LAPIC MMIO page you parse is mapped and non-zero.

## Phase 2 — Per-CPU state (the refactor that forces the most change)

Introduce a per-CPU data structure holding at minimum:
- **TSS** (task state segment) — needed for IST and per-CPU stacks
- **The AP's initial kernel stack**
- **LAPIC ID, CPU ID, online flag**
- **Current thread/task pointer**
- **GS base** (use `MSR_IA32_GS_BASE` / `swapgs`) pointing at the per-CPU area

**Forced kernel change:** every global that is implicitly "one instance" must become per-CPU. This is where a lot of single-core code breaks:

| Global that was fine on 1 core | Breaks how | Detection |
|---|---|---|
| Global `current` / current stack top | Cores clobber each other | Corrupt scheduler state, crashes under load |
| Single TSS in GDT | IST stacks shared, ESP0 shared | Faults on interrupt during thread switch |
| Global lock-free counters / bitmaps | Data races | Non-deterministic corruption |
| Single IDT/GDT assumed static | Fine to share, but TSS pointer must be updated per core | — |

**Detection strategy:** compile with `-fsanitize=...`-style runtime checks isn't available, so instead add **compile-time assertions** that any symbol you convert to per-CPU is no longer referenced as a global. Grep for the old global name after conversion; any remaining reference is a bug.

## Phase 3 — The AP startup trampoline (the hardest part)

Application Processors (APs) do **not** start in long mode. They start in **real mode** (or at best, where firmware left them). You must:

1. Put a **trampoline** in low memory (below 1MB) at a fixed, identity-mapped physical address.
2. Have the BSP (bootstrap core) copy the trampoline there and set the **reset vector / trampoline entry** (via the INIT-SIPI-SIPI sequence, see Phase 4).
3. The trampoline must, from real mode:
   - Enable A20
   - Load a GDT (its own, since the main GDT may be in high memory / paged)
   - Enable PAE, set up page tables to reach the kernel's high-half mappings
   - Enter long mode (set EFER.LME, enable paging)
   - **Jump into the kernel's `ap_start` entry point**

**Forced kernel change:** the trampoline needs its own minimal GDT and page tables because at that moment paging isn't on and high memory isn't reachable. This is why you can't just `jmp` into your kernel's long-mode entry from a SIP IPI.

**Detection of breakage:**
- If the AP never reaches `ap_start`, you'll see **no second-core output and a hang** — detect by having the trampoline write a byte to a known MMIO/UART location at each stage (early debug). The last byte written tells you exactly how far it got.
- If A20 isn't enabled, you'll get aliasing at address 0 and infinite resets — detect via the same staged debug output (stuck at the very first byte).

## Phase 4 — Waking the APs: INIT-SIPI-SIPI

The BSP tells each AP to start by writing to **that AP's Local APIC**:
1. Send **INIT** IPI (assert INIT) to the AP's LAPIC.
2. Wait ~10ms (the AP resets its state).
3. Send **SIPI** (Startup IPI) with an 8-bit vector that encodes the **physical page** of the trampoline (vector >> 12 = the page frame number where the trampoline's entry lives, in the 1MB region).
4. Send **SIPI** again.

**Forced kernel changes:**
- You must **disable the LAPIC** or handle the fact that a previously-running AP might still be executing. Cleanest: only wake APs that are marked offline.
- The SIPI vector must point at a page in the first 1MB. Your trampoline must live there.
- You need to **wait for the AP to come online** — poll the AP's "online" flag (set by `ap_start` in the kernel) with a timeout.

**Detection:**
- **Timeout on the online flag** = AP didn't start. The staged trampoline debug output (Phase 3) localizes whether it's a SIPI issue, a trampoline bug, or a kernel-entry bug.
- If you get **multiple cores with the same LAPIC ID** or the same CPU ID, detect by checking LAPIC IDs for uniqueness in Phase 1 and asserting in `ap_start`.

## Phase 5 — Interrupts on the AP (the next thing that breaks)

Once the AP is in long mode at `ap_start`, the *next* breakage is almost always interrupts:

- The AP's **LAPIC must be initialized**: set the Spurious Interrupt Vector register (bit 8 = enable, bits 0-7 = spurious vector), set the **Task Priority**, set the **Loop/Target** registers.
- The AP's **TSS must be loaded** (`LTR`) with a per-CPU TSS that has a valid IST/ESP0.
- **`swapgs`** must be executed so `MSR_GS_BASE` points at the per-CPU area.
- The IDT must be loaded (`lidt`) — you can share the BSP's IDT, but the handlers must now be **reentrant and per-CPU aware**.

**Forced kernel change — this is the big one:** your interrupt handlers, which were safe on one core, now run concurrently on N cores. Any handler that touches a shared structure needs **locking**. Specifically:
- The **scheduler** (if an AP can take an interrupt and yield)
- Any **global data structure** a handler touches
- **`current`** must be per-CPU (via GS), not global

**Detection:**
- **Triple fault / reboot** when the first interrupt hits the AP → usually a bad TSS/IST or a missing IDT. Detect by the AP reaching `ap_start` (print) but dying on the first `sti`/interrupt. Add a "about to enable interrupts" debug marker.
- **Deadlock or corruption under load** → missing locks. Detect by running a stress test (many cores, busy loops + interrupts) and checking invariants.

## Phase 6 — Locking and memory ordering

Introduce the minimum viable synchronization:
- **Spinlocks** (with `pause` instruction and, on real hardware, `mfence`/locked prefixes). On a single-core build these are no-ops, but the code must be correct for N cores.
- **Memory barriers** where needed (acquire/release semantics), because x86 is TSO but compiler reordering still bites.
- Decide your **lock ordering** to avoid deadlock.

**Forced kernel change:** every shared data structure now needs a documented lock and lock ordering. This is a pervasive refactor.

**Detection:**
- **Deadlock**: system hangs with all cores spinning. Detect by adding a **spin-wait timeout / lock profiler** that prints who holds what when a lock is held too long.
- **Corruption/race**: non-deterministic. Detect by running the stress test many times and diffing outputs; use a **lock validator** (debug build that checks lock held/not-held on entry/exit).

## Phase 7 — Hotplug / lifecycle (optional but planned)

- Mark CPUs **online/offline**, handle the case where an AP fails to come up (don't block boot).
- The boot sequence should be: BSP up → parse MADT → set up per-CPU infra → wake APs one at a time (or all, then verify) → each AP signals online → scheduler sees N cores.

**Detection:** a timeout per AP so one bad core doesn't hang the whole boot. Print which CPU index timed out.

---

## Ordered summary (what to do, in order)

1. **Refactor globals to per-CPU** (GS-based). *Do this before touching AP code — it's the foundation.*
2. **Parse MADT**, find LAPICs and AP list.
3. **Build per-CPU TSS + initial stacks + GDT/IDT that are reentrant-safe.**
4. **Write the real-mode trampoline** (low memory, identity-mapped, own GDT + page tables).
5. **Implement INIT-SIPI-SIPI** + online-flag polling with timeout.
6. **Initialize LAPIC + load TSS + swapgs + enable interrupts on the AP.**
7. **Add spinlocks and memory barriers**; audit every handler and shared structure.
8. **Stress-test** with a multi-core load + interrupt test; add lock/timeout diagnostics.

## What breaks first, in practice

1. **The trampoline never runs** (paging/A20/long-mode transition bugs) — detected by staged debug writes to UART/MMIO; the AP simply never prints.
2. **First interrupt on the AP triple-faults** (bad TSS/IST/GS) — detected by an "enabling interrupts" marker with no output after.
3. **Races/corruption under load** (missing locks, global `current`) — detected by non-deterministic stress-test failures and lock timeouts.
4. **Deadlock** — detected by spin-wait timeouts and a lock-holder dump.

The unifying detection technique throughout: **staged debug markers written to a serial/UART port at each boot stage**, plus **timeouts on every wait** so a hang tells you *where* it hung rather than just that it did.

Want me to turn this into an actual design doc file, or scaffold the per-CPU refactor / trampoline code for a specific kernel base you have in mind?

### Answer G

The workspace is empty, so this is a design/planning task. Here's the SMP bring-up plan for a single-core x86_64 hobby kernel (assuming a typical layout: long-mode kernel, multiboot2, per-CPU-ish but currently global state), ordered by what you do, what breaks first, and how you'd catch each failure before it hangs the machine silently.

---

## Phase 0 — Prerequisites before enabling anything

**Goal:** make the current single-core kernel safe to have more than one actor in.

1. **Per-CPU state refactor.** Global variables (current TSS, idle stack, current task pointer) must become per-CPU. Introduce a `struct cpu` with a GS-based or simple indexed array (`cpus[MAX_CPUS]`), initialized by the BSP (boot processor) before APs start.
   - *Detection:* audit every write to globals after this step; run single-core and confirm identical behavior.

2. **GDT/TSS per core.** Each core needs its own TSS (for IST/ESP0 on interrupts) and its own IST stack at minimum. Shared GDT is fine if read-only; per-CPU TSS entries are mandatory.

3. **APIC discovery and init (BSP).** Parse MADT from ACPI (or use legacy MP spec floats as fallback). Record local APIC ID, IOAPIC/MADT flags (enabled vs. available), and NMI routing.
   - *Detection:* print the MADT table; verify the count of "enabled" entries matches expected cores. This is your source of truth for how many APs to bring up.

4. **Interrupt controller programming plan.** Decide lapic-as-interrupt-controller vs. IOAPIC routing, and make interrupt delivery per-CPU-safe (EOI ordering, no affinity assumptions).

**What breaks first if you skip this:** the first AP that takes an interrupt will corrupt the BSP's stack/TSS — you'll get random triple faults that look unrelated to SMP.

---

## Phase 1 — Bring up AP #1 (the minimal, observable case)

**Goal:** one additional core executing a known function, fully observable.

5. **MP initialization structure.** Build the INIT-SIPI-SIPI sequence per the MP spec / Intel SDM:
   - Broadcast `INIT` IPI (SHIM = 0x4500 / via APIC ICR or legacy 0x80-byte MP init area for very old CPUs), then `SIPI` with the BSP's APIC ID and a real-mode vector, 3 times with delays.
   - **Modern alternative:** if the kernel can start APs in long mode via the " trampoline in low memory" approach or `STARTUP` GDT trick, use it; but for a hobby kernel the classic real-mode trampoline is simplest.

6. **The trampoline (this is where the classic bugs live).** APs start at `vector * 0x1000` in **real mode, paging off, CS=SIPI vector**. You must:
   - Set up a temporary GDT + IDT (real mode, 16-bit code) — or better, a long-mode trampoline loaded via a small GDT you craft at a fixed physical address.
   - Enable A20 (fast A20 gate 0x92, or PS/2 command byte).
   - Load a 32-bit or 64-bit GDT with a **64-bit code segment**, enable PAE, set EFER.LME, enable paging, load the 64-bit GDT/IDT, `ljmp` to long mode.
   - Jump to the same `ap_main()` entry the BSP used.
   - **What breaks first:** almost always here.
     - *A20 not enabled* → AP wraps memory, corrupts BSP's page tables → distant, mysterious crashes. **Detect:** verify A20 with the 0x11/0x74 readback loop *before* the AP can touch memory; if it fails, park the AP and log.
     - *Wrong paging setup* → AP faults instantly. **Detect:** have the trampoline write a "magic" value to a per-AP scratch slot before and after paging enable; the BSP polls that slot.
     - *Missing/incorrect IDT* → any interrupt on the AP = triple fault = silent reboot. **Detect:** load a minimal IDT whose handlers just halt+print, and disable maskable interrupts on the AP until the kernel's real IDT is loaded.
   - **Synchronization:** the AP must not run kernel init until the BSP is ready. Use a spinlock/flag + memory barrier (`mfence` / locked instruction) around the "AP go" handshake. Without a barrier you get the classic "AP sees stale page tables" bug. **Detect:** the AP reads a known canary the BSP wrote *after* setting up paging; mismatch = missing barrier.

7. **AP main function.** Minimal path: set own TSS/ESP0, load per-CPU IDT (or share), enable interrupts, then run an idle loop. Print via a **serialized console** (spinlock around the UART/COM port) — otherwise output interleaves and looks like corruption.

8. **BSP-side orchestration.** BSP waits for the AP's "I'm alive" flag with a **timeout**. On timeout, print "AP0 failed to start" rather than hanging forever.
   - **Detection strategy summary:** per-AP boot progress checkpoints (stages: trampoline entered → A20 ok → long mode ok → paging ok → ap_main entered → interrupts on), each written to a per-AP scratch memory slot the BSP polls. This turns "silent reboot" into "stuck at stage N".

---

## Phase 2 — Scale to all cores

9. **Serialize or parallelize SIPI.** Simplest: start APs one at a time (INIT-SIPI-SIPI each), waiting for each ack. Faster: broadcast one SIPI to all, but then failure diagnosis is harder. **Recommend one-at-a-time first.**

10. **Per-core timer (local APIC timer).** Each core needs its own timer for scheduling/preemption. Configure LVTT per core; don't share one core's timer globally.
    - *Detection:* each core's timer ISR increments its own per-CPU tick counter; BSP prints a heartbeat from each core.

11. **IPIs and TLB shootdown.** Once >1 core runs code that maps/unmaps memory, you need IPI-based TLB flush (`invlpg` on remote cores via IPI). **What breaks first here:** lazy TLB invalidation — a core executes stale mappings after another core frees/reuses a page. Very hard to reproduce; **detect** with stress tests: one core hammering `mmap/munmap`-style page reuse while another touches the pages, with a canary pattern that would crash on stale TLB.

12. **Scheduler changes.** `current` per-CPU, runqueue per-CPU (or one global with a lock — fine for hobby), `schedule()` must save/restore per-CPU state, and idle must be per-CPU. Waking a task must IPI the target core if it's running.

13. **Locking pass.** Every shared structure (page allocator, allocator freelists, VFS caches if any) gets a lock. The page allocator is the usual first casualty — **make it spinlock-protected from day one of SMP**, even single-core, so you don't debug it later under load.

---

## Phase 3 — Detection and regression harness

- **Boot watchdog:** a BSP-side loop that checks "all expected APs acked within N ms" and panics with a readable message (stage bitmask) instead of hanging.
- **Per-CPU scratch area** at a fixed physical address (e.g., last page of low memory) so checkpoints are visible even when paging is in flux.
- **QEMU + `-s -S` + gdb** on both cores (`hilo`/multi-target gdb) for the first bring-up; QEMU's `-d int` log catches triple faults and shows which AP faulted.
- **Smoke test after each phase:** each core prints its CPU ID and APIC ID once, then runs N timer ticks, then enters idle. Output order doesn't matter; presence of all N lines does.

---

## Summary: what breaks first, in order

| # | First failure point | Symptom | Detection |
|---|---|---|---|
| 1 | Shared TSS/stacks | Random triple faults under any AP interrupt | Phase 0 refactor + single-core audit |
| 2 | A20 in trampoline | Memory corruption at "random" addresses | 0x92/PS2 readback check before paging |
| 3 | Paging/GDT setup in trampoline | AP dies instantly, silent reboot | Scratch-slot stage checkpoints polled by BSP |
| 4 | Missing memory barrier on handshake | AP uses stale page tables, intermittent | Canary write/read across the handshake |
| 5 | Shared IDT / no AP IDT | Triple fault on first AP interrupt | Minimal halt-print IDT until real one loads |
| 6 | Interleaved console output | Garbled logs mistaken for corruption | Console spinlock |
| 7 | Shared page allocator | Heisenbugs under load, later phases | Lock the allocator before Phase 2 |
| 8 | Stale TLB after cross-core unmap | Rare, load-dependent crashes | mmap/unmap stress test with canaries |

The overarching rule: **make every AP boot stage externally observable from the BSP with timeouts**, because AP failures on x86 are otherwise indistinguishable from a silent machine hang or reboot. Get the checkpoint infrastructure (Phase 1, step 6) in before anything clever, and every later phase becomes debuggable rather than guesswork.

### Answer H

I'll write the plan directly as the deliverable. Here is the ordered SMP bring-up plan.

---

# SMP Bring-up Plan (single-core → multi-core x86_64)

Design assumption: the kernel already runs on the BSP in **long mode** (64-bit paging, flat GDT, IDT installed). The goal is to wake the APs, give each a valid CPU context, and bring them into the scheduler.

The plan is ordered by *what must exist first*. The "what breaks first" column is the failure you'll hit if a step is skipped or done wrong.

## Phase 0 — Detect "how many CPUs and can I boot them in 64-bit"

Do this before touching any AP. It's read-only discovery.

| What to detect | How | Source |
|---|---|---|
| Number of logical CPUs + their APIC IDs | Parse **ACPI MADT** (Multi-Processor Descriptor): iterate `MP_APIC` (local APIC) and `MP_IOAPIC` entries. | Bootloader-acquired ACPI RSDP → FADT → MADT |
| Local APIC base / fixed/offset addressing | `IA32_APIC_BASE` MSR; confirm `LAPIC_ENABLE` | MSR `0xC0000080` |
| **Long-mode startup supported?** | `CPUID(0x80000008)`, EDX bit **29** (Long mode startup). If set, you can boot APs straight into 64-bit. | CPUID |
| IOAPIC address & global-system-interrupt base | MADT `MP_IOAPIC` entry | ACPI |
| (sanity) BSP APIC ID | MADT first entry / `x2APIC` IDs | ACPI |

**Detect it:** if MADT parse fails or returns 1 CPU, you're stuck single-core — fail gracefully instead of looping forever. Cross-check the bootloader's `multiboot_info.cpu_count` (GRUB `MULTIBOOT_INFO_CPU*`) against MADT; a mismatch means the table is stale or the loader lied.

## Phase 1 — Static per-CPU layout (allocate before you wake anyone)

Before the wake sequence, reserve per-CPU state indexed by APIC ID or slot:

- **Secondary stack** (per CPU, e.g. 8–16 KiB) — must be identity-mapped in paging.
- **`cpu_context`** holding: APIC ID, current TSS pointer, per-CPU current pointer.
- **IDT/GDT base per CPU** (or a shared GDT + per-CPU IDT).
- **Idle task / per-CPU scheduler state** (runqueue entry, tick count, `started` flag).
- **Interrupt stack / exception stack** (per CPU) so a fault on an AP has a valid stack.

**What breaks first if skipped:** the AP boots into a context with no valid stack or current-pointer → instant panic the moment any interrupt arrives. This is the single most common "AP immediately crashes on first timer tick" bug.

## Phase 2 — Prepare the startup vector page (`0x0000_8000–0x0000_8FFF`)

This is the **long-mode startup** (Intel Deferred Startup Method). The 4 KB page starting at `0x8000` is writable by the BSP while the AP is in its startup window.

1. Write an **AP entry stub** (a few instructions) at `0x8000` that:
   - sets up a minimal 64-bit GDT in the AP's `GDTR`,
   - sets up a minimal `IDTR`,
   - enables paging (`CR3` = your paging base),
   - sets `EFER.LME=1` → `CR0.PE=1` (enter long mode),
   - jumps to your long-mode AP entry.
2. Write the AP's **initial register context** into the reserved area: `EAX=APIC ID`, `ESP` = per-CPU init stack, `EBX` = pointer to per-CPU data, `EIP` = long-mode entry, `CR0/CR4/EFER/IDTR/GDTR` values.

**Why this first:** it's the only mechanism that lets the AP enter 64-bit directly. The older "real-mode trampoline" (INIT → S → set up 32-bit → long mode) is an alternative but adds a fragile real-mode bootstrap and extra code. Pick the long-mode method if Phase 0 confirmed CPUID bit 29.

**Detect it:** this is *prepared* code/tables; you detect failures at wake time (Phase 4), not here. But add a checksum/magic in the startup page so a corrupted boot can be flagged.

## Phase 3 — BSP-side interrupt reconfiguration (before enabling APs)

This is the step that **actually breaks the running BSP first**, because it happens under the BSP's feet.

1. **Disable the legacy PIC** (8259) on both master and slave, mask all channels.
2. **Program the IOAPIC**: route IRQ0 (timer) through the IOAPIC + LAPIC using **XT** (IOx2APIC mode if x2APIC, else fixed/lowest-priority vector). This is what lets the timer survive and be movable.
3. Leave the **BSP LAPIC** enabled and servicing via IDT.

**What breaks first / how to detect:** if you disable the PIC but haven't finished the IOAPIC timer route, **the system dead-locks in <1 timer period** — no more `timer_tick`, screen freezes. Detect by: keep a BSP-only self-test that emits a heartbeat every jiffy (serial/VGA) *before* disabling the PIC; if the heartbeat stops, the IOAPIC route is wrong and you roll back to PIC.

## Phase 4 — The wake sequence (the rendezvous)

For **each** AP in order of APIC ID:

1. Program the startup page (`Phase 2`) for that AP's context.
2. Send **INIT IPI** to the AP (vector 0xDD, dest shorthand = dest-fixed). This resets the AP; it starts executing at `0xFFFF_FFFE` in real mode, then fetches from the startup vector region → your stub runs → 64-bit entry.
3. Wait the required delay (~1000 µs, then 100 µs).
4. Send **SIPI** (Startup Inter-Processor Interrupt) with the vector pointing at `0x8000` (must be in a page-aligned, cache-inconsistent region). Repeat **twice** per the spec.
5. The AP runs the stub, reaches a **spinloop** (the "wakeup" or "ready" loop) and writes a **`cpu[apic_id].started = 1`** flag into shared memory.

**What breaks first / how to detect:**
- **AP never sets `started`.** Detect with a **timeout counter** on the BSP (e.g. a few ms of ticks). If `cpu[i].started` isn't set before timeout → the AP is dead: wrong startup vector, wrong IOAPIC/APIC enable, or long-mode stub faulted. Log APIC state (MSRs, `APIC_BASE`, `LAPIC_TPR`) if you have a serial debug channel.
- **AP enters spinloop but immediately faults.** Add an **AP-specific exception/panic path** that prints which APIC ID and which exception vector. The first exception on an AP is almost always a bad GDT/IDT/CR3 from Phase 2 → you now know exactly what to fix.
- Use a **bitmask of awoken CPUs** as the single source of truth for "how many are up."

## Phase 5 — Per-CPU activation (GDT/IDT/TSS + idle task)

Now that the AP is alive in the spinloop, finish its context:

1. Load the AP's **per-CPU GDT and IDT** (IDTR/GDTR) via the long-mode entry.
2. Install the **per-CPU idle task**: an idle loop that does `hlt` and runs when work arrives.
3. (Deferred but needed for real workloads) Build the **per-CPU TSS** and register it (only if you schedule user threads or rely on kernel-stack-switching SYSCALL on that CPU).
4. Release the AP from the spinloop: set a `running` flag and have it enter the scheduler's idle path.

**What breaks first / how to detect:**
- **No per-CPU TSS/IDT** → a syscall/exception on the AP segfaults the kernel. Detect by forcing an interrupt on the AP (e.g. a synthetic IPI) before declaring it ready.
- **Wrong GDT base in GDTR** → every access faults. Detect immediately by the Phase 4 exception path firing on first instruction after IDT load.

## Phase 6 — Make multiple CPUs actually correct (the real work)

Bringing CPUs up is the easy part. This is what *stays broken* and bites you next:

1. **Global state is no longer single-owner.** Any lock-free read of a global is now a data race. Audit: allocator, page frames, ready-queues, timer lists, `current` pointer.
2. **Introduce per-CPU locks / a global spinlock.** The lock itself is the first thing that must exist for Phase 6. A held-held lock across `schedule()` (sleep) is a classic SMP deadlock — **detect** by a lock-depth/debug lock that detects "held across sleep" and by watchdog timeouts on lock acquisition.
3. **Interrupt affinity / IPI routing.** Ensure IPIs to an AP use the correct **logical/physical APIC ID**. If MADT IDs don't match your index mapping, IPIs silently go nowhere — **detect** by sending a "ping" IPI to each AP and confirming the echo flag.
4. **Timer migration.** After Phase 3 the timer can be routed to any CPU; make sure the scheduler migrates work and the idle load-balances.

---

## Summary — ordered checklist (what to build in this order)

1. **Detect** MADT + CPUID long-mode-startup bit (read-only).
2. **Allocate** per-CPU stacks, contexts, IDT/GDT, idle tasks, exception stacks.
3. **Build** the `0x8000` long-mode startup page for the wake stub + register context.
4. **Reconfigure** interrupts: disable PIC → program IOAPIC timer route (BSP heartbeat protects this).
5. **Wake** each AP (INIT → SIPI×2) and detect liveness via a `started` flag + timeout.
6. **Activate** per-CPU GDT/IDT/TSS + idle task; release from spinloop.
7. **Fix concurrency**: per-CPU data, global locks, affinity, timer routing.

### Failure chain (what breaks, in order, and how you find it)
- **First break, instantly:** AP gets an interrupt in the spinloop with no IDT/stack → **immediate fault.** Fix in Phase 2/5; *detected* by an AP panic path that prints APIC ID + vector.
- **Second break:** timer dies after disabling PIC because IOAPIC isn't routed → **BSP dead-locks within one tick.** *Detected* by the pre-PIC heartbeat; roll back if it stops.
- **Third break:** AP never wakes → wrong startup vector/APIC base. *Detected* by the `started` timeout.
- **Fourth break (the ongoing one):** race conditions on global state under true concurrency. *Detected* by locks-across-sleep guards and a lock watchdog, then by logic bugs once those pass.

If you tell me your current boot layout (multiboot vs custom loader, whether you already parse ACPI, and whether you're in x2APIC mode), I can turn this into concrete code stubs and file layout.

### Answer I

Transitioning a single-core x86_64 hobby kernel to SMP (Symmetric Multi-Processing) is one of the most difficult milestones in OS development. It shifts the kernel from a **preemptive** model (where only interrupts cause concurrency) to a **parallel** model (where multiple instruction streams run simultaneously).

Here is the ordered plan for SMP bring-up.

---

### Phase 1: The Hardware Bring-up (Bootstrapping APs)
The goal is to wake up the Application Processors (APs) and get them into 64-bit Long Mode.

1.  **CPUID & Topology Discovery:** Use `CPUID` to determine how many logical cores are available.
2.  **Local APIC (LAPIC) Initialization:** The Bootstrap Processor (BSP) must initialize the LAPIC. This is required to send Inter-Processor Interrupts (IPIs).
3.  **The Trampoline (Real Mode Entry):** 
    *   APs wake up in 16-bit Real Mode. 
    *   You must allocate a page of memory in the **low memory area** (below 1MB, e.g., `0x8000`) that is identity-mapped.
    *   Write a small assembly stub here that handles the transition: `Real Mode` $\rightarrow$ `Protected Mode` $\rightarrow$ `Long Mode`.
4.  **The IPI Sequence:**
    *   Send an **INIT IPI** to the target APs to reset them.
    *   Wait for a short period.
    *   Send a **Startup IPI (SIPI)** with a vector pointing to the trampoline address.
5.  **The Handover:** The trampoline code sets up a temporary GDT, loads a 64-bit page table, enables Long Mode via the `EFER` MSR, and jumps to the high-level C kernel entry point.

---

### Phase 2: Kernel Architectural Changes
Once APs are running, the kernel's fundamental assumptions about "exclusivity" are broken.

1.  **Synchronization Primitives (The Foundation):**
    *   **Spinlocks:** In single-core, you "lock" by disabling interrupts. In SMP, disabling interrupts only stops the *local* core. You must implement spinlocks to protect shared data across cores.
2.  **Per-CPU Data Structures:**
    *   Each core needs its own unique state: its own stack, its own IDT (Interrupt Descriptor Table), and its own `struct cpu` object.
    *   **Mechanism:** Use the `GS` or `FS` segment registers to point to the current CPU's control block, allowing code to access per-CPU data without searching.
3.  **The Scheduler Evolution:**
    *   A single global runqueue becomes a massive bottleneck (lock contention). 
    *   **Change:** Implement per-CPU runqueues. The scheduler now needs to handle "load balancing" (moving tasks between cores).
4.  **Interrupt Routing:**
    *   Configure the **I/O APIC** to route hardware interrupts to specific cores or broadcast them.
    *   Handle "Spurious Interrupts" gracefully.
5.  **Memory Consistency (TLB Shootdowns):**
    *   If Core A changes a page table entry (e.g., unmapping memory), Core B's TLB is now stale.
    *   **Change:** Implement **TLB Shootdowns** using IPIs to force all cores to invalidate their TLBs when mapping changes.

---

### Phase 3: The Breakdown (What breaks first?)

When you flip the switch to SMP, the kernel will likely fail immediately.

#### 1. What breaks first?
**Race conditions on global state.**
Anything that was "safe" because it was only interrupted by a single thread of execution is now vulnerable.

*   **The Memory Allocator (`kmalloc`):** Two cores call `kmalloc` at the same time. They both read the same "free block" pointer from the global list, both attempt to claim it, and the linked list becomes corrupted (pointers pointing to nowhere or circular loops).
*   **The Console (`printf`):** Two cores write to the VGA buffer or Serial port simultaneously. Your logs will become a garbled, interleaved mess of characters.
*   **The Scheduler:** Two cores attempt to "pick" the same thread from the runqueue. One thread might end up being scheduled on two cores simultaneously, leading to immediate stack corruption.

#### 2. How to detect it?
*   **Hard Hangs (Deadlocks):** The kernel simply stops. This is often a "AB-BA" deadlock where Core A holds Lock 1 and wants Lock 2, while Core B holds Lock 2 and wants Lock 1.
*   **General Protection Faults (GPF) / Page Faults:** These occur when a race condition corrupts a pointer (e.g., in the memory allocator), causing the CPU to attempt to access an invalid memory address.
*   **Heisenbugs:** These are the hardest to detect. The bug only appears when the timing is *exactly* right. Adding a `printk` to debug it might slow down the execution enough to make the race condition disappear.

#### 3. Proactive Detection Strategies
*   **Spinlock Debugging:** Add a field to your spinlock struct to store the `ID` of the owner. If a core tries to acquire a lock it already owns, trigger a `panic`.
*   **Poisoning:** When freeing memory, fill it with a pattern like `0xDEADBEEF`. If you see this pattern in a pointer during a crash, you have a "use-after-free" race.
*   **Lock Dependency Tracking:** Maintain a graph of lock acquisition orders. If you detect a cycle in the graph (Lock A $\rightarrow$ Lock B and Lock B $\rightarrow$ Lock A), panic *before* the deadlock actually happens.

### Answer J

Transitioning a hobby kernel from uniprocessor (UP) to symmetric multiprocessing (SMP) is one of the most significant architectural shifts a developer can undertake. It moves the kernel from a deterministic, serial execution model to a non-deterministic, concurrent model.

Here is the implementation plan, ordered by execution flow, followed by the architectural consequences and the failure modes.

---

### Phase 1: SMP Bring-up (The Bootstrapping Process)

To get a second core running, you must move from the "Bootstrap Processor" (BSP) to "Application Processors" (APs).

1.  **APIC Initialization**:
    *   Enable the Local APIC (LAPIC) on the BSP.
    *   Configure the I/O APIC to route hardware interrupts to the LAPIC.
    *   *Note:* You cannot rely on the old 8259 PIC in an SMP environment.
2.  **Trampoline Code Setup**:
    *   APs start in **Real Mode** (16-bit). You must allocate a page in low memory (below 1MB, e.g., `0x8000`) containing a small assembly "trampoline."
    *   This trampoline handles the transition: `Real Mode -> Protected Mode -> Long Mode`.
3.  **The Startup Sequence (IPIs)**:
    *   The BSP sends an **INIT IPI** to the target AP's LAPIC ID.
    *   The BSP waits, then sends a **Startup IPI (SIPI)** pointing to the trampoline address.
4.  **Core Identity and Entry**:
    *   The AP executes the trampoline, switches to 64-bit mode, loads a temporary GDT, and jumps to a high-level C/C++ entry point.
    *   Each AP must identify itself (via LAPIC ID) and register itself with the kernel.
5.  **Per-CPU Data Initialization**:
    *   Each core must have its own stack, its own Task State Segment (TSS), and its own local storage (Per-CPU variables) to prevent cores from stomping on each other's registers or stack frames.

---

### Phase 2: Forced Kernel Changes (The Concurrency Shift)

Once cores are running, the fundamental assumption of "one thing happens at a time" is dead.

1.  **Synchronization Primitives**:
    *   **Spinlocks**: The most critical addition. Since interrupts can occur on any core, you need locks that busy-wait.
    *   **Mutexes/Semaphores**: Must be upgraded from simple flags to structures that can handle sleep/wakeup across different CPU contexts.
2.  **Interrupt Management**:
    *   **Interrupt Masking**: You can no longer just disable interrupts (`cli`) to protect a critical section. `cli` only affects the *local* core. You must acquire a spinlock to protect shared data from *other* cores.
    *   **Reentrancy**: Every kernel function must be audited for reentrancy. If `alloc_page()` is called by Core A, and Core B interrupts/preempts a task to call `alloc_page()`, the internal free-list must be protected by a lock.
3.  **Memory Management**:
    *   **TLB Shootdowns**: If Core A changes a page table entry (e.g., unmapping memory), it must signal Core B via an IPI to invalidate its local Translation Lookaside Buffer (TLB).
    *   **Page Table Locking**: The memory allocator's structures become highly contended.
4.  **The Scheduler**:
    *   The scheduler moves from a single global runqueue to either a global queue (high contention) or **per-CPU runqueues** (better scaling, requires load balancing logic).

---

### Phase 3: The "Breakage" Analysis

When you first enable SMP, the kernel will likely crash within milliseconds.

#### 1. What breaks first?
**Global State Race Conditions.**
The first thing to fail is usually a global variable or a linked list that was previously "safe" because only one execution flow existed.
*   **Example**: A linked list for `active_tasks`. Core A is traversing the list while Core B is removing a node. Core A follows a `next` pointer that now points to garbage.

#### 2. How it manifests:
*   **Silent Data Corruption**: A counter is off by one, or a pointer is slightly misaligned. This is the most dangerous because it doesn't crash immediately.
*   **Kernel Panic (Null Pointer/General Protection Fault)**: The race condition leads to a pointer being overwritten with junk, and the next access causes an immediate crash.
*   **Deadlocks**: Core A holds Lock 1 and wants Lock 2; Core B holds Lock 2 and wants Lock 1. The system hangs indefinitely.

#### 3. Detection and Debugging:
| Failure Mode | Detection Method |
| :--- | :--- |
| **Race Conditions** | **KASAN (Kernel Address Sanitizer)**: Detects use-after-free and out-of-bounds access caused by races. |
| **Deadlocks** | **Lockdep (Lock Dependency Validator)**: Tracks lock acquisition order and warns you *before* a deadlock happens if it detects a circular dependency. |
| **Interrupt Races** | **Stack Traces / Panic Dumps**: Analyzing if a core died inside an ISR while holding a spinlock. |
| **Memory Consistency** | **Memory Barrier Audits**: Ensuring `mfence` or `sfence` is used where hardware reordering might hide a write from another core. |

### Summary Roadmap for the Developer
1.  **Implement APIC/IPIs** $\rightarrow$ Get cores alive.
2.  **Implement Spinlocks** $\rightarrow$ Protect every single shared resource.
3.  **Implement Per-CPU Stacks** $\rightarrow$ Prevent stack smashing.
4.  **Audit everything for Reentrancy** $\rightarrow$ The "Hard Part."

### Answer K

(no answer: empty)

### Answer L

I have everything I need — the workspace is empty, so this is a pure design/planning task. Writing the plan now.
