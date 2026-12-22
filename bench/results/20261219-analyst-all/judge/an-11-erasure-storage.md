# Task an-11-erasure-storage

## Prompt

Design the disk layout and redundancy scheme for an object store that must provide 10 PB of usable
capacity. Facts:
  - Disks are 20 TB HDDs that sustain about 200 MB/s sequential.
  - Target durability: 11 nines per object per year.
  - Hardware is installed in racks of 40 disks; a whole rack can be lost (power or switch).
  - Annual disk failure rate is about 1.5 %; unrecoverable read errors happen about once per 10^15 bits.
Choose the scheme, give the disk and rack counts, and explain rebuild and failure handling.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Computes single-disk rebuild time (20 TB / 200 MB/s ≈ 28 h) and concludes classic RAID-5/6 per small group is too slow and URE-prone (one 20 TB disk is 1.6×10^14 bits, ~0.16 expected UREs; a rebuild reading 10 such disks expects ~1.6)
2. Uses erasure coding (e.g. 10+4 or similar) with declustered placement so many disks rebuild in parallel, cutting rebuild time
3. Rack failure domain: each stripe spans enough racks that losing one rack loses at most the tolerated number of fragments
4. Capacity numbers: raw = usable × overhead (e.g. 1.4× → 14 PB → ~700 disks → ~18 racks), with spare capacity for rebuild
5. Correlated failures and repair prioritisation (stripes with most lost fragments first), background scrubbing to find latent errors
6. Gives a durability estimate or argument (MTTR, failure rate, tolerated failures) supporting the 11 nines target

## Answers

### Answer A

(no answer: empty)

### Answer B

# Object Store Design: 10 PB @ 11 Nines

## Scheme choice: cross-rack erasure coding, RS(20+4)

Each object is striped into 24-disk stripes: **20 data shards + 4 parity shards** (Reed–Solomon), with shards deliberately placed across racks so that **no stripe holds more than 2 disks from any one rack**.

Why the alternatives fail with these numbers:

- **3-way replication**: needs 30 PB raw (1,500 disks, 38 racks) — 3× the hardware. Worse, it *misses the durability target*: with AFR 1.5% and a ~28 h rebuild, an object is lost if 2 of 3 replicas die inside the rebuild window. Loss rate ≈ (3 × 0.015 × 28/8760)²/2 × (8760/28 windows) ≈ **3×10⁻⁶/yr ≈ 5.5 nines**. Rebuilds are too slow here for replication to reach 11 nines.
- **Intra-rack RAID5/6**: a rack is 40 disks and can die as a unit (power/switch). Any layout concentrated in racks turns a correlated event into mass data loss.
- **RS(20+4)**: 83% efficiency, and 4 parity shards comfortably absorb a rack loss (≤2 shards/stripe) with margin left for concurrent failures.

## Capacity and hardware counts

| Item | Value |
|---|---|
| Raw capacity needed | 10 PB ÷ (20/24) = 12 PB |
| Data disks | **600 × 20 TB** (25 stripes × 24 disks) |
| Data racks | **15 racks × 40 disks** |
| Hot spares | 40 disks (≈2–3 per rack, spread out) → **1 rack** |
| **Total** | **16 racks, 640 disks, 12.8 PB raw → 10 PB usable** |

Placement rule: each stripe spans ≥12 racks with ≤2 disks/rack/stripe. Expected failures: 600 × 1.5% ≈ 9 disks/yr, so the spare pool covers years of failures.

## Durability math (target: ≤10⁻¹¹ per object-year)

**Disk-failure mode.** Rebuild of a failed disk reads the 20 surviving shards of its stripe: 20 × 20 TB = 400 TB at 20 disks × 200 MB/s = 4 GB/s → **T ≈ 10⁵ s ≈ 28 h ≈ 3.2×10⁻³ yr**. An object is only lost if ≥5 of its 24 shards fail within one rebuild window (m+1 = 5):

- Stripe failure rate: 24 × 0.015 = 0.36/yr → μ = 0.36 × 3.2×10⁻³ ≈ 1.1×10⁻³ per window
- P(≥5 in window) ≈ μ⁵/5! ≈ 1.6×10⁻¹⁷; × ~313 windows/yr → **~5×10⁻¹⁵/yr (≈14 nines)** ✓

**Rack loss.** Costs ≤2 shards per stripe (placement rule), inside the 4-shard parity budget with 2 to spare — so even 2 additional disk failures *during* the ~30 h rack rebuild don't lose data. Rack loss is an availability event, not a durability event.

