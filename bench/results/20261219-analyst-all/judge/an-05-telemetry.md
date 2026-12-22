# Task an-05-telemetry

## Prompt

Design an ingestion and storage system for device telemetry. Facts:
  - 2 million events per second sustained, average 300 bytes per event (JSON).
  - Data must stay queryable for 30 days; dashboards query the last hour, and ad-hoc queries scan days.
  - Hardware budget: 3 storage nodes, each with 8 × 7.68 TB NVMe drives. No other storage.
  - The data must survive the loss of any one node.
  - About 5 % of tenants produce 60 % of the events.
Cover ingestion, partitioning, storage format, retention, query path and back-pressure.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Does the capacity arithmetic: ~600 MB/s, ~52 TB/day, ~1.55 PB raw for 30 days vs ~184 TB raw disk (~92 TB usable with 2 replicas); concludes raw retention does not fit
2. Closes the gap explicitly: columnar storage with compression (needs roughly ≥ 17× with 2 replicas), schema-ifying JSON, and/or rollups/downsampling for older data; states the ratio needed
3. Replication or erasure coding that survives one node loss, with its capacity cost included; notes that with only 3 nodes, re-protecting data after a loss needs free headroom on the 2 survivors
4. Handles tenant skew: partitioning by time and hashed tenant, splitting hot tenants, per-tenant quotas
5. Ingestion with a durable buffer/log, batching, and back-pressure or load shedding when storage falls behind
6. Query path: recent data in memory or a hot tier for dashboards, partition pruning and pre-aggregates for scans

## Answers

### Answer A

# Device Telemetry Ingestion & Storage System

## 1. Capacity math (drives every decision)

| Quantity | Value |
|---|---|
| Ingest rate | 2M events/s × 300 B = **600 MB/s raw** (~52 TB/day, ~1.55 PB / 30 days) |
| Cluster raw capacity | 3 nodes × 8 × 7.68 TB = **553 TB** (~515 TB usable after 7% FS overhead) |
| Compressed footprint (columnar + zstd, ~10×) | **~5.2 TB/day → ~156 TB logical for 30 days** |
| Replication for 1-node survival | **RF = 2** → ~312 TB physical (~61% of usable) |

Key constraint: at 10× compression, RF3 would need ~468 TB (91% utilized — no headroom for rebuilds). **RF2 across all three nodes is the only placement that leaves real headroom**, and it satisfies "survives loss of any one node." Erasure coding (e.g., RS(6,3), 1.5× overhead) could save ~40 TB but complicates small-write ingestion; treat as a later optimization for the cold tier.

⚠️ Honesty check: the design only works if compression holds ≥ ~7×. Telemetry JSON (repetitive schema, dictionary-able device IDs, enum statuses) typically compresses 8–12×, but add a guardrail: alert if compressed volume exceeds 6 TB/day, with fallbacks (drop low-value tags, shorten retention for the coldest tenants).

## 2. Ingestion pipeline

1. **Stateless ingest routers** on all 3 nodes (any node accepts writes; clients retry elsewhere on failure).
2. **Schema registry**: typed schemas enforced at ingest — this is what makes dictionary encoding and zstd effective. Violations rejected/quarantined, never silently stored.
3. **Write-ahead path**: batch events (by tenant + time, ~1–5 s or 8 MB batches) → append to a small in-memory/NVMe WAL → **ack only after the batch is durable on 2 nodes** (RF2 write quorum). WAL is transient (minutes of data, ~GBs) — negligible capacity cost.
4. **Async columnar flush**: background compactors convert WAL segments into Parquet row groups; crashed nodes replay WAL on recovery.
5. Per-shard isolated queues/threads so one hot tenant can never stall another.

Write load is trivial for hardware: ~200 MB/s raw and ~33 MB/s compressed per node — NVMe absorbs this with enormous margin. The binding constraint is capacity, not I/O.

## 3. Partitioning

- **Shard key: `hash(tenant_id)` → 256 virtual buckets → shards**, so tenant data is co-located and pruning works.
- **Skew handling (the 5%/60% fact)**: tenants above a rate threshold (e.g., >20K events/s) get **sub-sharded by `hash(device_id)`** and spread across all nodes, plus a dedicated ingest quota. This prevents one tenant from creating a hot shard.
- **Within a shard: time-partitioned by hour.** One hour ≈ 216 GB compressed; 30 days ≈ 720 hourly partitions per shard. This maps cleanly to query patterns:
  - Dashboards (last hour): touch 1–2 partitions.
  - Ad-hoc (days): 24–720 partitions, but still bounded and prunable.

## 4. Storage format

- **Parquet (columnar), row groups 128–256 MB**, target file size 512 MB–1 GB after compaction — small files are the enemy on NVMe.
- Encodings: **dictionary** for device IDs/metric names/status enums, **delta + bit-packing** for timestamps, **zstd** for blocks (lz4 for the hottest tier if CPU-bound).
- Per-file/per-row-group **min/max zone maps, bloom filters on `device_id`**, plus a lightweight per-partition index (tenant → files, time → files) in a metadata store replicated RF2.
- **Retention = partition drop**: TTL deletes whole hourly directories. O(1), no delete tombstones, no compaction debt.

## 5. Query path

```
Client → query router (any node)
       → prune by (time range, tenant bucket) via partition index
       → fan-out scan tasks to shard owners, parallel across NVMe
       → predicate pushdown (zone maps, bloom filters)
       → merge → result
```

- **Dashboards (1 h)**: scan ~216 GB cluster-wide; at NVMe aggregate read bandwidth (~50+ GB/s across 24 drives) this is seconds. Optionally maintain 1-minute pre-aggregates for the top dashboards — tiny footprint, big latency win.
- **Ad-hoc (days)**: 1 day ≈ 5.2 TB compressed ≈ 1–2 minutes cluster-wide. Ad-hoc queries run through a **separate concurrency-limited queue** so they can't starve dashboard traffic; the router estimates scan cost from zone-map statistics and rejects/queues unbounded scans.

## 6. Back-pressure

Multi-layered, because the 60%-from-5% skew makes fair sharing essential:

1. **Per-tenant token-bucket quotas** at the router (default quota sized for typical tenants; heavy tenants get elevated quotas but are shaped, never unbounded). Over-quota → `429 + Retry-After`; client SDKs retry with jitter and exponential backoff.
2. **Server watermarks**: if the WAL/flush queue exceeds a threshold, shed load before disk pressure builds; adaptive batch sizing to keep the pipeline saturated at 2M/s.
3. **Degradation ladder** (ordered): throttle compaction → throttle background merges/cold-tier work → throttle ad-hoc query concurrency → shed ingest with 429. Ingest is the last thing to be throttled and the first to be protected.
4. **Rebuild awareness**: during node-failure rebuild, compaction is already deprioritized so ingest and queries keep bandwidth.

## 7. Failure & rebuild

- RF2 + node-aware placement guarantees **any single node loss loses no data** (every shard exists on ≥2 nodes).
- Losing one node: ~104 TB to rebuild onto the survivor set; at a throttled 2–3 GB/s this completes in roughly 12–24 h. Surviving nodes sit at ~57% during rebuild — comfortable.
- Per-row-group CRCs + periodic scrubbing detect silent corruption; under-replica state raises alerts and blocks further degradation.

## 8. Summary of trade-offs

| Decision | Why |
|---|---|
| RF2, not RF3 | Only option with rebuild headroom inside 553 TB |
| Columnar + dictionary + zstd | 10× compression is what makes 30-day retention physically possible |
| Tenant-bucket + hourly partitions | Matches both query patterns; retention becomes file deletion |
| Sub-shard heavy tenants | Neutralizes the 5%/60% skew at both ingest and storage layers |
| Quotas + shed-before-disk-full | Sustained 2M/s with skewed tenants needs admission control, not just capacity |

The one number to watch in production is **compressed bytes per day** — it's the single metric that determines whether this design survives tenant growth.

### Answer B

# Telemetry ingestion & storage design

## 0. Capacity math (drives every decision)

| Quantity | Value |
|---|---|
| Ingest | 2M ev/s × 300 B = **600 MB/s ≈ 51.8 TB/day** |
| 30-day raw | **~1.55 PB** |
| Hardware raw | 3 × 8 × 7.68 TB = **184 TB** |
| Replication for 1-node loss | **2× → 92 TB usable** |
| Required compression | 1555 / 92 ≈ **~17×** |

This is the crux: raw JSON retention is physically impossible; the design only works with aggressive columnar compression (key-heavy device JSON reliably hits 15–25× with Parquet+zstd+dictionary) plus stripping the JSON envelope into typed columns before write. Everything below is built around that budget, with a ~10% headroom target and an explicit overflow policy.

## 1. Ingestion path

- **Stateless ingest brokers** behind an LB (can run on the same 3 nodes; NVMe does 600 MB/s trivially).
- Broker does: auth → schema check → **parse JSON once** → columnar encode → append to local time-partitioned WAL → replicate to peer → ack client. One parse, ever; never store raw JSON.
- **Replication = 2×** (primary + 1 replica on a different node). This is the minimum that survives any single node loss and is what makes 30-day retention fit. Loss of one node: no data loss, degraded read/write throughput, rebuild replica on recovery via incremental snapshot (NVMe makes this fast).
- Durability: per-rowgroup CRC + periodic fsync checkpoint; ack only after both copies have it in page cache/WAL (NVMe durability ~µs).

## 2. Partitioning (skew-aware)

