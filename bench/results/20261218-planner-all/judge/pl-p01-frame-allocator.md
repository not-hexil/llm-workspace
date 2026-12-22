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

This plan outlines the migration from a bitmap-based allocator to a Buddy Allocator, focusing on maintaining kernel stability during the transition.

### 1. Data Structures

To support efficient splitting and merging, the allocator requires both a way to track free blocks and a way to track the state of every physical frame.

#### A. The `Page` Array (Metadata)
Instead of a bitmap, maintain a contiguous array of `Page` structures, where each entry corresponds to one 4 KiB frame. This allows $O(1)$ lookup of a frame's status.
```rust
#[repr(C)]
pub struct Page {
    /// The order of the block this page belongs to. 
    /// If the page is part of a larger block, this is the block's order.
    pub order: u8,
    /// Bitflags: 0: IsFree, 1: IsReserved, 2: IsDMA, etc.
    pub flags: u8,
}
```
*For 32 GiB RAM ($2^{23}$ frames), a 2-byte `Page` struct requires 16 MiB of contiguous memory.*

#### B. The Buddy Allocator Core
```rust
struct FreeBlock {
    next: Option<*mut FreeBlock>,
}

pub struct BuddyAllocator {
    /// Array of heads for the free lists. 
    /// free_lists[i] is the head of the list for blocks of size 2^i pages.
    free_lists: [Option<*mut FreeBlock>; MAX_ORDER + 1],
    /// Reference to the Page metadata array.
    pages: &'static mut [Page],
    /// Total number of frames managed.
    num_frames: usize,
}
```

---

### 2. Implementation Milestones

#### Milestone 1: Pure Logic (Unit Testing Phase)
Implement the `BuddyAllocator` logic using a "Mock Heap." 
- Create a trait `PhysicalMemoryManager` that `BuddyAllocator` implements.
- Implement a `MockAllocator` that uses a large `static mut [u8]` array to simulate RAM.
- **Goal**: Verify `split` (allocating a large block by breaking it into smaller ones) and `merge` (coalescing buddies on `free`) work correctly without actual hardware.

#### Milestone 2: Metadata & Memory Management
- Implement the `Page` array allocation logic.
- Integrate the `Page` array into the `BuddyAllocator` struct.
- Ensure `order` and `flags` are correctly updated during `split` and `merge` operations.

#### Milestone 3: The Hybrid Bootstrapping (The "Safe" Switch)
To keep the kernel bootable, do not replace the bitmap allocator immediately. Instead, use it as a "bootstrap" allocator.
1. **Boot**: Kernel starts with `BitmapAllocator` active.
2. **Metadata Allocation**: Use `BitmapAllocator` to find a large enough contiguous chunk of memory to hold the `Page` array.
3. **Buddy Initialization**: 
   - Initialize the `BuddyAllocator` structure.
   - Iterate through the bootloader's memory map. 
   - For every "usable" memory region, calculate the largest possible $2^k$ blocks that fit.
   - Use `BitmapAllocator` to "reserve" these regions so they aren't double-allocated.
   - Add these $2^k$ blocks to the `BuddyAllocator` free lists.
4. **The Handover**: Once the `BuddyAllocator` is fully populated, swap the global `PHYSICAL_ALLOCATOR` pointer from the `BitmapAllocator` to the `BuddyAllocator`.

#### Milestone 4: Multi-Page & Huge Page API
- Implement `alloc_pages(order: u8) -> *mut Page`.
- Implement `alloc_huge_page()` (e.g., order 9 for 2 MiB pages).
- Ensure all allocations are aligned to the block size.

---

### 3. Bootstrapping from Memory Map

The bootloader (UEFI or Multiboot2) provides a list of memory regions (Start, Length, Type).

1. **Parse Map**: Iterate through the map. Ignore `RESERVED` or `ACPI` regions.
2. **Fragment Decomposition**: A single region of $15$ MiB cannot be one block. You must decompose it into powers of two:
   - $15 \text{ MiB} = 8 \text{ MiB} + 4 \text{ MiB} + 2 \text{ MiB} + 1 \text{ MiB}$.
3. **Registration**: For each decomposed block:
   - Calculate its physical address.
   - Mark its corresponding `Page` entries in the `Page` array as `IsFree = true` and set `order = k`.
   - Insert the block into `free_lists[k]`.

---

### 4. Testing Strategy

#### A. Deterministic Unit Tests
- **Buddy Property Test**: Allocate a block of order $K$, then free it. Immediately attempt to allocate a block of order $K+1$. If merging failed, the $K+1$ allocation will fail.
- **Boundary Test**: Allocate the maximum possible order allowed by the total RAM size.

#### B. Stress/Fragmentation Tests (In-Kernel)
- **The "Swiss Cheese" Test**:
  1. Allocate $1000$ pages of order 0.
  2. Free every even-indexed page (0, 2, 4...).
  3. Attempt to allocate a single block of order 1. It should fail (or succeed depending on implementation, but it tests if buddies are correctly identified).
  4. Attempt to allocate a large order block. This confirms if the allocator is recovering from fragmentation.
- **Randomized Workload**: A loop that randomly performs `alloc(order)` and `free(ptr, order)` for $10,000$ iterations.

#### C. QEMU/Hardware Verification
- Use QEMU with a specific memory size (e.g., `-m 4G`) and verify the kernel correctly identifies the total frame count and manages the memory map without overlapping with BIOS/reserved regions.

### Answer C

There's no existing repo in `/work`, so this is a pure planning deliverable. Below is a concrete migration plan tailored to a hobby x86_64 Rust kernel currently on a bitmap (1 bit / 4 KiB frame, linear scan) allocator.

---

# Buddy Allocator Migration Plan

## 0. Pre-flight assumptions (verify against current code)

Confirm these before writing code — they fix every design decision below:

- **Page size = 4 KiB** (physical page = `PAGE_SIZE = 4096`). Buddy blocks are powers of two pages.
- **Physical page table** already exists (you must walk/phys-map a new allocator anyway). If you're using identity-mapped physical space, note the kernel is likely using a 4-level (PML4) table → max 512 GiB linear, fine for 32 GiB.
- **Bootloader**: assume E820 or GRUB multiboot2 `memory_map` entry → `(addr: u64, len: u64, type: u64)`. If multiboot2, grab the tag via tag struct; if legacy E820 BIOS, read through the kernel stack. I'll code to the multiboot2 `MemoryMap` iterator, which is what multiboot2/GRUB gives.
- **Concurrency**: assume `spinlock`-based or no locking on the allocator now. Buddy allocator needs a lock around free-list ops.

---

## 1. Data structures

### 1.1 Block model

A free block at order `k` covers `2^k` consecutive pages. The **buddy** of a block whose first page number is `base` at order `k` is `base XOR (2^k - 1)`. Two buddies combine into order `k+1` iff both are free.

```rust
pub const PAGE_SIZE: u64 = 4096;
pub const ORDER_MAX: u8 = 10; // 2^10 * 4KiB = 4 MiB blocks; tune to fit RAM

pub struct BuddyAllocator {
    // freelists[order] -> linked list of free blocks (single linked, push/pop at head).
    // Each free block stores the next block's page number in its first page's word
    // (in-place intrusive list) to avoid a separate struct array.
    freelists: [AtomicU64; ORDER_MAX as usize + 1],
    // allocated bitmap: one bit per 4KiB page within a block, indexed per block.
    // Simpler: track allocation via a page-flags/heap of a small metadata array.
    free_pages: u64, // total free 4KiB pages, for stats/testing
}
```

**Intrusive free list (chosen to avoid a giant metadata array):** the first 8 bytes of each free block's first page hold the next free block's physical address; the last free block holds 0. This gives O(1) alloc/free per order with zero extra memory. The kernel's physical page tables already occupy their pages; the buddy allocator only manages *free* regions, so clobbering a free page's head word is correct.

### 1.2 Allocation record

For huge pages / DMA, the kernel needs to know, per allocated block: order, base page frame, and to reverse-map on free. Store a small slab of metadata keyed by order:

```rust
struct AllocInfo { page: u64, order: u8 } // stored in a metadata slab
```

### 1.3 Huge pages (optional 2 MiB / 1 GiB)

Keep the buddy allocator managing 4 KiB pages only. Add a thin **`HugePageAllocator` layer** on top that consumes order-9 (2 MiB) or order-10 (1 GiB) buddy blocks and programs PML4/PDPT/PD with `PRESENT|RW|HUGE` flags. Do **not** fold huge pages into the buddy core — keeps the core simple and bootable.

---

## 2. Bootstrap from the bootloader memory map

Build the allocator from **usable** regions only (E820 type 1/2 or multiboot2 type 1/2, i.e. "usable"/"available"). Reserved, NaN, ACPI, and the kernel-image regions are excluded.

```rust
impl BuddyAllocator {
    pub fn new(memory_map: &[MemoryMapEntry]) -> Self {
        let mut a = Self { freelists: [0; ORDER_MAX as usize + 1], free_pages: 0 };
        for e in memory_map.iter().filter(|e| e.type_ == USABLE) {
            a.add_region(e.addr, e.len);
        }
        a
    }

    fn add_region(&mut self, mut addr: u64, mut len: u64) {
        // page-align
        addr = addr.align_up(PAGE_SIZE);
        len -= (addr - orig_addr);
        len = (len / PAGE_SIZE).truncate() * PAGE_SIZE;
        // split the region into maximal buddy blocks from the largest order down
        let mut end = addr + len;
        let mut cur = addr;
        while cur < end {
            let pages = (end - cur) / PAGE_SIZE;
            let order = largest_order_pow2(pages); // e.g. 6 pages -> order 2 (4 pages)
            self.split_from(cur, order);           // push block, then recurse remainder
            cur += 1 << order;
        }
    }
}
```

`split_from` pushes the order-`order` block onto `freelists[order]`, then if there's a remainder `(end - cur_new)` that is itself a power-of-two-aligned block, recurse. This fills the largest-order lists first, so the allocator starts with big blocks and splits on demand — exactly matching buddy semantics.

Edge cases to handle explicitly:
- Reserve a small **allocator-internals region** (the `freelists` array + metadata slab) — put it in a dedicated reserved region you mark used *before* adding regions so the buddy never hands it out.
- Exclude the page-table region and any region the kernel already uses (mark used).

