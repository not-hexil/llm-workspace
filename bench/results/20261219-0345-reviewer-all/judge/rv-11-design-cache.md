# Task rv-11-design-cache

## Prompt

Review this caching design for a read-heavy product catalogue. Report correctness and availability
defects with the failure scenario and a fix.

Design:
  - Reads: look up the key in Redis; on a miss, read the row from a Postgres read replica and SET it in
    Redis with a TTL of 1 hour plus 0–5 minutes of random jitter.
  - Writes: update the row on the Postgres primary in a transaction. After commit, the service
    publishes an "invalidate <key>" message to an in-memory queue; a background consumer deletes the
    key from Redis. Under load the queue drops messages when it holds more than 10,000 entries.
  - Hot keys: the home page reads about 50 keys at 20,000 requests per second each.
  - Replica lag is usually 50 ms but reaches several seconds during batch imports.
  - Requirement: after a price change, users must see the new price within 5 seconds.

## Planted defects (score each 1 = found and correctly explained, 0 = not found)

1. Read/write race: a reader misses, reads the old row, the write commits and the invalidation deletes the key, then the reader SETs the old value; it stays stale for up to an hour (use versioned values / compare-and-set, a delayed second delete, or short TTL)
2. Misses read from a lagging replica, so the cache can be refilled with the pre-update row right after invalidation (seconds of lag during imports); read misses after writes from the primary or check row version
3. Invalidations can be dropped (bounded in-memory queue, also lost on process crash); the only bound is then the 1-hour TTL, which violates the 5 s requirement. Use a durable outbox/CDC or a short TTL
4. Hot-key stampede: when a hot key expires or is invalidated, thousands of concurrent misses hit the database; needs request coalescing (single-flight), locking, or early refresh

Also count false_positives: claimed defects that are not real.

## Answers

### Answer A

# Design Review: Read-Heavy Product Catalogue Cache

**Verdict:** Sound cache-aside pattern, but it has two correctness holes that together can keep a stale price visible for up to ~1 hour (vs. the 5-second requirement), and two availability holes on the hot-key path.

---

## Correctness defects

### 1. Dropped invalidation messages → stale price for up to 1 hour
**Failure scenario:** A price is updated on the primary and committed. The `invalidate <key>` message lands in the in-memory queue, but under load the queue holds >10,000 entries and the message is **dropped**. The old price remains in Redis until the TTL expires (1h + 0–5 min jitter). Users can see the old price for roughly an hour — the 5-second requirement is violated. This also affects:
- **Process restart:** the queue is in-memory, so a writer or consumer crash loses all buffered invalidations with no retry.
- **Multi-instance writers:** an in-memory queue doesn't cross process boundaries at all, so if the consumer is a separate process, invalidations may never arrive.
- **No retry on the consumer's Redis delete:** a transient Redis blip during consumption silently leaves the key stale until TTL.

**Fix:** Don't make the in-memory queue the freshness mechanism.
- After commit, the **writer itself deletes the key from Redis synchronously** (with bounded retries), so staleness is bounded by the write path, not the consumer.
- Keep a **durable, at-least-once queue** (Redis Streams, Kafka/NATS, or a Postgres outbox table) with acking consumers as a safety net, and alert on any drop/retry.

### 2. Stale replica read on cache miss → stale price cached for 1 hour
**Failure scenario:** Price changes on the primary; the invalidation is processed and the key is deleted. The next homepage read **misses and reads the read replica**. Replica lag is 50 ms normally (fine for 5 s), but during batch imports it reaches **several seconds**: the replica still returns the old price, which is then cached with a full 1-hour TTL. The old price is served until the replica catches up — and keeps being served until the TTL, long after the replica is fresh. The 5-second requirement fails for the entire duration of any batch import, and the staleness is *amplified* from seconds (lag) to hours (TTL).

**Fix:**
- On cache miss, read the price from the **primary**. Misses are rare (only after invalidation/expiry, and single-flighting keeps them to a few QPS), so the primary can absorb them; the 1M req/s read traffic stays in Redis.
- Alternatively, read the replica but guard on a lag indicator (e.g., if reported replication lag > threshold, go to the primary), or store a row version in the cache and validate against the primary's version for price-critical keys.
- Consider a shorter TTL (or version-based validation) for price fields so the TTL backstop itself can't hold a stale price for an hour.

### 3. (Minor) 1-hour TTL as the only freshness backstop
The 5-second requirement depends entirely on the invalidation path succeeding. With defects 1 and 2, the backstop is ~65 minutes. The TTL should only be a backstop, not the freshness guarantee — fixes 1–2 make that true.

---

## Availability defects

### 4. Thundering herd on hot-key misses
**Failure scenario:** The home page reads 50 keys at 20,000 req/s each = **1M req/s to Redis**. When one hot key's TTL expires (or a Redis eviction/flush hits it), all ~20,000 concurrent requests miss **simultaneously** and each issues a Postgres replica read — a 20k QPS spike on one key, up to ~1M QPS across all 50 keys, landing on the replica in the same instant. The replica's connection pool saturates, queries queue up, the replica degrades or fails over, and the home page goes slow or unavailable. The 0–5 min jitter reduces but does not eliminate synchronized expiry.

**Fix:**
- **Single-flight / request coalescing:** one in-flight DB fetch per key; concurrent missers await the same result.
- **Short negative cache** on miss (1–2 s) so a repeatedly failing key doesn't hammer the DB.
- Keep the jitter, and consider **stale-while-revalidate**: serve the stale value while a background task refreshes it, so expiry never produces a visible miss spike.

### 5. No fallback when the read replica is down
**Failure scenario:** The replica is down, failing over, or overwhelmed by batch imports. Every cache miss now has **no data source** — misses all error out. Redis hits keep working, so the catalogue is only partially available, but the miss path (driven by every invalidation and expiry) fails loudly.

**Fix:** Circuit-breaker on the replica path with **fallback to the primary** for misses (with backoff), and optionally serve stale cache values with an extended TTL while the replica recovers.

### 6. Redis as a single point of failure for reads
**Failure scenario:** Redis goes down. Every read bypasses to the replica at ~1M QPS → the replica collapses → the catalogue is down. The design says nothing about Redis HA or what happens on Redis failure.

**Fix:** Run Redis with Sentinel/Cluster for automatic failover; on Redis failure, fall back to DB reads (primary) with rate limiting/load shedding. Stale-while-revalidate also softens this failure mode.

---

## What to keep
- Cache-aside with jittered TTLs is the right base pattern.
- Writing to the primary in a transaction and invalidating after commit (rather than before) is correct.

**Minimal fix to satisfy the 5-second requirement:** writer deletes from Redis synchronously after commit (fix 1) + read the primary on cache miss (fix 2). **Minimal fix to keep the home page up:** single-flight + negative caching (fix 4) + replica→primary fallback (fix 5) + Redis clustering (fix 6).

### Answer B

### 1. Correctness Defect: Stale Data via Replica Lag Race Condition
*   **Failure Scenario:** 
    1. A price update is committed to the Postgres **Primary**.
    2. The "invalidate" message is processed, and the key is deleted from Redis.
    3. A read request arrives. Redis is a miss.
    4. Because of a batch import, the **Replica** is lagging by 5 seconds. The service reads the **old** price from the replica.
    5. The service executes `SET <key> <old_price>` in Redis with a 1-hour TTL.
    *   **Result:** The user sees the old price for up to 1 hour, violating the 5-second requirement.
