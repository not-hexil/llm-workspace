# Task an-02-lfs

## Prompt

Design a log-structured file system for a 2 TB zoned NVMe SSD (ZNS). Facts:
  - Zones are 64 MiB and must be written sequentially; a zone must be reset before it is rewritten.
  - The device allows at most 14 zones open for writing at once.
  - The expected steady state is 85 % full, with a mix of small hot files and large cold media files.
  - There is no power-loss capacitor; the system must survive power cuts at any moment.
Cover the on-disk layout, metadata and inode lookup, the write path, segment cleaning, crash recovery,
and how you would validate it.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Segments are written sequentially inside zones (one or more segments per 64 MiB zone); cleaning frees whole zones and ends with a zone reset; no in-place or out-of-order writes
2. Respects the 14-open-zone limit: bounds the number of concurrent logs (e.g. hot/warm/cold data and metadata) and reserves zones for cleaning and metadata
3. Quantifies cleaning cost at 85 % utilisation (about 1/(1-u) ≈ 6.7× write amplification for uniform greedy) and lowers it with hot/cold separation and cost-benefit victim selection
4. Crash safety without a capacitor: two alternating checkpoint regions with sequence numbers and checksums, roll-forward from the last checkpoint, explicit flush before a checkpoint is considered durable
5. Inode map (or equivalent indirection) so moved blocks do not cascade rewrites up the tree
6. Validation: power-cut injection at arbitrary write points, fsck-style invariant checker, long-running fill/delete workloads at 85 %

## Answers

### Answer A

# ZNS Log-Structured File System Design

**Capacity facts:** 2 TiB ÷ 64 MiB = **32,768 zones**. At 85 % full, ~4,900 zones (~307 GiB) are free — that's the GC headroom budget.

---

## 1. On-Disk Layout

All structures live in zones; nothing is written in place except zone resets.

| Region | Zones | Purpose |
|---|---|---|
| Superblock ring | 4 fixed zones (head + tail) | Redundant superblocks, alternating, sequence-numbered, CRC'd |
| Checkpoint zones | 2–4 | Periodic full metadata snapshots (append-only) |
| Hot log zones | dynamic pool | Small-file data + inode/dir metadata records, interleaved |
| Cold log zones | dynamic pool | Large media-file extents, one file per zone where possible |
| Free pool | remainder | Zones available for allocation/reset |

- Every record: `{magic, type, length, seq, CRC32C, payload}`. Payload checksums give end-to-end integrity.
- **Zone-append is the atomicity primitive.** A zone-append either fully lands (write pointer advances, data visible) or is lost entirely. No FUA/flush needed; no capacitor needed.
- Zone classes are tagged in zone metadata so GC can pick homogeneous victims and so hot/cold never mix in one zone.
- Small files (< ~4 KiB) are **inlined** into their inode record — one append, one read.

## 2. Metadata & Inode Lookup

- **Inode map:** checkpoint stores `inode# → (zone, offset, version)`. Log records of type `INODE` supersede entries. On mount: load latest checkpoint, replay log records after it, rebuild in-memory hash map.
- **Directories:** name→inode records in the log; small dirs fully inline in one record, large dirs split into chained records. Lookup = scan latest dir version (cached in memory after mount).
- **Extents:** `(file, logical_off, len, phys_loc)` records. Data records carry a back-pointer to their owning extent so GC can verify liveness.
- **Liveness for GC:** F2FS-style — during cleaning, scan the checkpoint+replayed extent tree to mark live records; per-zone header caches type/generation/commit-time to prune candidates cheaply.

## 3. Write Path

1. Buffered writes coalesce into transactions in memory.
2. Flush order per transaction: **data records → extent/inode records → commit marker** (all via zone append). Each append is atomically durable on return, so `fsync` = wait for outstanding appends. No cache flush, no capacitor.
3. **Open-zone budget (≤14):** keep ~2 hot, ~2 metadata, ~2 large-file, 1 checkpoint, rest closed. Rotate: close a zone at ~90 % full, open a fresh one from the free pool. Never exceed the limit; track active count.
4. **Large media files** get a dedicated cold zone (whole file if ≤64 MiB, else sequential zones) — keeps reads sequential and keeps cold data out of hot zones.
5. **Transaction visibility:** a transaction is valid only if its commit marker was appended. Crash mid-batch leaves orphaned data (unreferenced, reclaimed by GC) — never visible corruption.
6. Truncate/unlink append a `TRUNCATE`/`FREE` record; crash before it = old state, crash after = new state. Both consistent.

