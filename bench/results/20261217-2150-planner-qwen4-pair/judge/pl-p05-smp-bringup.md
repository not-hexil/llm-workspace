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

### Answer B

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

### Answer C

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

### Answer D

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