---

## 3. Milestones in order (bootable at every step)

The invariant: **each milestone compiles and boots the kernel before you proceed.** Introduce the buddy allocator behind a trait/`extern "C"` boundary and keep the old allocator as a fallback until the last milestone.

**M1 — Scaffolding & boot probe (kernel stays bootable)**
Add `pub mod buddy;` with a stub `BuddyAllocator::new()` that builds freelists from the memory map and does nothing else. Add a kernel log call `boot_print!("buddy: N free orders, {} KiB free", ...)`. **Goal:** prove you can read the memory map and walk it at runtime. No allocation yet.

**M2 — Free-list inspection via panic backtrace**
Implement `split_from` and free-list push. Add a kernel function `buddy_debug_dump()` reachable from the panic handler. **Goal:** boot, then trigger a panic and print the free-list contents — confirms correct region parsing and block splitting.

**M3 — Core alloc/free on single orders (order 0)**
Implement `alloc(order)` = pop head of `freelists[order]`; `free(page, order)` = push back. No coalescing yet. **Bootable goal:** allocate and free 4 KiB pages repeatedly until a panic prints leaks.

**M4 — Splitting on oversized alloc**
`alloc(order)` where `order > current highest non-empty list` walks down, splitting larger blocks (clearing the intrusive next-pointer, splitting remainder into smaller free blocks). **Bootable goal:** boot, run a workload that allocates 4 MiB (order 10) from a 32 GiB map.

**M5 — Coalescing (buddy combine) on free**
`free(page, order)`: while `order < ORDER_MAX` and buddy is free, unlink buddy, bump order, repeat. **Bootable goal:** allocate/free in tight loops, assert via debug dump that large blocks reassemble (no fragmentation drift).

**M6 — Thread-safety / locking**
Wrap `freelists` access in a `Spinlock<BuddyInner>`. **Bootable goal:** multi-core secondary CPU init also allocates from the buddy — confirm no corruption via stress test.

**M7 — Swap the active allocator behind a trait**
```rust
pub trait FrameAllocator {
    fn alloc_pages(&mut self, order: u8) -> Option<PhysicalAddress>;
    fn free_pages(&mut self, pa: PhysicalAddress, order: u8);
}
pub enum GlobalAllocator { Buddy(BuddyAllocator), Bitmap(BitmapAllocator) }
```
Keep the bitmap allocator alive in the enum. Boot with buddy first (or a kernel cmdline `allocator=buddy|bitmap`). **Bootable goal:** boot twice, once per backend, identical behavior.

**M8 — Route the existing bitmap users through the trait**
Replace the old `alloc_frame()` call sites with `GlobalAllocator::alloc_pages(0)`. Keep bitmap as fallback so any regression falls back to the known-good path.

**M9 — Huge page layer (DMA/huge pages)**
Implement `HugePageAllocator` consuming order-9/10 blocks, program HUGE page-table flags. Provide `alloc_dma(order, align)` that also excludes non-DMA-writable regions from the memory map. **Bootable goal:** map a 2 MiB DMA buffer with HUGE flag and read/write through it.

**M10 — Drop the bitmap allocator**
Remove `BitmapAllocator` and the bitmap module. Final state.

---

## 4. Keeping the kernel bootable at every step

- **Dual allocator + runtime switch** (M7): the single most important safety net. A kernel cmdline flag `allocator=` lets you roll back without recompiling-then-rebooting twice.
- **Deterministic seed for testing**: allow an env/cmdline to feed a fixed memory map so tests are reproducible.
- **Panic-handler integration**: the panic handler must NOT call into a half-initialized allocator. Guard every allocator call with `is_init()`; before init, fall back to a trivial no-op or the bitmap path.
- **Never allocate before the buddy is fully built**: build the entire allocator in `new()` from the memory map, *before* installing it as the global allocator, so the panic handler and early boot can't trigger a split on a half-built structure.
- **Preserve the existing panic backtrace / serial output** across milestones so you always have a debug channel.

---

## 5. Testing

Layer from cheapest to most valuable:

**A. In-kernel unit tests (run before full boot, via a test harness or a panic-dump readout)**
- `test_split_from`: build from a synthetic map, assert `freelists` hold the expected block sizes and total free pages == sum of usable regions.
- `test_buddy_pairing`: for every base/order, assert `buddy(base, order)` formula and that freeing two buddies yields one larger block.
- `test_split_down`: allocate an order-10 block; assert the resulting order-9,8,…,0 free-list contents match the canonical split.
- `test_no_leak`: alloc/free 100k random orders in a loop, then assert every block reassembled to the original top-level blocks (free_pages returns to initial, all freelists consistent).

**B. Property / fuzz test**
- Random alloc/free sequence; after each op, maintain an independent *shadow bitmap* allocator that records exactly which pages are free, and assert the buddy's free-page bookkeeping matches the shadow. This is the strongest correctness check — a buddy allocator is easy to get subtly wrong, and a shadow bitmap is a trivial reference.

**C. Integration under real hardware / QEMU**
- Boot with `allocator=buddy` and run a DMA buffer allocation + HUGE page mapping through the actual page-table code.
- Multi-core: bring up secondary APs (if supported) that each allocate.
- Compare against `allocator=bitmap` — identical functional behavior, then measure: boot time, alloc latency for large orders, fragmentation (free_pages vs. allocatable-after-stress).

**D. Performance regression gate**
- Add a benchmark that allocates 100k blocks of increasing order and time it. On 32 GiB, the old linear scan should be measurably slower; the buddy split/free should be O(1)/O(log n). Commit the numbers.

**E. QEMU-only fuzzer** — optional, high value: run the kernel under `qemu-system-x86_64 -d guest_errors,into` with randomized allocation workloads and watch for page-table / assertion failures.

---

## Order-of-operations summary

```
M1 map-parse     → M2 debug dump  → M3 order-0 alloc/free
   → M4 split       → M5 coalesce    → M6 locking
   → M7 trait + dual allocator        → M8 route existing users
   → M9 huge/DMA        → M10 drop bitmap
```

Every M boots the kernel. M7/M8 are the risk boundary — that's where you rely on the runtime switch and the shadow-bitmap test to catch bugs before fully committing.

Want me to scaffold the actual `src/allocator/buddy.rs` (M1–M5) as a working first commit? I can generate it against your multiboot memory-map type if you paste that struct.

### Answer D

This plan outlines the migration from a bitmap allocator to a buddy allocator, focusing on minimizing risk and ensuring the kernel remains bootable throughout the transition.

### 1. Data Structures

To avoid consuming extra physical memory for metadata, the buddy allocator will store its "free list" pointers directly within the free physical pages themselves.

```rust
/// Represents a single node in the free list.
/// Stored at the start of every free physical page.
#[repr(C)]
struct FreeBlock {
    next: Option<PhysAddr>,
}

/// The Buddy Allocator structure.
pub struct BuddyAllocator {
    /// Array of free lists. free_lists[i] holds blocks of size 2^i pages.
    /// MAX_ORDER should be high enough to support huge pages (e.g., 18 for 2^17 * 4KiB = 512MiB).
    free_lists: [Option<PhysAddr>; MAX_ORDER],
    // Optional: total_free_pages to track memory pressure.
    total_free_pages: usize,
}
```

### 2. Migration Milestones

#### Milestone 1: Pure Logic Implementation (Unit Testable)
Implement the `BuddyAllocator` as a standalone component that operates on a provided range of memory. 
*   **Goal:** Implement `alloc(order)` and `free(addr, order)` without any global state.
*   **Constraint:** The allocator must not use the kernel's heap (as the heap relies on the allocator). It must only manipulate the physical addresses it is given.
*   **Verification:** Comprehensive unit tests using a `static mut` buffer as "fake physical memory".

#### Milestone 2: The Hybrid Phase (The "Safety Net")
To ensure the kernel remains bootable, do not replace the bitmap allocator yet. Instead, wrap both.
1.  **Implementation:** Modify the `PhysicalMemoryManager` (PMM) to hold both the `BitmapAllocator` and the `BuddyAllocator`.
2.  **Initialization:**
    *   Bootloader provides memory map.
    *   The `BitmapAllocator` is initialized first using the memory map.
    *   The `BuddyAllocator` is then initialized by requesting large, contiguous chunks of memory from the `BitmapAllocator`.
3.  **Execution:** During this phase, the kernel still uses the `BitmapAllocator` for all standard `alloc_frame()` calls. The `BuddyAllocator` is only exposed via a new `alloc_pages(order)` interface.
*   **Benefit:** If the buddy logic is buggy, the kernel's core (which uses the bitmap) still works.

#### Milestone 3: The Switchover
Once `alloc_pages(order)` is proven stable via stress testing in Milestone 2, perform the swap.
1.  **Implementation:** Change the `PMM` so that `alloc_frame()` (order 0) simply calls `alloc_pages(0)`.
2.  **Initialization:** The `BuddyAllocator` now consumes the memory map directly from the bootloader, bypassing the bitmap entirely.
3.  **Deprecation:** Remove the `BitmapAllocator` code.

#### Milestone 4: Subsystem Integration
Update kernel components to utilize the new capability:
*   **Page Table Manager:** Use higher orders for huge page mapping.
*   **DMA Driver:** Request contiguous blocks for ring buffers.
*   **Kernel Heap:** If the heap is page-based, it can now request larger chunks to reduce fragmentation.

### 3. Bootstrapping from Memory Map

The bootloader (e.g., UEFI) provides a list of `MemoryDescriptor` entries.

1.  **Filter:** Iterate through the map and collect all regions marked `Available`.
2.  **Alignment & Chunking:** For each `Available` region:
    *   Start at the highest possible power-of-two size that fits within the region and is aligned to its own size.
    *   Add this block to the corresponding `free_lists[order]`.
    *   Subtract the block size from the region's remaining size and repeat until the region is exhausted.
3.  **Edge Case:** If a region is $13\text{ KiB}$, you might get one $8\text{ KiB}$ block (order 1) and one $4\text{ KiB}$ block (order 0), leaving $1\text{ KiB}$ unused. This is expected.

### 4. Testing Strategy

