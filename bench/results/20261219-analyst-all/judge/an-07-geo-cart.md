# Task an-07-geo-cart

## Prompt

Design the data layer for a shopping cart served from 3 regions (US, EU, Asia). Facts:
  - Inter-region round-trip times are 80–150 ms.
  - Cart writes must complete in under 50 ms at p99, measured at the client's region.
  - A user can edit the same cart from two devices in different regions at the same time.
  - An item the user removed must never reappear, but the user may add it again later.
  - Checkout must not sell more units than are in stock.
Cover the replication model, conflict resolution, the checkout path, and garbage collection.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Notices the 50 ms budget is below cross-region RTT, so cart writes cannot use synchronous cross-region consensus; uses local writes with asynchronous multi-region replication
2. Uses an observed-remove set (OR-Set) or equivalent CRDT with unique add tags, so removes win over the adds they observed and re-adds still work; explains why LWW or a 2P-set fails
3. Checkout/inventory uses a stronger path (single-home leader per SKU, consensus, or reservations/escrow), accepting higher latency there
4. Quantity changes handled correctly (e.g. per-item counters or a map CRDT), not just set membership
5. Tombstone/metadata garbage collection only after causal stability (all replicas have seen it), with a bound on growth
6. Covers region failure and partitions: carts keep working locally, convergence after heal, and tests for it

## Answers

### Answer A

I don't have a file-write tool available (only `read`, `grep`, `find`, `ls`), so the design itself is the deliverable — here it is in full.

---

# Multi-Region Shopping Cart — Data Layer Design

## 0. Requirements (restated)
- **Regions:** US, EU, Asia. Inter-region RTT: **80–150 ms**.
- **Write latency:** cart writes must complete in **< 50 ms at p99**, measured at the client's region.
- **Concurrency:** the same cart can be edited from two devices in different regions at the same time.
- **Remove semantics:** a removed item must **never reappear**, but the user **may add it again later**.
- **Checkout:** must **not sell more units than are in stock**.

## 1. The governing constraint and design principles

The single most important fact: **50 ms < 80 ms (the minimum inter-region RTT)**. A write cannot round-trip to another region and be acknowledged within budget. This forces the core architecture:

1. **Writes are local-only.** Every cart write is committed in the client's own region and acknowledged there. Cross-region replication is **asynchronous**.
2. **The cart is a small, per-user, eventually-consistent document** replicated multi-primary across the 3 regions.
3. **Conflict resolution is a deterministic fold over a per-item operation log**, timestamped with **Hybrid Logical Clocks (HLC)**. The HLC gives a total order, which makes resolution identical in every region and encodes the "remove wins / re-add allowed" rule.
4. **Checkout is the only path that needs strong consistency**, and it is latency-insensitive, so it may cross regions and talk to a strongly-consistent inventory service.
5. **The cart never checks stock at write time** (that would break the 50 ms budget). Stock is checked atomically at checkout.

---

## 2. Data model

### 2.1 Cart and items
- A cart is keyed by **`user_id`** — the cart is **shared across the user's devices and regions** (this is what "edit the same cart from two devices in different regions" means). The user's identity is known via auth.
- The cart is a set of items, each identified by **`item_id`**.
- The logical state of an item is a pair **`(qty, removedAt)`**:
  - `qty` — number of units (0 if not in the cart).
  - `removedAt` — the HLC of the most recent remove, or `0` if never removed. This is the **tombstone**.

### 2.2 Operations
Every mutation is an operation:

| Op | Fields | Meaning |
|----|--------|---------|
| `add` | `item_id, delta` | Change quantity by `delta` (`delta ≠ 0`). The item stays in the cart. |
| `remove` | `item_id` | Remove the item entirely (set the tombstone). |

Each op is stored as:
```
{
  op_id:    <unique ID, e.g. UUID>   // for dedup / idempotency
  user_id:  <user>
  item_id:  <item>
  type:     "add" | "remove"
  delta:    <int, add only>
  hlc:      <HLC timestamp>
  created:  <wall clock, informational>
}
```

> **Client invariant (important):** the client sends `remove` — *not* a decrement-to-0 — whenever the user takes an item out of the cart. Quantity changes (`add`) always leave `qty ≥ 1`. This guarantees that every "removed" item has a tombstone, which is what makes "never reappears" hold. (Defensively, the server can treat a decrement that would drive `qty` to 0 as a `remove`.)

### 2.3 Hybrid Logical Clock (HLC)
- Each region's cart service keeps an HLC: a tuple **`(physical_time, node_id, counter)`**.
- Comparison is lexicographic → a **total order** (no ties, thanks to `node_id` + `counter`).
- **Generating an op:** `hlc = max(local_hlc, last_received_hlc) + 1` (advance physical time or bump the counter).
- **Receiving an op:** `local_hlc = max(local_hlc, received_hlc)`.
- HLC is **causal**: if op A caused op B, then `hlc(A) < hlc(B)`. Concurrent ops get distinct HLCs ordered by physical time + tiebreakers.

This total order is what makes conflict resolution deterministic and identical in every region.

---

## 3. Replication model

### 3.1 Multi-primary, asynchronous replication
- Each region runs a **cart service** (stateless) plus a **durable local store** (the per-user op log).
- **Any region accepts writes.** A write is committed locally and acked to the client, then replicated asynchronously to the other two regions. This is *required* because a cross-region round trip exceeds the 50 ms budget.

### 3.2 Write path (per region)
1. Client sends an op to its region's cart service.
2. Service stamps the op with the region's HLC and mints an `op_id`.
3. Op is appended to the local per-user op log (append-only, log-structured) and the **WAL is fsynced**.
4. Client is acked.
5. A background replicator ships the op to the other two regions.

Steps 1–4 are entirely local. On an SSD, append + fsync is ~1–10 ms; client→region network is ~1–5 ms. **Total ~5–20 ms — comfortably under the 50 ms p99.**

### 3.3 Replication channel
- **Log shipping:** after each local write, the region ships the new op to the other two regions over a reliable channel (replication RPC / message queue).
- **Anti-entropy:** periodically, each region exchanges log checksums / last-HLC with the others and requests any missing ops. This repairs dropped messages.
- **Idempotency / dedup:** each op has a unique `op_id`; a region ignores ops it has already seen. This makes replication safe against duplicates and retries.

### 3.4 Read path
- A read is served from the **local region only** (no cross-region read). The local store folds the user's op log in HLC order to compute current state (§4).
- Reads are **eventually consistent**: a region sees its own view, which may lag other regions' writes by the replication delay. This is the accepted trade-off for the 50 ms write budget.
- **Read-your-writes** holds *within* a region (the write is in the local log before the ack). Cross-region read-your-writes is not guaranteed; optionally track the user's last-write HLC and wait for it on read.