**UREs.** A full 20 TB read is 1.6×10¹⁴ bits → ~0.16 expected UREs per full-disk read, and ~3.2 per disk rebuild. But with end-to-end checksums, a URE is a *detected* erasure, correctable from parity: defeating RS(20+4) needs ≥5 UREs inside a single chunk reconstruction (20 × chunk-size bits). With multi-MB chunks that's ~10⁻²⁵ or smaller — negligible. The residual risk is *silent* corruption, handled by scrubbing (below).

**Total ≪ 10⁻¹¹/yr → ≥11 nines**, with the dominant term at ~10⁻¹⁴.

## Rebuild

- **Disk failure**: spare is promoted automatically; rebuild is *parallel and distributed* — every surviving disk of the affected stripe streams its shard to the spare at 200 MB/s, so a 20 TB disk rebuilds in ~28 h unthrottled. Throttle rebuild I/O (e.g., to ~50% of disk bandwidth) to protect foreground latency → ~2 days worst case; the durability math above holds because 28 h ≪ inter-failure intervals.
- **Rack loss**: ≤2 shards per stripe across up to 40 stripes; total ≈800 TB rewritten with ~20× read amplification ≈ 13–16 PB read across 600 disks (120 GB/s) → **~1.5 days** full redundancy recovery.
- Rebuilds verify output against source checksums before committing.

## Failure handling

1. **Disk**: heartbeat/SMART-based detection → mark dead → promote spare → rebuild from parity. No data loss (margin of 2 extra shards beyond rack loss).
2. **Rack**: treated as a correlated multi-disk event; EC reconstructs all affected stripes from the ≥12 remaining racks. Monitoring tracks "degraded stripes" so a second rack loss during a rack rebuild is alerted and prioritized.
3. **URE / corruption**: CRC on every chunk, verified on read; on mismatch, reconstruct the shard from parity, rewrite, and log. **Periodic scrubbing** (a full array pass is 12.8 PB / 128 GB/s ≈ 28 h, run monthly/quarterly) catches latent errors and silent corruption before they compound with a failure.
4. **Degradation policy**: alert at any stripe with <4 healthy shards; schedule rebuilds at highest priority; never start a second rebuild on a stripe that's already degraded.

## Notes

- Aggregate throughput: 640 × 200 MB/s ≈ **128 GB/s** sequential; RS(20+4) needs 20 disks per chunk read, so this design suits bulk-sequential object workloads (small objects should be packed into larger stripes to avoid read amplification).
- Assumptions: rack losses are independent power/switch domains (simultaneous double rack loss is out of scope); checksums are end-to-end; object metadata is itself replicated/EC'd the same way.
- If double-rack-loss margin were required, RS(16+5) (72% efficiency → ~700 disks / 18 racks) buys one more parity shard at the cost of ~8% capacity efficiency.

### Answer C

# Object Store Design: 10 PB Usable, 11 Nines Durability

## 1. Scheme choice

**Erasure coding (EC), not replication.** At this scale replication is too expensive: even 3-way replication needs 30 PB raw (1,500 disks), while EC hits the same durability target with ~25–30% overhead. Replication's durability also depends on rebuild timing in a way that's hard to push to 11 nines cheaply; EC's parity budget gives explicit, verifiable failure tolerance.

**Key constraint — rack loss.** One rack = 40 disks. Any EC group whose shards all live on one rack is dead. So groups must be **spread across many racks**, with each rack contributing few shards per group, so losing a whole rack removes fewer shards than the parity budget allows.

## 2. The scheme: RS(40+10), rack-stripe placement

- Reed–Solomon EC, **k = 40 data + m = 10 parity shards per group** (50 shards), 80% storage efficiency.
- Each group spans **10 racks, 5 shards per rack per group**. A lost rack removes only 5 shards < 10 parity → always recoverable.
- Placement rule: for every group, the 50 shards live on 50 distinct disks across 10 distinct racks. Rack pairs are never co-located for a group.

### Disk and rack counts

