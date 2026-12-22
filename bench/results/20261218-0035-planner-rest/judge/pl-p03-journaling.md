# Task pl-p03-journaling

## Prompt

An ext2-like filesystem in a hobby kernel corrupts metadata after power loss. Plan adding ordered-mode
metadata journaling: on-disk journal layout, transaction lifecycle, the write ordering rules, recovery, and
how to verify crash consistency.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Journal layout with descriptor/commit blocks (and checksums) and a superblock tracking head/tail
2. Ordered mode: data blocks written before the metadata transaction commits
3. Explicit write barriers / FLUSH+FUA ordering between journal writes, commit block and checkpoint
4. Recovery replays only fully committed transactions, idempotently
5. Checkpointing and journal space reclamation (tail advance) with handling of a full journal
6. Crash testing by injecting power cuts at every write (e.g. block-device write log replay) and fsck after recovery

## Answers

### Answer A

Note on constraints: the environment only exposes read-side tools (`read`/`grep`/`find`/`ls`), so there is no file-creation tool — the deliverable is this plan, stated in full here (plus the exact artifacts to create once write access exists).

# Ordered-Mode Metadata Journaling — Plan

## 0. Context and scope

**Problem.** The ext2-like filesystem writes in place, with no journal. A power loss between writing metadata (inode table, bitmaps, directory blocks, superblock) and the rest of a multi-block update leaves the filesystem in an inconsistent state (double-allocated blocks, lost inodes, dangling directories) and needs an offline fsck to repair.

**Approach.** Add an *ordered-mode* metadata journal — the same model ext3/ext4 use, adapted to a single-disk hobby kernel:

- Only **metadata** blocks are journaled (never data blocks).
- Data blocks are written **in place**, but forced to disk **before** the commit record is durable (ordered-mode ordering rule).
- Metadata blocks are written to their destinations only **after** the commit is durable, and the journal is checkpointed after writeout.
- Crash recovery replays outstanding committed transactions idempotently.

**Non-goals (explicitly out of scope):** full data journaling, writeback mode, multi-device journals, concurrent transactions, online expansion of the journal.

**Assumptions.**
- Single disk; ext2-like on-disk format: superblock at block 0 with fixed backup copies, block size 1 KiB/2 KiB/4 KiB, 32-bit block numbers (absolute block numbers stored as u64 in journal records).
- Hobby kernel: journal transactions are **serialized** (one in-flight TX). Per-TX concurrency can be relaxed later; the on-disk design already supports it (64-bit TX ids).
- No existing crash-safety work (no journal, no wear-leveling).

---

## 1. On-disk journal layout

### 1.1 Journal region

Reserved **at format time**, as a contiguous block range of the same block size as the filesystem, after the last backup superblock. Configuration lives in the superblock (new fields, version bump):

```
journal_version     u32     0 = no journal, 1 = ordered mode
journal_start_block u64     absolute first data block of the journal region
journal_blocks      u32     total blocks in the region (2 JSB copies + data blocks)
```

Because the JSB is self-describing, recovery needs only the journal region; the fs superblock superblock is itself a metadata block journaled like any other.

### 1.2 Inside the region

```
block j_first+0 : primary Journal Superblock (JSB)
block j_first+1 : backup Journal Superblock (JSB)
block j_first+2..j_first+j_blocks-1 : circular data region (records)
```

### 1.3 Journal superblock (JSB) — 1 block, duplicated

```
magic           u32      "JJNL" = 0x4A4A4E4C
version         u32      1
start_block     u64      absolute first block of the region
block_size      u32      fs block size (bytes)
data_blocks     u32      number of data blocks in the region
last_committed_tx u64    id of the last committed transaction (0 = none)
head            u64      block offset (within region) of next write position
tail            u64      block offset of oldest uncheckpointed record (empty -> head==tail)
error_code      u32      diagnostic: last commit failure code, 0 = ok
reserved        bytes    ...
crc32c          u32      CRC-32C over all preceding bytes
```

Dual copies (primary + backup) absorb torn JSB writes: on mount, pick the CRC-valid copy with the highest `last_committed_tx`. No valid copy ⇒ journal is treated as empty and the fs is handed to fsck (fail-safe).

### 1.4 Records in the circular data region

Block-aligned records with a compact per-block header (the ext3 pattern; the metadata payload spans multiple blocks):

```
struct jrec_hdr {       // occupies the first 32 bytes of each journal block
    magic        u32    "JREC" = 0x4A524543
    version      u32    1
    type         u32    1 = metadata block snapshot
    tx_id        u64    transaction that wrote this record
    record_len   u32    total payload bytes of this record (metadata block)
    frag_offset  u32    payload bytes before this block within the record
    flags        u32    bit0 = last fragment of the record
    crc32c       u32    CRC-32C over the header + this block's payload
};                      // payload = raw contents of a metadata block, fragmented
```

A metadata block (e.g., 1024-byte inode table) is split across enough journal blocks to fit — each journal block brings `block_size - 32` bytes of payload. Head/tail are block offsets within the region (head wraps at 0), so the region is a classic circular buffer.

**Record granularity rule:** one record per metadata block; blocks of the same TX appear contiguously. No partial-block records are ever written.

---

## 2. Transaction lifecycle

### 2.1 State machine

```
FREE
  └─ begin                     → BUILDING
BUILDING
  └─ metadata dirty in TX      → (stage) : write record fragments into region at head
                                (stall if region full — see 7)
  └─ commit() called           → STAGING
STAGING
  └─ flush data + journal;    → COMMITTED (commit point = JSB durable)
     write dual JSB copies;
     fsync device
COMMITTED
  └─ write metadata to destinations; fsync;
     checkpoint (rewrite JSB copies, head = tail, fsync)
                               → FREE (lazy checkpoint allowed)
```

### 2.2 Commit protocol (ordered mode)

```
commit(t):
  (a) flush t's dirty data blocks to disk            # in-place, rule R2
  (b) flush the journal region (fsync)               # rule R1
  (c) fsync device — journal records + data durable
  (d) write dual JSB copies:
        last_committed_tx = t.id,  head advanced past t's records
  (e) fsync device                                   # = COMMIT POINT
  (f) write t's metadata blocks to their destinations
  (g) fsync device
  (h) checkpoint: rewrite dual JSB copies (head = tail, empty); fsync
```

Where (a)–(e) is the ordered-mode rule, (f)–(h) the post-commit writeout (the journal becomes reusable only after (h)).

**States are deterministic:** a TX is *committed* iff JSB (the freshest CRC-valid copy) carries `last_committed_tx >= t.id`. Crash before `(e)` ⇒ uncommitted, replay discards it. Crash after `(e)` ⇒ committed, replay applies it.

### 2.3 Crash semantics

- **Crash in BUILDING/STAGING** → never committed: uncommitted journal records and uncommitted data blocks are discarded. Partially-written data blocks may remain on disk, but no metadata references them (metadata never landed) → invisible, reclaimed by fsck.
- **Crash in (f)–(h)** → committed; recovery replays from the journal (idempotent) — this is the normal crash case, not an exceptional one.

---

## 3. Write ordering rules (numbered; each with "why")

- **R1 — Journal payload durable before commit record.** Flush the region before writing the JSB; a commit record must never point at journal bytes the disk has not acknowledged.
- **R2 — Data durable before commit record.** The TX's dirty data blocks are flushed to disk before the commit record is written. This is the ordered-mode rule: it is what makes the on-disk data faithful to the post-commit metadata state.
- **R3 — Commit = single well-ordered durable write.** The dual-JSB write + barrier is the only commit point. Dual copies + CRC make a torn commit write detectable rather than silently accepted; mount picks the highest-valid one.
- **R4 — Metadata destinations only written after commit is durable.** Writeout happens at (f); nothing on disk may reflect an uncommitted transaction's metadata.
- **R5 — Journal blocks are never rewritten until checkpointed.** Reuse is gated on the checkpoint (h); a TX whose records were not checkpointed must not be overwritten by a later TX (stall instead — see §7).
- **R6 — fsync returns only after the TX reaches the checkpoint point**, i.e., metadata blocks are durable on disk, not merely journaled. This gives the caller a strong, unambiguous durability guarantee.
- **R7 — Recovery is driven solely by the JSB commit counter.** Replay trusts only (a) CRC-valid records backed by a JSB that says they're committed, and (b) idempotence: replaying the same records twice is harmless.
- **R8 — No commit may depend on unflushed buffers.** Every commit-related path must fsync the journal and data before the commit record is written.

---

## 4. Recovery

Mount path (unconditional, on every boot):

1. **Read JSB primary + backup.** Pick the CRC-valid copy with the highest `last_committed_tx`. If neither is valid:
   - If the fs superblock/backups read cleanly and fsck bootstrap passes → journal is empty/fresh; initialize head = tail = 0; mount.
   - Otherwise → declare fs suspect, run fsck, do not mount for writing. (Fail-safe: never "trust" a destroyed journal.)
2. **Scan the data region from tail to head** (wrapping at 0). Parse records; each journal block's header is CRC-checked. **Stop at the first torn/invalid record** — treat everything past it as garbage tail (uncommitted/never-committed; discard, do not replay).
3. **Collect committed TXs** (id ≤ `JSB.last_committed_tx`, in ascending order).
4. **Replay each committed TX**, in order: for each metadata block of the TX, copy the reassembled payload (concatenated fragments in `frag_offset` order, CRC-verified per block, whole-record) to its destination block. Validate every destination block number (within metadata ranges — inode tables, bitmaps, directories, superblocks) before writing. fsync after the replay batch. Replay is **idempotent** — a crash mid-replay resumes the same sequence with the same result.
5. **Checkpoint**: rewrite dual JSB copies with head = tail (empty); fsync.
6. Mount the fs; run the fsck-equivalent check in test builds.

**Recovery invariants:**
- I1 — after recovery, every TX with an fsync'd boundary before the crash is fully applied.
- I2 — no TX is applied twice (replay idempotence; also `JSB.last_committed_tx` is never decremented).
- I3 — no uncommitted TX is applied.
- I4 — the journal region starts empty (head == tail) at mount time.
- I5 — replay surviving a crash at any byte of the journal is safe (torn-record stop rule).

---

## 5. Journal space management

- **Circular buffer**, `data_blocks` records max. A TX that would exceed remaining space stalls (waits for checkpoint) or fails with "journal too small" — never silently overwrite uncheckpointed records (rule R5).
- **Lazy checkpointing** is allowed: checkpoint only when the journal is ≥ half full, on TX count threshold, or at fsync time (rule R6 requires checkpoint before fsync returns). Recovery is idempotent, so a lagging checkpoint never loses work — it only delays reuse.
- **fsync waits for the checkpoint of the calling TX** (rule R6): strong guarantee, at the cost of up to two extra fsyncs per commit. A cheaper "return at commit" variant is possible; document the trade-off, default to the strong one.

---

## 6. Verification of crash consistency

This is the core of the plan; do not skip Phase D (recovery interruption).

### Phase A — unit tests
- Record encode/decode round-trips; CRC mismatch → reject; torn header → reject; whole-record reassembly across fragments; circular head/tail arithmetic; dual-JSB pick-highest-valid; replay-destination validation; duplicate JSB handling.

### Phase B — shadow model + invariant checker
Deterministic driver writing known data (create/write/append/fsync/delete) into a tiny fs; a deterministic *probe* pattern (e.g., repeating bytes with a sequence number at each record boundary). After every simulated crash + recovery:
- Every fsync'd data write reads back byte-for-byte identical to the model.
- Journal starts empty (head == tail).
- Every TX that fsync'd before the crash is applied exactly once (record replays by id).
- Checksums: free-block counts match inode table; directories reference valid inodes; no dangling block-map entries.
- FSck (light or full) passes.