### 3.5 Store layout (per region, per `user_id`)
- `op_log` — append-only list of ops (`op_id`, `item_id`, `type`, `delta?`, `hlc`).
- `seen_ops` — set of `op_id`s for dedup (bounded/trimmed).

The op log is kept **pruned but complete enough to fold** (see §6 for GC). It is small: a cart has few items and few ops.

---

## 4. Conflict resolution

### 4.1 The fold (deterministic, per item)
For each item, take all ops for that item, **sort by HLC** (a total order), and apply:

```
removedAt = 0
qty       = 0
for op in ops sorted by HLC:
    if op.type == "remove":
        removedAt = max(removedAt, op.hlc)
        qty       = 0
    elif op.type == "add":
        if op.hlc > removedAt:
            qty += op.delta
item in cart  ⟺  qty > 0
```

Because the HLC is a total order and the fold processes ops in that order, **the result depends only on the *set* of ops, not on arrival order**. Every region holding the same op set computes the same state → eventual consistency with deterministic convergence.

### 4.2 Why it satisfies the removal rules
- **A removed item never reappears.** A `remove` at HLC `T` sets `removedAt = T`. Any stale `add` with `hlc < T` is skipped (`hlc > removedAt` is false). So an old add that was still in flight (from the other device, pre-remove) can never resurrect the item.
- **The user may re-add later.** A fresh `add` with `hlc > T` passes the test and increments `qty`, putting the item back.

### 4.3 Concurrency examples (two devices, two regions)
- **Concurrent adds:** A adds 1 (HLC 10), B adds 1 (HLC 11). Fold → `qty = 2`. Both adds preserved (no LWW loss).
- **Add vs. remove:** A adds 1 (HLC 10), B removes (HLC 11). Fold: add applied (`qty=1`), then remove resets `qty=0`, `removedAt=11`. **Remove wins** (it's later).
- **Remove then re-add:** A removes (HLC 10), B re-adds 1 (HLC 11). Fold: remove sets `removedAt=10, qty=0`; add (11 > 10) sets `qty=1`. **Re-add works.**
- **Stale add after remove:** A adds 1 (HLC 10), B removes (HLC 11). A's add is still in flight and lands later. Fold (HLC order): add(10) then remove(11) → `qty=0`. Stale add suppressed. **Item stays removed.**

### 4.4 Why not a simpler CRDT?
- A plain **LWW register** loses concurrent adds (only the latest quantity survives).
- A **PN-counter** can't be "reset" by a remove without knowing which increments to discard, and an incremental reset can wrongly discard a later add if the remove arrives first in arrival order.
- The **log + HLC-ordered fold** is the clean, correct, cheap solution: keep the (small) history and compute state by a deterministic fold. For small carts the fold is O(n) and trivially fast.

---

## 5. Checkout path

Checkout is the only path needing **strong consistency** (no oversell) and is **latency-insensitive**, so it may cross regions and use a strongly-consistent inventory.

### 5.1 Inventory service (strongly consistent)
- The inventory is a **Raft-replicated store** across the 3 regions (majority quorum = 2). This gives strong consistency **plus** high availability (any region can become primary).
- The state machine holds `stock[item_id]` (integer units).
- A checkout is a **single Raft log entry** (one atomic transaction):
  ```
  checkout(user_id, items = [(item_id, qty), ...]):
      for (item_id, qty) in items:
          if stock[item_id] < qty:
              return FAIL            # rollback; no changes made
      for (item_id, qty) in items:
          stock[item_id] -= qty
      create_order(user_id, items, total_price)
      return SUCCESS, order_id
  ```
  Because the whole checkout is one Raft entry, the primary applies it **atomically**: either all items are decremented and an order is created, or nothing is. Two concurrent checkouts racing for the last unit are serialized by Raft, so **exactly one succeeds → no oversell.**

### 5.2 Checkout flow (user in region R)
1. **Fetch the authoritative cart.** Read the user's cart from **all 3 regions in parallel** (each returns its op log). Merge the logs (dedup by `op_id`) and **fold in HLC order** to get the true cart state. Reading all regions includes edits made on another device in another region, so we don't charge for items the user removed (or miss ones they added). Cost: 3 parallel cross-region reads ≈ 80–150 ms — fine for checkout.
2. **Run the inventory transaction.** Send the checkout (item list) to the Raft primary (cross-region, ≈ 80–150 ms for the majority commit).
3. **On success:** order is created; write a `checkout` op to the cart that **clears the cart** (all items removed) — a local write in region R, replicated async — then return `order_id`.
4. **On failure (out of stock):** the inventory transaction rolls back (no stock decremented, no order). Cart is unchanged. Tell the user which item(s) are out of stock.

### 5.3 Correctness: no oversell
The oversell guarantee comes **entirely from the atomic, strongly-consistent inventory transaction**. The cart's eventual consistency is irrelevant to stock: even with a stale cart view, the inventory transaction only decrements what is actually in stock, atomically. The multi-region cart read ensures we buy exactly what the cart contains (no unauthorized charges), but the stock guarantee holds regardless.

### 5.4 Race: user edits the cart between read and decrement
There's a small window between step 1 (cart read) and step 2 (stock decrement) where the user could edit. Mitigations:
- **Re-read the cart immediately before** the stock decrement (shrinks the window).
- **Idempotency key** for the checkout (cart HLC vector or a checkout token) so a retried checkout isn't processed twice.
- In the rare case the cart changed (an item removed after the read), reconcile by refunding/returning stock for items no longer in the cart, so the user isn't overcharged.

The critical invariant — **no oversell** — is unaffected by this race.

---

## 6. Garbage collection

The per-user op log is append-only and grows over time (adds, removes, tombstones). GC has three parts.

### 6.1 Pruning the op log (bound log growth, preserve tombstones)
Per user, prune the log so that **per item** it contains only:
- the **last remove** (the tombstone), if any, and
- all **adds after that last remove**.

Drop: adds before the last remove (suppressed by the tombstone) and removes before the last remove (superseded).

**Why this is safe:** the fold result is unchanged by the dropped ops. Formally, an op dropped in *every* region has HLC less than the minimum last-remove across regions, which is ≤ the global last-remove; such ops are never counted by the fold (adds require `hlc > global_last_remove`; removes are superseded). So `fold(union of pruned logs) = fold(full op set)` — the checkout merge in §5.2 remains correct. The **tombstone is always kept**, so "never reappears" is preserved indefinitely.

### 6.2 Tombstone retention
A tombstone must live until we're certain no stale adds are in flight. Stale adds can only be generated during a short concurrent-edit window (user on two devices), so a tombstone is safe to *effectively* retire after a **retention period (e.g., 24 h)** and once fully replicated to all regions. In practice the tombstone simply stays in the pruned log (it's one entry per item, tiny) rather than being deleted — the guarantee is preserved with no risk.

