# Task pl-p11-kv-store

## Prompt

Plan a crash-safe embedded key-value store in Rust writing to a raw block device (no filesystem), targeting
high write throughput. Cover the storage design, durability guarantees, compaction, and testing.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. WAL with checksummed records and group commit; explicit durability point (flush/FUA) before ack
2. LSM design: memtable, immutable SSTables, manifest with atomic version switch
3. Compaction strategy (leveled vs tiered) with write/space amplification trade-off stated
4. Free-space management on a raw device (extent allocator, superblock with two copies/generations)
5. Recovery procedure ordering: manifest, then WAL replay, handling torn writes
6. Testing: fault injection of torn/lost writes, property tests against a model (e.g. BTreeMap), long soak

## Answers

### Answer A

I don't have a file-write tool available, so I'll deliver the design plan directly as the response.

# Crash-Safe Embedded Key-Value Store in Rust (Raw Block Device)

## Design Plan

Below is a complete design plan covering **storage design**, **durability guarantees**, **compaction**, and **testing**.

---

## 1. Goals & Trade-offs

| Goal | Choice |
|------|--------|
| High write throughput | **LSM-tree** + append-only write-ahead log; no in-place mutation |
| Crash-safe | Every record carries a **CRC-32C**; superblock + log are self-describing |
| Raw block device (no FS) | Own byte-level layout, own flush ordering via block-level `write`/`fdatasync` |
| Embedded | Single process, optional shared memory, pluggable block backend |

**Core idea:** writes are never in place. We append records to an in-place write-ahead log (WAL) and periodically flush the in-memory map to sorted run files (SSTables), compacting them over time. Reads probe the index and merge runs. This gives sequential, amortized-O(1) writes → high throughput — the right shape for raw flash/NVMe where random writes are expensive.

---

## 2. Storage Design (raw block layout)

The device is treated as an array of blocks (e.g. 4 KiB). Layout:

```
| Superblock (block 0) | ... reserved ... | WAL segment headers/records ... | free space |
```

### 2.1 Superblock (block 0, single copy, 1 KiB)
```
magic:         u32  = b"LKV\x01"
version:       u16
flags:         u32  (read-only bit, fsck-clean bit)
log_magic:     u32
log_lsn:       u64  (last record LSN seen)
log_offset:    u64  (byte offset of tail of current WAL)
log_crc:       u32  (CRC over all WAL bytes since superblock)
run_index:     struct{ file_id, offset, len, crc, num_entries, lo_key, hi_key }
meta_root:     node id  (B+tree root holding superblock/run metadata)
data_root:     node id  (B+tree root holding user keyspace)
next_log_id:   u32
padding:       crc of superblock (u32)
```
- The superblock is **atomically updated** by writing a new version at `log_offset` and then flipping `log_offset`/`log_crc` in place (same size → single block write). On open, replay the log from the older `log_offset` if the new one is corrupt.
- Because the superblock only changes every N writes (batched), and the two fields it updates are the same size, we get a single-block atomic write.

### 2.2 Write-Ahead Log (in-place, single segment)
The WAL is a contiguous run of blocks appended to at the tail. Records are 16-byte headers + payload:

```
+----------------+-------------------+------------------+-----------------+
| header (16 B)  | payload (var len) | padding (block)  | crc (4 B)       |
+----------------+-------------------+------------------+-----------------+
```
Record header:
```
magic:    u16 (record variant)
length:   u32 (payload length incl. padding)
lsn:      u64  (monotonic, conflict + ordering token)
crc:      u32  (CRC-32C over magic+length+lsn+payload)
```

**Record types:**
- `Put(key, value, ttl?)`
- `Delete(key)`
- `UpdateMeta(node)` — B+tree node (used during compaction)
- `UpdateIndex(run)` — register a new flushed run
- `EndRun` / `Checkpoint` markers

Because it's append-only and each record is CRC-protected, **crash-safety reduces to one rule**: a record is durable only after its bytes + CRC have been flushed to the block device (see §4).

### 2.3 Runs (SSTables)
Flushed immutable, sorted, content-addressed files. On a raw device each run is a contiguous byte region:

```
| header | key/value data (sorted) | bloom filter | index pages | footer | crc |
```
- **Footer:** run CRC, num entries, num index pages, data length, bloom param — read first (seek to end) to locate the run without streaming.
- **Bloom filter** for negative lookups; **sorted string table (SST)** for positives.
- Runs are keyed/sorted by `(key, lsn)` so merges are linear.

---

## 3. Write Path (high throughput)

1. Acquire write lock (per-thread batching allowed — see §6).
2. Assign LSN; build record; compute CRC; append to in-memory WAL buffer.
3. **Batch commit:** coalesce up to `commit_batch` records (or `commit_interval` ms) into one block-aligned write.
4. `write()` the appended block region to the device (`O_DIRECT` if aligned, else buffered).
5. `fdatasync()` the device — **only here is the write considered durable.**
6. Update in-memory index (LSM memtable / B+tree) and, on batch boundaries, the superblock tail fields.

**Throughput levers:**
- Large batch + periodic fsync (like BitCask/RocksDB) → 10–100× single-record fsync.
- Write-combining in a background flusher thread so callers block only briefly.
- `O_DIRECT` + manually aligned buffers to bypass page cache on raw flash.

---

## 4. Durability & Crash Safety

### 4.1 Atomicity via CRC + LSN
- A partial/overwritten block (from a crash mid-write) has a **bad CRC** → treated as absent; the last good record is recovered.
- The log is **self-healing**: open scans from `log_offset` forward, stopping at the first bad CRC. Truncated tail = committed prefix only.

### 4.2 Superblock consistency (dual-copy trick)
To avoid the classic "half-written superblock" corruption, keep **two superblocks** (A and B) at fixed offsets, each with a validity bit and a sequence number:
- Write new content to the stale slot, validate CRC, then flip the valid bit.
- Open prefers the slot with higher sequence number whose CRC is valid; falls back to the other, then replays the log to reconcile.

### 4.3 Flush ordering (crash-replay invariant)
For LSM correctness on power loss, **metadata must never be durable before the data it describes.** Order:
1. Flush run bytes + CRC.
2. Flush index-registration record.
3. Flush the superblock run-index update.
4. Only now is the run "committed."
Replay after a crash walks records in LSN order and rebuilds all in-memory structures, so even if a metadata write was lost, the log still contains the data records.

### 4.4 Idempotent replay
Every record carries a unique LSN; replay applies them in LSN order and is therefore **idempotent** across retries (useful if a `fdatasync` timed out and the caller retries).

---

## 5. Compaction

### 5.1 Tiered LSM
Maintain sorted runs in size-bounded tiers (e.g. tier *i* holds runs of ~`Base * 2^i`). This keeps write amplization low (Log-Structured → tiered style) while bounding read amplization.

- **Trigger:** when a tier's total size exceeds its threshold.
- **Scope:** merge all runs in one tier into one larger run (tiered) — simpler than leveled, lower write amp.

### 5.2 Compaction procedure (crash-safe)
1. Stream-merge source runs → new run in a **temp** location.
2. CRC + flush the new run fully.
3. Write an `EndCompaction` record (atomically swaps the live run set in the index).
4. **Then** mark sources for deletion (log-compaction of the log).
- If we crash mid-compaction: the old set is still live and consistent; the temp run is simply ignored. Compaction is **non-destructive until the swap record is durable**.

### 5.3 TTL / delete handling
- Deletes are tombstone records (`Delete(key)`), merged away during compaction.
- Optional per-key TTL: expired keys are dropped when the run is rewritten.

### 5.4 Compaction budget
Cap background I/O (bandwidth + CPU) via a simple budget counter so compaction never starves foreground writes.

---

## 6. Concurrency

- **Lock striping / sharded memtables** so concurrent `put`s don't serialize on one mutex.
- A **single WAL writer** serializes flushes; batched per the write path.
- Reads use **snapshot isolation** via an MVCC-style read view keyed on LSN (optional), or a lightweight RCU for lock-free reads.
- In-memory B+tree nodes are versioned so compaction can mutate without holding a global lock.

---

## 7. Rust Module Layout

```
blockdb/
  core/         record.rs, lsn.rs, crc.rs, log.rs, run.rs, superblock.rs
  tree/         btree.rs, sst.rs, bloom.rs, compaction.rs
  backend/      device.rs (raw block trait), dio.rs (O_DIRECT), flush.rs
  api/          lib.rs, memtable.rs, merge.rs, errors.rs
  bench/        throughput.rs, crash.rs
  tests/        fsck.rs, replay.rs, compaction.rs
```

Key traits:
```rust
trait BlockDevice: Write + Read + Sync {
    fn block_size(&self) -> usize;
    fn write_block(&self, offset: u64, buf: &[u8]) -> io::Result<()>;
    fn sync(&self) -> io::Result<()>;   // fdatasync on raw fd
}
```
`serde` + `bincode`/`rmp` for record (de)serialization; `crc32fast`/`crc` crate for CRC-32C.

---

## 8. Testing Strategy

### 8.1 Property-based (Hypothesis)
- **Round-trip:** N random ops → snapshot equality with a reference implementation.
- **Deterministic RNG replay:** same seed → identical result.

### 8.2 Crash / fuzz simulation
- **Fault-injection backend:** a `BlockDevice` wrapper that can drop writes, corrupt bytes, or truncate the tail at configured points. Assert: **no corruption, only last uncommitted records lost**.
- **Crash recovery tests:** after injecting a crash at every record boundary, open the DB and verify it equals the last durable snapshot.
- **CRC enforcement:** fuzz with random byte corruption → every bad CRC is detected and the good prefix recovered.

### 8.3 Durability invariant tests
- Commit op, kill process (SIGKILL), reopen → op visible.
- In-order metadata-vs-data check: simulate out-of-order writes and assert replay still reconstructs a consistent state.

### 8.4 Correctness of compaction
- Exhaustive multi-round compaction with random overlapping keyspace → final view matches reference.
- Concurrency: run compaction concurrently with writes under `proptest`, compare against a serialized reference.

### 8.5 Load / performance
- Throughput benchmark (ops/sec vs fsync frequency).
- Latency percentiles (p50/p99) with and without batching.
- Long-running stability test (e.g. 24h) checking space growth, log wrap-around, and superblock updates.

### 8.6 Static guarantees (compile-time)
- `#![forbid(unsafe_code)]` where possible; restrict `unsafe` to the `backend` FFI/raw-fd layer with tight invariants + tests.
- Bounds-checked offsets everywhere; no raw pointer aliasing of device memory.

---

## 9. Failure Modes & Mitigations

| Failure | Mitigation |
|---------|-----------|
| Power loss mid-write | CRC + LSN replay; only complete records survive |
| Half-written superblock | Dual-slot superblock with validity + sequence |
| Torn block at log tail | Scan stops at first bad CRC |
| Crash mid-compaction | Non-destructive swap; old set remains live |
| Out-of-order metadata | Strict flush ordering (§4.3) |
| Write amplization storm | Tiered bounds + I/O budget |
| Read amplization | Bloom filters + bounded tier count |

---

## 10. Suggested Build-out Milestones

1. **M1** — `BlockDevice` trait + CRC record format + append-only log + basic replay.
2. **M2** — In-memory memtable + Put/Delete + single-run flush + snapshot read.
3. **M3** — SSTable format (footer/bloom/index) + run index in superblock.
4. **M4** — Merge reads across runs + superblock dual-slot + fsync ordering.
5. **M5** — Tiered compaction with non-destructive swap + TTL.
6. **M6** — Concurrency (sharding, background flusher) + benchmarks.
7. **M7** — Fault-injection test harness + fuzzing + stability test.

---

Want me to expand any section into a spec (e.g., exact superblock/record byte layout), or generate a working scaffold (Cargo project with the `BlockDevice` trait and CRC log) to start from?

### Answer B

I've confirmed the Pi docs are unrelated to this task. I have all the domain knowledge needed. Writing the comprehensive plan now — no more doc reading.

### Answer C

I don't have a file-write tool available in this session (only read/grep/find/ls), so I'll deliver the plan directly here. It's complete and self-contained.

---

# Plan: Crash-Safe Embedded Key-Value Store on a Raw Block Device (Rust)

## 0. Goals & assumptions

- **Embedded library** (no daemon), single process, single writer per device.
- **Raw block device** opened with `O_DIRECT` (no filesystem), 4 KiB logical sectors.
- **High write throughput**: append-only, sequential I/O, group commit, `io_uring`.
- **Durability contract**: after a successful `sync()`/`flush()`, data survives power loss; no silent corruption ever; torn/partial writes are detected, never accepted as valid.

## 1. Architecture: log-structured + LSM

Two cooperating layers, both written append-only:

1. **WAL (write-ahead log)** — every mutation is appended here first. This is the source of truth for recovery.
2. **SSTables** — the memtable is flushed to sorted, immutable, compressed SSTable files; background **compaction** merges them. Reads walk memtable → L0 → L1..Ln.

This maximizes write throughput (everything is a sequential append) and makes crash recovery simple: replay the log, rebuild the in-memory index from the manifest.

## 2. On-device layout

```
[Superblock A][Superblock B] | <pad to 1MiB> | [log segments / SSTable extents ...] | [allocator journal]
```

- **Superblock (A/B copies)**: magic, version, device geometry (block size, total blocks), `generation`, log-tail LSN, allocator state checksum. The copy with the highest *valid* generation wins. No atomic-write assumption is made — see torn-write handling below.
- **Extents**: fixed-size blocks (start with 4 KiB, allow 16–64 KiB for SSTable data). All reads/writes are block-aligned and `O_DIRECT`.
- **Allocator**: free-block bitmap (or region map) journaled separately; *reconstructable* by scanning live extents listed in the manifest, so it's never a single point of corruption.
- **Manifest**: append-only records describing live SSTables, their extents, LSN ranges, and epochs. The manifest is the recovery index; the allocator state can always be rebuilt from it.

## 3. Record & block format

```
WAL record:  [crc32c][lsn:u64][type:u8][key_len][val_len][key][value][crc32c-tail]
SST block:   [crc32c][num_entries][entries...][block-type][compression]
```

- **CRC32C per record and per SSTable block** (hardware-accelerated).
- **Monotonic LSN** on every record — the recovery arbiter.
- **Torn-write policy**: do *not* assume any write is atomic. Instead, rely on (a) per-record checksums, (b) a trailing commit marker/length field, and (d) LSN monotonicity. Recovery scans forward from the last known-good LSN, accepts the longest run of records that pass checksum + length validation, and **truncates the tail** at the first invalid record. A partially written block fails its CRC and is discarded; a fully written one is accepted. This gives atomicity without double-writes.

## 4. Write path & durability

- **API**: `put`, `delete`, `batch`, `get`, `iterate`, plus explicit `sync()` (and auto-sync option).
- **Group commit**: mutations enqueue into a shared log buffer; a writer thread submits batches via `io_uring` and issues one `FUA`/flush barrier per batch. N concurrent writers amortize one barrier → this is the main throughput lever.
- **Durability levels** (documented honestly):
  - `write()` → data may sit in volatile caches; lost on power failure.
  - `sync()` → data + metadata on non-volatile media. **Caveat**: on devices without power-loss protection, `fsync` alone is not a guarantee; use `FUA`/`REQ_FLUSH_FUA` via io_uring and state the hardware requirement.