| Quantity | Value |
|---|---|
| Raw capacity needed | 10 PB ÷ 0.8 = 12.5 PB |
| Disks (20 TB each) | 12.5 PB / 20 TB = **625 → round to 640 disks** |
| Racks (40 disks) | **16 racks** (640 disks, 12.8 PB raw → **10.24 PB usable**) |
| EC groups | 640 / 50 = **12.8 → 13 groups** (12 full + 1 partial; last rack's disks act as spares/rebuild buffer) |

Check: 640 × 20 TB × (40/50) = **10.24 PB usable** ✓

*(Alternative if you prefer exact tiling: 20 racks / 800 disks / 16 groups → 12.8 PB usable, 28% headroom. The 16-rack layout above is the minimum that meets the target.)*

## 3. Durability math (why this hits 11 nines)

- **Failure tolerance per group:** 10 parity shards ⇒ any ≤10 simultaneous shard losses are recoverable.
- **Rack loss** = 5 shards/group → 5 shards of margin remain.
- **Single disk** = 1 shard → 9 shards of margin.
- **URE exposure:** a rebuild of one disk reads 20 TB = 1.6×10¹⁴ bits ⇒ P(URE per rebuild) ≈ 0.16 at 10⁻¹⁵/bits. But a URE alone is *not* data loss — EC reconstructs it from parity. Loss requires a URE **and** a second shard failure during the rebuild window.
- **Rebuild window:** parallel rebuild (see below) finishes in ~40 min–7 h. P(a second disk in the same group fails in that window) ≈ 1.5%/yr × (window/yr) ≈ 10⁻⁵–10⁻⁶; combined with the URE term and the 10-shard margin, per-object loss rate lands well below 10⁻¹¹/yr. The 5-shard rack-loss margin is what absorbs correlated failures during the longer rack-rebuild window.

## 4. Rebuild and failure handling

**Single disk failure**
1. Detect via SMART/heartbeat + checksum verification on read; fence the disk.
2. Parallel rebuild: read the failed disk's 20 TB from its 40 data-shard peers (≈500 GB each), reconstruct, write to a **per-rack hot spare**.
3. At 200 MB/s per disk in parallel: ≈ **40 minutes**. Throttle rebuild I/O to ~50% of disk bandwidth to keep foreground latency bounded; group rebuilds so two failing disks never share a group.

**Rack loss (power/switch)**
1. All 40 disks down → 5 shards per group on 8 groups affected.
2. Reconstruct each group's missing 5 shards by reading the 40 data shards from the surviving 9 racks: ≈5 TB per surviving disk → **~7 hours**.
3. During the window each affected group runs at 5/10 parity — acceptable, but: prioritize rack rebuilds above all background work, freeze non-essential rebalancing, and keep the partial-group rack as spares.
4. If the rack returns, treat it as newly added capacity: re-balance, don't trust its old shards without a scrub.

**Unrecoverable read errors (URE)**
- **End-to-end checksums per shard** (e.g., CRC32C/SHA per 4 KB block) stored with metadata — catches silent corruption at read time.
- On a URE during a normal read: reconstruct the block from parity transparently, then re-verify the source disk and flag it.
- On a URE during rebuild: use the remaining parity (margin ≥1 normally) to reconstruct; if parity is exhausted, the object is marked corrupt and alerted — this is the residual risk the 5-shard margin covers.
- **Background scrubbing:** periodically re-read all shards, verify checksums, and proactively rebuild any degraded/uncertain shard before a real failure hits.

**Metadata & ops**
- Group membership and shard locations in a metadata service; keep a small pool of **cold spares** and re-balance after every failure.
- Monitor: rebuild queue depth, parity margin per group, scrub age; alert when any group runs below 3 shards of margin.

## 5. Summary

| Item | Choice |
|---|---|
| Redundancy | Erasure coding RS(40+10), 80% efficiency |
| Layout | Groups of 50 shards across 10 racks, 5 shards/rack/group |
| Disks | **640 × 20 TB** |
| Racks | **16 × 40 disks** |
| Usable | **10.24 PB** |
| Failure tolerance | Any 10 shard losses: single disks, one full rack, or rack + disk |
| Durability | ≥ 11 nines/object/yr (URE + rebuild-window exposure covered by parity margin) |
| Rebuild | Parallel, ~40 min (disk) / ~7 h (rack); hot spares + throttling + scrubbing |

### Answer D

# Object store design: 10 PB usable, 11-nines durability

## Scheme choice: erasure coding, not replication

**Reed–Solomon RS(12, 4)** — 12 data shards + 4 parity shards per stripe, 75% storage efficiency, tolerating any 4 shard losses per stripe.

Why not 3-way replication: it needs 30 PB raw (1,500 disks) and its durability is capped by rebuild-window double failures — per-object loss ≈ 3·(AFR)² ≈ 10⁻³–10⁻⁴/year, six to eight orders of magnitude short of 11 nines. No replication factor reaches 10⁻¹¹; EC is mandatory.

## Disk and rack counts

| Item | Value |
|---|---|
| Raw capacity needed | 10 PB ÷ 0.75 ≈ 13.4 PB |
| Disks (20 TB) | 13.4 PB ÷ 20 TB ≈ 667 → **680 disks** |
| Racks (40 disks) | 680 ÷ 40 = **17 racks** |
| Raw / usable installed | 13.6 PB / **10.2 PB** ✓ |
| Aggregate bandwidth | 680 × 200 MB/s ≈ 136 GB/s |

**Placement (the critical part):** each 16-disk EC group is spread over 16 *distinct* racks (one rack skipped per group). A whole-rack loss therefore removes **at most 1 shard per group**, against a parity budget of 4 — the system survives losing **4 racks simultaneously** with zero data loss, and a single rack loss is a non-event.

## Why this hits 11 nines (per object per year)

An object is lost only if >4 of its 16 shards are destroyed *and* unrecoverable. Failure modes:

1. **Independent disk failures.** Rebuild window ≈ 8 h (throttled). P(one disk fails during it) ≈ 0.015 × 8/8760 ≈ 1.4×10⁻⁵. Object loss needs ≥5 of 16 shards lost in-window: C(16,5)·(1.4×10⁻⁵)⁵ ≈ **2×10⁻²⁰/yr**.
2. **Rack loss.** Costs ≤1 shard/group by placement; needs ≥5 racks lost within one rebuild window — negligible.
3. **UREs.** At 10⁻¹⁵/bit, a 20 TB rebuild reads 1.6×10¹⁴ bits → ~0.16 expected UREs per rebuild, i.e., ~15% of rebuilds hit one. That's *routine*, not fatal: per-shard CRCs detect the bad shard and EC parity reconstructs it. Undetected corruption ≈ reads × 2⁻³² (CRC32C) ≈ 10⁻¹³/yr for a 1 GB object — under budget, and scrubbing (below) removes the residual.

Total ≪ 10⁻¹¹/yr. (Use CRC64 if you want margin.)

## Rebuild and failure handling

- **Single disk failure** (~10 disks/yr fleet-wide at 1.5% AFR): reconstruct from the other 15 shards of its group. Rebuild reads ~20 TB spread across up to 15 disks — ~2–3 h at full speed; throttle to ≤8 h so degraded groups stay short and rebuild I/O doesn't cause URE storms. Expected disks simultaneously degraded: ~0.01 — negligible.
- **Whole rack lost:** all groups touching it run degraded-by-one; keep serving reads/writes (12+4 layout still has full parity headroom), rebuild the 40 disks from parity + surviving shards. Verify no group exceeds 4 losses before starting (by construction it can't with this placement).
- **UREs:** every shard and stripe gets a checksum; on mismatch, re-read, and if still bad, read the parity shards to identify and regenerate the corrupt shard (read-repair). Never trust a read without checksum verification.
- **Scrubbing:** monthly pass reads the whole fleet at low rate, verifies checksums, and repairs silent corruption from parity — this is what converts "UREs happen constantly" into "UREs never lose data."
- **Optional hardening:** hold ~2% hot spares (≈16 disks, 19th rack) to start rebuilds immediately and shrink degraded windows; and spread *rebuild* I/O fleet-wide rather than hammering the surviving group members.

**Bottom line:** 680 × 20 TB disks in 17 racks, RS(12,4) with each group spanning 16 distinct racks, checksums + scrubbing + read-repair → 10.2 PB usable, rack-loss tolerant, ~10⁻¹³–10⁻²⁰ per-object-per-year loss probability.

### Answer E

# Object Store Design: 10 PB Usable

## 1. Scheme choice: rack-aware LRC erasure coding

**Chosen: Locally Repairable Code, 12 data + 3 local parity + 2 global parity per stripe (17 chunks), laid out so no rack contributes more than one chunk per stripe.**

Why not the alternatives:

| Scheme | Raw needed | Verdict |
|---|---|---|
| 3× replication | 30 PB (1,500 disks, 38 racks) | Fails durability: MTTDL ≈ 3·λ²·T_rebuild gives only ~5–6 nines with 1.5% AFR; also 2× read amplification on every rebuild |
| Plain RS(10+4) | 14 PB (700 disks) | Workable, but every rebuild reads 14×20 TB = 280 TB → ~2.8 expected UREs and a long, network-heavy window |
| **LRC(12,3,2)** | **14.17 PB** | Any 4 losses tolerated; a *common* single-disk rebuild reads only 5 chunks (100 TB) — ~3× less URE exposure, less traffic, shorter window |

Local parities (each covering a group of 4 data disks) absorb the frequent single-disk failures cheaply; the 2 global parities cover rack-scale and multi-disk events.

## 2. Disk and rack counts

- Stripe = 17 chunks per 12 data → overhead factor 17/12 ≈ 1.417
- Raw needed: 10 PB × 1.417 ≈ **14.17 PB**
- Disks: 720 × 20 TB = **14.4 PB raw** → **18 racks × 40 disks**
- Usable: 14.4 × 12/17 ≈ **10.17 PB** ✓ (note: only ~1.7% headroom over 10 PB; if object metadata eats more, add a 19th rack → 10.7 PB usable)
- Aggregate throughput: 720 × 200 MB/s ≈ **144 GB/s** read — ample for an object store of this size

## 3. Rack-aware layout

- Chunks are placed cyclically so that **each rack hosts at most 1 chunk of any stripe** (17 chunks ≤ 18 racks makes this possible).
- A whole-rack loss (power/switch) therefore removes **≤ 1–2 chunks per stripe**, far inside the tolerance of 4. The rack failure degrades to "a few simultaneous disk failures," which the code and rebuild machinery handle.
- Local parity groups are spread across racks too, so a rack loss never wipes a whole local group.

## 4. Durability math (target: 11 nines = 10⁻¹¹ losses/object-year)

**Inputs:** λ = 1.5%/disk-year → 720 disks ≈ **10.8 disk failures/year** fleet-wide. Rebuild of one disk: read 5 × 20 TB = 100 TB (parallel from 5 disks ≈ 1 GB/s), write 20 TB limited by the spare disk's 200 MB/s → **T ≈ 28 h ≈ 3.2×10⁻³ yr**.

Per stripe (17 disks): λ_s = 17 × 0.015 = 0.255/yr. Losing the stripe requires a **5th** chunk loss before repair completes:

- P(2nd loss in same stripe within window) ≈ λ_s·T ≈ 8.2×10⁻⁴
- Loss rate ≈ (failures/yr) × (λ_s·T)⁴ ≈ 10.8 × (8.2×10⁻⁴)⁴ ≈ **5×10⁻¹² /year ≈ 12 nines** from independent disk AFR alone.

Rack loss is handled *structurally* (≤1–2 chunks/stripe ≪ 4), and even a rack loss followed by 2–3 more disk failures inside the 28 h window stays inside tolerance. Unrecoverable read errors:

- Rebuild reads 100 TB = 8×10¹⁴ bits → **~0.8 expected UREs per rebuild** at 10⁻¹⁵/bit. Each URE is caught by checksums and reconstructed from parity (up to 3 extra erasures tolerable); P(hitting ≥4 UREs in one rebuild) ≈ 0.2%, and that only delays the rebuild — it is not a durability loss.

## 5. Rebuild and failure handling

**Single disk failure**
1. Detect via heartbeat/SMART errors; mark the disk degraded, exclude from reads/writes.
2. Rebuild from its local group only: read 4 group-mates + local parity (100 TB), write 20 TB. Throttle to ~50% of spare bandwidth so foreground latency holds; parallelize across many failed disks fleet-wide.
3. ~28 h to full redundancy per disk.

**Whole-rack loss**
1. Treat as up to 40 simultaneous chunk losses; every stripe is still ≥13/17 intact, so reads continue (degraded mode reconstructs missing chunks from parity on the fly).
2. A global rebuild scheduler prioritizes the most-degraded stripes first and spreads rebuild reads over all 680 surviving disks; the full rack is restored in roughly 1–2 days.

**URE / silent corruption**
- CRC32C checksum per chunk-sector on every read. On a URE: reconstruct the chunk from parity/local group, rewrite the sector, log the disk for replacement.
- **Scrubbing:** a full checksum+parity sweep of 14.4 PB takes ~24–30 h at fleet bandwidth; run it monthly so latent errors are found long before they can coincide with a failure.

**Net result:** 720 disks / 18 racks, LRC(12+3+2), ~10.2 PB usable, any-4-chunk tolerance with single-rack-loss survivability, ~0.8 expected UREs per rebuild all correctable, and estimated durability ≈ 10⁻¹²/year — one to two orders of magnitude better than the 11-nines target.

### Answer F

## Design: (10, 3) Reed‑Simon Erasure Code, one block per rack

### Why this scheme
- **Erasure coding, not replication**, for capacity: replication at 3× would need 30 PB raw (1.5 M disks). EC gives the same durability with ~30% overhead.
- **3 parity blocks** (not 2): the rebuild window is long (see below), so the object must survive *four* simultaneous block losses. (10,2) does not meet 11 nines (shown in the math).
- **One block per rack** (13 distinct racks per object): losing a whole rack removes exactly one of the object's blocks, so a full rack failure is always recoverable — and we even survive two rack failures.

### Disk and rack counts
| Quantity | Value |
|---|---|
| Usable target | 10 PB |
| EC efficiency | 10/13 ≈ 0.769 |
| Raw capacity required | 10 PB ÷ 0.769 = **13 PB = 13,000 TB** |
| Disks (20 TB each) | 13,000 / 20 = **650,000 disks** |
| Racks (40 disks each) | 650,000 / 40 = **16,250 racks** |

Each object is split into 13 ~1 MB blocks (10 data + 3 parity), one block placed on a different rack.

### Durability (target: P(loss) < 10⁻¹¹ /object/yr)

**Rebuild window.** A failed disk holds up to 20 TB. Reconstructing it is write-bound at 200 MB/s:
20×10¹² B ÷ 200×10⁶ B/s = 100,000 s ≈ **28 h**. So any block on a failed disk is unrecoverable for up to ~28 h.

**Disk/rack failures (dominant term).** λ = 1.5%/yr per disk. With (10,3) the object is lost only if ≥ 4 of its 13 blocks are simultaneously down:

P ≈ C(13,4)·(λ·T)⁴ = 715·(0.015 × 3.18×10⁻³)⁴ = 715·(4.77×10⁻⁵)⁴ ≈ **3.7×10⁻¹⁵**

This is ~4 orders of magnitude below 10⁻¹¹. ✓

- *Why not (10,2)?* C(12,3)·(λ·T)³ = 220·(4.77×10⁻⁵)³ ≈ **2.4×10⁻¹¹ > 10⁻¹¹** — insufficient. The 28 h rebuild window is what forces the extra parity block.
- *Read errors (1 per 10¹⁵ bits):* for a 100 GB object, P(block has a bad bit) = 6.15×10¹⁰/10¹⁵ = 6.15×10⁻⁵, so P(≥4 bad blocks) = C(13,4)·(6.15×10⁻⁵)⁴ ≈ **1×10⁻¹⁴**. Smaller objects are even safer; scrubbing keeps it lower.
- *Rack loss:* 1 block/rack ⇒ 1 rack down = 1 block lost = recoverable. The residual risk is the ≥4-simultaneous-block case above (~10⁻¹⁵).

**Total P(loss) ≲ 10⁻¹⁴ /object/yr**, comfortably meeting the 11-nines target.

### Rebuild and failure handling
- **Detection:** disk failure via IOM read/write errors, SMART, or failed reads.
- **Rebuild:** for each affected stripe, read the surviving blocks (any 10 of the other 12), solve for the missing block, and write it to a replacement disk in a **different rack** to preserve the one-block-per-rack invariant. Rebuilds are throttled and round-robined so healthy disks aren't saturated; a full 20 TB disk fills at ~200 MB/s over ~28 h.
- **Single disk failure:** rebuild the object's block as described.
- **Single rack failure:** exactly one of the object's blocks is gone; reconstruct it onto a disk in another rack. Full redundancy restored.
- **Two rack failures:** two blocks lost, 11 remain (≥10) → still recoverable; rebuild both.
- **Read error / bit rot:** detected on read; reconstruct the bad block from parity and write it back; schedule a scrub.
- **Periodic scrubbing:** read and verify all blocks on a schedule; reconstruct and rewrite any block with an unrecoverable read error. This catches bit rot before it accumulates to ≥4 bad blocks.
- **Replacement-disk failure:** if the new disk fails mid-rebuild, retry on another disk; the object stays in its degraded (11-block) state until then.
- **Severe failure (≥4 racks / ≥4 blocks):** data is unrecoverable — this is the accepted residual loss (~10⁻¹⁵/object/yr), far below the 10⁻¹¹ requirement.

**Bottom line:** (10,3) EC, 1 block per rack → **650,000 disks across 16,250 racks**, ~30% overhead, ~10⁻¹⁴ annual per-object loss probability, with rebuilds write-bound at 200 MB/s (~28 h for a full disk) and failure handling that absorbs up to two full rack losses.