## 4. Segment Cleaning

- **Selection:** cost-benefit score = `live_bytes × age × type_weight`. Prefer cold zones (media files have low churn → high live ratio, cheap wins). Greedy: pick candidate maximizing live bytes; skip if live ratio < threshold.
- **Process:** read live records → re-append into a fresh open zone (grouped by type) → append updated extent/inode records + commit → mark old zone reset-pending → **reset** once all references are gone (generation/refcount check).
- **Steady state at 85 %:** maintain free-pool low/high watermarks; throttle ingestion when pool drops below low watermark so cleaning always has somewhere to write. Cold/hot separation keeps WAF low because cold zones are rarely rewritten and hot zones stay dense.
- **Read errors:** ZNS read-only zones are a feature — mark the zone read-only, immediately migrate surviving data, surface per-file errors.

## 5. Crash Recovery

Power cut at any instant; recovery relies on append atomicity + CRC + sequence numbers.

1. Scan superblock ring → pick highest valid sequence.
2. Load latest valid **checkpoint** (each checkpoint is one atomic append).
3. Scan log zones after checkpoint position: decode records, verify CRC + sequence; **stop at first gap/CRC failure**; discard any transaction lacking a commit marker.
4. Rebuild inode map, directories, free-zone bitmap.
5. **Reconcile with device:** walk data zones; compare zone write pointer against last committed record. Garbage past the commit point is reclaimed by resetting those zones (free, no data loss).
6. Superblock updates go to the alternate zone via append; old copy stays valid if a cut hits mid-update.

Replay time is bounded by checkpoint frequency (e.g., every 30 s / 1,000 transactions), so recovery stays fast even at 85 % full.

## 6. Validation

**Crash consistency (the critical one):**
- Fuzz loop: run workload (fsstress/fio mixed small+large) under QEMU NVMe-ZNS emulation; kill the VM at random moments; boot; run a **full-scan verifier** (walk every zone, decode records, check: every committed extent resolves, no double-allocation, dirs resolve, free pool matches zone states). Repeat thousands of times.
- On real hardware: controllable power relay + ZNS drive, same checker.
- `blktests` ZNS suite as baseline for append/reset/open-zone semantics.

**Integrity:** end-to-end CRC per record; application-level checksums on media files; verify after every crash cycle and after long soaks.

**Performance at steady state:**
- Fill to 85 %, run sustained mixed workload (4K random small writes + large sequential media writes) for hours.
- Track: host bytes vs. device LBA-written (**WAF**), append latency p99, GC stall/pause under ingestion pressure, free-zone watermark stability, open-zone count never >14.
- Stress append concurrency: many threads appending across all open zones; verify zero corruption (each append atomic).

**Key risks to test explicitly:** append atomicity assumptions on the target drive model, GC starvation when hot zones stay dense (mitigate with watermarks + throttling), and recovery time at 85 % full (bound via checkpoint frequency).

### Answer B

I'll design this carefully. Let me first lay out the key arithmetic, then work through each area.

## Device parameters

- 2 TiB = 2⁴¹ bytes, zone = 64 MiB = 2²⁶ → **32,768 zones** exactly. (If the device is decimal 2 TB, the count is ~29,802; the design is unchanged and scales.)
- 14 zones may hold open write handles at once.
- Target steady state 85 % full → ~15 % (≈307 GiB) must be held in the free/reset pool.

The central tension: a log-structured ZNS FS must never reset a zone while any live segment lives in it, yet it needs the free-space pool to stay ≥15 % so writes never stall. Below is a complete design that resolves this.

---

## 1. On-disk layout

The whole namespace is one append-only log of 32,768 zones, split into a small **system area** (metadata) and a large **data log** (file data).