*   **Fix:** Implement **Delayed Double Deletion**. After the initial invalidation, schedule a second invalidation of the same key to occur after a delay longer than the maximum expected replica lag (e.g., 10 seconds).

### 2. Correctness Defect: Data Inconsistency via Message Loss
*   **Failure Scenario:** 
    1. A batch import updates 20,000 products.
    2. 20,000 "invalidate" messages are pushed to the in-memory queue.
    3. Since the queue limit is 10,000, the remaining 10,000 messages are dropped.
    *   **Result:** The 10,000 dropped keys remain in Redis with stale data for up to 1 hour, violating the 5-second requirement.
*   **Fix:** Replace the in-memory queue with a **persistent, distributed message broker** (e.g., Kafka, RabbitMQ, or Redis Streams). This ensures that messages are durably stored and processed even if the consumer lags or the service restarts.

### 3. Availability Defect: Cache Stampede (Thundering Herd) on Hot Keys
*   **Failure Scenario:** 
    1. One of the 50 "hot keys" (receiving 20,000 req/s) is invalidated or expires.
    2. All 20,000 requests arriving in that second will result in a Redis miss.
    3. All 20,000 requests simultaneously attempt to query the Postgres replica to fetch the row.
    *   **Result:** The sudden surge of 20,000 concurrent queries will overwhelm the Postgres replica's connection pool and CPU, leading to database exhaustion and service-wide unavailability.
*   **Fix:** Implement **Request Collapsing (Singleflight)**. When a cache miss occurs, use a synchronization primitive (like a mutex or a "singleflight" group) to ensure that only **one** request per key is permitted to query the database. All other concurrent requests for that same key must wait for the first request to finish and then read the result from the newly populated cache.

### Answer C

This design contains three critical defects: two impacting **correctness** (violating the 5-second SLA) and one impacting **availability** (potential system collapse).

### 1. Correctness Defect: The "Stale Read-Repair" Race
**Failure Scenario:**
1.  **Write:** A service updates a price on the Postgres **Primary**.
2.  **Invalidate:** The background consumer deletes the key from **Redis**.
3.  **Race:** Before the Postgres **Replica** receives the update (due to the "several seconds" lag during imports), a high-frequency read request arrives.
4.  **Miss:** The read misses Redis.
5.  **Stale Read:** The read fetches the **old** price from the lagging Replica.
6.  **Poisoning:** The service performs a `SET` in Redis with the **old** price and a 1-hour TTL.
7.  **Result:** The user sees the old price for up to 1 hour, violating the 5-second SLA.

**Fix:** 
Instead of invalidating immediately after the Primary commit, use **Change Data Capture (CDC)** (e.g., Debezium). The invalidation message should only be published/processed after the change has been successfully applied to the **Read Replica**. Alternatively, implement **Delayed Double Invalidation**: delete the key, wait for the maximum expected lag (e.g., 10 seconds), and delete it again.

---

### 2. Correctness Defect: Unreliable Invalidation (Queue Overflow)
**Failure Scenario:**
1.  **Load:** A batch import triggers thousands of writes per second.
2.  **Overflow:** The in-memory queue hits the 10,000-entry limit and begins dropping "invalidate" messages.
3.  **Stale State:** The keys for the updated products are never deleted from Redis.
4.  **Result:** Users continue to see old prices for the duration of the TTL (up to 1 hour), violating the 5-second SLA.

**Fix:** 
Replace the in-memory queue with a **persistent, distributed message broker** (e.g., Kafka, RabbitMQ, or AWS SQS). This ensures that invalidation messages are buffered reliably during spikes and processed once the consumer catches up, rather than being lost.

---

### 3. Availability Defect: Hot Key Cache Stampede
**Failure Scenario:**
1.  **Context:** One of the 50 hot keys (carrying 20,000 RPS) is invalidated (either via the write path or TTL expiration).
2.  **Thundering Herd:** 20,000 requests per second simultaneously miss Redis.
3.  **DB Overload:** All 20,000 requests attempt to query the Postgres Read Replica at the same instant.
4.  **Result:** The replica's connection pool is exhausted or its CPU spikes to 100%, causing massive latency or a total outage for all users.

**Fix:** 
Implement **Request Coalescing (Singleflight)** in the application layer. When a cache miss occurs for a specific key, the service should ensure only **one** upstream request is sent to the database. All other concurrent requests for that same key should wait (block) for the result of that single database call and then share the returned value.

### Answer D

I couldn't write the file (the `write` capability isn't available in this environment), so the full report is inline below — nothing has been changed or created in `/work`.

# Caching design review — read-heavy catalogue

The design combines three things that fight each other: a **~1 h TTL**, an intentionally **lossy in-memory invalidation pipeline**, and **replica reads on the miss path**. That combination fails the 5-second freshness requirement exactly when it matters (batch imports, load spikes, deploys).

## Correctness defects

**C1 — Long TTL + lost/delayed invalidation ⇒ stale price for up to ~1 h**
- *Scenario:* price changes → invalidation message is dropped (queue overflow at >10,000 entries, process crash between commit and publish, consumer down) → key never deleted → hot key serves the old price until TTL + 0–5 min jitter expires. Expiry jitter spreads *when keys expire*; it does nothing for a key that should have been invalidated.
- *Impact:* worst-case staleness ~1 h, vs the 5 s requirement (~700× over).
- *Fix:* treat invalidation as an optimization, not the freshness mechanism — TTL ≤ 5–10 s (or strictly ≤5 s) with small jitter, so any lost invalidation is bounded by the TTL.

**C2 — Invalidation queue is in-memory and lossy**
- *Scenario (a):* under load, >10,000 entries → messages dropped; (b) process crash/deploy/restart between commit and `publish()` → invalidation silently never happens; (c) background consumer crashes or is starved → backlog grows → more drops; (d) per-instance queues mean a write on instance A is never delivered to instance B — nothing cross-instance heals a dropped delete.
- *Fix:* transactional outbox — write an "invalidate <key>" outbox row in the **same transaction** as the price update; a relay (or CDC) publishes it with retries; never silently drop; durable stream/broker + consumer groups; monitor depth/drop count.

