# Task an-04-failure-modes

## Prompt

Do a failure-mode analysis of this deployed system, then propose fixes in priority order.
  - A 3-node Raft cluster stores account balances. Two nodes are in zone A, one node is in zone B.
  - To raise throughput, nodes fsync the Raft log in batches every 100 ms; writes are acknowledged once
    a majority has appended them to the log in memory.
  - Reads are served by the leader using a leader lease of 10 s, based on each node's local clock (NTP).
  - Clients call `transfer(from, to, amount)` with a 2 s timeout and retry automatically on timeout.
  - Snapshots are taken every hour to the same disk as the log.
For each failure mode give the trigger, the effect on users, and the fix.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Zone A failure loses quorum (2 of 3 nodes in one zone): the cluster becomes unavailable; fix by placing nodes in 3 zones
2. Batched fsync with acknowledgement before durability: a correlated crash (zone power loss) loses acknowledged transfers; fix with fsync before ack or group commit
3. Lease reads depend on bounded clock drift: a paused/skewed old leader can serve stale balances after a new leader is elected; fix with clock-bound margins, read-index, or monotonic-clock leases
4. Client retries of a non-idempotent transfer can apply it twice; fix with request IDs / idempotency keys deduplicated in the state machine
5. Snapshots on the same disk as the log: one disk failure or full disk takes both; disk-full handling and snapshot off-node
6. Prioritises by impact (data loss and double transfers first) and states how to test each fix (fault injection, Jepsen-style checks)

## Answers

### Answer A

No code exists in `/work` — this is an analysis of the described architecture. Here's the failure-mode analysis, ordered by priority.

## Failure Mode Analysis

**Invariants the system should hold:** (1) committed transfers are durable; (2) each transfer applies exactly once; (3) reads are consistent; (4) cluster survives failure of any node or zone.

---

### 1. ACK before fsync — committed transfers lost (correctness)

