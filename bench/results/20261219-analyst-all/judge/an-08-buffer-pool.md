# Task an-08-buffer-pool

## Prompt

You are designing the storage engine of a transactional database. The dataset is 2 TB on NVMe, the
server has 256 GiB of RAM and 64 cores, and transactions must be durable with a write-ahead log.
A colleague proposes using mmap for the data files and letting the OS page cache do all caching.
Evaluate that proposal, then design the buffer management you would use instead (or justify mmap).

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. WAL rule: with mmap the OS may write back a dirty page before its log record is durable; needs workarounds (shadow copies, mlock) or own buffer pool control of write-back
2. I/O stalls: page faults block the thread synchronously, no async I/O or prefetch control; bad at 2 TB over 256 GiB
3. Scalability: page-table updates and TLB shootdowns on eviction across 64 cores; mmap_lock contention
4. Error handling: I/O errors arrive as SIGBUS instead of return codes; no checksum verification point on read
5. Own buffer pool design: page table/hash with pinning, replacement policy (e.g. clock/LRU-K/2Q), async I/O (io_uring/O_DIRECT), background flushing respecting the page LSN vs flushed LSN
6. Concurrency in the pool: latching scheme (optimistic/versioned latches or partitioned locks) to scale to 64 cores

## Answers

### Answer A

# Evaluation of the mmap Proposal

## Problems with mmap + OS page cache for a transactional DB

**1. Durability and fsync control.** The worst flaw: you cannot reliably flush dirty pages. POSIX `msync` is widely ignored on Linux and even where implemented, it doesn't guarantee ordering between data page flushes and WAL flushes. A transactional DB requires *precise control* over when dirty pages reach disk and in what order relative to WAL records. Buffer pool managers give you this directly (`flush page X, then WAL, then acknowledge`).

**2. Uncontrolled eviction → thrash.** The OS evicts based on generic LRU-ish heuristics it knows nothing about. For an OLTP workload with a hot index region, the OS may evict exactly the pages you need. Worse, you can't pin critical pages (e.g., root pages of hot B-trees).

**3. Synchronous page faults stall worker threads.** With 64 cores, a page fault on a cold page blocks a core. Under concurrent access you get fault storms, TLB shootdowns on unmapping, and latency spikes that are invisible to your query planner and impossible to schedule around.

**4. Double caching.** mmap gives you no visibility into cache occupancy, so you can't account for buffer usage per query, enforce memory limits, or implement admission/eviction policies tuned to the workload.

**5. Corruption blast radius.** A single bug writing out of bounds corrupts whatever the OS maps there — no isolation. Buffer pools validate page contents and LSNs before trusting them.

**6. No dirty-page throttling.** Background `pdflush`/writeback wakes in unpredictable bursts, causing latency cliffs. A buffer pool can pace flushing with checkpoint distance targets.

Where mmap *does* make sense: read-only analytic/append workloads, or as a fallback for rarely-accessed data. Not for the WAL-protected core path.

## Proposed Design: Buffer Pool Manager

**Core structure**
- **Page size 16 KiB** (matches NVMe erase blocks and typical DB engines), pages stored in fixed-size frames in a large shared arena.
- **Frame table**: each frame has `{page_id, pin_count, dirty_bit, lsn, flush_lsn, io_in_progress, replacement_hint}`.
- **Page hash table** (open hashing on page_id) → frame, for O(1) lookup and to support multiple buffer pools if needed (e.g., separate pool for WAL, separate for heap, separate for indexes).

**Concurrency (the 64-core problem)**
- **Shared-nothing-ish sharding**: partition the frame table by page-id hash across, say, 64 stripes; each stripe has its own partition latch + small lock-free FIFO for its free list. Hash table lookups take a shared latch on the stripe; modifications take the exclusive latch.
- **Per-page latches** (not per-frame) so readers on the same page don't serialize; page latches are acquired in page-id order to avoid deadlock.
- **Lock-free clock-sweep variant** for victim selection under high contention, falling back to a centralized LRU-K list only when the shared list becomes hot.

**Replacement policy**
- **Clock-sweep with a second-chance bit and a dirty-penalty**: prefer clean frames, and among dirty frames prefer ones with the oldest `flush_lsn` so writeback coalesces. This beats plain LRU for DB workloads because it naturally batches dirty pages and avoids flushing the same page repeatedly.
- **Scan resistance**: a small MRU-ish fraction (~10–15% of frames) reserved for sequentially scanned pages (full table scans, index rebuilds), so they don't evict the OLTP hot set. Alternatively, scan pages get inserted directly into the "victim" position with an eviction penalty.
- **Admission control** for scans: don't buffer a page unless it's been touched ≥1 time and the scan is likely to re-reference it.

**I/O and flushing**
- **Double-write buffering** with a dedicated pool of async I/O threads (io_uring on Linux), depth ~1024 per device — NVMe handles deep queues well, unlike spinning disks.
- **Prefetching**: sequential-scan prefetch and a next-page prefetch hint on index leaf scans (read-ahead 4–16 pages).
- **Checkpointing**: background checkpoints paced by a "dirty fraction" target (e.g., start flushing at 10% dirty, force sync at 20%), with WAL truncation only after checkpoint completes. This bounds recovery time and prevents writeback storms.

**WAL integration**
- WAL lives in its own buffer pool (small, e.g., 1–2 GiB) with append-only, group-commit writes. Data pages are *only* flushed after the corresponding WAL LSN is durable (WAL-before-data rule), which the buffer manager enforces via per-frame LSN tracking.

