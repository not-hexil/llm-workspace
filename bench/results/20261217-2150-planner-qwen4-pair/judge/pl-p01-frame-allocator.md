# Task pl-p01-frame-allocator

## Prompt

A hobby x86_64 kernel written in Rust uses a bitmap physical frame allocator (one bit per 4 KiB frame,
linear scan). It now needs multi-page contiguous allocations for DMA buffers and huge pages, and the scan
is too slow on 32 GiB machines. Plan the migration to a buddy allocator: milestones in order, data structures,
how to bootstrap it from the bootloader memory map, how to keep the kernel bootable at every step, and how to
test it. Be concrete; no generic project-management advice.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Bootstraps the buddy free lists from the memory map before any heap exists (static/early storage, no allocation inside the allocator)
2. Handles reserved/holes/non-power-of-two regions by splitting regions into maximal aligned blocks
3. Keeps the old allocator behind a trait/interface so the switch is incremental and reversible
4. Addresses locking/SMP (per-CPU caches or a lock) and interrupt context allocation
5. Concrete test plan: host-side unit tests of the allocator core plus in-kernel stress/fragmentation tests
6. Covers 2 MiB huge-page and DMA constraints (alignment, below-4GiB zone or zones in general)

## Answers

### Answer A

No kernel source is present in `/work`, so this is a design plan grounded in the setup you described (Rust x86_64, 4 KiB bitmap linear-scan allocator, bootloader memmap, needs multi-page DMA buffers and huge pages on 32 GiB). Concrete milestones, data structures, bootstrap, bootability, and tests below.

---

## Design decisions (fixed up front)

- **Single zone, identity-mapped direct map** (standard for hobby kernels): no zone machinery. The "below 4 GiB for DMA" problem is solved with a *restricted buddy* parameterized by a GFN range, not zones.
- **`MAX_ORDER = 24`** → orders `0..=23`, largest block 2³³ frames = 32 GiB, enough to cover a 32 GiB machine as one block. 1 GiB huge page = order 18, fits.
- **Intrusive free lists**: each free block carries its own header (next/prev/order) in its first 64 bytes; the buddy list is `[[*mut BlockHeader]; MAX_ORDER]`. Zero per-block heap cost.
- **Buddy pairing via XOR**: for a block at physical address `a` of size `2^(o+12)` bytes, `buddy = a ^ (1 << (o+12))`. Correct even with reserved holes, because a hole's frame is never on a free list, so a block adjacent to a hole can never find a buddy to merge with.
- **Power-of-two alignment invariant**: every free block is aligned to its own size. Enforced at insert time; this is what makes the XOR trick valid.
- **No merging across the kernel image / reserved regions**: guaranteed automatically because those frames are never inserted into the buddy at bootstrap.

---

## Milestones (each one is a bootable commit)

### M1 — Extract the core into a `no_std` crate, testable on the host

Create `buddy-core` crate:

```rust
#![no_std]

pub const MAX_ORDER: usize = 24;            // orders 0..=23
pub const FRAME_SHIFT: u32 = 12;

#[repr(C, align(64))]
pub struct BlockHeader {
    pub next: *mut u8,
    pub prev: *mut u8,
    pub order: u8,                          // 0..=MAX_ORDER-1
}

pub struct Buddy {
    free: [*mut BlockHeader; MAX_ORDER],    // intrusive doubly-linked lists
    free_frames: usize,                     // conservation counter
    start_gfn: u64,                         // inclusive range of frames owned
    end_gfn: u64,                           // exclusive
}
```

Operations: `insert(gfn, order)`, `remove(order) -> *mut u8` (with the standard split-down loop), `split(block, target_order)`, `merge(block)`, `is_free(gfn)`, `stats()`.

Why first: the whole split/merge logic gets `cargo test` coverage **on the host** against a fake frame array, with zero risk to the kernel, and the kernel still boots on the bitmap. Tests here (see Testing) are the contract for every later milestone.

### M2 — Wire the module into the kernel as a *shadow*, kernel still uses the bitmap

- Add `buddy-core` to the kernel; expose `alloc_frame()`/`dealloc_frame()` wrappers that still call the bitmap.
- At boot, after the memmap is parsed and the direct map is up:
  1. Build the buddy **from the existing bitmap** (bitmap stays the source of truth at this milestone).
  2. Run the boot-time self-test (stress alloc/free, see Testing).
  3. Walk all free lists and verify invariants: alignment, buddy-pair symmetry, `free_frames` == popcount(bitmap).
- On any failure: `panic!` with a diagnostic dump (order, gfn, list state). Fail-fast beats silent corruption in a kernel.
- Bootability: nothing in the allocation path changed; the buddy is write-only shadow state. This commit proves bootstrap + self-test on real hardware/QEMU.

### M3 — Flip the switch: bitmap becomes bootstrap-only metadata

- Same `alloc_frame()/dealloc_frame()` API signatures, so **no caller changes**:

```rust
pub fn alloc_frame() -> PhysAddr {
    ALLOCATOR.lock().remove_order(0).expect("out of memory") as PhysAddr
}
```

- Bootstrap now inserts directly from the **memmap**, not the bitmap:

```rust
// regions: sorted (base, len) usable frames from the bootloader memmap,
// with kernel image, framebuffer, ACPI, and all reserved regions excluded.
fn bootstrap(regions: &[(u64, u64)], buddy: &mut Buddy) {
    for &(base, len) in regions {
        let mut gfn = base;
        let mut remaining = len;
        while remaining > 0 {
            // Largest aligned order that fits: frame alignment and
            // remaining-length alignment both bound it.
            let o = MAX_ORDER - 1
                .min(gfn.trailing_zeros() as usize)
                .min(remaining.trailing_zeros() as usize);
            buddy.insert(gfn, o);
            gfn += 1 << o;
            remaining -= 1 << o;
        }
    }
}
```

  `trailing_zeros` on `gfn` gives the power-of-two alignment; on `remaining` it prevents overshooting the region end. Result: each usable region decomposes into ≤ ~2·log₂(len) maximally-aligned blocks.
- Keep the bitmap around **only** for `is_frame_free()` queries and the one-time consistency check against the buddy (`free_frames` == popcount). It costs 1 MiB at 32 GiB; delete it in M5.
- Early boot (before the buddy exists): keep a tiny reserved early pool (a few hundred frames carved out of the memmap) for page tables and boot structures, as you likely already have. The flip happens at a single well-defined point after the self-test passes.
- Bootability: single commit changes the allocator behind an unchanged API; if the boot self-test fails you panic before any real work happens.

### M4 — Multi-page API and its callers

```rust
impl Buddy {
    /// Allocate 2^order contiguous frames. Splits down from the
    /// smallest sufficient order, pushing surplus halves onto free lists.
    pub fn alloc_order(&mut self, order: usize) -> Option<PhysAddr>;

    /// DMA buffer: physically contiguous, optionally capped address.
    pub fn alloc_dma(&self, pages: usize, max_gfx: u64) -> Option<PhysAddr> {
        let order = pages.next_power_of_two().ilog2() as usize;
        // restricted variant: only split blocks whose range lies below max_gfx
        self.alloc_order_capped(order, max_gfx)
    }
}
```

- **DMA**: allocate order `ceil(log2(pages))`; the split-down loop in `remove_order` already returns the exact power-of-two size, no waste beyond the power-of-two rounding. For a sub-4 GiB cap, run a second `Buddy` instance over GFNs `[0, 4 GiB/4KiB)` built from the same memmap (same code, different `start_gfn/end_gfn`), and prefer it, falling back to the global one. Merging via XOR works identically within each instance since instances never share frames.
- **Huge pages**:
  - 2 MiB: allocate order 9 (`alloc_order(9)`), then map with the PSE bit set in the page-directory entry (PDPE), skipping the PTE level. Requires the 2 MiB region to be 2 MiB-aligned — guaranteed by the buddy's alignment invariant.
  - 1 GiB: order 18, PSE bit in the PDPTE.
  - Guard: `debug_assert!(addr & (block_size - 1) == 0)` before setting PSE/PS bits; a misaligned PSE mapping is silent corruption.
- Callers migrate one at a time (DMA ring buffers first, then huge-page mapping); each is a small, independently revertible commit.

### M5 — Harden and retire the bitmap

- Delete the bitmap once nothing queries it (`grep` for `is_frame_free`).
- Add debug features behind a `debug-allocator` feature flag:
  - **Poisoning**: fill freed blocks with `0xAA`, allocated blocks with `0x55`; check on alloc/free in debug builds → catches double-free and use-after-free.
  - **`verify()`**: full walk of all `MAX_ORDER` lists checking alignment, no duplicate headers, buddy-pair symmetry, and `free_frames` conservation. Run at boot and on demand (e.g., a debug key or serial command).
  - **Owner tracking** (optional): optional 8-byte tag per allocation for leak detection.
- Stats export (frames free per order) for the boot log / a debug interface.

---

## Testing

**Host unit tests (`cargo test` in `buddy-core`, runs from M1 onward):**
1. *Exhaustive split/merge*: insert known block layouts; alloc/free every order; assert the free-list multiset matches expectations after every op.
2. *Random stress*: N random allocs/frees against a reference `HashSet` of free frames; assert the allocator never returns an in-use frame and every freed frame is recoverable.
3. *Hole simulation*: insert blocks around a reserved "hole" region; assert no block ever spans the hole and no merge crosses it.
4. *Conservation*: `sum(2^order)` over free lists == frames inserted, after every operation.

**Boot-time self-test (every kernel boot, M2 onward):**
1. Bootstrap from memmap; verify block-frame sum == usable-frame count from the memmap (cross-check against bitmap popcount until M5).
2. Allocate **every** frame (order 0) into a scratch list; assert the count equals the usable count exactly — this proves no frame is lost or double-counted. Free them all back.
3. Random-op stress: ~10k random alloc/free pairs across orders 0–18, then `verify()` the lists.
4. Allocate one block of every order 0..=23 simultaneously, check pairwise non-overlap via a touched-frame bitmap, free all.
5. Any failure → `panic!` with full list dump. Run under `qemu-system-x86_64 -no-reboot -d int` in CI so a panic is a hard test failure, not a hang.