#### A. Property-Based Testing (The most critical)
Use a tool like `proptest` to run thousands of randomized sequences of:
*   `alloc(order)`
*   `free(addr, order)`
*   **Invariants to check:**
    *   **Alignment:** Every `addr` returned by `alloc(order)` must be aligned to $2^{order} \times 4096$.
    *   **No Overlap:** No two allocated blocks overlap in physical address space.
    *   **Conservation of Mass:** $\text{Total Pages} = \text{Allocated Pages} + \text{Free Pages in all lists}$.
    *   **Coalescing:** If I allocate two adjacent blocks of `order i`, I must be able to free them and find a single block of `order i+1` available.

#### B. Integration Testing
1.  **QEMU Stress Test:** Create a specialized kernel test entry point that:
    *   Allocates various orders of pages in a tight loop.
    *   Randomly frees them.
    *   Checks for memory corruption by writing "magic values" to the pages and verifying them before freeing.
2.  **Huge Page Validation:** Specifically test allocating order-9 (2MB) or order-18 (512MB) pages to ensure the buddy logic handles large-scale coalescing correctly.

### Answer E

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

### Answer F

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

### Answer G

No existing repo here — `/work` is empty — so I'll deliver this as a concrete migration plan against the system you described (x86_64, Rust, 4 KiB frames → 2²⁴ frames on 32 GiB, bitmap + linear scan, needs contiguous DMA + huge pages).

---

# Buddy Allocator Migration Plan

## 0. Design targets derived from your constraints

- **Address space:** 32 GiB / 4 KiB = **2²⁴ frames**. Order field ranges `0..=20` (2²⁰ = 1 MiB blocks). Orders `21..` would exceed RAM and can be disallowed.
- **Free-list storage:** one doubly-linked list per order (0..=20). Node = `{ prev, next, paddr }` packed into a single u64 (page-aligned → store index into a node table, or embed pointers since physical addrs are ≤ 32 GiB fit in u32 with alignment padding). Keep it pointer-free where possible so it survives early boot before we have allocators.
- **Bookkeeping per block:** we need order + in-use flag. Options ranked:
  1. **Magic + order in the page metadata** (a small `PageInfo` array, 4 bytes/order, 4 bytes flags) — simplest, O(1) buddy check via `paddr XOR (1<<order)` alignment math.
  2. **Encode in free-node union** — save memory but complicate in-use detection.
- I recommend **(1)**: a flat `PageInfo[2^24]` of `u32` (16 MiB) *or* better, a packed representation using the free lists for free pages and a separate in-use flag for allocated ones. For a hobby kernel, the 16 MiB `PageInfo` array is fine and dramatically simpler to reason about.

Buddy rule: block of `order` at physical address `p` is aligned to `2^(order*12)` bytes (order 0 → 4 KiB align). Its buddy is `p XOR (1 << (order*12))`. Two buddies merge iff both are free at the same order.

---

## 1. Milestones (in order, each bootable)

### M0 — Freeze the current allocator behind a trait
Introduce the abstraction the rest of the kernel already routes through.

```rust
pub trait FrameAllocator {
    fn alloc_pages(&mut self, order: u8) -> Option<PhysFrame>;
    fn free_pages(&mut self, frame: PhysFrame, order: u8);
    fn usable_ranges(&self) -> &[PhysAddrRegion];
}
```
- Add `BuddyAllocator` as a second impl; kernel code calls the trait, never the concrete type.
- **Bootable checkpoint:** zero behavior change. Still using bitmap. Add a kernel boot flag `--allocator=buddy` (or env) to select.

### M1 — Bootstrappable free lists + order math (unit-testable, no real memory yet)
- Implement `BuddyAllocator` data structures in an isolated module.
- Add `BuddyAllocator::new(available: &[PhysAddrRegion])` that:
  1. Aligns each region start down and end up to 4 KiB.
  2. Splits the largest available block down to order 0, pushing every split child onto the order's free list.
  3. Records order/page metadata for touched pages.
- **Bootable checkpoint:** run this on a **tiny synthetic heap** (a static scratch buffer) inside the current kernel using the *existing* bitmap allocator for the scratch. i.e. `let b = BuddyAllocator::new(std::alloc::System.alloc(...))`. Prove allocation/free on the fake region without touching real RAM.

### M2 — Wire to the real memory map (still falls back to bitmap)
- Replace the fake-heap region with the bootloader-provided usable regions (EFI memory map / multiboot info / your E820 parser output).
- **Do NOT free the kernel/loader/stack regions** — reserve them via exclusion mask before building lists (see §2).
- Add a **boot-time switch**: default to `BuddyAllocator`, but keep a `#[cfg]` / boot flag to drop back to `BitmapAllocator` if buddy init fails (e.g. a sanity check: total free matches map).
- **Bootable checkpoint:** kernel boots into userspace/your shell with buddy allocator live, doing a few alloc/free on real RAM and printing a freedump.

### M3 — Correctness hardening (the dangerous part)
- **Double-free guard:** reject freeing a page that isn't on a free list (check metadata free flag → panic with paddr + backtrace).
- **Buddy-merge invariant checks** behind a `#[cfg(debug_assertions)]` `assert_valid()` that walks all free lists and verifies each free block's buddy relationship.
- **Poison freed pages** with a canary pattern and verify on alloc to catch use-after-free in early drivers.
- **Bootable checkpoint:** boot with `buddy.check_on_every_alloc_free=on`, stress free/alloc churn, ensure it still boots and the invariant checker never trips.

