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

# ZNS Log-Structured File System (ZLFS) Design

**Target:** 2 TB ZNS SSD · 64 MiB zones (32,768 total) · 14 open zones max · 85 % steady-state fill · no power-loss capacitor.

---

## 1. On-Disk Layout

**Zone addressing.** 32,768 zones of 64 MiB. Each zone = one *segment* in the FS. No zone is ever written in place after reset; the FS owns all garbage collection, the device FTL only does sequential writes internally.

```
Zone 0        : Superblock (A/B mirrored)
Zones 1–4     : Checkpoint/journal meta arenas (2 arenas × 2 zones)
Zones 5–20    : HOT pool    (small hot files, inodes, dir entries)
Zones 21–40   : META pool   (inode table, extent blocks, checkpoint spill)
Zones 41–32600: COLD pool   (large media files, bulk data)
Zones 32601–32767 : Free/reserve pool (~168 zones ≈ 10 % OP, GC output)
```

- Pool sizes are static at first; a *placement hint* in every record lets the GC and allocator move hot/cold balance later.
- Every segment begins with a **segment header**: `{segment_id, type, pool, version, generation, seq, crc}`. Every record begins with a **record header**: `{type, length, inode_no, offset, key_crc, payload_crc}` — all records are self-describing so any segment can be scanned forward from its header to find valid records after a torn write.
- **Superblock** points to the two checkpoint slots (A/B) with generation numbers; mirrored copy guards against a torn superblock write.

---

## 2. Metadata & Inode Lookup