- **Trigger:** A majority (both Zone A nodes) has an entry only in memory and the client is ACKed. Before the next 100 ms fsync batch lands, Zone A nodes (or the leader) crash — power event, kernel OOM, bad page. All durable copies of the entry are gone; a new leader will never see it.
- **Effect on users:** The user was told "success" but the transfer silently never happened. The sender's balance stays debited-in-memory only and never moves; the user sees a transfer that succeeded but didn't. Worse, if the user retries (believing it failed), the retry *does* apply — double debit.
- **Fix:** The leader must fsync its own log entry **before** sending the commit ACK (group-commit decision only when the leader's copy is durable). This bounds added latency at ~100 ms and restores Raft's durability contract. Pair with idempotency keys (see #2).

### 2. 2 s timeout + auto-retry without idempotency — duplicate transfers (correctness, worst financial outcome)

- **Trigger:** Any commit path exceeding 2 s: GC pause, fsync batch stall, cross-zone RTT spike, election. The client retries a transfer that already committed.
- **Effect on users:** Sender debited twice, receiver credited twice — real money moved twice. This is the most damaging failure in the system and is triggered by *routine* latency, not disasters.
- **Fix:** Client-generated idempotency key (UUID) on every `transfer`; server deduplicates within a retention window. Raise client timeout to comfortably exceed worst-case commit latency (5–10 s) with exponential backoff + jitter. This is the single highest-priority fix.

### 3. Zone A outage — loss of majority, total outage (availability)

- **Trigger:** Zone A power/cooling/network failure kills both of its nodes (or one Zone A node dies while the Zone B link is down). With 2+1 topology, any loss that removes one Zone A node *and* the Zone B node leaves 1 of 3 alive — no quorum. A Zone A outage alone leaves 1 of 3.
- **Effect on users:** Complete write outage; reads also die because the leader is lost. This is a zone-level failure — one of the most likely "real" incidents for a 2+1 split.
- **Fix:** Rebalance to 5 nodes: 3 in Zone A, 2 in Zone B. Then *either* zone alone holds a majority (3/5), and single-node failures anywhere are absorbed.

### 4. Leader lease based on NTP local clocks — stale/dual leaders (read consistency)

- **Trigger:** NTP failure or drift. An old leader that lost election still believes its 10 s lease is valid and keeps serving reads; or two leaders each believe they hold the lease.
- **Effect on users:** Reads served by a stale leader return old balances for up to 10 s after the real leader change (a user sees stale funds, acts on it). In the dual-leader case, different clients get different answers for the same balance.
- **Fix:** Stop basing read-safety on wall clocks. Use **ReadIndex** (leader verifies it still holds the lease via a fresh heartbeat round before serving the read) — no clock involvement at all. If leases must stay: duration ≪ election timeout, and a node must step down when NTP goes stale (unbounded skew ⇒ no lease at all).

### 5. Snapshots on the same disk as the log (durability/operability)

- **Trigger:** Disk failure → the node loses log *and* snapshot together. If the log was compacted past the last snapshot, the node can never rebuild and must be re-initialized. Also, the hourly snapshot write competes with log writes for the same disk (see #6).
- **Effect on users:** Loss of that node's data; if it was needed for quorum, the cluster goes down (compounds #3). A failed snapshot can also block log compaction, so surviving nodes fall further behind on replay.
- **Fix:** Snapshots to a **separate disk/volume** (different failure domain, different FS). Verify snapshot checksums before deleting the compacted log portion; snapshot state at a specific log index and only restore when that index matches.

### 6. I/O saturation → commit latency > client timeout → retry storm (availability)

- **Trigger:** Disk saturation — the hourly snapshot write on the same disk as the log, or general load — stalls the 100 ms fsync batches. Commit latency balloons past the 2 s client timeout.
- **Effect on users:** Client timeout storm: every client retries, amplifying load, which stalls the disk further (positive feedback). With non-idempotent retries (#2), the storm also creates duplicate transfers.
- **Fix:** Split snapshot storage (#5); adaptive flush interval / backpressure under I/O saturation; alerting on p99 commit latency. The idempotency fix (#2) makes any remaining retry storm safe.

### 7. Leader failure — election window with stale reads (availability, minor)

- **Trigger:** Leader crash; the 10 s lease overlaps the election period.
- **Effect on users:** Reads blocked or served stale for up to ~10 s; writes blocked for the election timeout. Low severity given the other fixes.
- **Fix:** Short randomized election timeouts (~100–300 ms) and ReadIndex-based reads (#4) eliminate the stale-read window.

---

## Priority Order

| # | Failure mode | Why this priority |
|---|---|---|
| **P1** | In-memory ACK + non-idempotent retry → lost/duplicate transfers | **Money integrity** — triggered by routine latency, not disasters. Fix: fsync-before-ACK on leader + idempotency keys + longer client timeout with backoff. |
| **P2** | 2+1 zone split — zone outage = total outage | Highest-probability catastrophic availability event. Fix: 5-node (3+2) topology. |
| **P3** | NTP-clock leader lease — stale/dual leader reads | Read consistency; NTP failures are common in real deployments. Fix: ReadIndex (no clocks). |
| **P4** | Snapshots on the same disk as log | Node-level data loss; compounds P2. Fix: separate storage volume, checksums, index-anchored snapshots. |
| **P5** | I/O saturation → retry storm | Mitigated by P1/P4 fixes; still worth backpressure + latency alerting. |
| **P6** | Leader-fail election window + stale reads | Minor availability/consistency hiccup; covered by P3/P1 fixes. |

**Bottom line:** the two most dangerous interactions are *durable-looking ACKs that aren't durable* and *automatic retries that aren't idempotent* — together they turn any ordinary latency into double-spent money. The 2+1 zone split is the second biggest risk: one zone event takes the whole system down. Fix P1 first (data correctness), then P2 (availability architecture), then P3 (read consistency).

### Answer B

# Failure-Mode Analysis: 3-Node Raft Balance Store

I'll go in priority order — each failure mode has a **trigger**, **user-visible effect**, and **fix**, ordered by severity (data loss and correctness first, availability and performance after).

---

## P0 — Silent data loss on acknowledged writes

**Trigger:** A node (or the majority in memory) crashes / loses power / reboots within the ≤100 ms window after a write was acknowledged. Ack requires only *append to memory* on a majority, and the fsync is deferred up to 100 ms.

**Effect:** Acknowledged balance transfers are lost. Worse, a restarted node can **diverge** — its truncated log conflicts with the leader's, and a re-election can commit a *different* history. Users see transfers "disappear" or balances that contradict the bank's statement. This is silent corruption, not just lost writes.

**Fix:**
- Ack only after the record is **fsynced** (or at minimum, persisted to non-volatile storage) on a majority. The 100 ms batch is a latency/throughput hack that directly trades durability for it.
- If throughput is the goal, use **group commit**: batch fsyncs across many concurrent writes so the batch amortizes cost, but keep the ack barrier at flush completion. Or use WAL-on-SSD with `fdatasync` per commit and rely on the disk's write cache with `FUA`/battery backup.
- Keep fsync interval far below the ack horizon, or eliminate deferred fsync entirely for committed entries.

---

## P1 — Duplicate transfers (double-spend) on timeout retry

**Trigger:** Client calls `transfer()` with a 2 s timeout and **automatically retries**. The original request may have committed successfully but the response was lost/slow (leader change, partition, GC pause, overload). The retry is a second, distinct `transfer`.

**Effect:** Users are **charged twice**. At scale this becomes a correctness incident: wrong balances, customer complaints, and potential regulatory/reconciliation problems. The 2 s timeout makes this likely under any transient latency spike.

**Fix:**
- Make transfers **idempotent**: client generates a unique request ID (or `(from, to, idempotency_key)`), server stores committed request IDs (in the Raft log / a dedup table) and replays the original result instead of re-executing.
- Return the *original* result on duplicate, so retries are safe and clients can distinguish "already done" from "failed."
- Increase timeout and use **exponential backoff with jitter** so the 2 s deadline doesn't fire under transient GC/leader-election pauses (Raft election alone can exceed 2 s if tuned loosely).

---

## P2 — Stale / incorrect reads from the leader lease

**Trigger:** Leader lease is 10 s based on **local clocks with NTP**. A leader suffers a GC pause, VM migration, or NTP drift > lease margin, or a partition isolates it while it believes it still holds the lease. Clients read from a leader that is no longer the committed leader, or the old leader serves reads against a log it can no longer extend.

**Effect:** Users read **stale balances** (money they already sent shows as present) or a **split-brain read view**. Combined with P1, stale reads can mislead clients into re-issuing transfers.

**Fix:**
- Replace local-clock leases with **ReadIndex / CheckIndex** (leader confirms it's still leader via a quorum round-trip or heartbeat) before serving linearizable reads, or use **lease + monotonic clock sanity checks** with a safety margin well under the lease (e.g., 1 s margin, lease ≤ 5 s).
- On any clock-sanity violation or step in NTP, the leader must **immediately step down**.
- If reads must be fast, use ReadIndex with a small quorum round-trip rather than relying purely on wall-clock leases.

---

## P3 — Snapshots co-located with the log on the same disk

**Trigger:** Disk failure, or a bad deploy that corrupts/truncates the log directory. Snapshots are taken hourly to the **same disk**.

**Effect:** A single disk failure destroys both the live log *and* the most recent recovery point. Recovery is impossible or loses up to an hour of state. Given P0 (acked writes not fsynced), a crash may lose more than the snapshot window anyway.

**Fix:**
- Write snapshots to **separate durable storage** (different physical device, or object storage / replicated storage).
- Keep a **chain of snapshots** and retain enough WAL to replay from the last snapshot; verify snapshots periodically (checksum + restore test).
- Increase snapshot frequency or make it on-demand for high-change accounts, but the primary fix is **separation of failure domains**.

---

## P4 — Cluster availability asymmetry (zone placement)

**Trigger:** Zone A (2 nodes) fails. Only the zone B node remains — **no majority** (need 2 of 3).

**Effect:** The entire cluster becomes **unavailable for writes** until zone A recovers. Users get timeouts and failed transfers. Conversely, losing zone B (1 node) is fine. This means the *larger* zone is the single point of availability failure.

**Fix:**
- Redeploy across **3 zones** (one node per zone) or **5 nodes across 3+ zones** so no single zone takes a majority.
- If only 3 nodes are possible, accept that losing 2 nodes = outage, and make the deployment topology explicit: prefer 1 node per AZ with a 3rd as a witness/arbiter.
- Add **automatic failover/alerting** on leader changes and quorum loss so ops responds before users hammer retries.

---

## P5 — Leader election / re-election storms under load

**Trigger:** 100 ms fsync batching + 2 s client timeout + automatic retries + a slow follower or network jitter causes elections to fire repeatedly, or the leader is overwhelmed.

**Effect:** Write latency spikes, timeouts cascade, clients retry (amplifying P1), and the cluster may flap between leaders. Users see intermittent failures that are hard to diagnose.

**Fix:**
- Tune election/heartbeat timeouts relative to actual p99 latency; add **request throttling / admission control** so retries don't amplify.
- Ensure the fsync batch path doesn't block the Raft commit path; decouple append, fsync, and apply into separate stages with bounded queues.
- Add metrics on election frequency, fsync latency, and retry rate; alert on thresholds.

---

## P6 — Read-your-writes / consistency across the lease window (minor but real)

**Trigger:** Client writes, then immediately reads from a *different* node (or the leader after a lease handover) within the lease/staleness window.

**Effect:** User sends money, then checks balance and sees the old value — confusing UX.

**Fix:** Route reads to the leader (or use ReadIndex), and/or provide a **session/consistency token** so clients pin to a consistent view. Document the consistency guarantee.

---

## Summary table

| Priority | Failure mode | Root cause | Severity | Primary fix |
|---|---|---|---|---|
| P0 | Acked writes lost / divergence | Ack on memory append, deferred fsync | Data loss | Fsync before ack; group commit |
| P1 | Double transfers | Retry + non-idempotent `transfer` | Correctness | Idempotency keys + dedup |
| P2 | Stale reads / split-brain reads | Local-clock leader lease | Correctness | ReadIndex/CheckIndex, clock checks |
| P3 | Snapshot+log lost together | Same-disk snapshots | Durability | Separate storage for snapshots |
| P4 | Outage on zone A loss | 2/3 nodes in one zone | Availability | Rebalance zones / arbiter |
| P5 | Election storms, retry amplification | Timing + no admission control | Availability | Tune timeouts, throttling |
| P6 | Stale reads after write | Lease/staleness window | UX | Read-your-writes routing |

**Biggest single win:** fix P0 (durability) and P1 (idempotency) first — they're the only two that cause *silent wrong results*, which are far worse than downtime. P2–P4 are availability/recovery issues that users tolerate better than lost or duplicated money.

### Answer C

The workspace is empty, so this is a pure architecture review. Here's the failure-mode analysis and the fix plan.

---

# Failure-Mode Analysis: 3-Node Raft Balance Store

## F-1. Zone A outage destroys quorum (availability)
- **Trigger:** Zone A loses both nodes (power, network partition, rack failure). Zone B's single node cannot form a majority (1/3).
- **Effect:** No leader, no quorum → all writes and reads fail. Every `transfer` times out and retries forever. Total outage until a zone is restored.
- **Fix:** 3 nodes, one per zone (or 5 nodes across 3 zones). Never put 2/3 of the quorum in one zone.

## F-2. Acked writes lost before fsync (silent data loss) ⚠️ worst
- **Trigger:** Power loss / kernel panic / node crash on a majority of nodes inside one 100 ms batch window (zone-wide event, bad update, disk-full reboot).
- **Effect:** Transfers acknowledged to clients vanish. Debits persist while credits don't (or vice versa) → balances become internally inconsistent, money appears/disappears. This also **violates Raft's commitment safety**: entries "committed" by memory-append can disappear after a crash, so the election-safety argument no longer holds.
- **Fix:** Ack only after `fdatasync` on a majority (or keep group-commit but make fsync part of the commit path). Never ack on memory append.

## F-3. Client retry without idempotency → duplicate transfers
- **Trigger:** Any commit latency > 2 s: leader election, 100 ms batch stall, disk hiccup, GC pause. The write committed but the client timed out.
- **Effect:** Automatic retry executes the transfer a second time → users double-charged. 2 s is too short relative to (100 ms batch + election timeout + RTT), so this fires constantly under degradation.
- **Fix:** Client-generated idempotency keys with server-side dedup; raise timeout above worst-case commit latency; exponential backoff with jitter.

## F-4. Clock-based leader lease → split-brain / stale reads
- **Trigger:** NTP steps backward, VM suspend/live-migration, long GC/STW pause (> 10 s), or clock skew > lease window. A frozen or drifted leader wakes up believing its lease is valid while a new leader was elected.
- **Effect:** Stale reads (balances shown as pre-transfer → double-spend appearance); worst case, two nodes both serving writes. A 10 s lease vs. typical ~1 s election timeout gives no safety margin.
- **Fix:** Use ReadIndex (quorum-confirmed reads) or lease bounded well below the election timeout with a safety factor; use a monotonic clock; NTP in slew mode only; never let lease duration exceed the election timeout.

## F-5. Hourly snapshot on the same disk as the log
- **Trigger:** Snapshot I/O storm every hour saturates the shared disk → 100 ms fsync batches stall for seconds → 2 s client timeouts fire → retry storm → election churn.
- **Effect:** Predictable hourly latency/availability dips; a single disk failure loses both log and snapshot → unrecoverable.
- **Fix:** Separate device (or object storage) for snapshots; incremental + throttled snapshots; never compete with log fsync.

## F-6. Non-atomic transfer / no single-command transaction
- **Trigger:** `transfer` implemented as two Raft commands (debit, then credit); crash between them.
- **Effect:** One side lost → invariant broken (money created/destroyed).
- **Fix:** Make the whole transfer a single Raft command applied atomically.

## F-7. Retry amplification under degradation
- **Trigger:** F-2/F-4/F-5 cause timeouts; every client retries in lockstep.
- **Effect:** Load spike → more timeouts → possible cluster-wide instability (thundering herd).
- **Fix:** Jittered exponential backoff, circuit breaker, client-side dedup window.

---

# Fixes in Priority Order

| # | Priority | Fix | Why first |
|---|----------|-----|-----------|
| 1 | **P0** | **Ack after fsync on majority** (remove memory-ack batching, F-2) | Silent, acknowledged-money loss is the worst outcome and also breaks Raft's safety proof. |
| 2 | **P0** | **Idempotency keys + longer timeout + backoff** (F-3, F-7) | Duplicate charges are user-visible money bugs that fire on every latency spike; cheap to add. |
| 3 | **P1** | **Rebalance topology: 3 zones × 1 node (or 5 nodes)** (F-1) | Removes the zone-A single-point-of-failure for quorum. |
| 4 | **P1** | **Replace clock lease with ReadIndex; bound lease < election timeout; NTP slew only** (F-4) | Eliminates split-brain/stale-read window. |
| 5 | **P1** | **Move snapshots to a separate device; incremental + throttled** (F-5) | Kills the hourly latency cliff and the shared-disk loss mode. |
| 6 | **P2** | **Single-command atomic transfer** (F-6) | Guarantees the balance invariant even under crash. |

**Quick wins if you can only do two things:** #1 (fsync-before-ack) and #2 (idempotent retries) — together they cover both money-destroying failure modes.

### Answer D

I'll analyze this system by first examining the key components and their interactions, then building a comprehensive failure-mode analysis.

# Failure-Mode Analysis: 3-Node Raft Account Balance System

## System Architecture Summary

| Component | Configuration | Key Risk Vector |
|-----------|--------------|-----------------|
| Raft cluster | 3 nodes (2A + 1B) | Zone imbalance, quorum fragility |
| Log durability | Batch fsync every 100ms, memory ack | Data loss window |
| Read path | Leader lease (10s, NTP) | Clock skew, stale reads |
| Client API | `transfer()`, 2s timeout, auto-retry | Duplicate execution |
| Snapshots | Hourly, same disk as log | Co-location failure, data loss |

---

## Failure Mode 1: Zone A Outage (Quorum Loss)

**Trigger:** Zone A (containing 2 of 3 nodes) becomes unreachable—network partition, power failure, or datacenter-level outage.

**Effect:** 
- The 2 nodes in Zone A form a majority (2/3), but the single node in Zone B cannot form a quorum alone.
- If Zone A nodes lose connectivity to each other (split within the zone), the entire cluster loses quorum. **Reads and writes become unavailable.**
- If Zone A remains intact but unreachable from Zone B, the cluster continues operating with 2/3 majority—**this is survivable**, but the loss of Zone B means the system is one additional failure away from total outage.

**Fix:** 
- **Immediate:** Redeploy to 5 nodes across 3 zones (2A + 2B + 1C) or use a 3-zone deployment (1 node per zone) to tolerate any single-zone failure.
- **Alternative:** If zone placement is fixed, add a witness/arbiter node in a third zone to break ties and provide quorum flexibility.

---

## Failure Mode 2: Leader Lease Violation via Clock Skew

**Trigger:** 
- NTP drift on the leader node exceeds the lease safety margin (typically <1s).
- Leader experiences a long GC pause or scheduling delay >10s, causing its lease to expire while it still believes it's leader.
- Clock rollback or leap-second handling bugs.

**Effect:** 
- A stale leader continues serving reads with outdated state.
- A new leader may have been elected and accepted writes, but the old leader serves **stale balances to clients**.
- Clients see incorrect account balances, potentially authorizing transactions against insufficient funds.

**Fix:** 
- **Replace lease-based reads with ReadIndex protocol:** Leader confirms it's still leader by contacting a majority before serving reads. This eliminates clock dependency for read safety.
- **If leases are retained:** Use hybrid logical clocks (HLC) and add a safety margin (e.g., 5s lease with 1s clock uncertainty). Monitor NTP offset continuously and reject leadership if offset >100ms.

---

## Failure Mode 3: Duplicate Transfers from Client Retry

**Trigger:** 
- Client sends `transfer()`, leader processes it and commits to Raft log, but response is lost (network timeout).
- Client retries with same parameters within the 2s window.
- Leader has already applied the transfer; retry causes **double execution**.

**Effect:** 
- Account debited/credited twice for a single client intent.
- Financial inconsistency; requires manual reconciliation.

**Fix:** 
- **Implement idempotency keys:** Client generates a unique request ID; leader stores it in the Raft log and checks for duplicates before applying.
- **At-least-once + deduplication:** Use a write-ahead intent log with client-generated UUIDs. Reject retries with the same key.
- **Timeout tuning:** Increase client timeout to 5s with exponential backoff, but this is a mitigation, not a fix.

---

## Failure Mode 4: Data Loss from Batched fsync + Memory Ack

**Trigger:** 
- Leader acknowledges write after majority appends to memory (no fsync).
- All majority nodes crash before the 100ms fsync batch completes.
- Power loss or kernel panic across the majority.

**Effect:** 
- **Acknowledged transactions are lost.** Clients received success responses, but the Raft log on disk doesn't contain them.
- Balance inconsistencies: funds appear to be transferred but aren't persisted.

**Fix:** 
- **Acknowledge only after fsync:** This reduces throughput but guarantees durability. Batch fsync is acceptable *only if* ack is delayed until the batch is persisted.
- **Group commit with fsync barrier:** Use `io_uring` or `fdatasync` with explicit barrier before ack.
- **If throughput is critical:** Use a separate WAL device with battery-backed write cache, and fsync to NVRAM before ack.

---

## Failure Mode 5: Snapshot/Log Co-location Failure

**Trigger:** 
- Hourly snapshot written to same disk as Raft log.
- Disk failure, filesystem corruption, or accidental deletion.

**Effect:** 
- **Both the log and the latest snapshot are lost.** 
- Recovery requires replaying from the *previous* snapshot (up to 1 hour of data loss) or manual reconstruction.
- If the disk is the same physical device, a single hardware failure destroys all persistence.

**Fix:** 
- **Write snapshots to a separate device:** Use a dedicated backup disk or object storage (S3, GCS).
- **Incremental snapshots:** Only capture log entries since the last snapshot to reduce I/O.
- **Snapshot verification:** After writing, verify checksums and retain multiple generations (e.g., last 24 hours) on separate media.

---

## Failure Mode 6: Zone B Node Failure (Single Point of Failure)

**Trigger:** 
- The sole node in Zone B crashes or becomes unreachable.

**Effect:** 
- Cluster operates with 2/3 nodes (Zone A), which is a quorum—**writes continue**.
- However, if one Zone A node also fails, the cluster loses quorum. **No redundancy remains.**
- Read latency may increase if leader is in Zone B and fails (leader election required).

**Fix:** 
- **Add a third zone** with at least one node (see Failure Mode 1).
- **If constrained to 2 zones:** Accept that this is a 2-failure-tolerant system only if zones are independent. Document this limitation explicitly.

---

## Priority-Ordered Fix Recommendations

| Priority | Fix | Rationale |
|----------|-----|-----------|
| **P0** | Implement idempotency keys for `transfer()` | Prevents financial inconsistency (duplicate transfers). Highest business risk. |
| **P0** | Separate snapshot storage from Raft log disk | Prevents catastrophic data loss from single disk failure. |
| **P1** | Replace leader lease reads with ReadIndex | Eliminates clock skew vulnerability; ensures linearizable reads. |
| **P1** | Redeploy to 3 zones (1 node per zone) or 5 nodes (2+2+1) | Eliminates single-zone failure vulnerability. |
| **P2** | Delay ack until fsync completes | Guarantees durability of acknowledged writes. |
| **P2** | Add zone arbiter/witness node | Provides quorum flexibility without full redeployment. |
| **P3** | Implement incremental snapshots with verification | Reduces backup window and catches corruption early. |
| **P3** | Tune client timeout + exponential backoff | Mitigates duplicate risk while P0 fix is deployed. |

---

## Critical Path Analysis

The **most dangerous interaction** is between Failure Modes 3 and 4:

```
Client sends transfer() → Leader acks after memory append → 
Client times out, retries → Leader has already committed but 
majority crashes before fsync → Transaction lost AND retry 
may have been committed → Double-spend or lost funds
```

This compounding failure requires **both** idempotency keys **and** fsync-before-ack to fully resolve. Deploying only one leaves a window where financial inconsistency is possible.

### Answer E

# Failure-Mode Analysis: Raft Account-Balance Cluster

I'll analyze each failure mode by trigger → effect → fix, then consolidate fixes by priority.

---

## P0 — Correctness / data-integrity failures

### FM1: Acknowledged writes lost (fsync-before-ack violation)
- **Trigger:** Write is appended to the log in memory on a majority and acked to the client. Within the ≤100 ms window before the batch fsync, the leader (or the majority of nodes holding it) crashes or loses power. Those entries were never durable. On restart/election, the new leader's log may not contain them, and Raft's commit rule can cause them to be overwritten or simply absent.
- **Effect on users:** A `transfer` returns success, the client shows the balance updated, but the money never moved — or moves later/differently after recovery. Silent loss of acknowledged financial transactions; bookkeeper divergence. This is the classic "ack-before-persist" data-loss bug (Raft paper §5.4 / FLP-style durability violation).
- **Fix:** **Only ack after the entry is fsynced on a quorum.** Keep batching, but change the ordering: append → group-commit fsync → replicate → ack once a majority has *persisted* it. Batching still gives throughput; you lose nothing except the unsafe 100 ms window. If latency is a concern, use adaptive group commit (flush on N entries *or* T ms, whichever first) and consider NVRAM/`O_DIRECT` + `fdatasync` tuning.

### FM2: Non-idempotent client retries → double transfers
- **Trigger:** Client calls `transfer` with a 2 s timeout; the commit actually succeeds but the ack is lost/slow (leader crash mid-commit, network partition, slow fsync batch). The client auto-retries. There is no idempotency key.
- **Effect on users:** The same transfer executes twice — double debit/credit. Under retry storms this compounds. This is the most user-visible money bug in the system.
- **Fix:** Make transfers **idempotent**: client attaches a unique transaction/operation ID; the leader stores applied-op IDs (in the Raft log or a dedup table in the state machine) and rejects duplicates. Add exponential backoff + jitter to retries so a slow cluster isn't hammered into a livelock. Also consider a retry budget so timeouts don't amplify load.

### FM3: Leader-lease reads violate linearizability
- **Trigger:** NTP clock skew, or a VM/host pause (migration, GC/stop-the-world, snapshot I/O stall) exceeding the 10 s lease on the old leader. The old leader still believes it holds the lease and serves reads; a new leader has meanwhile committed writes. Alternatively, the lease is granted based on heartbeats that stopped arriving during a partition, and the clock assumption is wrong.
- **Effect on users:** **Stale reads** — a user sees an old balance, e.g., transfers from an account that's already been drained, or double-spends visible across sessions. In a banking context this is a correctness incident, not just a UX bug.
- **Fix:** Don't serve linearizable reads purely off local clocks. Options, in increasing cost: (a) ReadIndex / lease extension with quorum confirmation before serving reads; (b) if you must use leases, require the lease duration ≪ election timeout, subtract the maximum clock-uncertainty bound from the lease, and verify leadership via heartbeats to a quorum; (c) detect and fence on any clock-step (NTP `step` vs `slew`) event. Also bound pause sensitivity: cap max pause via runtime config and treat "clock moved backwards/forwards abruptly" as lease-invalidating.

---

## P1 — Availability failures

### FM4: Zone A loss = full cluster outage
- **Trigger:** Both nodes in zone A fail (zone power/network event). The remaining zone-B node is a minority; no leader can be elected; the cluster goes read-only/unavailable.
- **Effect on users:** Complete write and read outage for the account store until zone A recovers or manual reconfiguration (which itself risks split-brain if done carelessly). With a 2-1 spread, losing *one* zone-A node still leaves a quorum (fine), but losing the *zone* is fatal.
- **Fix:** Adopt **5 nodes across 3 zones** (tolerates one full zone + one node), or at minimum 3 zones with 1 node each and accept 1-zone loss = outage with a documented, rehearsed manual-recovery procedure. Add alerting on quorum loss and automatic (but gated) reconfiguration tooling. Short term: document the RTO and keep zone-A recovery as the primary play.

### FM5: Leader lease + slow batched commits → timeout/retry storm
- **Trigger:** The 100 ms fsync batching, snapshot I/O contention, or a slow disk pushes commit latency past the 2 s client timeout under load. Clients time out and retry (see FM2), amplifying load exactly when the cluster is slowest.
- **Effect on users:** Elevated latency, cascading timeouts, possible livelock; combined with FM2, more double-transfers.
- **Fix:** Right-size the client timeout to p99.9 commit latency; adaptive batching; backpressure/rate limiting; server-side dedup (FM2 fix) makes retries harmless rather than harmful.

---

## P2 — Performance / durability-of-recovery failures

### FM6: Snapshot on the same disk as the log
- **Trigger:** Hourly snapshot competes for the same disk's I/O bandwidth as log fsyncs; or the disk fails/corrupts.
- **Effect on users:** Periodic latency spikes at snapshot time (worse if a snapshot stalls the leader); on disk loss, you lose **both** the log and the snapshot — unrecoverable state, not just slow.
- **Fix:** Write snapshots to **separate storage** (different disk, ideally remote/object storage), snapshot asynchronously with throttling, and verify snapshot integrity. Keep the log on its own fast, durable device. Consider periodic snapshot + ship-to-offsite so a single disk failure doesn't destroy recovery data.

---

## Consolidated fix priority

| Priority | Fix | Failure modes addressed |
|---|---|---|
| **P0** | Ack only after quorum fsync (keep group commit, fix ordering) | FM1 (lost acked writes) |
| **P0** | Idempotency keys + server-side dedup; backoff/jitter on retries | FM2 (double transfers) |
| **P1** | Replace naive local-clock lease with ReadIndex/quorum-confirmed reads (or strict lease bounds + clock-step fencing) | FM3 (stale reads) |
| **P1** | Re-architect to 3 zones / 5 nodes (or 3-zone 1-each) with rehearsed recovery + quorum-loss alerting | FM4 (zone outage) |
| **P2** | Tune timeout to p99.9, adaptive batching, backpressure | FM5 (retry storms) |
| **P2** | Snapshots to separate/remote storage, async + verified | FM6 (I/O contention, unrecoverable disk loss) |

**One-line summary:** the system is currently *unsafe for money* — it can silently lose acknowledged transfers (FM1) and duplicate them on retry (FM2). Fix those two before anything else; everything else is availability and performance.

### Answer F

No repo is checked out, so I'll analyze the system exactly as described. Here is the failure-mode analysis, ordered by priority for a system that holds money.

---

## P0-1: Writes ACKed before the log is durable (batched 100 ms fsync)

**Trigger:** Power loss, kernel crash, or disk failure on any node in the window between "majority appended in memory" and the next fsync batch (up to 100 ms). The worst case is a Zone A power event: both nodes that ACKed the write die before fsync, and the lone Zone B node also hasn't fsynced.

**Effect on users:** A `transfer` returns **success** to the client, but no durable copy of the entry exists. After crash/recovery the money is silently gone — balances don't add up, and the client never retries (it got a 200). This is silent, unbounded financial loss, not just downtime. It also violates Raft's durability semantics: the entry was "committed" but never persisted.

**Fix:**
- ACK to the client only after the log entry is **durable on a majority** of nodes (fsynced), not merely appended in memory.
- You may keep 100 ms batching for throughput, but the ACK must wait for the fsync of the batch containing the entry (adds ≤100 ms latency — well within the 2 s client timeout).
- On clean shutdown, always flush/fsync before exiting.
- Consider fsync-per-entry (or per small batch) if the storage is an SSD; the 100 ms batch is not worth losing money for.

## P0-2: Non-idempotent transfers + auto-retry on 2 s timeout

**Trigger:** The server commits and applies the transfer, but the ACK doesn't reach the client within 2 s (fsync stall, GC pause, leader re-election during a zone partition, slow network). The client's automatic retry then re-sends the same transfer.

**Effect on users:** **Double debit** — the customer loses `amount` twice. This compounds during incidents: every zone failure or long election produces bursts of client timeouts and retries that land as duplicates once the cluster recovers.

**Fix:**
- Make transfers idempotent: client supplies a transfer id (or server assigns one); the server records the id in the Raft log and applies the transfer at most once per id. The Raft log is the source of truth, so deduplication is exact across restarts and failovers.
- Raise the client timeout to comfortably exceed worst-case commit+ACK latency (e.g., 5 s) and retry with backoff instead of immediate retry.
- (P0-1 is necessary but not sufficient: even with full durability, a lost/slow ACK still triggers the retry, so idempotency is required either way.)

## P1-3: 2+1 zone layout — a Zone A failure takes the whole cluster down

**Trigger:** Zone A loses power/connectivity (fire, region outage, cable cut). Only the 1 Zone B node remains → no majority → no leader can be elected → **no reads, no writes at all**.

**Effect on users:** Total outage. Clients time out (2 s) and retry; when Zone A recovers, a wave of duplicate attempts hits the cluster (see P0-2). A 3-node cluster can only survive single-node failures, not zone failures.

**Fix:**
- Run 5 nodes: 3 in Zone A, 2 in Zone B. A Zone B failure is tolerable; a Zone A failure becomes an outage (acceptable for most designs) and a Zone B loss no longer removes zone redundancy.
- If you must survive *both* zones, you need 4+3 (7 nodes) — a 3+3 split is a permanent tie and can never elect a leader.
- Preferably also pin the leader to Zone A (the majority zone) so the hot path lives in the zone with the majority.

## P1-4: 10 s leader lease based on local NTP clocks

**Trigger:** NTP failure or skew: a stale leader whose clock runs fast (or an NTP step) believes its lease is still valid while it is actually partitioned or has been replaced; conversely a slow clock expires the lease early and causes election churn. Note the NTP server may itself live in Zone A, so a Zone A failure degrades the only surviving node's clock.

**Effect on users:** **Split-brain reads.** The old leader keeps serving reads for up to 10 s after a new leader is elected, returning pre-failover balances. Clients see inconsistent values (stale balance, read-your-writes violations) and two leaders can appear to answer the same read differently.

**Fix:**
- Prefer a **ReadIndex-style read** (leader proposes a no-op, serves the read only after it's committed): no wall clock needed at all.
- If you keep lease-based reads: make the lease a small fraction of the election timeout (e.g., 100 ms lease vs 1 s election timeout), step down immediately upon seeing a higher term, and monitor NTP skew with hard bounds (reject the lease if drift exceeds a threshold).

## P2-5: Snapshots on the same disk as the Raft log

**Trigger:** The disk holding the log fails — and with it the hourly snapshot. Because the log is normally truncated by snapshots, a node whose log is truncated and whose snapshot is gone **cannot rebuild itself** from the remaining cluster; it must be fully replaced. An interrupted snapshot write can also leave a torn/corrupt snapshot.

**Effect on users:** Loss of one node, with no automatic recovery. If the lost node is the only Zone B node, the cluster degrades to a 2+0 layout and becomes extremely fragile. A corrupt snapshot can make a node join with stale/wrong balances → inconsistent reads.

**Fix:**
- Write snapshots to a **separate disk/volume** (different failure domain) from the log, and atomically publish them (write to a temp file, then rename).
- Keep the log's own disk sized for log retention plus headroom so snapshots can't fill it up.

## P3-6: Snapshot + fsync batch I/O contention on one disk

**Trigger:** The hourly snapshot write (plus its fsync) saturates the same disk the Raft log uses; the batched fsync stalls and commit latency spikes. Alternatively, the snapshot grows until the log's disk is full.

**Effect on users:** Commit latency exceeds the 2 s client timeout → client retries → duplicate-transfer risk (P0-2). Disk full → log appends fail → cluster degrades or fails over.

**Fix:**
- Move snapshots to separate storage (same fix as P2-5).
- Monitor disk utilization and fsync latency; alert when p99 commit latency approaches a fraction of the client timeout.

---

## Summary of priority

| # | Mode | Severity | Key fix |
|---|------|----------|---------|
| P0-1 | ACK before fsync | Silent money loss | ACK only after durability on a majority |
| P0-2 | Retry without idempotency | Double debit | Idempotency keys in the Raft log; longer timeout + backoff |
| P1-3 | 2+1 zones | Full outage | 3+2 (or 4+3 if both zones must survive) |
| P1-4 | 10 s clock-based lease | Stale/split-brain reads | ReadIndex reads or short lease + bounded NTP skew |
| P2-5 | Snapshot on log disk | Unrecoverable node | Snapshot on separate disk, atomic rename |
| P3-6 | I/O / disk-space contention | Latency spikes, timeouts | Separate storage, monitoring |

One cross-cutting note: P0-1 and P0-2 must be fixed together — durability prevents lost writes, but only idempotency prevents the retry mechanism itself from destroying funds. For a balances system, I'd also add end-to-end reconciliation (ledger totals checked against the cluster's committed log) so that any residual loss is detected immediately rather than discovered later.
