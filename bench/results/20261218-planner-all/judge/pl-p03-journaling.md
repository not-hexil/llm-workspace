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

### Answer B

I have no file-writing tools in this session, so here is the plan itself — structured so you can drop it into your kernel tree as a design doc and track it as work items.

# Metadata Journaling Plan — Ordered Mode for an ext2-like FS

## 0. Scope and assumptions

- ext2-like on-disk format: block-grouped, superblock at byte offset 1024, group descriptors, indirect block mapping, bitmaps + block/inode free lists.
- Only **metadata** is journaled (ordered mode): file *data* writes go straight to their final location; the guarantee is that after crash, either metadata reflects the new state with data present, or old state — never new metadata pointing at garbage data.
- Journal is an internal implementation detail; on-disk format gains a journal superblock and a journal region, but directory/file semantics are unchanged.

---

## 1. On-disk journal layout

### 1.1 Journal location
- Reserve a **fixed journal region** (default: first free space after group 1, size configurable via a new on-disk field, e.g. 32 MiB / 8192 blocks; min 1024 blocks).
- Do **not** use an "invisible journal inode" (ext3 style) initially — a fixed region avoids inode-table interactions and simplifies recovery bootstrapping.
- Store in the filesystem superblock: `journal_start_block`, `journal_len_blocks`, `journal_version`, `journal_state`.
- Add a **journal superblock** (JBD2-style) at the head of the journal: magic, sequence number, blocksize, journal length, first/last commit sequence, checksum, state field (`CLEAN|NEEDS_RECOVERY|RECOVERED|WRAP|ERR`).

### 1.2 Journal record layout (all blocks padded to fs block size)
```
[Journal superblock]
[Tx descriptor block]  -- list of (start_block, len) journal blocks + txn seq + checksum
[... journaled buffer contents, N blocks ...]
[Tx commit block]      -- txn seq, block count, checksum, barrier marker
```
- Each transaction: `descriptor + blocks + commit`, contiguous in the journal, wrapping at the end.
- Checksum every descriptor/commit block (and optionally block contents) so torn writes are detectable at recovery.
- Journal blocks are written by the FS driver as ordinary block writes; the *ordering* is enforced by barriers (§3).

### 1.3 Checkpointing
- No separate "checkpoint region": after a transaction's metadata is safely on disk, mark it checkpointed by advancing the journal superblock's `first_commit_seq` and truncating/overwriting journal space. Checkpointed-but-not-replayed journal content is never read back.

---

## 2. Transaction lifecycle

States per transaction (`tx`): `NEW → RUNNING → JOURNAL_COMMITTED → CHECKPOINTED → FREE`.

1. **Begin**: `journal_begin(handle)` — allocate a handle; reserve journal blocks (descriptor + expected buffers + commit). If the journal is full, force a checkpoint of oldest tx first.
2. **Run**: every metadata mutation goes through a tagged buffer (`journal_tag_buffer`): the buffer's *old* contents are copied into its reserved journal slot, then the dirty buffer is queued for writeback as usual. Block allocations/updates (bitmaps, inode table, group descriptors, indirect blocks, directory blocks) are tagged; file data blocks are **not** tagged.
3. **Commit** (`journal_stop` / `journal_commit`):
   a. Write the commit block to the journal slot.
   b. **Barrier + flush** (see §3).
   c. Mark `JOURNAL_COMMITTED`; update journal superblock sequence.
4. **Checkpoint**: the metadata writeback engine (existing kernel flusher or a journal-specific thread) writes tagged dirty buffers to their real locations; on completion, advance `first_commit_seq`, release journal space. Metadata may lag indefinitely — that's fine, recovery replays it.
5. **End/fsync**: `fsync` = flush data + wait for tx checkpoint (or at minimum journal commit, then fsync data with barriers — ordered mode requires data flushed *before* the commit barrier is issued).

Concurrency rules:
- One global journal lock; per-tx state machine; multiple concurrent writers allowed but each buffer belongs to exactly one tx.
- Journal write path must be deadlock-free against the block device flush path (no lock inversion: journal lock → io lock, never reverse).

---

## 3. Write ordering rules (the core of "ordered")

For each commit, on the block device:

1. **Before** the commit block is issued: all journal blocks of the tx must be written and **flushed/barriered** (`REQ_PREFLUSH` or legacy barrier `BARRIER_PRIO`). This is the "journal first" rule.
2. **After** the commit barrier completes: metadata buffers of the tx may be written to their real locations (writeback is allowed to happen concurrently with later journal writes — ordered mode only orders journal-vs-metadata, not metadata-vs-data).
3. **File data**: in ordered mode, data blocks of a transaction must be flushed **before** the tx's commit barrier. If data can't be flushed in order, the tx's *metadata* must not be committed until data is on disk (i.e., `fsync` semantics: flush data → barrier → commit record).
4. Barrier disabled (`barrier=0`): journaling still runs, but document the torn-write window explicitly; recommend keeping barriers on for crash consistency.
5. Use a single `blkdev_issue_flush()` per commit rather than per-buffer flushes; batch commits where possible (group commit: multiple tx descriptors can share a commit barrier).

Ordering invariant to enforce in code review/tests: **no metadata block reaches its final location before the corresponding commit record is durable.**

---

## 4. Recovery

Runs at mount, before any other FS access:

1. Read journal superblock. If state == `CLEAN`, skip.
2. Scan from `first_commit_seq` to last recorded commit:
   - For each transaction: validate descriptor checksum. **Replay** if a valid commit block exists (torn/absent commit ⇒ discard tx, and everything after it — commit blocks are only valid in sequence order).
   - Replay = write journaled buffer contents to their real block locations (via block cache, no journaling of the replay writes).
3. Replay in **commit order**, oldest first. Wrap-around: handle sequence-number wrap with a 32-bit (or wider) monotonic counter and `WRAP` state handling.
4. Handle journal superblock torn write: two-phase update (write new superblock, barrier, write old-state marker) or store `NEEDS_RECOVERY`→`RECOVERED` transitions with checksums; if ambiguous, treat as `NEEDS_RECOVERY` and scan.
5. Free-block consistency: journaled bitmap/free-list blocks replay with metadata, so freelist and bitmaps stay consistent with inode counts — add a post-replay consistency check (freelist vs bitmap vs `free_count` in superblock) and log/repair policy.
6. On success: reset journal superblock to `CLEAN`, reset sequence, mark journal empty. Mount proceeds.