### M4 — Contiguous DMA allocations (the reason for this migration)
- Add `alloc_contiguous(order) -> Option<PhysFrame>`:
  - Strategy: scan order-`order` free list; for each candidate, check if its buddy chain of *physical neighbors* all exist. Simplest correct approach: **linear scan across orders** — to get `2^k` contiguous, find `k` consecutive free order-0 frames, then coalesce them on the fly (buddy's contiguous mode).
  - Cleaner approach: a separate `contiguous` scan that looks for `2^order` aligned run of free order-0 frames. Because buddy lists are per-order, the robust method is: keep a **bitmap of used order-0 frames** (cheap: 2²⁴ bits = 512 KiB) as the source of truth for contiguity, and allocate by finding a zero-run of the right length, marking them, then grouping into buddy blocks to return.
  - **Key subtlety:** a contiguous DMA allocation may not be a single aligned buddy block. Return a `PhysFrame` whose order is the largest power-of-two that fits at the *start*, and keep the remainder as free (or a "fragmented" allocation you track). Document which you do. I recommend **allocating an aligned buddy block and using only the prefix** (wastes ≤ half a block but keeps invariants trivial), with a note that DMA requires a *physical* contiguous range so we must verify the returned block is physically contiguous (buddy blocks at a given order ARE physically contiguous by construction — that's the whole point).
- **Bootable checkpoint:** allocate a real DMA buffer (e.g. a VGA/pit/early serial helper) via the contiguous path and read it back.

### M5 — Huge pages
- Map order-≥9 (2 MiB+) buddy blocks directly into the page tables with **huge page flags** (PSE bit / bit 7 in the PDE) instead of splitting them.
- `huge_pages: alloc_order_then_map(order)` → returns `PhysFrame` + a flag; page-table installer sets the huge bit and maps `2^(order*12)` bytes in one entry.
- Keep a `huge_allocations` set so `free_pages` can clear the huge bit and demap the whole range in one walk.
- **Bootable checkpoint:** allocate a 1 MiB (order-9 via two 2 MiB-ish, or a 2 MiB order-8) buffer mapped with the huge bit, write/read through it, and confirm the page table entry shows the huge flag.

### M6 — Defragmentation / shrink + metrics
- `release_and_coalesce()`: a pass that walks free lists trying to merge buddies that are now both free (mostly handled lazily on free, but DMA/fragmentation can leave unmerged blocks).
- Export counters: fragmentation index, frees/allocs, peak order allocated, merge count.
- **Bootable checkpoint:** run a long-lived stress loop; confirm fragmentation stays bounded and boot still succeeds.

---

## 2. Bootstrap from the bootloader memory map

Input you already have: a list of usable/reserved physical regions. Steps:

1. **Parse & sort** regions by start addr. Merge adjacent usable regions.
2. **Reserve exclusions** before listing:
   - Kernel image (load address → load address + size), BSS, bootstrap stack, initial page tables, any device-mapped or reserved MMIO the map marks reserved.
   - Compute these from linker symbols (`__kernel_start`, `__bss_start`, `__bss_end`, `__stack_top`).
3. **Sanity:** sum of reserved + usable should equal map total; assert no reserved region overlaps a usable region we intend to hand out.
4. **Build lists:** for each usable region `[start, end)` (already 4 KiB aligned in/out):
   - Find max order `o` such that `2^(o*12) <= region_size` and block fits alignment.
   - Repeatedly: if current block at `cur` of order `o` doesn't fit region, split; push min-order children to free lists; advance. Standard "split largest, push remainder."
   - Mark metadata (order + free=1) for every touched page.
5. **Seed order-0 free list** fully so that both the buddy allocator *and* the order-0 contiguity bitmap see a correct picture.
6. **Cross-check against the old bitmap:** in a `#[cfg(buddy_dev)]` build, after building buddy lists, assert that every page marked free in buddy is also free in the bitmap and vice-versa. This is your strongest boot-time correctness gate for M2.

Pseudo (build lists):
```
fn build(&mut self, regions: &[Region]) {
    for r in regions {
        let mut cur = r.align_down_4k();
        let end = r.align_up_4k();
        while cur + BLOCK <= end {
            let max_o = max_order_fitting(cur, end);
            let mut o = max_o;
            loop {
                let child = BLOCK_SIZE[o];
                if cur + child <= end && o > 0 {
                    // split: push lower half (or upper) as free
                    self.push_free(cur + child, o - 1); // remainder
                    o -= 1;
                } else {
                    self.push_free(cur, o);
                    self.mark_free(cur, o);
                    cur += BLOCK_SIZE[o];
                    break;
                }
            }
        }
    }
    self.build_order_bitmap();
}
```

---

## 3. Keeping the kernel bootable at every step

- **One entry point, swappable impl:** `Kernel::allocator` holds a boxed trait object; a boot flag selects buddy vs bitmap. Never inline concrete types in drivers.
- **No external allocator before buddy:** buddy must be built from **zero allocations** — it's seeded directly into static arrays (`PageInfo`, free-list heads, node table). Everything it needs is `static mut`/`Locked` behind your existing spinlock. If it needs a temporary scratch buffer, allocate it *before* swapping in buddy, or reserve a static region.
- **Deterministic failover:** if `BuddyAllocator::new` returns an error (bad map, invariant fail), log and fall back to the bitmap; kernel still boots. This makes M2/M3 safe to run on real hardware nightly.
- **Deterministic ordering:** build buddy allocator fully and validate *before* the global allocator is switched. The switch is one function call: `set_global_allocator(&BUDDY)`.
- **Preserve free lists for the fallback path:** don't destroy the bitmap while testing buddy — keep both resident (bitmap is tiny-ish; a 2²⁴-bit bitmap is 512 KiB, acceptable).
- **Backtrace on panic:** ensure panic hook prints frame ptr + symbolized addr so buddy double-free panics are debuggable on serial.
- **Per-milestone boot gate:** each M must `cargo build` and boot in QEMU to the shell. No milestone ships without a successful boot.

---

## 4. Testing

**Layer 1 — Unit (host, no kernel):**
- Free-list/order math, split, buddy merge, coalesce.
- Exhaustive small-heap tests: repeatedly `alloc(0)` one frame, `free`, verify lists unchanged; alloc all frames of an N-frame region, free in various orders, assert full re-merge to original.
- Edge cases: region size not a power of two; region smaller than 4 KiB; allocation requesting order beyond max (returns None, doesn't panic); double free (panics); free unaligned addr (panics); free of reserved page (panics).

**Layer 2 — In-kernel property tests (bootable):**
- `assert_total_free_invariant()`: after any alloc/free, `allocated_bytes + freed_bytes == usable_total` (track allocated via a counter / metadata).
- Invariant checker walks all 21 free lists each op under `debug_assertions`.
- Deterministic pseudo-random alloc/free sequence with a seeded RNG; at the end, free everything and assert the whole region coalesces back to one order-max block.

**Layer 3 — Contiguity / DMA:**
- Alloc a contiguous order-`k`, verify `phys_addr` alignment to `2^(k*12)` and that all frames are contiguous, write a known pattern to every byte, read back.
- Stress: alloc/free alternating DMA buffers of random orders, then a final large DMA buffer must succeed (proves no permanent fragmentation).

**Layer 4 — Huge pages:**
- After mapping a huge block, walk the page tables and assert bit 7 (PS) is set for the relevant PDE/PTE, and that the mapping covers the full size in one entry.

**Layer 5 — Integration / fuzz:**
- **QEMU + `bootctl`/serial logs:** boot each milestone; print `buddy.stats` command output.
- **Reboot stress:** reboot N times in a CI script, each time run a random alloc workload, ensure no panic and invariant holds.
- **Fuzz the free path:** feed sequences of random `(addr, order)` free requests (some invalid) and assert the allocator never corrupts — panics on invalid input are the *expected* correct behavior, list corruption is the bug.
- **Differential test vs. bitmap:** implement both, run the same randomized workload against both, assert they produce identical free-page sets. This is your strongest regression guard during migration.
- **Optional:** QEMU `debugfs`/`panic=panic` and, later, a `kvm` run; for extra rigor, run under `bochs`/`qemu -d int,cpu_reset` or add a `checkinvariants` syscall.

---

## Suggested ordering of effort & the critical path

The risky, make-or-break work is **M2 bootstrap + M3 correctness**. Prioritize:
1. M0 (abstraction) → unblocks everything.
2. M1 (unit-testable core) → de-risks the math offline.
3. **M2 + M3 together** (wire-in + failover + invariant checker) — this is where buddy allocators usually bite you; ship them as one bootable step.
4. M4 (DMA contiguity) → your primary motivation.
5. M5 (huge pages) → performance win, lowest risk.
6. M6 (defrag/metrics).

If you want, I can expand any single milestone into concrete Rust code (e.g. the `build`/merge routines with the exact `PageInfo` layout and free-list node encoding), or draft the QEMU/CI boot script.

### Answer H

No file-creation tool is available in this environment (only read/grep/find/ls), so the plan itself is the deliverable. Here it is, in full.

---

# Bitmap → Buddy Allocator Migration: Concrete Plan

**Assumptions** (stated because no source exists in `/work`): a `no_std` Rust hobby kernel, 4 KiB frames, single-CPU or simple critical-section protection, Limine-style bootloader handing out a memory map, QEMU for testing, 32 GiB target machines. Replace these with your real names/symbols when coding.

---

## 1. Target design (data structures)

**Orders.** Order 0 = 1 frame (4 KiB), …, order 9 = 2 MiB huge page (512 frames). **Cap `MAX_ORDER = 10` (4 MiB)**: covers 2 MiB huge pages + DMA buffers up to 4 MiB. 1 GiB pages (order 18) are deliberately out of scope — buddy fragmentation and metadata cost don't pay off there yet; add a separate 1 GiB path later if you need it.

**Frame indexing.** Global frame index = physical address / 4096, `u32` (2²³ frames = 32 GiB; fits in u32 with room to spare). All blocks are aligned to `2^order × 4 KiB` — the buddy invariant guarantees this automatically.

**Global state (static BSS — see §3):**

```rust
struct Buddy {
    zones: [Zone; 16],          // contiguous usable regions (realistically ≤ 4); mask field for count
    free_lists: Per-zone/order intrusive doubly-linked free lists,  // [ZoneIdx][Order]: list heads
    free_bitmap: [u64],         // one bit per block per order, globally indexed block index = frame >> order; ~2 MiB at 32 GiB
    order_map: [u8; MAX_FRAMES],// one byte per frame: log2(order) of the block owning the frame, FRAG_FREE=0xFF, RESERVED=0xFE; ~8 MiB at 32 GiB
    // Per-order list heads live in zone metadata (tiny).
}

struct Zone {
    start_frame: u32,
    end_frame: u32,
    cap: u32,                   // DMA cap: zone frames < cap are DMA-eligible (see §3.5)
}
```

- **Free lists**: intrusive doubly-linked lists, node embedded in the first frame of each free block (`#[repr(C)] struct Node { prev: *mut Node, next: *mut Node }`). O(1) push/pop/remove — removal matters because coalescing (below) needs to evict the buddy instantly.
- **Free bitmap (1 bit/block/order)**: the buddy state test `is_buddy_free(frame, order)` is a single bit-lookup. This costs `sum over k of frames/(2^k) bits ≈ 2 × frame count bits ≈ 2 MiB` at 32 GiB — acceptable. (Linux's one-bit-per-buddy-pair XOR-bitmap halves this; only switch to that if you outgrow 2 MiB.)
- **order_map**: robust `free()` without needing the caller to remember the order; also gives debugging/stats. Alternative is storing order inside the allocation guard and dropping the 8 MiB — don't; a `free_at_any_address()` path is what you want for DMA buffers reclaimed by drivers.
- **Locking**: wrap all public allocator ops in a `Spinlock` (or critical section, since single-CPU). The allocator itself must never allocate (no recursion, no liveness dependence on the allocator itself).
- **API**:
  ```rust
  alloc_contig(pages: u32) -> Result<ContigPages, AllocError>;  // rounds to next power-of-two order
  alloc_contig_order(order: u8) -> Result<ContigPages, AllocError>;
  free_contig(pages: ContigPages);                              // order_map-indexed lookup, Drop-friendly
  // ContigPages is a non-Clone RAII guard; Drop frees. No raw `*mut u8` leaves the API.
  ```

**Allocation algorithm (best-fit):** round request to order k; find smallest j ≥ k with a non-empty free list at the chosen zone; pop block; split from j down to k: carve the upper half (order i-1), push it onto order i-1's list with its bit set, keep the lower half; mark frames in the final block (`order_map[frame..frame+2^k] = k`); return.

**Free algorithm:** read `order_map[frame]` as order k; loop: buddy_block = `(frame >> k) ^ 1` at order k → `buddy_frame = buddy_block << k`; if `buddy_frame` lies in the same zone and its free bit is set (and it's on the list): remove buddy node (O(1) via intrusive list), clear its bit, `order_map` of merged window, `k += 1`, `frame = min(frame, buddy_frame)`; else: push block onto order-k list, set its bit, done. Total ~free+coalesce ≤ MAX_ORDER steps.

**Zone-restricted best-fit** (per-order lists per zone) is required: a DMA allocation must not walk a global free list looking for a sub-4 GiB block.

**Stats (observability)**: per boot, log `"buddy: N frames free, K zones, largest block order j"`. Keep counters (`alloc`, `free`, `coalesce`, `split`) so regressions are visible.

---

## 2. Bootstrap from the bootloader memory map

Key property: **no dynamic allocation is needed before the buddy exists** — the buddy's metadata is static BSS, so the old bitmap allocator is never used to build it. This eliminates the "who allocates the buddy metadata" bootstrap problem entirely (the dynamic alternative — allocate metadata from the bitmap — makes the allocator's own memory an ownership puzzle and should be avoided; if 10 MiB of static BSS is genuinely awkward, the later fallback is a bootloader-reserved static region, not the bitmap).

Concrete steps at boot (in the kernel entry path, before `phys::init()`):

1. **Get the map** from the bootloader (Limine: `Requests<MemoryMap>`; otherwise your protocol's equivalent): `[(start, length, type)]`.
2. **Filter to `Usable` regions**; skip any region that overlaps the kernel image's reserved range (Limine already marks it reserved — verify and `assert!` it, don't silently trust).
3. **Align to frames**: `start_frame = ceil(start/4 KiB)`, `end_frame = floor(end/4 KiB)`. Drop sub-4 KiB tails/head fringes explicitly (don't mis-represent them as usable).
4. **Group contiguous runs** into zones. Split into DMA vs NORMAL at the DMA cap (4 GiB, i.e. frame 2²⁰ = 1,048,576): zone frames below the cap are DMA-eligible; at least the DMA zone is guaranteed non-empty on any real 32 GiB machine. Note the limitation honestly: this gives you a 4 GiB DMA region; **per-device DMA masks** are a later enhancement, not a migration blocker.
5. **Greedy-init each zone** (O(frames) at boot, one pass): from `cursor = start_frame`, emit the largest order j with `j ≤ MAX_ORDER`, `cursor % 2^j == 0`, `cursor + 2^j ≤ end_frame`; insert onto order-j list, set free bit, `cursor += 2^j`. This handles arbitrary zone start/end and arbitrary holes with no special cases. Sum of free blocks == frames fully inside the zone (assert at boot: `assert!(total_free_frames == zone_frames)`).
6. **Mark everything else reserved**: `order_map[*] = RESERVED` for all frames (one pass over the range; cheap).
7. Set `Backend::Buddy` as the chosen allocator; log boot stats.

The boot path for the existing bitmap backend is **unchanged** — it's the default until Milestone 2 (§4).

---

## 3. Data structures & counts for 32 GiB (the concrete numbers)

| Structure | Size @ 32 GiB |
|---|---|
| `order_map` (u8/frame) | 8,388,608 frames → 8 MiB |
| global free bitmap (1 bit/block/order) | ≈ 16.8 Mbit → **2 MiB** |
| zone table (≤ 16 × ~32 B) + per-zone/order list heads | ~10 KiB |
| **Total static metadata** | **~10 MiB** |

Static BSS ⇒ excluded automatically from allocation (the kernel image is already reserved in the map). No `.data` relocation issues since it's all zero-init lookaside + boot-time fill.

---

## 4. Milestones (in order) — every one bootable

**M0 — Scaffolding.** New `mm/buddy.rs` with a *pure, `no_std`, non-allocating* core (`struct Buddy` operating over an injected frame range, never touching the kernel's physical API) plus `mm/alloc.rs` with the facade. No functional change; nothing calls buddy yet. Host-side tests only.
Exit gate: `cargo test` green on host (§6). Boot unchanged.

**M1 — Facade + backend switch (default = bitmap).** `mm::alloc::{alloc, free, alloc_contig}` becomes the *only* allocation entry point — existing single-page call sites re-export the same signature with no call-site changes. `Backend::{Bitmap, Buddy}` selected at boot via cmdline `allocator=bitmap|buddy`, default **bitmap**. Buddy requires `selftest=1` to activate (or is boot-gated by the same flag). Buddy is fully functional under the flag, incl. `allocator=buddy` boot + boot-time self-test (§6).
Exit gate: `allocator=bitmap` = bit-for-bit existing boot behavior (full regression green); `allocator=buddy,selftest=1` boots and prints `BUDDY SELF-TEST: PASS`, `cargo test` green.

**M2 — Default flip + DMA path.** Default backend becomes **buddy**; bitmap stays compiled in behind `allocator=bitmap`. `dma_alloc(size)` goes through a zone-aware path: request → zone below the DMA cap → best-fit order. Order-0 single-page allocations (existing code) also now use buddy via the facade — this is the critical *ownership* step: the facade is the single owner, never two allocators over the same frames. DMA boot smoke test: allocate 2 MiB, pattern-memset, verify readback, print `DMA SMOKE: PASS`.
Exit gate: full QEMU regression on default backend (buddy) + `allocator=bitmap` CI job still green + DMA smoke PASS.

**M3 — Huge pages.** `huge_page_alloc(kind)` → order 9 (2 MiB) allocation via facade. Wire into the existing contiguous-allocation consumer (frame tables / DMA buffers as appropriate). Boot smoke test: 2 MiB block, assert alignment, memset, readback.
Exit gate: QEMU default-buddy boot PASS; test asserts 2 MiB alignment/address bits.

**M4 — Cleanup + observability.** Add stats/boot log, in-tree docs (`docs/mm-buddy.md`), verify `allocator=bitmap` stays as one-release rollback, optionally drop the bitmap backend entirely in a *separate later* PR.
Exit gate: both backends full regression green; `allocator=buddy` boots on 32 GiB QEMU (`-m 32G`).

There is **no milestone where half an allocation path uses both allocators** — every allocation goes through the one facade, and the chosen backend is one allocator over every frame. That, plus the preserved `allocator=bitmap` flag, is the whole bootability story.

---

## 5. How to keep the kernel bootable at every step

1. **Facade is the only entry point** (`mm::alloc::alloc_contig` / `alloc` / `free`). Grep-enforcible: no raw `buddy`/`bitmap` calls outside `mm/`. Existing call sites get identical signatures — M1 is a non-functional refactor.
2. **Static metadata, zero early-boot allocation**: buddy init can't fail from memory exhaustion; its only failure modes are validation errors (no usable frames, kernel image overlap, zone count overflow). Those panic with a crisp message — they cannot corrupt memory or strand the kernel.
3. **Default = bitmap until M2**; `allocator=buddy` forces buddy under test in M1–M3. The worst case mid-migration is "boot with the old path," not "kernel half-dead."
4. **No use-after-free, ever**: `ContigPages` is a non-Clone RAII guard; DMA buffers use their own reclaim API that always routes through `free_contig`. Tests (§6) assert double-allocation impossibility under random sequences.
5. **Self-test gate**: on M1+ boot with `allocator=buddy`, run the buddy self-test *before* exposing the backend as default; on failure, log and fall back to bitmap (dev) or panic (release), never boot into a half-validated buddy.
6. **Rollback that actually works**: the entire migration is `allocator`-flappable. Worst case, `allocator=bitmap` reproduces the pre-migration behavior at any milestone.
7. **CI boots QEMU with serial capture** and greps for the self-test/smoke PASS lines on every milestone — the "bootable" claim is checked, not assumed.

---

## 6. How to test it

**Host-side (`cargo test`, no boot, no special hardware)** — this is why M0 makes the core a pure function over a frame range injected by the test:

- `Greedy init` sets every frame of the zone to exactly one free block; total free block sizes == frames in zone; every block is properly aligned; sum of per-order free counts == frames/(2^order) accounting.
- Round-trip: for each order 0..MAX_ORDER: alloc → assert alignment, expected size, distinctness; free → assert block returns (bit set, on list).
- **Coalescing**: alloc two order-k blocks that are aligned pair-neighbours → free both → assert a single order-(k+1) block appears and the lists/bits settle correctly. Repeat from k = MAX_ORDER-1 down to 0.
- **Model check**: randomized allocation/free sequence (seeded xorshift, ~5k–10k ops over a 1 GiB synthetic zone); after each op assert: allocated ranges are disjoint (a `Vec<(start,len)>` model), total live frames == model, every list/bit/map entry is consistent with the model; then free everything → all frames free.
- **Fragmentation stress**: interleave orders 0..9 with a seeded PRNG, check no double-allocation, check largest free block (stats), then free all → everything free + coalesced to maximal blocks.
- **Adversarial**: allocate every order 0..9 everywhere, free alternating blocks, re-allocate — largest block shrinks to expected order; then full-free → coalesce restores near-maximal blocks.
- **Zone logic**: holes in the synthetic map, region < 4 KiB dropped, boundary-adjacent regions, DMA cap split (frames strictly below cap → DMA zone; verify `alloc_dma` can never return a ≥ cap frame).

**On-target (QEMU, headless, serial capture)** — every milestone runs this in CI:

- Boot + default settings: `BUDDY SELF-TEST: PASS`, `DMA SMOKE: PASS`, `HUGE PAGE SMOKE: PASS`, absence of panic in serial output.
- `allocator=buddy,selftest=1` and `allocator=bitmap` in the same CI matrix.
- **32 GiB machine simulation** — `qemu-system-x86_64 -m 32G`, one nightly run per milestone; self-test asserts the expected frame count and absence of panics; this is the case that motivated the migration (measure before/after: linear-scan time grows ~linearly in frame count; buddy is O(log), and the order-0 allocation should go from microseconds-of-scan to O(1) best-fit). Measure and record: boot self-benchmark "allocate 512 order-0 pages in X ms" then flip to buddy and confirm the improvement. (Baseline jump is brutal on the 32 GiB case — the scan is over 8 M frames per allocation.)
- Regression: run the existing kernel's full boot/tests on both backends; bitmap remains the rollback.

**Verification checklist per milestone** (print a `PASS` line to serial; CI asserts on it):

| Milestone | Gate (CI) |
|---|---|
| M0 | `cargo test` green |
| M1 | QEMU buddy self-test PASS (`allocator=buddy,selftest=1`); bitmap boot green |
| M2 | Default-backend boot green; DMA smoke PASS; bitmap CI job still green |
| M3 | Order-9 boot alloc aligned + writable + readable (`HUGE PAGE SMOKE: PASS`) |
| M4 | 32 GiB QEMU boot PASS; both backends full regression green; docs landed |

---

## 7. Rollback & risks, briefly

- **Single-owner invariant is the one real foot-gun**: never wire raw buddy/bitmap calls into drivers outside the facade. Grep/lint this. If a driver ever bypasses the facade, allocation can double-hand-out a frame — the boot smoke tests would catch it quickly (pattern memset failures), but the lint is the real fix.
- **Fragmentation**: buddy reduces but doesn't eliminate it. DMA-zone (< 4 GiB) fragmentation can still block an order-9 alloc even when free memory exists. If this shows up, the honest fallback is (a) allocate DMA buffers from many smaller order-9→order-1 splits, or (b) defer DMA-zone tiny-fragmentation by allocating DMA buffers *early*, before fragmentation builds up. Don't silently round DMA allocations up to a bigger contiguous block than the caller asks for — that wastes memory and masks fragmentation.
- **`u8` order_map cost (8 MiB)**: acceptable at hobby-kernel scale. If you later want to shave it, the alternative is order stored inside the allocation guard only; you'd need to accept that DMA reclaim paths must carry the order explicitly. Do this as a separate PR, not in this migration.
- **Never change the kernel's live allocator without the boot flag**: the whole point of the flag is that a broken buddy is never a shipped bit-flip away.

---

### Bottom line

M0–M4 in that order; facade + cmdline backend switch (default bitmap) at M1; default flip + DMA at M2; huge pages at M3; cleanup/observability at M4. Static ~10 MiB of BSS metadata — no bootstrap allocation needed; boot the buddy strictly from the bootloader map (filter → frame-align → DMA/NORMAL zone split → greedy init → assert). Every milestone boots with both backends, CI greps serial for self-test PASS lines, and `allocator=bitmap` remains a working rollback.

### Answer I

# Bitmap → Buddy migration plan

## Target design (what you're building toward)

For 32 GiB: 2^23 frames. Linux's per-frame `struct page` would cost ~512 MB — too much for a hobby kernel, so use a **metadata-free buddy**: the buddy of a block is implicit (`buddy = start ^ (1 << order)`), blocks are self-identifying by alignment.

```rust
// src/mm/buddy.rs
pub const ORDER_MAX: usize = 22;              // largest block: 2^22 * 4KiB = 16 GiB
type FrameCount = u64;

pub struct Buddy {
    // start pfn of each free block, per order
    free: [BTreeSet<u64>; ORDER_MAX + 1],
}

impl Buddy {
    pub fn alloc(&mut self, order: usize) -> Option<u64> {
        for o in order..=ORDER_MAX {
            if let Some(&start) = self.free[o].iter().next() {
                self.free[o].pop_first();          // BTreeSet::pop_first on stable
                return Some(self.split_down(start, order, o));
            }
        }
        None
    }
    pub fn free(&mut self, start: u64, order: usize) {
        while order < ORDER_MAX {
            let buddy = start ^ (1u64 << order);
            if !self.free[order].remove(&buddy) { break; }   // buddy not free -> stop
            start = start.min(buddy);
            order += 1;
        }
        self.free[order].insert(start);
    }
}
```

`BTreeSet` is fine at hobby scale (8M frames max, ops are O(log n)); switch to intrusive linked lists threaded through free blocks only if profiling demands it. Keep the old bitmap **forever** as a debug oracle — at 32 GiB it's 1 MB of RAM, which is cheap insurance (see M4).

## Milestones, in order

**M0 — Test harness first.** Add a QEMU test loop: run the kernel with `-no-reboot`, signal pass/fail via `isa-debug-exit` (write to port 0xf4 or the QEMU exit device), and a CI script that fails on non-zero exit. Every later milestone is gated on this being green. Without this, nothing below is verifiable.

**M1 — Extract buddy core into a host-testable crate.** Put `Buddy` in a `no_std` lib crate with no kernel deps (only `alloc`). Run split/merge correctness as `cargo test` **on the host** against a reference model (a naive "set of allocated ranges" checker). This is where you find 90% of the bugs, for free.

**M2 — Bootstrap conversion, bitmap still authoritative.** Parse the bootloader memory map (multiboot2 memory-map tags or your existing memmap struct) into a list of usable ranges; exclude reserved entries, ACPI, and frames already occupied by the kernel image, boot stack, and initial page tables (you already compute these for the bitmap — reuse that code). Then convert:

```rust
// For each run [r0, r1) of usable frames:
// split into aligned power-of-two chunks, high order first:
// while r0 < r1 { let o = largest order with (r0 & (2^o-1)) == 0 && r0+2^o <= r1;
//                 push r0 into free[o]; r0 += 2^o; }
```
Alignment of every block is guaranteed by construction — this is the invariant `free(start, order)` assumes. Sanity-check: `Σ 2^o · |free[o]| == total usable frames`. Panic with a diagnostic if not.

**M3 — Flip the switch, keep the bitmap as a shadow.** After conversion, stop updating the bitmap's free bits on allocation; instead, on every `alloc`/`free`, assert against the bitmap (bitmap says frame free ⟺ buddy has it). This dual-write period is what keeps the kernel bootable: any buddy bug trips an assert at the exact operation that caused it, instead of corrupting memory and panicking three pages later. Land this as one commit; it should boot clean immediately.

**M4 — Move call sites.** DMA buffers now call `alloc(order_9)` (2 MiB huge page) or the requested order instead of `n × alloc(0)`. Update the map/unmap path to take `(start_pfn, order)` and tear down accordingly. Keep `alloc_pages(0)` as a wrapper so existing callers don't change yet.

**M5 — Remove the shadow (optional).** Once you've run the stress suite for a while, you can delete the verification, or keep it behind a `debug-allocator` cfg. Keep the bitmap array itself — it costs 1 MB and is your only independent witness.

**M6 — Perf.** The linear scan is gone by M3. Verify: allocate/free timing on a 32 GiB image (QEMU with `-m 32G`), confirm alloc is O(1)-amortized and there's no residual `for pfn in 0..max` anywhere.

## Keeping it bootable at every step

- M0–M2 touch nothing live: the bitmap still serves every allocation; buddy code is dead code exercised only by tests.
- M2→M3 is the only risky transition, and it's guarded by the sanity check above plus the shadow asserts. If conversion fails its own check, panic *before* any allocation happens — better a clean panic than a corrupt heap.
- Never hand out a frame the memory map calls reserved: the usable-range filter is built once at M2 and never re-derived, so there's no window where it disagrees.

## Testing checklist (all in-kernel, behind a `test` boot flag or always-on in debug builds)

1. **Exhaustive orders**: alloc one block at every order 0..22, free, repeat — exercises split and full merge chains.
2. **Overlap detection**: after every stress op, scan allocated ranges via the bitmap oracle; any double-allocation is caught here.
3. **Randomized stress**: 100k random (order, free) ops with random free order; assert invariant `free_frames + allocated_frames == usable_frames` after each batch.
4. **Fragmentation**: allocate all order-0 frames with a strided pattern of permanent leaks (e.g., every 3rd), then attempt an order-9 alloc — must fail cleanly, then free all order-0 and retry — must succeed via merges. This is the test that catches broken coalescing.
5. **Huge page**: order-9 alloc, identity-map 2 MiB with PSE set, write/read through it, check `%cr3` round-trip and that neighboring frames weren't handed out.
6. **DMA contiguity**: assert `pfn_of_buffer + len - 1 == last_pfn` for a few MB buffer.
7. **Big-machine boot smoke**: run the whole suite with `-m 32G` in CI, not just 512 MB — order ranges and the conversion loop are size-dependent and you want them exercised at the target size.

The host-side tests from M1 cover the pure logic cheaply; items 2–4 in-kernel cover the integration; 5–7 cover the features that motivated the migration.

### Answer J

There's no kernel source in this workspace (only pi agent config), so this is a design/migration plan rather than a diff, and I don't have a file-write tool available — so I'll deliver the plan directly here. Assumption: the kernel has one central frame-allocation module (`allocator.rs`/`frame alloc`) used for everything; the plan names files by typical layout — adapt the paths to the real tree (flag this to whoever owns it).

# Buddy-allocator migration plan

**Goal:** replace the linear-scan bitmap frame allocator with a buddy allocator; add contiguous multi-page allocation (DMA buffers, 2 MiB huge pages); keep the kernel bootable at every step.

---

## 0. Mental model and target numbers

- 32 GiB machine = 2³⁵ bytes = 2²³ = 8,388,608 frames of 4 KiB. The existing bitmap is 1 MiB of bits and a worst-case linear scan is O(2²³) per allocation — the bottleneck you actually feel.
- 2 MiB huge page = 512 frames = **order 9**. 1 GiB page = 262,144 frames = order 18 — *out of scope* for a hobby kernel; note it as future work.
- `MAX_ORDER = 10` (4 MiB blocks) gives headroom to split down to 2 MiB. Frame indices fit in `u32`; frame addresses fit in `u64`.
- Everything below is `no_std`-friendly: no heap, no `Vec`; only static arrays.

---

## 1. Data structures

Replace the bitmap with this (all in `allocator/buddy.rs`, pure logic, `no_std`):

```rust
const FRAME_SIZE: usize = 4096;
const MAX_FRAMES: usize = 1 << 23;        // 32 GiB / 4 KiB; raise/compile-time
const MAX_ORDER: usize  = 10;             // 1024-frame blocks (4 MiB)

// A returned block. Always size-aligned — the core invariant.
struct FrameRange { start: u32, order: u8 }   // start = frame index
impl FrameRange { fn frames() -> u32 { 1 << self.order as ... } }

// Per-order free lists: intrusive doubly-linked lists.
// The first 16 bytes of every FREE block (next u32, prev u32 frame index)
// hold the link. NEVER touch a free block's first 16 bytes except for links.
// Head cells live in a static array (never in frames).
struct ListHead { next: u32, prev: u32 }   // sentinel = u32::MAX
static FREE_HEADS: [ListHead; MAX_ORDER + 1];

// Per-order block bitmaps. bit (k, i) == 1  ⇔  block i at order k is free.
// Order k has MAX_FRAMES >> k bits (1 MiB for k=0 ... 2 KiB for k=10).
// Total ≈ 2 MiB, static. This doubles as the runtime double-free detector.
struct OrderBitmaps { bits: [u64; BITMAPS_TOTAL()] }  // layout: order 0 first

// Counters, needed for accounting in self-test.
static mut TOTAL_FREE: usize;  static mut TOTAL_ALLOC: usize;
// one global spinlock around alloc/free (hobby kernel, single core)
```

Key design choices, in order of "why":

1. **Per-order bitmaps + intrusive doubly-linked lists**, not per-pair bit-toggling. Metadata is ~2 MiB (2× your bitmap) but the semantics are unambiguous: the bit set *iff* the block is free. The old trick (one bit per block *pair*, toggle on alloc/free) would halve metadata but makes coalescing math error-prone — not worth it for a hobby kernel. Upgrading to pair-bitmap is a pure optimization if metadata ever hurts.
2. **Static arrays sized for `MAX_FRAMES`** — no boot-time allocation for metadata, no bootstrap chicken-and-egg. Size is compile-time; raising memory capacity means raising two constants and rebuilding.
3. **Free list material lives *inside* the free block** (first 16 bytes), so no per-block allocation ever happens; the static heads array holds the anchors.
4. **Per-order free lists**, allocation scans from `order` upward (≤ 11 orders — bounded, trivial).
5. **Order 0 single-frame allocation** = `alloc(0)`. Callers of the old single-frame API don't change.

---

## 2. Core algorithms (write these in, with unit tests first)

**`order_for(frames)`**: `frames <= 1 → 0`, else `(frames - 1).ilog2() + 1`.

**`alloc(order k)`**:
- scan `l = k ..= MAX_ORDER`, first order with non-empty list; if none → `None` (or panic, policy decision — see §7).
- pop block `i` from `list[l]`; clear bit `(l, i)`.
- split down to `k` until `l == k`: the used half is frame-index `i<<l`; the free buddy half starts at `i<<l + 2^(l-1)`, i.e. block index `(i<<(l-1)) + 2^(l-1)` at order `l-1`, or simpler — child of a block at order `l` with index `i`: used child = index `i*2` at order `l-1`, free child = index `i*2+1` at order `l-1`.
  - insert free child into `list[l-1]`, set bit `(l-1, i*2+1)`.
  - used child: `i = i*2`, `l = l-1`.
- return `FrameRange { start: i << k, order: k }`.

**`free(range)`**:
- validate: `order <= MAX_ORDER`, `start` is `2^order`-aligned, accounting is consistent (debug builds: assert bit was clear).
- `i = start >> order; k = order`. Loop:
  - if `k == MAX_ORDER`: insert block at `(k, i)`, set bit, done.
  - test bit `(k, i^1)` — is the buddy free? (buddy index = `i ^ 1`; XOR flips the low bit of the sub-block index — correct because a block of order k starting at `i<<k` has buddy at `(i^1)<<k`.)
  - **buddy not free**: insert block at `(k, i)`, set bit, done.
  - **buddy free**: remove buddy node from `list[k]`; clear buddy's bit; merge → `i >>= 1; k += 1`; continue. (Never set a bit for an in-flight merged block — only the final insertion sets it.)

**Population (bootstrap)**: for each usable region `[s, e)` of frames:
```
while s < e:
    let k = min(largest_aligned_block(s), largest_fitting(s, e), MAX_ORDER);
    insert block (k, s >> k); set bit (k, s >> k);   // no toggles; we initialize
    s += 1 << k;
```
where `largest_aligned_block(s)` = `trailing_zeros(s)` (i.e., the largest power of two dividing `s`), `largest_fitting` = `ilog2((e - s))`. Invariant proven in-code: inserted maximal blocks have **no free sibling** at the same order (a sibling would have been merged by the greedy choice), so setting the per-block bit unconditionally is sound.

**Critical invariant:** every returned block is aligned to its size (`start` is a multiple of `2^order`). Alignment is *required* for huge pages and for buddy merge soundness.

---

## 3. Bootstrap from the bootloader memory map

Keep the bootloader contract unchanged (whatever it already provides — multiboot2 map, Limine, UEFI memory regions — the plan doesn't care); only *release* your use of it now that the buddy owns everything.

Sequence at kernel entry:
1. Parse the memory map into the same usable-region list the bitmap allocator already consumes (`MemoryMap { regions: &[Region] }`, plus `kernel_image: [start, end)` — gotten from the existing reserved-kernel-load range or linker symbols `_kernel_start`/`_kernel_end`).
2. Drop non-usable types (MMIO, reserved, ACPI, framebuffer, NVS). Round each region to page granularity (round start up, end down).
3. **Explicitly exclude** the kernel image range and any bootloader-reserved tail — double-check the map doesn't contain the kernel anywhere.
4. **Metadata does not come from the map** — it's static (`static FREE_HEADS` + bitmap arrays). This avoids the metadata-allocation chicken-and-egg entirely. (If you ever want to avoid the ~2 MiB `.bss`, reserve the bitmap pages by hand at the tail of RAM — document the decision then.)
5. Initialize buddy: zero bitmap arrays and list heads (heads init to `next == prev == self` sentinel), set `TOTAL_FREE`/`TOTAL_ALLOC` from the sum of region frame counts.
6. Populate as in §2.
7. (Optional diagnostic) `--print-map` boot param prints accepted regions, free-block counts per order, and sum of blocks = usable frames.

**Bootability contract in the entry path:** no allocation through the allocator between map parse and buddy init. The kernel may still use the *old* bitmap for the handful of early allocations, or use static/bump storage for early bring-up (e.g. static page tables) — either is fine, but don't call the buddy before populate.

---

## 4. Milestones (in order — bitmap stays default until M3, every step bootable)

**M0 — Buddy logic exists, host-tested; kernel unchanged.**
Move the pure buddy logic into `allocator/buddy.rs` with zero arch deps (`u32`/`u64` only, `no_std`). Bitmap stays the live allocator; kernel boots exactly as before. No call-site changes.
- Exit: `cargo test` green on the pure module.

**M1 — Memory-map bridge.**
Extract a shared `MemoryRegion` type (the one both allocators already use). Build buddy metadata arrays, but the runtime still uses bitmap. Boot with `--print-map` to confirm regions parse.
- Exit: boot log shows parsed regions and buddy metadata size.

**M2 — Buddy self-test at boot, off by default.**
Add `--buddy-selftest` boot param (and a `BUDDY OK` serial marker). Self-test: (a) accounting — sum of free blocks × 2^order = usable frames, O(#blocks); (b) per-order alloc/free sweep 0..9 — total-frame accounting; (c) exhaustion at order 1 (or 0): allocate until `None`, verify accounting and that freeing everything restores original blocks (max-order alignment!); (d) deterministic fuzz (xorshift64, fixed seed, ~10k ops over orders 0..9, outstanding-range tracker, no double-free, accounting consistent); (e) debug-build-only shadow cross-check of the live blocks against the per-order bitmaps.
Defaults OFF — kernel boots identically to pre-migration on default boot.
- Exit: `--buddy-selftest` boot passes, accounting + no overlap; bitmap-default boot unchanged.

**M3 — Switch the allocator.**
`allocator/mod.rs` resolves the backend at init: `--use-buddy` (default once M2 passes) or `--use-bitmap` (escape hatch for the validation window, not forever). All existing call sites unchanged — they go through `allocator::alloc(order)`/`free`. Self-test runs once at boot in debug builds.
- Exit: default boot = buddy; bitmap fallback works via boot param; existing suite green.

**M4 — Migrate the multi-page call sites.**
- DMA: new `alloc_dma(bytes)` → `alloc(order_for(bytes/4KiB))` + zero fill + return physical range; verify the contiguous mapping still works (dma alloc for 2 MiB enqueued in the existing DMA path).
- Huge pages: new `alloc_huge(2 MiB)` → `alloc(9)`; in the page-map layer wrap the returned 512-frame range as a 2 MiB mapping. Test both alloc paths + free path.
- Existing call sites that allocate multi-frame plain memory (if any) switched to `order`-based alloc.
- Exit: DMA buffers and 2 MiB pages allocated/mapped/freed at boot test time; accounting intact.

**M5 — Cleanup.**
Remove the bitmap backend (or feature-gate it behind a cargo feature for historic/debug purposes); remove the `--use-bitmap` runtime fallback; remove `--buddy-selftest` boot param (fold the suite into a cargo test target and a debug-build self-test); tighten asserts; add `alloc_stats()` reporting free-block counts per order.
- Exit: no bitmap code in the live path; release boot fine; self-tests retained as host tests.

**M6 — Performance sign-off.**
Benchmark old vs new (`--bench-alloc` param: N alloc/free pairs at order 0 and order 9, timed via TSC) on a 32 GiB VM. Log total time + per-op average. Acceptance: no pathological slowdown vs M3's default; giant-alloc latency measurable and bounded. Remove bench params.

---

## 5. Keep the kernel bootable at every step

- Bitmap stays live until M3; M0–M2 changes touch no allocator call path.
- M2 self-test is **opt-in via boot param** and runs after the old allocator is live; it never blocks the default boot.
- Failure policy at init: **panic loudly** (not silent fallback) at M3+. A buddy init failure or populate mismatch is a boot failure, not a degraded one. The runtime escape hatch `--use-bitmap` exists only during the M3–M5 validation window.
- Every commit must boot: kernel build + serial-marker boot in QEMU (`qemu-system-x86_64 -m 512M`) + existing test suite. CI gate, not ceremony.
- After M3, an OOM at runtime should be an *error* (DMA allocation) or a *loud panic* (kernel-internal); never a silent page leak.

---

## 6. Testing

**Host (`cargo test`, pure module):**
- `order_for` table-driven tests.
- Single block: alloc order 0..10, verify size alignment + bitmap accounting; zero state matches `TOTAL_FREE`.
- Split/merge: allocate a block at order 10, then verify the exact child blocks produced are aligned and non-overlapping; free back, verify they merge back into the maximal block.
- **Oracle property test**: small frame space (e.g. 32 frames, orders 0..4); random op sequence with a fixed-seed xorshift (orders 0..4, ~1000 ops); outstanding tracker; verify — (a) no overlap between live blocks, (b) total live frames + total free frames == total usable frames at every step, (c) every free returns accounting to the previous total, (d) double-free is detected (debug path panics on second `free` of the same range — caught with `#[should_panic]`-style test in the same module if panics are caught; if not, assert the bit-clear check).
- Population from a hand-built region set with known fragmentation (e.g. `[0,1),[3,8),[40,64)` — not power-of-two-aligned, must split correctly).

**In-kernel (`--buddy-selftest`, boot param):** the five checks from M2 — accounting, per-order sweep, exhaustion + free-back to original maximal blocks, fuzz with accounting, debug-only shadow cross-check of live blocks against the bitmaps. Marker line `BUDDY self-test: PASS` on serial. Keep assertions cheap; never allocate before buddy init.

**Boot/integration:** QEMU with 512 MiB memory for the functional suite; a 32 GiB VM (or a 2 GiB VM with a fake 32 GiB region) for M6 performance measurement. Serial-marker grep in CI. `qemu-system-x86_64 -m 32G --smp 4` as the perf target.

**Performance acceptance criteria (M6):**
- steady-state alloc/free: microseconds per op, not milliseconds (old bitmap in worst case was O(2²³) bit tests);
- allocating every order from 0..10 all the way down and back up: bounded, no unbounded recursion growth;
- exhaustion at orders 0 and 9: bounded time; free-everything restores maximal blocks;
- log: number of 2 MiB blocks available after boot vs. before (none should be lost to stranded smaller fragments).

---

## 7. Pitfalls and decisions to lock in

- **Zero the first page of any frame that's never been written?** Not required; don't zero free blocks. Don't destroy the `next/prev` link by zeroing.
- **Intrusive links live in the first 16 bytes of each free block** — any user of the returned block (including your DMA buffer path) must not touch the block's first 16 bytes until you return it. Mitigate: `FrameRange` documentation, and a debug `assert!` that no free-block's *first 16 bytes* are stored in any live-list... (easy: the debug shadow cross-check at M2 (e) catches it.)
- **Don't put the list-head cells in the free block** — they must live in static memory (they do: `static FREE_HEADS`).
- **The kernel must not be allocated** — exclude from regions at parse time and *verify* no usable region contains the kernel image range (a bad boot is worse than a panic at init).
- **Fragmentation guarantee**: buddy does not guarantee huge-page availability under fragmentation (greedy-largest is best-fit only over free blocks). If 2 MiB availability matters, allocate huge pages *first* at boot before long-lived 4 KiB allocations, or reserve a 2 MiB pool. Document this; do not pretend it's guaranteed.
- **Concurrency**: single global `spinlock` around alloc/free is fine for a single-core hobby kernel. Do not hand-rolled lock-free lists here.
- **32 GiB support**: `MAX_FRAMES = 1 << 23` is a compile-time constant. Anyone adding memory beyond 32 GiB raises two constants and rebuilds. The per-order bitmap arrays are compile-time sized from `MAX_FRAMES`, so no runtime allocation.
- **MAX_ORDER = 10 covers DMA buffers and 2 MiB huge pages** (2 MiB + split headroom). A 1 GiB huge page requires raising `MAX_ORDER` and `MAX_FRAMES`-sized bitmaps — two constants, no other changes, but measure overhead at 1 GiB scale.
- **Do not move the kernel's allocation behind the allocator in one mega-commit.** Milestone order exists precisely so the kernel never boots on an untested path.
- **Memory map blind spots**: if the map hands regions that overlap the kernel image range (e.g. a sloppy bootloader), panic at init with the offending region printed — a silent exclusion is a corrupt kernel.
- **No silent fallback**: after M3, buddy init failure panics. The old allocator fallback is M3–M5-only.
- **Watch the host-side harness**: kernel `no_std` crate can't compile for the host directly unless the buddy module is arch-independent and its tests are `#[cfg(test)]` — that's exactly how the pure module is designed.

---

## 8. Minimal PR/commit sketch

```
M0: new buddy.rs (pure), buddy tests (cargo test), bitmap unchanged
M1: extract MemoryRegion type, add --print-map boot param
M2: + --buddy-selftest boot param (default off), 5-check suite
M3: allocator::backend switch, default buddy, --use-bitmap escape hatch
M4: alloc_dma + alloc_huge(2 MiB) + page-map 2 MiB wrap, accounting tests
M5: delete bitmap backend + escape hatch, stats logging
M6: --bench-alloc, 32 GiB sign-off, delete bench params
```

Each commit is individually bootable and `cargo test`-green. If a milestone's exit criterion can't pass, do not move on — a broken buddy is a corrupt kernel, not a slow boot.

### Answer K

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

### Answer L

# Migration plan: bitmap → buddy allocator

## Target design

**Scope constraints from your requirements:**
- 32 GiB = 8 Mi frames → 8 Mi entries of metadata.
- DMA buffers: x86 convention is ≤ 16 MiB zone (some old devices need ≤ 1 MiB; make it a tunable constant).
- Huge pages: 2 MiB = order 9, 1 GiB = order 18. `MAX_ORDER = 11` (max block 4 MiB) covers order 9 with room; add order 18 only if you actually want 1 GiB pages.

### Data structures

```rust
// One per frame. 4 bytes each → 32 MiB metadata for 32 GiB.
// (If that hurts, an order-only array + freelist-in-free-memory
//  variant is possible, but keep it simple first.)
#[repr(C)]
struct Page {
    order: u8,        // buddy order if free, 0 if allocated
    flags: u8,        // ZONE_DMA / RESERVED / LAST (end of region)
    _pad: [u8; 2],
}

struct Buddy {
    pages: &'static mut [Page],          // indexed by frame number
    free_list: [*mut Page; MAX_ORDER],   // head per order
    free_count: [u32; MAX_ORDER],
    zone_limits: [(u64, u64); 2],        // (lo, hi) physical, per zone
}
```

Store free-block links **inside the free frame itself** (safe: it's free memory), e.g. first 8 bytes of the block. This avoids per-block heap nodes.

Core ops (all O(1) except loop bounded by `MAX_ORDER`):

- **split**: on alloc(order), walk from `order` up to first nonempty list; take a block, split down, push the two halves' siblings onto their lists, mark `order` on all pieces.
- **coalesce**: on free(order), `buddy = frame ^ (1 << order)`; check `frame < buddy`, buddy in same region (`LAST` flag prevents merging across memory-map holes), buddy free at same order → remove buddy from list, `order += 1`, repeat.
- **alignment invariant**: a block of order `n` at frame `f` satisfies `f % (1 << n) == 0`. Assert this in debug builds; it catches coalesce bugs instantly.

**Zones:** simplest correct approach is one buddy over all memory with a per-frame zone tag, plus a "DMA pool": at boot, carve the first 16 MiB, alloc all order-0 frames in it and hand them to a small side freelist for `alloc_dma()`. This avoids per-zone buddy duplication. (A second full buddy for the DMA zone is cleaner long-term; do it only if the side-freelist leaks become a problem.)

---

## Milestones (each ends with a bootable kernel)

### M0 — Static bootstrap allocator (no behavior change)
The buddy init itself must not allocate. Add a fixed compile-time pool:

```rust
static BOOT_FRAMES: [Cell<u64>; 64] = ...;  // frame numbers pre-reserved
```
Bump-allocate from this during early boot (kernel image pages, page tables, stack). Nothing else changes. **Test:** boot; existing bitmap still serves everything after.

### M1 — Buddy core as a host-testable module
Implement `Buddy` as a pure module over a `&mut [Page]` slice — no MMIO, no arch code. Run it on the host with `cargo test`:
- alloc/free every order 0..10, random sequences, verify invariants (alignment, coalescing merges back to a single max block, `sum(free_count) == total free frames`).
- property test: 100k random alloc/free ops, compare free count against a naive bitmap model.

This is where you'll find the bugs, not in QEMU.

### M2 — Bootstrap from the memory map
Bootloader gives you (Limine: `limine.memmap`; multiboot2: AT memmap). Procedure:

1. Build the full `Page` table (static `BUMP`-allocated or a reserved region from the boot module — this is what M0's pool covers).
2. For each `USABLE` entry `(base, len)`: mark frames `RESERVED` except... actually: insert the region into the buddy, **splitting off the unaligned head/tail first** (a region starting at 0x100000 is 1 MiB-aligned, fine; one at 0x123000 isn't — alloc it as order-0 runs until aligned).
3. Walk the region again and `alloc()`+`free-with-reserve` every frame covered by: kernel image, module list, boot stack, framebuffer, ACPI tables/reserved regions, GRUB/Limine's own structures. Mark them `RESERVED` permanently so they never enter a free list.
4. Mark the last frame of each region with `LAST` so coalesce never crosses holes.

**Bootability:** at the end of M2 the buddy holds all free memory, but nothing uses it yet. **Test:** boot to the same point as before; add a debug assertion that `free_count` sums to `(usable_total − reserved_count)` computed independently from the memmap.

### M3 — Swap the frame allocator behind the same API
Change `alloc_frame()`/`free_frame()` to call `buddy.alloc(0)` / `buddy.free(f, 0)`. Keep the bitmap code compiled out behind a feature flag for one release. The old linear scan becomes dead code. **Test:** full boot; then a kernel self-test that allocates/frees 10k random order-0 frames across the whole address space and checks nothing double-frees (poison allocated pages with `0xAA`, freelist links with `0x55`, verify on free).

**Keep the bitmap around until M5 passes** — that's your rollback.

### M4 — Multi-page API
Add `alloc_pages(order) -> PhysAddr` and `alloc_aligned(order, align)`. Audit DMA call sites and convert obvious ones (network rx/tx ring buffers, block buffers) from N×`alloc_frame` to a single `alloc_pages(2..3)`. Huge-page support = `alloc_pages(9)` for 2 MiB mappings; ensure your page-table code can map a 2 MiB-aligned physical range with one PTE.

**Test:** QEMU boot with a self-test allocating order-9 blocks, mapping them, writing a pattern, unmapping, freeing; verify coalesce restored a big block (check `free_count[10] > 0`).

### M5 — DMA zone + delete the bitmap
Carve ≤16 MiB as described, wire `alloc_dma()`, move DMA call sites over. Delete bitmap code. **Test:** real DMA test — e.g. QEMU `isa-debug-exit` won't do DMA; use an e1000 or virtio-net device and verify a transferred packet, or a simple `outb`-based device test. Assert every DMA buffer physical address `< 16 MiB` (and 4 KiB-aligned) in the driver.

### M6 — Performance validation
- `rdtsc` around 10k order-0 allocs: bitmap at 8 Mi frames is O(8M) worst case per alloc vs O(MAX_ORDER) buddy. Record before/after.
- Boot-time measurement: M2's reserve loop is O(frames) once — acceptable; if the bootloader gives a large "reserved" set, that's fine.

---

## Bootability discipline

- Every milestone is a separate commit that boots to the same prompt as its parent.
- The bitmap stays in the tree (feature-flagged) until M5.
- M0's static pool means buddy bootstrap never needs a working allocator — the classic chicken-and-egg failure is avoided by construction.
- Add a `panic!("buddy: ...")` on any invariant violation in debug builds; run the debug build in QEMU for every milestone, not just release.

## Testing summary

| Level | What |
|---|---|
| Host `cargo test` | Buddy core: random ops vs bitmap model, all invariants |
| QEMU debug boot | M2 cross-check: free count == memmap total − reserved |
| Kernel self-test (early boot, before userspace) | order-0/9 stress, poison checks, DMA address bound check |
| Driver-level | virtio/e1000 transfer proves DMA zone correctness end-to-end |
| Timing | rdtsc alloc benchmarks, M6 |

The one thing I'd flag: **the hardest bug in this migration will be coalesce crossing a memory-map hole** (merging frames from two non-contiguous regions). The `LAST` flag per region plus the debug alignment assertion in M1/M2 specifically targets that.