**Memory budget on 256 GiB**
- ~180–200 GiB for the buffer pool, leaving headroom for the OS (which should *not* be asked to cache the same files — use `O_DIRECT` for data/WAL files to eliminate double caching), query execution memory, and per-connection state.
- `O_DIRECT` also removes the need for `posix_fadvise` tuning and makes fsync semantics explicit.

**Verdict**: reject the mmap proposal for the transactional data path; implement a sharded buffer pool with clock-sweep + dirty-penalty, scan-resistant admission, and async O_DIRECT I/O. mmap can be retained only as a debug/analysis tool for read-only access to cold files.

### Answer B

The workspace is empty, so this is a pure design exercise. Here's my evaluation and design.

## Verdict

**Reject the mmap-the-data-files proposal for this workload.** Use a custom buffer pool with O_DIRECT I/O. mmap is still the right tool for the *WAL*, and it's defensible for read-only/immutable or small datasets — but not for the 2 TB of mutable, transactionally-protected data files.

---

## Why "mmap + OS page cache" fails here

The proposal essentially says "no buffer pool; let the kernel be the cache." That's workable for a streaming or read-only workload, but it breaks in six specific ways for a durable transactional DB:

**1. No control over the eviction policy.** The kernel page cache is a *global* LRU shared with every other process on the box. It has no idea what your hot set is, can't pin pages for you, and can't distinguish "my cold scan data" from "my hot transactions." At 2 TB against 256 GiB RAM, only ~12.5% fits; the cache must be tuned to your working set. A single full table scan will evict your hot set (LRU pollution) and you can't prevent it.

**2. No dirty-page tracking.** With `mmap(MAP_SHARED)`, a modification is just a write to the file; the kernel doesn't tell you which pages *you* dirtied. You'd have to poll via `mincore()` (O(pages), not atomic with the write) to maintain dirty state. That dirty state is what you need for checkpointing, writeback ordering, and knowing what to recover.

**3. No control over writeback.** Checkpointing requires flushing a *specific set* of pages (those with LSN ≤ checkpoint LSN) and then logging the checkpoint. The kernel writeback is asynchronous and unordered — you can only hint (`madvise`, `msync`) or do blocking synchronous `msync`. You cannot guarantee "page on disk is at least as fresh as the log." That's a core WAL invariant you lose.

**4. Memory pressure / OOM / swap risk.** A 2 TB mapping lets the page cache balloon to whatever free memory exists, with no cap. Under pressure the kernel evicts pages from *other* processes or risks a system-wide OOM, and it can swap your hot DB pages. You can't distinguish your hot pages from the rest of the cache.

**5. 64-core page-fault and locking overhead.** Every missing page is a full kernel page-fault path (VM lock, page-table walk, TLB invalidation). At high concurrency this is far more expensive than an in-memory pointer lookup and introduces global kernel lock contention that a user-space buffer pool with fine-grained per-page locks and lock-free structures avoids.

**6. NUMA placement.** Pages are pinned to the socket where they were first faulted in. With 64 cores across multiple sockets, you can't control placement; the custom pool can allocate frames per-node.

This is why every serious transactional engine (InnoDB, PostgreSQL, Oracle) uses a custom buffer pool and `read()`/`write()` (or O_DIRECT) on data files — none mmap their data files for caching.

---

## The buffer management I'd use

### Sizing (256 GiB RAM, 16 KiB pages)

| Component | Size | Notes |
|---|---|---|
| **Buffer pool** | **~224 GiB** | main cache; ~14.68M frames @ 16 KiB |
| WAL (in-mem ring) | ~4 GiB | |
| Redo/undo, hash/index structures | ~8 GiB | |
| OS + kernel + page cache | ~16–20 GiB | leave headroom |
| **Total** | ~256 GiB | |

With a 16 KiB page: **224 GiB / 16 KiB = ~14,680,064 frames.** (If the workload is more scan-heavy, 32 KiB pages halve frame count and metadata overhead — 16 KiB is the safe default for random-access OLTP.)

### Memory layout

Allocate the pool as **one anonymous `mmap(MAP_PRIVATE|MAP_ANONYMOUS)` region** (~224 GiB), not a file mapping. Subdivide into 16 KiB frames. Use `madvise(MADV_WILLNEED)` to pre-fault. Anonymous memory means the OS can't evict/swap your frames and you own the lifetime of every page.

**Frame structure** — the metadata is embedded in the first 64 bytes of each page (no separate allocation):

```
struct frame {
    uint64_t  lsn;          // LSN of last modification (0 = clean/never)
    uint32_t  pin_count;    // atomic reader pin
    uint32_t  lock;         // per-page spinlock (4B)
    uint8_t   dirty : 1, flushing : 1, valid : 1;
    uint8_t   age;          // for LRU clock
    uint32_t  block_id;     // disk block number
    uint32_t  next_free;    // free-list / LRU link
    uint8_t   data[16 KiB - 64];
};
```

### Lookup: block_id → frame

A **sharded open-addressing hash table** (e.g., 2²⁵ slots, 4-byte frame-index entries, ~128 MB, ~0.44 load factor). Sharded across 256–1024 buckets so 64 cores don't all contend on one lock. Insert/lookup is a pointer chase — no system call, no page fault.

### Allocation & eviction (two-level LRU)