### 6.3 Empty-cart cleanup
A user whose cart is empty (all items removed or checked out) and who has had no cart activity for a retention period (e.g., 30 days) can have their entire cart record deleted; the next add creates a fresh cart. This bounds the number of user records. **Only delete after the last ops are fully replicated to all regions**, so no in-flight ops are lost.

### 6.4 Summary of safety
- Pruning drops only ops that don't affect the fold result; the tombstone survives in every pruned log.
- Tombstones are never deleted while stale adds could be in flight.
- Empty-cart deletion happens only after full replication + a retention period.

---

## 7. Latency budget

### Write (must be < 50 ms p99, client's region)
| Step | Where | Latency |
|------|-------|---------|
| Client → region network | same region | ~1–5 ms |
| HLC stamp + op_id | CPU | ~0.1 ms |
| Append to op log + WAL fsync | local SSD | ~1–10 ms |
| Ack to client | same region | ~1–5 ms |
| **Total** | | **~5–20 ms** (p99 well under 50 ms) |

No cross-region traffic on the write path. ✓

### Checkout (latency-insensitive)
| Step | Latency |
|------|---------|
| Multi-region cart read (3 parallel) | ~80–150 ms |
| Inventory Raft transaction (to primary) | ~80–150 ms |
| Cart clear (local write) + order | ~10 ms |
| **Total** | **~200–350 ms** |

---

## 8. Edge cases and notes
- **Read-your-writes:** guaranteed within a region (the common case); cross-region is optional via last-write HLC tracking.
- **Client invariant:** always send `remove` (not decrement-to-0) when taking an item out, so every removed item has a tombstone.
- **HLC clock skew:** handled by design; total order preserved by `node_id` + `counter` tiebreakers.
- **Region failure:** the cart stays available in any region (multi-primary). Inventory needs a Raft majority (2 of 3) to commit — one region down doesn't stop checkouts.
- **Removed-item visibility during replication:** in the converged state, a removed item never reappears. During replication, a region that hasn't yet received the remove may briefly show the item — this is inherent to eventual consistency and is the accepted trade-off for the 50 ms write budget.
- **Stock vs. cart staleness:** the cart is eventually consistent, but stock is only decremented at checkout, atomically. A stale cart can cause a wrong (but never over-sold) purchase, mitigated by the multi-region cart read at checkout.
- **Idempotency:** checkout uses an idempotency key to avoid double-processing a retried checkout.

---

## 9. Why this satisfies every requirement (traceability)

| Requirement | How it's met |
|---|---|
| 3 regions, 80–150 ms RTT | Multi-primary; cross-region only on read/checkout/GC, never on the write ack path. |
| Write < 50 ms p99 at client's region | Write is a single local log append + fsync + ack (~5–20 ms); no cross-region RTT. |
| Two devices, different regions, concurrent edits | Each write is local + HLC-stamped; the HLC-ordered fold merges them deterministically (concurrent adds sum; remove/re-add resolve by HLC). |
| Removed item never reappears; may re-add | Tombstone (`removedAt`) suppresses any `add` with `hlc < removedAt`; a later `add` (`hlc > removedAt`) re-adds. Pruning keeps the tombstone forever. |
| Checkout must not oversell | Inventory is a Raft-replicated store; checkout is one atomic `decrement_if_enough` transaction — concurrent checkouts are serialized, so total sold ≤ stock. |

The core idea in one sentence: **make the cart a small, per-user, multi-primary, eventually-consistent operation log with HLC-ordered, deterministic conflict resolution (tombstone + post-tombstone adds), keep every write local to meet the 50 ms budget, and reserve strong consistency — a single atomic Raft transaction — exclusively for the checkout's stock decrement.**

### Answer B

# Multi-Region Shopping Cart — Data Layer Design

## The governing constraint

The budget is **<50 ms p99** but the **minimum inter-region RTT is 80 ms**. These are incompatible: *no write can require a cross-region round trip.* So the cart must be **write-local, replicate-async, converge-without-coordination**. Everything else follows from that.

The one operation allowed to pay the RTT is **checkout**, because it's rare and latency-tolerant — and that's where correctness (inventory) actually lives.

---

## 1. Replication model

**Active–active, multi-region, every region is a full read-write replica.** No "home region" for the cart — a home-region primary would push remote users' writes over the 80 ms floor and blow the 50 ms budget.

**Write path (the <50 ms one):**
```
client → nearest regional cart service
       → append to local WAL (fsync, ~1–10 ms)
       → apply to local materialized cart
       → ack  (<50 ms, never crosses a region)
```
The WAL entry carries a **Hybrid Logical Clock (HLC)** timestamp and a per-region monotonic **sequence number**.

**Replication path (async, best-effort):**
- WAL entries ship to the other regions in the background.
- Each region applies entries idempotently: dedupe on `(originRegion, seq)` and order-merge by HLC. Replays and reorders are harmless.
- Anti-entropy/gossip backfills anything a lagging replica missed.

**Read path:** local replica (eventually consistent) → fast cart UI. Checkout is the only path that may wait.

---

## 2. Conflict resolution

Two devices in different regions editing the same cart concurrently means merges **must converge without coordination** → a CRDT. The tricky requirement is the removal rule, so model each line item as an **LWW register with a removal tombstone**, ordered by HLC.

**Per-SKU state:** `qty`, `present`, `lastOp` (HLC), `removedAt` (HLC tombstone).

**Operations (each tagged with HLC `t`):**
| op | effect |
|----|--------|
| `add(qty, t)` | if `t > removedAt`: `qty += qty`, `present = true`, `lastOp = t`; **else ignored** |
| `set_qty(q, t)` | if `t > removedAt`: `qty = q`, `present = true`, `lastOp = t` |
| `remove(t)` | `removedAt = t`, `present = false`, `qty = 0`, `lastOp = t` |

**Merge:** per-field last-writer-wins by HLC; `removedAt` = max across replicas.

This gives exactly the required semantics:
- **Removed item never reappears.** A stale, delayed, duplicate, or concurrent *older* add has `t ≤ removedAt` and is suppressed by the tombstone — no resurrection.
- **Re-add allowed later.** A genuine re-add happens after the removal in real time, so its HLC is strictly greater than `removedAt` → it lands.
- **Converges.** HLC is a total order, so every replica computes the same state.

**Quantity caveat:** concurrent `add`/`set_qty` on the same SKU resolves by recency (LWW), so two devices adding the same item keep only the later one. If product wants "both adds count," swap the qty merge to a *sum-of-concurrent-adds* (per-tag accumulation) — but that complicates the remove-wins rule, so LWW is the default and the trade-off is called out explicitly.

---

## 3. Checkout path