Edge cases to handle explicitly: empty journal but `NEEDS_RECOVERY` flag; journal region itself overlapping live metadata (assert non-overlap at mkfs); journal length not a multiple of block size; sequence overflow.

---

## 5. Verifying crash consistency

### 5.1 Fault injection harness
- **QEMU-level**: boot the hobby kernel under QEMU with a raw disk image; kill `-process` at randomized points (or use `qemu-io` + explicit snapshots), remount, run `fsck`-equivalent checker.
- **In-kernel fault injection**: a debugfs knob `crash_at_phase` that panics/halts at precise points: during journal block write, after commit-block write but before barrier, after barrier before metadata writeback, mid-checkpoint. This gives deterministic coverage of every window in §3.
- **Torn-write simulation**: inject partial block writes / reordered completion in the block driver test path to exercise checksum detection.

### 5.2 Test matrix (each × {no-barrier, barrier})
| Phase killed | Expected invariant |
|---|---|
| before commit record durable | FS reverts entirely to pre-op state |
| after commit, before metadata writeback | Replay restores new state; `fsck` clean |
| mid-metadata-writeback | Mixed old/new metadata only if each block is individually consistent (dir entries, inode fields) — verify with checker |
| mid-checkpoint | Journal truncation is idempotent; no double-replay corruption |

### 5.3 Workload verification
- `fsstress`-style generator (create/unlink/rename/truncate/chmod storms) + random power cuts; after every reboot run a metadata verifier: directory tree integrity, inode↔bitmap consistency, indirect-block chain validity, no orphaned/leaked blocks.
- Compare against a golden image: run identical deterministic workload, snapshot before/after kill, diff verifier output.
- Fuzz the recovery path: corrupt journal superblock/descriptors/commits in an image, ensure recovery never hangs or writes outside the journal region (add bounds asserts + a debug "recovery sandbox" mode).

### 5.4 Acceptance criteria
- 10k randomized power-cut cycles with zero verifier failures and zero `fsck`-style errors.
- Every §5.1 kill point covered by an automated test in CI.
- Recovery time bounded (journal scan ≤ O(journal blocks)) — measure and log.

---

## 6. Implementation milestones

1. **M1**: Journal superblock + on-disk layout + mkfs support; format checker.
2. **M2**: Transaction/handle API, buffer tagging, commit path with barriers; single-threaded correctness tests (no crash yet).
3. **M3**: Recovery engine + `CLEAN/NEEDS_RECOVERY` state machine; unit tests with hand-built journals.
4. **M4**: Checkpointing + flusher integration; concurrent-writer stress.
5. **M5**: Fault-injection harness + full test matrix; performance pass (group commit, barrier batching).
6. **M6**: `fsync`/`fdatasync` semantics, barrier=0 fallback docs, acceptance run.

Key risks: barrier support in the hobby block driver (validate `REQ_PREFLUSH`/barrier support early — M2 dependency), journal-region sizing vs. workload (too-small journal ⇒ checkpoint storms), and recovery correctness under sequence wrap — test wrap explicitly in M3.

Want me to turn any section into pseudocode (e.g., the recovery scanner or the commit ordering path), or draft the on-disk struct definitions next?

### Answer C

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

### Answer D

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

### Answer E

Since I don't have file-writing tools available in this session, I'll deliver the complete plan directly here. This is a design document for adding **ordered-mode metadata journaling** to your ext2-like hobby kernel.

---

# Ordered-Mode Metadata Journaling — Design Plan

## 0. Goals and scope

- **Goal:** after power loss, the filesystem is either in the state *before* the transaction or the state *after* it — never torn/partial metadata (bitmap says block free while an inode still points at it, directory block half-updated, etc.).
- **Mode:** *ordered* (ext3 `data=ordered` semantics): only **metadata** goes into the journal; **data blocks are always written to their home location before the commit block becomes visible**. This bounds journal size and makes replay cheap, at the cost of needing one ordering rule enforced in the commit path.
- **Not in scope:** data journaling (`data=journal`), checksums of file contents (optional hardening), multi-journal.

---

## 1. On-disk journal layout

### 1.1 Location: reserved journal inode