`get_page(block_id)`:
1. Hash lookup. Hit → `pin_count++`, return pointer.
2. Miss → get a free frame (or pick a victim):
   - **Cold → Hot two-level LRU**: a page loaded from disk starts in the *cold* list. On first access it's promoted to *hot*. Cold pages are evicted first. This directly prevents a large scan from thrashing the hot set.
   - **Clock** is a lighter alternative; two-level LRU is better for mixed workloads.
3. **Dirty victim** → hand to the flusher (below). The requesting thread either waits on the frame's condition (bounded) or uses the InnoDB-style **copy-on-write** (copy old contents into the frame, flusher writes the old contents to disk). I'd use copy-on-write to avoid the reader blocking on disk.
4. `pread` the block into the frame (O_DIRECT), set header, insert into hash table, return.

### I/O: O_DIRECT

Open data-file fds with **O_DIRECT**. Both buffers (16 KiB frames) and file offsets (multiples of 16 KiB) are naturally aligned. This **bypasses the kernel page cache entirely** — no duplicate cache, writeback fully under your control.

### Concurrency (64 cores)

- **Per-page locks** (4-byte spinlock) — fine-grained, no global lock.
- **Sharded hash table** — avoids a single hot bucket.
- **Atomic pin counts** — a page is never evicted while pinned; readers take a snapshot pin.
- **Epoch/hazard-pointer reclamation** for hash entries and the victim list (no ABA, no global locks).
- **Per-thread direct-mapped cache** (e.g., 256 frames) for the hottest pages — drastically cuts cross-core contention on the shared table and locks.

### WAL integration (the durability contract)

- Every page modification writes a WAL record (page ID + LSN + delta or image). The frame stores `lsn` of its last change.
- **A page is "consistent" when its on-disk state has LSN ≥ its in-memory LSN.** The WAL is what makes this safe on crash.
- **Flushers** (a pool of ~8–16 threads, matching NVMe queue depth): a dirty-page queue ordered by LSN (or time-dirtied). The flusher does `pwrite` (O_DIRECT). **Crucially: data pages are never `fsync`'d** — only the WAL is `fsync`'d. That's your durability point; data flushes can lag.
- **Checkpoint**:
  1. Pick checkpoint LSN = current log position.
  2. Force-flush all dirty pages with `lsn ≤ checkpoint LSN` (walk dirty list).
  3. Log a checkpoint record (LSN + dirty-page list).
  4. Now any page with LSN ≤ checkpoint LSN is guaranteed on disk; newer pages are recovered from the WAL.
- **Recovery**: on startup, read the WAL from the last checkpoint and apply redo records to the buffer pool (read page → apply delta → dirty). The buffer manager's normal read/write path handles this.

### Recovery + crash safety summary

The buffer pool owns all page lifetimes and writeback; the WAL owns durability. A crash loses only unflushed data pages, which the WAL replays. Because you control writeback, you can guarantee the on-disk state never regresses below the log's committed state.

---

## When mmap *is* the right call

To be fair, mmap is genuinely correct for:
- **The WAL itself** — mmap the WAL file as a ring buffer (append-only, DB controls all writes, no eviction concerns).
- **Read-only / immutable data** (e.g., pre-built columnar/analytics files) where the OS page cache is fine.
- **Small datasets** that fit entirely in RAM.

But for the 2 TB of *mutable, transactionally-protected* data files, the lack of cache-policy control, dirty-tracking, and writeback control is disqualifying.

---

## Bottom line

| | mmap + page cache | Custom buffer pool |
|---|---|---|
| Cache policy | Global LRU, no pinning | Two-level LRU, hot/cold, per-node |
| Dirty tracking | None (poll `mincore`) | Native per-frame dirty/LSN |
| Writeback control | Unordered, kernel-driven | LSN-ordered, checkpoint-driven |
| Checkpoint consistency | Not guaranteed | Guaranteed |
| Memory cap / OOM | No cap, OOM risk | Fixed 224 GiB, no swap |
| 64-core scalability | Kernel fault locks | Per-page locks, sharded table, per-thread cache |
| I/O | Buffered (dup cache) | O_DIRECT, aligned |

**Design: ~224 GiB anonymous-mmap buffer pool, 16 KiB frames, sharded hash table, two-level LRU, O_DIRECT I/O, per-page locks, LSN-ordered flusher threads (no data-page `fsync`), WAL-ordered checkpoints, and WAL-based recovery.** Keep mmap for the WAL and any read-only data.

### Answer C

# Evaluating the mmap Proposal

## What mmap actually buys you
- **No double buffering**: data lives in the kernel page cache, so there's one copy of pages, not two (user-space buffer pool + page cache).
- **Simplicity**: pointer arithmetic instead of copy-in/copy-out; the kernel handles readahead and writeback.
- It *can* work — MonetDB, SQLite (`mmap_size`), and RocksDB's optional `mmap_read_only` use it.

## Why "let the OS page cache do all caching" fails here
The core problem: **your 2 TB dataset exceeds 256 GiB RAM, so the cache policy *is* the product**, and mmap hands that policy to the kernel, where you can't control it.