| Zone range | Size | Role |
|---|---|---|
| 0 | 64 MiB | **WAL** – append-only metadata journal |
| 1–32 | 2 GiB | **Checkpoint set A** |
| 33–64 | 2 GiB | **Checkpoint set B** |
| 65–67 | 1.5 GiB | Spare / scratch (staging, safety buffer) |
| 68–32,767 | ~2.04 TiB | **Data log** (32,700 zones, the ring) |

**Why this split:**
- The system area is only 68/32,768 ≈ 0.2 % of the disk, and is never written to by the data path.
- Two checkpoint sets (A/B) give a safe swap target so we never destroy the active checkpoint while writing a new one.
- The data log is a *ring of independent zones*, not a single stream — each zone is a 64 MiB block addressed as `(zone, offset)`, which is what lets garbage collection recycle zones out of order.

**Data model (per file):** a file is an ordered list of **segments** (extents), each `(zone, offset, length)`. The file's bytes are the concatenation of its segments in order. Supported operations: **append**, **truncate**, **delete**, **read**. (Random in-place update is emulated as truncate + re-append, which is fine for an append-heavy media workload; I note the trade-off explicitly.)

---

## 2. Metadata & inode lookup

The metadata image (stored in a checkpoint set) contains:

- **Superblock**: magic, version, zone count/size, data-log start (68) and length (32,700), checkpoint-set size (32), current sequence number, checksum.
- **Inode table**: a contiguous inode array (each inode ~64 B: number, size, mode, uid/gid, timestamps, extent count + pointer) plus a hash table `inode_no → array index`. Sized (power-of-two, load factor ~0.7) to hold the expected inode count; at 10 M inodes this is ~775 MB, well under the 2 GiB set.
- **Directory table**: per-directory list of `(name, child_inode)` entries (stored off-image with an offset/length in the inode; linear scan for small dirs, hash for large ones).
- **Zone state**: a bitmap of which data zones are **reset/available**, plus the write cursor. This is what makes crash recovery possible (see §5).
- **live_segments**: not persisted; rebuilt from extent lists at recovery (see §4).

**Lookup path** (everything resident in RAM after recovery):
1. Resolve the path: start at the root inode (fixed number), walk the directory entry list for each component → final inode number. O(components × dir-size).
2. Hash the inode number → bucket → scan chain → inode. O(1) average.
3. File data is then read by walking the extent list (multiple zones for large files).

The whole metadata set is kept in memory; the checkpoint image + WAL are purely for durability and recovery.

---

## 3. Write path

**Append `data` to file `F`:**
1. Write `data` to the **current open data zone** (advancing its write offset). If the write spans a zone boundary, close the zone, pick the next available zone, and continue.
2. Update the in-memory inode: append `(zone, offset, length)` to the extent list; update size. Also insert the segment into `live_segments`.
3. Append a **WAL record** `APPEND F (zone, offset, length) new_size` and flush it durable.

**Ordering (data → metadata)** is the safety invariant: if power is lost between steps 1 and 3, the data may be orphaned (garbage, reclaimed by GC) but **no committed data is lost**, because the extent list never references data that isn't durable.

**Zone selection:** the write cursor takes the next zone from the **free list** (ring-ordered). If the free list is empty, GC is triggered; if still empty, the write is throttled (back-pressure). This is how the 85 % steady state is maintained.

**Open-zone budget (the 14 limit):**
- Steady state: 1 open data zone + 1 open WAL zone = **2**.
- Checkpoint: keep the first zone of the target set open (to hold the commit marker written last) while opening/closing the other image zones one at a time → at most **4** open.
- GC: resets don't require open handles.
- Peak ≈ 4, far under 14. The remaining slots are headroom for pipelining (e.g., pre-opening the next data zone) if desired.

**Truncate / delete** are symmetric: remove segments from the extent list, drop them from `live_segments`, and append a WAL record. The freed segments become cleanable by GC.

---

## 4. Segment cleaning (garbage collection)

**Zone states:** `FRESH` (never written) → `OPEN` (writing) → `FULL` (closed, may hold live data) → `CLEANABLE` (all segments obsolete) → `RESET` (available, in free list).