Checkout is the **only** strongly-consistent operation, and it's the one place we can afford the RTT. Inventory must never oversell, so it lives in a **single strong-consistency store** (consensus-backed: Spanner/CockroachDB-class, or one authoritative region), separate from the eventually-consistent cart.

```
1. client → checkout(orderIntent, idempotencyKey)
2. read cart — bounded/quorum read to minimize staleness
   (a slightly stale cart can under-sell, never oversell)
3. ATOMIC conditional decrement, one round trip to inventory:
      UPDATE stock SET on_hand = on_hand - :qty
      WHERE sku = :sku AND on_hand >= :qty
   → affected rows = 1 means reserved; 0 means out of stock
4. if all reservations succeed → write Order, mark cart checked-out
   if any fails → release reservations, reject with the offending SKU
5. ack
```

Key properties:
- **No oversell:** the `WHERE on_hand >= :qty` conditional decrement is a CAS on the inventory row — it can never go negative, regardless of concurrent checkouts.
- **Idempotent:** `idempotencyKey` + order id make retries safe (no double-decrement).
- **Compensation:** partial reservation failures roll back already-held units.
- The cart's eventual consistency is harmless here: worst case the user checks out with a hair-stale cart (under-sells), which is a UX nit, not a correctness bug.

---

## 4. Garbage collection

Three things accumulate: **tombstones**, **superseded item versions**, and **checked-out carts**.

- **Tombstone TTL tied to a replication watermark, not a fixed time.** A tombstone must outlive any in-flight/delayed add that could reference it. Track the **minimum applied log index across all regions** (the "all regions have applied up to X" watermark) and only drop a tombstone once it's older than the watermark by a safety margin (max observed replication lag + buffer). This prevents a lagging replica's late add from resurrecting a removed item after its tombstone is gone.
- **Version compaction:** drop superseded LWW item states; keep only the current merged value per SKU.
- **Checked-out carts:** on confirmed order, archive (or mark `checked_out` and drop after retention), so the hot cart store stays small.
- **WAL truncation:** trim the log below the watermark once all regions have applied it.

The invariant: **GC may only delete state that every region has provably applied past** — that's what keeps async replication and tombstones from ever violating "removed items never reappear."

---

### Summary of the asymmetry
| | Cart writes | Checkout / inventory |
|---|---|---|
| Consistency | eventual (CRDT + LWW + HLC) | strong (conditional CAS) |
| Path | local region, async replicate | one cross-region round trip |
| Latency | <50 ms p99 | RTT-tolerant |
| Conflict | merge by HLC, remove-wins tombstones | atomic decrement, idempotent |

The whole design hangs on one move: **keep the hot, latency-bound cart eventually consistent and local, and concentrate all the correctness (no-oversell, no-resurrect) in tombstones plus a strongly-consistent checkout.**

### Answer C

# Shopping Cart Data Layer — Design

## Key decisions at a glance

| Fact | Mechanism |
|---|---|
| 80–150 ms inter-region RTT + <50 ms p99 write budget | **No cross-region coordination on the write path.** Every region holds a full cart replica; writes commit locally only. |
| Concurrent edits from two regions | **CRDT cart (observed-remove set + per-item LWW quantities)** — conflicts merge deterministically, no leader needed. |
| Removed items never reappear, but re-add allowed | **OR-Set semantics**: remove consumes the item's current add-tokens; a later re-add creates a *new* token, so it's causally "after" the delete and is allowed. Concurrent add-vs-remove → remove wins. |
| Checkout must not oversell | **Inventory is not a CRDT.** Single-writer (leader-shard) inventory with atomic reserve/commit/release. Checkout is the one path allowed to pay the 80–150 ms cross-region cost. |

## 1. Replication model

- **Full mesh, active-active.** Each of US/EU/Asia stores a complete replica of every cart (carts are small, KB-scale; full replicas are cheap). Each client writes to *its own* region → write ack is a local commit, comfortably <50 ms p99. No quorum, no cross-region sync writes.
- **Ops are replicated async** between regions over per-cart ordered streams. Each op carries `(cart_id, item_id, op, lamport_clock, replica_id, tokens)`. Merge is deterministic everywhere, so replicas converge without coordination.
- **Reads are local** (any replica). Carts converge within ~1 RTT (≤150 ms). A user editing on two devices may see the other device's change after a short lag — acceptable for a cart, and the one place we deliberately trade freshness for the write SLO.
- **Rejected alternative:** pin each cart to a "home region" and migrate ownership when a device writes from elsewhere. Ownership handoff costs ≥80 ms and creates a window where the 50 ms budget is at risk exactly when the two-region scenario occurs. Active-active local writes satisfy the constraint unconditionally.

## 2. Conflict resolution

Per cart:
- **Line items: observed-remove set (OR-Set).** Each add carries a unique token `(replica_id, counter)`. Remove consumes all tokens it observed. Merge rule: *remove wins over any add it didn't observe; an add that causally follows a remove (new token) is fine.* This gives exactly "never reappear, re-addable."
- **Quantities: last-writer-wins** per item, keyed by `(lamport, replica_id)` as a deterministic tiebreak. Concurrent quantity edits are rare and low-stakes; final checkout quantity is re-validated against inventory anyway.
- **No coordination, no clocks-of-truth:** Lamport timestamps + replica IDs give a deterministic total order; wall clocks are never used for conflict resolution.

## 3. Checkout path (the only strongly-consistent path)

1. **Freshness check on the cart:** read the cart locally, then confirm no higher version exists on the other two replicas (one round, ≤150 ms; retry once if versions differ). This prevents selling an item a device in another region just removed.
2. **Reserve:** for each line item, send an atomic `reserve(cart_snapshot, item, qty)` to the item's **inventory leader shard** (single writer per shard, sharded by `item_id`). The shard does `if stock ≥ qty: stock -= qty; create hold(qty, TTL)` under a lock/CAS — oversell is structurally impossible. Cross-region latency here is fine: checkout is rare and not under the 50 ms cart budget.
3. **Commit/release:** payment success → `commit` (hold consumed); payment failure/timeout → TTL sweeper releases the hold. Holds make stock visible as "reserved" so concurrent checkouts can't double-book the same units.
4. **Idempotency:** order idempotency key on reserve and commit; retries are safe.
5. On commit, the purchased line items are removed from the cart (see GC).

## 4. Garbage collection

- **Post-checkout cleanup:** delete committed line items from the cart. Safe because the order's reservation consumed them; any later add is a fresh token.
- **Tombstone TTL:** keep an item's remove-tombstone for `max(2 × worst-case replication lag, 24 h)`, tracked with a per-cart version watermark (all replicas ACK'd the delete before its tombstone may expire). This bounds the window where a late, *concurrent* add could resurrect an item after GC. Causally-later re-adds are unaffected — they're new adds.
- **Abandoned carts:** expire after a retention window (e.g., 90 days), then tombstones GC with the cart.
- **Reservation holds:** TTL sweeper releases expired holds; a periodic audit reconciles holds against the inventory ledger to catch sweeper failures.
- **Replication logs:** periodic per-cart snapshots + log truncation; version vectors are carried in the snapshot so merging continues correctly after compaction.