| Problem | Consequence for a transactional DB |
|---|---|
| **No scan resistance** | Kernel eviction is global file-level recency. One analytics scan or index build evicts the OLTP hot set; cache thrashes. You can't pin B-tree internals or mark a page "don't evict." |
| **Dirty-page opacity** | The DBMS can't know which pages are dirty or when they'll be written back. **You cannot safely truncate the WAL** — the standard checkpoint trick (purge WAL once all pages ≤ checkpoint LSN are flushed) is impossible without tracking flushes yourself, at which point you've rebuilt most of a buffer manager anyway. |
| **Uncontrolled I/O** | No batching, no ordering, no priority. Kernel writeback threads cause unpredictable latency spikes; NVMe's queue depth goes unused because you can't drive deep async queues deliberately. |
| **Page-fault overhead & contention** | Every access risks a minor fault (~µs each). On 64 cores, faults serialize on `mmap_lock`/page-table locks (TLB shootdowns), which is exactly where a 64-core box gets hurt. |
| **SIGBUS risk** | File truncation or a full disk mid-fault kills the process. With 2 TB on NVMe, ENOSPC handling becomes a crash path. |
| **No durability ordering** | WAL `fsync` and data-page writeback are decoupled; you can't enforce WAL-before-data or group-commit cleanly around kernel-managed writes. |
| **Cache pollution** | You can't separate "keep this" from "scan once" — every byte competes on the same terms. |

**Verdict:** mmap is fine for read-mostly or workload-controlled systems. For a durable, mixed OLTP/transactional store on a dataset 8× larger than RAM, it's the wrong trade — you surrender exactly the controls (eviction, dirty tracking, checkpointing, I/O scheduling) that make a storage engine correct and fast.

---

# Recommended Design: Managed Buffer Pool + O_DIRECT + io_uring

## 1. Memory layout
- **Buffer pool: ~160–192 GiB** (65–75% of RAM), rest reserved for the OS, per-connection memory, sort/hash operators, and WAL buffers.
- **Page size: 8–16 KB**, page-aligned buffers so `O_DIRECT` works without alignment hacks.
- Use **`O_DIRECT`** (or `io_uring` with fixed buffers): bypass the page cache entirely → no double buffering, no kernel interference, and NVMe is fast enough that the copy cost is irrelevant at this scale.

## 2. Buffer pool internals
- **Partitioned hash table** of page descriptors keyed by `(file_id, page_no)`, sharded across **64–256 partitions** (one per core group) to avoid a global latch on 64 cores.
- Each page: **pin count, dirty bit, oldest-modification LSN** (this LSN is what makes checkpointing and WAL truncation possible).
- **Steal / no-force** policy: buffer can be evicted before commit (WAL guarantees recovery), commits don't force data pages to disk.

## 3. Replacement policy — scan resistance is mandatory
- **Clock-Pro / LRU-K / 2Q** rather than plain LRU, plus **midpoint insertion** (InnoDB-style: new pages enter at the "cold" end, only promoted on re-reference) so sequential scans can't flush the hot set.
- **Pin** critical pages permanently: B-tree roots, metadata, catalog pages.
- Optional: separate small **scan-resistant admission window** for bulk scans so they don't touch the main pool.

## 4. I/O path
- **`io_uring`** with per-core submission queues — NVMe loves deep async queues; this is the single biggest latency/throughput win on a 64-core box.
- **Group commit for WAL**: batch `fsync`/`fdatasync` calls; on NVMe a single sync is ~10–50 µs, group commit amortizes it across many transactions.
- **Dirty-page throttling**: a background flusher that keeps the dirty ratio bounded (e.g., ≤ 25%) so checkpoints don't become write storms.

## 5. Checkpointing & WAL integration (the part mmap can't do)
- **Fuzzy/incremental checkpoints**: record a checkpoint LSN; flush dirty pages whose oldest-modification LSN ≤ checkpoint LSN; once done, **truncate WAL before that LSN**.
- This is only possible *because* the buffer pool tracks per-page flush state — the direct payoff of rejecting mmap.
- WAL itself: **append-only, `O_DIRECT`, never mmap'd**, on its own device/region if possible.

## 6. Concurrency & locality
- **Latch per partition**, not per page-set; use lock-free pin/unpin counters where possible.
- **NUMA-aware**: if 64 cores span sockets, give each NUMA node a buffer-pool slice and prefer locally-allocated pages.
- **Prefetching**: sequential detection + linear prefetch on index/range scans, issued through the same `io_uring` ring.

## 7. When I'd reconsider mmap
Only if the workload were **read-mostly, append-heavy, or analytical** with a working set that comfortably fits RAM, or if you adopted an LSM design where immutable sorted runs make kernel-managed caching more tolerable. Neither applies to a durable transactional store here.

---

**Bottom line:** with 2 TB of data against 256 GiB of RAM, cache management *is* the performance and correctness story. mmap outsources it to a policy you can't tune, can't checkpoint against, and can't protect from scans. A sharded buffer pool with scan-resistant replacement, `O_DIRECT`, `io_uring`, and LSN-tracked dirty pages gives you the control the workload demands — and it's what every production transactional engine (InnoDB, PostgreSQL shared buffers) converges on for the same reasons.

### Answer D

# mmap for a 2 TB Transactional Database: Evaluation

## Evaluating the mmap Proposal

**Proposal:** Memory-map the 2 TB data files and rely on the OS page cache for all caching.

**Verdict: This is a poor choice for a transactional DB on this hardware.** Here's why:

### Problems with mmap in this setting