**QEMU integration (CI matrix):**
- Boot at `-m 512M`, `-m 4G`, and `-m 32G` (the actual motivating config); the self-test must pass and the kernel must reach the shell/login prompt.
- **DMA test**: allocate DMA buffers at various sizes (4 KiB…2 MiB), write a known pattern, verify physical contiguity by reading adjacent frames, and (if using a virtio/net device or `-device isa-debugcon`) verify the device actually accepts them.
- **Huge-page test**: map a 2 MiB and (if CPU supports it, check `CR4.PSE` / CPUID) a 1 GiB region, write/read through the mapping, and verify `/proc`-style page-table walk or a GDB batch script (`x/1xg`) confirms the PSE/PS bits and the correct physical base.
- **Regression benchmark**: time 100k `alloc_frame`+`dealloc_frame` cycles at `-m 32G` before (bitmap) and after (buddy); record the numbers in the commit message — this is the acceptance criterion for the "scan is too slow" complaint.

**Manual/GDB checks during M3 (the risky flip):**
- Break after the allocator switch, confirm `free_frames` matches the memmap, allocate a frame, confirm it's removed from the right list and its buddy merges correctly on free (set a breakpoint in `merge`, inspect the XOR-computed buddy address).

---

## Ordering rationale

M1 is pure host-side code (zero boot risk). M2 adds the risky bootstrap logic but in shadow mode, so a bug can't corrupt the running kernel — it can only fail the self-test panic. M3 is the one-line API flip, made safe because M2 already proved bootstrap+invariants on real boots. M4's callers are independent small commits. M5 is cleanup once the new path has survived real boots. At no point is there a commit where the kernel boots with an untested allocator in the live path.

### Answer B

Below is a concrete migration plan. Assumptions about the existing code: a `Bitmap`-backed allocator where `alloc_frame()` linearly scans for a zero bit, `PhysAddr` as a `u64` newtype, and a bootloader memory map (Multiboot2 or Limine) available as `(base: u64, len: u64, ty: Type)` records. Everything is `no_std`, single-CPU for now, SMP noted where it matters.

## Target design

**Key numbers for 32 GiB:** 8 Mi frames (2^23). The current bitmap is 1 MiB and scans O(n). The buddy needs ~2 MiB of occupancy bitmaps (geometric sum over orders ≈ n frames of bits) and does O(MAX_ORDER) work per op.

**Hybrid structure (this is what keeps the kernel bootable):** the existing bitmap is *not* thrown away — it is demoted to the order-0 / reservation source of truth early on, and only retired at the end. The buddy never owns memory the bitmap doesn't also know about until M4.

### Data structures

```rust
pub const PAGE_SHIFT: u32 = 12;
pub const MAX_ORDER: usize = 19;          // 2^18 * 4 KiB = 1 GiB pages
// DMA needs order >= 0 with <16 MiB constraint; huge pages need 9 (2 MiB) and 18 (1 GiB).

#[repr(C)]
pub struct Buddy {
    // Intrusive free lists. head stores a PhysAddr; the first 8 bytes of every
    // free block (any order, incl. 0) hold the next pointer. NONE = u64::MAX.
    list_head: [u64; MAX_ORDER],
    list_len:  [u64; MAX_ORDER],
    // occupancy[k]: 1 bit per block index at order k. Bit i set => block
    // (i << (PAGE_SHIFT + k)) is free at order k. This is what makes the
    // coalescing buddy test O(1) without any scan.
    occupancy: [Bitmap; MAX_ORDER],       // sizes: n/2^k bits, ~2 MiB total
    stats:     [u64; MAX_ORDER],
}
```

Rules that make it correct:

- **alloc(order):** find smallest `k >= order` with a free block; pop its head; if `k > order`, split: each half gets linked into `list_head[k-1]`, occupancy bits set. O(MAX_ORDER).
- **free(addr, order):** set occupancy bit, push onto `list_head[order]`, then coalesce loop:
  ```
  while order + 1 < MAX_ORDER {
      let size = 1 << (PAGE_SHIFT + order);
      let buddy_idx = (addr >> (PAGE_SHIFT + order)) ^ 1;   // parity rule
      let buddy = (buddy_idx << (PAGE_SHIFT + order)) as PhysAddr;
      if !occupancy[order + 1].get(buddy_idx) { break; }    // buddy not free
      occupancy[order + 1].clear(buddy_idx);
      list_unlink(list_head[order + 1], buddy);             // or just clear bit
      addr = addr.min(buddy);
      order += 1;
  }
  ```
  (Store blocks in the lists *sorted* or unlink lazily via occupancy check on pop — with intrusive lists, unlinking is O(list); simpler alternative: keep only occupancy bitmaps and find-first-set with `trailing_zeros` on a per-order word scan, dropping the linked lists entirely. For a hobby kernel I'd start with **bitmaps only**: `alloc` = `find_first_set` + ctz, coalesce = two bit tests. No in-band pointers, no list-corruption failure modes, free pages stay untouched so they remain zeroed for free. Cost: word scan per order-0 alloc, but that's ~O(1) amortized with ctz over 256 K words worst case, vs today's 8 M-frame scan.)
- **Invariants to assert in debug builds:** occupancy bit set ⇒ block free and 2^order-aligned; `list_len[k]`/popcount consistency; no alloc of an occupied block; coalesced block never straddles a region boundary that was never inserted.

**Why bitmaps-only over Linux-style `struct page`:** a `Page` struct per frame (even 8 B) is 64 MiB of metadata that must itself come out of the 32 GiB before any allocator exists. 2 MiB of occupancy bitmaps can be carved from the top of the first usable region trivially. You can add per-page metadata later only if you need refcounts/flags.

### Zones (needed for DMA, do in M5 but design now)

Two zones carved at boot from the memmap, not from the buddy: `DMA` = frames < 16 MiB, `NORMAL` = everything else. Each zone gets its own `Buddy` instance over its own inserted ranges. `alloc_dma(order, mask)` allocates from the DMA zone and checks the mask against the returned address; fall back with a warning if the DMA zone is exhausted (or reserve e.g. 4 MiB of DMA zone up front for early VGA/ATA buffers).

## Milestones, in order

### M0 — Harness and abstraction (no behavior change)

1. `cargo test` on host: extract the allocation core so it operates on a `trait PhysMem { fn read/write(self, &[u8]) }`; today's bitmap allocator implements it over a `Vec<u8>`. This lets you unit-test M1 without QEMU.
2. `scripts/qemu.sh`: `qemu-system-x86_64 -cdrom build.iso -m 4G -serial stdio -no-reboot`, plus `-m 32G` variant. Kernel prints `BOOT_OK` to serial on reaching the idle loop / test shell; CI greps for it. Add `-d int` handling for triple-fault detection (`-no-shutdown` + exit-code check).
3. Baseline perf measurement: allocate and free all 8 M order-0 frames, print elapsed cycles. This is the number the migration must beat.

**Bootable:** yes — nothing changed.

### M1 — Buddy core, host-tested only

Implement `Buddy` (bitmaps-only variant above) against the fake `PhysMem`. Unit tests:

- Insert one region → alloc every order → assert no overlap (track via a shadow `HashSet<PhysAddr>` in the test).
- Free in reverse/forward/random orders → assert all blocks return to one maximal block and occupancy popcounts match.
- Adversarial: region whose length isn't a power of two (e.g. 0x123000) splits/merges correctly.
- Exhaustion: alloc until fail, free half, alloc again succeeds.
- 32 GiB-sized fake region test (8 M frames) for speed — this runs on the host in seconds.

**Bootable:** yes — code exists but isn't wired in.

### M2 — Bootstrap from the memmap, shadow mode

1. Build the **reservation list** before touching the buddy:
   - kernel image + modules + Multiboot2 info tag region (from the tag addresses),
   - boot stack (linker-script symbol), page tables currently mapped (PML4/PD/PD/PT),
   - any early heap / init RAMdisk,
   - the buddy's own occupancy bitmaps — carve them **first**, from the *end* of the first AVAILABLE region (`base + len - buddy_meta_len`, page-aligned down), so the meta pages are never in any buddy zone.
2. For each memmap entry of type `AVAILABLE` (Multiboot2) / `CONVENTIONAL` (Limine): page-align `base` up, clamp `len` so `base+len` ≤ end of that entry (this automatically handles holes and the >4 GiB issue since `PhysAddr` is `u64`), and `buddy.insert_range()` for each zone the range belongs to. Everything not inserted (ACPI, reserved, bad, framebuffer, MMIO holes) is permanently in-use — no explicit "reserved" bitmap needed for those.
3. **Shadow mode:** `alloc_frame` still uses the old bitmap. Add a debug boot path: for every bitmap alloc, also try the buddy, compare, log `MISMATCH` over serial but keep serving from the bitmap. Run the full M0 boot test; zero mismatches expected because the buddy was seeded from the same memmap minus reservations. (Expect exactly-zero only if your reservation list is complete — a missing reservation shows up here as a mismatch or a corrupted boot, which is the point of this step.)

**Bootable:** yes — allocation behavior is unchanged; buddy is validated at runtime.

### M3 — Cutover for power-of-two requests

1. Add `alloc_pages(order) -> Option<PhysAddr>` backed by the buddy; keep `alloc_frame()` on the bitmap.
2. Migrate callers one at a time, each behind the same `BOOT_OK` gate: DMA buffer allocations (the original motivation), any existing multi-page path. Huge pages come in M5.
3. Keep the two structures consistent: every buddy alloc/free also sets/clears the corresponding run of bits in the *order-0* portion of the master bitmap (loop over 2^order frames — fine, this is the transitional cost), so `is_free` queries and the old scan path stay truthful.
4. Sanity: a boot-time stress that allocates a random order, writes a pattern, frees, reallocates, verifies the pattern is gone (zeroed on alloc in debug) and neighbors intact.

**Bootable:** yes — bitmap still serves everything the buddy doesn't; rollback is a one-line revert of the caller sites.

### M4 — Retire the linear scan

1. `alloc_frame()` becomes `alloc_pages(0)` from the buddy; delete the scan.
2. Keep a slimmed "reserved map" only if some code still asks "is physical page X mine?" — otherwise delete the bitmap entirely.
3. Re-run M0 tests at `-m 4G` and `-m 32G`; measure the M0 benchmark again (expect: alloc-all-frames time drop from O(n²)-ish scan to O(n)).

**Bootable:** yes. This is the last step where the kernel must still boot, and it's a small diff.

### M5 — DMA and huge pages (the actual features)

1. Zone split as designed above; `alloc_dma(order, max_addr)` pulls from the DMA-zone buddy.
2. `alloc_huge_page()` = `alloc_pages(9)`; 1 GiB pages = `alloc_pages(18)` (MAX_ORDER 19 supports it). Map with PSE/huge PD entries; test by mapping two adjacent 2 MiB pages and checking a single PDE covers them.
3. Stress: allocate/free thousands of random orders with the occupancy-invariant checker enabled, in a QEMU boot test, for both zones.

## Testing summary (concrete gates per milestone)

| Gate | How |
|---|---|
| Unit | `cargo test` on host with fake `PhysMem` (M1+): overlap, coalesce, non-power-of-2 regions, exhaustion |
| Boot | `scripts/qemu.sh` asserts `BOOT_OK` on serial, `-no-reboot` so triple faults fail CI (every milestone) |
| Shadow | M2: zero `MISMATCH` lines over serial at `-m 4G` and `-m 32G` |
| Perf | M0 benchmark re-run at M4: report cycles for alloc-all/free-all of 8 M frames; also a 2 MiB-page alloc loop |
| Stress | M3/M5: randomized alloc/free with invariant asserts + pattern checks, run as a boot test |
| Memory sizes | Boot with `-m 512M`, `-m 4G`, `-m 32G` (q35) to exercise small/large memmaps and >4 GiB addressing |

Two gotchas worth encoding now: (1) free memory stays untouched by the bitmaps-only design, so you never clobber early-boot data and pages remain zeroed — if you later switch to intrusive linked lists, you must zero-on-alloc for security and audit every place that assumes fresh pages are zero; (2) if you ever go SMP, the per-order occupancy bitmaps need per-CPU shading or a global lock — design the `Buddy` API with a `&Lock`-shaped boundary now so that's a localized change.

### Answer C

No kernel source exists in `/work` (and I have no file-writing tools in this session), so here is the plan directly. It's written against the architecture you described and is meant to be executable as-is.

---

# Migration plan: bitmap PFA → buddy allocator

## Target design

**Constants.** `PAGE_SHIFT = 12`, `MAX_ORDER = 12` (largest block = 16 MiB). This covers 2 MiB huge pages (order 9) and DMA buffers up to 16 MiB. 1 GiB huge pages (order 18) are handled separately (see M5).

**Data structures** (one instance per zone — see "Zones" below):

```rust
struct Buddy {
    // Singly-linked free list per order. The `next` pointer and a header
    // live *inside* the first 16 bytes of each free block (in-place lists,
    // zero out-of-band metadata).
    free_lists: [*mut u8; MAX_ORDER],
    // 1 bit per 4 KiB frame, same size as today's bitmap (1 MiB at 32 GiB).
    // NEW MEANING: bit set ⇔ this frame is the START of a free block.
    free_bitmap: BitMap,
    stats: [u64; MAX_ORDER],
    total_free_frames: u64,
}

// Header written into a free block by the allocator only:
struct FreeHeader { next: u64, order: u8, magic: u16 } // magic = corruption tripwire
```

The bitmap is retained deliberately: it makes "is the buddy free, and at what order?" an O(1) check, and it doubles as a validation oracle during migration. Buddy of `(addr, order)` is computed arithmetically — `addr ^ (1 << (12 + order))` — no lookup tables.

**Alloc(order):** scan `order..MAX_ORDER` for the first non-empty list; if none, pop from `order+1`, split (push the buddy half onto `free_lists[order]`, clear parent's bitmap bit, set child's bit), repeat until the requested order is reached.

**Free(addr, order):** loop — compute buddy; if buddy is in managed range, its bitmap bit is set, and its header order == this order, unlink it and merge (`addr = min(addr, buddy)`, `order += 1`, clear both children's bits); otherwise break. Push onto `free_lists[order]`, set bitmap bit, bump `total_free_frames`.

**Zones:** at bootstrap, split every free interval at the 4 GiB boundary into **two `Buddy` instances**: `dma32_zone` (frames < 4 GiB) and `high_zone`. `alloc_pages_dma32()` is then just `dma32_zone.alloc()` — no address filtering, no retry loops. Blocks never merge across 4 GiB, which is harmless.

## Bootstrapping from the bootloader memory map

1. **Early boot stays on a bump allocator.** The kernel needs memory (page tables, boot structures) before the buddy exists. Keep the existing bump region; never free it back.
2. Parse the multiboot2/Limine map into usable intervals.
3. Build the **reserved set**: kernel image + modules, initrd, boot info, page tables, framebuffer, ACPI/MP tables, MMIO holes, and the bump arena. Subtract reserved intervals from usable intervals (interval subtraction), and clip everything to a configurable `max_phys` (start with 4 GiB if you want the simplest correct v1; raise later).
4. **Insert each remaining interval** by binary decomposition, page-granular so edges aren't wasted:

```
for order in (0..MAX_ORDER).rev():
    while cur is aligned to block_size(order) and cur + block_size(order) <= end:
        push (cur, order) onto free_lists[order]; set bitmap bit; cur += block_size(order)
```

   This yields maximal blocks and exact coverage with no 2 MiB-alignment waste at interval edges.
5. **Sanity gate before enabling:** `sum(stats) * 2^order == frames claimed by bitmap == usable_frames_after_subtraction`. Mismatch → panic with both numbers printed. Never enable a buddy state you haven't balanced.

## Milestones, in order

**M0 — Freeze the baseline.** Add a QEMU smoke test that boots, runs a known sequence, prints `BOOT OK` + a checksum to serial. Record bitmap-allocator timings at 32 GiB (fill/alloc/free) as the perf baseline. Tag it.

**M1 — The seam.** Introduce:

```rust
trait PhysFrameAllocator {
    fn alloc(&mut self, order: u8) -> Option<PhysAddr>;
    fn free(&mut self, addr: PhysAddr, order: u8);
}
```

Implement `BitmapPfa` (order > 0 → `unreachable!()` for now). Move every call site behind the trait. Behavior identical; kernel boots. This seam is what makes every later step reversible.

**M2 — Buddy core, host-tested.** Implement `Buddy` operating purely on `PhysAddr` values (the only memory it touches is free-block headers, which the allocator itself owns). `cargo test` on the host, no QEMU:
- split/merge table tests for every order 0..11;
- buddy-XOR involution property (`buddy(buddy(x)) == x`);
- alloc-all-then-free-all restores the initial free lists exactly (compare list contents);
- deterministic fuzz (xorshift LCG, ~100k random ops) checking: no two live allocations overlap (track an ownership set), free counts match the bitmap, magic intact on every free, merges only with equal-order buddies.

Kernel still uses the bitmap. Boot unchanged.

**M3 — Wire it up behind a feature flag.** `pfa = buddy` under `feature = "buddy-pfa"`, bitmap otherwise. Land the bootstrap code (map → reserved subtraction → insert) here. In debug builds, run **dual bookkeeping**: every alloc/free also updates the old in-use bitmap, and a checker asserts the two agree after every operation. Boot QEMU with the flag on.

**M4 — Cut over.** Flip the default feature to buddy. Keep the shadow bitmap for one more release cycle of QEMU stress runs, then delete it (the free-block bitmap stays — it's part of the design now, not a migration artifact). Keep `BitmapPfa` in the tree as a test reference until this point.

**M5 — Consumers.**
- DMA: `alloc_pages_dma32(order)` → `dma32_zone`; `alloc_pages(order)` → pick zone by max address.
- Huge pages: `alloc_huge_page()` = order-9 alloc; assert 2 MiB alignment (guaranteed by buddy) and wire the PTE huge-bit mapping path.
- 1 GiB pages: either bump `MAX_ORDER` to 19 (free lists cost nothing extra; only split depth grows) or carve 1 GiB-aligned chunks at bootstrap into a dedicated one-item list. Pick based on whether you actually need them; don't pay the complexity preemptively.

**M6 — Perf + fragmentation validation at 32 GiB.** Re-run the M0 benchmark; add a fragmentation regression (see testing).

## Keeping the kernel bootable at every step

- **Trait seam from M1** means every milestone ends with a compile + QEMU boot gate. Nothing is deleted before its replacement has survived two milestones.
- **Fail fast, always:** any invariant violation (magic mismatch, double free, merge with wrong order, bitmap imbalance) panics with full diagnostics. A kernel that halts loudly is debuggable; silent heap corruption is not.
- **The bitmap is never deleted until M4**, and `BitmapPfa` stays as a reference implementation for host tests.
- **The bump allocator is untouched** until buddy insertion completes and passes the sanity gate; if insertion fails you panic *before* handing out any frame, so there's no half-initialized state to boot into.
- Early-boot memory (page tables, stack) is reserved and never inserted into the buddy, so the transition point has no ownership ambiguity.

## Testing

**Host (`cargo test`, fast gate):** everything in M2 — split/merge tables, XOR property, round-trip list restoration, deterministic fuzz with overlap/consistency invariants. The buddy logic is address-only, so it tests cleanly without hardware.

**QEMU (slow gate, CI greps serial output):**
- *Stress:* random alloc/free of orders 0..9, 10k ops, verified against the shadow bitmap each step → print `BUDDY STRESS OK`.
- *Full cycle:* allocate every frame at order 0 (cap at 4 GiB for test speed), free in reverse order, assert the free lists return to the bootstrap state exactly.
- *Fragmentation regression:* interleave order-0 alloc/free to force worst-case splitting, then request an order-9 block; assert success or a documented failure, and record the result as a regression baseline.
- *DMA32:* assert every `alloc_pages_dma32` result is < 4 GiB.
- *Huge page:* allocate order 9, map it 2 MiB-huge, write/read through the mapping, verify no 4 KiB aliasing.

**Perf:** at 32 GiB, measure (a) bootstrap insertion time, (b) 1000× 2 MiB alloc+free throughput, (c) order-0 alloc throughput — compare against the M0 bitmap baseline. Expect order-0 to go from O(frames) scan to O(MAX_ORDER) list walk, which is the whole point of the migration.

---

The two design decisions worth flagging before you start: (1) keeping a per-frame bitmap as the "free block start" oracle is what makes buddy-merge checks O(1) and gives you a migration-time validator for free; (2) splitting zones at 4 GiB at bootstrap is much simpler than address-filtered allocation for DMA, and costs nothing but lost merges across the boundary.

### Answer D

# Buddy allocator migration plan

The empty `/work` tells me this is a design task, so here is the concrete plan grounded in your numbers. I'll give the math, the data structures, the core operations, the bootstrap, the ordered milestones, and the tests.

## 0. The problem, quantified

- 32 GiB = 2³⁵ bytes = **8,388,608 frames** of 4 KiB (2²³ frames).
- Current bitmap: 2²³ bits = **1 MiB**, linear scan. Worst case finds a free frame after ~8.4 M iterations; for a 1 GiB huge page it must scan *and* verify 262,144 contiguous frames, so it's O(n) per candidate.
- Buddy: **O(MAX_ORDER) = O(18)** per alloc/free, independent of machine size.

`MAX_ORDER` must cover the largest block you want: a 1 GiB huge page = 2¹⁸ frames, so **`MAX_ORDER = 18`** (orders 0..=18, 19 free lists). A 2 MiB huge page is order 9.

## 1. Target data structures

The critical bootstrapping constraint: **the allocator cannot depend on a heap**, so free lists must be intrusive (threaded through the free memory itself) and the only static data is tiny.

```rust
pub const FRAME_SHIFT: usize = 12;          // 4 KiB
pub const MAX_ORDER: usize = 18;            // up to 2^18 frames = 1 GiB
pub const NR_ORDERS: usize = MAX_ORDER + 1; // 0..=18

// Stored in the first 16 bytes of every free block.
#[repr(C)]
struct FreeNode { next: u64, prev: u64 }

// Per-frame state, one byte per physical frame (8 MiB for 32 GiB).
// This table is the source of truth for buddy checks and validation.
const INSIDE:   u8 = 0xFD; // interior frame of a free block
const ALLOC:    u8 = 0xFE; // handed to a caller
const RESERVED: u8 = 0xFF; // kernel image, page tables, framebuffer, ...
// 0x00..=MAX_ORDER => this frame is the START of a free block of that order.

pub struct BuddyAllocator {
    free_heads: [*mut FreeNode; NR_ORDERS], // NULL when empty
    state: &'static mut [u8],               // one byte per frame
    total_frames: usize,
}
```

The 8 MiB `state` table must come from reserved memory (a `static` sized to your max supported RAM, or a region carved out of the memmap) — never from the allocator itself.

**Buddy formula:** for a free block of order `o` starting at frame number `f`, its buddy is `f ^ (1 << o)`. This is valid because order-`o` blocks are always 2^o-aligned, so the XOR flips exactly the bit that distinguishes the two halves. When merging, the new block start is `f & !(1 << o)`.

## 2. Core operations

```rust
impl BuddyAllocator {
    pub fn alloc(&mut self, order: usize) -> Option<u64> {
        let mut o = order;
        // Find the smallest free block >= requested order, then split down.
        while o <= MAX_ORDER {
            if let Some(head) = self.free_heads[o] {
                self.remove(o, head);
                let pfn = head as usize >> FRAME_SHIFT;
                // Split: carve off the upper half back to order o-1, repeat.
                let mut cur = pfn;
                let mut cur_o = o;
                while cur_o > order {
                    cur_o -= 1;
                    let upper = cur + (1 << cur_o);
                    self.state[upper] = cur_o as u8;
                    self.add(cur_o, upper);
                }
                // Mark the returned block ALLOC.
                for i in 0..(1 << order) { self.state[cur + i] = ALLOC; }
                return Some((cur << FRAME_SHIFT) as u64);
            }
            o += 1;
        }
        None // exhausted
    }

    pub fn free(&mut self, addr: u64, order: usize) {
        let mut pfn = (addr >> FRAME_SHIFT) as usize;
        self.state[pfn] = order as u8;
        let mut o = order;
        // Merge upward while the buddy is a free block of the same order.
        while o < MAX_ORDER {
            let buddy = pfn ^ (1 << o);
            if buddy >= self.total_frames { break; }
            if self.state[buddy] != o as u8 { break; } // buddy not a free block of order o
            self.remove(o, buddy);
            pfn &= !(1 << o); // lower address becomes the new block start
            o += 1;
            self.state[pfn] = o as u8;
        }
        self.add(o, pfn);
    }

    fn add(&mut self, order: usize, pfn: usize) {
        let node = (pfn << FRAME_SHIFT) as *mut FreeNode;
        unsafe { (*node).next = self.free_heads[order]; (*node).prev = core::ptr::null_mut(); }
        if !self.free_heads[order].is_null() {
            unsafe { (*self.free_heads[order]).prev = node; }
        }
        self.free_heads[order] = node;
    }
    // remove() is the symmetric unlink.
}
```

`self.state[buddy] == o` is the O(1) "is the buddy a free block of this order?" test — only block *starts* carry their order value, interior frames carry `INSIDE`, so the check is unambiguous.

## 3. Bootstrap from the bootloader memory map

```rust
pub fn init(memmap: &[MemRegion], reserved: &[MemRegion]) -> BuddyAllocator {
    let total = (highest_usable_addr >> FRAME_SHIFT) + 1;
    let mut b = BuddyAllocator { /* zeroed heads, state table from reserved mem */ };
    // 1. Mark everything RESERVED first.
    b.state.iter_mut().for_each(|s| *s = RESERVED);
    // 2. Add every usable region as aligned power-of-two chunks.
    for r in memmap.iter().filter(|r| r.kind == Usable) {
        b.add_region(r.base, r.length);
    }
    // 3. Mark regions the kernel already owns ALLOC so they're never handed out.
    for r in reserved { b.mark_alloc(r.base, r.length); }
    b
}

fn add_region(&mut self, base: u64, len: u64) {
    let mut start = align_up(base, FRAME_SIZE);
    let end = align_down(base + len, FRAME_SIZE);
    while start < end {
        // Largest power-of-two chunk that is aligned to its own size and fits.
        let mut order = MAX_ORDER;
        while order > 0 {
            let size = 1u64 << (order + FRAME_SHIFT);
            if start % size == 0 && start + size <= end { break; }
            order -= 1;
        }
        self.add(order, (start >> FRAME_SHIFT) as usize);
        start += 1u64 << (order + FRAME_SHIFT);
    }
}
```

Key points:
- The greedy "largest aligned power-of-two chunk" loop produces valid aligned free blocks from an arbitrarily fragmented memmap. Order 0 always succeeds because `start` is page-aligned and `start < end`.
- Reserved regions are excluded from usable regions by the memmap, so they're never added to a free list; marking them `RESERVED`/`ALLOC` is belt-and-suspenders for accounting and to catch bugs.
- The `state` table and `free_heads` array live in reserved/BSS memory, not in the pool being managed.

## 4. Migration milestones (each commit boots)

The rule: add buddy *alongside* the bitmap, switch callers one at a time, remove the bitmap last.

| # | Milestone | What changes | Bootable? |
|---|-----------|--------------|-----------|
| **M0** | Test harness + invariants | Add `buddy_selftest()` and a boot hook that builds a buddy pool from the memmap and churns it, then **rebuilds** it to a pristine state. Bitmap remains the sole allocator. | ✅ — no caller touched |
| **M1** | Construct real buddy at boot | Wire `BuddyAllocator::init(memmap)` into boot. Keep it unused. Bitmap still serves everyone. | ✅ — construction can't corrupt callers |
| **M2** | Switch the DMA path | Route the smallest DMA consumer (e.g. one NIC's RX/TX ring, or the block driver's bounce buffer) to `buddy.alloc(order)`. Everything else stays on bitmap. | ✅ — low blast radius |
| **M3** | Switch general page allocation | The main `alloc_frame`/`alloc_pages` API now calls buddy. Keep bitmap compiled in behind a boot-param/feature fallback so you can bisect. **This is where the perf win lands.** | ✅ — fallback for safety |
| **M4** | Huge-page + power-of-two DMA API | Add `alloc_huge_page()` (order 18 / 1 GiB) and `alloc_dma_buffer(size)` (rounds up to an order). Wire the huge-page user. | ✅ |
| **M5** | Remove bitmap + fallback | Delete the bitmap allocator and the fallback flag. | ✅ — final cleanup |

Ordering rationale: the logic is proven in isolation (M0/M1) before any real use (M2), the risky core switch (M3) happens only after a low-risk live use, and the huge-page feature (M4) lands after the core is stable. Each row is a separate bootable commit.

## 5. Testing (concrete)

1. **Boot-time self-test** (`buddy_selftest`, run in M0/M1 against a freshly built pool):
   - Deterministic: alloc all order-0 blocks, free them, assert the count is restored.
   - Split/merge: alloc order 18, free it, assert it merged back into a single order-18 block.
   - Randomized: seeded PRNG, ~100k random alloc/free, assert invariants after every op.
   - Invariants: (a) free blocks are pairwise disjoint; (b) each order-`o` block starts at a 2^o-aligned pfn; (c) for every free block, `f ^ (1<<o)` is either a free block of order `o` or out of range/`RESERVED`; (d) `Σ 2^o·count[o] + allocated + reserved == total_frames`.
   - On failure: panic + print `BUDDY FAIL`.
2. **QEMU integration test**: boot, capture serial, fail the run if `BUDDY FAIL` appears or `BUDDY OK` is absent. Use `qemu-system-x86_64 -no-reboot -serial stdio`; for exit codes use the `isa-debug-exit` device so a test failure makes QEMU exit nonzero in CI.
3. **Reservation test**: after init, allocate the entire pool and assert no returned pfn falls inside a memmap reserved region — catches "handed out the kernel image / page tables / framebuffer."
4. **Fragmentation test**: alloc many order-0 blocks to fragment a region, then request a high order; assert it either succeeds via merge or returns `None` gracefully (no crash, no corruption).
5. **Huge-page integrity**: alloc 1 GiB, write a pattern, free, re-alloc, verify the pattern — catches overlap/misalignment bugs the size of a whole huge page.
6. **DMA test**: allocate via `alloc_dma_buffer`, exercise the driver's real DMA path (QEMU e1000 or a loopback "device" that writes into the buffer), verify contents.
7. **Migration cross-check**: in a debug build during M2/M3, allocate the same request from both bitmap and buddy (with the bitmap pool confined to a disjoint reserved sub-region, e.g. the top 1 GiB) and verify both return valid, non-overlapping, correctly-sized ranges. After the real switch, re-run the full self-test against a rebuilt pool as in M0.

The perf claim to verify in M3: bitmap worst-case scan is ~8.4 M iterations per frame and O(n) per huge-page candidate; buddy is ~18 steps per op regardless of RAM size.