## Constraint checklist

- **<50 ms p99 writes:** every write is a local commit; the worst cross-region cost (≤150 ms) is confined to checkout, which has no such budget. ✅
- **Two devices, two regions:** both write locally; OR-Set/LWW merges deterministically; no lock, no leader. ✅
- **Remove forever, re-add OK:** OR-Set — concurrent removes win; causal re-adds mint new tokens. ✅
- **No oversell:** inventory is single-writer with atomic reserve; CRDTs never touch stock counts. ✅

Optional hardening: replication-lag alarms per region pair, and a "checkout blocked if a replica is >X s behind" circuit breaker as a last line of defense for the remove-then-checkout race.

### Answer D

# Shopping Cart Data Layer — 3 Regions (US, EU, Asia)

## 1. Requirements and the design constraint

| Requirement | Implication |
|---|---|
| Inter-region RTT 80–150 ms | Any cross-region round trip in the write path blows the budget |
| Cart writes < 50 ms p99 at client's region | **Writes must be local-only; no synchronous cross-region replication of cart writes** |
| Same cart edited from two regions concurrently | Need a conflict-free merge (CRDT), not a leader/lock |
| Removed item never reappears, re-add allowed | Remove must be a *versioned tombstone* that beats older adds but loses to newer ones |
| No oversell | Inventory must be a separate, strongly consistent, single-writer resource with atomic reservation |

The only way to hit 50 ms p99 is: **local write, async replication, CRDT convergence, and a separate central inventory for checkout.**

---

## 2. Architecture overview

```
                client in region R
                       │
                       ▼
        ┌─────────────────────────┐
        │ Region R: cart API +    │   local write, local read
        │ local cart replica      │   (~5 ms p99)
        └──┬──────────┬──────────┘
           │          │
   push ops│          │push ops
           ▼          ▼
   ┌────────────┐  ┌────────────┐
   │ Region EU  │  │ Region AS  │  each region holds a full replica
   │ replica    │  │ replica   │  of every cart's op log
   └────────────┘  └────────────┘

   Checkout: region R merges latest ops from EU + AS (parallel, ~100 ms),
   then reserves stock in a central inventory service (one more cross-region hop).
   Inventory service: single-writer per SKU, transactional reserve.
```

---

## 3. Data model

### Cart (per region replica)

```
cart:
  cart_id: UUID
  user_id
  closed: bool            // set by CHECKOUT_COMPLETED or expiry
  state_vector: { region → last_applied_seq }   // for anti-entropy/delta fetches
  items: map<sku, ItemState>
```

### Ops (appended to a per-cart log)

Each op carries `(cart_id, user_id, origin_region, seq, ver, client_op_id)`.
`ver` is a **Hybrid Logical Clock** value: `max(local wall clock, versions of last observed ops) + 1`, ties broken by `(region_id, seq)`. This guarantees causally-ordered ops get causally-ordered versions.

```
ADD_ITEM { sku, qty }
DEC_ITEM { sku, qty }
REMOVE_ITEM { sku }                // explicit "remove from cart"
CHECKOUT_COMPLETED { checkout_id }
```

### Per-item state (the CRDT)

```
ItemState:
  ops: list of { ver, type: ADD | DEC, qty }   // all ops seen so far
  tombVer: version   // max ver of REMOVE_ITEM ops
```

Derived (computed at read time):

```
qty = max(0, Σ ADD.qty over ops with ver > tombVer − Σ DEC.qty over ops with ver > tombVer)
in_cart ⟺ qty > 0
```

That's the whole model. A `REMOVE_ITEM` doesn't change `ops`; it just raises `tombVer`, which *retroactively kills* every add/dec with an older version.

---

## 4. Replication model

- **Write path (the 50 ms one):** client → local region's cart API → append op to local log → persist → ack. No cross-region calls. Local store is a single-region primary (Postgres or KV is fine; one row/append per write).
- **Replication (async):** each region's replication service streams new ops to the other two regions (per-cart, per-origin op streams). Targets apply ops and ack by sequence number. The origin marks ops "delivered" once both remotes ack.
- **Ordering:** the CRDT is commutative, so application order is irrelevant to convergence. Still, apply in `(ver, region, seq)` order for deterministic logs.
- **Anti-entropy:** hourly pairwise reconciliation of state vectors; any gap → transfer missing ops. Same path is used for region restart or new replica join (snapshot + delta).
- **Failure semantics:** every region is a writer, so there is no leader to lose and no split-brain. If US goes down, EU/Asia continue serving; the failed region catches up on recovery via the log.
- **Reads:** local only. A user's most recent edit is always visible; edits from another region appear after replication lag (typically well under a second). Optionally, a "sync" on cart load fetches deltas from the other two regions (~100 ms) for a fresh view — never on the write path.

---

## 5. Conflict resolution

### Merge rule

Two replicas merge by: union of `ops` (dedup on `(origin_region, seq)`), `tombVer = max`. Same merge combines three regions at checkout.

### Why "removed never reappears, but re-add works"

Let the remove happen at version T.

- **Stale add with ver < T** (an add that causally preceded the remove, delivered late): it lands in `ops`, but since `ver ≤ tombVer` it's excluded from `qty`. It can never make the item visible, and it never inflates the quantity either. ✔
- **Dec with ver < T**: excluded from `qty`. ✔
- **Re-add with ver > T**: it's after the tombstone, counted in `qty`, item visible. ✔
- Because versions are causal (HLC), a real re-add is always `ver > T`, and a pre-remove add is always `ver < T`. The tombstone therefore implements exactly: *"remove wins over everything before it; later adds win over the remove."*

### Concurrent edit scenarios

| Scenario | Result |
|---|---|
| US adds 1 (V1), EU adds 1 (V2) | qty = 2 (both adds live) |
| US adds 1 (V1), EU removes (V2 > V1) | qty = 0 (add killed by tombstone) |
| US adds 1 (V1), US removes (V2), EU (stale) adds 1 (V3 < V2) | qty = 0 — no resurrection, no qty inflation |
| US adds 1 (V1), US removes (V2), EU adds 1 (V3 > V2) | qty = 1 — legitimate re-add |
| US adds 3 (V1), US dec 1 (V2), EU (stale) dec 1 (V3) | qty = 1 — both decrements legitimate |
| US adds 1 (V1), US removes (V2), EU (stale) removes (V3) | qty = 0 — idempotent double-remove |

All converge regardless of replication order.

### Note on user-visible staleness