| Problem | Detail |
|---------|--------|
| **I/O scheduling is opaque** | The kernel evicts pages by LRU-like heuristics. You cannot prioritize which pages matter (hot B-tree internals vs. cold scan data). A single large sequential scan will flush the entire page cache, evicting everything a concurrent OLTP workload needs. |
| **Dirty page management** | mmap writes dirty pages asynchronously. The kernel decides when to flush. You cannot coordinate flush ordering with WAL writes, making WAL-based recovery correctness harder to reason about. `msync()` is per-range, adds syscalls, and doesn't give you global flush ordering. |
| **No write-ahead ordering** | WAL durability requires: write WAL → flush WAL → apply to data pages. With mmap, data pages may be flushed to disk at any point by the kernel. If the data-page flush and WAL flush aren't ordered, recovery breaks. You'd need to `msync()` and fence carefully, losing the simplicity that motivated mmap. |
| **Page faults are latency spikes** | Each page fault is a trap into the kernel, potentially triggering disk I/O synchronously. On a 64-core server with 2 TB of data, the page cache (at most ~256 GiB, realistically less due to overhead) covers only ~12% of the dataset. Random reads cause constant faults. Tail latency is unbounded and unpredictable. |
| **Signal / error handling** | A page fault to a deleted or truncated file delivers SIGBUS. Handling this in a 64-core, multi-threaded DB is painful. |
| **Address space pressure** | Mapping 2 TB requires huge address-space reservations and TLB management. Even with 64-bit, THP/hugepage configuration adds complexity. |
| **No admission control** | Every accessed page enters the cache. You can't implement policies like "only cache pages for the next N seconds of expected reads." |

### When mmap *does* make sense
- Analytical / read-only workloads with mostly-sequential access.
- OS caching is sufficient and simplicity is prized.
- Not our case: transactional, WAL-ordered, random I/O, durability-critical.

---

## Proposed Buffer Management Design

### 1. Architecture: User-Space Buffer Pool

```
┌─────────────────────────────────────────────┐
│           Transaction Layer                  │
├─────────────────────────────────────────────┤
│  Buffer Pool Manager (user-space cache)      │
│  - Fixed-size pages (8 KiB or 16 KiB)       │
│  - Hash table: (file_id, page_no) → frame   │
│  - Eviction: Clock-Sweep / 2Q               │
│  - LRU write list → flusher threads          │
│  - Pin/unpin, WAL-ordered flush protocol     │
├─────────────────────────────────────────────┤
│  WAL Manager + Flusher Threads               │
├─────────────────────────────────────────────┤
│  NVMe I/O (direct I/O, io_uring)            │
└─────────────────────────────────────────────┘
```

### 2. Key Design Decisions

**Page size: 8 KiB** (smaller than NVMe page granularity, allows flexible I/O patterns). A 2 TB dataset ≈ 268M pages. At 8 KiB/page, we can't cache everything in 256 GiB RAM, but the working set is likely much smaller.

**Buffer pool size: ~192 GiB** (leaving ~64 GiB for WAL buffers, query memory, OS overhead). This is a user-space cache, not mmap.

**I/O: O_DIRECT + io_uring** on NVMe. This bypasses the page cache entirely, avoiding the "double caching" problem. io_uring gives async, batched I/O with minimal syscalls—critical on 64 cores.

### 3. Eviction Policy: Clock-Sweep

- Each frame has a **reference bit** and a **dirty bit**.
- A clock hand sweeps frames. On eviction:
  - Reference bit set → clear it, skip.
  - Reference bit clear, dirty → write to disk, add to write list, evict.
  - Reference bit clear, clean → evict immediately.
- This approximates LRU with O(1) per eviction, better than strict LRU which suffers scan pollution.

### 4. Write Ordering Protocol (WAL-safe)

```
Transaction commit:
  1. Append WAL record to WAL buffer
  2. Pin WAL frames
  3. fsync() WAL segment         ← WAL is durable
  4. Release WAL pins
  5. Data pages remain dirty in buffer pool
     → flushed lazily by flusher threads
     → on crash: replay WAL from last checkpoint
```

The key invariant: **a data page flush is safe any time *after* the corresponding WAL record is durable**. This is the standard ARIES-style WAL rule. mmap can't enforce this cleanly; our buffer pool can, via explicit flush ordering and WAL log sequence number (LSN) tracking per page.

### 5. Concurrency

- **Latch coupling / lock latching** on hash buckets for page lookup.
- **Partitioned hash table** (e.g., 64 partitions, one per core) to reduce contention.
- **Flusher threads**: 4–8 background threads that drain the write list. They use `io_uring` for async batched writes.
- **Reader/writer separation**: read-pinned frames allow concurrent readers; writers must acquire exclusive latches.

### 6. Checkpointing

- Periodic checkpoint writes a consistent snapshot marker to the WAL.
- Fuzzy checkpointing: pages can be dirty at checkpoint time; recovery replays from the checkpoint start.
- No need to flush all dirty pages at checkpoint → avoids latency spikes.

### 7. Recovery

- On crash: scan WAL from last checkpoint.
- For each data page on disk, compare its LSN to the WAL record's LSN.
- Redo all WAL records with LSN > page's LSN.
- This is only safe because we control flush ordering via the buffer pool.

### 8. Why This Beats mmap Here