### Phase C — crash harness (the main event)
A fake block device that keeps a volatile "not yet flushed" buffer model and drops it on power loss:
- Every ordering barrier in the journal (flush, fsync, JSB write, writeout, checkpoint) is a **crash point**.
- **Exhaustive sweep**: for each scenario (a small deterministic operation corpus), cut power at every barrier, reboot, run mount + recovery + Fsck + shadow-model check.
- **Randomized soak**: seeded random cut points and operation sequences; thousands of runs; deterministic seeds for repro.
- Tear simulation: mid-block torn writes (write half the JSB, then cut).
- Recovery-interruption: cut power mid-replay (during step 4 of recovery); re-run until stable; final state must equal the fully-recovered state (idempotence).
- Journal-full: tiny journal (e.g., 8 data blocks) forces stalls; verify no deadlock via watchdog/timeout; progress under backpressure.

### Phase D — hardware drills (optional, final)
Real power cuts with a switched supply and an in-band serial-console probe; serial output lets you verify the exact byte sequence that crossed the barrier before the loss.

### Phase E — CI integration
Matrix: block sizes {1024, 4096} × journal sizes {small, large} × configs; nightly long soaks; deterministic seeds in the test suite (replay every failure deterministically); crash-point counters as telemetry (transactions committed, stalls, replay count).

### Deliverable checklist (verify before merge)
1. Crash-safety passes at every barrier × corpus (exhaustive).
2. Soak (≥ 10⁴ randomized crashes) with zero invariant violations.
3. Recovery-interruption suite passes (no "replay twice" or "replay lost").
4. Fsck passes on 100 % of post-recovery boots.
5. fsync'd data byte-identical to model in 100 % of crash-resumes.
6. Zero "journal overwrite uncheckpointed record" or "commit before data" violations.

---

## 7. Integration & rollout

1. **Format change**: superblock gains the 3 journal fields; `journal_version` bump; all format-time paths write a fresh journal (start_block, blocks, dual JSB copies, empty head/tail).
2. **Kernel/TX hooks**: a `transaction` abstraction wrapping begin/commit/checkpoint; dirty metadata tracked per TX; data tracked per TX.
3. **Mount/recovery**: the §4 path on every mount.
4. **fsync**: waits for checkpoint (rule R6).
5. **fsck**: extended to (a) repair bitmap/inode/directory inconsistencies and (b) validate the journal region, discarding torn records safely.

**Risks & open questions (decide at implementation time):**
- Whether fsync waits for checkpoint (strong) vs just commit (weaker, faster). Recommend strong default.
- Journal capacity: pre-allocated at format (recommended) vs growable. Recommend pre-allocated.
- Whether to journal the superblock like any metadata block (recommended simplest, self-describing journal) — note the recovery chicken-and-egg is solved by the JSB being self-describing.
- Whether to allow a TX to span the journal wrap (stall + checkpoint) vs fail with "journal too small". Stall is the better default; fail as a safety valve.

---

## 8. Appendix — pseudo-code sketch

```c
/* --- on-disk layout (see §1) --- */
struct jsb     { u32 magic, version, block_size, data_blocks,
                 u64 start_block, last_committed_tx, head, tail;
                 u32 error_code, reserved[...], crc32c; };
struct jrec_hdr { u32 magic, version, type, flags,
                  u64 tx_id, u32 record_len, frag_offset, crc32c; };

/* --- commit (ordered mode) --- */
int journal_commit(tx) {
    flush_data(tx);                      /* R2 */
    flush_journal_region(tx);            /* R1 */
    fsync(dev);
    write_dual_jsjs(tx->id, tx->head_end);/* R3, single commit point */
    fsync(dev);
    for (m in tx->dirty_metas)
        write_to_destination(m);         /* R4 */
    fsync(dev);
    checkpoint(tx);                      /* JSB: head = tail */
    fsync(dev);
    return committed_ok;
}

/* --- recovery (§4) --- */
void journal_recover(dev) {
    jsb = pick_highest_crc_valid(dev->jsb_primary, dev->jsb_backup);
    if (!jsb) { fsck_and_exit(); return; }
    for (tx_id in jsb->last_committed_tx down to 0, by ascending id) {
        records = scan_region(jsb->tail, jsb->head);    /* stop at torn record */
        for (rec in records where rec.tx_id == tx_id)
            copy_to_destination(rec);      /* after block-number validation */
    }
    fsync(dev);
    write_dual_jsjs(0, tail=head); fsync(dev);
}
```

**Bottom line:** the journal is a self-describing circular buffer with a duplicated CRC-checked superblock as the single commit point; commits write data and the payload first, then the commit record, then metadata; recovery scans and replays idempotently; and crash consistency is verified by exhaustive barrier-cut sweeps, shadow-model invariants, recovery-interruption tests, and seeded soaks — all wired into CI so no commit lands without crash-safety telemetry.

### Answer B

The environment only provides read-only inspection tools (no shell or file-writing capability), so the plan is delivered as the response itself. Here is the complete design plan.

---

# Ordered-Mode Metadata Journaling — Design Plan

**Scope:** add ordered-mode metadata journaling to a hobby ext2-like filesystem (in-place metadata writes, unjournaled, corrupted by power loss). This is the metadata side of what ext3 calls `data=ordered`: journal metadata transactions so metadata updates are atomic; keep file data blocks out of the journal but ordered so that a directory entry never becomes visible before its file's data is durable.

**Non-goals (explicitly out of scope):** data-block journaling (`data=journal`), writeback mode, soft-updates/intent logging, deferred allocation, online growth, concurrent multi-writer transactions. The journal is designed for the single-writer, serialized model a hobby kernel already has.

---

## 1. Correctness contract and scope

After any crash/power loss, at next mount:

- **C1 (metadata atomicity).** Metadata on disk always reflects a *subset of committed transactions, in order* — never a half-applied transaction, never a state where a directory entry, inode, bitmap, or free-block counter is inconsistent with its neighbors (e.g., a block counted as free while referenced, or an inode with size > 0 but data blocks never allocated).
- **C2 (ordered visibility).** A directory entry that survives a crash points to a file whose data blocks are all on disk and readable. (Orphaned data blocks may exist after a crash — they are reclaimed by fsck, never surfaced as a file.)
- **C3 (idempotence).** Replaying the journal any number of times produces the same final on-disk state.
- **C4 (no metadata before journal).** No home metadata block is ever overwritten before its transaction's commit record is durable.

Worst-case outcome of a crash inside recovery: the filesystem is mounted with the journal fully replayed and consistent, or mounted read-only with a "requires fsck" verdict — never silently inconsistent.

---

## 2. Storage model assumptions (state explicitly, since the hobby kernel must provide this)

This design assumes a storage shim that provides:

1. **Buffered writes:** `write(block_addr, data)` — may be reordered freely.
2. **Barriers:** `flush_range(start, end)` / `flush()` — after the barrier returns, all writes issued before it are durable. A `fsync()`-style barrier per device.
3. **Torn writes:** a single block write may be interrupted mid-write (power loss partway through a 4 KB store). Each written block may therefore be partially old, partially new, or zeroed on-disk.
4. **Full crash:** at any moment all unflushed writes are lost; flushed writes survive.
5. **No atomic multi-block writes.** A transaction spanning blocks is only atomic via the journal, never via hardware.

Everything in the design follows from these rules; nothing relies on the device ordering writes on its own.

---

## 3. On-disk layout

### 3.1 Journal region

At mkfs time the filesystem reserves a contiguous **journal region** inside the filesystem but outside the allocatable range:

```
+---------+--------------------+------------------------------+
| ext2 sb |  group desc + bitmaps + inodes + data   | journal region |
| (block 1) |                                          |              |
+---------+--------------------+------------------------------+
                                                      +--------------+
                                                      | JS-A (1 blk)  |  journal superblock (copy A)
                                                      | ring blocks  |
                                                      | JS-B (1 blk)  |  journal superblock (copy B)
                                                      +--------------+
```

- `journal_start` (block), `journal_blocks` (count), stored in the ext2 superblock; `journal_blocks == 0` means "no journal" (mount as plain ext2).
- Journal region is excluded from block allocation and from fsck free-space accounting.
- Default size: 128–256 blocks (512 KB–1 MB at 4 KB blocks), sized to hold at least a few worst-case transactions plus checkpoint headroom. The minimum is `1 + 2 + max_txn_images` blocks (header + superblock copies + worst-case payload).
- Ring = `journal_blocks - 2` interior blocks; positions `[0, ring_blocks)` are the writable ring.

### 3.2 Journal superblock (duplicated)

One block each at the start and end of the journal region (copy A / copy B), identical fields:

```c
struct journal_superblock {              /* one block */
    u32  magic;        /* 'JSB2' = 0x4A534232 */
    u32  version;      /* layout version, start at 1 */
    u32  block_size;   /* must match the FS block size */
    u32  ring_blocks;  /* number of ring blocks */
    u64  state;        /* JS_CLEAN | JS_ACTIVE */
    u64  applied_seq;  /* highest seq fully retired (home blocks written+flushed) */
    u64  commit_seq;   /* highest seq committed (count of records ever seen — diagnostic) */
    u64  ring_head;    /* next free ring position (hint only — see §6) */
    u32  crc;          /* crc32c over all bytes before crc */
    u8   pad[...];
};
```

- Each copy is individually checksummed; recovery picks the valid copy with the larger `applied_seq` (tie-break: `state == JS_ACTIVE` wins — safer).
- Copies are written **after** `applied_seq` is guaranteed durable (see §5, R5/R6). A torn write to one copy is caught by the other copy + checksum.
- The superblock is a **hint, not a gatekeeper**: correctness never depends on it (see §6 — recovery always scans the ring). It is used for diagnostics, fast-path mount, and the "stale record" filter.

### 3.3 Journal records

Records live in the ring, one transaction per record, unpadded (data packed into FS blocks, one image per journal block):

```
[ header block ][ image 1 ][ image 2 ] ... [ image N ]

struct jrec_header {                       /* 1 block */
    u32 magic;        /* 'JRKH' = 0x4A524B48 */
    u32 version;      /* 1 */
    u64 seq;          /* monotonically increasing transaction id */
    u32 image_count;  /* N */
    u32 flags;        /* bit0 = COMMITTED */
    u32 header_crc;   /* crc32c of preceding bytes */
    u8  pad[...];
};

struct jimg (payload, 1 journal block) {
    u64 home_block;   /* ext2 block number to restore to */
    u32 data_len;     /* bytes that follow; <= block_size, must be > 0 */
    u32 data_crc;     /* crc32c of (home_block || data_len || data) */
    u8  data[data_len];
};
```

- Replay images are **absolute images** (full block contents), never deltas. Overwriting with an image is idempotent and order-safe.
- Every metadata image is the full FS block (block size), e.g., an inode block == inode image, a directory block == directory block, the superblock == the superblock. This keeps replay trivially atomic at block granularity (a block write is the atomic unit; a torn block → CRC fails → record rejected).
- `seq` is a plain monotonic counter, no durable storage required — it is re-derived at boot from the ring contents and the journal superblock hint (see §6).

### 3.4 ext2 superblock extension

The existing ext2 superblock gains (or uses reserved fields for):

```c
u64 journal_start_block;   /* first block of the journal region */
u32 journal_blocks;        /* total journal region size; 0 = unjournaled FS */
u32 journal_version;       /* on-disk layout version of the journal */
```

plus a feature flag `HAS_JOURNAL` (in the compat feature set) so plain-ext2 mount paths refuse to mount a journaled FS silently and the kernel can distinguish modes. Backup superblocks (ext2-style, one per group) carry the same fields so the journal region location survives a single superblock corruption.

**Honest limitation (stated, not hidden):** if both superblock copies and all backup superblocks are corrupt/unreadable, the journal's location is unknowable. The recovery path then *refuses to mount rw* and defers to `fsck`. This is the same posture ext2 already takes when the superblock is unrecoverable.

### 3.5 Metadata blocks that must be journaled

| Operation | Blocks journaled (as absolute images) |
|---|---|
| mkdir | parent directory block, child dir inode, data bitmap, group descriptors, superblock counters, inode bitmap |
| rmdir | parent directory block, child dir inode, groups/bitmaps/superblock |
| unlink | parent directory block, deleted inode, groups/bitmaps/superblock (nlink), child data blocks are *left as orphans* (reclaimed by fsck) |
| link/symlink | new dir block(s), new inode, groups/bitmaps/superblock |
| rename | 1–2 directory blocks, inodes/link counts of both dirs, groups/bitmaps/superblock |
| truncate/write growth | inode (size/mtime), data bitmap, group descriptors, superblock |
| fsync / commit | inode (size/mtime), any pending metadata txns |