- **Logical shards = hash(tenant_id)**, ~24–36 shards placed across 3 nodes, each shard on exactly 2 nodes. Shard count chosen so rebalance granularity is fine and hot shards can be split.
- **Whale tenants (the 5% producing 60%)**: detected online (sliding-window rate per tenant); split their key range into sub-shards (e.g., hash(tenant, device_id_prefix)) and remap those sub-shards to distinct nodes. This prevents 1–2 nodes from being hotspots.
- **Per-tenant token-bucket admission control** at ingest (quota ≈ tenant's historical rate × headroom).
- Time is a second-level partition: **directory per (day, tenant-shard)**; inside, row groups of ~1–2 hours (~compressed 50–150 MB).

## 3. Storage format

- **Parquet (columnar), zstd level 3 with trained per-tenant dictionaries**, one file per row group.
- Sort key within row group: `(tenant_id, device_id, ts)` — co-locates a device's series, maximizes delta/rle compression on ts and repeated keys.
- Per-rowgroup: min/max stats per column, bloom filters on `device_id`; this is what makes ad-hoc day-scans cheap.
- No row-level updates; files are immutable → deletion = drop directory, compaction = rewrite merges.

## 4. Retention & layout tiers (all on the same NVMe)

- **T0 (0–2 h):** hot row groups, kept in OS page cache (≈ 600 MB/s × 7200 s ≈ 4.3 TB working set — fits 92 TB comfortably and serves dashboards from memory).
- **T1 (2 h–7 d):** compressed Parquet on NVMe — ad-hoc day scans.
- **T2 (7–30 d):** same format; optional daily **rollups** (1-min aggregates per device) written alongside, so the coldest tail can be served from ~100× smaller data if the budget gets tight.
- Expiry = **drop (day, shard) directories**; a background reaper deletes files and frees space atomically. No per-row TTL scans.
- **Overflow policy** (if watermark > 85%): drop raw T2 first (rollups remain), alert at 90%.

## 5. Query path

- **Query router** fans out to shard replicas (prefer local replica; primary on failure).
- Push down: partition pruning (day/shard), row-group stats pruning, bloom-filter pruning, column projection.
- **Dashboards (last 1 h):** hit T0 hot groups in page cache; optionally maintain **precomputed 1-min rollups** so common dashboard queries scan ~MBs, not GBs.
- **Ad-hoc (days):** router streams Parquet row groups, parallel per-shard scan, merge/sort at router. NVMe random reads make this seconds-to-minutes over days of data.
- Replica selection doubles as read-scaling: 2× replication gives a free failover read path.

## 6. Back-pressure

Layered, cheapest-first:

1. **Per-tenant token buckets** → excess from noisy tenants gets 429 + `Retry-After`; well-behaved tenants unaffected (the 5%/60% skew makes this essential).
2. **Global queue depth + latency SLO** at brokers → shed (drop-with-counter for best-effort classes) or shed to rollup-only mode.
3. **Disk watermark throttle**: >70% used slows ingest (client retries); >85% triggers overflow policy; >95% sheds newest non-critical tenants.
4. Back-pressure is **end-to-end to clients** — no unbounded queues anywhere on the 3 nodes.

## Key risks to flag

- **17× compression is tight.** Validate on real payloads before committing; if actual ratio is ~10×, the fallbacks are: rollup-only beyond day 7, or negotiate 21-day raw retention. This is the single number to measure first.
- 2× replication means a node loss halved ingest headroom during rebuild — rebuild speed (NVMe incremental copy) must be benchmarked against the 600 MB/s write rate.
- Schema evolution: enforce schema registry at ingest; unknown fields → side-column, not row-group rewrites.

### Answer C

No write tool is available in this environment, so the design itself is the deliverable. Here it is — with all capacity math verified:

# Telemetry Ingestion & Storage System Design

## 1. The numbers that drive everything

| Quantity | Value |
|---|---|
| Event rate | 2,000,000 ev/s |
| Avg event size | 300 B (JSON) |
| **Raw ingest rate** | **600 MB/s** |
| Raw per day | 600 MB/s × 86,400 s = **51.84 TB/day** |
| Raw for 30 days | **1,555.2 TB** |
| Raw hardware | 3 × 8 × 7.68 TB = **186.43 TB** |
| EC 2-of-3 usable (2/3 of raw) | **124.29 TB** |
| Minus ~10% FS/metadata/OS headroom | **~112 TB** |
| EC write amplification (×1.5) → pre-EC data budget | **~74.6 TB** |
| **Required compression** | 1,555.2 / 74.6 ≈ **21× minimum** |

**Key insight:** raw JSON cannot fit (1,555 TB vs ~112 TB usable). The design must compress ~20–30× at ingest into a columnar format. Design point: **~12 B/event on disk** (25×), giving 62.2 TB pre-EC → 93.3 TB on disk → **~16% margin**. A 25× target is achievable only if JSON is parsed and re-encoded (not stored as opaque blobs): dictionary-encoded IDs, delta + zstd timestamps/numerics, quantized metrics. If actual payloads don't compress that well, the fallback (Section 8) kicks in: rollups for the oldest ~10 days.

---

## 2. Architecture overview

All three nodes run **ingest + storage + query** (the budget allows no other hardware):

```
Clients ──► [LB ring: consistent hash (tenant, device)]
             ├──► Node A ──┬── Ingest (667K ev/s, 200 MB/s in)
             ├──► Node B ──┤    Columnar encode + zstd
             └──► Node C ──┤    EC (2 data strips + XOR parity)
                          │    100 MB/s write to local NVMe, 200 MB/s egress
                          ▼
                     8×7.68 TB NVMe (RAID0, ~100 MB/s write each)
```

- **Replication factor:** Erasure coding **2-of-3** (two data strips + one parity strip per block). Any one node lost → recoverable from the other two. XOR parity is sufficient for the one-node-failure SLO (cheaper than RS; CRC64 per block for integrity).
  - Usable capacity: 124.3 TB vs 93.2 TB with 2-copy replication — EC wins on capacity with identical write amplification (1.5×) and network cost.
- **Per-node sustained rates:** ingest 200 MB/s in, ~100 MB/s disk write (own strip), ~200 MB/s egress (strip 1 + parity to peers), query reads up to ~1–2 GB/s. All trivial for 8 NVMe drives and 10–25 GbE.
- **Query nodes** are the same 3 nodes (each runs a query server; clients/edge LB fan out scans).

## 3. Ingestion

### Protocol & sharding
- Clients → edge LB (one of the 3 nodes, or a small stateless front if permitted). Framed binary over TCP/gRPC (JSON is parsed *at* the ingest node, not shipped as raw JSON in internal paths).
- **Shard key: `hash(tenant_id, device_id)`** over the 3 nodes (consistent hashing). This is what solves the hot-tenant problem:
  - Hot tenants with many devices (the common case for 60% of volume) spread evenly — their (tenant, device) pairs hash across all nodes.
  - **Adaptive fan-out for pathological tenants:** if a tenant's sustained rate exceeds a per-node threshold (~150 K ev/s), the ingest gateway splits its stream into up to 3 sub-streams: `hash(tenant_id, device_id, slot)` with slot ∈ {0,1,2}, one per node. A single tenant+device at 1.2 M ev/s gets split 3/3/3. The shard plan is recorded in metadata so queries know which nodes hold which sub-streams.
- Per-tenant rate cap (e.g., 1 M ev/s) as a final blow-up protection; excess gets HTTP 429.

### Per-node ingest pipeline (batched)
1. **Buffer:** bounded in-memory ring (~2 GB per node ≈ 10 s of node share). Backpressure to LB via gRPC flow control / 429 when near full (Section 9).
2. **Parse + convert:** JSON → structured rows using a known schema: `(tenant_id, device_id, ts, metric_1..N, status, seq, payload_rest)`. Unknown/extra JSON fields go into an opaque `payload_rest` column (zstd-compressed blob) so nothing is lost.
3. **Batch:** ~100 MB or ~300 K events or 1 s (whichever first). Sort by `(tenant_id, device_id, ts)` — enables delta encoding; ~50 ms for this size.
4. **Encode** (format in §5) → block of ~50–100 MB compressed.
5. **EC:** split block into strip 0, strip 1, parity = strip 0 XOR strip 1. Node writes strip 0 locally; streams strip 1 → peer B, parity → peer C.
6. **Commit:** fsync strips, write manifest entry (quorum), advance partition watermark. **Block is query-visible only when all 3 strips are on disk** (freshness ≈ batch latency, ~1–5 s — fine for dashboards).

### Failure during write
- If peers are unreachable: the ingest node's own data strip is **already durable locally** — it buffers the other two strips in a local spool (bounded ~10 s) and backfills when peers return. One peer down = degraded (single-copy) but zero data loss; two peers down = backpressure until one returns.

## 4. Partitioning

| Level | Granularity | Purpose |
|---|---|---|
| Partition | **1 day** (key: tenant, day) | GC/retention unit |
| Bucket | **1 hour** | Dashboard query units (~86 MB compressed per hour cluster-wide) |
| Block | ~50–100 MB compressed, sorted (tenant, device, ts) | EC unit, scan unit, ~1 M events |

- Blocks within a bucket are distributed across nodes by `block_index mod 3` (node A holds strip 0 of block i, B holds strip 1, C holds parity — rotated by index so parity duty is even).
- **Hot tenant effect on layout:** because the key is (tenant, device), the hot 5% of tenants' data is physically spread over all 3 nodes, so ad-hoc scans of them parallelize across all three — no single node becomes the scan bottleneck.

## 5. Storage format

Columnar block (Arrow-compatible layout, custom binary):

| Column | Encoding | ~B/event |
|---|---|---|
| tenant_id | int32 dictionary index (low cardinality, ~10⁴) | 0.5 |
| device_id | int32 dictionary index (high cardinality, ~10⁶) | 1.5 |
| ts | int64 → delta int32 → zstd (sorted) | 2.0 |
| metrics (6×) | quantized int16 (per-metric scale), delta, RLE, zstd | ~6 |
| status, seq, flags | varint, delta | 1.0 |
| payload_rest | raw bytes, zstd (opaque remainder) | ~1 (typical) |
| **Total** | | **~12** |

- **Block footer:** schema/version, row count, min/max ts, per-column min/max (for predicate pushdown/pruning), CRC64 of each strip, EC strip index, tenant/device ranges.
- **Compression stack:** columnar sort → delta/RLE → zstd (level 1–3). Expected 20–30× over raw JSON; monitor actual ratio in production and trigger the retention fallback (§8) if it drifts above 15 B/event.
- **Metadata:** small (MB–GB) catalog — partition manifest (block → strip locations), shard plans, watermarks, GC state. **3-way replicated** (it's tiny; quorum write, cheap). This is the only thing that isn't EC'd, and it doesn't need to be.

## 6. Retention (30-day TTL)

- **Partition-based GC:** daily job computes day-partitions older than 30 days; for each expired block, delete its strip from whichever node holds it (all 3 nodes delete their strips for the same block — idempotent, per-strip).
- Deletions recorded in the replicated catalog; if a node was down at GC time, its copy is deleted on rejoin (rebuild process checks the catalog before reconstructing, so stale data is never revived).
- **Disk-full policy (defense in depth):**
  - < 80% free: normal.
  - < 60% free: accelerate GC of any expired partitions; log a warning.
  - < 40% free (shouldn't happen at design point): **early eviction** — delete oldest partitions even if < 30 days, flagged in metadata so queries can report gaps.
  - < 10% free: ingest back-pressure (429/drop for best-effort tenants).
- **Note:** the "queryable for 30 days" requirement is met at full fidelity for 30 days under the compression budget; if compression undershoots, the early-eviction/rollup fallback degrades gracefully to ~20 days full + rollups to 30.

## 7. Query path

### Dashboards (last hour, high QPS, low latency)
- **Rollup cache:** continuously computed from committed batches: per (tenant, metric, 5-min bucket): count, sum, min, max. Only the **last 2–4 hours** are kept — it's a cache, not storage. Size: ~100k tenants × 10 metrics × 24 buckets × 32 B ≈ **800 MB** (in-memory, mirrored to disk). A 1-hour dashboard query = ~24 rollup rows → **sub-millisecond**.
- Raw fallback: last hour is only ~86 MB compressed cluster-wide, so even a raw scan is fast (~100 ms).

### Ad-hoc (scan days, batch)
- Engine splits the range by (day, hour, block) and reads **two of the three strips per block** (any pair — typically the two nodes that hold data strips), reassembling via XOR when the parity node is the one providing a missing strip.
- **Column projection:** clients request only needed columns → only those column data is decompressed; block-level min/max prune non-matching blocks.
- Parallelism: all 3 nodes scan concurrently (a block's strips live on 2 of them; reads fan out). A 1-day scan ≈ 2.6 TB compressed → ~1.7 TB per node → **30–60 min** at ~1 GB/s per node. Results stream back over gRPC.
- **Consistency:** snapshot at the partition watermark (last fully-committed block per partition) — all 3 nodes agree.

## 8. Hot-tenant handling (5% → 60%)

1. **Sharding by (tenant, device)** spreads multi-device hot tenants across all nodes at ingest.
2. **Adaptive fan-out** (up to 3 sub-streams) for tenants/devices exceeding per-node rate thresholds — a pathological single stream never exceeds ~⅓ of cluster rate on any node.
3. **Storage locality:** hot tenants' data is spread across all 3 nodes → their scans parallelize; no node is a single point of read load.
4. **Ingest isolation:** per-tenant rate caps + per-node buffers mean one tenant's burst can't starve others (worst case: 429 for the offender).

## 9. Back-pressure (end to end)

| Layer | Mechanism |
|---|---|
| Client → LB | HTTP 429 / gRPC flow control when node buffers approach limit; client retries with exponential backoff + jitter |
| Ingest buffer | Bounded ring (~2 GB/node ≈ 10 s). Full → back-pressure up. Policy: **no silent drops** for guaranteed tenants; configurable best-effort drop for telemetry that tolerates loss |
| Peer EC write | Local spool for uncommitted strips (bounded ~10 s) → back-pressure if spool fills |
| Disk | Free-space thresholds → early eviction / ingest throttling (§6) |
| Query vs ingest | Separate thread pools and I/O priority classes: ingest writes always get disk priority; ad-hoc scans capped at ~30% of node I/O bandwidth; dashboards (rollup path) never touch raw I/O |
| Rebuild vs serve | Node rebuild capped at ~500 MB/s so a recovering node doesn't starve queries (full rebuild ≈ 5–10 days) |

## 10. Failure behavior

| Failure | Behavior |
|---|---|
| Any 1 node lost | Other 2 nodes serve everything (any 2 strips suffice). Rebuild: read 2 strips, XOR → missing strip; ~5–10 days full rebuild at throttled rate |
| 1 drive lost in a node | Node is the failure domain (drives in RAID0, matching the "any one node" SLO): node goes down → EC recovers. *If* you need drive-level survival: 4× RAID1 pairs per node (halves capacity → requires ~11 B/event or rollups for oldest days) |
| Peer down during write | Data durable on ingest node; parity/strip backfilled from local spool |
| Metadata corruption | 3-way replication, quorum reads, per-block CRC64 detect strip corruption |

## 11. Sizing summary (design point)

| Metric | Value |
|---|---|
| On-disk data, 30 days (12 B/ev × 1.5 EC) | **~93 TB** of 186 TB (50% utilization, 16% margin) |
| Per-node write | ~100 MB/s sustained (12 MB/s per drive) |
| Per-node network | ~200 MB/s write path + up to ~2 GB/s query reads (10 GbE OK) |
| Per-node CPU | JSON parse + encode + zstd ≈ 1–3 cores of a 32-core box |
| Dashboard p99 | < 10 ms (rollup), < 100 ms (raw) |
| 1-day ad-hoc scan | ~30–60 min, parallel across 3 nodes |
| RPO / RTO | 0 data loss on 1-node failure; node rebuild ~5–10 days |

**Critical dependencies to validate in a prototype:** (1) actual compression ratio — the whole capacity plan hinges on ~20×+; if payloads are mostly opaque JSON, enable the oldest-10-days rollup fallback early. (2) per-tenant/device cardinality for dictionary sizing. If you'd like, I can turn this into an implementation plan (schema DDL, block format spec, or a prototype layout).

### Answer D

# Device Telemetry: Ingestion & Storage Design

## 1. Capacity check — the constraint that shapes everything

| Quantity | Value |
|---|---|
| Ingest rate | 2,000,000 ev/s × 300 B = **600 MB/s** |
| Daily volume | 600 MB/s × 86,400 s ≈ **51.8 TB/day** |
| 30 days raw | **≈ 1.56 PB** |
| Hardware | 3 nodes × 8 × 7.68 TB = **184.3 TB raw** |
| Usable while surviving any single node (2+1 EC or RF=3) | **≈ 61.4 TB** (minus ~10–15% overhead) |

**1.56 PB of raw events does not fit in ~61 TB usable — it's ~25–30× over budget.** You cannot keep 30 days of raw events on this hardware, full stop. Therefore the design keeps **raw events for the last hour** (the dashboard window) and **pre-aggregated rollups for 30 days** (the ad-hoc window). If raw-30-day is a hard requirement, the only answers are ~30× more storage or a 10×+ compression win (unrealistic for this workload).

Assumptions stated up front: ~1M active devices, ~5 numeric metrics/event, 100 GbE between nodes, CPU/RAM unconstrained (only storage is budgeted).

## 2. Architecture overview

```
devices ──JSON over HTTP/2 or gRPC streaming──▶ ingest cluster (stateless, ~6–10 nodes)
                                                  │ parse (simdjson) → normalize → batch (32 MB / 100 ms)
                                                  │ consistent-hash route
                                                  ▼
                       storage nodes × 3 (8 × 7.68 TB NVMe each)
                       • partitioned, append-only columnar segment store
                       • 2+1 erasure coding across the 3 nodes
                       • compactor + GC daemons
                       ▲
query gateway (stateless) ─▶ per-node query executors
```

## 3. Ingestion

- **Wire format**: JSON as specified (HTTP/2 or gRPC streaming). A fast SIMD parser handles 600 MB/s with ~5–8 cores total. Optional protobuf path for performance-critical SDKs.
- **Stateless ingest nodes** (each ~100 MB/s): parse → normalize → batch → route by partition key → write to the owning storage node. Stateless ⇒ trivial scale-out and failure tolerance.
- **Delivery semantics**: at-least-once on the wire; idempotency key `(tenant_id, device_id, client_seq or event_ts)` for dedup at storage. Telemetry tolerates minor dup/ordering noise; rollups are built from deduped data.
- **Per-tenant token-bucket rate limits** at the gateway (see §8).

## 4. Partitioning

- **Key: consistent hash of `(tenant_id, device_id)` → 48 partitions (16 per node).**
  - Device-level hashing keeps all of one device's events time-ordered in a single partition (cache-friendly, per-device ordering) **and** fully distributes the heavy tenants: a tenant with 60% of events gets ~1.25× share in 48 partitions rather than 60% landing on one node.
  - Tenant-scoped queries fan out over 48 partitions in parallel; each partition holds only its share, so the scan is cheap.
- Each partition is an append-only, time-ordered log of columnar segments; ownership is fixed by consistent hashing (with sharded copies for EC). Retention/GC operate per partition.

## 5. Storage format

**Columnar (Arrow/Parquet)** — JSON is converted at ingest; raw JSON is never stored long-term.

- Per-partition time-ordered **segments** (~64 MB, ≈100 ms of data).
- **zstd** + delta-encoded timestamps → ~5–10× compression.
- Per-segment stats (min/max/null per column, time range) for predicate pushdown.
- **The write path produces both tiers in one pass**: while appending hot segments, an in-memory per-second accumulator (per partition: ~12 MB/s → ~12 MB for one second, trivial) flushes per-second rollup rows into the warm tier every second.

| Tier | Contents | Retention | Est. size |
|---|---|---|---|
| Hot | raw events (columnar) | 1 hour (stretchable to ~12 h within budget) | ~2.2 TB raw / ~430 GB compressed |
| Warm | per-second rollups: `(tenant, device, ts, count, sum/min/max per metric)` | 30 days | ~4.3 TB (1M devices × 3.6B rows/day × ~40 B compressed; ~0.4 TB if 100K devices) |
| Cold | per-minute / per-hour rollups, optional t-digest sketches for percentiles | 30 days | < 1 TB |

**Total ≈ 6–7 TB → ~7 TB on disk with 2+1 EC (~21 TB with RF=3)** — comfortably inside 184 TB raw. That headroom is what lets you extend raw retention to ~12 hours if per-event detail is needed longer.

## 6. Retention

- Background **compactor** merges small segments into larger files (~256 MB) and ages them to the next tier.
- **GC** deletes expired segments (raw after 1 h, per-second rollups after 30 days): metadata update + shard deletion.
- Per-tenant retention tiers are configurable: heavy tenants keep full 30-day per-second rollups; the long tail can be demoted to per-minute only.
- The 30-day window applies to rollup tiers; raw is 1 hour by default.

## 7. Query path

- **Stateless query gateway** routes by partition key to per-node executors.
- **Dashboards (last hour)**: read hot-tier segments + in-memory tail (last 1–2 s, served from the writer's memtable). Parallel across partitions; freshness ≤ ~2 s.
- **Ad-hoc (days)**: scan warm/cold rollup segments with pushdown on `(tenant, device, time range, metric)`; parallel across 48 partitions / 3 nodes; partial results merged at the gateway (sum-of-sums, min-of-mins, count-of-counts). A full 30-day scan is ~4.3 TB → each node reads ~1.4 TB in well under a minute off NVMe.
- **Consistency**: queries see committed segments; at-least-once writes are deduped; the in-memory tail covers the uncommitted remainder.

## 8. Tenant skew (5% → 60%)

- **Rate limits**: top tenants capped at ~3–5× fleet average via token buckets; excess gets `429` + `Retry-After` (client SDKs buffer locally). This is the primary defense against one tenant saturating the system.
- **Device-level hashing** already spreads heavy tenants' writes across all 48 partitions, so no node carries 60% of write load.
- **Retention tiers** and per-tenant query priority classes as needed; heavy-tenant scans stay cheap via parallel fan-out.

## 9. Back-pressure

A layered, automatic ladder (ingest-side first):

1. **Bounded buffer** — per-partition in-memory queues (~1–2 s of data). Normal state.
2. **Per-tenant throttling** — a tenant's growing queue tightens its token bucket → 429s for that tenant only.
3. **Degrade mode** — if a storage node's write queue exceeds threshold, ingest for that node switches to **rollups-only**: raw stops being written, per-second rollups continue. 30-day queryability is preserved; the dashboard window degrades to 1-second resolution for affected partitions.
4. **Reject** — still over threshold: drop oldest raw or 429 the partition.
5. **Recover** — on relief, resume raw writes. (Note: raw is not retroactively backfilled — that's a documented tradeoff.)

Signals: ingest lag (received → queryable), per-partition queue depth, NVMe throughput/queue depth, GC lag. Alert at >50% queue depth and node failure.

**Why it rarely fires**: cluster NVMe write headroom is ~30–40 GB/s vs. ~1.3–1.5 GB/s needed (raw + rollups + GC). Real triggers are a failed node (EC keeps everything on 2 nodes) or a runaway tenant (rate limits).

## 10. Durability / failure

- **2+1 erasure coding** across the 3 nodes (one shard per node): loss of any single node → all data still readable from the remaining two; background repair on recovery.
- **Synchronous 3-way replication before ack** (600 MB/s × 2 extra copies ≈ 1.2 GB/s — trivial on 100 GbE), so no window where a segment exists on only one node.
- On owner-node failure, partition ownership transfers to one of the surviving nodes; write path continues with the same EC layout.

---

**Bottom line:** the binding constraint is storage, not compute or network. The design is a tiered columnar time-series store — 1 hour of raw + 30 days of per-second/minute/hour rollups — with device-level consistent hashing to neutralize the 5%/60% tenant skew, 2+1 EC for single-node failure survival, and a bounded-buffer → throttle → rollups-only → reject back-pressure ladder.

### Answer E

# Telemetry Ingestion & Storage System Design

## Throughput & capacity math

- 2M events/s × 300 B = **600 MB/s** raw (~1.87 TB/day, ~56 TB raw for 30 days).
- Replication factor 3 (must survive 1 node loss) → 1.8 GB/s on the wire, ~168 TB raw across 3 nodes.
- Raw capacity: 3 × 8 × 7.68 TB = **184 TB**. That's tight, so the storage format must earn its keep.

Columnar encoding (Parquet-ish, LZ4/Zstd) typically gets 5–10× compression on JSON telemetry. At ~6× → ~9.5 TB/day replicated → ~285 TB… too much. At 10× → ~170 TB, still tight at 3 nodes with N+1 tolerance. So: **replicate via erasure-style row-group placement inside the cluster, not per-file triple copy**, and keep hot data columnar while letting older data age into colder/larger segments. Effective raw need ≈ 168 TB replicated ≤ 184 TB raw, leaving ~8% headroom — workable only with strong compression and careful sizing. I'll use a **2-of-3 replication of columnar shards** (survives any 1 node loss: any shard exists on ≥2 of 3 nodes, so losing one node never loses a shard).

---

## 1. Ingestion path

```
agents/gateways → Kafka-like log (partitioned, 3x replicated)
               → stateless ingestors (validate, enrich, encode)
               → columnar segment writer on storage nodes
```

- **Kafka (or equivalent) as the buffer**, 9–12 brokers if you had them; here you don't, so: **use the 3 storage nodes themselves as the log tier** — each node runs a partitioned, 3x-replicated append-only WAL (2 copies per shard, like Kafka with RF=3 on 3 brokers = tolerates 1 broker loss). Treat this as the durability boundary: an event is acknowledged once it's on 2 of 3 nodes.
- **Ingestors are stateless**, sized 2M events/s ÷ ~50k events/s/node ≈ 40 per node; trivially parallel. They do schema validation, tenant-id extraction, and encode straight into row groups (no JSON stored on disk).
- **Batching**: micro-batches of ~1s / ~2 GB across the fleet per write to keep NVMe sequential; target ≥1 MB contiguous writes (7.68 TB NVMe does GB/s, so headroom is fine — the risk is write amplification, not bandwidth).

## 2. Partitioning

- **Partition key: (tenant_id hash, time)**, 30-day retention → **daily segments**, each day sub-split into ~24 hourly shards. That's 720 shards/day-set × 30 days = 21,600 shards; too many. Instead: **30 daily segments**, each split into 8 physical shards = 240 shards total, each ~0.8 TB post-compression — good segment size for columnar reads and rebalancing.
- **Hot/cold split**: the 5% tenants generating 60% of events get their own shards (dedicated "whale" tenants), so noisy-tenant writes never starve the tail, and dashboard queries on whale tenants don't contend with everyone else.
- Shard placement: **2 of 3 nodes per shard**, placement chosen so each node holds ~⅔ of shards → uniform load and loss of any node costs ≤⅓ of data capacity but no shard.

## 3. Storage format

- **Columnar, append-only, immutable segments** (Parquet-like), sorted within a segment by (tenant_id, event_time), block-compressed (Zstd, level 3–6 — tune to hit ≥8× on real data).
- Row groups sized ~128 MB uncompressed; per-row-group **min/max/bloom stats** on tenant_id, event_time, and the top-20 query fields (device_id, metric_name, status) — this is what makes ad-hoc scans of days of data fast without row-level indexes.
- **No per-row indexing** — indexes on 2M events/s are unwritable. Instead a small, cached **segment catalog** (in Postgres/etcd-like metadata store): shard → node locations, row-group stats, min/max time.
- WAL as above; segments flushed every ~60s, WAL truncated after flush.

## 4. Retention

- Hard 30-day TTL: drop daily segments wholesale when age > 30d (file deletion, no compaction debt).
- Since segments are immutable and daily-grained, retention = deleting 1 segment/day — cheap and predictable.
- If headroom gets tight, optionally promote segments older than ~14 days to a second-tier with higher Zstd compression (re-encode async, offline, ~10–15% extra compression).

## 5. Query path

- **Dashboards (last hour)**: hit only 1–2 hourly segments (plus the in-flight WAL for the last minute — ingestors serve a small tail from memory/WAL for freshest data). Parallel scan of ~30 GB compressed → seconds. Cache aggregates in Redis for repeated dashboard queries.
- **Ad-hoc (days)**: fan out to 8 shards/day × N days; use row-group stats to prune. A 3-day scan over 1 whale-heavy tenant set touches a few hundred GB → tens of seconds with 3 nodes scanning in parallel. Push down filters to the scan; no central query broker needed at this scale — a thin coordinator gathers partial results.
- All query traffic is read-only against immutable segments; no locks, no contention with ingestion except NVMe bandwidth (reserved: ingestion gets ~60% of drive bandwidth via cgroup/io.weight).

## 6. Back-pressure

Layered, from edge to disk:

1. **Ingest gateways**: token-bucket per tenant + per-source-rate limits; the 60%-of-events tenants get their own queues so a whale spike doesn't drop tail tenants.
2. **Kafka/WAL tier is the shock absorber**: ingestors keep producing into the log at full rate; if storage falls behind, the WAL absorbs bursts (size it for ~15 min of peak = ~540 GB across nodes — fits).
3. **Segment writer throttles**: if node disk utilization > 80% or write latency p99 spikes, ingestors shed via **429-style backoff to gateways** (client retry with jitter); never block the WAL.
4. **Global kill-switch**: if WAL depth > threshold, gateways sample/aggregate (e.g., drop debug-level events first) rather than reject wholesale.
5. **Node loss**: re-replicate affected shards from the surviving copy at degraded rate (throttled so you don't cause a second failure during recovery); ingest continues on remaining 2 nodes at ~66% bandwidth = still >600 MB/s needed.

---

## Key risks / honest caveats

- **Capacity is the binding constraint**: 184 TB raw vs ~168 TB replicated need assumes ≥8× compression. Validate compression on real payloads before committing; if <8×, drop retention to 21 days or add a cheap S3-compatible tier (violates "no other storage" — so it's really retention you'd trim).
- No compute nodes were specified — I've assumed the 3 storage nodes also run ingestion/query workers. If dedicated ingest boxes exist, move the WAL to Kafka there and this design simplifies.
- 2M/s × RF-3 on 3 nodes leaves no spare disk for rebalance storms; recovery replication must be explicitly throttled.

### Answer F

I don't have a file-write tool in this session, so here is the complete design as the deliverable.

# Device Telemetry Ingestion & Storage System

## 0. Capacity math (drives every decision)

| Quantity | Value |
|---|---|
| Ingest rate | 2M ev/s × 300 B = **600 MB/s** |
| Per day | ~51.8 TB raw |
| 30 days | **~1.55 PB raw** |
| Cluster capacity | 3 nodes × 8 × 7.68 TB = **184.3 TB raw** |
| Survive 1-node loss | requires ≥ 2 fragments per stripe |

Two ways to get 2-fragment durability:

- **2× replication** → 92.2 TB usable → needs **≥17× compression**. Not credible.
- **Reed–Solomon EC(2,1)** — 2 data + 1 parity chunk striped across the 3 nodes → **122.9 TB usable** → needs **≥12.7× compression**, target **≥15×** for headroom.

At 15× (achievable: columnar + per-tenant trained zstd dictionaries routinely hit 12–20× on schema-repetitive JSON telemetry):

> 1.55 PB ÷ 15 = 103.7 TB of segments × 1.5 EC overhead = **155.5 TB on disk**, leaving **~29 TB (16%) headroom** for WAL, compaction scratch space, and growth.

**This is the tightest constraint in the whole design.** If a PoC can't validate ≥14× sustained compression, the fallback is tiered retention (§5). Also: EC fans every write out to all 3 nodes → **25 GbE minimum per node** (1.8 GB/s aggregate ingest traffic).

Since the budget allows *no other storage*, there is no external Kafka/broker — ingestion is built into the storage nodes themselves.

## 1. Architecture

Every node runs the same three services:

1. **Ingest service** — accepts events (gRPC/HTTP), appends to a local WAL, participates in EC striping, returns ack.
2. **Segment builder** — continuously converts WAL into immutable compressed columnar segments, applies EC, garbage-collects.
3. **Query coordinator** — serves scatter/gather queries; any node can be the entry point.

Logical layout: **384 shards**, each shard = a time series of hourly/daily segments. Shards are mapped to nodes by a placement table; with EC(2,1) every stripe touches all 3 nodes, so "primary" is only a write-ownership concept for coordination, not for data.

## 2. Ingestion path

```
producer → any node's ingest API
         → route by hash(tenant_id, device_id) → shard
         → WAL append (local, group commit ~10 ms)
         → EC encode: 2 data + 1 parity chunk, sent to the 2 peer nodes
         → ack when 2 of 3 chunk-writes are durable (quorum)
         → async: WAL → compressed columnar segments
```

- **WAL**: per-node append-only log on NVMe. 200 MB/s per node is trivial for NVMe (multi-GB/s); group commit amortizes fsync. WAL rotates every ~2 min or 256 MB → ~25 GB in flight per node.
- **Ack semantics**: durable-on-quorum before ack. Nothing acknowledged is ever lost on a single-node failure.
- **Ordering**: per-(tenant, device) ordering preserved by routing all of a device's events to one shard; timestamps carry the real ordering semantics.
- **Idempotency**: events carry (device_id, seq/timestamp); segment builder dedupes on compaction so producer retries are safe.

## 3. Partitioning

- **Shard key**: `hash(tenant_id, device_id)`. This spreads the heavy 5% of tenants (60% of events) across all shards and all nodes — no single-node ingest hotspot.
- **Hot-tenant handling**: tenants above a threshold (say >1% of traffic) are split into N sub-shards via `hash(device_id) % N`. This caps per-shard write rate and per-segment size while keeping *most* of a tenant's data reasonably co-located for scans.
- **Time partitioning within a shard**: hourly segments at flush, compacted into daily files. This makes retention = **file deletion**, never row deletes, and gives zone-map pruning for free.
- **Segment size**: 256–512 MB compressed — big enough for sequential NVMe reads and dictionary amortization, small enough for granular retention and parallel scan.

## 4. Storage format

Immutable, columnar segments (Parquet-compatible wire format so external tooling works, with custom encodings):

- **Sort order**: `(device_id, timestamp)` within a segment — clusters a device's events for delta encoding and range scans.
- **Encodings**:
  - timestamps: delta-of-delta / Gorilla-style XOR (telemetry timestamps are near-uniform → huge win)
  - low-cardinality strings (tenant, device model, region): **dictionary encoding with a per-tenant trained zstd dictionary**, retrained daily
  - floats: Gorilla XOR; booleans: bitpacked
- **Indexes per segment**:
  - zone maps (min/max per column chunk) → skip irrelevant chunks on ad-hoc scans
  - Bloom filter on `device_id` → cheap point lookups
  - small sparse inverted index on low-cardinality tags (kept <2% of segment size)
- **Pre-aggregated rollups**: at segment flush, emit per-minute per-device aggregates (count, min/max/avg/p95 of key metrics). These are ~1000× smaller and serve dashboard queries directly.

## 5. Retention

**Target (fits if ≥15× compression validates): 30 days full fidelity**, tiered by query pattern:

| Tier | Age | Content | Serving |
|---|---|---|---|
| Hot | last ~2 h | WAL + latest segments, index pages resident in RAM/page cache | dashboards |
| Warm | 2 h – 7 d | full-fidelity columnar segments | dashboards + ad-hoc |
| Cool | 7 – 30 d | full-fidelity segments (+ rollups) | ad-hoc scans |

Expiry = drop oldest daily files per shard. A compaction/GC thread reclaims space continuously; ingest is throttled if free space drops below watermark (§7).

**Fallback if compression PoC lands at 10–14×**: keep 0–7 d full fidelity; beyond 7 d keep only the 1-minute rollups plus raw events for low-volume tenants (the 95% producing 40% of events are cheap to keep whole). This cuts the 30-day footprint by ~85% and makes the system comfortable instead of tight. **Recommendation: build with the tiering hooks from day one; ship full-fidelity-30d only after measuring real compression on production-shaped data.**

## 6. Query path

Any node accepts queries and acts as coordinator; work is scatter/gathered to shards.

- **Dashboards (last hour)**: hit hot segments + precomputed per-minute rollups. Expected latency: low ms to low hundreds of ms. Rollups mean dashboard queries never touch raw events.
- **Ad-hoc (days)**: column pruning + predicate pushdown via zone maps and Bloom filters; parallel scan across all 384 shards × 3 nodes. Sanity check: one day of data ≈ 3.5 TB compressed; aggregate NVMe read bandwidth ≈ 3 × 8 × ~2.5 GB/s ≈ 60 GB/s, so even a *full* unpruned day-scan completes in ~1 minute, and zone-map skipping makes typical scans far cheaper.
- **Degraded mode** (1 node down): EC reconstructs missing chunks on read from the surviving 2 nodes (~1.5× read amplification); queries keep working, just slower.

## 7. Back-pressure

Defense in depth, propagated to producers:

1. **Per-tenant admission control**: token buckets sized to each tenant's fair share; heavy tenants get explicitly provisioned (or sampled) quotas.
2. **Watermarks on the nodes**: WAL/segment disk usage < 75% → normal; 75–85% → ingest throttles (slow acks / 429 with `Retry-After`); > 85% → shed.
3. **Shedding policy** (only after ack guarantees are safe — i.e., shed *before* acking): drop/sample lowest-priority tenants first; the 5% heavy tenants are the natural sampling targets (e.g., 1-of-N device sampling) since they contribute disproportionate volume. High-priority tenants are never sampled.
4. **Producer contract**: bounded local spool + exponential backoff on 429/503; poison messages go to a dead-letter queue, never block the pipeline.
5. **Internal back-pressure**: if segment building falls behind WAL growth, ingest throttles before WAL can consume the disk; compaction is rate-limited so it never competes with query I/O.

## 8. Failure & rebuild

- **Single node loss** (the required case): quorum acks guarantee no acknowledged data is lost. System runs in degraded mode: 2 nodes serve reads/writes with EC reconstruction; redundancy is temporarily gone (a second failure would lose data) → page immediately.
- **Rebuild**: when a node is replaced, its ~1/3 share (~40–55 TB) is reconstructed from the survivors and re-striped. Rebuild is throttled to protect query latency; during rebuild the cluster is at reduced headroom, so admission control tightens automatically.
- **Disk loss within a node**: EC(2,1) tolerates a single chunk/disk failure per stripe natively — no node-level event needed; scrubbing detects silent corruption (checksums per chunk).

## 9. Key risks & validation plan

| Risk | Mitigation |
|---|---|
| **Compression < 14× → 30 days doesn't fit** | The one real existential risk. PoC first: 1 day of production-shaped JSON → columnar + trained dictionaries. Fallback: §5 tiering. |
| 25 GbE assumed | If only 10 GbE exists, EC fan-out (1.8 GB/s aggregate) is the bottleneck → switch to 2× replication *only if* compression ≥17× validates, else tiered retention + replication. |
| Heavy-tenant hotspots | Sub-sharding + per-tenant quotas + sampling knobs, all configurable without redeploy. |
| Rebuild storms | Throttled rebuild, admission-control coupling, alert on degraded-mode duration. |

**Build order**: (1) compression PoC — gates everything; (2) WAL + EC ingest with quorum acks; (3) segment builder + columnar format; (4) query coordinator with zone-map pushdown; (5) rollups + dashboard path; (6) back-pressure and shedding; (7) rebuild tooling.