| Dimension | mmap | Buffer Pool |
|-----------|------|-------------|
| Eviction control | Kernel LRU, scan pollution | Clock-Sweep with pin-awareness |
| Write ordering | Uncontrolled kernel flush | WAL-safe, LSN-tracked |
| Latency | Page fault spikes | Async io_uring I/O, predictable |
| Memory budget | Shared page cache, unbounded | Explicitly bounded (192 GiB) |
| Durability | Hard to guarantee WAL order | First-class WAL integration |
| Scalability | TLB contention, SIGBUS risk | No signals, no address-space issues |

---

## Summary

mmap is a convenient abstraction for read-mostly workloads, but it's fundamentally hostile to a transactional database that needs WAL-ordered durability, predictable latency, and scan-resistant caching. The right design is a **user-space buffer pool with O_DIRECT + io_uring, Clock-Sweep eviction, LSN-based flush ordering, and ARIES-style recovery**. This gives full control over the cache, deterministic write ordering, and predictable performance on 64-core NVMe hardware.

### Answer E

# Evaluating the mmap Proposal for a 2 TB Transactional Database

## Short answer
The colleague's proposal is **workable but risky as the *sole* mechanism**. It's a reasonable foundation for parts of the system (e.g., read-heavy analytics or the append-only log), but as the *entire* buffer strategy for a transactional store it has serious problems. I'd use **mmap selectively plus an explicit buffer pool** for the hot paths, or a pure explicit buffer pool — and I'd justify the choice concretely below.

---

## Problems with "mmap everything, let the OS page cache handle it"

### 1. The page cache is unmanaged and shared
- The OS decides eviction, not the database. With 256 GiB RAM vs 2 TB data, the cache hit ratio depends entirely on the kernel's LRU-ish heuristics, which are tuned for *filesystem* workloads, not DB access patterns (e.g., index scans pollute the cache; a big sequential scan evicts the B-tree hot pages).
- Other processes (or a second DB instance, or backups) can steal cache. You get **no isolation and no admission control**.
- An explicit buffer pool lets you implement scan resistance (e.g., LRU-K, a clock sweep with a "pin" flag, or separate pools for hot data vs. scans).

### 2. Durability / WAL interaction is the killer issue
This is the strongest technical argument:

- **`msync()` is slow and coarse.** To make a dirty page durable you must call `msync(MS_SYNC)`, which flushes by *range*, not by page, and forces writeback of everything dirty in that range — you lose control over *what* gets flushed and in *what order*.
- **WAL ordering requires ordered flushing.** With a WAL, you must guarantee the log is on stable storage *before* the corresponding dirty data pages. With mmap, flushing a specific data page is not cleanly expressible: `msync` on the data file may flush *more* than you want, and you can't easily flush "pages X, Y but not Z" without flushing whole address-space ranges.
- **No doublewrite / atomicity control.** Crash consistency (torn page prevention, group commit, ordered writes via `fdatasync`) is far easier with explicit `pwrite()` where you control offsets, sizes, and ordering.
- **The WAL itself under mmap is dangerous.** The one place mmap *is* sometimes used (WAL) requires `msync` per commit — that's exactly the latency-sensitive path where you want control.

### 3. Crash recovery and page-state tracking
- With mmap you have **no cheap way to know which pages are dirty** or when they became dirty. You can't maintain a dirty-page list or redo/undo tracking against pages you don't own.
- You can't implement **checkpointing** (flushing a bounded set of dirty pages) or **fuzzy checkpointing** cleanly.

### 4. Performance pitfalls at this scale
- **Page faults on first touch.** Reading a 2 TB file via mmap means millions of minor/major page faults; fault overhead (kernel entry, page table updates, zero-filling, TLB shootdowns) is significant and unpredictable.
- **TLB pressure.** 2 TB mapped = 2 TB/4 KiB = ~500M pages. Even with hugepages, TLB miss rates hurt on random-access OLTP workloads.
- **Random I/O amplification.** OLTP does random 8–16 KiB accesses. The kernel's readahead heuristics are wrong for this, causing wasted I/O. Explicit I/O lets you read *exactly* the page you need.
- **Write amplification from `msync` granularity.** You may flush far more than intended.

### 5. Operational problems
- **Memory accounting is opaque.** The page cache is reclaimable, but the DB can't tell how much of its working set is actually resident, making capacity planning and eviction policy impossible.
- **No backpressure.** If the page cache thrashes (working set ≫ RAM), the DB has no lever — no way to deprioritize scans or shed load.
- **NUMA.** With 64 cores, likely multi-socket/NUMA. The kernel's page placement is not DB-aware; explicit pools let you do NUMA-aware allocation.

---

## The design I'd use instead

### Core: an explicit buffer pool (buffer pool manager)

**1. Page size and file layout**
- 16 KiB pages (align with NVMe erase blocks / filesystem block size; good for 64-core parallelism and cache lines).
- Each data file = a sequence of fixed-size pages; page ID = (file, slot) computed as `offset / page_size`.

**2. Buffer pool structure**
- Hash table: `(file_id, page_no) → frame pointer` for O(1) lookup.
- **Clock-sweep (second-chance) replacement** over frames, with a **pin count** per frame.
- Frames organized into **multiple pools/buffers** to isolate workloads:
  - **Hot data pool** (protected from scans),
  - **Scan/sequential pool** (admit with low priority),
  - **Index/internal-node pool**.
- This gives **scan resistance**: a full-table scan can't evict the OLTP working set.