Data blocks are **never** journaled. Journal region blocks are never journaled. Unreferenced blocks appearing in a record image as `home_block` are invalid (home_block must be `>= FIRST_DATA_BLOCK` and not inside the journal region).

---

## 4. Transaction lifecycle

Single-writer, serialized, one transaction in flight at a time (the natural fit for a hobby kernel). A transaction is a sequence of absolute-image metadata blocks:

```
                +----------------+
                |     BEGIN      |  seq = last_applied+1 (derived, §6)
                +-------+--------+
                        | journal_add_image(block_nr, img)  * N
                        v
                +----------------+        (add fails)
                |    ACCUMULATE  |  ----------------------------> ABORT
                +-------+--------+     (discard in-memory buffer)
                        | journal_commit()  — the durable commit point
                        v
            +- write payload blocks  to ring
            +- flush()                     [R2]
            +- write header block          (magic + seq + N + crc)
            +- flush()                     <-- COMMIT POINT
            +- write journal superblock (state=ACTIVE, commit_seq=seq,
              applied_seq unchanged, ring_head=...)
            +- flush()                     [R3]
                        v
                +----------------+
                |     APPLY      |   write each image to its home block
                +-------+--------+
                        | flush() [R4b]
                        v
                +----------------+
                |     RETIRE     |   write journal superblock
                +-------+--------+       (applied_seq=seq); flush() [R5]
                        v
                  done — ring space reusable
```

**Key rule R4:** home-block writes happen **only after** the commit header is durable. This is what makes metadata atomic and non-reorderable.

Pseudo-code:

```
txn_begin():
    seq = last_seen_seq + 1
    images = []

journal_add_image(home_block, image):
    assert home_block in [FIRST_DATA_BLOCK, JOURNAL_START)   # metadata only
    images.append({home_block, image})

journal_commit():
    position = ring_head
    write_payload_blocks(images, position + 1)   # in-memory packed images
    flush_range(ring + position + 1, ring + position + 1 + N)

    write_header_block(position, seq, N, flags=COMMITTED, crc=...)
    flush_range(ring + position, 1)              # <-- COMMIT POINT

    write_journal_superblock(state=ACTIVE, commit_seq=seq,
                             applied_seq=applied_seq, ring_head=position+1+N)
    flush()

journal_apply():                                  # home writes
    for img in images: write(img.home_block, img.data)
    flush()

journal_retire():
    write_journal_superblock(applied_seq=seq, state=ACTIVE, ...)
    flush()
    ring_head = position + 1 + N
```

**Example walkthrough** (`write()` on a file, ordered mode):

1. Allocate data blocks (buffered, not flushed yet).
2. Write data blocks (buffered).
3. `flush_range()` over the file's data blocks.  *(data now durable, R1)*
4. `txn_begin()` → seq=42.
5. `journal_add_images(inode 7)`, `(parent dir block)`, `(bitmap block)`, `(group descriptor)`, `(superblock)`.
6. `journal_commit()` → data blocks written to ring → flush → header → **flush** → superblock ACTIVE → flush.
7. `journal_apply()` → home blocks written, flushed.
8. `journal_retire()` → superblock `applied_seq=42`, flush.

Crash points and outcomes:

| Crashed at | On-disk state | Recovery behavior |
|---|---|---|
| Before step 3's flush | data lost or partially written; ext2 metadata untouched | mount → no live records (uncommitted) → clean replay of nothing |
| After step 3, before commit point | data durable; metadata untouched | mount → scan ring, no valid COMMITTED record (header not flushed) → no replay. Data blocks orphaned (benign) |
| After commit point, before superblock ACTIVE flush | data durable; metadata untouched; journal record 42 valid | mount → scan finds record 42 (seq ≥ applied_seq) → replay → home blocks rewritten → flush → superblock CLEAN/applied=42 |
| After superblock ACTIVE, before APPLY | same as above | same — replay |
| Mid-APPLY (some home blocks written) | partial home metadata + valid journal | replay re-writes same images over partial writes → idempotent |
| Mid-APPLY recovery replay | partial home metadata + valid journal | same — replay again |
| After RETIRE flush | everything durable | scan finds record 42 with seq ≤ applied_seq → filtered out (stale); no replay; done |

---

## 5. Write ordering rules (the heart of the design)

Every ordering guarantee below is a **flush barrier** — writes may be reordered freely between barriers, never across them. All flushes target the device doing the metadata writes.

| # | Rule | Guarantee / rationale |
|---|------|----------------------|
| R1 | File data blocks are flushed to storage **before** the metadata transaction for that file is committed | Ordered mode: a directory entry visible after crash ⟹ file's data blocks durable |
| R2 | Journal payload blocks are flushed **before** the header (commit) record is written | The commit record must be written after its content; a header without payload is invalid |
| R3 | The journal superblock write is separated from the commit flush by a barrier | Failure to write the superblock is harmless (§6); but the barrier keeps recovery logic simple |
| R4 | **No home metadata block is written before the commit header is durable** (APPLY happens strictly after the commit flush) | Metadata becomes durable only through the journal; in-place metadata writes can never race the journal |
| R4b | Home metadata blocks are flushed **before** the superblock's `applied_seq` is advanced | Retirement must never free ring space that recovery would need |
| R5 | `applied_seq` is advanced in the superblock only after home blocks of the transaction are flushed | Never reuse ring space for a transaction whose recovery image may still be needed |
| R6 | Journal superblock state transitions `CLEAN→ACTIVE→CLEAN` only at mount/unmount, each step flushed | Clean unmount = journal fully retired — next boot's fast path |
| R7 | The journal ring never overwrites a block belonging to an unretired record | Force-checkpoint (retire all outstanding + flush + `head=0`) before any wrap |
| R8 | No metadata-block write is ever issued to the journal region | Journal region is reserved |

The kernel implementation requirement: the fs write path must be structured so that step ordering R1–R4 is structural, not just a comment — e.g., `ordered_file_commit()` performs the data-flush → `txn_begin/commit/apply/retire` sequence, and the home-block writes are issued only inside `journal_apply`.

**What is deliberately NOT ordered:** data blocks of *different* files, mmap writes not followed by fsync, lazy metadata writes deferred past retirement. Those are exactly the ext2-baseline semantics (no guarantee), documented as such.

---

## 6. Recovery

Mount sequence:

1. Read both journal superblock copies. For each valid copy (magic, version, block_size match, CRC valid), keep the one with the largest `applied_seq` (tie-break: ACTIVE over CLEAN).
2. Treat the superblock as a **hint**. Do not skip the ring scan based on it.
3. Derive `max_seq_seen = 0` and `applied_seq = superblock ? superblock.applied_seq : 0`.
4. **Scan the ring**, position by position:
   - Read header block; require valid magic, version, `COMMITTED` flag, header CRC, `image_count <= ring_blocks`, `seq > 0`.
   - Parse the images at `position+1 .. position+N`, bounds-checked. For each image: `home_block` must be in `[FIRST_DATA_BLOCK, JOURNAL_START)`, `data_len <= block_size`, length/CRC must match. If any image fails, the whole record is rejected (skip).
   - Collect `(record, images)`. Record `max_seq_seen = max(max_seq_seen, seq)`.
5. **Replay** all records with `seq > applied_seq` (i.e., not yet retired), in ascending `seq` order:
   - For each image: `write(home_block, data)` — overwriting whatever is there.
   - `flush_range(home blocks)`.
6. If any replay could not be verified or written (I/O error), **do not continue**: mount read-only, report "journal replay failed", require fsck. Never silently treat the on-disk state as good.
7. Write the journal superblock: `state=CLEAN`, `applied_seq=max(applied_seq, max_seq_seen)`, `ring_head=0`. Flush.
8. Validate ext2 superblock/groups; if the ext2 superblock itself failed magic/checksum, mount read-only, defer to fsck.
9. Full scan cost is `O(ring_blocks)`; with a ≤256-block ring this is a few milliseconds — cheap and simple, and the reason the superblock never has to be trusted.

**Detail: why full scan, ever?** Because the superblock can be stale, torn, or lost (copy A/B each individually unverifiable, ext2 superblock lost, etc.), and the ring is self-describing (valid CRCs on every image). Full scan costs little at mount and removes an entire class of "trust the hint" bugs. Stale records (seq ≤ applied_seq) are skipped by the filter; there is no need to keep an in-memory map — the seq ordering is what guarantees the final state is monotonic (later transactions win), which is exactly the ext2 semantics of a later dirty write over an earlier one.

**Detail: crash *during* recovery.** Steps 4–7 are idempotent by construction (replay writes absolute images; retirement just moves `applied_seq`). A crash at any point leaves: superblock unchanged (still ACTIVE with the old `applied_seq`, or CLEAN-with-old-seq if recovery replayed everything but crashed before step 7), records all still in the ring → next boot replays again → identical final state.

**Detail: superblock lost entirely.** If both copies are unreadable: skip the `applied_seq` filter (use `applied_seq = 0`), replay every valid record ascending, then write a fresh CLEAN superblock with `applied_seq = max_seq_seen`. Correctness holds. Honest worst case: the journal region is also lost → no records parseable → mount read-only + fsck required.

**Detail: journal region corruption.** If the journal region contains garbage (both superblock copies invalid, zero valid records), do NOT invent a replay. The filesystem may still be consistent (it might have been cleanly unmounted) — mount rw if the ext2 superblock is valid and the fs is untouched; otherwise mount read-only + fsck. The ext2 mount-time checks are the gate.

---

## 7. Crash-consistency invariants & proof sketch

Invariants:

- **I1** No home metadata block is written before the transaction's header is flushed. *(R4; structural: `journal_apply` is called only after `journal_commit` returns.)*
- **I2** The commit record is flushed before the journal superblock's `commit_seq` is advanced. *(R3.)*
- **I3** File data blocks are flushed before the transaction's commit. *(R1; structural: the data flush is a step in `ordered_file_commit`, before `journal_commit`.)*
- **I4** Journal space is never reused before the transaction's home blocks are flushed. *(R5; single-writer + in-order retirement make `applied_seq` monotonic.)*
- **I5** The ring never overwrites an unretired record. *(R7; force-checkpoint before wrap.)*
- **I6** Replay is total: every committed transaction with `seq > applied_seq` is replayed in ascending `seq` order. *(§6; recovery always scans.)*
- **I7** Replayed images are absolute and the ext2 metadata they restore is monotonic in `seq`. *(§6, §3.3.)*
- **I8** `applied_seq` only advances after home blocks are flushed and the superblock is flushed. *(R4b/R5.)*

**Safety argument.** Metadata consistency after a crash follows from I1 + I6: committed transactions are either in the ring (replay them, ascending) or retired (home blocks already durable). Home blocks of committed-but-not-yet-replayed transactions are never written early (I1), so whatever is on disk when the crash hits is either (a) pre-commit state (ext2 consistent, since ext2 never wrote metadata in the first place), or (b) post-commit state (ext2 metadata matches a subset of replayable history). Either way, the recovered state is a subset of committed transactions in order — C1. Data-block visibility follows from I3 + the header-flush ordering — C2. C3/I7 by construction.

**Liveness.** A committing transaction is durable as soon as its header flush returns (before any apply work). A crash at that boundary loses nothing. fsync semantics are then "the txn is durable", which is exactly the contract the hobby kernel already exposes.

---

## 8. Verification plan

### 8.1 Model checking (fast, pre-code)
Write a TLA+/PlusCal (or small Python state-machine) model of the lifecycle: one writer, N transactions, a bounded ring, and a "crash" action that drops all unflushed writes in one step. Invariants: I1–I8; plus liveness properties (a committed transaction is eventually retired). This is cheap and catches race conditions in the design before any kernel code exists.

### 8.2 Crash-injection harness (the main tool, runs in userspace)
Build a **simulator of the ext2-like FS over a byte array** with a *power-loss shim* between the kernel and storage:

- Every `write()` and `flush()` goes through the shim.
- The shim records the write order and exposes `crash()`.
- The fuzzer runs a random op sequence (mkfs → create → write → mkdir → rename → unlink → fsync), and at random points calls `crash()`.
- `crash()` drops all writes not yet flushed, restores the on-disk image, and reboots "mount".
- After every simulated crash: mount → recovery → **fsck** (bitmaps, counters, directory entries, inode references — the hobby kernel already needs fsck) → assert invariants I1–I8 and C1–C3.
- Assert C2 explicitly: every directory entry visible after recovery references inodes whose data blocks are all readable and have the right size.
- Deterministic scheduling: single-threaded writer, so crashes can be injected deterministically at every flush barrier and mid-write — this hits every interleaving the design actually permits.

### 8.3 Targeted tests
- **Idempotence:** replay twice; `fsck` and byte-compare the journal + ext2 superblock after both passes → identical (or identical modulo irrelevant timing fields).
- **Replay order:** two transactions modify the same home block; crash after the second commit → recovered state is the second's image.
- **Ring wrap / force-checkpoint:** force transactions until the ring is full → force-checkpoint → assert no unretired record is ever overwritten (catch this by tracking every block written to the ring and checking the record it belonged to is retired).
- **Crash during recovery:** kill at every step of recovery (replay, superblock rewrite) → reboot → fsck must pass.
- **Torn writes:** randomly corrupt one block (truncate, zero, or flip bytes) at every point in the ring and in home metadata → recovery with a valid header must reject the record; no partial metadata must be applied.
- **Superblock loss:** corrupt both journal superblock copies; recovery must still work (full scan). Corrupt home superblock → policy: read-only mount + fsck.
- **fsync=durable test:** commit → crash with no further work → mount → entry visible AND data readable (C2).

### 8.4 Integration test in the real kernel
Loopback image + a `power_loss()` debug ioctl that drains the pending-write set and "crashes" the machine in the test harness (QEMU-with-host-power-loss is impractical; the explicit ioctl + a fresh mount is the practical equivalent). The same scenario suite as 8.2, run against the real storage path, is the final gate.

### 8.5 Performance gates
Record: mount time (scan cost), fsync latency (3 additional barriers per transaction — header flush, superblock flush, apply flush), fsync-commit throughput. A few extra flushes per transaction is the accepted cost of this design; if that is unacceptable, the first optimization is **commit batching** (one commit for K metadata transactions, then a group retire).

---

## 9. Rollout plan

1. **Milestone 1 — journal scaffolding.** mkfs reserves the journal region; ext2 superblock gains journal fields + `HAS_JOURNAL` flag; journal superblock writer (both copies) + record encoder/decoder; unit tests.
2. **Milestone 2 — transaction path.** `txn_begin/add/commit/apply/retire` in the kernel, routed through the modified `write()` and metapath ops; force-checkpoint logic.
3. **Milestone 3 — recovery.** Mount-time scan + replay + superblock rewrite; `journal=none` mount option to revert to plain ext2; clean-shutdown fast path.
4. **Milestone 4 — verification.** 8.1–8.3 green, then 8.4.
5. **Milestone 5 — migration.** An offline conversion tool: mount the ext2-like FS, run fsck to fix any damage, initialize the journal region (fresh CLEAN superblock, `applied_seq=0`), write journal-aware superblock. Never convert a live FS.

Kernel-side changes: new `fs/journal/` (write path + recovery), ext2 superblock fields, mount-time journal scan before fsck decisions, routing of every metadata-mutating syscall through the journal lifecycle, and the storage shim's flush primitives (which may need to land in the *block device* layer — the hobby kernel must guarantee that a barrier after a journaled write waits for durability).

---

## 10. Risks and mitigations

| Risk | Mitigation |
|---|---|
| Ring full / force-checkpoint stalls under bursty writes | Sized default; checkpoint is cheap (no replay needed); batch commits in a later milestone |
| fsync latency grows | Batched commits; report the cost explicitly; accept it as a bounded overhead (a hobby kernel) |
| Torn journal writes | CRCs on every record + journal superblock copies; a torn header = no commit = clean replay of nothing |
| ext2 superblock corrupt | Already ext2's hazard; backup superblocks retain journal fields; refuse mount rw if both are bad |
| Storage layer ignores flush barriers | The harness asserts C2/C1 after a real (or simulated) flush; the hobby kernel must not issue home writes before a barrier — verified in tests |
| Multiple serialized transactions on a slow device | Accept as hobby cost; measure; do not pre-optimize |
| Journaling a block twice (two transactions touching the same home block) | Allowed — images are absolute; the later transaction's record wins in ascending seq order during replay |

---

## Summary of the design's load-bearing decisions

1. **Absolute-image redo journal, one metadata image per journal block, full-scan recovery** — no in-memory transaction table, no trusted superblock, no delta replay; recovery is idempotent and order-safe.
2. **Single writer, serialized, in-order retire** — `applied_seq` is monotonic and simple; multi-writer group commit is explicitly out of scope for v1.
3. **Commit point = header flush; retirement = home flush + superblock flush** — two states (commit, retire), one barrier each, no ordering subtleties in the common path.
4. **Home writes strictly after the commit barrier (I1)** — the one invariant that makes the recovery proof short and the in-place metadata writes hard to get wrong.
5. **Recovery trusts only checksummed records, never superblock bytes** — full scan, superblock as a fast-path hint, torn/unlocatable superblocks degrade to "mount rw + fsck", never to silent inconsistency.

If this lands, the hobby kernel gains metadata atomicity (C1) and data visibility ordering (C2) with ~3 additional flushes per transaction and a small mount-time scan — a bounded, measurable cost for a filesystem whose metadata today silently corrupts on power loss.

### Answer C

I've been reading irrelevant docs. The workspace is empty, so this is purely a design/planning task — the deliverable is the plan itself. Let me write it now.

### Answer D

To address the metadata corruption issue in your ext2-like filesystem, I propose implementing **Ordered-Mode Metadata Journaling**. In this mode, while only metadata is written to the journal, we strictly enforce that all associated data blocks are written to their fixed locations on disk *before* the metadata transaction is committed. This prevents the "stale data" problem where an inode might point to uninitialized or old data blocks after a crash.

### 1. On-Disk Journal Layout
The journal should be treated as a circular buffer of fixed-size blocks.

*   **Journal Superblock:**
    *   `magic`: Identifier for the journal.
    *   `block_size`: The filesystem block size.
    *   `head`: Pointer to the first active transaction block.
    *   `tail`: Pointer to the last committed transaction block.
    *   `sequence`: A monotonically increasing 64-bit integer to uniquely identify transactions.
*   **Descriptor Block:**
    *   `sequence`: Matches the transaction's unique ID.
    *   `block_count`: Number of metadata blocks following this descriptor.
    *   `block_map[]`: An array of destination physical block numbers for each metadata block in this transaction.
*   **Metadata Blocks:**
    *   Actual copies of the modified metadata (inodes, bitmaps, etc.) being written to the journal.
*   **Commit Block:**
    *   `sequence`: Matches the transaction's unique ID.
    *   `checksum`: A CRC32 checksum calculated over the Descriptor Block and all Metadata Blocks in the transaction to ensure atomicity and integrity.

---

### 2. Transaction Lifecycle

A transaction groups multiple filesystem updates into a single atomic operation.

1.  **Start Transaction:**
    *   Increment the global `sequence_number`.
    *   Allocate a new transaction buffer in memory.
    *   "Pin" all modified metadata blocks in the buffer to prevent them from being written to their primary locations on disk until the transaction is committed.