- **Ordering rule**: *data first, then metadata.* SSTable extents are written and synced **before** the manifest record that references them; old extents are freed **only after** the manifest is durable. A crash in between leaks space (reclaimed later), never loses data.

## 5. Recovery procedure

1. Read both superblocks; pick highest valid generation (CRC-checked).
2. Scan the log from `superblock.log_tail_lsn`; verify checksums; truncate torn tail.
3. Replay valid records into a fresh memtable.
4. Load the latest durable manifest; for each SSTable it lists, verify its extent checksums; drop any entry whose data is missing/corrupt (its records still exist in the log or are genuinely gone — reconcile by LSN).
5. Rebuild the allocator bitmap by marking all extents referenced by live SSTables; everything else is free.
6. Resume serving. (Optionally do a full-scan reconciliation on a flag for belt-and-braces.)

Recovery time is bounded by checkpointing: periodically flush + manifest so the log scan stays short.

## 6. Read path

- **Memtable**: concurrent skiplist (`crossbeam-skiplist`), swapped out when full.
- **SSTable**: sorted key blocks (compressed lz4/zstd, 4–32 KiB blocks), sparse index (1 entry / N keys), **bloom filter** block, metadata block, footer + CRC.
- **Lookup**: memtable → L0 (newest-first, overlapping) → Ln (binary search on key ranges); bloom filters skip files; merge iterator for multi-version reads.
- **MVCC** via LSN/epoch so snapshots and iterators stay consistent across files.
- **Block cache** (LRU) for hot SSTable blocks. No mmap on `O_DIRECT` data; optionally mmap only for read-only/DAX paths.

## 7. Compaction

- **Leveled** by default (L0 may overlap; L1+ disjoint key ranges, size ratio ~10); pluggable tiered policy later.
- **Triggers**: L0 file count, level size ratio, tombstone ratio.
- **Procedure**:
  1. Merge-sort inputs, dropping entries superseded or deleted below the minimum live epoch (snapshots/active iterators pin epochs).
  2. Write output SSTables as **new sequential extents**; fsync.
  3. Append manifest record describing the new files; fsync.
  4. Free old extents (bitmap update + allocator journal).
  5. If we crash between 3 and 4 → leaked space, reclaimed on next recovery scan. Never free before the manifest is durable.
- **Write amplification** control: tuned ratio, dynamic size, and optional tiered mode for write-heavy workloads.
- **Backpressure**: write-stall when L0 piles up faster than compaction (bounded memory, predictable latency).

## 8. Crate choices

`io-uring` (or `libaio` fallback), `crc32c`, `lz4_flex`/`zstd`, `crossbeam`, `parking_lot`, `bytes`, optional `blake3`. No `std::fs` for device I/O — a thin `BlockDevice` trait over a `File` opened `O_DIRECT`.

## 9. Testing strategy

1. **Unit tests** (pure, in-memory): record codec, CRC, SSTable build/read, bloom filter, merge/compaction logic, allocator.
1. **Property-based tests (`proptest`)**:
   - Codec round-trip for arbitrary keys/values.
   - **Recovery equivalence**: for any random op sequence, state-after-recovery ≡ state-before-crash.
   - Compaction invariants: no live key lost, no deleted key resurrected, order preserved.
2. **Fault-injection simulator** (the core crash-safety test): a RAM-backed fake block device that can drop writes, tear writes (partial bytes), reorder, return stale data, and fail any flush. A deterministic simulator runs the store, randomly "pulls the plug," reopens, and asserts:
   - every committed op is fully visible or fully absent (atomicity),
   - no corruption is ever surfaced,
   - recovery always reaches a servable state.
   Inject a crash after **every individual mutation** in CI.
3. **Differential fuzzing**: random op + random-crash sequences vs. a reference `BTreeMap` model.
4. **Real-hardware harness**: loop-device-backed runs in CI; optional physical power-cut rig for the durability claim.
5. **Benchmarks (`criterion`)**: IOPS / MB/s vs. block size, batch size, compression; write-amplification measurement.
6. **Soak test**: hours of churn + compaction; verify space reclamation and zero leaks.

## 10. Milestones

| M | Deliverable |
|---|---|
| M0 | BlockDevice abstraction, superblock, checksums, unit tests |
| M1 | WAL append + group commit + recovery replay (**durability core**) |
| M2 | Memtable + SSTable writer/reader + read path |
| M3 | Manifest + compaction + space reclamation |
| M4 | Fault-injection simulator + property tests + fuzzing |
| M5 | io_uring tuning, compression, write-stall, API polish, benchmarks |

## 11. Key risks & mitigations

- **fsync ≠ durable** without PLP hardware / FUA → use FUA barriers and document the hardware requirement.
- **No atomic-write assumption** → checksum + LSN + tail-truncation instead.
- **Write amplification** on raw flash → leveled compaction with tuned ratio, optional tiered mode.
- **Unbounded recovery time** → periodic checkpoints keep the log scan short.

If you'd like, I can scaffold the repo (crate layout, `BlockDevice` trait, superblock codec, and the fault-injection test harness) as the next step.

### Answer D

Designing a crash-safe, high-throughput embedded key-value store for a raw block device requires moving away from traditional file-based paradigms and embracing a log-structured architecture. Since we lack a filesystem to manage metadata, we must implement our own block management and wear-leveling-friendly abstractions.

Here is a comprehensive design plan for such a system, which we will call **"LithosKV"**.

---

## 1. Storage Design: Log-Structured Merge-tree (LSM-Tree)