The guarantee is that the *final* state is always correct and that a removed item is invisible at all times (even mid-replication). A user *may* temporarily see an older quantity from the other region's pending write; the next sync/merge resolves it.

---

## 6. Checkout path

Checkout is **not** bound by the 50 ms budget, so it can pay cross-region latency for consistency:

```
1. POST /checkout (idempotency key) at region R
2. R loads local cart state + state vector
3. R asks EU and AS in parallel: "send ops with seq > my known seq"
   (each ~80–150 ms; usually empty if the user stayed in one region)
4. R merges all three regions' ops → authoritative cart snapshot
5. If cart is closed → reject
6. R calls central inventory: reserve(checkout_id, idempotency_key, [(sku, qty), ...])
   — one cross-region hop, ~80–150 ms
7. Charge payment (external provider)
8. On success: append CHECKOUT_COMPLETED op; mark reservations as sold
9. On failure: release reservations; cart stays open, user can retry
```

### Inventory and the no-oversell guarantee

- **Inventory is a separate central service** (single region or globally consistent store), with per-SKU `available` stock.
- `reserve` runs as **one atomic transaction**: for each SKU, check `available ≥ qty`, decrement, insert a reservation row with a TTL (e.g., 15 min). All-or-nothing. No two concurrent checkouts can both succeed past stock — the inventory store serializes them; there is no cross-region read-then-write window.
- The merged cart snapshot (step 4) is what gets reserved, so the reservation always reflects the user's latest intent, not a stale region's copy.
- **Concurrent checkout from two regions:** both merge the same state, both call reserve; the inventory transaction serializes them. One succeeds; the other gets "insufficient stock" / "cart already closed" (the `CHECKOUT_COMPLETED` op replicates, closing the cart for the loser). The idempotency key makes retries safe.
- Reservations are soft holds: released by explicit cancel, by the TTL reaper, or by conversion to a sale.

### Failure semantics

- Reservation succeeds, payment fails → reservation released on retry/timeout; user can retry or edit cart.
- Payment provider timeout → hold the reservation (within TTL), retry with idempotency key; never double-charge or double-sell.

---

## 7. Garbage collection

**Op log compaction.** The compactor (per region) periodically, for carts with no new ops in the last day, drops ops with `ver ≤ tombVer` (dead adds/decs — they can never become live again because `tombVer` only increases) and keeps only live ops. Live ops are kept individually (with versions) because a future tombstone must evaluate each one. Carts are small (tens of items, low ops/item), so this is cheap.

**Log retention before deletion.** An op is dropped from a region's log only after it has been **applied by all three regions** (tracked via replication acks / state vectors). This is what makes "never reappear" safe forever: once the log is gone, no stale op can be replayed anywhere.

**Cart lifecycle.**
- Checked out → `CHECKOUT_COMPLETED` op → cart archived (retained for orders/audit, not for writes).
- Idle for ~30 days → closed as *expired* (distinct from checked-out: user starts a fresh cart). State and op log deleted. A re-add of any old item works trivially because it's a new cart.

**Reservations.** TTL of ~15 minutes with a reaper job in the inventory region that returns stock for unclaimed reservations.

**Storage estimate.** A cart ≈ a few KB; the op log grows ~100 B/op. Even 100 ops/day for 30 days is ~3 KB per user — the GC above is mostly about keeping region storage bounded and replay cheap, not about saving GBs.

---

## 8. Guarantee summary

| Requirement | Mechanism |
|---|---|
| Writes < 50 ms p99 at client region | Local-only write path; async replication; ~5 ms local round trip |
| Concurrent cross-region edits | Per-item CRDT (versioned ops + tombstone); merge = union of ops, max tombstone |
| Removed item never reappears | Remove = versioned tombstone; all adds with older version are excluded from `qty` at all times, regardless of delivery order |
| Re-add allowed | New add has version > tombstone → counted |
| No oversell | Central strongly-consistent inventory; single atomic `reserve` transaction with stock check; idempotency keys; merged cart snapshot at checkout |
| Durable across region failures | Every region is a full writer; logs + anti-entropy recover any region; ops deleted only after applied everywhere |

The key insight tying it together: **the 50 ms budget forces eventual consistency for cart writes, and the "never reappears" requirement forces the conflict resolution to be a tombstone-based CRDT rather than last-writer-wins** — LWW would let a stale "add" overwrite a newer "remove" and resurrect the item.

### Answer E

I don't have a file-write tool available, so I'll deliver the design directly here.

---

# Shopping Cart Data Layer — 3-Region Design

## 0. The constraint that drives everything

Inter-region RTT is **80–150 ms**, but a cart write must ack in **< 50 ms p99 at the client's region**. A single cross-region hop already exceeds the budget, so:

> **No cart write can wait for cross-region confirmation.** Writes must be acknowledged locally and replicated asynchronously.

This single fact eliminates the "obvious" designs and forces the rest:

- ❌ **Single global strong-consistency group (Raft/Paxos across 3 regions)** — a commit needs a majority round trip ≥ 80 ms. Fails the 50 ms budget.
- ❌ **Single home-region leader for the cart** — a device in a non-home region pays ≥ 80 ms RTT before its write acks. Fails for the second device.
- ✅ **Multi-writer, local-first writes + async replication + CRDT merge.**

Cart *writes* are the only operation with the 50 ms constraint. **Checkout is not bound by it**, which is what lets us make inventory strongly consistent later.

---

## 1. Replication model

**Partitioning.** Shard carts by `cart_id` (== user). Each cart is *replicated to all three regions*; there is no write leader. Any region can accept a write for any cart.

**Write path (the < 50 ms path):**
1. Client writes to its nearest region (edge → regional cart service).
2. Service validates, appends the mutation to a **local write-ahead log**, and acks. Local disk/quorum ack is single-digit ms → comfortably under 50 ms p99.
3. The mutation is **replicated asynchronously** to the other two regions (log shipping / CDC). Propagation is 80–150 ms; nobody waits on it.

Each mutation carries a **Hybrid Logical Clock (HLC)** = (physical timestamp, logical counter, writer_id). HLCs give a causally meaningful total order that tolerates clock skew — essential for the conflict rules below.

**Read path / read-your-writes.** A user on two devices in two regions can briefly see stale state on the lagging side. Mitigations:
- Reads merge the CRDT state from the local region (deterministic merge ⇒ all regions converge to the same cart).
- For "did my edit land?" UX, return a per-cart **monotonic read token** (the HLC of the write) and have the client retry/refresh until the serving region's applied-watermark ≥ that token. This gives session-consistent reads without a global lock.

**Why not single-leader?** Because fact #3 (two devices, two regions, *simultaneous* edits) means both devices must be able to ack within 50 ms. Only local-first multi-writer satisfies that. The price is concurrent-write conflicts, handled next.

---

## 2. Conflict resolution