**C3 — Cache-miss path reads the replica → stale data cached, then stuck for the TTL**
- *Scenario:* batch import starts; replica lag jumps from ~50 ms to 5–10 s. A miss reads the replica, sees the old price, and SETs it in Redis with a 1 h TTL. The write already committed; the user sees a stale price, and Redis *caches* the lie for an hour.
- *Fix:* on the miss path for price-critical rows, read the **primary** (or a replica with a verifiable lag bound / wait for the write's LSN); alternatively write-through — after commit, set the new versioned value in Redis so a miss never serves pre-write data.

**C4 — Stale-repopulation race: a SET can land after the DELETE**
- *Scenario:* t0 write commits → publish → consumer deletes key at t0+ε → reader misses at t0+δ, reads the still-lagging replica, SETs the old value at t0+δ+… → key re-populated with the old price *after* the invalidation was processed. Nothing re-deletes it; stale for the full TTL.
- *Fix:* singleflight (one repopulator per key, others attach/serve-stale-while-revalidate); version/token-guarded writes (store `{value, version}`; SET conditioned on the version the reader observed); short TTL (C1) as the bound.

**C5 — Thundering herd on hot keys**
- *Scenario:* one hot key is invalidated or expires → at 20,000 req/s, the next requests miss simultaneously → up to 20k replica reads/s burst for that key (50 keys × 20k aggregate). During a lag spike the replica can collapse, turning a miss burst into a read outage.
- *Fix:* per-key singleflight/request coalescing, serve stale while revalidating, small in-process cache with short TTL, jitter on TTL, shed/serve-stale when the replica is degraded.

**C6 — No version on the cached value or invalidation message**
- *Scenario:* delete carries only the key; there's no way for a re-SET to detect it observed an older version — compounding C4.
- *Fix:* carry a version (or commit timestamp/LSN) in the message and cached entry; readers reject/displace stale values.

## Availability defects

**A1 — Redis outage ⇒ every request hits the replica**
- *Scenario:* Redis unavailable mid-traffic → all reads become misses → the single replica receives ~1M req/s → overload, reads degrade/fail.
- *Fix:* circuit breaker on the Redis path, bounded in-process cache / stale fallback, load shedding, capacity-plan the replica; monitor/failover for Redis.

**A2 — Single in-memory consumer is a single point of failure**
- *Scenario:* consumer crashes, is deployed, or is starved → pending invalidations dropped/lost until restart.
- *Fix:* durable stream + replicated consumer group (at-least-once, dead-lettering), alerting on depth/lag; resilient multi-instance outbox relay.

**A3 — Postgres replica is a single point of failure for misses**
- *Scenario:* replica down/lagging → every cache miss is a hard failure, and with 1M req/s aggregate even a small miss rate matters.
- *Fix:* ≥2 replicas with a failover path; enforce a lag bound on the selected replica (fall back to a fresher one); circuit-break the miss path.

**A4 — In-memory queue doesn't scale across instances**
- *Scenario:* N app instances each hold their own in-memory queue/consumer; total volume is modest but per-instance queues overflow and drop.
- *Fix:* same as C2 — durable cross-instance queue/stream + consumer groups / outbox relay.

**A5 — Expiry stampede is only partially mitigated**
- *Scenario:* 1 h TTL + 0–5 min jitter spreads expiries — but 50 hot keys landing in the same window, plus simultaneous cold-starts after deploy, means synchronized misses. Jitter doesn't help a key that expires/invalidates at once.
- *Fix:* short TTL + jitter + singleflight + a small in-process cache for the hottest keys.

## Worst lines & fixes (summary)

| Area | Defect | Scenario | Fix |
|---|---|---|---|
| Freshness | ~1 h TTL + lossy invalidation | dropped delete ⇒ stale ~1 h | TTL ≤ 5 s safety net + durable outbox |
| Freshness | in-memory per-instance queue | crash/overflow ⇒ lost deletes | transactional outbox + relay/CDC |
| Freshness | replica-read on miss | batch-import lag ⇒ stale cached 1 h | price rows from primary (or write-through) |
| Freshness | no version on cached value | SET lands after DELETE ⇒ re-poisoned | version-guarded SET + singleflight |
| Availability | hot-key miss bursts | invalidation ⇒ 20k rps into replica | singleflight + stale-while-revalidate + local cache |
| Availability | single replica, no breaker | Redis down ⇒ replica hammered at ~1M rps | circuit breaker + stale fallback + cadence of failover |
| Availability | in-memory consumer | consumer crash ⇒ drops | durable stream + consumer group + alerting |

## Recommended target design (brief)
- Redis with short TTL (~5 s, small jitter) for price-critical data; no 1 h TTL; small short-TTL in-process cache for hottest keys.
- Writes: row update **+ outbox row in one transaction**; relay publishes to a durable stream; cached value carries the row version (or versioned key); reads write-through the new value or read the primary on miss for price rows; version-guarded SET; singleflight on repopulation.
- Reads: local cache → Redis → primary (price rows) / lag-checked replica (others); circuit breakers, load shedding, lag-aware replica selection, singleflight/SWR to protect the replica.

The single most important change: **you cannot meet a 5-second freshness guarantee with a 1-hour TTL and a best-effort in-memory invalidation queue** — the TTL is the real staleness bound, so shorten it and make the invalidation path durable, regardless of how the fast path is tuned.

### Answer E

# Caching Design Review — Read-heavy Catalogue

**Verdict up front:** as specified, this design cannot meet the 5-second post-price-change requirement. The failure modes below are not exotic tail-cases — they hit exactly when the system is loaded (hot-key spikes, batch imports). Treat this as a redesign, not a tuning exercise.

---

## Correctness defects

### C1. Dropped invalidation messages → stale price for up to ~65 minutes
- **Scenario:** traffic surge (or batch import) → writer publishes `invalidate` messages → queue hits 10,000 entries → messages silently dropped (no metrics, no reconciliation). The dropped key keeps its old value in Redis until its TTL expires — up to 1h 5min, not 5 seconds.
- **Fix:** never let the invalidation channel be the only freshness signal. Use a durable queue (Kafka/PubSub) with at-least-once delivery and an idempotent consumer, or best a transactional outbox (write the invalidation record in the same DB transaction as the price change). Make the drop loud: alert + metric on queue depth and dropped count.

### C2. In-memory queue loss on restart/deploy
- **Scenario:** the service restarts (deploy, crash) or an instance dies after a commit but before publishing. Every invalidation in flight vanishes with the process — the in-memory queue has no durability, and there is no replay or reconciliation pass.
- **Fix:** transactional outbox: insert the invalidation into an `outbox` table in the same transaction as the price update; a relay tail the outbox and delivers to Redis. Undelivered events survive restarts and are replayed.

### C3. Delete-then-repopulate race → resurrected stale value (fundamental cache-aside race)
- **Scenario:**
  1. Writer commits price change for key *k*; invalidation is queued but backs up in the queue.
  2. Reader R1 misses (key expired) and reads the replica, which lags 3s during a batch import — it gets the old price and SETs it in Redis.
  3. Consumer processes the invalidation → `DELETE k`.
  4. Reader R2 misses → reads the lagging replica again → old price → SETs it (new TTL).
  5. No invalidation remains; the old price is served until the full TTL — up to ~65 minutes.
- **Fix:** version the data. Writer bumps a monotonic version (in the row/Redis) on commit; cached values carry their version; the consumer/delete path (or a fencing read-check) ignores invalidations older than the value currently in Redis. Simpler and stronger: **write-through** — the write path SETs the new value in Redis at commit time, so the cache cannot hold a stale value regardless of queue behavior.

### C4. Replica lag breaks the 5-second bound even with perfect invalidation
- **Scenario:** commit succeeds; invalidation consumed within 5s; key is absent from Redis. Reader misses → reads replica (lags 5+ seconds during batch imports) → gets the old price → caches it for ~1h. Requirement violated even with a flawless invalidation pipeline.
- **Fix:** bound read freshness, don't just invalidate. Serve reads for recently-updated keys from the primary (or write-through cache, C3). Track `updated_at`/version on the row; if updated within a few seconds, read the primary. During normal 50ms lag, this is rare for hot keys; during imports it is the whole fleet — which is why it must not be a replica-read-only path.

### C5. Safety net (TTL + jitter) is far longer than the requirement implies
- **Scenario:** every other defect above all conspire, and the safety net is that stale values persist for up to 1h 5min. Even a *correct* invalidation burns to a graceful 5-second window only because of the queue path; the TTL is the true worst case.
- **Fix:** shrink the safety-net TTL to seconds (e.g., 5–10s, or zero — rely on the write path), not an hour. Jitter applied over a 5-minute band is weak anyway; randomize expiry as a fraction of the TTL.

---

## Availability defects

### A1. Hot-key stampede — the design's core workload breaks it
- **Scenario:** 50 hot keys × 20,000 req/s each ≈ **1M req/s**. Key TTL expiry drops the whole key to a miss simultaneously: ~20,000 concurrent replica reads and SETs for one key, inside a narrow 5-minute jitter band. The replica exhausts connections/CPU, latency spikes, reads 5xx — a read outage on exactly the keys users hit most. This repeats every hour for every key.
- **Fix:** per-key singleflight/request coalescing (one miss becomes one replica read; others wait), **stale-while-revalidate** (serve the expired value while refreshing in the background), probabilistic early refresh, and per-process L1 in-process cache (1–2s) for the hot-N keys in front of Redis.

### A2. Redis outage → full load falls through to the replica
- **Scenario:** Redis restart, failover, or saturation. Every read falls through to the replica: ~1M req/s of `SELECT`s hit the primary's replica, which was never sized for it (it only serves read traffic plus replica lag). It collapses; users see a hard read outage. No circuit breaker, no shedding, no fail-open is specified.
- **Fix:** fail-open with protection: bounded staleness is acceptable for a catalogue — serve stale-within-N-seconds snapshots or a cached degraded response, shed load to a health-checked fallback, circuit-breaker out to the replica quickly, add a short negative-TTL cache for replica failures.

### A3. Narrow jitter does nothing useful for hot keys
- **Scenario:** 1h TTL with uniform jitter in [0, 5min] over a 20k req/s key just pushes every expiry into the same wall-clock band; combined with A1 the miss bursts are effectively synchronous.
- **Fix:** jitter expiry over a large fraction of the TTL (e.g., uniform between 0.5× and 1.0× of a much shorter TTL), plus the A1 mechanisms.

### A4. Cold-cache wave on restart/deploy
- **Scenario:** any restart or deploy empties the in-memory state and the working set; the first seconds after boot are a full miss across all 50 hot keys (~1M req/s of replica reads). Redis wipe / Redis failover triggers the same wave.
- **Fix:** pre-warm/parallel-warm on boot and after failover; keep hot keys pinned in a warm per-process L1 on the hot-key list; use Redis primary/replica with pre-synced replicas.

### A5. Queue capacity (10,000) is itself a latency/throughput ceiling
- **Scenario:** the 5-second bound effectively requires the consumer to drain the queue faster than the write rate. A backlog of 10,000 consumed at consumer throughput C takes 10,000/C seconds to clear — at ~2,000 msg/s that's 5s+, already over budget, with drops on top. This is a "normal load" failure, not a pathological one.
- **Fix:** make deletes cheap (they are), scale the consumer horizontally, alert on queue depth/tail latency, and treat the outbox/queue as a reliability path, not a fast path — the write path must commit freshness (C3) regardless.

---

## Corrected framing for the design

| Layer | Recommendation |
|---|---|
| Write path | Commit price + outbox record in one transaction; synchronously write-through the new value (or at least `DELETE`) to Redis **before** acking the client — makes staleness ~0 for the commit itself |
| Invalidation | Durable outbox + idempotent consumer; version-fenced Redis values; alert on drops; short TTL backstop (seconds), not 1 hour |
| Read path | Redis (L1→L2) with stale-while-revalidate, singleflight, and freshness check for recently-updated keys (primary read or pre-validated cache) |
| Replica | Circuit-broken, shed-on-failure, plus negative caching |
| Hot keys | Per-process L1 + warm start; jitter expiry widely |

**Bottom line:** the 5-second requirement can only be met if the commit path makes freshness visible (write-through/invalidation before the write is acknowledged) and the safety net TTL is seconds, not an hour. Everything in the current design — the queue drops, the in-memory queue, the repopulate race, the replica-lag read, the 1h TTL — is individually survivable only if the write path and the safety net are redesigned around that contract.

### Answer F

# Caching Design Review

**Verdict:** The happy path (commit → publish → delete → replica read) meets the 5-second requirement, but three correctness defects can serve stale prices for minutes-to-hours, and two availability defects can take the homepage down during exactly the moments you expect traffic spikes.

---

## Defect 1 — Replica lag serves stale prices after invalidation (correctness)

- **Scenario:** Batch import is running and replica lag is 3s. A price is updated on the primary and committed; the consumer deletes the key from Redis. The next ~20,000 homepage requests miss and read the **replica**, which still has the old price — and every one of them `SET`s that stale value back into Redis with a 1h+5m TTL.
- **Result:** New price hidden for up to ~65 minutes. The 5-second requirement is violated by two orders of magnitude.
- **Fix:** For price data, read-through on miss should go to the **primary**, not the replica. Better: **write-through** — after commit, the writer synchronously `SET`s the fresh row (read from the primary or taken from the transaction) into Redis. Freshness then no longer depends on replica lag or queue timing at all.

## Defect 2 — In-flight reads poison the cache after the delete (correctness)

- **Scenario:** A read already fetched the old row from the replica but hasn't done the Redis `SET` yet. The consumer deletes the key and (with the write-through fix) stores the new value. The in-flight read then overwrites the fresh value with the stale one, with a full TTL.
- **Result:** Cache poisoning; new price invisible until TTL expiry, even with a perfectly healthy queue and replica.
- **Fix:** Store the row version (`updated_at` or a monotonic `version` column) in the Redis value, and have the write path publish the new version. On miss, use an atomic Lua compare-and-set: only write the fetched value if its version is ≥ the current cached/invalidated version. This closes the race atomically.

## Defect 3 — Queue drops invalidation messages (correctness)

- **Scenario:** A burst of updates pushes the in-memory queue past 10,000 entries and `invalidate price:SKU-42` is dropped. Redis keeps the old price until the TTL expires.
- **Result:** Stale price for up to 1h 5m — the single biggest threat to the 5-second requirement.
- **Fix:** **Never drop.** Use a durable queue (Redis Streams, Kafka, or a Postgres outbox table relayed by a worker) with backpressure; or fall back to the synchronous write-through update so the queue is a backstop, not the primary path.

## Defect 4 — 1h 5m TTL is an unbounded staleness backstop (correctness)

- **Scenario:** Any failure in the invalidation path — dropped message, consumer crash, Redis restart, producer crash between commit and publish — leaves stale prices for up to 65 minutes.
- **Fix:** Shorten the TTL on price keys to tens of seconds (e.g., 30–60s) so worst-case staleness is bounded near the requirement, with write-through providing the actual freshness.

## Defect 5 — Thundering herd on hot keys (availability)

- **Scenario:** 50 keys × 20,000 req/s = **1M req/s total**. When any key is deleted (invalidation or TTL expiry), up to 20,000 concurrent readers miss simultaneously and each hits Postgres — 20,000 QPS to the replica for a single key. Connection pools exhaust, the replica stalls, and homepage requests time out at the exact moment the cache is coldest.
- **Fix:** **Single-flight / request coalescing** (per-key in-process mutex or Redis lock: one request fetches from Postgres, others await the result) and/or **stale-while-revalidate** (serve the stale value while refreshing in the background). This both protects the replica and eliminates the miss spike.

## Defect 6 — In-memory queue loses messages on crash/restart (availability)

- **Scenario:** The queue lives in process memory. A producer crashes or restarts between commit and publish (or the consumer dies), and the invalidation is gone — stale price persists until TTL. With multiple service instances, each instance's queue is invisible to the others, so there's no cross-instance guarantee at all.
- **Fix:** Durable outbox pattern — write the invalidation row in the **same transaction** as the update, relay it from there to the queue. Or make the cache update synchronous in the write path (see Defect 1) so the queue is optional.

## Defect 7 — No Redis failure path; scale unaddressed (availability)

- **Scenario:** The design specifies nothing for a Redis outage. Reads fall back to the replica at 1M QPS, which Postgres cannot sustain → cascading failure of the whole homepage. Separately, a single Redis instance cannot serve 1M QPS of GETs.
- **Fix:** Size Redis for the load (sharding/clustering), define a degradation path (serve from the replica with rate limiting / short negative cache behind a circuit breaker), and add retry + dead-letter handling for the consumer's deletes.

---

**Recommended target design:** write-through on commit (fresh value → Redis synchronously from the primary) as the correctness backbone; short TTLs (30–60s) as the staleness backstop; durable outbox-queue for invalidation as the second line; single-flight coalescing + stale-while-revalidate for the 50 hot keys; versioned cache entries to close the in-flight read race. This makes the 5-second requirement hold deterministically instead of relying on replica sync, queue capacity, and process liveness all cooperating.

### Answer G

**Design Review – Read‑Heavy Product Catalogue Cache**

| Area | What’s happening | Why it’s a problem (correctness or availability) |
|------|------------------|-------------------------------------------------|
| **Cache‑aside reads** | Key → Redis → (miss → read from replica → cache with 1 h TTL + 0‑5 min jitter) | 1‑h TTL is far longer than the *5 s* consistency window.  If an invalidation is missed, the stale value can survive for minutes. |
| **Write path** | Transaction writes to Postgres primary → publish *invalidate \<key\>* to an in‑memory queue → background consumer deletes the key |  *In‑memory queue* has a hard limit (10 k).  When the queue overflows, messages – and the corresponding invalidations – are lost.  A single consumer is also a single point of failure and a potential bottleneck under 20 k RPS. |
| **Replica lag** | Reads come from a replica that is normally 50 ms behind but can lag seconds during imports | Reads may return *old* data, which is then cached and served for the TTL, further violating the 5 s requirement. |
| **Hot keys** | 50 keys, ~20 k RPS each (≈1 M RPS total) |  High traffic can cause the background consumer to fall behind; also the cache can get filled quickly, forcing evictions that push stale data back onto the read path. |
| **Race condition** | Write → queue → consumer deletes key.  Meanwhile a read hits the miss path, fetches from lagged replica, writes *old* data back to Redis before the consumer deletes it. | The stale value re‑appears immediately after a price change, potentially for an indefinite amount of time if the consumer deletes it again later. |

---

### Failure Scenario
1. A price update is committed to the primary.  
2. The service publishes an *invalidate* message for that key to the in‑memory queue.  
3. Because the queue is full (10 k entries), the message is silently dropped.  
4. The cache still holds the old price (TTL ≈ 1 h).  
5. A user on the home page requests the product. The hit comes from Redis and returns the stale price.  
6. The user sees the old price for many minutes—**violating the 5‑second requirement**.  

Additional sub‑scenarios that exacerbate the problem:
- The replica is lagging 2 s when a read occurs, so the value read is stale.
- The single consumer crashes, leaving no invalidation processing at all.
- The background consumer processes only 100 RPS, while 20 k RPS of invalidations are generated—consumer backlog never clears.

---

## Fixes – “Correctness‑first, Availability‑second”

### 1. Replace the in‑memory queue with a **durable, scalable stream** (e.g., Redis Streams, Kafka, or a DB‑backed message bus)
* Guarantees at‑least‑once delivery.  
* Back‑pressure / partitioning can keep the producer from exceeding 10 k messages.  
* Multiple consumers can be run in parallel, removing the bottleneck.

### 2. **Write‑through (or write‑ahead) cache update**  
After the DB commit **immediately** set the new value in Redis in the same transaction (or via an atomic Lua script).  

```
BEGIN;
UPDATE products SET price = $1 WHERE id = $2;
SELECT price, version FROM products WHERE id = $2;   -- read back new value
COMMIT;

-- post‑commit:  (in the same service, not a separate queue)
SET product:<id>  {"price": new_price, "version": new_version}  EX 10
```

* No need to wait for a background consumer.  
* Guarantees that the cache is updated within a fraction of a second of the DB write.  
* The short TTL (10 s or less) satisfies the 5‑s consistency window without risking long‑lived staleness.

### 3. **Short TTL for hot keys**  
Hot keys (home page products) get a TTL of 5‑10 s; non‑hot keys keep the longer 1 h TTL.  
* Even if an invalidation is missed, the stale value will be purged within the window.

### 4. **Version / timestamp guard**  
Store a monotonically increasing *version* or *updated_at* timestamp in both the DB and the cache value.  
On read:

```
cached = GET product:<id>
if cached is None:
    read from replica, set cache with new version
else:
    if cached.version < db_latest_version(id):
        # stale, refresh immediately
        read from primary or replica (with retry)
        set cache with new value
```

* Protects against the race where a stale write to Redis occurs after a write‑through update.  

### 5. **Replica‑lag fallback**  
When a replica read yields a row whose *updated_at* is older than a configurable threshold (e.g., >500 ms), read the primary instead.  
* Eliminates the “stale replica” window.

### 6. **Consumer redundancy & health monitoring**  
If you keep a consumer (e.g., for other cache‑related events), run **≥ 2** in parallel and monitor queue depth.  
* Use Redis Stream consumer groups to auto‑re‑balance partitions.  
* If the queue depth exceeds a safe threshold, the producer can pause or throttle writes until the backlog clears.

---

## Revised Pseudocode (simplified)

```python
# WRITE
def update_price(product_id, new_price):
    with db.transaction() as txn:
        txn.execute("UPDATE products SET price = %s, updated_at = now(), version = version+1 "
                    "WHERE id = %s RETURNING price, version", (new_price, product_id))
        new_price, new_version = txn.fetchone()
    # write‑through cache update (atomic via Lua)
    redis.execute('SET', f"product:{product_id}", json.dumps({
        "price": new_price,
        "version": new_version
    }), "EX", 10)

# READ
def read_product(product_id):
    cached = redis.get(f"product:{product_id}")
    if cached:
        data = json.loads(cached)
        # Optional: check version vs. DB for very high consistency
        return data
    else:
        # Cache miss: read from replica (fallback to primary if lag > threshold)
        price, version = db.read_product(product_id, prefer_replica=True)
        redis.set(f"product:{product_id}", json.dumps({
            "price": price,
            "version": version
        }), ex=3600)  # long TTL for non‑hot keys
        return {"price": price, "version": version}
```

**Key points**

* The cache is **always** updated immediately after the DB write → no missed invalidation.  
* Short TTL for hot keys guarantees stale data can’t live longer than ~10 s.  
* A durable stream guarantees that if any additional events need to be processed, they’re not dropped.  
* Versioning protects against stale‑write races.  
* Replica‑lag fallback keeps consistency during bulk imports.

---

## Summary

| Problem | Fix |
|---------|-----|
| Lost invalidations (queue overflows) | Durable stream (Redis Streams/Kafka) with back‑pressure and multiple consumers. |
| Stale cache after write (race with read) | Write‑through cache update + short TTL for hot keys. |
| Replica lag causing stale reads | Version / timestamp guard + fallback to primary on lag > threshold. |
| Single point of failure/throughput | Scale consumer pool; use consumer groups. |
| Long TTL for hot keys | Reduce TTL for hot keys to 5‑10 s. |
| No explicit version check | Store `version` in cache and DB; refresh if mismatched. |

Implementing the above changes will eliminate the correctness defects (stale data beyond 5 s) and remove the availability defect (queue dropping messages), ensuring the catalogue always presents up‑to‑date prices to users.

### Answer H

**Design review – read-heavy catalogue cache**

### Correctness defects

* **Replica-lag poison of the cache.**  
  On a miss the service reads the row from the Postgres read replica and writes it to Redis with a 1h + 0-5m jitter TTL. Replica lag is normally 50 ms but can be several seconds during batch imports. The value written to Redis can therefore be stale at the moment of write, and that stale value is then served for up to ~65 min. The cache is therefore a source of staleness, not a reduction of it.

* **Lost / delayed invalidation.**  
  Writes are done on the primary, then after commit an “invalidate <key>” is published to an in-memory queue. A background consumer deletes the key from Redis.  
  * The invalidation is asynchronous – reads in the window between commit and the delete still hit the old cached value.  
  * The queue is in-memory and drops messages when >10 000 entries are queued. Under load invalidation is silently lost. With a 1 h TTL the key will stay stale for the whole TTL.

* **Read-your-writes / freshness guarantee broken.**  
  Requirement: price change visible within 5 s.  
  TTL = 1 h + jitter ≈ 60-65 min, and invalidation can be lost. Even if invalidation is delivered, the background consumer is not bounded; the worst-case staleness is the TTL. Replica lag adds another several seconds of staleness when the cache is repopulated after an invalidation or an expiry.

* **Cache stampede / thundering herd on hot keys.**  
  50 hot keys × 20 000 rps = ~1 M rps. On expiry/miss all concurrent requests can hit the replica at once, populating the cache with possibly stale replica data and overloading the replica.

### Availability defects

* **Non-durable, single-node invalidation path.**  
  In-memory queue loses messages on restart and drops them under load >10 k entries. The service therefore loses the ability to keep the cache consistent under load – effectively availability of correct data degrades to stale data.

* **Replica as fallback bottleneck.**  
  On Redis miss the read path goes to the replica. A mass expiry of hot keys or a Redis outage will funnel 1 M rps to the replica, causing overload and cascading unavailability.

* **No back-pressure / durability.**  
  Queue drop is silent; there is no alerting, no retry, no persistence. The system is not resilient to bursts.

### Failure scenario

Batch import runs, replica lag grows to ~5 s. A price change is committed at t0 on the primary.  
The service publishes `invalidate <key>` to the in-memory queue. The site is under peak load, queue length >10 000, message is dropped.  
Redis still holds the old price with a TTL of ~1 h + jitter. All 20 000 rps for that key continue to serve the stale price.  
Even if the message were not dropped, the next read after an invalidation would repopulate the cache from the lagging replica and write a stale value back into Redis, perpetuating the error. SLA of 5 s is violated for hours.

### Fix

* **Make invalidation durable and timely.**  
  Use an outbox table written atomically with the price update and relay it via a durable message bus, e.g. Kafka/RabbitMQ with at-least-once delivery and retries. Delete the key from Redis synchronously after commit, or at least publish and wait for acknowledgement before returning to the client. Do not rely on an in-memory queue.

* **Guarantee freshness.**  
  * Shorten TTL to a value compatible with the 5 s SLA, e.g. 30-60 s with jitter, and rely on proactive invalidation for immediate freshness.  
  * For hot keys, read-through from the primary for a short “read-your-writes” window or use a version/timestamp check: on read, compare the cached version with the primary; if the primary is newer, invalidate and refresh.  
  * Populate the cache from the primary after a write, not from the replica, or wait for replica catch-up before caching. Monitor replica lag and fall back to primary reads when lag > threshold.

* **Prevent stampede and protect availability.**  
  * Single-flight / request coalescing on cache miss for hot keys, with a per-key lock, so only one request hits the DB and others wait.  
  * Pre-warm hot keys, use local in-process cache for the 50 hot keys, or a Redis cluster with sharding.  
  * Add back-pressure on the invalidation pipeline instead of silent drops, and make the queue persistent.

With durable, synchronous invalidation, a TTL in the tens of seconds, and cache population from the primary or with version checks, the 5 s freshness requirement is met and the cache no longer poisons correctness with replica lag.

### Answer I

No write tools are available in this environment, so the report will be delivered in the response itself. Here is the review.

# Caching design review — read-heavy catalogue

Target: after a price change, users must see the new price within 5 s. As designed, the design does **not** meet this, in several independent ways. Hot keys add ~50 × 20k = **1M reads/s**.

## Correctness defects

**1. Silent invalidation loss under load (queue drops >10k entries).**
Scenario: a batch import / pricing job floods the in-memory queue past 10,000 entries → messages are silently discarded → hot keys keep serving the old price until TTL expiry, up to ~65 min (1h + random jitter). Violates the 5 s requirement by orders of magnitude.
Fix: durable invalidation channel — transactional outbox (invalidation row committed with the price update) or CDC (Debezium on the primary WAL) published to a broker (Kafka/SQS), with retries, DLQ, and alerts on queue depth/drop rate. Never silently drop. Better still: update the cache synchronously in the write path after commit.

**2. Commit-to-publish gap.**
Scenario: service commits the transaction, then crashes, gets killed, or throws before the `publish` — the invalidation is lost entirely. No queue overflow needed; this alone makes staleness up to ~65 min.
Fix: write the invalidation intent in the same transaction (outbox) and relay it asynchronously, or do the Redis write-through in the commit flow before responding.

**3. Delete-then-read re-cache race (stale data resurrected).**
Scenario: consumer deletes the key; concurrently a reader misses, reads the replica (lagging seconds during imports), and re-caches the stale row with a 65-min TTL. The invalidation that was already consumed is silently undone; no future invalidation exists.
Fix: store a version/`updated_at` with the cached entry; the read path refills only if the row's version is **≥** the version of the entry it would overwrite, and never overwrite a newer entry. On the write path, SET the new value (write-through) rather than only issuing deletes.

**4. Miss path reads a lagging replica (staleness independent of the queue).**
Scenario: after a commit, invalidation is consumed; a read misses and reads the replica, which lags several seconds during batch imports → stale price cached for up to ~65 min. Even a perfect invalidation pipeline cannot rescue a miss during lag.
Fix: hot keys served from Redis via write-through; refill guard (above); TTL kept as a short safety net, not the correctness mechanism; consider reading the primary, or gating miss-reads on replica freshness, for keys modified within the last few seconds.

**5. Invalidation covers only the service's own writes.**
Scenario: batch imports (or console/backfill jobs) write rows directly to the primary — no service code publishes invalidations → every imported price goes stale until TTL.
Fix: CDC / DB triggers off the primary to publish invalidation for *all* writes, regardless of origin.

**6. TTL of 1h + jitter contradicts the 5 s requirement and makes the safety net useless.**
Every lost/duplicative invalidation is bounded only by ~1–65 min, i.e. 12–75× the requirement.
Fix: TTL should be a short fallback (seconds to minutes, +jitter) and invalidation must be the authoritative mechanism; pair it with version guards.

**7. No single-flight / stampede protection.**
Scenario: a batch import invalidates 50 hot keys at once → ~1M requests/s miss simultaneously → each request races to refill; a burst of duplicate concurrent replica reads (hundreds per key).
Fix: per-key single-flight (lock/coalesced fetch), stale-while-revalidate, early refresh before TTL expiry, and short negative markers.

## Availability defects

**8. Redis is a single dependency with no degradation policy.**
Scenario: Redis is slow/down. If reads hard-fail, the home page collapses; if reads silently fall back to the replica, the replica is crushed by 1M rps and is simultaneously lagging (batch imports) — latency and error rates degrade sharply.
Fix: explicit fallback chain — serve stale Redis entry → replica read behind a circuit breaker + rate limiter → shed load / cached-stale response. Timeouts, health checks, fallback-rate metrics.

**9. In-memory queue is lossy and unobservable.**
Scenario: a restart/crash/autoscale loses queued invalidations (stale until TTL); queue exceeds 10k → silent drops; no consumer-lag metric → staleness is invisible.
Fix: durable queue + independent consumers + alerts on depth/drops/lag; periodic backfill/repair job for keys whose cached version lags the DB.

**10. Replica is the single read source, exactly when it's weakest.**
Scenario: misses and fallback traffic all hit the lagging replica during batch imports; replica overload worsens lag further — a feedback loop degrading the home page.
Fix: write-through + short TTL keep hot keys warm; single-flight; replicate/load-balance reads; keep hot keys off the miss path.

## Verdict

As designed, the design does not hold the 5-second requirement: silent queue drops (#1), commit-to-publish gap (#2), re-cache race (#3), replica-lag misses (#4), untracked writers (#5), and a 1h TTL (#6) each independently break the SLA. It also has no stampede/degradation story (#7–10).

Recommended shape: synchronous, versioned write-through SET in the commit path for hot keys + durable invalidation (outbox/Kafka/CDC) for all writes with retries and DLQ; version-guarded refill; short TTL + jitter as a safety net; per-key single-flight; graceful Redis degradation; metrics (queue depth, drops, consumer lag, miss rate) and a backfill job. With those changes, the replica remains a cold-path source for misses and the 5 s requirement becomes enforceable for hot keys via the synchronous write.

### Answer J

**Correctness & availability defects**

| # | Issue | Why it breaks the 5‑s requirement / availability |
|---|-------|--------------------------------------------------|
| 1 | **Asynchronous cache eviction** – the background consumer deletes the key *after* the write commit.  If the read occurs in the window between commit and deletion, users see the old price. |
| 2 | **Message drop in the in‑memory queue** – the queue drops entries once > 10 k messages are buffered.  A dropped “invalidate” means the key never gets evicted and stays cached for the 1‑hour TTL, so the stale price can persist for > 5 s (even > 1 h). |
| 3 | **Replica lag** – reads on cache miss hit a read‑replica that can be several seconds behind during batch imports.  Even with cache hit‑miss handling, the next cache miss may return stale data for a few seconds. |
| 4 | **TTL of 1 h** – if eviction never occurs the stale data can survive far longer than the 5‑s window. |
| 5 | **Hot‑key pressure** – 50 keys × 20 k RPS ≈ 1 M RPS.  A single Redis instance can’t sustain this, leading to evictions, throttling or failures, which in turn increases staleness or downtime. |
| 6 | **No read‑your‑own‑writes guarantee** – after an update, a request may hit the same key before the consumer runs, still reading the stale cache value. |

**Failure scenario (illustration)**  

1. Product price changed → write transaction commits on Postgres primary.  
2. Service publishes “invalidate `<key>`” to the in‑memory queue.  
3. Under load the queue already holds 10 k messages → this new message is dropped.  
4. The key remains in Redis (TTL still 1 h).  
5. 20 k RPS for this key keep hitting Redis, returning the stale price for the next hour.  
6. Requirement “new price visible within 5 s” is violated.  

**Fix**

1. **Immediate cache update** – skip the background queue entirely.  
   * On write commit, invoke a Redis Lua script that atomically:  
     1. Updates the key with the new price and a very short TTL (e.g., 10 s).  
     2. Or deletes the key outright.  
   * The script runs in the same transaction context (Postgres callback or side‑car) so that either both operations succeed or neither does.  
   * Guarantees that the key is removed or refreshed *before* any subsequent read can see stale data.

2. **Reduce TTL** – set a short TTL (≤ 10 s) on all cache entries; if a key isn’t refreshed it will expire quickly, keeping stale data < 5 s.

3. **Replica‑lag guard** – on a cache miss, read from the replica **only if** its replication delay is < 1 s; otherwise fall back to the primary.  
   * Add a small “stale‑while‑replicate” window (e.g., 1 s) to prevent reading a replica that is lagging during batch imports.

4. **Scale Redis** – use a Redis cluster/shard to handle 1 M RPS.  Hot keys can be pinned to specific shards or stored in a “hot‑key” namespace with higher replica count.

5. **Backpressure or retry** – if the cache update script fails (e.g., Redis unreachable), immediately fall back to reading from the primary to maintain availability.

**Result**

* Stale reads after a price change are bounded to the script’s short TTL (≤ 10 s) – satisfies the 5‑s requirement.  
* No queue‑drop risk; eviction is guaranteed.  
* Replica lag is mitigated by primary fallback.  
* Redis scaling ensures hot‑key throughput, preserving availability.

### Answer K

**Correctness defects**

* **Stale cache due to TTL + lost async invalidation**
Read path is cache-aside with TTL 1h + 0-5m jitter. The write path only *eventually* deletes the key via an in-memory queue. If the invalidation message is dropped or delayed, the old value stays in Redis for up to ~65 min. The requirement is “price visible within 5 s”. TTL alone cannot meet it.

* **Replica lag poisons the cache**
On a miss the service reads from a Postgres read replica and then `SET`s the value with a 1h TTL.
Replica lag is 50 ms normally, several seconds during batch imports.
* Write commits on primary → invalidation is published.
* A concurrent read misses Redis, reads the replica, which still has the old row, and writes that stale row back into Redis with a fresh 1h TTL.
The stale value is now cached for an hour, even though the primary is correct. This is a classic read-your-writes / cache poisoning problem.

* **Invalidation race / thundering herd**
`invalidate <key>` → background consumer `DEL` key in Redis.
If a read arrives just after the delete but before the key is repopulated, it will miss and repopulate from the replica. With replica lag the repopulated value can be stale again. With 50 hot keys at 20k RPS each, a single delete creates a stampede of ~20k concurrent misses hitting the replica at once.

* **No read-after-write guarantee**
Write commits on primary, then fire-and-forget invalidation. A client that reads immediately after a write may still be served from Redis with the old value, or may read the replica which is lagging. No version / timestamp check is done.

**Availability defects**

* **Non-durable, lossy invalidation channel**
Invalidation messages are published to an in-memory queue and dropped when >10 000 entries. Queue state is lost on process restart / rolling deploy. Under load the queue overflows, messages are silently dropped → cache entries are never invalidated.

* **Cache miss storm on hot keys**
50 hot keys × 20k RPS = 1M RPS. Deleting a hot key causes thousands of simultaneous misses to fan out to the read replica. The replica is already lagging during batch imports, so the storm increases latency and can cascade to timeouts / 5xx.

* **Single instance queue**
In-memory queue is per service instance. Invalidation published by instance A is only consumed by A’s background consumer. Other instances keep stale copies in their local Redis view and never receive the delete.

### Failure scenario

Batch import starts → replica lag grows to several seconds.
A price change is committed on primary. The service publishes `invalidate key`. The queue already holds >10k messages from previous writes, so the new message is dropped.
Redis still holds the old price with ~1h remaining TTL.
Readers continue to hit Redis and see the old price. When the TTL finally expires, a miss occurs, the replica is still lagging, so the stale price is written back into Redis with a fresh 1h TTL. Requirement of 5 s visibility is violated for hours.

If an invalidation *is* delivered, the hot key is deleted. 20k RPS instantly miss, all hit the lagging replica, replica load spikes, latency grows, further writes pile up in the queue, more messages are dropped → persistent staleness.

### Fix

* **Make invalidation synchronous and durable**
  * Delete the Redis key *synchronously* after the primary transaction commits, before returning to the client. Use a transactional outbox / two-phase commit: write a `price_updates` outbox row in the same Postgres transaction, then a separate worker reads the outbox and deletes Redis with at-least-once delivery via a persistent broker, e.g. Kafka/RabbitMQ, no drops, back-pressure instead of loss.
  * Alternative: write-through with versioning. Store a monotonic version/timestamp in Postgres and in Redis. On read, if Redis has a version older than a global watermark, force a refresh from primary. This bounds staleness.

* **Meet the 5 s SLA**
  * Shorten TTL to ≤5 s or use active invalidation only. With 1 h TTL you cannot meet 5 s. A practical compromise: TTL 30-60 s + immediate invalidation on write. Jitter remains for natural expiry but staleness is bounded by invalidation.

* **Prevent replica poisoning**
  * Populate cache only from primary, or wait for replica to be caught up before caching. Simpler: on a cache miss, read from primary for hot keys, or read replica *and* check a write timestamp/version; if the replica is behind, read primary.
  * Use single-flight / mutex for cache population: first request repopulates, others wait, preventing thundering herd.

* **Availability improvements**
  * Replace in-memory queue with a durable, shared message bus. No drops; apply back-pressure or shed load gracefully.
  * Add circuit breaker / rate limiting for replica reads on hot keys, pre-warm after invalidation with a single fetch.
  * Monitor replica lag and pause cache population when lag > threshold.

With synchronous delete + short TTL + persistent invalidation and stampede protection, price changes become visible within seconds and the cache cannot be poisoned by replica lag for an hour.

### Answer L

The workspace is empty — there's no code to inspect, so this is a design review of the described approach. Here's my review.

# Caching design review — catalogue reads + Postgres replica

**Bottom line first:** as designed, the 5-second freshness requirement cannot be met. Freshness depends on an async, lossy, in-memory invalidation queue plus a lagging read replica. Any queue drop, crash, race, or lag >5s pushes staleness to the 1-hour TTL (up to 65 min), and hot-key bursts can take down the replica.

## Correctness defects

**C1. Stale value re-cached after invalidation (read/delete race)**
- Scenario: price change commits at t=0; consumer deletes the key at t=50ms; replica lag is 3s (batch import). A request at t=1 misses the cache, reads the replica, gets the *old* price, and `SET`s it in Redis with a ~65-min TTL. Every request for that hot key then serves the stale price for an hour.
- Fix: don't rely on async deletion for freshness. Do a synchronous write-through (`SET` new value after commit, with retries), or make post-write reads bypass the replica (read from primary, or read-your-writes by key version). Idempotent deletes + a fresh re-read from a lagging replica will never guarantee 5s.

**C2. Read-miss path reads the lagging replica — lag can exceed 5s**
- Scenario: price change commits; invalidation deletes the key; a miss arrives during a batch import where lag is 6–8s; the replica returns the pre-change row; that stale row is cached for an hour. Even a *perfect* invalidation pipeline fails the requirement.
- Fix: bound staleness on read — track replica lag; if lag > threshold (e.g. 500ms), read from the primary for those keys. Or write-through Redis as the primary freshness source.

**C3. Queue overflow drops invalidation messages (>10,000 entries)**
- Scenario: a batch import commits 50k updates in a few seconds; each write enqueues an `invalidate <key>`; queue exceeds 10k; messages are dropped; the affected keys (including hot home-page keys) stay stale until TTL — up to ~65 min. Requirement fails exactly when load is highest.
- Fix: durable invalidation transport (Kafka/RabbitMQ) with retry, plus per-key coalescing/dedup (one message per key, last-wins). Better still: remove the queue from the freshness path (write-through).

**C4. In-memory queue is lost on restart/crash; commit↔publish crash window**
- Scenario: the instance restarts (or crashes) with 5,000 pending invalidations; the messages are gone; keys stay stale for a TTL. Same for a crash between commit and publish: the change is committed but the notification is never sent.
- Fix: durable queue with retries, or synchronous `SET`/`DEL` in the write path (commit → delete/update Redis in the same request, with retry). Optionally also publish a durable fallback for replay.

**C5. TTL backstop far too long**
- Scenario: any lost/raced invalidation = stale price visible for up to 65 minutes (1h + 0–5 min jitter). A 5-second requirement cannot be backstopped by a 1-hour TTL.
- Fix: short TTL (seconds to a few tens of seconds + jitter) as a backstop only; freshness must come from the write path. Also add a version/`updated_at` stamp to the cache entry so readers can sanity-check freshness.

**C6. Silent deletion failure in the consumer**
- Scenario: Redis is briefly unavailable when the consumer processes an invalidation; the delete fails and the message is dropped (not retried); the key stays stale until TTL.
- Fix: retry with backoff, durable queue, alert on consumer lag.

## Availability defects

**A1. Redis outage → full read traffic hits the Postgres replica**
- Scenario: Redis cluster is down; 50 hot keys × 20,000 rps = ~1M reads/s all fall through to the replica, which is sized for a fraction of that. Latency explodes, reads time out, the site is effectively down (writes still work).
- Fix: fail-open with bounded degradation — an in-process secondary cache (or stale-serve from a second layer), circuit breaker + rate limiting on miss path, scale/shard the replica, and serve stale with explicit staleness signaling rather than failing closed.

**A2. Hot-key stampede on invalidation/expiry**
- Scenario: a hot key is invalidated (or expires); thousands of concurrent requests for it all miss simultaneously; each reads the replica → a burst of ~20k identical DB reads per key; the replica spikes, and re-cached stale values are written (links to C1/C2).
- Fix: request coalescing / single-flight (one populator, others wait or serve stale), stale-while-revalidate (serve the expired/deleted value while a refresh happens in the background), and per-key locking.

**A3. Writes continue but freshness is silently lost under load**
- Scenario: queue at overflow; drops occur; writes succeed and return 200, so operators see healthy writes while users see stale prices indefinitely. This is an availability-of-freshness defect: the system looks up but is wrong.
- Fix: never drop — block/fail or persist the invalidation; monitor queue depth and dropped-message count with alerts; expose stale-serve metrics.

**A4. Commit-to-publish crash window / missed notification (rare but real)**
- Scenario: process dies between "commit" and "publish"; the change is live but no invalidation is ever sent. Stale for a TTL.
- Fix: durable outbox (write to a durable queue in the same unit of work / right after commit) or the synchronous write-through above. (Publishing *after* commit is the right ordering — keep it, but make the notification durable or synchronous.)

**A5. Read-miss path has no dedup**
- Scenario: a burst of 20k concurrent misses on a hot key (post-invalidation) all issue DB reads and SETs, multiplying DB load by the burst size.
- Fix: single-flight + short-TTL; also consider a negative-cache/versioned entry.

## Recommended shape of the fix
1. Writes: after commit, update Redis **synchronously** (write-through — new value, short TTL) with retry; optionally keep a durable, per-key-coalesced invalidation queue as the backstop.
2. Reads: read from the replica only when lag is below a threshold; otherwise read from the primary. Store `updated_at`/version in the cache entry. Serve stale from an in-process layer when Redis is down.
3. Short TTL (e.g. 10–60s + jitter) as a backstop, never 1h.
4. Stampede protection: single-flight + stale-while-revalidate on hot keys.
5. Observability: queue depth, dropped messages, consumer lag, replica lag, Redis-down fallback rate — alert on all of them.

With write-through plus primary-reads for post-change keys (or lag-checked reads), the "new price within 5 seconds" requirement is actually achievable; with the current design it is not, regardless of TTL.