To achieve high write throughput, we will use an **LSM-Tree**. LSM-trees transform random writes into sequential writes, which is optimal for both HDDs and SSDs (minimizing write amplification and leveraging the device's sequential bandwidth).

### Core Components
*   **Memtable:** An in-memory, sorted data structure (e.g., a `SkipList` or `BTreeMap`) that buffers incoming writes.
*   **Write-Ahead Log (WAL):** Every write is first appended to a sequential log on the block device before being applied to the Memtable. This ensures durability.
*   **SSTables (Sorted String Tables):** When the Memtable reaches a certain size, it is flushed to the block device as an immutable, sorted segment.
*   **Block Manager:** A layer that abstracts the raw device into fixed-size blocks (e.g., 4KB). It manages a **Free Block Bitmap** or a **Segment Allocation Table** to track which blocks are used, free, or reserved for compaction.

### Data Layout on Block Device
We will divide the device into **Segments** (e.g., 2MB or 8MB chunks).
1.  **Superblock Region:** Fixed location at the start of the device containing metadata (version, block size, current segment pointers).
2.  **WAL/Active Segment:** The current append-only region where new data and the WAL reside.
3.  **SSTable Segments:** Immutable regions containing sorted key-value pairs, indexes, and Bloom filters.
4.  **Metadata Region:** Stores the block allocation bitmap and compaction state.

---

## 2. Durability & Crash Recovery

Since we are on a raw block device, we cannot rely on `fsync()`. We must ensure our own atomicity.

### The "Double-Buffered Superblock" Pattern
To prevent corruption during a metadata update (like updating the block bitmap), we use two superblock slots.
*   Each superblock includes a **Sequence Number** and a **CRC32/64 Checksum**.
*   **Update Protocol:**
    1.  Read both superblocks.
    2.  Identify the one with the highest sequence number and a valid checksum.
    3.  To update: Write the new metadata to the *other* slot with an incremented sequence number and checksum.
    4.  A crash during this write results in the older, valid superblock being used upon reboot.

### Recovery Process
1.  Locate the latest valid Superblock.
2.  Scan the "Active Segment" from the last known checkpoint to the end of the segment to reconstruct the WAL.
3.  Replay the WAL into a new Memtable.
4.  Verify SSTable integrity using checksums stored within the segment footers.

---

## 3. Compaction Strategy

LSM-trees accumulate "garbage" (obsolete or deleted keys). Compaction merges multiple SSTables into new, larger SSTables, reclaiming space.

### Strategy: Size-Tiered Compaction
For high write throughput, **Size-Tiered Compaction** is preferred over Leveled Compaction.
*   **Mechanism:** Group SSTables of similar sizes into "tiers." When a tier reaches a threshold, merge all SSTables in that tier into a single, larger SSTable in the next tier.
*   **Pros:** Lower write amplification during the insertion phase; higher throughput.
*   **Cons:** Higher space amplification (more temporary overhead) and potentially slower reads due to more files to check.

### Implementation Details
*   **Background Worker:** Compaction must run in a dedicated background thread to avoid blocking the write path.
*   **Space Reservation:** The Block Manager must reserve a portion of the device for compaction to prevent "out of space" errors during a merge.

---

## 4. Performance Optimizations

*   **Zero-Copy Deserialization:** Use crates like `zerocopy` or `rkyv` to map bytes directly from the block buffer to Rust structs without expensive allocation/copying.
*   **Bloom Filters:** Store a Bloom filter in the footer of every SSTable segment to skip unnecessary disk reads during point lookups.
*   **Direct I/O:** Use `O_DIRECT` (via `libc`) if possible to bypass the OS page cache, giving the engine total control over buffer management and reducing CPU overhead.
*   **Batching:** Group multiple small writes into a single large block write to maximize device bandwidth.

---

## 5. Testing & Verification Plan

A storage engine is only as good as its ability to survive failure.

### A. Unit & Integration Testing
*   **Memtable/SSTable logic:** Test sorting, prefix searches, and iterator correctness.
*   **Block Manager:** Test allocation/deallocation and bitmap consistency.
*   **Mock Block Device:** Use a large file (e.g., `dd if=/dev/zero of=test.bin bs=1M count=1024`) to simulate the raw device.

### B. Fault Injection (The "Chaos" Test)
*   **Power-Cut Simulation:** Periodically kill the process (`std::process::exit`) mid-write.
*   **Bit Rot Simulation:** Randomly flip bits in the mock block device file to ensure checksums correctly detect corruption.
*   **Recovery Validation:** After every simulated crash, the engine must restart, replay the log, and pass a consistency check (e.g., `keys_written == keys_found`).

### C. Property-Based Testing
*   Use `proptest` to generate random sequences of `Put`, `Get`, and `Delete` operations.
*   Compare the state of the LSM-tree against a simple `std::collections::BTreeMap` (the "Oracle").

### D. Benchmarking
*   Measure **Write Throughput (Ops/sec)** and **Latency (p99)**.
*   Measure **Read Amplification** (number of blocks read per `Get`).
*   Measure **Space Amplification** (actual disk usage vs. live data size).

---

## Summary of Technology Stack
*   **Language:** Rust (for memory safety and zero-cost abstractions).
*   **Concurrency:** `tokio` or `std::thread` for background compaction.
*   **Checksums:** `crc32fast`.
*   **Data Structures:** `crossbeam-skiplist` for the Memtable.
*   **Serialization:** `zerocopy`.

### Answer E

This plan outlines the architecture for a high-performance, crash-safe, embedded Key-Value (KV) store written in Rust, designed specifically for direct access to a raw block device.

---

# Design Plan: "LumenKV"

LumenKV is a Log-Structured Merge-Tree (LSM-Tree) based storage engine. LSM-Trees are ideal for high write throughput because they transform random writes into sequential appends, which is the most efficient way to interact with block devices.

## 1. Storage Architecture

Since there is no filesystem, LumenKV must implement its own block management and metadata tracking.

### A. The LSM-Tree Components
1.  **MemTable (In-Memory):** A `BTreeMap` or `SkipList` that stores incoming writes. It provides fast in-memory access and keeps keys sorted.
2.  **Write-Ahead Log (WAL):** Every write is first appended to a WAL on the block device before being applied to the MemTable. This ensures durability.
3.  **SSTables (Sorted String Tables - On-Disk):** Once a MemTable reaches a certain size, it is flushed to the block device as a permanent, immutable SSTable.
4.  **Manifest:** A specialized file (or reserved block area) that tracks the current state of the database: which SSTables exist, their versions, and the current WAL offset.

### B. Block Management Layer
Because we are on a raw block device, we cannot rely on `mkdir` or `open`. We must treat the device as a linear array of blocks.
*   **Block Abstraction:** The device is divided into fixed-size blocks (e.g., 4KB).
*   **Allocation Map:** A bitset or a free-list stored in a reserved area of the device to track which blocks are used vs. free.
*   **Alignment:** All I/O must be sector-aligned (typically 512B or 4KB) to support `O_DIRECT` and avoid the overhead of the kernel's buffer cache.

## 2. Durability & Crash Safety

To guarantee that the database remains consistent after a sudden power loss:

### A. Data Integrity
*   **Checksumming:** Every block written to disk will include a CRC32C checksum in its footer. Upon reading, the checksum is verified. If it fails, the block is considered corrupted.
*   **Atomic Manifest Updates:** The Manifest is the "source of truth." We use a **Shadow Paging** approach for the Manifest:
    1. Write the new Manifest to a new block.
    2. Update a "Superblock" (at a fixed location) to point to the new Manifest block using an atomic write.

### B. Write Pipeline
1.  **Client Write** $\rightarrow$ **Append to WAL** $\rightarrow$ **`fsync` (or direct flush)** $\rightarrow$ **Update MemTable**.
2.  On recovery, the engine reads the Manifest to find the last valid SSTables, then replays the WAL from its last checkpoint to rebuild the MemTable.

## 3. High Write Throughput Optimizations

*   **Direct I/O (`O_DIRECT`):** Bypass the OS page cache to prevent double-buffering and allow the engine to manage its own memory/caching strategy.
*   **`io_uring` (Linux):** Use the `tokio-uring` or `io-uring` crate to perform asynchronous, zero-copy I/O operations. This allows us to queue multiple writes without blocking the main execution thread.
*   **Sequential I/O:** The WAL and SSTable flushes are strictly sequential, minimizing disk head movement (on HDDs) or flash translation layer (FTL) overhead (on SSDs).
*   **Batching:** Group multiple small KV writes into a single large WAL append.

## 4. Compaction Strategy

Since LSM-Trees produce many immutable SSTables, compaction is required to reclaim space and optimize reads.

### Leveled Compaction
LumenKV will use **Leveled Compaction** (similar to RocksDB):
1.  **Level 0:** Contains SSTables that are direct flushes from the MemTable (may have overlapping key ranges).
2.  **Level 1..N:** Each level consists of non-overlapping SSTables. Each level is $\approx 10\times$ larger than the previous one.
3.  **Process:** When a level exceeds its capacity, the engine selects SSTables to merge, sorts them, and writes them into the next level.
4.  **Space Reclamation:** During compaction, keys that have been deleted (tombstones) or overwritten are discarded, and the underlying blocks are marked as "free" in the Allocation Map.

## 5. Implementation Roadmap (Rust)

### Core Crates
*   `nix`: For low-level Unix system calls (`open`, `ioctl`).
*   `crc32fast`: For high-speed checksumming.
*   `bytes`: For efficient buffer management.
*   `rio` or `tokio-uring`: For `io_uring` integration.
*   `parking_lot`: For high-performance synchronization primitives.

### Module Structure
```text
src/
├── lib.rs
├── storage/
│   ├── block_device.rs  // Direct I/O, alignment, raw device abstraction
│   ├── allocator.rs     // Block allocation/deallocation logic
│   ├── sstable.rs       // SSTable format and reading
│   └── wal.rs           // Write-Ahead Log implementation
├── lsm/
│   ├── memtable.rs      // SkipList/BTreeMap implementation
│   ├── compaction.rs    // Compaction logic and background worker
│   └── manifest.rs      // Metadata management
└── engine.rs            // High-level KV API (get, put, delete)
```

## 6. Testing & Verification

### A. Deterministic Simulation
Implement a `MockBlockDevice` in memory that allows us to simulate:
*   Partial writes (writing only half a block).
*   Delayed writes.
*   Corrupted blocks (bit flips).

### B. Fault Injection (The "Chaos" Test)
Write a test runner that:
1.  Starts a heavy write workload.
2.  Randomly kills the process (`std::process::exit`) or triggers a simulated power loss.
3.  Restarts the engine and verifies that the data matches a reference `BTreeMap`.

### C. Property-Based Testing
Use the `proptest` crate to generate random sequences of `Put(K, V)`, `Get(K)`, and `Delete(K)` operations. After every sequence, verify:
*   **Consistency:** The state of the KV store matches a simple `HashMap`.
*   **Invariants:** Checksums are valid, and the Manifest correctly describes the disk state.

### D. Performance Benchmarking
Use `criterion` to measure:
*   Write throughput (Ops/sec).
*   Read latency (p50, p99).
*   Write amplification (Total bytes written to disk / Bytes requested by user).

### Answer F

No existing code in the workspace, so this is a greenfield design. Here's the plan.

# Crash-Safe Embedded KV Store on a Raw Block Device (Rust)

## 1. Goals & constraints
- **No filesystem**: manage blocks directly; must handle sector atomicity limits (typically 512B–4KB) and torn/interleaved writes.
- **High write throughput**: append-only, large sequential I/O, group commit, page-cache bypass via `O_DIRECT`.
- **Crash-safe at every instant**: any power cut must leave the store recoverable with all acknowledged writes intact.
- **Embedded**: small footprint, minimal deps, deterministic behavior.

## 2. Storage design

### Layout (block device)
```
+----------------+----------------------------------------------+
| Superblock A/B | Segment 0 | Segment 1 | ... | free segment pool |
+----------------+----------------------------------------------+
```
- **Segment**: fixed size (e.g., 64 MiB = contiguous run of blocks). Segments are allocated/freed as units; this simplifies space reclamation and TRIM on SSDs.
- **Superblock A/B**: double-buffered metadata (generation counter + CRC32C each), alternating writes so a torn update always leaves one valid copy. Records: checkpoint version, segment map (which segments are live, sorted-run membership), log tail LSN.
- **Records in a segment** (append-only):
  ```
  [len:u32][type:u8][lsn:u64][key_len][val_len][seq:u64][flags][key][value][crc32c]
  ```
  Header padded so every record starts at a sector boundary; whole records padded to sector multiples so a torn write can never corrupt a *previous* record.

### In-memory structures
- **Memtable**: skiplist (`crossbeam-skiplist` or a hand-rolled lock-free one) keyed by `(user_key, seq)`. Sequence numbers give MVCC/snapshot reads.
- **Immutable memtable queue**: flushed to sorted segments in the background; backpressure when the queue grows past a high-water mark (blocks writes to bound memory).
- **Block cache**: small LRU of recently read segments/blocks; reads of hot keys can also hit a bloom-filtered index.

### I/O path
- Open device with `O_DIRECT | O_CLOEXEC` (via `rustix`); all buffers aligned to 4 KiB using `std::alloc::Layout` with over-alignment.
- **Single writer thread** owns the append cursor (avoids interleaving); concurrent writers submit to a **lock-free MPMC queue** and are coalesced into **group commits**: one batch → one `pwrite` → one flush → one wakeup. This is the main throughput lever.
- On Linux, use `io-uring` for submissions/completions and `IORING_OP_FSYNC`/`FALLOCATE`+flush; fall back to `pwrite`+`fsync` elsewhere.
- Reads served from memtable → immutable queue → sorted runs, with a per-key sequence-number filter so old versions are skipped without reading every run.

## 3. Durability guarantees

**Ack model**: a write is acknowledged only after its bytes are on the device *and* the device's volatile cache has been flushed (`fsync(fd)` on the block device, or `REQ_FUA`/`SYNC` via ioctl if the device supports it). Un-acked writes may or may not survive a crash — that's the standard contract.

**Ordering rules (write-ahead discipline)**:
1. Data (segments) always hits the device before any metadata (superblock/checkpoint) that references it.
2. Superblock generation increments only after the referenced data is durable.
3. Segment free-marking happens only in a *new* checkpoint after the replacement data is durable (never free-then-write).

**Recovery**:
1. Pick the superblock with the highest valid generation (CRC-checked; A/B guarantees at least one is valid).
2. Replay the log from the checkpoint's tail LSN to the end of the device, accepting records while CRC + length validate; stop at the first invalid record (torn tail is discarded).
3. Rebuild memtable/immutable queues from surviving records; any segment not referenced by the checkpoint is garbage and gets coalesced/trashed.

**Atomicity at the sector level**: because records never straddle sector boundaries and headers carry length+CRC, a partial sector write is detectable and isolated. No cross-record dependency ever requires two sectors to land together.

## 4. Compaction

- **Structure**: tiered (uniform-size) compaction across sorted runs — better write amplification profile for write-heavy workloads than strict leveling. A run is a set of segments whose keys are disjoint from other runs at the same level.
- **Process**: background thread picks runs, k-way merges them into new segments (streaming, bounded memory), writes new segments fully, `fsync`s, then atomically publishes a new checkpoint pointing at them. Old segments are marked free in that checkpoint and their blocks are discarded (`BLKDISCARD`/TRIM on SSD).
- **Tombstones & GC**: deletes are ordinary records; a key's newest live version wins at compaction time. Tombstones are dropped only when no snapshot can see them (snapshot = retained sequence number).
- **Write-amplification control**: compaction runs with an I/O budget (tokens/second) so foreground group commits keep latency; if backlog grows, foreground flushes may be forced synchronously with backpressure.
- **Space**: reserve a free-segment pool (e.g., 20–30%); if it empties, writes stall until compaction frees space — a deliberate, bounded trade of space for write amplification.

## 5. Testing

**Correctness**
- **Property tests (proptest)**: record encode/decode round-trips (including arbitrary-length keys/values, boundary sizes); memtable insert/delete/snapshot-read equivalence vs. a `BTreeMap` model.
- **Crash testing (the big one)**: a harness that runs a workload in a loop and kills the process at random points (`std::process::abort`, or `kill -9` from a parent) against a *virtual* block device (tmpfs file or QEMU disk). On restart, assert: every acked write is present, no un-acked write corrupts state, CRC scan finds a clean tail. Run thousands of iterations with seeded RNG for reproducibility.
- **Fault injection**: wrap the device trait (`BlockDevice` trait with a mock impl) to inject torn writes, short writes, read errors, and full-device conditions at chosen offsets; verify recovery handles each.
- **Deterministic simulation**: abstract the I/O scheduler (like FoundationDB's simulation) so interleavings of writer/flusher/compactor can be exhaustively explored under a seeded PRNG.
- **Linearizability check** (Jepsen-style) for the concurrent API if snapshots/multi-key ops are exposed.
- **Fuzzing**: `cargo-fuzz`/AFL on the record parser and segment scanner.

**Performance**
- `criterion` micro-benchmarks for record encode/decode and memtable ops.
- End-to-end: measure MB/s and p99 latency for random-key writes with varying group-commit batch sizes; track write amplification (bytes written to device / bytes of user data) during compaction-heavy runs.
- Soak test: 24h mixed read/write with periodic crash injection, watching for leaks (segment pool exhaustion) and latency drift.

## 6. Suggested crate stack
`rustix` (raw syscalls, O_DIRECT, ioctls) · `io-uring` · `crossbeam` (queues) · `crc32c` (hardware-accelerated) · `proptest` · `criterion` · `rand` (seeded) — otherwise std-only; no allocator beyond the system one.

## Build order
1. Block device layer (aligned O_DIRECT reads/writes) + mock device
2. Record codec + segment append/replay
3. Memtable + flush path + superblock/checkpoint
4. Recovery + crash harness (do this **before** compaction — it's the riskiest surface)
5. Tiered compaction + TRIM
6. Group commit + io-uring tuning, then benchmarks

Want me to start scaffolding this as a Rust project (crate layout, `BlockDevice` trait, record codec) in `/work`?

### Answer G

I should note up front: no file-writing tool is available in this environment (the `write` tool returned "not found"), so the plan below is delivered as a document here rather than committed files. Everything below is designed to be drop-in reusable in a `docs/DESIGN.md` once the environment supports file writes.

---

# Crash-Safe Embedded KV Store for Raw Block Devices — Design Plan

## 0. Context and assumptions

- **Embedded**: a library crate (`kvstore`), not a service or daemon. Single-process, single-writer, multi-reader. Synchronous API (async is future work).
- **Target**: Linux raw block device, no filesystem — e.g. `/dev/nvme0n1`, a partition, a USB SD card, an eMMC. v1 assumes the device is dedicated to the store (no co-existing data). No filesystem means every metadata structure is self-describing and lives inside the raw region.
- **Write throughput first**: workload is write-heavy (logs, time-series, state bags). We therefore favor append-only segment writes, group commit, and size-tiered compaction over read-optimal structures.
- **Assumptions about the device** (explicit, testable):
  - `BLKGETSIZE64` and `BLKSSZGET` ioctls work; logical block size is 512 or 4096.
  - The device honors `fsync`/`FLUSH` (i.e., returned-ok writes survive power loss). If a device violates this (a few consumer cards lie), durability is forfeit and recovery tests must treat it as "device already broken" — we detect and refuse to open, we never silently work around it.
  - Sectors are not silently corrupted in place (no "silent sector rot" — that would break any checksum scheme).
  - v1 does **not** handle zoned/ZNS devices, multipath, or striped devices (future work).

---

## 1. Goals and non-goals

**Goals**
1. High sustained write throughput (target: tens of MB/s on NVMe with group commit; ~single-core-bound writes amortized by batching).
2. Power-loss safety: acknowledged writes are durable; recovery is fast and idempotent.
3. Self-describing on-device layout: no filesystem, no external config, self-contained format.
4. Embedded, single-process, no root beyond opening the device.

**Non-goals (v1)**
- Replication, multi-device striping, encryption at rest, MVCC snapshots, distributed consensus.
- Read-optimized layouts (leveled tiering) — supported later; v1 uses size-tiered.
- Transactional API beyond atomic put/delete with a single event.

---

## 2. Architecture overview

```
                    application
                        |  (sync API: put/get/delete/flush/close)
                        v
                 +--------------+
                 |   Store      |  <- single public object, thread-safe
                 +--------------+
                   |     ^     ^
        writes     |     |     | reads
                   v     |     |
          +------------------+
          |  Group commit    |  <- batch enqueue -> 1 WAL burst + 1 fsync
          |  (batching loop) |      -> memtable apply -> ack clients
          +------------------+
                   | 1. WAL segment (append-only, circular)
                   | 2. Memtable (sharded BTreeMap, 32 MiB cap)
                   v
              +---------+   flush trigger
              | Immutable memtable |
              +---------+
                   |  background flush worker: sort + compress -> DATA segments
                   v
        +----------------+
        |  Segment table |  <- in-memory, reconstructed from journal
        +----------------+
               |           |      |
               |           |      |
        DATA segments   STAGED (in-flight compaction outputs,
                                  invisible to reads until installed)
               |
        compaction worker (size-tiered): merge runs -> new segments

        On-disk state is self-describing and recovered by:
          superblock (identity/epoch) + journal (segment allocator
          + installed segments, checkpoint+suffix replay)
          + WAL (pending, un-flushed writes)
```

**Core invariants (the whole design exists to make these true)**

- **I1 — Never ack before durable.** A write is acknowledged to the caller only after its WAL records pass an `fsync` on the device fd.
- **I2 — Segments are immutable.** Data segments are never modified in place; they are created, fsynced, journaled, and later freed or replaced by compaction. No in-place update of a committed record.
- **I3 — Journal before apply.** A state change (WAL install, memtable-flush install, compaction install/free) is applied in memory only after the journal record describing it is fsynced.
- **I4 — Recovery is idempotent.** Replaying the journal twice yields the same state; replayed records are no-ops if already applied.
- **I5 — Replay rule.** Any segment referenced by a live journal record is always fully fsynced. A segment referenced by no live record — regardless of its in-flight bytes — is invalid garbage and is reclaimed at startup.

---

## 3. On-disk layout

All on-disk structures are little-endian, aligned to 4 KiB (or the device logical block size, whichever is larger). All offsets are byte offsets from byte 0 of the device.

```
offset 0   [superblock A: 4 KiB]
offset 4096[superblock B: 4 KiB]
offset 8192
  segment 0  [4 MiB]  <- reserved as journal region (segments 0..J-1)
  segment 1
  ...     ...
  segment J-1
  segment J  [4 MiB]  <- data region, first segment never special
  ...
  segment N-1           N = (dev_size - 8192) / 4 MiB
```

**Superblock pair (offsets 0 and 4096) — static identity only**
- `magic: u64` (`BENKIOY1`), `format_version: u32`, `format_epoch: u64`, `flags: u32`, reserved, `crc32c: u32`.
- Format writes both copies, then fsyncs the device fd.
- Open picks the copy with a valid CRC and higher `format_epoch`. Both invalid → refuse to open (never auto-format). The journal is the *single source of truth* for all mutable state; superblocks carry no mutable pointers. This separation makes recovery trivial and removes a whole class of "which superblock is current?" ambiguity.

**Journal region (segments 0..J-1, J = 4 by default → 16 MiB)**
A self-describing **circular log** of commit records. Circular wraps to segment 0 when full. Each entry:

```
magic: u64
entry_seq: u64      // monotonically increasing, never reused, survives wraparound
type:   u8          // Alloc(Segment), Install(Segment), InstallCompaction(new, drop), Checkpoint
length: u32         // payload length
payload: bytes
crc32c: u32         // covers everything before it
```

Checkpoint record = `Checkpoint{ last_seq }`. Recovery algorithm:
1. Scan all entries in the journal window (parse, verify magic + CRC + monotonicity).
2. Discard entries after the latest valid `Checkpoint`... actually scan for the **latest valid checkpoint**; entries after it are replayed in ascending `entry_seq` order; a broken/truncated record at the tail simply terminates the chain.
3. Cumulative in-memory state: `allocator` (FREE/WAL/DATA/STAGED + which data segments are live and their metadata) and `last_flushed_seq` / `last_compaction_seq`.

Wraparound: stale entries in the window with `entry_seq <= checkpoint.last_seq` are ignored — the checkpoint is the genesis of the replay suffix. This is idempotent by construction (replaying an entry already applied is a no-op, keyed on `entry_seq`).

**WAL region**: WAL segments come from the same allocator as data segments (state `WAL`). Segment format:

```
header:  magic u64, segment_id u64, epoch u64
records: [len u32] [seq u64] [crc32c u32] [payload]*   // payload = Encode{Put|Delete, key, value}
```

Rotation when the segment reaches ~2 MiB or when the commit batch closes (group commit). After a flush, the WAW segments it consumed are marked `FREE`.

**Data segment format (default 4 MiB)**
```
[ header page (4 KiB) ]
[ data blocks: ~64-112 KiB each, compressed (lz4 default, zstd optional) ]
[ bloom filter (~10 bits/key)                                        ]
[ sparse block index (every 128 records: key -> block offset)        ]
[ footer: magic, crc, index offset, block count, record count ]
```
Header page holds: `magic, version, segment_id, creation_epoch, first_seq, last_seq, min_key, max_key, record_count, block_count, header_crc`. Point lookup: check header key range → bloom filter → scan only matching blocks.

**Free-space allocator**
In-memory `HashMap<SegmentId, SegmentMeta>` reconstructed by replaying the journal. States: `FREE | WAL | DATA | STAGED`. Allocation policy is deterministic: **lowest FREE segment id** (cheap to replay, spreads wear, avoids segment fragmentation as segments' states rotate over time). On startup, any segment referenced by no live journal record — including `STAGED` or `WAL` segments from a crash — is reclaimed (re-marked `FREE`). This is O(number of segments) and runs once.

---

## 4. Write path and concurrency

**Group commit (the key throughput mechanism)**

```
Writer threads  --enqueue-->  Batch queue
                                |  commit loop wakes when
                                |  (K ops OR T μs OR WAL segment ~full)
                                |
                                v
                     header + all records (one O_DIRECT write)
                                |
                                v
                     fsync(device fd)           <- 1. fsynced
                                |
                                v
                     apply records to memtable
                     ack all writers            <- 2. durable + visible
```

- `K` ≈ 4-8 KiB of records, `T` ≈ 1 ms (tunable). This is the single biggest throughput lever: one fsync per batch instead of per write.
- Writes that exceed the batch are enqueued asynchronously; the group commit loop is the only thread doing I/O for writes (readers are lock-free-ish over immutable state).
- `sync=false` is intentionally **not** offered — ack implies durable. (Fast-ack, never-durable mode is a documented non-goal for v1; it's the natural future foot-gun.)

**Memtable**: sharded `BTreeMap<Key, Value + seq>` (4-16 shards by hash of key; one `RwLock` per shard). In-memory cap ~32 MiB (`memtable_bytes` option). Point reads: probe active then immutable queue (most recent seq wins). Writes: hash-route to shard, insert; a `delete` records a tombstone.

**Immutable queue + flush**
- Trigger: active memtable bytes ≥ cap, or immutable depth ≥ 4.
- Active memtable is swapped out under a short critical section; a flush job is pushed to the flush worker.
- Stall policy: if immutable depth exceeds a hard limit (say 8) or total in-memory bytes exceed a hard cap, `put` returns `StoreError::BackPressure` (or blocks — configurable). Never silently yield away durability.

**Flush worker**: sort the immutable memtable (per-shard, then merge — keys partition by shard-hash so the merge is a clean k-way merge), write data blocks + bloom filter + index to a fresh segment(s), fsync, journal `Install(Segment)`, apply, free consumed WAL segments. Flush is **not** acked to the client — the data was already acked via the WAL. Flush only reclaims WAL space and bounds read fan-out.

**Concurrency model**: one I/O thread for writes (group commit), one flush worker, one compaction worker (parallelism later), lock-stripped reads over immutable segments. No writer/reader locks across the device — readers never block writes, writes never block readers.

---

## 5. Durability guarantees

### 5.1 The contract

| Promise | Mechanism |
|---|---|
| An **acknowledged** write survives machine power loss and device power loss (device honors `fsync`) | WAL segment write → fsync → memtable apply → ack |
| A **crash** never corrupts committed data | No in-place segment updates; every record carries length + CRC32C |
| Recovery after crash is **idempotent and deterministic** | Journal replay keyed on `entry_seq`; nothing in recovery depends on wall-clock time |
| A torn write is **never mistaken for committed data** | Every record/segment has a sentinel CRC; the first bad/truncated record discards everything after it |
| The store **never silently rewrites or resets** a device | `format()` is an explicit, destructive operation; opening a foreign/corrupt device refuses to open |

**Non-promises** (explicitly stated): lost host power *during* the fsync (destroys at most the in-flight batch — their writes were never acked and may be lost); device sector-rot not covered; device does not honor `fsync`.

### 5.2 Ordering rules (the whole durability story)

1. **WAL write + fsync before ack.** The commit loop writes the batch, calls `fsync(fd)`, *then* applies to the memtable and wakes all waiters.
2. **Segment fsync before journal install.** A data segment is written and `fsync`ed before the journal `Install(segment)` record is written. A recovery that reads a live journal record must be guaranteed the segment is complete — enforced by rule 2 plus the single `fsync(fd)` (one device fd — a single fsync covers both WARM write and journal write).
3. **Journal fsync before in-memory apply.** Journal record written → fsync → set in-memory state → next action.
4. **Never overwrite an un-consumed segment in place.** WAL segment is rotated, not reused. A `FREE` segment is allocated only by a subsequent journal write — which is fsynced before use.
5. **Superblock immediately flushed on write.** Both copies written, fsync, before `format()` returns.

### 5.3 Recovery protocol (deterministic, idempotent)

```
1. Open device; ioctl BLKGETSIZE64.
2. Read superblock A and B. Pick the valid one with higher format_epoch.
   Both invalid  -> StoreError::Corruption (refuse to open).
3. Scan journal window:
   - collect all entries with valid CRC, ascending entry_seq
   - if no valid entry          -> treat as freshly formatted; empty state
   - find latest valid Checkpoint record
   - replay all entries with seq > checkpoint_seq, in order:
       Alloc / Install(InstallSegment) -> add (id, meta) to segment table
       InstallCompaction(new, drop)    -> remove `drop`, add `new`
       Checkpoint                       -> advance checkpoint
4. Allocator state = DATA segments from table + FREE from total - used - live.
   STAGED/WAL segments not in table -> FREE (startup GC; they are garbage).
5. Replay WAL segments (state WAL, in allocator order):
   - parse header, scan records; apply records (Put/Delete) to memtables in
     seq order, stopping at the first malformed/CRC-failed record;
   - after last valid record, allocate a fresh WAL segment and journal
     Checkpoint{recovery_complete, last_seq}; fsync journal.
6. Load index metadata for live DATA segments (headers are already read at
   scan time — kept in the in-memory segment table).
7. Return Store.
```

Key points to emphasize to readers:
- **No data is ever re-written in place.** A crash mid-flush leaves a garbage segment that is never journaled as installed; startup GC reclaims it.
- **The journal is the source of truth**, not the superblock. The superblock's `format_epoch` is only used to distinguish "this device was formatted at epoch 1" from "epoch 2, this is a re-format" — replayed WAL records always carry explicit segment ids that were journaled.
- **Replaying recovery** is trivial: re-running the above on an already-recovered state must yield the same state. (Tested property.)

---

## 6. Compaction

### 6.1 Policy: size-tiered ("universal"-style)

Rationale: write-heavy, append-only segments make size-tiered the best match — it minimizes write amplification (one extra write per merge level) at the cost of some read fan-out, which we bound with bloom filters and the immutable-memtable cap.

```
Tier structure (segments within one tier may overlap; never spanning tiers):
  Tier 0: freshly flushed runs (overlapping key ranges)
  Tier k: merged runs (one or more; sorted, overlapping within the tier,
          higher tier = older, larger)

Trigger: after each flush, if the number of segments in Tier 0 >= 4,
         or Tier k exceeds its size target, pick a compaction.

Compaction pick: the cheapest set of segments overlapping in key range
(e.g., all Tier 0 segments, but at most N segments and <= M ... ).
Merge = k-way merge of records by key; for duplicate keys, keep newest
(highest seq wins). Result = 1 or more new segments (~4 MiB each).

Tombstone GC: a tombstone is dropped at merge only if the dropped key
  does NOT exist in any older (lower-tiered-larger) run. Safe for the
  bottom tier. In v1, we keep tombstones in every merge except the bottom
  tier, where they can be dropped.
```

Write amplification: WAL (1x) + one segment-write per flush (1x) + ~log_r(runs) merges ≈ acceptable and much lower than leveled.

### 6.2 Crash safety

```
compaction worker:
  1. Pick segments from Tier k (read-only, immutable) -> stages new segments
  2. Write outputs to FREE segments in the STAGED state
  3. fsync(device fd)
  4. Write journal InstallCompaction{new_ids, dropped_ids}
  5. fsync(device fd)
  6. Apply in memory: remove dropped, add new (marked DATA)
  7. Mark old segments FREE (journal record not needed after step 6 —
     they are no longer referenced; startup GC of stale IDs covers the rest)
```

Startup rule (I5 / §4): any segment not referenced by a live journal record is STAGED/garbage — reclaimed. A staged output of a *crashed* compaction is never journal-referenced, so it is reclaimed. A crashed compaction leaves Tier k untouched (old segments still live) and the new output segments as garbage → freed. Crash after journal fsync but before in-memory apply: old segments are *already* marked as dropped in the journal, new segments are installed → consistent. **Compaction is idempotent under crash**: re-running it after a crash picks the same inputs and produces a fresh output (its own IDs are derived from a fresh counter).

**Read safety**: readers only consult DATA segments with a live journal record; STAGED is invisible to readers until installed. Reads of a segment being compacted either finish before in-memory apply or see the old version (old segments still live) — never torn.

### 6.3 Scheduling and throttling

- One compaction worker by default (single-writer; parallelism is a future work item).
- Throttle: compaction is rate-limited (token bucket ~20-30% of device IOPS) so it never monopolizes the device and flush latency stays bounded.
- Backpressure: if Tier 0 depth exceeds the hard cap, subsequent writes block/return `BackPressure` (per §4). This keeps reads fast and memory bounded.
- Alert/metric on compaction backlog (segment count), size-tier ratio.

---

## 7. Read path

```
get(key):
  1. active memtable: shard probe       -> newest value wins
  2. immutable memtable queue (newest first)
  3. DATA segments, newest first:
       key range check (header) -> bloom filter -> block scan -> return
  Return option<(value, seq)>.

scan(range):
  k-way merge of iterators over memtables + segment iterators;
  latest seq wins; tombstones dropped unless the key also exists in an
  older (lower-seq) segment — in which case it does not shadow it.
  (MVCC/snapshots are a v1 non-goal.)
```

Reads never block writes; writes never block reads. Interruptible compaction means read latency is bounded regardless of I/O pressure.

---

## 8. Error handling

| Failure | Behavior |
|---|---|
| Device I/O error (`EIO`) during WAL write | Batch fails; all writes in batch get `DeviceError`; store remains open; device fd marked degraded; subsequent writes also fail fast but store stays readable |
| Device I/O error during flush | WAL stays live (immutable memtable not yet reset); data still durable (it's been fsynced via WAL); user can still read; `put` blocks until I/O recovers |
| Device full | `format` too small, or writer's `put` exceeds current free space -> return `InsufficientSpace` with a hint ("run more compaction" or "use a bigger device"); do not silently overwrite |
| Superblock corruption | Refusal to open (`Corruption`); never auto-format; never truncate |
| Journal corruption | Scan succeeds up to the first broken entry; everything after the break is discarded and `RecoveryComplete` journaled. No data in the journal affects committed durability |
| Segment read/parse error | Return `Corruption`; do not silently skip. Point reads that find an unreadable segment return the error (never a wrong value) |
| Torn write / partial segment write | Caught by CRC and never referenced by live journal records — startup GC reclaims |

Every device operation returns a `Result<T, StoreError>`; no panics in the library path.

---

## 9. API sketch (embedded crate)

```rust
pub struct StoreOptions {
    pub device: PathBuf,               // /dev/nvme0n1 etc.
    pub create_if_missing: bool,       // format if not present
    pub memtable_bytes: usize,         // default 32 MiB
    pub segment_bytes: u32,            // default 4 MiB (multiple of 4 KiB)
    pub journal_segments: u32,         // default 4 (16 MiB)
    pub sync_policy: SyncPolicy,       // default: Immediate (group commit)
    pub on_backpressure: BackPressure  // Block | Error
}

pub struct Store;

impl Store {
    pub fn open(opts: &StoreOptions) -> Result<Store, StoreError>;
    pub fn format(device: &Path) -> Result<(), StoreError>;
    pub fn put(&self, key: &[u8], value: &[u8]) -> Result<(), StoreError>;
    pub fn get(&self, key: &[u8]) -> Result<Option<Vec<u8>>, StoreError>;
    pub fn delete(&self, key: &[u8]) -> Result<bool, StoreError>;
    pub fn flush(&self) -> Result<(), StoreError>;   // force memtable flush
    pub fn estimate_usage(&self) -> Result<Usage, StoreError>;  // free segments, live bytes
    pub fn close(self) -> Result<(), StoreError>;
}

pub enum StoreError {
    Corruption(&'static str),
    DeviceError(std::io::ErrorKind),
    InsufficientSpace,
    VersionMismatch(u32),
    BackPressure,
    NotFormatted,
    // ...
}
```

---

## 10. Testing strategy

### 10.1 Unit tests

- CRC32C correctness and faster-path coverage.
- Journal scan/replay: valid suffix, truncated tail, wraparound, empty journal, multiple checkpoints.
- Segment encode/decode round-trip; bloom filter false-positive rate bound; index offsets; sparse-index correctness.
- Allocator state machine: allocate/free/install/replay.
- WAL encode/decode; replay stop-at-first-bad-record; `put` + `delete` + `flush` cycle.
- Compaction merge: k-way merge, newest-wins semantics, tombstone drop correctness at bottom tier.
- Superblock selection: valid→invalid→dual-valid→both-invalid.

### 10.2 Property / state-machine testing (proptest)

Ops: `Put, Get, Delete, Scan, Flush, Compact, Crash, Reopen`. Model: a `BTreeMap` + an "acknowledged set" (the oracle — everything in it must be present after any crash+reopen).

- Invariant: after any sequence of operations and a random crash, reopening yields a state where **every acknowledged write is visible** and unacknowledged writes may be lost or retained.
- Invariant: two reopenings at the same point yield identical content (recovery idempotence).
- Crash injection via `failpoints` feature: randomized crash at any point in the write/flush/compaction path, then check consistency.
- Run for thousands of random seeds × 100-1000 ops.

### 10.3 Deterministic simulation

Single-threaded event-loop test binary with a `BlockDevice` trait abstraction (`read_at`/`write_at`/`fsync`/`metadata`). The test binary drives the full store through the trait with a **seeded RNG**.

Injectable faults (each independently toggled):
- **Torn writes**: truncate a write to a prefix of sectors.
- **Lost sectors**: fsync returns `Ok` but bytes are silently lost (the "device lies about fsync" case — must still not corrupt acked data).
- **Stale reads**: read-after- write returns stale data briefly.
- **Reordered writes**: write ahead of fsync.
- **EIO / ENOSPC** under random conditions.

Invariants under any such sequence: acked writes remain visible, nothing corrupts the disk, recovery terminates.

### 10.4 Crash-recovery fuzzing (real process, real device)

Subprocess-driven harness:
1. Child process opens the store (a loop device or a real device), does randomized `put` + `get` operations, writes to a stdout oracle log of acknowledged writes.
2. Parent sends `SIGKILL` at a random point (no graceful shutdown, no buffering).
3. Parent reopens the store and replays the oracle: asserts every acknowledged write is readable.
4. Parent also kills the parent process (SIGKILL the harness) *before* the child writes (kill-switch test for "no writes acked yet").
5. Loop 1000+ times per device.

### 10.5 Loop-device and hardware soak tests

- CI: `losetup -f --show --type=loop file` on a `tmpfs` → `format` → full test suite. No actual hardware required.
- Weekly: real NVMe (or SATA SSD) soak: 24-48h random workloads with periodic restarts; verify no corruption; report write amplification; test `close()` + immediate `open()` cycles.
- ULP: USB SD card / eMMC tests in the weekly lane — the worst-case devices are worth catching early.

### 10.6 Benchmarks

- Throughput: Mputs/s (1 KiB and 8 KiB values), batching efficiency (batch of 1 vs batch of K).
- Latency: p50/p99 of `put` with `sync=immediate`.
- Write amplification: bytes written to device / bytes of user data.
- Compaction: time/bytes to merge N segments; read latency during compaction.
- Reopen cost: recovery time after 1h of writes; recoverable-state verification time.

### 10.7 Fuzzing and CI gates

- `cargo-fuzz` targets: journal decode path, segment decode path, WAL decode path, compression round-trip. Malformed inputs must never panic or read OOB.
- CI gates: `fmt`, `clippy --all-targets -D warnings`, `cargo test`, `cargo fuzz` (15-30 min smoke run), loop-device test suite.
- Coverage: unit/property suites require >90% coverage on the format/WAL/journal/segment/allocator modules (enforced per-PR).

---

## 11. Implementation roadmap

| Milestone | Deliverable | Exit criteria |
|---|---|---|
| M0 | This doc | — |
| M1 | `format` + `open`: superblock A/B, epoch, device fd, ioctls, format-if-missing | 3 unit tests + open-after-format |
| M2 | WAL + group commit + recovery | `put` acked via fsync; replay after kill -9 |
| M3 | Memtable + flush worker + segment read | put/get/scan correct after reopen; benchmark > 50k puts/s (NVMe) with group commit |
| M4 | Size-tiered compaction + GC | read latency bounded; tiered invariant respected; tombstone drop at bottom tier |
| M5 | Hardening: startup GC, idempotent recovery, invariant-checking debug builds | property test 10.2 green (1000 seeds) |
| M6 | Benchmarks, fuzzing, soak, docs, public API freeze | benchmark report published |

---

## 12. Open questions / trade-offs

1. **Size-tiered vs leveled**. v1 ships size-tiered; read latency can be bounded by bloom filters and immutable-memtable cap, but a read-heavy workload may want leveled. Flag as a v1.1 option.
2. **Segment size 4 MiB**. Tradeoff: large segments are fewer (cheap metadata, fewer I/O ops) but waste space when partially full (flush-tail alignment). Tune against value-size distribution; document expected wasted space (≈ half a segment per flush, amortized).
3. **Journal window size 16 MiB (4 segments)**. Checkpoints every ~1-2 MB of journal bytes keep recovery scan < 1 segment; fine.
4. **Async/await API** for async application frameworks (optional).
5. **Zoned (ZNS) devices**. Would change segment allocator from "free id scan" to "append-only zone" — a real, larger lift, explicitly out of v1.

---

## Summary diagram of the whole system

```
                        application
                            |  sync API
                            v
                +----------------------+
                |  Store (embedded)    |  <- single-process library
                +----------------------+
                |            |
        writes |            | reads
                v            v
      +-----------------+    |   +----------------+
      | Group commit    |    |   | Read path:     |
      | (1 WAL + fsync) |    |   | memtable +     |
      +----------------+    |   | bloom-filtered  |
                |            |   | segment scans  |
                v            |   +----------------+
        +------------------+   |
        | WAL circular     |   |
        | segments         |   |
        +------------------+   |
                |            |
                v            |
        +------------------+ |  (spill over immutable memtable)
        | Immutable memtable| |
        +------------------+ |
                |            |
                v            |
        +------------------+ |
        | Flush worker     | |
        | (sort + compress | |
        |  -> DATA segment | |
        |  + bloom filter) | |
        +------------------+ |
                |             |
                v             |
        +------------------+  |
        | Segment table     | <- in-memory, journaled, rebuilt at startup
        +------------------+  |
                |             |
                v             |
        +------------------+  |
        | STAGED segments  |  | <- compaction outputs invisible to readers
        | (crashed output) |  |
        +------------------+  |
                               |
        +------------------+    |
        | Compaction worker|    |
        | (size-tiered)   |    |
        +------------------+    |
                               |
                +--------------+
                | On-disk: superblock pair +
                | journal region (segments 0..J-1)
                | + data region (segments J..N-1)
                | + WAL region (segments allocated per flush/rotation,
                |   tracked via allocator; reclaimed at startup)
                +--------------+
                            fsync before apply (all states)
```

---

**One short note on the file situation**: this plan is complete as a response, but no files could be written in this environment — the available tools are `read`, `grep`, `find`, `ls` and no file-writing tool is registered. If you want it committed as `docs/DESIGN.md` (and README/Cargo skeleton alongside it), that is a one-minute copy once a write tool is available; everything above is self-contained and paste-ready.

If you'd like, I can also produce a short prioritized "next milestone" summary (e.g., M1/M2 scope plus a test-plan-specific list of the first five unit tests) as a follow-up.

### Answer H

I don't have a file-write tool available (only read/search), so I'll deliver the plan directly. Here is the complete design plan.

---

# Crash-Safe Embedded Key-Value Store on a Raw Block Device

**Language:** Rust · **Target:** raw block device (no filesystem) · **Priority:** high write throughput + crash safety

## 1. Goals & Non-Goals

**Goals**
- Durability: every *acknowledged* write survives a power loss / crash.
- Atomicity: a batch of writes commits all-or-nothing.
- Consistency: readers observe a consistent snapshot (snapshot isolation via sequence numbers).
- High write throughput: convert random writes into sequential appends; amortize device flush cost via group commit.
- Bounded, predictable recovery time.

**Non-goals** (explicitly out of scope for v1)
- Replication / multi-node (single device).
- SQL / secondary indexes / transactions across batches (batches are the atomic unit).
- Compression tuning, tiered storage (noted as future work).

## 2. Data Structure: Why an LSM Tree

For "high write throughput on a raw block device," an **LSM tree** is the correct choice over a B-tree:

| | B-tree (copy-on-write) | LSM tree |
|---|---|---|
| Write pattern | random, read-modify-write | sequential append |
| Write amplification | high (rewrite pages) | moderate (compaction) |
| Device flush behavior | many small random flushes | few large sequential flushes |

An LSM tree buffers writes in memory (memtable), appends to a write-ahead log, and periodically flushes immutable sorted runs (SSTables) to the device, merging them via compaction. This matches the sequential-append strength of block devices.

## 3. On-Disk Layout (Raw Block Device)

No filesystem means **we own allocation, alignment, and durability semantics**. Layout by Logical Block Address (LBA):

```
+------------------+  LBA 0
| Superblock (A)   |  magic, version, geometry, layout map,
+------------------+  current manifest generation, SB checksum
| Superblock (B)   |  redundant replica (pick valid one on recovery)
+------------------+
| Manifest region  |  copy-on-write manifest generations (N=2..3)
+------------------+
| WAL region       |  append-only log, fixed-size segments
+------------------+
| SSTable region   |  immutable sorted runs (extent-allocated)
+------------------+
| (free space)     |  derived from manifest — see §7
+------------------+  end of device
```

**Key raw-device concerns handled explicitly:**
- **Sector alignment & atomicity.** Query the device's *Atomic Write Unit* (NVMe AWUN/NAWUN, or assume 512 B / 4 KiB). All records and metadata slots are padded to a multiple of the atomic unit so a torn write is detectable (CRC) and truncatable, never silently corrupt.
- **O_DIRECT** to bypass the page cache for predictable durability and avoid double-buffering; requires aligned buffers (dedicated allocator, §9).
- **FLUSH/FUA** (`fsync`, or NVMe flush with force-unit-access) as the durability primitive. Group commit batches many records under one flush (§4).
- **CRC32C** on every record, block, manifest generation, and superblock.

## 4. Write Path & Durability

```
client put/delete (batch)
   │
   ├─ assign monotonic sequence number  (MVCC ordering source)
   ├─ append record → in-memory WAL buffer
   ├─ insert into memtable (skiplist / BTreeMap)
   │
   └─ group-commit flusher thread:
        one fsync/FLUSH covers all pending WAL records
        → acknowledge waiters whose bytes are now durable
```

**Record format (WAL):**
```
[ len:u32 ][ seq:u64 ][ type:u8 (put/del/batch_begin/batch_commit) ][ crc32c:u32 ][ key | value ]
```
Padded to the atomic write unit. A batch is delimited by `batch_begin`/`batch_commit` markers so replay is all-or-nothing.

**Durability model (stated precisely):**
- A write is **acknowledged** only after its WAL bytes are persisted (flush completed). This is the durability contract.
- **Group commit** amortizes flush latency: N concurrent writers share one flush → throughput scales with batch size, not flush count. This is the primary throughput lever.
- Ack policy is configurable: `fsync-per-commit` (max durability), `group-commit` (default, high throughput), or `os-flush` (fastest, weakest). Default = group commit.

**Memtable → SSTable flush:** when the memtable exceeds a size threshold, *freeze* it and flush to an L0 SSTable in the background. Only after the SSTable is `fsync`'d **and** the manifest is atomically updated to reference it are the corresponding WAL segments reclaimed (§6, §7).

## 5. Read Path (Snapshots / MVCC)

- Lookup order: active memtable → frozen memtables → SSTables newest→oldest (L0 first).
- Per-SSTable **bloom filter** skips non-matching files; **sparse index** locates the data block.
- Merge iterators (min-heap) apply **sequence-number visibility**: a reader at snapshot `S` sees the newest version with `seq ≤ S`; a tombstone with `seq ≤ S` means deleted.
- Readers are **lock-free**: they capture an `Arc<Manifest>` snapshot and operate on immutable data (§8).

## 6. Compaction

Default: **leveled** compaction (predictable read amplification), with size-tiered as a tunable alternative for write-heavy workloads.

- **L0** size-tiered; **L1+** strictly leveled with a size ratio (e.g., 10×) and non-overlapping key ranges per level.
- Compaction merges overlapping SSTables, drops overwritten/deleted keys **only when safe** (no live snapshot needs the old version), and emits new SSTables.
- **Drop-tombstones** at the bottom-most level (final garbage collection of deletes).
- **WAL truncation point** is tracked in the manifest: the oldest sequence number still needed. Segments below it are reclaimed.

**Compaction is crash-safe via two-phase commit:**
1. **Prepare:** write output SSTables to fresh extents, `fsync` each. (Not yet visible.)
2. **Commit:** atomically update the manifest to swap in new SSTables and drop old ones, `fsync` the manifest.
3. **Reclaim:** only after the manifest commit, return old SSTable extents + truncated WAL segments to the free pool.

A crash between (1) and (2) leaves orphan SSTables (reclaimed as garbage); the old manifest remains valid. A crash between (2) and (3) leaves reachable-but-unreclaimed space (reclaimed on next recovery). Either way, the live set is always consistent.

## 7. Space Management (No Filesystem ⇒ Own the Allocator)

**Single source of truth = the manifest.** The manifest lists all live SSTables (with their extents) and the WAL truncation point. The free-space map is **derived** by subtracting live extents from the total device range.

Why derive rather than persist a separate bitmap:
- Eliminates an entire class of inconsistency bugs ("bitmap says free but SSTable is live" and vice versa).
- Recovery reconstructs allocation deterministically from one authoritative structure.
- Optimization (later): persist a compressed extent bitmap inside the manifest for O(1) allocation instead of O(#SSTables) reconstruction.

Extent granularity (e.g., 64 KiB–1 MiB) balances allocation overhead vs. internal fragmentation.

## 8. Concurrency Model

- **Sequence-number allocator:** monotonic `u64`, the ordering source for MVCC.
- **Single logical writer** with batched appends is simplest and fastest for an embedded store; multiple client threads feed a lock-free batch queue consumed by the writer/flusher.
- **Lock-free readers:** the manifest pointer is swapped atomically (RCU-style). Readers grab `Arc<Manifest>` and read immutable memtables/SSTables — no locks on the read path.
- Background thread pool for flush + compaction I/O.

## 9. Rust Implementation Notes

- **Abstraction for testability:** `trait BlockDevice { fn read(...); fn write(...); fn flush(...); }` with implementations for (a) real `/dev/...` via O_DIRECT, (b) file-backed, (c) in-memory, and crucially (d) **fault-injecting** (for crash sim, §11).
- **Crates:** `thiserror` (errors), `crc32c`/`crc` (checksums), `crossbeam` (channels/queues), `io-uring` or `rustix`/`libc` (O_DIRECT + FUA), `parking_lot` (locks if needed), `proptest` + `cargo-fuzz` (testing).
- **Isolate `unsafe`** to the I/O layer (raw device reads/writes, aligned buffers). Keep the engine safe Rust.
- **Aligned buffer allocator** for O_DIRECT (must satisfy device alignment for both address and length).
- **Error philosophy:** I/O errors on the background path are fatal → trigger controlled shutdown; foreground errors propagate to the caller.

Illustrative core types:
```rust
pub trait BlockDevice {
    fn read_at(&self, lba: u64, buf: &mut [u8]) -> io::Result<()>;
    fn write_at(&self, lba: u64, buf: &[u8]) -> io::Result<()>;
    fn flush(&self) -> io::Result<()>;          // FLUSH/FUA
    fn atomic_unit(&self) -> usize;             // sector / AWUN
}

pub struct WalRecord { pub seq: u64, pub kind: OpKind, pub key: Vec<u8>, pub value: Vec<u8>, pub crc: u32 }

pub struct Manifest {
    pub generation: u64,
    pub sstables: Vec<SsTableMeta>,      // level, extent, key range, seq range
    pub wal_truncation_seq: u64,
    pub crc: u32,
}
```

## 10. Crash Recovery Protocol

On open:
1. **Superblock:** verify CRC; pick the valid replica (A or B).
2. **Manifest:** scan manifest generations; pick the highest-`generation` with a valid CRC.
3. **Reconstruct:** build the live SSTable set + derived free-space map from the manifest.
4. **Replay WAL:** apply WAL segments with `seq > manifest.wal_truncation_seq` into a fresh memtable. **Stop at the first invalid/incomplete record** (truncate the torn tail — CRC detects it).
5. **Resume:** index/bloom filters are already in SSTable footers; the store is consistent and accepts writes.

**Crash-window analysis (each is safe):**
| Crash during | Result | Why safe |
|---|---|---|
| SSTable flush | partial SSTable, unreferenced | WAL still holds data → replayed; orphan reclaimed |
| Manifest update | old manifest valid | old SSTable set used; new one is garbage |
| Compaction | orphan outputs | two-phase commit (§6); old set stays live |
| Torn/partial write | CRC mismatch | record truncated; WAL tail cut cleanly |

## 11. Testing Strategy (the confidence core)

Crash safety is proven by **deterministic fault injection**, not by hoping. Layers, strongest first:

**A. Deterministic crash simulation (the centerpiece).**
- Wrap the `BlockDevice` in a fault-injecting device that can crash at *any* operation boundary (before/after each `write_at`, `flush`, manifest swap).
- Use a deterministic scheduler (FoundationDB-`testable` style) so runs are reproducible.
- For each run: issue random ops → crash at a chosen point → recover → assert against an **oracle**: *every acknowledged write is present; no unacknowledged write is present; state is prefix-consistent.*
- Exhaustively sweep crash points per operation to cover every window in §10.

**B. Property-based tests (`proptest`).**
- Random `put`/`delete`/`flush`/`compact` sequences compared against a simple reference model (`BTreeMap`). Assert equality after each recovery.

**C. Fuzzing (`cargo-fuzz`/`honggfuzz`).**
- Fuzz the on-disk parsers (WAL record, SSTable reader, manifest, superblock) with corrupted/truncated/garbage bytes. Requirement: no panics, no out-of-bounds, graceful `Err`.

**D. Concurrency / linearizability.**
- Multi-threaded concurrent read/write/delete; verify snapshot isolation and, if feasible, linearizability with a checker (Jepsen-style / `linearizability-checker`).

**E. Unit tests.**
- CRC, allocator/extent math, WAL record codec round-trip, SSTable builder/reader round-trip, memtable, manifest serialization, recovery tail-truncation.

**F. Benchmarks (`criterion` + fio-style).**
- Write throughput vs. group-commit batch size; flush/fsync frequency; **write amplification factor** (bytes written to device ÷ user bytes); recovery time vs. WAL size.

## 12. Roadmap & Risks

**Milestones**
1. `BlockDevice` trait + in-memory/file impl + fault injector.
2. WAL + record codec + CRC + recovery tail-truncation.
3. Memtable + group-commit flusher + durability ack.
4. SSTable builder/reader + bloom filter + manifest (CoW + atomic swap).
5. Recovery protocol + crash-sim harness (oracle tests).
6. Leveled compaction + two-phase commit + WAL truncation + space reclamation.
7. Fuzzing, concurrency tests, benchmarks, tuning.

**Key risks / open questions**
- **Write amplification** under heavy overwrite → tune compaction (leveled vs. tiered), bloom/index sizing.
- **Device atomic-write-unit assumptions** → must query real hardware; do not hardcode 512 B.
- **Recovery time** grows with WAL size → bound memtable/flush cadence; consider WAL segmentation limits.
- **O_DIRECT alignment bugs** → centralize in the aligned allocator; fuzz the I/O layer.
- **Group-commit ack latency vs. durability** → make ack policy explicit and tested for each mode.

---

This plan gives a concrete, buildable architecture: LSM tree for throughput, WAL + group commit for durable high-rate writes, copy-on-write manifest with atomic pointer swap for crash-safe metadata, two-phase compaction, manifest-derived space management, and a deterministic crash-simulation harness as the primary correctness guarantee.

If you'd like, I can next scaffold the actual Rust project (Cargo workspace, `BlockDevice` trait, WAL codec, and the fault-injecting test harness) as concrete code.

### Answer I

This is a greenfield planning task in an empty workspace. I'll produce a thorough design document as the primary deliverable, plus a minimal Rust project skeleton so the plan is concrete and actionable. Let me start with the design document.

### Answer J

I only have file-reading tools available (no file-write tool), so I'll deliver the plan directly here rather than as a file.

# Crash-S Embedded KV Store — Design Plan

**Target:** An embedded, crash-safe key-value store in Rust that writes to a raw block device (no filesystem), optimized for high write throughput.

I'll structure this as: storage engine choice → on-disk format → durability → compaction → concurrency → testing → milestones.

---

## 1. Storage Architecture

**Choice: Log-Structured Merge-Tree (LSM-tree), single-file on the raw device.**

Rationale: high write throughput favors append-only logs over in-place random writes. We deliberately skip a separate in-memory memtable layer in v1 to keep the on-disk format self-contained and crash-consistent; the memtable can be added later as an in-Rust ring buffer that flushes to the log (this is an enhancement, not a correctness requirement).

The device is treated as one flat byte array. The engine owns a single **log file** conceptually, but physically it is a stream of fixed-size **records** appended to the log region. Compaction rewrites record ranges in place.

### Device layout (fixed regions)

```
+-------------------+
| Superblock (1 page)     magic, version, format flags, log head offset,
|                         checkpoint id, max compaction seq, device size
+-------------------+
| Checkpoints ring      Each checkpoint = {seq, log_start, log_end, meta_offset,
| (circular)             crc} — bounded to N slots. Newest wins.
+-------------------+
| Data log (growing)    Appended record stream; compaction reclaims trailing
|                         regions in place.
+-------------------+
| Footer (1 page)       Checkpoint id + CRC, "commit token" for fast recovery
+-------------------+
```

Key idea for crash safety: **the footer holds a single commit token.** On clean shutdown we write the footer last. On recovery we read the footer; if its CRC is valid and matches the latest checkpoint, we trust that log head. This avoids replaying the entire log.

---

## 2. On-Disk Record Format

Records are self-describing and CRC'd for crash recovery.

```
| magic(2) | version(1) | type(1) | key_len(4) | seq(8 LE) | value_len(4) | meta_len(1) | crc(4) | payload... |
```

- `magic` = 0x4C474F47 ("LOGG") — guards against torn writes and wrong-format devices.
- `type`: `Kv` (key/value), `DropSeq(u32)` tombstone marker, `Checkpoint`, `Meta`, `Footer`, `WalMarker`.
- `seq`: monotonically increasing 64-bit write sequence. Critical for compaction (older seqs dropped first).
- `crc`: CRC32C over the header+payload so torn tail records are detected and truncated.
- Appends are **word-aligned** (pad with 0xFF) so reads/writes stay cache-friendly and aligned.

**Crash semantics of an append:** a torn write leaves a trailing partial record whose CRC fails. Recovery detects the last good record by scanning forward, validating CRCs, and stops at the first bad record. Because seqs are monotonic, the last good record defines the true log head.

---

## 3. Durability Guarantees

### Flush / fsync policy
- Writes are appended to an in-process byte buffer (log writer). 
- `flush()` forces the buffer to the OS; `sync()` issues `fdatasync`/`sync_file_range`.
- **Durability mode:** on `SyncWrite`, after the append is fsync'd we write the new **commit token** to the footer and fsync the footer. Reads of the commit token give the caller a durably-acked sequence number.
- **High-throughput mode:** batch commits — multiple writes share one footer sync, or sync on an interval/size threshold. Trade ack-latency for throughput (documented, configurable).

### The footer-commit-token protocol (the core durability mechanism)
1. Appends to the log are not "committed" until the footer records their head offset.
2. The footer is written with the *next* expected head; because a torn footer write would fail its CRC, recovery falls back to the previous valid footer + checkpoint. This makes commits **atomic and crash-safe** without per-record fsync.
3. `fadvise(DONTNEED)`/`posix_fadvise` on the committed log tail keeps the page cache clean for a large working set (important: durability ≠ keeping everything cached).

### Failure modes covered
| Failure | Handling |
|---|---|
| Torn log record (partial write) | CRC check at recovery; truncate at first bad record |
| Torn footer write | CRC invalid → fall back to last valid checkpoint/footer |
| Power loss mid-append | Last committed seq = highest seq in last valid footer |
| Device full | Pre-flight size check; write-ahead reservation; clear error state |
| Overwrite of same key | Newer seq wins in read path; tombstone during compaction |

---

## 4. Compaction

**Goal:** bound disk growth and keep reads fast while amortizing write amplification.

### Strategy: Tiered (size-tiered-ish) compaction, single device
- The log is logically split into **segments** delimited by checkpoint markers.
- When the log grows past `max_log_bytes`, we run a **full compaction**: scan all records from oldest seq to newest, rewrite survivors into a reclaimed region at the *front* of the log, and advance the log head.
- Older records with `seq <= drop_after_seq` are dropped (their latest version already superseded).

### Read-your-writes & merge
- The read path merges: live records found in the current log **in reverse append order** (newest first) + the last compaction's "base" snapshot (kept as a sorted segment on disk). This gives correct latest-value semantics.
- Tombstones (`DropSeq`) are dropped only during a compaction where the tombstone's seq is the oldest in the tree (so concurrent readers never see a value reappear).

### Compaction safety
- Compaction is **append-then-atomic-swap**, never in-place mutation of live records. It writes new records to a scratch region, then advances the checkpoint/footer. A crash mid-compaction leaves the old log fully valid → recover normally.
- Use a **generation counter**: each compaction bumps it; recovery ignores records from a higher generation whose footer wasn't committed.
- Bound write amplification: target log size and compaction frequency configurable; skip compaction if device throughput pressure is high.

---

## 5. Concurrency & API

- **Single-writer lock** on the log append path (a `Mutex<LogWriter>`); readers scan without locking (snapshot via committed seq). This is typical and fine for append logs; lock contention on one mutex is far cheaper than a RWLock for throughput.
- Provide a background **compaction thread** so `write()` stays on the calling thread.
- Public API:
  ```rust
  let mut db = OpenOptions::new().create(true).open("/dev/sdX")?;
  db.put(b"key", b"value")?;
  db.get(b"key")?;                 // returns Option<&[u8]>
  db.delete(b"key")?;
  db.flush();                       // OS flush only
  db.sync();                        // fsync + footer commit (durability)
  db.compact_now();                 // synchronous (tests)
  ```
- `get`/`put` return `Result<(), StoreError>` with variants: `DeviceIo`, `Corrupted`, `Full`, `NotOpen`, `TornWrite`.

---

## 6. Testing Strategy

**Unit tests (fast, no real device — use in-memory byte backend implementing the same `BlockDevice` trait):**
- CRC/torn-write detection: append a record, zero out its tail bytes, assert recovery truncates correctly.
- Footer fallback: corrupt the footer CRC, assert recovery uses previous checkpoint.
- Monotonic seq: after a crash simulation, no committed value has a seq newer than the acked one.

**Crash-recovery tests (the crux):**
- **Property-based (hypothesis/exhaustive):** generate a random sequence of put/delete operations with an acked commit set. Corrupt the device at random offsets (flip bytes, truncate the tail at every length 0..=full, zero the footer). Open the store, and assert:
  - Every key acked as `sync()`-committed is present with the correct value.
  - No key with an uncommitted seq is observed.
  - The recovered state is a valid superset consistent with the last committed footer.
- This is the key invariant: **observed state ⊆ committed state.**

**Integration tests:**
- Open against a real loopback device or `File` (sparse) in CI.
- Throughput benchmark: measure MB/s and ops/s for sequential `put` with sync-batching vs. per-write sync.
- Long-run fuzz: run a randomized workload overnight with periodic forced crashes (`drop()` without sync) and verify no corruption and eventual recovery.

**Performance tests:**
- Compare write throughput vs. a naive per-record fsync baseline to quantify the footer-batching win.
- Measure read latency and compaction stall time.

---

## 7. Milestones

1. **M1 — BlockDevice trait + record format + CRC writer.** In-memory backend. Basic put/get with append-only log.
2. **M2 — Crash recovery.** Footer commit-token protocol, torn-write detection, checkpoint ring. Property-based crash tests.
3. **M3 — Memtable/flush (optional) + sync modes.** High-throughput batching.
4. **M4 — Compaction.** Segment-based full compaction, generation counters, tombstone rules.
5. **M5 — Concurrency + background compaction thread.**
6. **M6 — Device integration, benchmarks, long-run fuzz.**

---

## Key risks & open decisions
- **Wear leveling / bad blocks:** raw block device has no FTL. Add a simple bad-block scan at open; out of scope for v1 but flagged.
- **Single-device compaction stall:** mitigated by append-then-swap and a background thread; flagged if device has low write endurance.
- **Endianness:** all multi-byte ints are LE on disk for portability.

Would you like me to expand any section (e.g., full record-layout with exact byte offsets, or a concrete hypothesis-test sketch for the crash-invariants), or scaffold the Rust crate skeleton (`Cargo.toml`, `BlockDevice` trait, record codec)?

### Answer K

# Crash-safe embedded LSM key-value store for raw block devices

Prepared as a design plan (no code is executed here; the test harness is specified so it can be run once the project is scaffolded). The design targets a single-process, no-filesystem, LSM-tree store that writes sequential 4 KiB-aligned pages and never overwrites live data in place.

---

## 1. Goals and non-goals

**Goals**
- High write throughput: sequential writes, batched group commit, append-only layout.
- Crash safety: every acknowledged write survives power loss; no torn commits; never returns uncommitted data; never silently drops data.
- Embedded: bounded RAM, bounded metadata, no allocator growth, no filesystem dependency (no `/proc`, no mount points, no files other than the device).
- Raw block device only: all allocation is offset-based; no filesystem awareness.

**Non-goals (v1)**
- Multi-device / RAID replication (note as future work).
- Distributed coordination, transactions, or secondary indexes.
- Variable-size value "spill" areas (oversized values rejected at the API boundary).

---

## 2. Platform assumptions

| Item | Assumption |
|---|---|
| OS | Linux (embedded target), 64-bit little-endian |
| Device | Whole-block device (`/dev/block/...` or a partition of it). Formatted only by this store. |
| Sector size | 512 B or 4 KiB (detected; buffers always `max(4096, sector*)`-aligned) |
| Caches | Device honors `fsync`/`sync_data` (or has PLP). A device that silently ignores barriers is detected at `open`; then durability is best-effort and explicitly logged, not silently broken. |
| Process | Single-writer process; no mount of the device; we own the device exclusively. |

---

## 3. High-level architecture

```
                          +-------------------+
                          |   API / SDK       |
                          +---------+---------+
                                    |
                       +------------v------------+
                       |  Memtable (BTreeMap)    |  <-- 32 MiB cap
                       +---------+---------------+
                                 | full / flush trigger
                       +---------v---------------+
                       |  WAL (group commit)     |  fsync-before-ack
                       +---------+---------------+
                                 | flush
                       +---------v---------------+
                       | Immutable sorted runs   |  (segments, 2 MiB slots)
                       +-------------------------+
                       | Journal (immutable)     |  metadata commit
                       +-------------------------+
                       | Superblock (ping-pong)  |  2 valid slots
                       +-------------------------+
```

Key invariant: **no live data is ever overwritten in place.** Segments, journal segments, and WAL segments are written once and retired; only a superblock slot flip is "in place-ish" (and is made atomic by ping-pong + checksum).

---

## 4. On-disk layout

Fixed slot size: **4 KiB data page**; default slot sizes:

| Region | Default | Notes |
|---|---|---|
| Boot / superblocks | 8 × 4 KiB | 2 ping-pong + 6 spare |
| Free | 8 × 4 KiB | reserved |
| WAL | 2 × 8 MiB | circular, base_seq per segment |
| Journal | 2 × 16 MiB | ping-pong, immutable once committed |
| Segment space | rest of device | fixed-size slots (default 2 MiB) |

Two images are always valid at once, so the device never needs a "format and pray" path. `init` writes the first superblock pair and formats WAL/journal/segment regions.

### 4.1 Superblock slot (4 KiB)

| Offset | Field | Notes |
|---|---|---|
| 0 | magic (u64) | `0x4B4F...` fixed |
| 8 | format_version (u32) | |
| 12 | device_uuid (u128) | random at format, detected on open |
| 28 | generation (u64) | monotonically increasing; ping-pong selects older/newer |
| 36 | journal_slot_id (u32) | 0 or 1 |
| 40 | journal_byte_len (u64) | |
| 48 | last_flushed_seq (u64) | max seq in visible segments |
| 56 | total_seq (u64) | global sequence counter |
| 64 | segment_count (u32) | quick sanity |
| 68 | reserved(...) | |
| 4 KiB-8 | CRC32C (u64) | over all preceding bytes |

Write order on commit: pick the slot with the *older* generation, write + `sync_data`, and only then are the new fields authoritative. On recovery, choose the valid slot with the highest generation; ignore the other. Both can be valid; tie is impossible by monotonicity.

### 4.2 Journal segment (immutable)

```
[header(4KiB)]  {magic, version, id, generation, entry_count, CRC32C}
[entries...]
[footer(4KiB)]  {magic, CRC32C over all preceding bytes}
```

Entries are self-describing TLV records:

```
{ magic u16, kind u16, len u32, crc32c u32, payload }
kind = CreateSegment | DeleteSegment | CheckpointMarker
payload(CreateSegment) = {slot_id u32, level u8, generation u64, min_seq u64, max_seq u64,
                         min_key_hash u64, max_key_hash u64, byte_len u32, entry_count u64}
```

Recovery replays the journal slot referenced by the superblock; torn tail entries are detected by the length/CRC check and ignored.

### 4.3 WAL segment (4 KiB header + fixed payload blocks)

```
[header] {magic, version, slot_id, base_seq u64, write_offset u64, CRC32C}
[record] {magic u16, seq u64, timestamp u64, op u8 (Put/Delete), key_len u32, value_len u32,
          key, value, CRC32C of header+payload}   <- flushed to device immediately on commit
```

Each WAL segment is ≤ 8 MiB and has a base sequence so recovery can skip entries already flushed into visible segments.

### 4.4 Segment (immutable sorted run), 2 MiB default

```
[header(4KiB)]  {magic, version, slot_id, generation u64, level u8, min_seq u64, max_seq u64,
                 entry_count u32, data_block_count u32, bloom_offset u32, index_offset u32,
                 CRC32C}
[data blocks]   sorted by key, packed records:
                {key_len u32, val_len u32, seq u64, tombstone u8, flags u8, key, value}
                Each block ≤ 4 KiB (may be smaller)
[index block]   one 4 KiB block: sparse index {min_key_suffix, offset, len} per data block
[bloom block]   fixed 4 KiB: Bloom filter (~10 bits/entry), seeded per segment
[footer(4KiB)]  {magic, total_crc32c u64, CRC32C}
```

Integrity: footer CRC over the entire segment; validated on open and on compaction input.

### 4.5 Free-space management

Bitmap of 2 MiB slots kept **in memory**, rebuilt at startup as "all slots minus journal-visible segments." Garbage segments left by interrupted compactions/flushes are reclaimed for free without scanning. No persisted free list exists (it is derivable), which removes a whole class of corruption.

---

## 5. Write path (commit protocol)

1. `Store::put(key, value)`:
   - Acquire write gate; take `seq = total_seq++`.
   - Insert into memtable (BTreeMap, sorted) — still uncommitted.
2. WAL append: encode record `{seq, op, key, value}`; write to active WAL segment.
3. **Group commit**: when the current WAL batch reaches a threshold (e.g., 1 MiB or 2 ms), call `sync_data()`. Wait for the batch to be durable; then `Ok` and drop the record. Records in the batch ack together.
4. Acknowledge to caller **only after `sync_data` returns** — this is the durability contract.
5. Background: when memtable reaches its byte cap → seal memtable, flush to a new segment slot:
   - Write header/data/index/bloom/footer.
   - `sync_data`.
   - Journal commit: append `CreateSegment` to the active journal slot; `sync_data`.
   - Atomically publish? The journal entry is the publish. Superblock is **not** touched per flush (rare); checkpoint only.
   - Mark WAL segment(s) fully superseded; new WAL segment allocated.
6. Client-visible state changes only after step 3 (commit) and never before; step 2-3 are the only user-visible cost.

Large slowdowns: if WAL is full or memtable is at the hard limit → bounded stall. If all segment slots are full → `OutOfSpace` error (never silently drop).

---

## 6. Read path

1. Checkpoint lookup in memtable (lock-free-ish snapshot: clone Arc of immutable memtable at open).
2. L0-first ordering: apply leveled policy — for each level, check Bloom filter → index → data.
3. Overlap resolution: every segment carries a `generation` (monotone). For duplicates, the higher-generation visible segment wins. Duplicate segments exist only transiently (crash between compaction phases) and are resolved at read time; recovery scans and coalesces them at boot.
4. Values returned are bounded copies; API returns `Option<Vec<u8>>`.

No mmap on the device (avoids page-cache double buffering; `fsync` on mapped blocks is a platform-specific tail). O_DIRECT optional, off by default in embedded configs.

---

## 7. Durability guarantees and fault model

**Fault model**: arbitrary crash at any instruction, power loss mid-write, torn sectors, lost (not yet fsync'd) writes, device read/write errors, checksum-detectable corruption. No bit rot inside acknowledged, CRC-valid data; device firmware is assumed honest about fsync (or detected at open).

**Guarantee G1 (durability)**: any `put`/`delete` that returned `Ok` survives crash + restart (after recovery), assuming the device honors `sync_data`.

**Guarantee G2 (no partial commit)**: a client never observes a partial multi-record batch; either the whole batch is visible or none.

**Guarantee G3 (no resurrection)**: a `delete` that returned `Ok` hides the key after recovery.

**Guarantee G4 (no silent loss)**: if a visible segment fails CRC at open, `open()` fails with `CorruptSegment`; nothing is dropped silently.

**Sequence numbers** (`seq`, u64) are assigned monotonically and persisted in the superblock; recovery resumes from `total_seq`, so no seq reuse.

**Atomic commit protocol**:

```
write WAL → sync_data → ack        (data path)
flush:  write segment → sync_data →
        write journal entry → sync_data          (publish path)
checkpoint: build new journal → write+sync_data →
           write superblock slot (flip) + sync_data → free old journal slot
crash at any point ⇒ recovery falls back to the older (or current)
superblock + older journal, which is valid (CRC-protected).
```

Every commit point is an ordered sequence of writes ending in `sync_data`; a crash mid-sequence exposes only *unjournaled* state.

**Detection**: at `open`, validate both superblocks (CRC), detect device UUID. If neither valid → `Unformatted` (caller must run `init`). fsync-capability probe on the device fd; if the device lies about `sync_data`, either refuse to start (strict) or run in documented best-effort mode (non-strict).

---

## 8. Recovery

```
1. Validate superblock slot A and B. Pick valid one with higher generation.
2. Load journal referenced by superblock; replay TLV entries:
   - CreateSegment  → add to visible set
   - DeleteSegment  → remove from visible set
   - CheckpointMarker → skip (informational)
   Journal tail entries with invalid length/CRC are ignored (torn tail).
3. Visible set = segments recorded by journal ∪ in-memtable-sealed? No: only journal.
   WAL replay starts at seq = superblock.last_flushed_seq? Not needed:
   WAL entries are filtered by seq > max seq of visible segments (per-slot stored).
4. Scan WAL segments (header + records). For each valid record with seq greater
   than any visible segment's max_seq, re-insert into memtable.
   (Duplicate seqs in WAL: entries with seq ≤ visible max are ignored;
    duplicate replay is a no-op via seq.)
5. Validate visible segments (CRC footer). Failure → CorruptSegment error (G4).
6. Coalesce duplicate/overlapping segments (generation tie-break).
7. Reconstruct in-memory free-space bitmap = all slots - visible set.
```

Replay of a *full* WAL batch is guaranteed because every WAL append is flushed before ack; WAL entries with seq > visible max belong to un-flushed commits, which the client (possibly) never acked — recovery restores them as committed state, which is correct (client may have been lost mid-ack; recovering them as committed is permitted by G2's "whole batch" framing).

---

## 9. Compaction

Leveled hybrid:

| Level | Policy | Trigger |
|---|---|---|
| L0 | tiered — accumulate segments | #L0 ≥ 4 |
| L1–Ln | leveled, fanout ~10, key-range-partitioned | level size > budget (e.g., size_ratio × L{n-1}) |

**Mechanics**:
- Trigger: score = (size / budget) > 1 for a level, or #L0 ≥ 4.
- Select input segments; build output segment(s) from sorted merge:
  - Resolve duplicate keys by highest seq (oldest segments may have older values; merged entry keeps highest seq = newest value).
  - Keep tombstones only if any higher-level segment still contains the key (bottom-level compaction may drop tombstones).
- Atomic commit: write + fsync output segment → journal `CreateSegment` → fsync journal → journal `DeleteSegment(old)` → fsync journal.
- Crash-safe: journal intermediate state has *both* sets visible; reads resolve by generation; next checkpoint coalesces.

**Scheduling and throttling**:
- One background compaction thread (+ flush thread). Bit-budget accounting: pause writes when disk utilization > 80%; hard stop at 90%.
- Compaction budget: at most 1 byte scanned per K bytes written (default K=1/4); configurable per level.
- Bottom level (Ln) consolidation: compactions with fanout 10 bound read amplification; write amplification ≈ (fanout × levels)/2 ≈ 10–25×. Default segment size 2 MiB bounds write-amp and read amplification.

**Write amplification**: a logical 1 MB write ends up ~15–20 MB on disk over its lifetime. This is the classic leveled-LSM trade-off. We mitigate by keeping segments large, minimizing the number of non-bottom levels, and allowing larger per-level budgets at the deepest level. We expose write-amp counters in the stats API.

**Space reclaim**: deleted segments become free slots; bitmap is re-derived each boot (no persisted free list). Journal grows monotonically until checkpoint; checkpoints rewrite the journal to the current visible set and rotate the journal slot.

**Journal checkpoint** (triggered when journal utilization > 70% or every N segments):
1. Build in-memory journal (valid segments + watermark).
2. Write + fsync new journal slot.
3. Superblock commit (flip slot, fsync) — the *single* commit point.
4. Free old journal slot.

---

## 10. Concurrency & resource budgets (embedded)

| Component | Bound |
|---|---|
| Memtable cap | 32 MiB (default), configurable; hard stop at 96% |
| WAL batch | 1 MiB or 2 ms grace |
| Journal segment size | 16 MiB (default) |
| Segment size | 2 MiB (default) |
| Bloom bits | ~10 bits/entry/segment |
| Metadata index | one 4 KiB block per 2 MiB segment |
| Reader threads | lock-free reads against immutable segments (Arc) |
| Writer threads | bounded thread-pool for puts |
| Compaction | one thread; flush thread one; scheduler thread |

No threads for the API; the API is synchronous and simple. Asynchronous notifications are not needed.

---

## 11. Rust implementation sketch

Crate layout (no filesystem — device path is the only "path"):

```
src/
  lib.rs          public API + docs
  device.rs       BlockDevice trait (read_at/write_at/flush/sync_data/len)
  raw.rs          RawDevice impl (std::os::unix::fs::FileExt)
  memory.rs       MemoryDevice (tests)
  counting.rs     CountingDevice (write accounting, benchmark)
  fault.rs        FaultDevice (in-memory, truncates/loses last flush)
  layout.rs       region map, slot geometry, bitmap
  superblock.rs   superblock encode/decode/validate
  journal.rs      journal segment encode/decode/replay
  wal.rs          WAL segment + record encode/decode/replay
  segment.rs      sorted-run segment encode/decode/validate
  memtable.rs     BTreeMap + flush trigger
  store.rs        orchestrates Put/Get/Delete, group commit, flush, compaction
  compaction.rs   merge iterator, selection, scheduling
  error.rs        StoreError enum
  stats.rs        counters (sectors written, fsyncs, compaction bytes)
tests/
  integration.rs  open/init/round-trip
  recovery.rs     crash/restart at fixed points
  compaction.rs   merge/overlap/generation resolution
  proptest_crash.rs   property: committed prefix survives
  proptest_compaction.rs property: compaction preserves logical store
  fuzz_recovery   fuzz the journal/WAL decoders (proptest-ge? cargo-fuzz)
benches/
  throughput.rs   group commit vs strict
  write_amp.rs    counting-device accounting
```

Dependencies (small, audit): `crc32c` (or `crc32fast`) for checksums; `proptest`, `fastrand` (dev) for testing; `serde`/`bincode` only for internal records (or hand-rolled packing — prefer hand-rolled to keep ABI stable); no network/filesystem deps.

Rust notes:
- `unsafe` only for `O_DIRECT` flag and for `FileExt` positioned I/O; no `mmap`, no raw pointers.
- `Store: Send + Sync`; internal `Arc<Mutex<StoreState>>` for writes; readers lock-free on Arc'd immutable segments.
- Use `#[cold]` error paths that return `StoreError::Io`, `CorruptSegment`, `OutOfSpace`, `Unformatted`, `AlreadyCommitted` etc.
- `Store::close(self)` flushes memtable, deletes dead WAL, marks device "cleanly closed" (best-effort; recovery handles the rest).

API sketch:

```rust
pub struct Config {
    pub device_path: PathBuf,
    pub page_size: u32,            // default 4096
    pub memtable_cap: usize,       // default 32 MiB
    pub segment_bytes: u32,        // default 2 MiB
    pub wal_segments: u32,         // default 2
    pub journal_segments: u32,     // default 2
    pub strict_durability: bool,   // refuse open if sync_data is unsupported
}

impl Store {
    pub fn init(config: &Config) -> Result<()>;   // format fresh device
    pub fn open(config: &Config) -> Result<Store>; // recover + validate
    pub fn put(&self, key: &[u8], value: &[u8]) -> Result<()>;
    pub fn get(&self, key: &[u8]) -> Result<Option<Vec<u8>>>;
    pub fn delete(&self, key: &[u8]) -> Result<()>;
    pub fn flush(&self) -> Result<()>; // memtable → segment + fsync
    pub fn close(self) -> Result<()>;
    pub fn stats(&self) -> Stats;      // disk/fsync/write-amp counters
}
```

---

## 12. Testing strategy

### 12.1 Unit tests (per module)
- Superblock encode/decode round-trip; CRC reject on bit flip; generation ordering.
- Journal: TLV encode/decode round-trip; bad length/CRC → ignored; replay correctness with random Create/Delete sequences.
- WAL: record encode/decode; torn tail ignored; seq filtering (seq ≤ visible max ignored).
- Segment: write/read round-trip; footer CRC reject on tamper; Bloom filter false-positive rate sanity (~1%).
- Memtable: capacity trigger, seal, iterator yields sorted entries.
- Compaction: sorted merge with duplicates (highest seq wins), tombstone retention rules, output is sorted & CRC-valid.

### 12.2 Property tests (proptest)

1. **Recovery prefix**: generate a workload of Puts with known seqs (in-memory counting device + FaultDevice), restart the store at a *random crash point*; assert: every put that returned `Ok` is present after reopen; no uncommitted put is visible; `get` on uncommitted keys returns the latest committed value (not negative).
2. **Compaction preserves content**: run workload with deletions and updates; trigger compaction (force); after compaction, `get` results identical to pre-compaction state; overlap/generation resolution correct; no-double-visible (`Ok(Some)` always exists).
3. **Crash during compaction**: force crash between `CreateSegment(output)` and `DeleteSegment(old)`; after recovery, reads still correct (generation tie-break); visible set contains neither half-merged segments.
4. **Crash during checkpoint**: crash between new journal write and superblock flip; recovery falls back to old journal; no data loss.
5. **WAL tail corruption**: random truncation of the WAL payload; recovery must recover up to the last valid record; final flush-visible content matches the "committed prefix" of the workload.
6. **Device-error tests**: inject write failures (returns Err mid-commit); assert the call returns error and is recoverable (no hang, no state corruption).

### 12.3 Crash-injection harness

The `FaultDevice` wraps any base device:
- Keeps an ordered journal of every `write_at` + `flush`.
- On `flush`, record a *checkpoint event*.
- Crash = drop all unflushed writes; restart the store (new instance on the same device) — simulates restart after crash.
- Torn-write mode = truncate the last write at a random byte offset (e.g., mid-superblock, mid-journal-entry, mid-WAL-record).

Crash points to attempt (bounded): after each `sync_data`, after each segment footer, after each superblock flip, after each journal entry, mid-WAL-record. That's ~30-50 points; all are cheap with `MemoryDevice`.

Property tests and crash tests use **seeded RNG** (`fastrand`) so failures are reproducible.

### 12.4 Fuzzing

- `journal.rs` replay: fuzz decoding arbitrary bytes → always terminates, never panics, never returns data that fails its internal CRC.
- `superblock.rs`: fuzz slot parse; never panic.
- `wal.rs`: fuzz record parse.
- `segment.rs`: fuzz footer/CRC handling.

`cargo-fuzz` targets: a handful (superblock, journal, journal replay, WAL replay, segment footer). proptest covers logic; fuzz covers coverage holes.

### 12.5 Integration tests

- `init` on a fresh device; repeated `open` after `close`; round-trip Put/Get across multiple sessions.
- Full lifecycle: init → writes → flush → checkpoint → crash → recovery → writes → compact → crash → recovery → assertions.
- Journal checkpoint by brute force (force many checkpoints): no data loss, no unbounded journal growth.
- Out-of-space handling: tiny device; fill → assert `OutOfSpace`; no hangs.
- O_DIRECT path (optional, opt-in test with a real loop device): alignment correctness.

### 12.6 Device testing (documented, not run in this session)

- `losetup` loop device (2–4 GB) + `init` + full integration suite.
- Real eMMC/SD card (embedded target): endurance, fsync behavior, PLP behavior (verify superblock commit on power loss).
- Kernel option to verify fsync honesty: probe at open; failure → refuse.

### 12.7 Benchmarks (measure, don't assert)

- `benches/throughput.rs`: random 1 KB values uniform + Zipf; measures:
  - puts/s, flush rate, group-commit batch size distribution (target ≥ 100k puts/s on NVMe-class host, ≥ 20k on eMMC-class)
  - fsyncs/s (amortized: ≤ 1 per 1 MiB or 2 ms)
  - write amplification via CountingDevice (target < 25×)
  - recovery time vs. device size and visible segments (target < 5 s for 10 GB)
  - tail latency: p99 puts/s at 1/4 and 1/2 load
- `benches/write_amp.rs`: bytes written per logical byte across compaction levels.

### 12.8 Reference-model comparison

In-memory model (`BTreeMap<Vec<u8>, Vec<u8>>`) re-required to be in sync with the store after every committed prefix; this is the oracle for recovery property tests — at any crash point, the decoded-from-store visible set must equal the model's committed prefix exactly.

---

## 13. Milestones

| # | Milestone | Outcome |
|---|---|---|
| 1 | Device layer + superblock + init | open/init/validate; integration round-trip |
| 2 | WAL + group commit + memtable | durability G1/G2; property test on committed prefix |
| 3 | Segment flush + journal publish + recovery | flush → recovery → content identical |
| 4 | Bloom/index + read path + compaction | reads under compaction; write-amp measurement |
| 5 | Checkpoint + superblock flip + WAL reset | bounded recovery; crash-during-checkpoint tests |
| 6 | proptest crash + torn-write + fuzz targets | 100% branch coverage on critical paths |
| 7 | Loop-device + embedded-device benchmarks | measured throughput/write-amp/recovery |

---

## 14. Risks & open decisions

| Risk | Mitigation |
|---|---|
| Device lies about fsync | open-time probe; strict vs best-effort mode; superblock double-write |
| Write amplification on embedded media | large segments; deepest-level budgets; measure and cap |
| Journal growth at boot | checkpoint trigger; bounded journal slot size; idempotent replay |
| Slow recovery on large devices | chunked journal replay; journal checkpoint on boot; bound visible-segment scan |
| Bitmap rebuild at boot | linear in slots; cheap (1 read per visible segment); checkpoint accelerates |
| Tombstone explosion | bottom-level compaction deletes tombstones |

Decisions to confirm with the team: slot sizes, group-commit thresholds (1 MiB / 2 ms vs 2+ decimal variants), fanout 10 vs 16, checksum algorithm (CRC32C as default; optional AES-MDX for authenticated writes), O_DIRECT default, and the memtable cap vs available RAM on the embedded target.

---

## Summary

A sequential, append-only LSM-tree on a raw device with two superblock ping-pong slots, an immutable journal, a group-commit WAL, CRC-protected immutable segments, leveled compaction, and checkpointed metadata. The write path is batched (group commit) and never overwrites live data; durability is the `fsync`-before-ack contract, with recovery restoring exactly the committed prefix. Testing combines unit/property/fuzz/crash-injection with a memory-backed device that makes the durability guarantees verifiable in-process, plus an optional loop/embedded-device integration tier.

Since no code was executed in this session, the milestones above are a concrete path to implementation and their tests define the acceptance criteria.

### Answer L

# Crash-Safe Embedded KV Store on a Raw Block Device — Design Plan

## 0. Target & constraints

- **Workload:** embedded (single process, single writer), **high write throughput**.
- **Storage:** raw block device (e.g., `/dev/nvme0n1`, partition, or loopback/NBD for tests). No filesystem → **no `rename()`, no atomic metadata ops, no directory semantics**. Everything must be crash-safe by construction.
- **API:** `put / get / delete / iterator / write_batch`, plus durable commit semantics we get to define precisely.

**Commit contract (define this explicitly, it drives everything):**
> A batch is *committed* iff its WAL frames have been flushed+synced to the device and the commit record was acknowledged. On crash, all committed batches are present; uncommitted ones may be partially present or absent (never corrupt visible state).

---

## 1. Storage design

### 1.1 Overall structure: LSM tree (append-only, write-optimized)

A B-tree forces random writes and read-modify-write amplification; for high write throughput, use a **log-structured merge tree**:

```
writes → WAL (append-only frames) → memtable (skip list)
        → immutable memtable → SSTable flush (append-only)
        → tiered/leveled compaction → new SSTables
```

- **Memtable:** lock-free-ish skip list or `BTreeMap` behind a sharding lock; double-buffered (active + N immutable awaiting flush) with **backpressure/write-stall** when pending flushes exceed a threshold (never OOM).
- **SSTable:** sorted blocks (e.g., 4–32 KiB blocks), prefix-compressed keys, sparse index, optional Bloom filter, per-block CRC. Immutable once written.
- **Files as extents:** there is no filesystem, so a "file" is a **fixed-capacity segment region** on the device. Segments are the unit of allocation and GC.

### 1.2 On-device layout

```
[ Superblock A ][ Superblock B ]        // fixed offsets, alternating
[ Segment 0 ][ Segment 1 ] ... [ Segment N ]   // equal-size slabs (e.g. 256 MiB)
```

- **Superblock:** magic, version, device geometry, segment size/count, **generation number**, CRC, pointer to the active manifest checkpoint. Two copies; write-inactive-copy → sync → flip active marker. This is the root of atomicity on a raw device.
- **Allocation bitmap:** which segments are free / WAL / SSTable / garbage. Kept *derived* from the manifest + superblock, not itself the source of truth (see §2.3).
- **WAL frames:** `[crc][len][type][lsn][payload]`, types: `BATCH`, `MEMTABLE_FLUSH`, `COMMIT_MARKER`, `CHECKPOINT`. Group commit: many batches share one fsync.
- **Alignment:** honor device logical/physical sector size (query via `ioctl BLKSSZGET`/`BLKSECTGET`); never straddle sectors for records that must be torn-write-safe.

### 1.3 I/O path

- Open device `O_DIRECT` (aligned buffers, own block cache) to avoid page-cache double caching and make flush semantics real; fall back to buffered+`fsync` mode for tests/spinning disks.
- **io_uring** (or at minimum `pwritev` batching) for flush/compaction throughput; one writer thread per device, background flush/compaction workers.
- Rust specifics: `rustix` for `fsync`/`fallocate`-style ioctls, `crc32c` or `xxhash-rust`, arena allocator for memtable, `thiserror` for errors, avoid per-op allocation in the hot path.

---

## 2. Durability & crash consistency

### 2.1 The raw-device problems

1. **No atomic rename** → never depend on "write temp file, rename".
2. **Torn writes** beyond sector size → any multi-sector write can interleave old/new data.
3. **Write cache lies** → `write()` returning ≠ durable; need `fsync`/`fdata_sync` and ideally **FUA** or `sync_file_range` + device cache flush semantics.
4. **Metadata vs data ordering** → classic two-general problem; solved with A/B copies + generation numbers + checksums.

### 2.2 Durability mechanisms

- **Checksum everything:** per WAL frame, per SSTable block, per manifest record, superblock. On recovery, a bad CRC means "torn/truncated" → truncate or discard, never surface corrupt data.
- **Torn-write policy:** WAL replay stops at the first invalid/incomplete frame (truncation is *safe* — it can only lose uncommitted tail). SSTable footer carries CRC + generation; invalid footer ⇒ garbage segment, reclaimed by GC. Manifest checkpoint copies carry generation; higher generation + valid CRC wins.
- **Atomic superblock flip (two-copy protocol):**
  1. Write new superblock to inactive slot, `fsync`.
  0. Write new slot, `sync`, then update active pointer — or keep both valid and pick max generation on boot.
- **Manifest (the live-set of SSTables):** append-only log of deltas (`ADD/DELETE table`, `COMPACT`, `CHECKPOINT`) + periodic full checkpoints. Checkpoint published atomically via the superblock indirection. **Ordering rule:** new SSTables are fully durable *before* the manifest checkpoint referencing them is durable; old tables/WAL are only freed *after* the checkpoint that drops them is durable.
- **WAL segment GC:** a WAL segment may be deleted only after (a) the memtable it fed has been flushed to SSTables, and (b) a durable manifest checkpoint exists that doesn't need it. Track `min_live_lsn` in the superblock.
- **Recovery procedure:**
  1. Read superblocks → pick highest valid generation → get manifest checkpoint.
  2. Replay manifest deltas since checkpoint → live SSTable set.
  3. Replay WAL from checkpoint LSN → rebuild memtable; drop invalid tail frames.
  4. Reclaim segments not referenced by manifest (orphan GC).
  5. Open. Target: recovery bounded by WAL-since-last-checkpoint, not whole device.
- **Configurable durability tiers:** `strict` (fsync every group commit), `balanced` (fsync every ~10–100 ms or N batches), `async` (test only). Document exactly what each guarantees.

### 2.3 Space management without a filesystem

- Segments are **typed slots** (WAL / SST / free); the manifest is the only source of truth for contents.
- GC = find unreferenced segments, reuse for new WAL/SST. Compaction writes new segments and frees old ones only after manifest commit (§2.2 ordering).

---

## 3. Compaction

**Recommendation: size-tiered (universal-style) first, leveled optional later.** Tiered minimizes write amplification → matches the write-throughput goal.

- **Trigger:** bytes written since last compaction vs. threshold (write-amplification budget, e.g., trigger when WA > 10×), or tier count/size rules.
- **Merge:** K-way merge of selected tiers → new SSTable(s); tombstones dropped only when provably covered by all lower tiers (or at bottom tier); TTL expiry honored.
- **Compaction = manifest transaction:** new tables added + old removed in one atomic checkpoint publication; old segments freed after durability.
- **Interaction with flush:** flushed immutable memtables enter as level-0-like inputs; compaction threads never block the WAL write path (only the stall backpressure does).
- **Read path impact:** tiered → more SSTables to probe; mitigate with Bloom filters, per-tier indexes, block cache. Document read-amplification tradeoff.
- Later option: **leveled compaction** for read-heavy deployments; same manifest machinery.

---

## 4. Testing plan (this is where crash-safety is won or lost)

### 4.1 Deterministic fault-injection harness
- Device abstraction layer over: (a) real block device, (b) file-backed, (c) in-memory fake that **simulates torn writes, fsync errors, and write reordering**.
- **Crashpoint framework:** named injection points at every durable step (after WAL append, before/after fsync, during SSTable write, during manifest checkpoint flip). Tests: run workload → inject crash at point *k* → reopen → assert invariants. Exhaustively sweep *k*.
- Simulate process `kill -9` and machine power loss (drop all unwritten state; model device cache honestly).

### 4.2 Property-based / invariant tests
- `proptest`-driven random op sequences with random crash points. Invariants checked after recovery:
  1. **No committed batch lost** (per the §0 contract),
  2. no corrupt data ever surfaced (all reads validated against a reference model),
  3. device state always re-openable,
  4. no segment leaks / double-allocation (allocator audit).

### 4.3 External validation
- **QEMU/NBD or loop-device tests** for real kernel block-layer semantics (sector atomicity, flush/FUA behavior) — file-backed tests can't catch these.
- **Fuzzing** (`cargo-fuzz`/AFL) of every on-disk parser: WAL frames, SSTable reader, manifest, superblock. Corrupt-bytes-in → must error cleanly, never panic/corrupt.
- **Torn-write tests:** monkeypatch the device to truncate/interleave writes at every possible offset.
- **Recovery torture:** crash during compaction, during manifest flip, during superblock flip, during segment reuse — each must recover to a consistent state.

### 4.4 Performance & ops tooling
- Criterion benchmarks: random/sequential write throughput, write amplification counter, compaction CPU/IO cost, recovery time.
- `verify` subcommand: full-device scan, checksum audit, orphan/leak report.
- `dump`/`replay` tools for debugging on-disk state.

---

## 5. Milestones

| # | Deliverable |
|---|-------------|
| M0 | Block-device abstraction (O_DIRECT, sector queries), segment allocator, superblock A/B + CRC |
| M1 | WAL frame codec + group-commit append + recovery replay |
| M2 | Memtable + immutable flush path + backpressure |
| M3 | SSTable writer/reader, point lookup + iterators, Bloom filters |
| M4 | Manifest log + atomic checkpoint publication + full recovery ordering (§2.2) |
| M5 | Size-tiered compaction + segment GC |
| M6 | Crashpoint/fault-injection harness, property tests, fuzzing, QEMU tests |
| M7 | Durability-tier config, io_uring tuning, benchmarks, write-amp budget |

**Riskiest parts, in order:** manifest/superblock atomicity ordering (M4), torn-write handling on real hardware (M6), compaction/GC interaction with WAL retention (M5). Schedule the crash-testing harness early (M0–M1), not as an afterthought — retrofitting crash safety is far more expensive than building for it.