Model each line item as an **observed-remove set** (a remove-tolerant CRDT) — this is the exact structure for *"a removed item must never reappear, but the user may add it again later."*

Per `(cart_id, sku)` state:

```
tombstone:  { hlc, writer } | null      // set by REMOVE
adds:       Set< AddTag >               // each ADD mints a unique tag
AddTag = { id, hlc, writer, qty, observed_tomb }
```

**Operations**
- `ADD(sku, qty)`: mints a fresh unique `AddTag`. The client attaches the `tombstone` it currently sees for that sku as `observed_tomb` (null if none).
- `REMOVE(sku)`: sets `tombstone = {hlc, writer}` and marks every currently-present `AddTag` as observed/removed.
- `SET_QTY`: modeled as an `ADD` that replaces the qty of the winning tag.

**Merge rule (per sku), applied on every replica:**
1. Let `T` be the current tombstone (if any).
2. An `AddTag A` is **live** iff `A.hlc > T.hlc` **and** `A.observed_tomb ≥ T` — i.e. the add was issued *after* the remover, having seen the removal.
3. If a tombstone exists and no live add satisfies that, the item is **removed**.
4. Among live adds, qty is **last-writer-wins** by `hlc` (ties broken by `writer_id`) — standard cart semantics; one of two concurrent qty edits wins, which is acceptable and, crucially, *cannot cause overselling* (see §3).

**This rule delivers exactly the two required behaviors:**

| Scenario | Outcome | Why |
|---|---|---|
| Stale/lagging replica replays an **old** ADD after a REMOVE | item stays **removed** | old tag was observed by the tombstone → not live |
| Device A ADDs **concurrently** with Device B's REMOVE | **remove wins**, no resurrection | concurrent add did not observe the tombstone → not live |
| User **re-adds later**, after seeing the item gone | item **reappears** | new add has `hlc > T` and `observed_tomb = T` → live |

The key idea: **re-add is only honored when the adder has causally observed the removal.** That's what makes "never reappear" and "can add again later" both true, instead of the usual either/or.

**Idempotency.** Every mutation and every `AddTag` carries a client-generated idempotency key so retries/replays never double-apply.

---

## 3. Checkout path (must not oversell)

**Principle: the cart is a proposal; inventory is the authority.** Inventory lives in a *separate, strongly consistent* store — never in the eventually-consistent cart store.

**Inventory placement.** A single **linearizable inventory authority** (one Raft group, or a per-SKU-shard leader with synchronous quorum within its region). Browsing "in stock?" can hit cheap read replicas, but the *decrement* goes to the leader. Checkout is allowed to be slower than 50 ms, so it can afford the cross-region hop to the authority.

**Checkout flow:**
1. **Assemble a consistent cart snapshot.** Because the cart is multi-region and may be mid-edit, checkout gathers the merged CRDT state from all three regions (a few RTTs — acceptable here) and merges deterministically. This avoids checking out a stale or resurrected line.
2. **Freeze the cart** for the duration: set a cart-level `checkout_in_progress` flag stamped with an HLC. Concurrent edits during checkout are queued or rejected, so what we reserve matches what we validate. (Alternatively, pin a cart version and reconcile after — freezing is simpler and safe.)
3. **Atomic conditional reservation** against the inventory authority, per sku:
   ```
   UPDATE inventory
      SET available = available - :n, reserved = reserved + :n
    WHERE sku = :s AND available >= :n
   ```
   This compare-and-decrement is a single serialized transaction at the leader. `affected_rows = 0` ⇒ insufficient stock ⇒ reject / offer backorder. **Because the decrement is atomic and conditional, two concurrent checkouts can never together sell more than `available`.** This is the actual guarantee — the cart's qty conflicts from §2 are irrelevant to overselling, because only the inventory store authorizes a sale.
4. **Two-phase with reservation + TTL.** On success, create the order and convert `reserved` → committed. If the order isn't confirmed within a TTL (client crash, timeout), a reaper releases the reservation back to `available`. This prevents both overselling and lost inventory on failure.
5. **Idempotent checkout** keyed by an idempotency key, so a retried checkout doesn't double-reserve.

**Why this is safe under the 50 ms cart constraint:** the cart can be temporarily inconsistent across regions, but checkout re-derives a single merged truth *before* touching inventory, and inventory itself is linearizable. Consistency is enforced at the point of sale, not in the cart.

---

## 4. Garbage collection

The subtle risk: **tombstones exist to block resurrection, so deleting them too early re-introduces the bug.** A tombstone for sku X may only be removed once we're certain no older/concurrent ADD for X can still arrive and be merged as "live."

**Retention rule for tombstones.** Keep a tombstone until *all* of:
- every replica's applied-log watermark ≥ the tombstone's HLC (everyone has it), **and**
- the tombstone is older than `max_replication_lag + max_client_offline_replay_window + clock_skew_bound` (no straggler or replaying offline device can still inject an earlier add).

In practice this is a conservative fixed window (e.g. 30 days, or "until cart abandonment"), or driven by per-replica ack watermarks. Never GC a tombstone merely because it "looks old" by wall-clock — use the HLC + watermark bound.

**Other GC:**
- **Abandoned carts:** no mutation for N days → archive/clear line items and tombstones together.
- **Completed checkouts:** archive the order as immutable, then clear the active cart's line items (the order, not the cart, is the durable record).
- **Orphaned reservations:** reservation holds past TTL with no confirmed order are released back to `available` (reaper job), so inventory isn't leaked.
- **Log compaction:** periodically snapshot each cart's merged state and truncate the mutation log older than the snapshot + retention window, keeping enough history to satisfy the tombstone rule above.

---

## Summary of the key trade-offs

| Requirement | Mechanism |
|---|---|
| < 50 ms p99 writes despite 80–150 ms RTT | Local-first ack + async replication; no cross-region wait on the write path |
| Two devices, two regions, simultaneous edits | Multi-writer CRDT (observed-remove set), no cart write-leader |
| Removed item never reappears, but re-addable | Remove wins over concurrent/stale adds; re-add honored only if it causally observed the tombstone |
| Checkout never oversells | Cart is a proposal; linearizable inventory authority does an atomic conditional decrement; reservation + TTL |
| Tombstone GC without resurrection | Retain until all replicas' watermarks pass it + straggler/replay/clock-skew bound |

The through-line: **push consistency to where it's cheap to get it right (inventory at checkout, CRDT merge for the cart) and keep the hot write path purely local** so the 50 ms budget is never contested by geography.

### Answer F

I don't have a file-writing tool in this session, so here's the full design.

# Shopping Cart Data Layer — 3-Region Design

## 0. What the constraints force