2.  **Perform Operations:**
    *   Modify metadata in memory (e.g., updating an inode's size or a block bitmap).
    *   Add the modified blocks to the transaction buffer.
3.  **Commit Transaction (The "Ordered" Protocol):**
    *   **Step A (Data Write):** Write all new **data blocks** (the actual file content) to their final locations on the disk.
    *   **Step B (Barrier):** Issue a disk flush/barrier command to ensure Step A is physically on the platter/NAND.
    *   **Step C (Journal Metadata):** Write the **Descriptor Block** and all **Metadata Blocks** to the journal.
    *   **Step D (Barrier):** Issue another disk barrier.
    *   **Step E (Commit Block):** Write the **Commit Block** containing the checksum.
    *   **Step F (Barrier):** Final barrier to guarantee the transaction is complete.
4.  **Checkpoint (Background):**
    *   Periodically write the journaled metadata blocks to their actual locations on the filesystem.
    *   Update the journal `tail` to reclaim space.

---

### 3. Write Ordering Rules (Ordered Mode)

The core requirement for "Ordered Mode" is the strict sequence:
**Data Blocks $\rightarrow$ [Barrier] $\rightarrow$ Journal Metadata $\rightarrow$ [Barrier] $\rightarrow$ Commit Block.**

*   **If a crash occurs before the Commit Block is written:** The transaction is considered invalid. The metadata on the main filesystem remains in its old (consistent) state. Even if data blocks were partially written, they are not yet linked to any inode.
*   **If a crash occurs after the Commit Block is written:** The recovery process will find a valid transaction and replay it. Because data was written *before* the metadata was committed, the replayed metadata will point to valid, fully-written data.

---

### 4. Recovery Process

Upon mounting the filesystem after an unclean shutdown:

1.  **Scan Journal:** Read from the current `head` to the `tail`.
2.  **Validate Transactions:**
    *   For every transaction, locate its Descriptor Block and its Commit Block.
    *   Verify that the `sequence` numbers match.
    *   Calculate the CRC32 of the Descriptor and Metadata blocks and compare it against the `checksum` in the Commit Block.
3.  **Replay:**
    *   For every transaction that passes the checksum/sequence check, read the metadata blocks from the journal and write them to their target physical locations on the filesystem.
4.  **Cleanup:**
    *   Update the journal `head` and `tail` to effectively clear the journal.
    *   Mark the filesystem as "clean."

---

### 5. Verification of Crash Consistency

To ensure the implementation is robust:

*   **Fault Injection (Software):**
    *   Create a "Mock Disk" driver that allows you to simulate power loss by randomly failing writes or stopping execution at specific points in the commit lifecycle (e.g., after Step A but before Step C).
*   **Stress Testing:**
    *   Run a high-concurrency workload (create, write, rename, delete files).
    *   Trigger a kernel `panic()` or hard reset at random intervals.
*   **Consistency Check (fsck):**
    *   After every crash-reboot cycle, run an offline `fsck` tool. The filesystem must always be structurally sound (no orphan inodes, no double-allocated blocks, no invalid directory structures).
*   **Checksum Verification:**
    *   Specifically test for "torn writes" by simulating a crash during the writing of a metadata block and ensuring the recovery process ignores that transaction due to a checksum mismatch.

### Answer E

To implement ordered-mode metadata journaling in an ext2-like filesystem, we must ensure that metadata changes are atomic and that data blocks are committed to disk before the metadata that references them. This prevents "stale data" issues (where metadata points to uninitialized or old data after a crash).

### 1. On-Disk Journal Layout

The journal will be a dedicated contiguous region of blocks (or a separate partition) treated as a circular buffer.

#### **A. Journal Superblock**
Located at the start of the journal area, it tracks the journal's state:
*   **Magic Number:** To identify the journal.
*   **Block Size:** Size of blocks in the filesystem.
*   **Journal Size:** Total number of blocks in the journal.
*   **Head Pointer:** The first block of the current valid transaction.
*   **Tail Pointer:** The next available block to write.
*   **Sequence Number:** An incrementing integer used to identify the latest transaction.

#### **B. Journal Block Types**
1.  **Descriptor Block:** Marks the start of a transaction. It contains a list of target filesystem block numbers that follow in the journal.
2.  **Metadata Blocks:** The actual content of the modified metadata blocks (e.g., inode tables, bitmaps) being recorded.
3.  **Commit Block:** Marks the successful end of a transaction. It must contain a **checksum** (e.g., CRC32) of the entire transaction (Descriptor + Metadata blocks) to ensure integrity.

---

### 2. Transaction Lifecycle

Transactions group multiple metadata updates to improve performance and ensure atomicity.

1.  **Transaction Start:** The filesystem driver initiates a new transaction in memory (the "running" transaction).
2.  **Metadata Buffering:** All changes to metadata (inodes, bitmaps, etc.) are applied to blocks in the kernel's buffer cache and marked as "dirty" and "journaled."
3.  **Commit Sequence (The "Ordered" Flow):**
    *   **Step 1 (Data Write):** All data blocks associated with the current transaction are written to their fixed locations on the disk.
    *   **Step 2 (Wait):** The kernel waits for the disk controller to confirm all data writes are complete.
    *   **Step 3 (Journal Write):** The Descriptor block and the metadata blocks are written to the journal.
    *   **Step 4 (Commit):** The Commit block is written to the journal.
4.  **Checkpointing:** Periodically, the kernel writes the journaled metadata blocks from the journal to their actual locations on the disk. Once completed, the `Head` pointer in the Journal Superblock is advanced.

---

### 3. Write Ordering Rules (Ordered Mode)

The critical requirement for "Ordered Mode" is the strict ordering of writes to prevent metadata from pointing to garbage data.

**The Strict Ordering Sequence:**
1.  **Write Data Blocks** $\rightarrow$ *Wait for I/O Completion*
2.  **Write Journal Descriptor + Metadata Blocks** $\rightarrow$ *Wait for I/O Completion*
3.  **Write Journal Commit Block**

**Why this works:** 
If the system crashes between Step 1 and Step 2, the metadata on disk still points to the *old* data. If it crashes between Step 2 and Step 3, the journal contains a transaction without a commit block, so it is ignored during recovery. Only after Step 3 is the metadata update considered "real."

---

### 4. Recovery Process

Upon mounting a filesystem after an unclean shutdown:

1.  **Scan Journal:** The kernel reads the Journal Superblock to find the `Head` and `Tail`.
2.  **Validate Transactions:**
    *   Iterate through the journal from `Head` to `Tail`.
    *   For each transaction, locate the **Descriptor Block** and the corresponding **Commit Block**.
    *   **Verify Checksum:** Calculate the checksum of the transaction and compare it to the value in the Commit Block.
3.  **Replay:** 
    *   If the transaction is **valid** (has a commit block and correct checksum), "replay" it by copying the metadata blocks from the journal to their final locations on the disk.
    *   If the transaction is **invalid** (missing commit block or checksum mismatch), **discard it**. This transaction is treated as if it never happened.
4.  **Cleanup:** Once all valid transactions are replayed, update the Journal Superblock to mark the journal as empty/clean.

---

### 5. Verification of Crash Consistency

To ensure the implementation is robust, the following testing strategies should be used:

*   **Fault Injection (Mock Disk Driver):**
    *   Create a specialized disk driver that can simulate power loss at specific points (e.g., after writing data but before writing the commit block).
    *   Verify that the filesystem remains consistent and that incomplete transactions are correctly ignored.
*   **Checksum Stress Testing:**
    *   Deliberately corrupt bits in the journaled metadata and ensure the recovery process detects the checksum mismatch and rejects the transaction.
*   **Automated Crash-Recovery Loop:**
    *   Run a script that performs heavy filesystem operations (massive file creation/deletion/renaming) in a virtual machine.
    *   Randomly trigger a "hard reset" of the VM.
    *   After reboot, run `fsck` (filesystem check) to ensure no structural inconsistencies (e.g., double-allocated blocks or orphan inodes) were introduced.
*   **Formal Modeling (Optional):**
    *   Model the state machine of the transaction lifecycle in a tool like TLA+ to prove that no sequence of crashes can lead to an inconsistent state.

### Answer F

I've confirmed the workspace contains only Pi agent configuration files (no kernel source), and my available tools are read-only (read/grep/find/ls) — so I can't create files. I'll deliver the full plan here.

---

# Plan: Ordered-Mode Metadata Journaling for an ext2-like FS

## 0. Assumptions (stated explicitly since no source tree was found)

- ext2-like layout: superblock @ 1024 B, block groups with block/inode bitmaps, inode table, data blocks, direct/single/double/triple indirect blocks.
- Fixed block size, e.g. 4 KiB; **journal record size = FS block size** (if they differ, note the conversion).
- Single device, **internal journal** (no external journal device in scope).
- Single journal instance per FS (no multi-journal striping).
- The kernel has a block layer with **flush/FUA or barrier support** (even if only `REQ_PREFLUSH`/`FLUSH` is available).
- `fsck` may already exist or be a follow-on item; recovery is designed to be safe regardless.

Journaling mode chosen: **ordered mode** (ext3's default) — metadata is logged; data blocks are written to their final location *before* the metadata that references them is committed. Data block contents are *not* protected against torn writes (documented limitation).

---

## 1. On-Disk Journal Layout

### 1.1 Placement
Two options; pick one and record it in the FS superblock:

| Option | Pros | Cons |
|---|---|---|
| **A: Dedicated journal inode** (ext3-style, e.g. inode 8) | No superblock format change; region can be large/contiguous; standard tooling recognizes it | Indirection through inode; must mark inode reserved |
| **B: Superblock fields** (`journal_start`, `journal_len`) | Simplest lookup, no inode machinery | Superblock format change |

**Recommendation: Option A** (journal inode), because it avoids touching the fixed ext2 superblock and keeps the journal region resizable via inode size. If the FS format is already custom, Option B is fine.

Default size: **32 MiB** (8192 blocks @ 4 KiB), tunable. Enforce a minimum (e.g. 512 blocks) and reject larger than the device.

### 1.2 Journal Superblock (JSB) — journal block 0
```c
struct journal_superblock {   // all fields little-endian, fixed size, one block
    uint32_t magic;           // e.g. 0xC03B3998 (custom, distinct from FS superblock magic)
    uint32_t version;         // 1
    uint32_t blocksize;       // journal record size == FS block size
    uint64_t journal_len;     // total blocks in circular log (incl. JSB)
    uint64_t start;           // logical block number of first log block (FS-relative)
    uint64_t checkpoint;      // logical block of first block still needing replay (tail)
    uint32_t head_seq;        // last committed transaction sequence number
    uint32_t tail_seq;        // oldest un-checkpointed sequence number
    uint32_t flags;           // JFS_CLEAN | JFS_REQUIRES_FSCK
    uint32_t crc;             // CRC32C over JSB (covers torn-write detection)
    uint8_t  fs_uuid[16];     // guard against journal/device mismatch
    uint8_t  pad[...];
};
```
- **`checkpoint` is the single source of truth for "what must be replayed."** Everything before it is already in its home location.
- `flags`: `CLEAN` set on clean unmount; cleared at first journal write after mount. `REQUIRES_FSCK` set if recovery found corruption it couldn't fix.

### 1.3 Log structure — circular buffer of fixed-size records
The log is a circular sequence of blocks indexed by logical block number `L`, physical position `L mod (journal_len - 1)` (block 0 is the JSB). Each transaction occupies a contiguous run of records:

1. **Descriptor block** — declares the transaction:
```c
struct journal_block_desc {          // first record of a transaction
    uint32_t magic;                  // JBD_DESCRIPTOR_MAGIC
    uint32_t blocktype;              // = DESCRIPTOR
    uint32_t sequence;               // monotonically increasing transaction seq
    uint32_t num_blocks;             // total records in this transaction incl. desc+commit
    uint32_t crc;                    // CRC32C over descriptor block
    uint64_t blocknr[num_blocks];    // logical FS block numbers being journaled
};
```
2. **Metadata blocks** — one record per journaled metadata block, each a **full copy** of the block image with a header:
```c
struct journal_block_header {        // prepended to each logged metadata block
    uint32_t magic;                  // JBD_METADATA_MAGIC
    uint32_t blocktype;              // = METADATA
    uint64_t blocknr;                // home FS block number this record belongs to
    uint32_t sequence;               // owning transaction seq
    uint32_t crc;                    // CRC32C over header + block image
};
```
   *Full-block logging* (not partial updates) — simpler and makes replay idempotent.
3. **Commit block** — the atomicity marker:
```c
struct journal_block_commit {
    uint32_t magic;                  // JBD_COMMIT_MAGIC
    uint32_t blocktype;              // = COMMIT
    uint32_t sequence;               // transaction seq
    uint32_t crc;                    // CRC32C
};
```
   **The transaction is committed iff a valid commit block with matching sequence exists.** Its presence is the linearization point.

### 1.4 Sequencing & wraparound
- `sequence` is a monotonically increasing 32-bit counter. Compare with **wrap-aware arithmetic**: `seq_before(a,b)` ⇔ `((int32_t)(a - b)) < 0`. Never use plain `<`.
- Space is reclaimable only after checkpoint. `free_space = journal_len - 1 - (head - tail)` using wrap-safe distance.
- A transaction must fit in the journal; if `num_blocks` would exceed available space, force a checkpoint first (or reject with `ENOSPC` and let the caller retry).

### 1.5 Torn writes
Every record carries a CRC32C. A record whose CRC fails is treated as the **end of the log** (nothing after it is trusted). This converts any partial write / stale block into a clean "log ends here" condition.

---

## 2. Transaction Lifecycle

States: `RUNNING → COMMITTED → CHECKPOINTING → CHECKPOINTED` (space freed).

### 2.1 In-memory structures
```c
struct journal_transaction {
    struct list_head   t_list;       // on journal->t_commit_list when committed
    uint32_t           t_seq;
    uint32_t           t_state;      // RUNNING/COMMITTED/CHECKPOINTING/CHECKPOINTED
    uint32_t           t_jstart;     // first record index in log
    uint32_t           t_jlen;       // records consumed
    uint32_t           t_want;       // journal records still needed (space accounting)
    uint32_t           t_blocks_journaled;
    struct buffer_head **t_buffers;  // blocks held for this txn (copy-on-write)
};
```

### 2.2 API & sequence

**`journal_begin(handle)`**
- If the current transaction is full, force a checkpoint and start a new one.
- Allocate/attach a `journal_transaction` to the caller (handle). Reserve `t_want` records at `head`.

**`journal_write(handle, blocknr, buf)`** — copy-on-write:
- If `blocknr` is not yet in this transaction's buffer list:
  - Copy the block's **current on-disk (or cached) content** into the next journal record (this is the "before" image). Mark it journaled.
- Subsequent writes to the same block within the transaction modify the cached buffer in place; no extra journal record.
- Never writes to the main FS location yet.

**`journal_commit(handle)`** — the critical path:
1. Assign `t_seq = ++head_seq`.
2. Write the **descriptor** record (with blocknr list).
3. Write each journaled **metadata** record (full block image + header).
4. **Ordered-mode data ordering:** flush all *data* blocks referenced by this transaction's metadata to their final location, and issue a **flush barrier** (`blkdev_issue_flush`) so they are durable. *(Rule R3 below.)*
5. **Flush** the journal records just written (descriptor + metadata) — `blkdev_issue_flush`.
6. Write the **commit** record.
7. **Flush** again so the commit is durable.
8. Move txn to the committed list, wake checkpoint thread.

**Checkpoint thread** (background):
- For each committed txn in order: copy each journaled block image to its **home location** in the main FS; flush; advance `tail`/`tail_seq`; update JSB `checkpoint`.
- Free the transaction's records (journal space becomes reusable).

**Mount / unmount:**
- Mount: read JSB; if `!CLEAN` or CRC bad → run recovery (§4) before allowing RW.
- Unmount: drain all transactions, force full checkpoint, set JSB `CLEAN`, flush.

### 2.3 Space accounting
- `head` advances at `journal_begin`; reclaimed at checkpoint. If `journal_begin` finds insufficient free space, it must **force a synchronous checkpoint** of the oldest committed transaction(s) before proceeding. This bounds journal usage and prevents deadlock.

---

## 3. Write Ordering Rules (the correctness contract)

| # | Rule | Purpose |
|---|------|---------|
| **R1** | A metadata block may be modified in the main FS **only after** its old copy is stored in the journal. | Journal-before-modify; guarantees recovery has the pre-image. |
| **R2** | The commit block is written **only after** descriptor + all metadata records are durable (flushed). | Commit is the linearization point; a commit implies all its metadata is on the log. |
| **R3** | **(ordered-mode definition)** Data blocks referenced by a transaction's metadata must be written to their final location and flushed **before** that transaction's commit block. | Metadata never points to stale/garbage data after crash. |
| **R4** | Journal records are overwritten only after checkpoint; `tail` never overtakes un-checkpointed `head`. | Never lose an un-checkpointed transaction. |
| **R5** | Recovery replays **only** transactions with a valid commit block, in sequence order; replay is idempotent (full-block logging). | Deterministic, safe re-application. |

**What ordered mode does *not* guarantee:** data-block *contents* can be torn/stale if a crash hits a data write (the metadata will point to a block whose content may be partial). This is the documented tradeoff vs. `writeback` (faster, no data guarantee) and `data journaling` (both logged, slower). State this explicitly in the FS docs.

**Flush/barrier implementation:** use `blkdev_issue_flush()` (or the FS's equivalent) at steps 4, 5, 7 of `journal_commit`. If the device has no flush support, document that crash consistency is best-effort and disable the journal or fall back to fsck-only mode.

---

## 4. Recovery

### 4.1 Trigger
At mount, if JSB `flags & CLEAN` is clear, or JSB CRC invalid, or `fs_uuid` mismatch → **recovery required**. If JSB is unreadable/corrupt beyond recognition → refuse RW mount, require `fsck`.

### 4.2 Algorithm
```
1. Read & validate JSB (magic, version, crc, uuid). If unrecoverable → abort to fsck.
2. If journal is empty (checkpoint == start, head == tail) → mark CLEAN, done.
3. pos = checkpoint block.
4. while pos is within log range:
     read record at pos; verify magic + CRC.
     if record is a DESCRIPTOR:
         parse sequence + blocknr list; record it.
     if record is a COMMIT with matching sequence:
         transaction is committed → replay: for each blocknr, copy its
         metadata image from the log to its home location (in seq order).
         advance tail past this transaction.
     else:
         // torn / incomplete / CRC-failed record: log ends here.
         stop; discard everything after pos.
5. After loop: advance checkpoint to head, set JSB CLEAN, flush JSB.
6. If any committed transaction had an internally corrupt record that could not be
   replayed → set JFS_REQUIRES_FSCK and abort RW mount.
```

### 4.3 Edge cases (handle explicitly)
- **Empty transaction** (descriptor + commit, no metadata): commit advances tail; nothing to replay.
- **Crash mid-checkpoint**: replay is idempotent — re-applying an already-checkpointed block is harmless. Advance tail only after the home write is flushed.
- **Torn descriptor** (CRC fail): treat as end of log; stop.
- **CRC fail inside an otherwise-committed transaction**: stop and set `REQUIRES_FSCK` (don't silently truncate a committed txn).
- **Journal full at crash**: nothing special — recovery just replays what's there; the live FS already has space.
- **Wraparound**: use wrap-safe sequence comparisons throughout; never assume linear `pos` ordering across a wrap.

### 4.4 Relationship to fsck
Recovery restores **metadata structural consistency** (bitmaps vs. inode table, no dangling pointers). It does not reconstruct user data. `fsck` remains the last line of defense for semantic errors; recovery should hand off cleanly to it when `REQUIRES_FSCK` is set.

---

## 5. Crash-Consistency Verification

### 5.1 Failure injection
- **Kernel debug knob:** `journal_crash_at=<step>` — a boot/module param that panics or drops writes at a named point (before descriptor, before each metadata block, before/after flush, before/after commit, during checkpoint, during replay).
- **Deterministic write-drop simulator:** a test hook that drops the Nth journal/FS write per a schedule, so every step is crash-injectable deterministically (not just racy `kill -9`).
- **QEMU kill loop:** `kill -9` the QEMU process at random times under load (crashmonkey-style) for soak testing.

### 5.2 Crash-point test matrix
Inject a crash at **each** of:
1. Before descriptor write
2. Between descriptor and each metadata block
3. Before the pre-commit flush
4. After pre-commit flush, before commit block
5. After commit block write, before post-commit flush
6. During checkpoint (partial home write)
7. During recovery replay
8. During journal wraparound
9. With journal full / at capacity boundary

For each point, run the workload, crash, remount, and assert invariants.

### 5.3 Post-crash invariants to assert
- **Allocation consistency:** block/inode bitmaps match the inode table; no block doubly allocated; no allocated block with no owner.
- **No dangling references:** every `i_block[]` / indirect block pointer resolves to a block whose back-reference (if any) agrees.
- **Directory/file structural validity:** `.`/`..` correct, entry lengths sane, no loops.
- **Replay idempotence:** running recovery twice yields identical on-disk state.
- **Commit-block purity:** a transaction is replayed iff its commit block is present and valid.

### 5.4 Differential / equivalence testing
- **Authoritative snapshot compare:** run a deterministic workload (adapted `fsx`/`fsstress`) against a snapshot; after crash+recovery, compare the recovered FS against a "golden" reference built by replaying the committed transaction list. Account for documented lost-write semantics (data content may differ; *structure* must not).
- **Journal-parser fuzzing:** feed malformed journal images (bad CRCs, truncated descriptors, overlapping blocknr lists, out-of-range block numbers, wraparound stress) to the recovery path; it must terminate safely and never write outside the FS.

### 5.5 Unit tests
- Wrap-safe sequence arithmetic (`seq_before`, distance, free-space).
- JSB CRC / torn-block detection.
- Copy-on-write journaling (first-write captures pre-image; later writes don't add records).
- Space accounting + forced checkpoint on full journal.

### 5.6 Soak / regression
- Long-running `fsstress` + random crash loop in CI; any invariant violation is a release blocker.
- Performance guard: measure metadata write amplification (expected ~2× for metadata) and commit latency; alert on regressions.

---

## 6. Implementation Milestones

1. **M1 — Layout & JSB:** journal inode/region, JSB on-disk format, mount/unmount CLEAN marking, `mkfs` support.
2. **M2 — Transaction engine:** `journal_begin/write/commit`, copy-on-write, space accounting, checkpoint thread.
3. **M3 — Ordered-mode data ordering:** hook data writeback ahead of commit (R3), flush/barrier plumbing.
4. **M4 — Recovery + fsck handoff:** replay algorithm, edge cases, `REQUIRES_FSCK`, fsck integration.
5. **M5 — Verification harness:** crash-injection knobs, test matrix, differential testing, soak in CI.

---

## 7. Risks & Open Questions
- **Device flush support:** if absent, ordered-mode guarantees degrade; decide policy (disable journal vs. best-effort + fsck).
- **Journal size tuning:** too small → frequent forced checkpoints; too large → long recovery. Default 32 MiB, make tunable.
- **Block-size mismatch:** if journal record size ≠ FS block size, add explicit conversion and test it.
- **Transactions larger than journal:** must force checkpoint or reject; define behavior.
- **Performance:** metadata double-write (~2×) is inherent to ordered mode; measure and document.
- **Concurrency:** multiple writers joining one transaction; lock ordering between journal, buffer cache, and block layer.

---

**Note:** The workspace (`/work`) contains only Pi agent configuration files — there is no kernel source tree to modify, and my available tools here are read-only. So this plan is delivered as a standalone design document rather than as edits to existing code. If you point me at the actual kernel tree (or grant write access), I can turn any milestone (e.g. M1's JSB format or M2's transaction engine) into concrete code.

### Answer G

I don't have a file-writing tool in this session, so I'll deliver the plan directly. Here is the full design.

---

# Ordered-Mode Metadata Journaling for an ext2-like Filesystem

**Goal:** Stop the hobby kernel's ext2-like FS from corrupting metadata after a power loss. Add a **metadata-only journal in *ordered* mode** (the jbd2 "ordered" semantics: data blocks are written directly to their final on-disk location, but the filesystem guarantees those data blocks are durable *before* any metadata that refers to them is committed). This gives full metadata consistency at low overhead — no full copy-on-write, no data path through the journal.

Scope: kernel-space, synchronous block I/O, no mmap of the journal (hobby kernels usually lack it).

---

## 1. Why "ordered" and not "writeback"

| Mode | Data blocks | Metadata blocks | Crash behavior |
|------|-------------|-----------------|----------------|
| writeback | via journal, no ordering | via journal | A replayed inode/xattr can point at a block whose **data never hit disk** → silent corruption. |
| **ordered** (this plan) | **written directly, flushed before commit** | via journal | On recovery, any metadata we replay already has its data on disk. **Chosen.** |
| barrier | ordered + flush | via journal | Ordered + device flush for full durability against device write reordering. |

Metadata-only journaling is the right fit for ext2-like structures (inode tables, block/group descriptors, bitmaps, the superblock). We never journal the *contents* of regular files' data blocks — we only guarantee their *timing*.

---

## 2. On-disk journal layout

The journal is a reserved region (default ~16–32 MB, configurable in the superblock as `s_journal_blocks`). It is a **ring buffer** of fixed-size blocks (`JOURNAL_BLOCK_SIZE`, = `s_block_size`). A small **journal superblock** (one block) at offset 0 describes the whole journal.

### 2.1 Journal superblock (`struct journal_superblock_s`)

```
u32  s_magic;              // 0xC0FFEE00 (little/big endian checked)
u32  s_version;            // 1
u32  s_block_size;         // must equal s_block_size of fs
u32  s_length;             // total blocks in journal
u32  s_head;               // next free block (wraps)
u32  s_tail;               // first block to replay
u32  s_first;              // first block used by current transaction (== head at start)
u32  s_sequence;           // first committed (already checkpointed) seq number
u32  s_completed_commit;   // seq of last fully committed tx (checkpoint watermark)
u16  s_flags;              // bit0 = ordered mode
u32  s_nr_users;           // open fs count
u32  s_nr_transactions;    // debug/telemetry
u32  s_free;               // debug
u32  s_checksum;            // crc32 of the rest
```

`s_completed_commit` (a.k.a. checkpoint) is the key consistency watermark: anything with `seq < s_completed_commit` is already applied to the real fs and no longer needs replay.

### 2.2 Descriptor block (`struct journal_descriptor_s`)

Starts every transaction. It lists, in order, the metadata blocks to be written into the journal and their **old checksums** (so we can undo if needed) plus **new checksums** (so we can verify on replay).

```
struct journal_descriptor_header {
    u32  d_magic;    // 0xFF0086DD
    u32  d_version;
    u32  d_sequence; // txn sequence number
    u32  d_num_blocks;
    u32  d_time_ms;  // optional
    u32  d_checksum; // crc32 of the block-desc array below
};
struct journal_block_descriptor {   // one per block in this txn
    u32  block;        // target fs block number this journal block restores
    u32  new_checksum; // crc32 of the *new* block contents (post-modification)
    u32  old_checksum; // crc32 of the *old* block contents (for undo)
    // for ordered metadata mode old_checksum is informational; new_checksum is verified.
};
// padded to block size
```

The descriptor is written **first**, then the data blocks, then the commit block — this is the physical layout that makes recovery safe.

### 2.3 Data block(s)

The metadata pages being changed (inode, bitmap, gdesc, etc.), one physical block per `journal_block_descriptor`. Their identity is by `(block, new_checksum)`, **not** by journal position — so they can live anywhere in the ring.

### 2.4 Commit block (`struct journal_commit_s`)

```
struct journal_commit_header {
    u32  c_magic;    // 0xFF0086CE
    u32  c_version;
    u32  c_sequence; // must match the descriptor's d_sequence
    u32  c_checksum;
};
```

The commit block is the **atomicity boundary**. A transaction is only "committed" once its commit block is durably on disk. Recovery stops at the first commit block it finds.

### 2.5 Ring-buffer geometry

- Writes append to `s_head`; when it wraps past 0 it wraps to `s_length`.
- A transaction is aborted with `-ENOSPC` when advancing `head` would collide with `tail` (in-use blocks). The caller retries after checkpointing.
- On startup, the journal is "cleared" by setting `head=tail=0` **only after** recovery has completed and no in-flight transaction references the old area.

---

## 3. Transaction lifecycle

Lifecycle in 5 phases, all under a per-filesystem journal lock (`j_state_lock`):

```
start_transaction(fs, size)
        │  1. Allocate txn, pick seq = ++j_seq
        │  2. Reserve space (head advances by ceil(size/JOURNAL_BLOCK_SIZE))
        ▼
jbd_get_descriptor(buf)        // "journaling buffer"
        │  For each metadata buffer to be modified:
        │    - compute old checksum, store in descriptor
        │    - mark buf "JOURNAL_IN_PROGRESS" (in journal)
        │    - copy new contents into an as-yet-unassigned journal block
        ▼
modify buffer in memory
        │  (metadata now reflects intended state in the buffer cache)
        ▼
commit_transaction(fs, txn)    // 4 phases:
        │  a. ORDERED step (see §4): flush referenced data blocks durably
        │  b. Write descriptor blocks to journal, write metadata data blocks
        │  c. fsync/bARRIER journal blocks to backing device  ← durability point
        │  d. Write commit block (seq). Clear JOURNAL_IN_PROGRESS.
        ▼
tally / unlock buffers
        │  mark buffers "clean", release references
        ▼
release_transaction(fs, txn)
        │  when refcount==0:
        │   - if seq < j_head: free journal blocks (advance head),
        │   - if seq <= j_tail: advance j_tail (can be replayed),
        │   - update journal superblock head/tail/checkpoint
        ▼
checkpointed  (seq now below s_completed_commit) → space reusable
```

Per-transaction structures to maintain:
- `journal_transaction`: seq, list of journaling buffers, list of target fs blocks, refcount, state (IN_PROGRESS → COMMITTING → DONE → RELEASED).
- `j_seq`: monotonically increasing sequence counter.
- `j_head` / `j_tail`: ring pointers stored in the journal superblock.

**Crash during each phase** (the guarantees that must hold):
- *during `get_descriptor`*: no writes hit disk → fs untouched, trivially safe.
- *during data/metadata writes*: no commit block yet → recovery ignores the partial transaction.
- *after commit block*: transaction is fully committed and will be replayed atomically.

---

## 4. Write-ordering rules (the "ordered" guarantee)

This is the heart of the mode. The ordering rules, in commit order:

1. **Data-first (ordered):** For every metadata block `m` in the transaction that references a regular-file data block `d`, **`d` must be durably written to its final fs location and its write acknowledged by the backing device before** the descriptor/commit for `m` is written.
   - Implementation: in `commit_transaction` phase (a), iterate the transaction's data blocks and issue their direct writes, then wait for completion (`bio_sync` / `blk_execute_rq`).
   - We do **not** journal `d`. We only journal `m`. The guarantee is purely about *ordering*.

2. **Descriptor before data before commit:** Physically, within the journal, write the descriptor block(s), then the metadata data blocks, then the commit block. (Also true of jbd2; it reduces the recovery window.)

3. **Commit = atomicity:** The commit block is the last write and is the only thing that makes a transaction visible to recovery. It is written with the same durable write as the descriptor/data.

4. **Barrier / flush (recommended upgrade from bare ordered):** Power-loss leaves the host cache possibly reordering writes. After the descriptor+data+commit land in the host cache, a stale *old* metadata could theoretically be served after the *new* one unless the cache is flushed. So after phase (c), issue a **cache flush** (`blk_issue_flush` / `FLUSH` ATA) so the backing device order matches host-cache order. Without a flush you only survive *crashes of the CPU*, not power loss — and the whole premise of this task is surviving power loss. So: **ordered + flush**.
   - If the device reports `QUEUE_ORDERED_NONE` and no flush is possible, the driver must fall back to writing data blocks *through the journal* (i.e., effectively writeback for that txn) and document the reduced guarantee.

5. **Ordering domains:** All journaling-buffer writes and their referenced data writes must be ordered within the journal's flush domain. If the fs spans multiple devices, treat each device's flush domain separately.

**In short:** `write data → sync data → write descriptor → write metadata → write commit → flush cache`.

---

## 5. Recovery (mount-time replay)

Run on mount, before any fs structure is used. All I/O is synchronous and checksum-checked.

```
recover(journal):
    read journal superblock; if s_magic invalid or s_sequence == 0 → journal empty/never used → OK, return.
    if s_completed_commit is stale (0 on fresh journal), treat as "nothing checkpointed yet".

    seq = j_completed_commit + 1           // first txn we still owe
    pos = j_tail                            // first block to read

    loop:
        read block at pos
        if block is a valid DESCRIPTOR with d_sequence == seq:
            verify d_checksum
            for each of d_num_blocks:
                read the metadata block
                verify new_checksum against the descriptor entry
                if checksum fails → STOP (corrupt txn): this and later txns ignored
                apply block into the in-memory fs copy (jbd_submit_recorded)
            // Ordered-mode invariant: the data these metadata refer to is already on disk,
            // because ordered commit flushed it before this descriptor was written.
            write the COMMIT block for seq (durably)   // officially commit this txn
            pos = position after the last block of this txn
            seq++
        else:
            break   // non-descriptor block, or seq mismatch → end of valid chain

    // Chain fully replayed. Validate & finalize:
    journal superblock: s_tail = pos, s_completed_commit = seq-1, s_head = pos (clear journal)
    set j_head = j_tail = pos; j_seq stays (monotonic).
```

Key correctness points:
- **Atomicity via commit block:** a transaction whose commit block is missing is simply not replayed; its descriptor is ignored. Since descriptor was written *before* data/commit, a torn transaction leaves either "descriptor present, commit missing" → ignored, which is safe.
- **Idempotency:** replaying writes metadata that already reflects the crash-consistent state; replaying is a pure memory+disk write of already-committed content.
- **Old vs. new fs copy:** the journal stores *whole old blocks*, so replay overwrites the current in-memory metadata with the committed new value. We never need to "undo" for ordered metadata mode because we only commit transactions that reached their commit block.
- **Empty/cleared journal:** after a successful clean shutdown, `head == tail`; recovery loop reads a non-descriptor (or zero) block immediately and does nothing.
- **Journal clearing:** only clear/zero the ring *after* `s_completed_commit` is persisted and no transaction holds references (tally reached 0).

---

## 6. Verifying crash consistency

Two audiences: (A) self-checks at runtime, (B) external verification for the project.

### 6.1 In-journal integrity (detects every bad write)
- Every descriptor block has `s_checksum` + per-entry checksums; every commit block has `c_checksum`. **Any single-bit flip in a journal block is detected.** This is the primary mechanism: recovery validates `s_magic`, `d_magic`, `c_magic`, and all checksums; a mismatch aborts replay at that point.
- Sequence-number bookkeeping (`s_sequence`, per-transaction `d_sequence`/`c_sequence`) catches a torn or mis-ordered descriptor: a descriptor whose `seq` isn't `expected+1` ends replay.

### 6.2 Structurally (the real fs)
- After recovery, run the ext2 superblock consistency check (`ext2_check_sb`) and, if available, a bitmap/inode-consistency walk. The journal must leave the fs in a state where these pass.
- The **ordered guarantee itself is verifiable**: the invariant "every metadata block we replay references data that was flushed before its descriptor was written" is enforced by the commit ordering (§4.1). There is no code path where a replayed inode can point at not-yet-durable data.

### 6.3 External / test harness (recommended for this project)
1. **Checksum round-trip:** fuzz by corrupting individual journal bytes and asserting recovery stops cleanly at the corruption (transaction ignored) and the rest of the fs is intact.
2. **Crash injection:** a test that, at known points (mid-commit, before commit, after commit), resets state (simulating power loss) and then runs recovery, asserting:
   - no transaction past its commit block is applied,
   - the fs passes `ext2_check_sb` after recovery,
   - data blocks referenced by committed metadata are the ones written earlier (compare against a golden image).
3. **Determinism of the atomicity boundary:** assert that recovery only applies transactions whose commit block is present.
4. **Ordering assertion in the driver:** in debug builds, assert `j_flush()` for data blocks returned success before the descriptor is written.

### 6.4 A note on "verifying" power-loss durability
No in-memory check can *prove* a flush happened — it's a write-ordering property. Prove it by:
- code review that the ordered path calls a synchronous flush before the commit write, and
- the crash-injection test above, which makes the *consequence* of a missing flush observable (a data/metadata mismatch the test would catch).

---

## 7. Superblock changes & on-disk footprint

- New fields in the fs superblock: `s_journal_blocks` (journal size in blocks), and a `s_journal_sb_block` (location of the journal superblock). Add a `JOURNAL` flag in `sb_flags` / feature flags so old tools that don't understand the journal ignore it.
- Reserve the journal blocks from the block bitmap so they are never allocated to files.
- Journal size default: 1–2 % of fs or a fixed ~24 MB; must be large enough for the worst-case single transaction (many inodes + bitmaps).

## 8. Kernel-specific concerns (hobby kernel)
- **Locking:** a single `j_state_lock` serializes commit/checkpoint; per-buffer journal flags guarded by the buffer lock. Keep critical sections short.
- **No fsync syscall** in-kernel: use the block layer's flush (`blk_issue_flush`) for the cache-flush step and synchronous `bio` completion for data flush.
- **No page cache/mmap for the journal:** copy each metadata block into a scratch buffer, write via the block device. Journal blocks are *not* backed by fs pages.
- **Allocation:** journal blocks are managed internally by the ring allocator, independent of the fs block allocator.

## 9. Phased implementation checklist
1. Journal superblock + ring allocator (allocate/free journal blocks, wrap-around, ENOSPC detection).
2. Checksum helpers (crc32) for descriptor/data/commit blocks.
3. `start_transaction` / `jbd_get_descriptor` / `commit_transaction` skeleton (writeback first, no ordering).
4. Ordered-mode data-flush step + cache-flush (barrier).
5. Recovery engine (§5) with checksum + sequence validation.
6. Superblock integration: reserve journal, feature flag, mount-time clear if empty.
7. Test harness: crash injection, checksum-fuzzing, fs-consistency check after recovery.
8. Debug asserts for write ordering; document the reduced-guarantee fallback if the device lacks a flush.

---

### One-line summary of the consistency model
> *Data blocks are written directly and flushed (with a cache barrier) **before** their metadata descriptor and commit block enter the journal; recovery replays only transactions that reached a valid commit block, and every journal block is checksum-verified — so a torn or partial transaction is ignored and the fs is left exactly as it was at the last fully-committed transaction.*

Want me to turn any section (e.g., the block-format tables or the recovery loop) into concrete C structs and code next?

### Answer H

No file-write tool is available to me, so I'll deliver the plan directly below.

---

# Ordered-Mode Metadata Journaling for an ext2-like Filesystem

## 1. Problem statement & scope

Power loss leaves a write-back cache and OS buffers unsynced, so a concurrent write to, e.g., the inode table or block bitmap can half-commit while journal metadata points at already-changed data → torn superblock / bitmap / inode. **Ordered-mode metadata journaling** solves the metadata-corruption class by *always* writing metadata blocks to the journal **before** they are committed to their final location on the main volume, and only releasing the journal blocks after the main-volume write has completed and been flushed. We do **not** journal data blocks (that's `data=ordered`/`journal` distinction — here it's purely *metadata* journaling, the `data=ordered` mode).

Deliverables in this plan:
1. On-disk journal format + superblock fields
2. Transaction lifecycle (open → write → commit → cleanup → commit-record)
3. Write-ordering rules (the heart of "ordered" mode)
4. Recovery (crash → mount)
5. Crash-consistency verification (self-test, not just recovery)

Assumptions: the hobby kernel has a block-driver `blk_write()` / `blk_read()` with a flush/trim API available, a simple buddy/slab allocator for in-memory buffers, and the main volume already exists and is mountable today. Block size = 4 KiB throughout.

---

## 2. On-disk journal layout

### 2.1 Where the journal lives
Two options — pick one up front because it changes the format:

- **(A) Journal as a separate partition/device** (recommended, simplest, matches ext4/jbd2): a raw region the filesystem driver knows by `journal_dev` + start block + block count. No main-volume space is reserved; no confusion with FS metadata.
- **(B) Journal reserved inside the main volume** as a private area the FS controls (like `mke2fs -J`). Requires the main FS to skip this region in its own bitmap/allocators.

This plan uses **(A)** but notes the (B) deltas in §2.5.

### 2.2 Log structure (circular buffer of "logs")
The journal is a **log** — a ring of `log_desc` descriptors followed by data blocks, repeating. This is the proven ext4/jbd2 layout and is dramatically simpler to recover than a raw block ring because each block carries a descriptor that names its destination.

```
┌─ superblock (once, at offset 0) ────────────────────────────┐
│                                                              │
│  [log_desc_t]   block  block  block  [log_desc_t] block ...  │
│   (header)      data   data   data    (header)   data ...     │
│        ▲                                                            │
│        └── wraparound when we hit end of log
└──────────────────────────────────────────────────────────────┘
```

### 2.3 Structures (little-endian, fixed)

**Superblock extension** (reuse ext2-style SB, add these fields):

| field | type | notes |
|---|---|---|
| `s_journal_dev` | u32 | device id of journal (0 = none) |
| `s_journal_first_block` | u32 | first block of journal log |
| `s_journal_blocks` | u32 | total journal blocks |
| `s_magic` | u16 | add a dedicated FS magic (e.g. `0x6578`) so mount can reject an unformatted journal cleanly |
| `s_journal_flag` | u32 | bit0 = journal present/clean, etc. |

**Log descriptor** (`log_desc_t`), written at the head of every block group in the log:

| offset | field | type | size |
|---|---|---|---|
| 0 | `magic` | u32 = `0x91234567` | 4 |
| 4 | `sequence` | u64 | 8 |
| 12 | `n_blocks` | u16 | 2 |
| 14 | `flags` | u16 | 2 (bit0 = end-of-batch) |
| 16 | `target[15]` | char | 15 | *(path/name of destination block group / inode, human-readable for debug)* |
| 31 | `target_blk` | u32 | 4 | *(absolute block# on main volume where this batch lands)* |
| 35 | `crc32` | u32 | 4 | *(crc of descriptor + copied data for torn-write detection)* |

Data blocks that follow a descriptor (up to `n_blocks`) are byte-for-byte copies of the main-volume block being journaled. The **last** data block in a batch has the `flags.end` bit set. `sequence` monotonically increases per committed batch; recovery uses it to find the last valid batch and skip garbage/wrapped regions.

**Commit block** (`commit_block_t`), one per transaction, written last:

| field | type |
|---|---|
| `magic` u32 |
| `sequence` u64 |
| `crc32` u32 |

The commit block's `sequence` equals the sequence of the last descriptor in that transaction. Recovery: replay everything whose sequence is `<` the last known-good commit sequence.

### 2.4 Checksums
- CRC-32 (IEEE) of the descriptor header **and** of the data it covers. Cheap, CPU-only, and lets recovery treat a zeroed/corrupt block as "not part of log" rather than guessing. This is the single most important tool for torn-write safety under power loss.

### 2.5 Reserved / boot blocks
- Block 0 of the journal is a **boot block** (`s_first_log_block` skips it) — a copy of ext4's `BLOCK_INIT` magic that lets the driver tell "empty journal" from "corrupt journal."
- Leave one spare descriptor block worth of slack at the wraparound point so a batch that would straddle the physical end is split (write trailing blocks of batch A, then leading blocks of batch B from the next cycle).

**Delta if (B) journal-in-volume:** add `s_journal_*` fields to the main SB, reserve the region in the superblock, and make the allocator's block-free check skip the journal range. Everything else is identical.

---

## 3. Transaction lifecycle

A *transaction* = one crash-atomic unit: a set of metadata blocks that must land together. Typical callers: `allocate_block` (bitmap + group desc), `allocate_inode` (inode + bitmap), rename (dir inode + dirent), unlink, mkdir, resize.

### 3.1 In-memory transaction object (`tx_t`)
```c
typedef struct {
    uint64_t          next_seq;   // sequence to stamp on this tx's descriptors
    blk_list_t        pending;    // main-vol block#s awaiting journaling
    blk_list_t        committed;  // block#s already written to journal, waiting to flush to main
    bool              done;       // commit record written; safe to drop
    uint32_t          crc;        // running crc of the batch
} tx_t;
```

### 3.2 State machine
```
  OPEN  ──journal_write──▶  WRITTEN  ──commit_record──▶  DONE ──▶  free
   │                            │
   │ any journal error          │ power loss / crash
   ▼                            ▼
 ERRBACK                       REPLAY-on-mount (see §5)
```

**Step 0 — OPEN.** `jbd_tx_begin()` allocates a `tx_t`, assigns `next_seq = ++journal.last_seq`. Caller does **no** main-volume writes yet.

**Step 1 — journal_write (stage).** For each main-volume block `b` the caller wants to change:
1. `blk_read(b, tmp)` from the **main volume** (we journal the *new* contents, but must copy the block so we don't lose current data if we crash mid-write — ext2 semantics: the block on disk is the authority until journaled).
2. Apply the caller's modifications to `tmp`.
3. Add `b` to `tx.pending`.

**Step 2 — commit (release).** `jbd_tx_commit(tx)`:
1. Group `tx.pending` into batch(es) of ≤ `max_batch_blocks` (fits journal).
2. `blk_write()` each data block to the journal (ordered — see §4).
3. `blk_write()` the descriptor(s) that describe the batch(es).
4. `blk_write()` the **commit block** with `tx.next_seq`.
5. `journal_flush()` — issue flush/fence so all above are physically on the platter/NAND (critical under real power-loss threat models; a cache that discards on power loss will otherwise lose the commit record).
6. Mark `tx.done`. **Only now** may the caller write the batches to the main volume.

The **commit record (step 4+5) is what makes it atomic**: if the crash happens before the commit record, recovery discards the whole transaction and the old main-volume data stays authoritative; if after, recovery replays it.

### 3.3 Journal space management
- **Free list of log slots.** Track `journal.head_seq`, `journal.head_block` (physical cursor), and a bitmap of free log blocks. On `tx_begin`, reserve space for the worst case; if insufficient, run `jbd_checkpoint()`.
- **Checkpoint.** Mark every `committed` block as clean, write each once to the main volume (its turn has come — see §4), then free its journal slots. Under power loss, un-checkpointed blocks are replayed from the log, so a checkpoint must happen *before* freeing the slot.

### 3.4 Concurrency
- Serialise all journal writers behind a `journal.lock` (hobby kernel, single-CPU is fine; if SMP, lock per-`tx` + a checkpoint lock).
- Keep at most N in-flight transactions (bound `journal.last_seq - head_seq <= journal_blocks`).

---

## 4. Write-ordering rules (why it's "ordered")

Ordered-mode guarantees: **a metadata block is durable on the main volume before its journal reservation is reused.** The concrete ordering per `tx_commit` and per checkpoint:

1. **Journal first.** Data blocks and their descriptor are written to the journal *before* the commit record. (Steps 2→3 in §3.2.)
2. **Commit record after data, before release.** The commit record is the *last* thing in the journal for the transaction.
3. **Flush the journal** (fence) so data+commit are physically durable before anything is released.
4. **Main-volume write last.** The caller writes the batch to its main-volume destination only after the commit record is flushed.
5. **Release slot only after checkpoint.** A journal slot is freed only after its batch has been flushed to the main volume (the checkpoint step). Between commit and checkpoint the block exists in *both* places — that's correct and intentional.

Ordering diagram for one transaction `T` (sequence `k`):

```
journal:  [desc_k data data] [commit_k]  ----flush---->  <slot reserved>
mainvol:                                                          ^
                        (caller writes here only now) <-----------+
```

For **multi-batch** transactions the same rule applies per batch, all sharing one sequence; recovery replays all batches of a sequence together (any missing batch ⇒ whole transaction discarded).

For **dependent** transactions (e.g. alloc then use): commit the allocator's transaction first; the dependent write reuses already-allocated structures and is itself journaled as a fresh transaction. Never hand the caller a main-volume pointer to a block until its committing transaction's commit record is flushed.

---

## 5. Recovery (mount-time replay)

Run at mount when `s_journal_flag` indicates a journal exists and is not known-clean.

1. **Locate head.** Scan from `s_journal_first_block` forward reading `log_desc_t`. Walk until a descriptor fails a check (bad magic, bad crc, zeroed boot block, or `sequence` regression). That's the end of the log.
2. **Identify committed transactions.** A batch is replayable iff its descriptor **and** the matching **commit block** both pass crc and share a `sequence`. Batch-only (no commit) ⇒ torn/unfinished ⇒ **discard**.
3. **Replay in sequence order.** For each valid sequence `s` ascending, copy its data blocks from the journal to the recorded `target_blk` on the main volume. Out-of-order/straddling batches are split at the wraparound and rejoined by `sequence`.
4. **Stop at first gap.** If sequence `k` is present but `k-1` is missing, stop — earlier transactions dominate and later ones are discarded (they couldn't have committed).
5. **Mark clean.** After a successful replay, zero the head descriptor / write a known "clean" marker and set the clean bit. Subsequent mounts skip replay entirely (fast path).

This is conservative and correct: **worst case you lose the last transaction, never a torn one.** ext4's "descriptor checksum + sequence validation" gives the same guarantee with less scanning; add the descriptor checksum (already in §2.3) to make scanning O(1)-per-block instead of a blind walk.

---

## 6. Verifying crash consistency

Recovery is only as trustworthy as the test that proves it works. Three layers:

### 6.1 Bootstrapping / self-check (every mount)
- On mount, read the clean-marker; if absent, run recovery.
- After recovery, verify the journal's own invariants: `sequence` monotonic within replayed set, every replayed batch has a commit record, no two transactions share a slot. Assert and panic if violated.

### 6.2 Fuzzed crash tests (deterministic, no real hardware loss)
- **In-memory full-disk simulator** (`ram_disk`) with byte-granular corruption: after a "crash," randomize each journal block to one of {pristine, all-zero, random-garbage, torn-half-written-bad-crc}, run recovery, and assert the resulting filesystem passes its own `fsck`-style consistency check (no block listed free-and-allocated simultaneously, inode table intact, no double-use).
- **Power-loss simulation via fencing test:** verify that without the `journal_flush()` fence, a simulated write-cache-drop *fails* the consistency check, and *with* the fence it passes — this proves the flush ordering (§4.3/4.4) is actually doing work.
- **Exhaustive wraparound:** force many transactions so the log wraps ≥3× and a batch straddles the physical end; assert correct rejoin by sequence.

### 6.3 Property checks (what "crash consistent" means, asserted)
- **Atomicity:** for any committed transaction, recovery leaves *all or none* of its blocks applied.
- **No stale-after-commit:** any block whose commit record was flushed is present on the main volume after recovery.
- **No garbage replay:** recovery applies only blocks whose descriptor+commit pass crc with a consistent sequence.
- **Slot safety:** no freed slot is reused by a still-recoverable (un-checkpointed) transaction.

### 6.4 Optional real-hardware path
- If the kernel/CI can toggle power (e.g. a controllable PDU or a QEMU `-nodefault` with injected MMIO failure), run the `fsck`-after-crash loop for real. Treat software sim as the primary gate; real power-loss as periodic regression.

---

## 7. Suggested build-out order
1. Journal SB fields + `log_desc_t`/`commit_block_t` + CRC-32.
2. `ram_disk` corruption simulator + `fsck` consistency check (needed for §6).
3. `tx_begin/journal_write/tx_commit` + single-transaction replay.
4. Multi-batch, wraparound, sequence-gap recovery.
5. Checkpoint / slot free-list.
6. Full fuzzed crash suite (§6.2) as the regression gate.
7. Real-power-loss regression (optional).

## 8. Risks / gotchas
- **The flush fence is non-optional.** Without physically durable writes before the commit record, ordered mode provides no guarantee on real hardware.
- **Don't journal data blocks in `data=ordered`** — only metadata; the caller's data blocks are flushed by the normal write-back path and will not be torn *relative to metadata* because metadata writes are ordered after.
- **Superblock magic** prevents mounting a volume whose journal was never formatted.
- **Sequence wraparound** is handled by the monotonic `u64` + "stop at first gap" rule; never rely on a physical cursor alone.

---

Want me to scaffold the actual C (superblock struct, `log_desc_t`, `tx_t`, and the `tx_commit` ordering) against your existing block layer, or expand any one section (e.g. the recovery scan pseudocode or the crash-suite harness)?
