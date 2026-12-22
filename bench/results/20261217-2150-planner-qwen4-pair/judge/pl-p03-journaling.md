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

### Answer D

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