Reserve a special inode (e.g., inode number `8`, like ext3's `JOURNAL_INO`) whose data blocks form the journal area. Size it at creation (`mkfs`): a power-of-two number of blocks, e.g. **1024 blocks (4 MiB with 4 KiB blocks)**, or ~1/1000 of fs size, whichever is smaller. Store the journal's geometry in an extended superblock field:

```c
struct ext_fs_super {
    ...
    uint32_t s_journal_ino;     // 0 = no journal (fs falls back to unjournaled)
    uint32_t s_journal_blocks;  // size of journal area in fs blocks
};
```

This avoids carving a hidden region and lets fsck/resize tools see it like any extent.

### 1.2 The log: circular block sequence

The journal is a **circular array of fs-block-sized slots** numbered `0 .. J-1`. A transaction occupies a contiguous run of slots (possibly wrapping). The log contains three block kinds, distinguished by an on-disk header:

```c
// Every journal block starts with this (first 12 bytes; block is fs-block sized)
struct journal_header {
    uint32_t magic;        // 0xC0FFEE01
    uint16_t block_type;   // JBD_DESCRIPTOR | JBD_COMMIT | JBD_PAYLOAD
    uint16_t reserved;
    uint32_t sequence;     // transaction id (journal sequence number, see below)
    uint32_t checksum;     // over header + payload (crc32c) — guards torn/garbage blocks
};
```

**Descriptor block** (`JBD_DESCRIPTOR`): one per *contiguous run* of payload blocks (needed because runs wrap):

```c
struct journal_descriptor {
    struct journal_header hdr;      // type = JBD_DESCRIPTOR, sequence = tid
    uint32_t block_count;           // payload blocks in this run
    uint32_t first_block;           // first journal slot index of the run
    uint32_t checksum;
    // followed by block_count entries:
    //   uint32_t home_block;        // the home fs block number this payload belongs to
};
```

**Payload block** (`JBD_PAYLOAD`): a verbatim copy of the metadata block (inode table block, bitmap block, directory block, indirect block). Its first bytes are overwritten by the header, so copy the *rest* of the block at offset `sizeof(journal_header)`.

**Commit block** (`JBD_COMMIT`): a single block, **the atomic point of the transaction**:

```c
struct journal_commit {
    struct journal_header hdr;      // type = JBD_COMMIT, sequence = tid
    uint32_t checksum;
    // padding / future: fs features, errno capture
};
```

### 1.3 In-memory journal state

```c
struct journal {
    uint32_t seq;            // next transaction id (monotonic; wraps at 2^32)
    uint32_t start_slot;     // slot where the current (open) transaction begins
    uint32_t next_slot;      // where the next payload block will be written
    uint32_t nr_blocks;      // payload blocks currently in the open transaction
    uint32_t first_uncommitted; // oldest tid whose metadata may still live at home
    // plus: lock, list of pending buffers, checkpoint thread state
};
```

**Sequence numbers** are the journal's logical clock: recovery finds the highest committed sequence and replays from there. Use `seq` as the ordering token everywhere (descriptor, payload, commit all carry it).

### 1.4 Journal superblock / head pointer

Do **not** keep a "current journal position" pointer on disk — it would need its own atomic update. Instead, recovery *scans* the log. The only persistent facts are the journal geometry (in the fs superblock) and the block contents themselves. This is exactly how JBD2 works and it removes one crash-fragile pointer.

---

## 2. Transaction lifecycle

API surface (mirror ext2's existing transaction hooks; your kernel presumably already has `ext2_begin_transaction`-style entry points — this replaces their bodies):

```c
int  journal_begin(struct transaction *t);          // lazily start
int  journal_get(struct transaction *t, struct buffer_head *bh); // add metadata block
void journal_end(struct transaction *t);           // commit (sync) or async
```

### 2.1 Begin

- `journal_begin()` grabs the journal lock, allocates a `tid = seq++`. If no transaction is open, open one (`start_slot = next_slot`).
- Buffers added with `journal_get()` are: (a) copied into the journal payload slots, (b) marked dirty so the *home* copy gets written later, (c) recorded in the transaction's buffer list.

### 2.2 Add blocks

- `journal_get(t, bh)` copies `bh->b_data` (minus header offset) into journal slot `next_slot`, writes header with `type=JBD_PAYLOAD, sequence=tid`, and issues the **journal write** (see §3 rule 1). `next_slot` advances, wrapping at `J`.
- If the transaction would exceed the journal capacity (leave a safety margin, e.g. stop at `J - 8` slots), **force a commit first**, then start a new one. This is the checkpoint path.

### 2.3 Commit (the critical path)

```
journal_commit(t):
  1. BARRIER/FLUSH device                     # drain prior writes (ordered mode anchor)
  2. Write data blocks of t to HOME locations # ordered mode: data lands first
  3. BARRIER/FLUSH device                     # data now durable
  4. Write descriptor block(s) + payload blocks to journal slots   # metadata copies
  5. BARRIER/FLUSH device                     # journal content durable
  6. Write commit block (tid, checksum) to journal slot after payloads
  7. BARRIER/FLUSH device                     # *** THE atomic point ***
  8. Write metadata blocks to their home locations
  9. Free journal slots (advance head accounting; slots are reusable)
 10. Wake waiters / mark transaction done
```

Key points:

- **Step 6–7 is the linearization point.** A crash before the commit block is durable ⇒ recovery discards the transaction. After it ⇒ replay is guaranteed to find complete payloads.
- Steps 4 and 8 can be issued back-to-back (journal write then home write) — the device may reorder them, but that's *safe*: if the commit block lands first, replay rewrites home metadata anyway; if home metadata lands first and commit is lost, the transaction is discarded but home metadata was already consistent *if* the data (step 2) and prior state were consistent. In ordered mode we make this airtight by putting the barrier at step 7, not by forbidding reordering.
- **Async commit:** allow multiple transactions to coalesce in the journal (a "running transaction" collects handles; a checkpoint thread commits every N ms or on capacity pressure). For a hobby kernel, start with **sync-only commit** (every `journal_end()` commits immediately) — simpler and correct; add coalescing later.
- **Nested transactions:** don't support them initially. One global journal lock + one open transaction is enough.

### 2.4 Interaction with existing ext2 code paths

Every place that mutates metadata must route through the journal:

| Path | Metadata touched |
|---|---|
| `create/unlink/mkdir/rmdir` | inode block, bitmap block(s), directory block, parent dir block |
| `write()` extending file | inode block, (indirect) block, bitmap |
| `truncate` | inode block, bitmap, indirect blocks |
| bitmap alloc/free | bitmap block |
| orphan list / free-count in superblock | superblock block (throttle superblock writes! commit at most once per second, journal the rest) |

Add a helper `ext2_journal_write_metadata(bh)` used by all of these instead of raw `mark_dirty()`.

---

## 3. Write-ordering rules (the ordered-mode contract)

State them explicitly in the code as comments and enforce them with barriers:

1. **Rule D (data-first):** every data block belonging to transaction `T` must be durable *before* `T`'s commit block is durable. ⇒ barrier between data writes (step 2) and commit write (step 7).
2. **Rule J (journal-before-home is unconstrained, home-after-commit is required for visibility):** metadata home writes may be issued before or after the commit; what matters is that **no home metadata write that references not-yet-durable data may be visible without the commit**. In ordered mode this reduces to Rule D plus:
3. **Rule C (commit is atomic):** the commit block must reach the platter in one piece — single-block write + checksum + barrier. Never split a commit block across the barrier boundary.
4. **Rule R (recovery reads journal only):** recovery trusts *only* blocks with valid magic + checksum + sequence ≤ highest committed sequence.

If your storage layer (ATA/NVMe/virtio) supports `REQ_PREFLUSH`/`REQ_FUA` or your emulator exposes a flush primitive, use it instead of full-cache-flush barriers where possible; for a hobby OS, a simple "drain write queue + wait for completions" barrier is fine.

**Why ordered (not writeback) mode:** writeback mode would let metadata be journaled while data isn't, risking "metadata committed, data block stale" — which for an ext2-like fs means corrupted file contents that fsck can't always detect. Ordered mode gives you metadata atomicity (the thing that caused your power-loss corruption) with bounded journal use.

---

## 4. Recovery

Run at mount time, before any writer touches the fs.

### 4.1 Algorithm

```
recover_journal(journal):
  1. Read journal slots 0..J-1 (the whole circular log; J is small).
  2. best_committed = 0
  3. For each slot s with valid magic:
       if header.checksum invalid  -> treat slot as garbage, skip
       if type == JBD_COMMIT and header.sequence > best_committed:
            best_committed = header.sequence
  4. If best_committed == 0:
       -> nothing ever committed; journal is empty; done.
  5. Walk descriptors: for each descriptor block with sequence <= best_committed
     and valid checksum, for each entry (home_block):
       find the payload slot(s) belonging to that run
       (run = contiguous slots starting at descriptor.first_block, wrapping)
       verify payload header: type == JBD_PAYLOAD, sequence == descriptor.sequence,
       checksum valid
       if ok: copy payload into home block home_block  (overwrite)
  6. Mark all journal slots free; reset journal head to slot 0; seq = best_committed + 1.
```

### 4.2 Correctness arguments to encode in comments/tests

- **Wrapped logs:** because slot indices wrap, a transaction's payloads may straddle the end of the log. Descriptors exist precisely to describe runs; recovery reconstructs runs from `first_block + block_count`.
- **Partial commit:** if the commit block itself is torn (bad checksum), the transaction is not committed — even if all its payloads are present. Discard it. This is why the checksum on the commit block matters most.
- **Garbage slots:** slots never written, or written by an older generation with a stale sequence, fail the checksum/sequence checks and are ignored.
- **Idempotence:** replaying a payload over a home block that already has that content is harmless. Replay order within a transaction doesn't matter (all-or-nothing per transaction; across transactions, sequences are ordered and each is individually atomic).
- **Data blocks are never in the journal**, so recovery never needs to restore data — ordered mode's payoff.

### 4.3 Post-recovery

- Run your existing `fsck`-equivalent consistency check (or at least: rebuild free counts, verify bitmap vs. inode references) as a safety net, then clear the journal and start accepting transactions.
- If the journal area itself looks corrupted (journal inode's block map broken), fall back: disable journaling, run full fsck, refuse to mount rw. Log loudly.

---

## 5. Verifying crash consistency

This is the part that actually proves the design. Plan it as a dedicated test harness:

### 5.1 Crash-injection model

Build a **virtual block device wrapper** (in the kernel test harness or a userspace emulator, whichever your hobby kernel uses for disks) that records every write as a log entry `(lba, data, barrier_flag)` and supports:

- **Crash-at-point-N:** discard all writes after entry N (models power loss; the device's volatile cache is lost).
- **Reordering mode:** ignore barrier requests and randomly permute pending writes *except* those separated by a real barrier — this catches missing barriers. (Strictly: barriers must be honored by the *device model* only if the driver issued them; a model that never honors barriers should still leave the fs consistent if the fs is correct, because ordered mode's only hard requirement is data-before-commit.)
- **Torn writes:** optionally corrupt the last few bytes of a write (models partial-sector loss) — this exercises checksums.

### 5.2 Test matrix

For a scripted workload (create dirs, write/extend files, unlink, truncate, rename, sync), for **every injection point** in the write log (or a sampled subset — full enumeration is fine for small workloads):

1. Boot fresh, run workload up to injection point, "pull the plug."
2. Boot again, mount (triggers recovery).
3. Run the consistency checker; compare against an **oracle**.

**Oracle:** before the workload started, snapshot the "expected legal states." After recovery, the fs state must equal *some prefix* of the workload's committed operations. Practical checks:

- `fsck`-style invariants: every allocated block is referenced by exactly one inode/indirect block; every bitmap bit set ⇔ block in use; free count matches bitmap popcount; no directory entry points at a freed inode; inode `i_blocks` matches actual extent chain; superblock counts consistent.
- **Content check:** every file that was `fsync`ed (or whose commit block was durable) has exactly the bytes it was given; every file not committed is either absent or has its pre-transaction content. Track this with a per-operation log in the test.
- **Recovery determinism:** replaying recovery twice yields identical results.

### 5.3 Specific regression tests

| Test | What it proves |
|---|---|
| Crash immediately before commit block write | transaction discarded; fs == pre-tx state |
| Crash immediately after commit block, before home metadata writes | replay restores all metadata; data already home (Rule D) |
| Crash during payload writes (some payloads present, no commit) | discarded; no partial replay |
| Crash mid-wrap (transaction straddles journal end) | descriptor/run reconstruction works |
| Corrupt one commit block's checksum | transaction discarded, later ones still recoverable |
| Journal full → forced checkpoint commit | capacity handling doesn't lose the open transaction |
| Repeated crash-replay loop (100 iterations, random injection points) | no leakage, no accumulation of garbage |
| Missing-barrier mutant (disable step-2 barrier in a debug build) | test *fails* — proves the barrier is load-bearing |

### 5.4 Tooling

- A `journal_debug` sysfs/proc knob: `force_sync_commit`, `inject_crash_after=<n>`, `disable_barriers` (test builds only).
- CI: run the matrix on every change to journal code; keep runtime bounded by sampling injection points (e.g., 500 random points per workload) plus exhaustive runs for small hand-crafted workloads.

---

## 6. Implementation order (milestones)

1. **M1 — journal scaffolding:** journal inode in `mkfs`, superblock fields, journal header structs, checksum util. No behavior change.
2. **M2 — commit path:** `journal_begin/get/end` with sync commit, barriers, capacity handling. Route one simple path (e.g., bitmap alloc) through it.
3. **M3 — all metadata paths** routed through journal; superblock-write throttling.
4. **M4 — recovery** at mount + fsck integration.
5. **M5 — crash-injection harness** and the full test matrix; fix whatever it finds (expect barrier-placement bugs first).
6. **M6 — hardening:** transaction coalescing/checkpoint thread, async commit, optional payload checksums per block.

---

## Summary of the core invariants

1. **Commit block = atomic point**; everything before it is either fully durable or fully discarded.
2. **Ordered mode:** data blocks durable before commit block (Rule D), enforced by a barrier.
3. **Recovery trusts only checksummed, committed sequences**; replays metadata only; never touches data.
4. **No on-disk journal head pointer** — the log is self-describing, so there's no pointer to corrupt.
5. **Verify by exhausting injection points** against an oracle, and prove each barrier is load-bearing with a negative test.

If you share the kernel source tree, I can map these onto your actual `super.c` / `balloc.c` / `inode.c` / buffer-cache code and produce concrete patches per milestone.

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

### Answer H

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

### Answer I

I only have read-only tools available (read/grep/find/ls) — no file-writing or shell tool in this session — so I can't scaffold files into `/work`. Instead I'll give you the complete design here: on-disk layout, transaction lifecycle, ordering rules, recovery, and verification. It's written so you can drop it straight into the kernel source.

## 1. Why ordered mode

ext3/4-style `data=ordered` (the default) is the right target for a hobby kernel:
- **Metadata is journaled**, so after a crash the tree/inode/block-map structures are never half-written.
- **Data is written to disk *before* its metadata is committed**, so a metadata transaction can never expose a block pointing at stale/garbage data.
- Data blocks themselves are *not* journaled, so you don't pay for writing user data twice. The tradeoff: a file's *contents* may be stale after a crash, but the *filesystem* stays consistent. That's acceptable and is exactly what ext3 does.

## 2. On-disk journal layout

A dedicated journal area (reserved inode + region), sized e.g. 8–128 MiB. Classic journal block model:

```
Journal superblock (1 block, mirrored to 2nd journal superblock for redundancy)
  magic            0xC03C  (or your own)
  j_blocksize      4096
  j_maxlen         number of blocks in journal (a power of 2)
  j_first/j_last   circular-buffer pointers
  j_start          commit block of the transaction currently being written
  j_errno          last on-disk error
  j_state          JOURNAL_CLEAN / JOURNAL_DIRTY / JOURNAL_NEEDS_RECOVERY
  j_chksum

For each transaction:
  [ descriptor block ]   list of (block_type, block_nr, journal target block) tuples
  [ one or more block ]  the actual journalled metadata blocks (indirect buffers)
  [ commit block ]       single block written LAST to mark the transaction complete
```

Key rules:
- The journal is a **circular buffer** of blocks. Blocks are reused round-robin; you never write past `j_maxlen` without wrapping.
- The **commit block** is the transaction boundary. Its presence + valid checksum = "this transaction is durable and complete."
- Put a **second journal superblock** at the midpoint so a torn first write is still recoverable.
- Every block (descriptor, metadata, commit, super) carries a **checksum** (crc32c or xxhash) so a partially-written block is detected as corrupt rather than silently replayed.

## 3. Transaction lifecycle

State machine per transaction:

```
BEGIN → collect dirty metadata → write descriptor block
      → write metadata blocks (async, batched)
      → wait for metadata I/O to complete
      → write commit block + flush   ← the durability barrier
      → (later) mark transaction as "running" then reuse its blocks
```

Concrete steps in the kernel:

1. **begin** (`journal_begin`): allocate a journal handle (`journal_t *handle`). Reserve space in the circular buffer. Mark journal dirty.
2. **tag** (`journal_tag`, `journal_access_block`): as the FS dirties metadata (inode table, block bitmap, directory block, extent tree), record it in the handle: `(block_type, block_nr)` and assign the next journal target block.
3. **checkpoint** (`journal_write_blocks`): when the handle fills or a `fsync`/sync boundary hits, write the **descriptor block**, then the **journalled metadata blocks** to the journal region. Flush and wait.
4. **commit** (`journal_commit`): write the **commit block** (containing the descriptor pointer and the list of committed block numbers), flush, and only then release the handle. The order `metadata → flush → commit` is the whole safety guarantee.
5. **running** (`journal_running`): after commit, the transaction's blocks are "running." They can be reused once the underlying *real* metadata blocks have been written back to their home locations. This decouples journal space from disk writeback.

## 4. Write-ordering rules (the correctness core)

Ordered mode enforces a strict partial order. Encode these as barriers:

| Rule | Barrier | Purpose |
|------|---------|---------|
| **R1** Dirty data blocks are flushed to their real locations *before* the metadata that references them is committed | `blkdev_issue_flush` on data blocks before the commit block write | Prevents metadata exposing uninitialized/stale data |
| **R2** Journal metadata blocks are written and flushed *before* the commit block | flush between metadata write and commit write | Makes the commit block a true transaction terminator |
| **R3** The commit block is written last, and the FS only considers the transaction durable after the commit block is on stable storage | `flush` after commit write, before marking complete | Atomicity boundary |
| **R4** A transaction's blocks are only marked "done" (journal space freed for reuse) after the real metadata blocks are written back to disk | completion callback ordering | Prevents reusing journal space for a transaction whose real blocks aren't yet durable |
| **R5** Superblock updates that reference journal state happen at controlled points (checkpoint), not inline with every transaction | ordering in `journal_begin`/`journal_reuse` | Keeps the on-disk journal superblock consistent |

For R1 specifically: when a transaction contains both a data block and a metadata block that references it, the data write must complete (and be flushed) before the transaction's commit block is written. In a journal handle this is naturally satisfied if you always issue data writes through the block layer and flush before the commit.

## 5. Recovery

On mount, before mounting the FS read-write:

```
journal_recover(sb):
  1. Read journal superblock(s). If state == CLEAN → nothing to do.
  2. Determine the committed transaction(s):
       - Read j_start (the commit block pointer).
       - Scan the circular buffer from j_first to j_last.
       - For each descriptor block, check its checksum and whether a
         valid commit block follows it.
       - Collect all transactions with a valid, checksum-verified commit block.
  3. Replay in commit order (oldest → newest):
       for each committed transaction:
         for each (block_type, block_nr) in its descriptor:
           copy the journalled block from the journal region
           into the real block location (block_nr)
         apply the commit's effects (e.g., update j_start, mark running)
  4. Truncate/reuse any transaction whose descriptor exists but has
     no valid commit block (torn/partial) → discard it.
  5. Checksum failures on a descriptor → that transaction and everything
     after it is not durable; stop replay there (this is the "commit block
     is the boundary" rule).
  6. Write the journal superblock back as CLEAN (or NEEDS_RECOVERY → CLEAN).
  7. Mark journal state CLEAN and proceed to normal mount.
```

Crucial invariants that make recovery correct:
- **Only transactions with a valid commit block are replayed.** A torn transaction (descriptor written, commit not) is ignored — the FS is as if it never happened.
- **Replay is idempotent** (copying a block into its real location), so replaying a transaction twice is harmless.
- **Checksums** on every block let you distinguish "not written" from "written but garbage."

## 6. Verifying crash consistency

This is the part most hobby kernels skip, and it's where bugs hide. Strategy: **fault injection + a checker**.

**A. Simulated power loss (the main technique)**
1. Add a debug knob `fs_fail_after(block_type, op_count)` that, after N operations, panics/kills the VM *mid-transaction* — before commit, between descriptor and commit, or after commit but before writeback.
2. Boot the image in a test harness, force `crash_at` point, then remount and run `fsck`-style integrity checks.

**B. Invariants the checker must verify after recovery**
- Every inode's block pointers reference in-use blocks; no pointer to a free/uninitialized block.
- Block bitmap ↔ inode references are consistent (every referenced block is marked used; no orphan leaks).
- Directory entries point to existing inodes; `..`/`.` correct.
- No inode has a block count exceeding its allocation.
- The journal superblock checksum is valid and state is CLEAN after recovery.

**C. Concrete test cases**
| Test | Inject point | Expected |
|------|--------------|----------|
| Crash before commit block | after metadata write, before commit | FS clean, transaction lost, no corruption |
| Crash mid-commit write | partial commit block | checksum fails → transaction discarded, clean |
| Crash after commit, before writeback | commit durable, real blocks not yet written | recovery replays from journal, data consistent |
| Repeated crash/recovery loop | random points | FS passes checker after every cycle |
| Journal wraparound | fill journal > maxlen, wrap | old blocks reused safely, no aliasing |

**D. Automation**
- Run a loop: create workload → random crash point → remount → verify invariants → repeat thousands of times. Use a seeded PRNG for reproducibility; on failure, dump the journal region + workload log for a deterministic repro.
- Optionally verify with an *independent* reference FS checker, not just your own code.

---

### Suggested next step

Since I can't write files in this session, the cleanest path is: give me a **write tool or shell** (or point me at where your kernel source lives) and I'll scaffold `/work/journal/` with the header (`journal.h`), `transaction.c`, `recovery.c`, and the fault-injection test harness wired to your existing inode/block APIs. Want me to do that once write access is available, or tailor any section (e.g., the exact circular-buffer arithmetic or the checksum scheme) in more detail?

### Answer J

I've been reading irrelevant docs. The workspace is empty, so this is purely a design/planning task — the deliverable is the plan itself. Let me write it now.

### Answer K

No kernel tree exists in the workspace (`/work` contains only harness config), so there's nothing to modify in place. I'll deliver the plan itself as the artifact — a complete, implementable design you can drop into your kernel repo. If you point me at the actual source tree, I'll adapt the hooks to your exact function names.

---

# Ordered-Mode Metadata Journaling — Design Plan

## 0. Scope, assumptions, goals

**Assumed FS (ext2-like):** fixed block size `B` (assume 4 KiB; design is parameterized). Block groups contain superblock, group descriptors, block/inode bitmaps, inode table, and data blocks.

**What gets journaled (metadata only):** superblock, group descriptors, block & inode bitmaps, inode table, indirect blocks, and **directory data blocks** (directories are metadata). Regular file **data blocks are not journaled** — that's what makes this *ordered* mode rather than *journal* mode.

**Goal:** after power loss, metadata is always either fully applied or fully absent — never partially applied or corrupt. File *data* may be lost or stale (acceptable in ordered mode), but metadata must never point at garbage.

**Mode choice:** ordered (ext3's default). Protects metadata, avoids double-writing data, and prevents writeback mode's "file appears with garbage data" problem.

**Non-goals this phase:** data journaling, external journal device, online resize. (Both noted as options below.)

---

## 1. On-disk journal layout

### 1.1 Placement
- **(A) Internal journal** — reserve a contiguous block run inside the FS (ext3-style reserved region). *Recommended* for a hobby kernel: no extra device, simpler plumbing.
- **(B) External journal** — separate block device. More flexible, more code.

Reserve the journal at `mkfs` time and record it in the superblock.

### 1.2 Geometry
- Default journal size **32 MiB** (configurable 8–128 MiB), a multiple of `B`.
- Journal block size = FS block size `B`.
- The journal is a **circular log** of journal blocks; each holds one copy of a metadata block (or a descriptor/commit block).

### 1.3 On-disk structures (big-endian on disk, ext convention; include a version field)

**Journal superblock** (first block of the journal region):
```
magic        u32   // e.g. 0x3118E032 (JBD2) or custom
blocksize    u32   // = FS block size
start        u32   // FS block number of first journal block
length       u32   // total journal blocks (incl. superblock)
first_commit u32   // FS block # of first commit block in circular log
last_commit  u32   // FS block # of last commit block
sequence     u64   // tid of last committed transaction
state        u32   // 0=clean, 1=needs_recovery, 2=error
errno        u32
checksum     u32   // CRC32C over superblock
features     u32   // HAS_JOURNAL | HAS_CHECKSUM | HAS_ORPHAN | ...
orphan_head  u32   // FS block # of orphan list head (0 if none)
... pad to B ...
```

**Transaction descriptor block** (one per logged region), followed by N payload blocks:
```
header { magic u32 (DESCRIPTOR), blocknr u32, errno u32, sequence u64 (tid) }
tags[]  { blocknr u32 (target metadata block), flags u32, crc u32 (of payload) }
```
Each tag is followed by one journal **payload block** = a full copy of that metadata block.

**Commit block:**
```
magic u32 (COMMIT), blocknr u32, errno u32 (0=ok), sequence u64 (tid), checksum u32
```

### 1.4 Circular-log mechanics
- Writer advances a `head` pointer, wrapping at `length`.
- Each transaction writes `[descriptor + payload...] ... [commit block]`.
- `first_commit`/`last_commit` bound the committed region for recovery.
- Track free journal blocks; if a transaction won't fit, **force a checkpoint** to reclaim space first.
- **Never** wrap `head` over blocks older than `checkpoint_tail` (oldest uncheckpointed tx) — see rule R4.

### 1.5 Orphan list
Small on-disk list (head at `orphan_head`) of inodes mid-create/unlink/truncate, each tagged with its owning tid: `{inode, op, tid, next}`. Lets recovery finish/roll back these ops so we don't leak inodes/blocks or leave dangling dir entries.

### 1.6 Checkpoints
"Checkpoint" = writing a committed tx's journaled metadata to its **final** FS block numbers, then marking that journal space reusable. The superblock tracks the checkpointed watermark so recovery knows what's already applied.

---

## 2. In-memory structures

```
struct journal {
    u64 sequence; u32 head, tail, checkpoint_tail, free_blocks;
    wait_queue *wait; spinlock_t lock;
    struct list_head unused, io;      // free / in-flight journal blocks
    /* mirror of on-disk superblock */
};

struct transaction {                   // a "tid"
    u64 t_tid; u32 t_state;            // RUNNING/COMMIT/COMMITTED/...
    u32 t_journal_start, t_journal_len, t_commit_block;
    struct list_head t_buffers;        // buffers logged in this tx
    u32 t_data_blocks;                 // data blocks that must flush first
    wait_queue *t_waiters;
};

struct handle { struct transaction *h_transaction; int h_reserved; };

struct journal_head {                  // attached to each journaled bh
    struct buffer_head *b_bh;
    // tracks orig/new/frozen versions so the correct block image is journaled
    // even if the buffer is touched multiple times or across transactions
};
```

Key idea: every metadata buffer modified in a tx gets a `journal_head` recording whether it's been copied into the journal and preserving a frozen copy if re-touched before commit.

---

## 3. Transaction lifecycle

```
          begin            log buffers         commit request
 [FREE] ────────► [RUNNING] ──────────► [RUNNING] ──────────► [COMMIT]
   ▲                                                              │
   │              checkpoint + reclaim                             │ payload,
   │◄──────────────────────────────────────────────────────────────┤ commit blk
   │                                                              ▼
   └──────────────────────────────────────────────────────── [COMMITTED]
```

1. **`journal_begin(handle)`** — allocate/attach a tid; open or join the current tx (enables group commit); reserve journal space.
2. **`journal_get_write_access(handle, bh)`** — FS calls this *before* modifying a metadata buffer; attaches it to the tx and ensures the correct image is captured into a journal block.
3. FS modifies the buffer in the buffer cache.
4. **`journal_dirty_metadata(handle, bh)`** — marks the buffer dirty within the tx (will be journaled + checkpointed).
5. **`journal_end/commit(handle)`** — signal ready; if last handle, trigger commit.
6. **Commit** (synchronous now, commit-thread later):
   a. *(Ordered)* flush all tx data blocks to final location and wait (§4, R1).
   b. Write journal payload (descriptor + copies) to the journal region.
   c. **flush + barrier** → payload durable.
   d. Write commit block (magic, tid, errno=0).
   e. **flush + barrier** → commit block durable.
   f. Mark COMMITTED; wake waiters.
7. **Checkpoint** (async/lazy): write COMMITTED tx buffers to final FS locations; reclaim journal blocks; advance tail/checkpoint_tail; update superblock sequence/commit pointers.
8. Tx returns to FREE; space reusable.

**Commit thread:** a single kernel thread serializes commits and batches many tids into one commit (group commit) for performance. Start **synchronous** (simpler, correct); add the thread in Phase 6.

---

## 4. Write-ordering rules (the heart of ordered mode)

**Guarantee:** metadata is never committed before the data it references is on disk — so after a crash a file's metadata never points at a block holding stale/garbage data.

Enforce each with **cache flush + barrier/FUA**, not just code order:

- **R1 — Data-before-metadata.** All data blocks for a tx reach stable storage *before* that tx's commit block is written. Enforce by flushing the tx's data and waiting before writing payload/commit.
- **R2 — Payload-before-commit.** All journal payload blocks durable *before* the commit block. → write payload, **flush+barrier**, write commit block, **flush+barrier**.
- **R3 — Commit-before-checkpoint.** Commit block durable *before* metadata is checkpointed to final location. Crash between commit and checkpoint ⇒ recovery replays (idempotent, safe). Crash before commit block durable ⇒ tx treated as uncommitted, not replayed.
- **R4 — Checkpoint-before-reuse.** Journal blocks freed by a tx are not reused until that tx is checkpointed. Enforce with `checkpoint_tail` watermark: never wrap `head` over older blocks.
- **R5 — Replay-in-order.** Recovery applies transactions in increasing tid order.
- **R6 — Free-before-checkpoint hazard.** A block freed (bitmap cleared) in a tx is **not reallocated** until that tx is checkpointed. Otherwise a crash could resurrect stale metadata still referencing the block → two files sharing a block (cross-link corruption). Defer reallocation of "freed-but-uncheckpointed" blocks.

**Ordering discipline summary:**

| Step | Action | Primitive required |
|---|---|---|
| 1 | Write file data blocks | normal path |
| 2 | Flush data + barrier | before commit block (R1) |
| 3 | Write journal payload | — |
| 4 | Flush payload + barrier | before commit block (R2) |
| 5 | Write commit block | — |
| 6 | Flush commit + barrier | before checkpoint visibility (R3) |
| 7 | Checkpoint metadata to final loc | flush + barrier |
| 8 | Reuse journal blocks / realloc freed blocks | only after checkpoint (R4, R6) |

On hardware without FLUSH/FUA, fall back to writeback ordering + read-back, and **document the reduced durability**; ideally require FLUSH-capable devices.

---

## 5. Recovery

**Trigger on mount** if `state != clean`, or commit pointers/sequence indicate uncheckpointed committed txs, or the FS wasn't unmounted cleanly.

```
recover(journal):
  sb = read journal superblock
  verify magic + checksum; if corrupt -> error, require fsck (do NOT guess)
  if sb.state == CLEAN and no uncheckpointed tx: return        // fast path

  // 1. Find committed range
  scan circular log from first_commit..last_commit
  for each commit block:
      verify magic + checksum + sequence
      if invalid (torn write): STOP; this tx and later are uncommitted
  last_committed = highest valid sequence

  // 2. Replay in tid order, oldest uncheckpointed .. last_committed
  for seq in [checkpoint_tail_seq+1 .. last_committed]:
      locate descriptor block(s) for seq
      verify descriptor + each payload tag crc
      if payload corrupt but commit block valid:
          // conservative default: mark error, mount read-only, require fsck
          // (optional best-effort: replay only valid tags — risky)
      for each tag: copy payload block -> fs block tag.blocknr (buffer cache, dirty)
      flush + barrier
      advance checkpoint watermark

  // 3. Process orphan list (in tid order)
  create  -> if inode never linked into a dir, free it (avoid leak)
  unlink  -> complete unlink: free inode's blocks + the inode
  truncate/extend -> finish/rollback size change consistently
  clear orphan entries

  // 4. Reset journal to clean
  sb.state = CLEAN; sb.first_commit = sb.last_commit = start
  sb.sequence = last_committed; write sb; flush + barrier
  mark FS clean
```

**Idempotency / crash-during-recovery:** replay is idempotent (re-applying an already-checkpointed tx writes the same metadata), so recovery can be interrupted and restarted safely. Set `state = CLEAN` **only after** all replay + orphan work is flushed.

**Edge cases:** clean/empty journal (fast path); journal wrapped mid-commit (first/last_commit + sequence disambiguate); txs that allocated new inodes/blocks (orphan list + bitmap replay); torn commit block (checksum ⇒ treat uncommitted, truncate log there); torn payload with valid commit (conservative: read-only + fsck); corrupt journal superblock (require fsck/journal-rebuild tool; optionally keep a backup superblock).

---

## 6. Verifying crash consistency

**Goal:** prove that for *any* power-loss point, the FS recovers to a consistent state with no metadata corruption.

### 6.1 Crash-injection framework
Add a debug hook (`CONFIG_FS_JOURNAL_CRASH_TEST` / debugfs / module param) that panics/halts at named points:
`PRE_DATA_WRITE, POST_DATA_WRITE, PRE_JOURNAL_PAYLOAD, POST_JOURNAL_PAYLOAD, PRE_COMMIT_BLOCK, POST_COMMIT_BLOCK, MID_CHECKPOINT, POST_CHECKPOINT, MID_REPLAY, POST_REPLAY, MID_ORPHAN`.

Drive with **QEMU**: run the test kernel on a disk image; at the target point trigger `panic`, then `system_reset` from the QEMU monitor (simulates power loss without flushing). For finer control use QEMU gdbstub or bochs single-step. Optionally `dm-flakey`/`dm-error` for block-level faults (torn writes, failed flushes).

### 6.2 Methodology
Workload generator performs randomized ops (create, write, fsync, truncate, unlink, rename, append, mkdir, rmdir), each tagged with a deterministic data pattern + checksum. For each crash point C × workload S: run S up to just before C → crash at C → reboot → remount (triggers recovery) → verify invariants. Automate the matrix; fuzz thousands of iterations in CI.

### 6.3 Invariants checked after recovery
- **Metadata:** bitmaps ↔ inode table ↔ superblock free counts agree; every dir entry resolves to a valid inode (`.`/`..` consistent, no dangling); inode link counts match dir refs; **no block claimed by two inodes** (cross-link — the key corruption ordered mode must prevent); indirect chains valid (no cycles/out-of-range); orphan list empty.
- **Data (ordered guarantee):** for every file whose metadata committed, its data blocks hold either fully-new or fully-old data — never a mix of stale/garbage/uninitialized; no file exposes data from a previously freed block.
- **Journal:** after remount, journal is clean; a second mount/recovery is a **no-op** (idempotent); `state == CLEAN`, pointers consistent.

### 6.4 Targeted ordered-mode tests
- **Data-before-metadata:** write P1 to F, commit metadata, crash before checkpoint ⇒ remount shows P1 (data already on disk), not garbage/P0.
- **Unlink safety:** unlink F, commit, crash ⇒ F's blocks unreachable and not handed to another file while stale metadata references them.
- **Torn commit:** corrupt commit block (bad checksum) ⇒ recovery treats tx uncommitted, FS still consistent.
- **Crash during recovery:** crash mid-replay ⇒ remount completes and converges.
- **Journal wrap:** force wrap under heavy metadata churn ⇒ recovery handles first/last_commit correctly.

### 6.5 Tooling
An `fsck`-equivalent verifier (userspace or in-kernel debug) for the invariants; a golden-state model comparator; QEMU run scripts + CI matrix.

---

## 7. Implementation roadmap

| Phase | Work |
|---|---|
| 0 | **Audit** existing buffer-cache/alloc/superblock code; list every metadata-write site (balloc, ialloc, bitmaps, inode table, indirect, dirs) and data-write site. |
| 1 | **On-disk format**: journal superblock/descriptor/commit/orphan structs; superblock fields (journal start/len, feature flags); `mkfs` reserves journal. |
| 2 | **Tx machinery (synchronous)**: `journal_begin/get_write_access/dirty/end`; buffer logging; sync commit enforcing R2/R3. |
| 3 | **Ordering + barriers**: enforce R1; flush/barrier discipline; R4/R6 (checkpoint-before-reuse, deferred realloc). |
| 4 | **Orphan list**: track create/unlink/truncate; wire into commit + recovery. |
| 5 | **Recovery**: algorithm, checksums, torn-write handling, idempotency. |
| 6 | **Async commit thread** + group commit; space reclamation; wraparound. |
| 7 | **Verification harness**: crash-injection hooks, QEMU scripts, invariant checker, fuzzing, CI matrix. |
| 8 | **Polish**: mount options (`journal=`, `noload`, `data=ordered`), feature-bit compat (old kernels refuse journaled FS), error handling, fsck integration. |

---

## 8. Open questions / risks

- **Endianness/compat:** pick big-endian (ext convention), document it, add a version field.
- **Checksums:** CRC32C (HW-accelerated) vs CRC32; per-tag vs per-block; cost vs torn-write detection.
- **FLUSH/FUA availability** on target hardware; fallback durability caveats.
- **Group commit** complexity vs synchronous simplicity (start sync, optimize later).
- **Block-cache interaction:** correct writeback of journaled buffers; handling "frozen" buffer versions.
- **Journal sizing:** too small ⇒ frequent checkpoints; too large ⇒ wasted space + longer worst-case recovery.
- **Recovery-time bound:** large journals make mount slow; consider bounding the replay window / more aggressive checkpointing.
- **Test coverage:** exhaustive crash-point coverage is combinatorial; prioritize §4 boundaries and ordered-mode invariants.

---

Want me to adapt this to your actual tree? Point me at the kernel source (the FS's `balloc`/`ialloc`/superblock/buffer-cache files) and I'll map the `journal_begin`/`get_write_access`/commit hooks onto your real function names and sketch the Phase 1–2 code.

### Answer L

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
