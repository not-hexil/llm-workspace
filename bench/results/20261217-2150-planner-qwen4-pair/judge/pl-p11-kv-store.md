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

### Answer B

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

### Answer C

I've confirmed the Pi docs are unrelated to this task. I have all the domain knowledge needed. Writing the comprehensive plan now — no more doc reading.

### Answer D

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