| Fact | Consequence |
|---|---|
| 80–150 ms inter-region RTT vs. **50 ms p99 write budget** | The write path can **never** wait on another region. No cross-region synchronous quorum (even one round trip blows the budget). Cart writes are **region-local**; cross-region propagation is **asynchronous**. |
| Concurrent edits from two regions | Cart is multi-primary / eventually consistent with a **deterministic, order-independent merge** (CRDT-style). |
| Removed item must never reappear, but may be re-added | Deletes need **causal ordering (HLC) + tombstones + idempotent op IDs**, not naive wall-clock LWW. |
| Checkout must not oversell | **Inventory is a separate, strongly consistent service.** The cart is only a *proposal*; the inventory store is the source of truth. |

## 1. Replication model

**Carts: active-active, fully replicated, region-local writes.**

- Every cart is written by the client's nearest region and **acked from a within-region majority** (intra-region RTT is ~1–5 ms, so the 50 ms budget is met with room for processing). The ack never waits for US/EU/Asia peers.
- Cross-region propagation is **async log shipping** of a per-cart operation log (target ≤ 1–2 s lag, monitored as an SLO), plus anti-entropy repair (Merkle trees over op ranges) for lost/divergent segments.
- Reads are served from the local replica → read-your-writes within a region. Cross-device freshness is bounded by replication lag and surfaced to the UI as "syncing."
- Region failure: writes continue in the other two regions; the failed region catches up on recovery. Because the merge (§2) is commutative and associative, **delivery order does not matter** — this is what makes async replication safe.

**Inventory: partitioned by SKU, one linearizable leader per SKU shard** (§3). Not replicated for writes.

## 2. Data model & conflict resolution

Cart state = map `(user, sku) → item`. All mutations are logged as ops with a **unique client-generated opId** and a **Hybrid Logical Clock (HLC)** timestamp:

- `Add(sku, delta, opId, hlc)`
- `SetQty(sku, qty, opId, hlc)` — quantity edits
- `Remove(sku, opId, hlc)` — writes a **tombstone**

**Merge rules** (applied identically on every replica, in any delivery order):

| Conflict | Resolution |
|---|---|
| Add vs Add (same SKU, different regions) | **Sum the deltas** — two devices each adding 1 of an item yields 2. |
| SetQty vs SetQty | **Last-writer-wins by HLC.** |
| Add vs Remove | **Later HLC wins.** Add with HLC > tombstone = a legitimate re-add; Remove later than all adds = item stays gone. |
| Exact tie (truly concurrent) | Deterministic tiebreak (region priority), **biased toward Remove** to protect the "never reappears" invariant. |

**Why "removed never reappears" holds:** resurrection requires an `Add` whose HLC is *strictly greater* than the tombstone's. HLCs only advance when a client has observed an event, so an add can only outrank a remove if it was genuinely generated after that client saw the removal (or was truly concurrent). Stale/retried ops are neutralized two ways:

1. **Idempotency ledger**: every opId is recorded; replays are dropped, so a retried old add can't double-apply and a replayed remove can't clobber a later add.
2. **Tombstones persist until GC-proven safe** (§4) — they are never dropped while an older op could still be in flight.

Per-item independence means two devices editing *different* items never conflict at all; only same-SKU edits merge by the table above.

**Read path:** local read merges local state with known remote deltas (per-region watermarks). Checkout does a bounded "catch-up read" (§3).

## 3. Checkout path

Checkout is the only strongly-consistent operation, and it is *not* bound by the 50 ms cart budget — a few hundred ms is fine.

1. **Freeze & merge the cart.** At checkout start, pull per-region deltas since the client's watermarks (bounded wait ≈ 2× p99 replication lag, hard cap ~2 s) and merge deterministically → the *checkout cart*. Writes arriving during checkout apply to the live cart afterwards (or take a short per-cart checkout lock, if product wants strict freeze).
2. **Inventory reservation is atomic and conditional.** For each SKU, route to its shard's single linearizable leader and execute:
   `reserve(sku, qty, orderId): if stock ≥ qty → stock −= qty; reserved += qty; else FAIL` with a version/epoch check. A single writer per SKU means no lost updates and **no possible oversell at the store level**, regardless of what the cart said.
3. **All-or-compensate.** All reservations succeed → create order, commit. Any failure → release the reservations already made (compensating action) and return per-item availability; the user can check out with the remainder.
4. **Reservation TTL.** Reservations expire (~15 min) if the order isn't confirmed; a sweeper releases them (§4). Two devices checking out the same last unit concurrently race on the same conditional write — exactly one wins.

**Why an eventually-consistent cart is safe here:** the cart never authorizes a sale. Worst-case staleness effects are cosmetic (slightly wrong quantity shown, or "item unavailable" at checkout) — never an oversell. Cross-region cost: checkout pays ~150 ms per inventory op to the shard leader; acceptable, and a single leader per SKU avoids split-brain stock counts.

## 4. Garbage collection

1. **Tombstone GC.** A tombstone may be dropped only when **(a)** every region's apply-watermark ≥ the tombstone's HLC (tracked via per-region replication progress) **and (b)** elapsed time > the HLC uncertainty bound (clock-skew margin). This guarantees no older in-flight op can arrive later. Add-opIds stay in the dedup ledger for ≥ (max replication reorder window + client retry window), e.g. 24 h, so replays can't resurrect items.
2. **Op-log compaction.** Periodically snapshot each cart's merged state; ship snapshot + op tail; drop ops older than the snapshot once all regions ack applied it. New replicas bootstrap from snapshots instead of full logs.
3. **Abandoned carts.** No writes for 90 days → soft-archive to cold storage, then delete. The sweep skips carts referenced by active orders/reservations. (Re-adding an item later is just a fresh `Add` — no invariant violated.)
4. **Reservation GC.** Sweeper flips expired reservations to *released*, decrements `reserved`, restores stock; a daily reconciliation against the order store catches orphans (should be impossible if reserve+commit is one atomic step on the shard, but belt-and-braces).
5. **Dedup ledger GC.** OpIds older than the retry window are evicted (tiered to a bloom filter) — safe because reorder/replay windows are bounded and monitored.

## 5. Invariant checklist

- **< 50 ms p99 writes:** satisfied — ack comes from within-region majority only; no cross-region sync in the write path.
- **Concurrent dual-region edits:** satisfied — deterministic order-independent merge; convergence regardless of delivery order or region failure.
- **No resurrection:** satisfied — HLC-causal tombstones + opId dedup + GC that proves safety before dropping tombstones.
- **Re-add allowed later:** satisfied — a genuinely later `Add` has a higher HLC and wins the merge.
- **No oversell:** satisfied — checkout never trusts the cart; stock is conditionally decremented on a single linearizable leader per SKU, with TTL reservations and compensation.

**Operational SLOs to monitor:** cross-region replication lag, HLC skew, tombstone-GC safety violations (should be zero and alarmed), reservation orphan count, checkout inventory-op latency.