**3. Dirty page management & WAL integration**
- Dirty flag + LSN per frame. Dirty frames go on a **flush list**.
- **Checkpointing:** periodically write a bounded number of dirty frames (rate-limited `pwrite`/`fdatasync`) to keep the recovery horizon tight.
- **WAL protocol:** log record forced to stable storage (`fdatasync` on the WAL fd, with group commit) *before* the corresponding dirty page is ever flushed. Because I/O is explicit, this ordering is trivial to enforce.
- **Doublewrite buffer** (or rely on the NVMe's atomic write / filesystem support) to prevent torn pages, since 16 KiB > typical 4 KiB atomicity.

**4. I/O**
- Use **`O_DIRECT` + explicit `pwrite`/`pread`** (or `io_uring` for async submission on 64 cores) to bypass the page cache entirely — *you own caching*, so you avoid double buffering and the kernel fighting your eviction policy.
- Async I/O (`io_uring`) so a single core can keep many pages in flight; NVMe does 100k+ IOPS per device, so queue depth matters.
- Batch flushes: coalesce adjacent dirty pages into larger writes to reduce I/O count.

**5. Sizing & admission**
- With 256 GiB RAM, reserve ~128–160 GiB for the buffer pool (leaving room for WAL, OS, connections, sort/hash memory). That's ~8–10M 16 KiB frames — a large working set, but still ≪ 2 TB, so the pool is essential.
- **Admission policy:** newly-read pages enter at "cold" priority; promote on second reference (LRU-K style). This protects the pool from scan pollution.

### Where I *would* still consider mmap (the nuanced part)
- **The WAL as a memory-mapped ring buffer** for *append* speed is acceptable *if* you `msync` per commit group — but I'd prefer explicit `pwrite` + `fdatasync` for ordered durability and easier group commit. I'd generally avoid it.
- **Read-only analytical replicas or a columnar/analytics tier** where the working set is stable, scans dominate, and durability isn't per-page — mmap is fine there, and it saves implementing a second I/O path.
- Not for the OLTP data files.

---

## Summary table

| Concern | Pure mmap + page cache | Explicit buffer pool + O_DIRECT |
|---|---|---|
| Eviction control | ❌ OS decides | ✅ Clock sweep, pinned, per-pool |
| Scan resistance | ❌ | ✅ Separate scan pool |
| WAL ordering / durability | ❌ coarse `msync`, unsafe | ✅ explicit ordered `pwrite`+`fdatasync` |
| Dirty-page tracking | ❌ | ✅ dirty list + LSN |
| Checkpointing | ❌ hard | ✅ bounded flush |
| Page-fault / TLB overhead at 2 TB | ❌ significant | ✅ none (O_DIRECT) |
| Memory accounting | ❌ opaque | ✅ explicit frame counts |
| NUMA / 64-core tuning | ❌ | ✅ possible |
| Implementation complexity | ✅ low | ❌ higher |

**Verdict:** Reject "mmap everything." Use an explicit, pinned-and-clock-swept buffer pool with `O_DIRECT`/`io_uring` I/O, a scan-resistant multi-pool design, and strict WAL-before-data flushing. The extra engineering buys you the durability ordering, eviction control, and scan resistance that a transactional DB on 2 TB / 256 GiB simply needs.

### Answer F

Empty workspace — this is a pure design exercise. Here's the full evaluation and design.

# Evaluating the mmap / OS page cache proposal

**Verdict: reject as the primary mechanism.** mmap is fine as a *detail* (e.g., mapping the buffer pool itself), but "let the OS page cache do all caching" is wrong for a 2 TB, 256 GiB, 64-core transactional engine with WAL durability.

## Why the OS page cache can't do the job

1. **The cache can't hold the dataset, and the DB can't steer it.** 2 TB vs. 256 GiB is an 8:1 mismatch. The kernel evicts with its own LRU that knows nothing about your transactions, hot/cold data, free space, or scan patterns. A page you need next can be evicted by an unrelated access, turning a cache hit into a mid-transaction disk read — unbounded latency spikes with no knob to fix it.

2. **No control over flush timing.** The kernel writes dirty pages when *it* feels like it. POSIX `fsync` is per-file, not per-page/per-range, so you cannot flush exactly the pages you modified, cannot tie flushes to commits or checkpoints, and cannot bound dirty-page age. Commit latency and checkpoint semantics become uncontrollable.

3. **WAL/checkpoint integration breaks.** In a WAL design, data pages are *not* the source of truth — the WAL is. Relying on the page cache means you can't do a controlled checkpoint (flush specific dirty pages, then truncate WAL). After a crash you'd replay the entire WAL since the last kernel flush instead of only the post-checkpoint tail — slow and unbounded recovery.

4. **Double caching and memory pressure.** The 256 GiB is shared with the kernel, other processes, and your WAL. The kernel can reclaim page cache under arbitrary pressure; you can't pin hot pages, can't pre-load them, and can't evict cold pages on your schedule.

5. **Generic read-ahead.** Kernel read-ahead is blind sequential prefetch. You can't express "prefetch the next N pages for this index scan" or avoid prefetching during a random workload.

6. **No memory-layout control.** The cache is 4 KiB pages; a user-space pool can use huge pages and a contiguous layout, cutting TLB pressure.

**When mmap *would* be justified:** dataset that fits comfortably in RAM, read-only/analytics workload, or simplicity as an explicit priority. None of those hold here. (Note the industry consensus: even PostgreSQL and InnoDB, which benefit from the OS cache, run their own buffer pools in user space for exactly these control reasons.)

# My buffer management design

**Architecture:** two separate subsystems with clear responsibilities.

```
        ┌─────────────────────────────────────────────┐
        │            Buffer Pool (~200 GiB)           │
        │  user-space, huge pages, O_DIRECT I/O      │
        │  page-dir hash + LRU list + writeback      │
        └──────────────┬──────────────────────────────┘
                       │ read/write (io_uring, O_DIRECT)
        ┌──────────────▼──────────────────────────────┐
        │            Data file (2 TB, NVMe)           │
        └─────────────────────────────────────────────┘

        ┌─────────────────────────────────────────────┐
        │            WAL (O_DIRECT, group fsync)      │
        │  durability point; checkpoints; recovery    │
        └─────────────────────────────────────────────┘
```

Key decision: **O_DIRECT on the data files** so the OS page cache is bypassed entirely. The buffer pool is the *only* cache — no double caching, fully deterministic I/O. The cost (extra kernel alignment checks, no free cache) is paid in a well-designed io_uring path and is standard practice for high-performance engines.

## 1. Sizing

| Component | Size | Notes |
|---|---|---|
| Buffer pool | ~200 GiB (~80% of RAM) | Tune to working set; monitor hit rate |
| Page/frame size | 32 KiB | Power of two, sector-aligned; ~6.5M frames |
| Page directory | ~1.5 GiB hash map | up to ~67M page IDs for full 2 TB |
| Per-core private cache | 64 × 1–4k frames | Reduces global lock traffic |
| WAL buffer + process + OS | ~20–40 GiB remainder | WAL buffer ~1–2 GiB |

## 2. Frame and directory layout

Each frame: page ID (8 B), dirty flag, clock/reference bit, last-access timestamp, 32 KiB payload. A **per-frame spinlock** protects the page content; pool bookkeeping (directory, LRU list) uses striped locks. No global lock on the hot path.

## 3. Eviction: clock algorithm with clean/dirty split

Single circular LRU list + clock hand. On eviction:

- **Clean frame** → free the frame, remove page ID from directory. O(1).
- **Dirty frame** → hand to the write-back thread, clear the dirty flag, leave the frame in the list; a later pass evicts it now-clean.

Background write-back keeps the clean list populated, so synchronous dirty-page writes (blocking the foreground) only happen when the clean list is exhausted — a rare, heavy-write-only case.

## 4. Write-back and write coalescing

A small pool of I/O threads runs **io_uring** for all data reads/writes. Dirty pages are written back on:
- dirty-ratio threshold (~15–20% of pool), or
- a periodic timer.

Contiguous dirty pages are coalesced into larger O_DIRECT writes (512-byte alignment respected), cutting syscall/queue-submission overhead. Writes are async; the foreground thread never blocks on data writes in the normal path.

## 5. WAL integration and durability

- Every write is **WAL-logged before the page is treated as committed** (classic WAL ordering).
- **Group commit**: batch N commits into one WAL `fsync`. This is the actual durability point and dominates commit latency; group commit amortizes it to ~sub-ms at high throughput.
- **Checkpoints**: every ~30–60 s (or every X MB of WAL), flush *all* dirty data pages to disk and append a checkpoint record. Old WAL segments are then recycled. **Recovery time is bounded by the post-checkpoint WAL tail**, not the whole log.

## 6. Concurrency for 64 cores

- **Per-core private cache** (small LRU per thread, ~1–4k frames): the majority of accesses hit locally with zero global contention.
- **Per-frame spinlocks** on the global pool for page content.
- This combination is what makes the global pool scale to 64 cores without a bottleneck lock; the per-core layer is the key trick.

## 7. Read-ahead

Workload-aware, DB-driven prefetch (e.g., sequential index/heap scans prefetch the next N pages), issued into the io_uring ring — replacing the kernel's blind sequential read-ahead with something that matches access patterns.

## 8. Memory

Allocate the buffer pool and WAL buffer with **huge pages (1–2 MiB)**: contiguous layout, fewer TLB misses, no per-page faults at startup.

## 9. Recovery

On startup: open data file O_DIRECT, locate the last checkpoint in the WAL, replay only the post-checkpoint WAL tail, applying records to buffer pool pages and rebuilding in-memory state. Log-based (change) records + checkpoints keep replay fast — typically seconds, not the minutes you'd get replaying a multi-GB WAL.

## Comparison

| Aspect | mmap + OS page cache | User-space buffer manager (above) |
|---|---|---|
| Cache policy control | None (kernel LRU) | Full: pin, evict, prefetch, coalesce |
| Double caching | Yes — wastes RAM | No — O_DIRECT bypasses kernel cache |
| Flush timing | Uncontrolled by kernel | Tied to commits/checkpoints |
| Checkpoint/recovery | Weak — full WAL replay | Bounded — checkpoint-truncated replay |
| Read-ahead | Generic sequential | Workload-aware |
| Latency spikes | Unbounded (evictions) | Bounded by design |
| 64-core scaling | Kernel-internal locking | Per-frame locks + per-core caches |
| Memory layout | 4 KiB pages | Huge pages, contiguous |
| Complexity | Low | High — but that complexity is what the workload demands |

**Bottom line:** the colleague's design is simple and "works," but it hands the most performance-critical resource in the system — the cache — to a component that has no idea about transactions, durability, or your workload. The extra complexity of a user-space buffer pool is not optional here; it's where the durability story, the checkpoint/recovery story, and the 64-core scaling story all live.