- **Inodes live in the META pool** as fixed 4 KiB blocks inside segments. An in-memory **inode map** (hash: inode# → block location) is the lookup structure; it is rebuilt from the checkpoint at mount.
- **Directory entries** are records in HOT-pool segments; the dentry/inode cache in RAM avoids reads on repeat lookups. Lookup path: dentry cache → directory record (in memory or one read) → inode map → extent tree.
- **Large files** use a 2-level extent tree (extent blocks in META pool, referenced from the inode). Media files get a single top-level extent list; small hot files are **inlined into the inode record** (up to ~2 KiB) so a read is one I/O.
- **Checkpoint** (the atomic metadata commit point): `{generation, root, inode_map_summary, zone_alloc_bitmap, open_zone_table, crc}`. Only two checkpoints exist at any time (A/B); the one with the higher generation *and* a valid CRC is authoritative. Checkpoints are only ever written to *closed, complete* segments — never to a zone with an active write pointer.

---

## 3. Write Path

1. Writes land in the page cache; dirty pages are grouped per inode into **extent records**.
2. The allocator picks an open zone from the pool matching the data class (hot vs cold vs meta), respecting the **14-open-zone budget**: e.g. 2 meta + 4 hot + 4 cold + 4 GC-output. Each open zone keeps an in-memory write pointer; appends are strictly sequential within it.
3. When a zone fills, it is closed and a new one opened from the free pool (this is the only "allocation" event).
4. **Sync/fsync**: flush dirty pages to their open zones, close/flush referenced segments, then write the new checkpoint to the alternate meta slot and flip the committed pointer. The checkpoint is the only thing that makes data visible — this is what makes the whole design crash-safe without a capacitor.
5. Small-file optimization: `write()` under the inline threshold updates the inode record in place in memory only; it is emitted as a single record at flush.
6. Unlink/truncate: mark extents invalid in memory; the checkpoint drops them; space is reclaimed by the zone-reset pass (below), never rewritten.

---

## 4. Segment Cleaning (Zone Reclaim)

ZNS removes the classic LFS problem — there is no FTL in-place rewriting to fight; the FS *is* the GC.

- **Victim selection:** cost-benefit = `age × valid_fraction`, computed per zone from the in-memory live-block bitmap. With 85 % fill, expect ~5–6× raw write amplification in the worst case; hot/cold segregation and inline small files bring realistic WA down toward 2–3× because victim zones are mostly cold and mostly dead.
- **Reclaim:** read a victim zone sequentially, copy surviving records into an open GC-output zone (grouped by class), update the in-memory inode map, then `zone reset` the victim. Reset is the only way to reuse space — no defrag pass needed.
- **Free-space discipline:** keep ≥10 % of zones in the reserve pool so the allocator never stalls; GC output zones are drawn from this pool and returned to it when closed.
- **Steady state at 85 %:** background GC thread maintains the reserve; a synchronous "pressure" path kicks in if free zones drop below the low watermark, throttling writes rather than stalling them.

---

## 5. Crash Recovery (No PLP)

The design assumes **any write can be torn or lost**, and relies on three invariants:

1. **Checkpoint atomicity.** The checkpoint is written whole to an unused meta slot with a generation number and CRC, then the superblock's "committed" pointer is flipped. Recovery: pick the highest-generation slot that passes CRC; if neither passes, fall back to the mirror.
2. **Self-describing, checksummed records.** On mount, scan every segment from its header forward; any record whose CRC fails or whose length runs past the zone write pointer is treated as torn and skipped. Zone write pointers (read from the device) tell recovery exactly how far each zone was written, so a torn tail is truncated, not guessed.
3. **Journal for post-checkpoint writes.** An append-only journal segment (in the meta arena) records operations between checkpoints. Recovery replays journal records up to the last *complete* (CRC-valid, length-consistent) record; anything after is discarded. Because every journal record is idempotent (keyed by inode+offset+seq), replay is safe even if the same record appears twice.

**Mount sequence:** read superblock → validate checkpoint A/B → scan zones for orphans (valid records not referenced by the checkpoint are re-linked if their journal entry says "committed") → rebuild inode map and live bitmap → replay journal tail → done. Worst-case recovery time is bounded by one full scan of 32 K zone headers + the journal, which is fast because headers are small and sequential.

---

## 6. Validation

- **Unit/property tests:** record codec round-trip, extent-tree operations, checkpoint commit/rollback, allocator accounting (no double-allocation, no leaks).
- **Crash injection:** a harness that kills the process / reboots the VM at *every* possible point (use QEMU with `-drive` snapshot kills, or a fault-injection layer that truncates writes mid-record). After each crash: mount, run `fsck`-style consistency check, compare against an expected-state oracle built from the operation log. Run thousands of iterations with randomized operation mixes.
- **Fuzzing:** `fsstress`-style random file ops (create/unlink/truncate/rewrite/rewrite-hot-over-cold) under fuzzed zone-full and zone-reset conditions.
- **Steady-state soak:** fill to exactly 85 %, run a mixed workload (small hot files + large cold media) for hours; assert: no allocator stall, WA measured from device zone-write counters stays under target, free-zone reserve never breached.
- **Performance:** `fio` with ZNS-aware zone model — sequential write bandwidth, mixed random-write latency at 85 % fill, GC overhead under pressure, and recovery time after simulated power cut (target: mount + fsck under a few seconds for 2 TB).

---

**Key trade-off noted:** at 85 % fill the dominant cost is GC copy traffic; the design mitigates it with class-segregated pools (so victims are homogeneous and mostly dead) and a 10 % reserve, accepting a small capacity cost in exchange for never stalling the allocator and surviving power cuts with zero data-loss window beyond the last checkpoint.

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

I don't have file-write or shell tools available in this session, so I'll deliver the design directly here.

---

# ZFS-Lite: A Log-Structured File System for a 2 TB ZNS SSD

## 0. Geometry and assumptions

| Quantity | Value |
|---|---|
| Device size | 2 TiB = 2⁴¹ bytes |
| Zone size | 64 MiB = 2²⁶ bytes |
| Total zones | 2⁴¹ / 2²⁶ = **32,768** |
| Open-zone limit | **14** (hard device constraint — the single most important tuning knob) |
| Steady-state fill | 85% → ~307 GiB free (~4,800 free zones) |
| Durability | No PLP capacitor: **anything not flushed to media is lost at power-cut; anything flushed must never corrupt other data** |

Key insight: ZNS gives us ~32K independent sequential streams but only 14 concurrent ones. The design is essentially about (a) deciding *what* the 14 open slots are doing at any moment, (b) keeping hot and cold data physically separated so GC barely runs, and (c) making recovery a pure forward scan, since ZNS writes either land fully in order or leave a torn tail at the write pointer.

---

## 1. On-disk layout

Everything is a **record** appended sequentially within a zone. A zone is the allocation unit; it is never partially rewritten without a reset.

### 1.1 Zone pools

Zones are dynamically typed, but logically the namespace divides into:

```
zone 0            : superblock + checkpoint slots (replicated)
zones 1 .. 63     : metadata journal pool      (inode/dirent/alloc log)
zones 64 .. ~4800 : HOT data pool              (small hot files, 1–2 zone segments)
zones ~4800+      : COLD data pool             (media files, multi-zone segments)
                   + free/reset pool + GC staging
```

- **Small hot files**: data lives in short segments that fill quickly and get recycled often. Their garbage is mostly *their own*, so cleaning is cheap.
- **Large cold media files**: each file ≥ some threshold (e.g. 4 MiB) gets a **dedicated multi-zone segment** (its extents chained across consecutive zones). It is written once, read many times, and never interleaved with small-file garbage. This is the biggest win: media files effectively never participate in GC.
- The 85%-full steady state means the free/reset pool plus dead-space in sealed segments provides plenty of GC headroom; the FS is designed so GC *almost never* has to move live data.

### 1.2 Record format (common header)

```
+--------+---------+--------+----------+-----------+---------+----------+
| magic  | type    | length | seq#     | generation| payload | CRC32C |
| 4B     | 2B      | 4B     | 8B       | 8B        | ...     | 4B     |
+--------+---------+--------+----------+-----------+---------+----------+
```

- `type`: DATA_EXTENT, INODE, DIRENT_ADD/DEL, ALLOC_DELTA, CHECKPOINT, COMMIT, JOURNAL_EOF.
- `seq#`: monotonically increasing per stream — gives a total order for replay and dedup.
- `generation`: bumped at each checkpoint; used to pick the newest committed version of any logical object and to invalidate stale copies.
- `CRC32C` over header+payload — the torn-write detector.
- Data records carry `(inode, file_offset)`; metadata records carry the object they modify.

### 1.3 Superblock & checkpoints

- Superblock (zone 0) stores geometry, feature flags, and **K = 4 checkpoint slot pointers** (round-robin), each slot in its own reserved zone region with its own CRC and generation.
- A **checkpoint** is a self-contained snapshot: root inode-tree pointer, segment/zone state table, allocation bitmaps, free-zone list, open-stream bookkeeping. Written atomically into the next slot; the superblock is updated last to point at it. On boot we pick the highest-generation slot with a valid CRC. Multiple slots protect against a torn superblock write.

---

## 1.4 Metadata & inode lookup

**In-memory structures** (rebuilt on mount from checkpoint + journal replay):

- **Inode cache**: `ino → {size, mode, times, extent-map}`.
- **Extent map**: per inode, a sorted list (or small B-tree for big files) of `(file_off → segment_id, seg_off, len)`. Small files with ≤1 extent are the common case.
- **Segment table**: `zone_id → {state: FREE|OPEN|SEALED|GC_SRC|GC_DST, type: HOT|COLD|META, generation, live-byte estimate}`.
- **Dirent cache** and **open-zone scheduler state**.

**Lookup path**: `resolve(path)` walks cached dirent blocks → yields `ino` → inode cache → extent map → maps `file_offset` to physical `(segment, offset)`. Reads then issue a single sequential-ish read per extent. Because cold media files own contiguous zones, a media read is one long sequential read — ideal for ZNS/NVMe.

Metadata *changes* are never updated in place; they are appended to the metadata journal as new records and folded into the next checkpoint.

---

## 2. Write path

```
write(fd, buf)
  → dirty page cache
  → flusher groups dirty extents per file
  → pick stream:  COLD if large/sequential media file
                  HOT  if small/hot file
                  META for inode/dirent/alloc changes
  → append record to the open zone of that stream
  → when zone write pointer hits zone end: FINISH zone → SEALED
  → allocate a fresh zone from the free pool, OPEN it (≤14 open)
```

Details:

1. **Temperature routing** happens at flush time using an observed-update-rate heuristic (update frequency, file size, append-only detection). Misclassifications self-correct because segments are re-scored over time.
2. **Media files** are detected as "large + mostly append/sequential" and pinned to a dedicated multi-zone segment; subsequent writes to the same file continue in that segment chain, keeping it contiguous.
3. **Data-then-metadata ordering**: the metadata record that references new data extents is appended *after* the data records and only marked committed once the data zone write pointer has been flushed. This ordering is what makes crash recovery sound (§5).
4. **fsync** = flush data records → flush metadata commit record → (optionally force checkpoint). Durability boundary is exactly here, since there's no capacitor.
5. **Open-zone scheduler** keeps a global counter ≤ 14. Reserved budget, e.g.: 2 META, 5 HOT, 5 COLD, 2 GC/spare. Requests to open beyond 14 are queued; sealing a zone frees a slot. The scheduler is the single authority — no code path opens a zone directly.
6. **Deletion** never trims in place (ZNS can't); extents are just marked dead and reclaimed by GC. Deleting a whole media file resets its entire segment chain in one step — very fast.

---

## 3. Segment cleaning (GC)

GC runs only when needed; with hot/cold separation and 85% fill it is rare and cheap.

**Trigger**: free/reset pool below a low watermark → start background cleaning; pool critically low → throttle/block writers (backpressure) so we never run out of writable zones (a ZNS FS that exhausts openable/reset zones stalls hard).

**Algorithm (temperature-aware cost-benefit)**:

1. Score each SEALED segment: `benefit ≈ (1 − liveness) × age × temperature_match`. Prefer segments that are mostly dead *and* whose live data is the same temperature as the destination.
2. Pick the best source segment. Read its live extents.
3. Write them into a fresh zone **of matching temperature** (hot garbage → hot segment, cold garbage → cold segment), so we don't re-mix temperatures and cause future GC.
4. Journal the new extent-map updates; **only after the metadata commit is durable, reset the source zone** back to the free pool.
5. Large cold media segments are almost never selected (high liveness, low churn), which is the point.

Because data+metadata are committed together and the source zone is reset *after* commit, a crash mid-GC leaves the target segment as unreferenced garbage (safe to reset) and never loses live data.

---

## 4. Crash recovery (no capacitor)

The device guarantees in-zone sequential writes; a power cut leaves either fully-written records or a torn tail at the write pointer. Recovery is a **forward scan + replay**, with CRC as the arbiter.

**Boot sequence**:

1. **Pick checkpoint**: scan the K superblock/checkpoint slots, choose highest `generation` with valid CRC. (Redundancy covers a torn slot write.)
2. **Load snapshot** into memory: segment table, bitmaps, free list, root.
3. **Replay metadata journal** from the checkpoint's `seq#` forward through the META zones, applying records in `seq#` order. Stop at the first record failing CRC (torn tail). Replay is **idempotent** — dedup by `(seq#, generation)` — so re-running is safe.
4. **Reconcile sealed/open data zones**: for each zone that was OPEN at crash time, scan records; keep only those *referenced by committed metadata* (checkpoint or a replayed journal record). Unreferenced records are garbage → the zone goes back to the free pool (reset). This is safe because of the data-before-metadata commit order: committed metadata can never point at data that wasn't durably written.
5. **Rebuild runtime state**: re-run the open-zone scheduler to claim ≤14 zones, rebuild the free/reset pool, resume.

**Why this survives any power-cut moment**:

| Failure instant | Outcome |
|---|---|
| During data write | Torn record fails CRC, ignored; metadata not yet committed → nothing exposed |
| After data, before metadata commit | Data is unreferenced garbage → reset; committed state unchanged |
| During metadata commit | Checkpoint/superblock slots are CRC-guarded; old generation still valid |
| Mid-GC | Target = unreferenced garbage; source not yet reset → no live-data loss |
| Torn superblock | Other checkpoint slots still valid |

**Invariant that makes it all work**: *a logical object is visible iff its committing metadata record is durable and CRC-valid.* Data durability is enforced by ordering; metadata validity by CRC + generation.

---

## 5. Validation plan

1. **Unit tests**: record encode/decode + CRC, extent-map ops, segment state machine, open-zone scheduler (assert it *never* exceeds 14 under concurrent stress).
2. **Crash-consistency testing** (the core, given no capacitor):
   - Run a ZNS emulator / QEMU ZNS device with a **power-cut injection hook**.
   - Drive mixed workloads (fsstress-like: create/append/overwrite/delete hot+cold files) and kill power at *every* operation boundary (each write, fsync, GC step, checkpoint).
   - After each crash: remount, run a verifier that checks every checksummed file's contents against a golden manifest, and run an fsck-equivalent that validates the segment table, bitmaps, and that no committed object is corrupted.
   - Assert the durability contract: **data whose fsync returned survives; uncommitted data may be lost but never corrupts committed data.**
3. **On-disk fuzzing**: inject bit flips, torn tails, truncated zones, and stale generations into the image; the mounter must reject/repair gracefully, never panic or expose corrupt data.
4. **GC / space-amplification tests**: run at 85% fill with churny hot files + large media files; measure WAF, space amplification, and confirm media-file segments are essentially never cleaned. Verify backpressure engages before the free pool is exhausted.
5. **Longevity soak**: multi-day run to catch GC leaks, zone-state drift, and fragmentation growth.
6. **Model checking (optional but high-value for recovery)**: model the zone state machine + commit/replay protocol in TLA+ and check the safety invariant "committed ⇒ durable & CRC-valid" across all interleavings and crash points.
7. **Real hardware**: validate zone append/finish/reset semantics and the 14-open-zone limit on actual ZNS drives, not just the emulator.

---

## Summary of the key trade-offs

- **14 open zones** is the bottleneck → solved by a single open-zone scheduler with reserved per-stream budgets and queueing.
- **Hot/cold separation at write time** is what keeps GC rare at 85% fill → media files get dedicated multi-zone segments and barely participate in cleaning.
- **No capacitor** → correctness is defined purely against flushed media, enforced by data-before-metadata commit ordering, per-record CRC, generation numbers, and CRC-guarded redundant checkpoints; recovery is an idempotent forward scan.

If you'd like, I can turn any section into a concrete spec (record-header bit layout, checkpoint blob schema, or the TLA+ model of the commit/replay protocol).

### Answer E

(no answer: empty)

### Answer F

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