**Cleanability test:** a zone is cleanable iff **none** of its segments is in `live_segments` (i.e., no file's current extent list references it). `live_segments` is maintained incrementally (add on extent append, remove on truncate/delete).

**GC algorithm (background thread):**
1. Keep a FIFO of `FULL` zones in fill order.
2. Pop from the head; if cleanable, **reset** it and add it to the free list; else leave it (still live, wait for its data to be superseded).
3. Run continuously; also on-demand when the free list drops below a threshold.

**Why the 15 % free space is enough:** at steady state, cold media files occupy zones permanently (their segments stay live), while hot small files generate garbage as they're appended/truncated. GC's job is to recycle the hot-file garbage at the same rate it's generated. A zone reset is a single fast command, so GC can reset zones at a rate that keeps pace with the fill rate (write throughput / 64 MiB). The 15 % pool is the buffer that absorbs bursts; if garbage generation ever outpaces GC, the free list shrinks and the write path throttles until

### Answer C

This is a classic Zoned Namespace (ZNS) systems design problem. The constraints define the architecture: **ZNS implies Log-Structured**, the **lack of a capacitor implies strict journaling/checkpointing**, and the **85% steady-state with mixed file types implies Stream Separation**.

Here is the design for **"Z-Nomad FS"**.

### 1. On-Disk Layout & Zone Categorization

To respect the sequential write constraint and prevent write amplification between hot/cold data, we must partition the physical address space logically by usage.

**Zone Allocation Strategy:**
*   **Zone Size:** 64 MiB.
*   **Total Zones:** 32,768.
*   **Static Partitioning:** Divide zones into three fixed pools to isolate garbage collection domains.
    1.  **Hot/Meta Pool (10%):** Small files, inodes, directories, superblocks. High churn.
    2.  **Cold/Media Pool (70%):** Large sequential media files. Low churn.
    3.  **Log/Checkpoint Pool (20%):** Journal, checkpoint structures, and metadata logs.
*   **Superblock Replication:** Store superblock copies in Zone 0, Zone 1, and every $N$-th zone boundary to survive corruption.

### 2. Metadata & Inode Lookup

In a log-structured FS on ZNS, you cannot update inodes in place without reading-modifying-writing the whole zone.

*   **Inode Structure:** Store full inodes (not deltas) in the Hot Pool. Inodes contain direct pointers (4K blocks) and indirect levels.
*   **Small File Optimization:** For files < 4KB, store data *inline* within the inode record in the Hot Pool. This avoids allocating separate data blocks and reduces open zone requirements.
*   **Directory Entries:** Store directory blocks in the Hot Pool. Directory lookups traverse the tree, reading blocks sequentially within their 64MB zone boundaries.
*   **Lookup Flow:**
    1.  Resolve path to Dentry (Hot Zone).
    2.  Load Inode (Hot Zone).
    3.  Translate logical block $\to$ Physical Block Address (PBA).
    4.  Read Data from assigned Pool.

### 3. Write Path & Open Zone Management

The device limit of **14 open zones** is the critical bottleneck. We must manage this via a **Stream-Aware Allocator**.

**Write Classification:**
*   **Sync Writes / Metadata:** Always routed to the Log/Checkpoint Pool.
*   **Small Files (< 64KB):** Buffered in memory until a full segment is ready, then written to Hot Pool. If file is tiny, written inline to Hot Pool.
*   **Large Sequential (> 1MB):** Routed directly to Cold/Media Pool. Bypass page cache (O_DIRECT semantics) to prevent polluting hot zones.
*   **Random Writes:** Treated as small files; aggregated into Hot Pool.

**Open Zone Budgeting (Max 14):**
We enforce a strict lease system:
*   **Log/Meta:** 2 zones (Double buffering for journal/checkpoint).
*   **Hot Data:** 4 zones.
*   **Cold/Media:** 4 zones.
*   **GC Reserve:** 4 zones.
*   **User Headroom:** 0 (Strict enforcement prevents thrashing).

*If an application opens >4 concurrent large files, the allocator forces them to share Cold zones or falls back to Hot zones, triggering early GC.*

### 4. Segment Cleaning (GC)

On ZNS, GC is "cleaning": Move valid data out, Reset zone.

*   **Victim Selection:** Select zones with lowest `valid_block_ratio`. Prioritize zones in the same stream/pool to avoid mixing hot/cold data during migration.
*   **Migration:** Read valid blocks from victim $\to$ Write to active zone of same pool $\to$ Update PBA/NAT $\to$ `ZNS Zone Reset`.
*   **ZNS Specific Advantage:** Unlike SSDs, ZNS GC never causes internal write amplification due to random writes. The only WAF comes from valid data migration.
*   **Steady State Management (85% Full):** At 85% utilization, we have ~300GB free. We maintain a **High Watermark (90%)** and **Low Watermark (75%)**. GC triggers aggressively when crossing 90% to ensure we never hit 100% (which would cause catastrophic write stalling on ZNS).
*   **Cold File Handling:** Media files are rarely updated. Their zones will naturally become the best GC victims because overwritten portions are isolated in the Hot pool. Cold zones accumulate dead space only if truncated/deleted.

### 5. Crash Recovery (No Capacitor)

Without a capacitor, we cannot rely on volatile write caches or atomic zone updates across power cycles. We use **Shadow Paging + Checkpointing**.

**Metadata Logging:**
1.  All metadata changes go to the Log/Checkpoint Pool first.
2.  Log entries are appended sequentially. Each entry has a CRC and sequence number.
3.  **Checkpointing:** Every 5s (or N transactions), freeze the log, write a consistent Superblock + Root Inode + NAT (Name-to-Address Table) snapshot to the Log Pool, then rotate.

**Recovery Procedure:**
1.  Scan Log Pool for valid superblock (CRC check).
2.  Replay log entries from last checkpoint forward.
3.  Rebuild NAT (Logical $\to$ Physical map) in memory.
4.  Validate PBA against zone write pointers (ZNS knows exactly how much data is persistent per zone).
5.  Mark any zone not referenced by recovered NAT as invalid (implicitly reclaimed on next reset).

**Why this works without capacitor:** ZNS guarantees that data written before a power loss is persistent *if* the driver issued the write command. We only lose the *last* incomplete log entry. The checkpoint provides the consistent restore point.

### 6. Validation Strategy

Validation must cover ZNS-specific failure modes and performance under steady-state.

| Test Category | Methodology | Success Criteria |
| :--- | :--- | :--- |
| **Crash Consistency** | `fio` + random power-cut injection (via QEMU/emulator or hardware relay) during sync/fsync storms. Mount FS post-crash; verify checksums on all files. | Zero corruption. FS mounts successfully. No orphaned inodes. |
| **Open Zone Stress** | Open 20+ concurrent files across different types. Monitor `zbd` sysfs stats. | Never exceed 14 open zones. I/O queues gracefully. No EBUSY errors propagated to userspace. |
| **WAF & Steady State** | Fill to 85%, run mixed workload (4k rand + 1M seq) for 24h. Measure host writes vs. NAND writes. | WAF < 1.3 (ZNS should be near 1.0). Latency p99 stable after warmup. |
| **ZNS Compliance** | Verify sequential write enforcement. Attempt out-of-order write to closed zone. | Driver returns appropriate error; FS handles remapping correctly. |
| **Longevity** | TRIM/discard integration test. Delete 50% of files, verify zones are reset and reusable. | Free space reflects deletions immediately. GC does not resurrect deleted data. |

### Key Design Trade-offs Acknowledged
1.  **Space Amplification:** Shadow paging + 85% cap means ~15-20% overhead. Acceptable for ZNS reliability.
2.  **Open Zone Limit:** This is the hardest constraint. The design sacrifices concurrency for stability by strictly partitioning the 14 zones. Applications requiring massive parallelism will see reduced throughput, which is expected behavior on ZNS.
3.  **No Capacitor:** We accept slightly longer recovery times (log replay) in exchange for hardware cost savings. ZNS's explicit write pointer tracking makes this safer than traditional block devices.

### Answer D

(no answer: empty)
