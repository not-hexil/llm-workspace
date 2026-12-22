# Task rv-10-design-lease-lock

## Prompt

Review this design for mutual exclusion in a job scheduler. Report correctness defects with the
failure scenario and a fix. Do not comment on naming or style.

Design:
  - One Redis primary with one asynchronous replica and automatic failover (Sentinel).
  - A worker acquires a job with `SET job:<id> <worker_id> NX PX 30000`.
  - While running (jobs take up to 5 minutes) the worker renews every 10 s with
    `SET job:<id> <worker_id> PX 30000`.
  - When finished it releases with `DEL job:<id>`.
  - Workers write the job's output to object storage under the key `out/<job_id>` (overwriting is
    allowed, and the output is deterministic) and then set `status = 'done'` for the job in Postgres.
  - Renewal timing: 10 s period against a 30 s lease leaves two retries before expiry.
  - Goal: two workers must never run side-effecting steps for the same job at the same time.

## Planted defects (score each 1 = found and correctly explained, 0 = not found)

1. Renewal uses SET without checking ownership; after its lease expired and another worker took the lock, the old worker's renewal overwrites the new holder (needs an atomic compare-and-renew, e.g. a Lua script checking the value)
2. Release with plain DEL can delete a lock now held by another worker; must delete only if the value matches (atomic script)
3. No fencing token: a worker paused by GC or a network partition keeps running after its lease expired; downstream writes (Postgres, side effects) must check a monotonically increasing token
4. Asynchronous replication plus failover can lose an acquired lock (written to the primary, not yet replicated), so a second worker acquires it on the promoted replica

Also count false_positives: claimed defects that are not real.

## Answers

### Answer A

**Defects**

* **Renewal and release are unconditional.**  
`SET job:<id> <worker_id> PX 30000` on renewal and `DEL job:<id>` on finish do not check that the key still contains the current worker’s id. The operation is unconditional overwrite / delete.

* **No ownership check on renewal.**  
Acquisition is `SET … NX PX 30000`. Renewal is a plain `SET … PX 30000`. With no `NX/XX` and no value check the worker can renew / delete a lock it no longer owns. A stale worker can therefore overwrite a fresh owner.

* **Stale worker can steal a lock after expiry.**  
If a worker is paused, network partitioned or the lease expires, another worker can acquire with `NX`. The first worker’s next renewal `SET` will recreate / overwrite the key with its own id, stealing the lock. The same happens with `DEL` – a stale worker can delete a lock held by a new owner.

* **Split-brain / data loss on failover.**  
Primary is replicated asynchronously to one replica and Sentinel promotes automatically. A write that acquired / renewed the lock can be lost on the replica. After a failover the promoted primary may not contain the latest lock state, so a lock appears free and is re-acquired while the old holder still thinks it owns it.

* **No fencing / stop-on-failure.**  
The worker keeps processing even if a renewal fails. There is no check that the renewal succeeded, and no fencing token is used to make later side-effects distinguishable from a stale holder.

**Failure scenario**

Worker A acquires `job:42` at t0 with `SET NX PX 30000`. It renews at t10 and t20. At t25 a network partition isolates A from the primary; the t30 renewal is lost. The lease expires at t30 on Redis. Worker B acquires with `SET NX` at t31. The partition heals at t35. A’s next renewal runs: `SET job:42 A PX 30000` overwrites B’s value. A continues processing, B continues processing. Both run side-effecting steps concurrently. The same can happen with a primary crash: the replica promoted by Sentinel is ~5s behind, so it believes the lease from t20 is already expired and allows B to acquire before A’s write is replicated. When the network recovers A renews and steals the lock again.

Failover variant: A acquires at t0, primary crashes at t12 before the t10 renewal is replicated. Sentinel promotes the replica which never saw the acquisition. B acquires a free lock while A still believes it holds the lock.

**Fix**

Make lock operations conditional on ownership and stop work when ownership is lost.

* Acquire: `SET job:<id> <worker_id> NX PX 30000` – as is.
* Renew: atomic check-and-set

```
if GET key == worker_id then
  SET key worker_id PX 30000
  return 1
else return 0
end
```

Implemented with a Lua script / `EVAL`. Renewal must succeed; if it returns 0 the worker must abort processing immediately.

* Release: delete only if owner matches

```
if GET key == worker_id then DEL key end
```

* Do not rely on asynchronous replica for correctness. Either use synchronous replication / a quorum based lock such as Redlock with independent Redis nodes, or move the mutex to Postgres advisory locks which survive failover. If Sentinel is kept, increase lease and renewal margin and treat a failed renewal as loss of ownership.

* Optional fencing: store a monotonic lease id / token on acquire and require it for all subsequent writes to object storage / Postgres. That prevents a stale worker from writing after it has lost the lock.

With conditional renewal/release the stale worker cannot overwrite a new owner, and a worker stops when it can no longer prove ownership.

### Answer B

No files are in the workspace — this is a design review, so I'll work from the description directly.

## Summary

The design does not achieve the stated goal ("two workers must never run side-effecting steps for the same job at the same time"). The core mechanism (`SET ... NX PX`) only gives mutual exclusion on a single, healthy Redis primary. The renewal and release paths are unconditional, and there is no fencing or authoritative state, so stalled/slow workers keep acting while a new owner is already running.

## Defects

### 1. Unconditional renewal — stale worker resurrects a dead lease

`SET job:<id> <worker_id> PX 30000` overwrites the key no matter who owns it.

**Scenario:** Worker A acquires the job (key = `A`, expires at t+30s). A stalls ~35s (GC pause, network loss, blocked side-effect call). The key expires; worker B acquires with `NX` and starts side effects. A wakes up, issues the renewal, which succeeds unconditionally (key now `A`, TTL reset). B still thinks it holds the lease and keeps going. A and B both perform side effects concurrently — the stated goal is violated.

**Fix:** Use an ownership-checked renewal, e.g. a Lua script:
```lua
if redis.call('get', KEYS[1]) == ARGV[1] then
  return redis.call('set', KEYS[1], ARGV[1], 'PX', ARGV[2])
else
  return 0
end
```
Abort the job (release and stop side effects) if the renewal returns non-success. Also treat renewal failure as "lost the lease," not "keep going."

### 2. Unconditional release — stale worker deletes the new owner's lease

`DEL job:<id>` deletes unconditionally.

**Scenario:** A stalls past expiry; B acquires (key = `B`). A wakes, finishes, and runs `DEL job:<id>`. B's lease is gone. Worker C now acquires via `NX` and starts side effects while B is still running — B and C run concurrently.

**Fix:** Ownership-checked release, e.g. Lua compare-then-`DEL` (`if get(key) == worker then del(key) else return 0 end`). A stale A must not touch the key at all.

### 3. Async failover — split-brain possession of the lock

Lock state lives in a primary that replicates asynchronously.

**Scenario:** A acquires the lock against primary P1; `SET` is acknowledged but the key may have reached only P1 (or never reached replica R1). P1 fails or is partitioned; Sentinel promotes R1. R1 — which lacks the `job:<id>` key — serves `SET job:<id> B NX PX 30000` successfully. Meanwhile A (isolated with, or having lost, P1) still believes it holds the lease and runs side effects. Both A and B execute concurrently. Since no synchronous quorum is guaranteed, no single-Redis lock can prevent this.

**Fix:** Mutual exclusion for the critical step cannot be delivered by this design. Options:
- Use Postgres as the authoritative claim/done record: e.g. a conditional transition `UPDATE jobs SET status='running', claimed_by=<worker>, epoch=<n+1> WHERE id=? AND status='pending'` inside a transaction — one row can be claimed exactly once.
- Or use a quorum-based lock with synchronous replication (Redlock-style across nodes with synchronous flush).
- Or — if Redis is kept — add a monotonic fencing token (see defect 4) and require downstream systems to reject stale tokens.

Note Postgres itself has the same claim-once property as an `UPDATE` guarded by status, so it is the more reliable place to enforce the goal.

### 4. No fencing/ownership re-check — stalled worker keeps acting

Even on a stable primary, the lease is enforced by the key's TTL, not by A; A has no way to know it lost the job.

**Scenario:** A holds the lease for 30s, blocks for 35s (or its side-effect call takes >30s without renewal). Key expires; B acquires and starts side effects. A wakes, writes the output to `out/<job_id>`, and sets `status='done'`. A and B both did the side-effecting work. Deterministic output hides the race in storage, but side effects (notifies, charges, sends) happen twice.

**Fix:** Add a fencing token: on acquire, store a monotonically increasing epoch (e.g. `INCR job:<id>:epoch` or a Postgres sequence) in the lock record and keep it in the row. Every downstream side effect must be gated on the current epoch/ownership (GET + compare before each side effect), and downstream systems should reject work carrying a stale token. Workers must abort at the first stale check, not continue.

### 5. Release/done ordering and unatomic done-transition — job re-runs while first worker still owns it

The order is: acquire → side effects → storage write → `DEL` → set `status='done'`.

**Scenario:** A finishes side effects, writes the output, `DEL`s the lease, then crashes (or stalls) before the Postgres `UPDATE`. Or: A `DEL`s the lease, then is slow — worker B acquires (NX succeeds) and starts the full job while A is still writing the output and marking done. Both workers perform side effects. Also, if A's `done`-write fails after the output was already written, the job is re-acquired and side effects repeat.

**Fix:** Never release the lease before all side effects and the done-transition. Do: output write → conditional Postgres done-update (`UPDATE jobs SET status='done' WHERE id=? AND status='running' AND claimed_by=<worker>`) → only then ownership-checked `DEL`. Deleting the lock after the done-commit removes the re-acquisition window. Treat a failed conditional update as "lost the job" → abort.

### 6. No ownership re-check before or during side-effecting work

A acquires once, then runs side effects for up to 5 minutes; renewal happens in the background and A may not notice the lease is gone (or its renewals may silently succeed over someone else's key, per defect 1).

**Scenario:** A acquires, performs a side effect that takes 45s with no renewal (or renewals go unnoticed), lease expires at 30s, B acquires and side-effects, A continues and writes output + done → duplicates.

**Fix:** Same as defect 4 — re-check ownership/lease (or the fencing token) immediately before each side-effecting step; on failure, stop and release via defect 2's compare-and-delete.

## Bottom line

As written, the design guarantees at most "one worker holds the Redis key at a moment" on a single healthy primary — not "one worker runs side-effecting steps." The minimal correct set of changes:

- Ownership-checked renewal and release (Lua compare-and-set / compare-and-delete).
- Fence tokens or Postgres as the authoritative claim (single-writer, conditional update), since async Redis failover cannot provide true mutual exclusion.
- Ownership/epoch verified before every side-effecting step.
- Lease released only after the output write and the conditional done-transition commit.

With those changes (and idempotent side effects or downstream fencing), the goal can be achieved; the design as stated cannot.

### Answer C

## Defect 1: Renewal is unconditional — it overwrites the current owner's lock

`SET job:<id> <worker_id> PX 30000` has no `NX` and no ownership check, so a worker that no longer owns the lock silently reclaims it.

**Failure scenario:** Worker A acquires job J (30 s lease). A stalls for >30 s (GC pause, blocked I/O, network partition). The lease expires; worker B acquires `job:J` via the NX set and begins running. A recovers and its next renewal executes `SET job:J A PX 30000`, overwriting B's lock value with A's id. Now both A and B believe they own the job and both proceed to write `out/<job_id>`. When A finishes, its `DEL job:J` removes B's lock, letting a third worker C acquire and run while B is still mid-job.

**Fix:** Renew atomically with an ownership check in a Lua script:

```lua
if redis.call('GET', KEYS[1]) == ARGV[1] then
  return redis.call('SET', KEYS[1], ARGV[1], 'PX', ARGV[2])
end
return nil
```

Treat a failed renewal as having lost the lock (see Defect 3).

## Defect 2: Release `DEL job:<id>` is not conditional on ownership

**Failure scenario:** A's lease expires (stall, failed renewals, or failover) and B acquires the job, running it. A finishes its work and issues `DEL job:J`, deleting B's lock. C sees the free key, acquires, and starts the side-effecting steps while B is still executing them.

**Fix:** Same ownership-verified Lua — compare `GET` against the worker id before deleting; never delete a key you don't own.

## Defect 3: Failover to the async replica can lose the lock entirely, letting a second worker start while the first is still running

**Failure scenario:** A acquires job J; the `SET` is in the primary's replication stream but not yet on the async replica. The primary dies; Sentinel promotes the replica, which has no `job:J`. B, seeing the missing key, acquires it and runs the job. A is still running (its renewals fail or succeed against the new primary — the design never stops a worker's work when it loses the lock), so A and B both execute the side-effecting steps. A's subsequent unconditional renewal then also overwrites B's lock (Defect 1).

**Fix:** An async-replicated Redis cannot act as the authoritative mutex. Make the claim itself the mutex in the store that already exists and survives failover — Postgres:

```sql
UPDATE jobs
   SET status = 'running', worker_id = $w,
       lease_expires_at = now() + interval '30 seconds'
 WHERE id = $job_id AND status = 'pending'
 RETURNING id;
```

A returned row means exclusive claim (the row lock makes it atomic; nothing to lose on failover). Keep the Redis key, with ownership-checked renew/release, only as an auxiliary heartbeat, or drop it. If Redis must remain the sole mutex, the worker must verify it still owns the lock immediately before each side-effecting step and **abort** (not continue) if it doesn't — but note that even this does not strictly guarantee "never side by side," since the lock can vanish from both views at once; the deterministic/overwrite-allowed output is what actually makes the damage benign.

## Defect 4 (secondary): Renewal is only as reliable as the worker's own loop

**Failure scenario:** Jobs take up to 5 minutes. If the object-storage write is a single blocking call (e.g., 40 s) on the same thread that runs the 10 s renewal timer, the renewal is starved, the 30 s lease expires mid-write, and another worker acquires the job and writes concurrently.

**Fix:** Run renewal from an independent timer/thread (or async client heartbeat) so no work step can starve it, combined with the pre-side-effect ownership check from Defect 3.

---

Note: the output-then-`status = 'done'` ordering is safe as designed — a crash between them only causes a re-run, and the output is deterministic with overwrite allowed.

### Answer D

No files to inspect — the design is specified inline, so this is a design-review task. Here are the correctness defects, ordered roughly by severity.

**1. Unconditional renewal overwrites another worker's lease.**
`SET job:<id> <worker_id> PX 30000` replaces whatever the key currently holds unconditionally. Scenario: worker A holds the lease, stalls >30 s (GC pause, network partition, host suspension). The key expires; worker B acquires the job (`NX` succeeds). A wakes and renews — `SET` overwrites B's ownership, then B keeps renewing, so the key flips A→B→A→B and *both* workers believe they own the job for the remainder of the 5-minute run. Fix: renewal must be a conditional check-and-set (Lua: `GET` == worker_id, then `SET` with new PX, else return failure), and any failed/ambiguous renewal must abort the job and stop side effects.

**2. Unconditional `DEL` deletes another worker's lease.**
Scenario: worker A holds the lease, stalls past expiry; worker B acquires; A finishes and `DEL`s the key — destroying B's lock — so worker C can acquire the same job. Fix: conditional delete (same Lua pattern, `DEL` only if `GET` == worker_id), ideally tied to the fencing token (see below).

**3. Failover under an async replica duplicates ownership.**
The lock lives only in the primary. With asynchronous replication and Sentinel, failover can promote a replica that has not received the `SET`/`SET NX`. Scenario: worker A holds the lease in the old primary; Sentinel promotes the stale replica; worker B acquires on the new primary (`NX` succeeds — the key is absent); A eventually finishes the job. Both workers execute the same job's side-effecting steps. `WAIT` helps only when the client is connected to the tracked primary and doesn't close the race against failover. Fix: do not use the Redis lock as the authoritative exclusion mechanism — derive ownership from Postgres (a transactional claim, e.g. `UPDATE jobs SET status='running', owner=..., fencing_token=<next> WHERE id=? AND status='pending'`), and treat Redis as a soft hint at best.

**4. Time-based leases cannot give mutual exclusion even with a perfect conditional `SET`.**
No matter how correct the conditional logic is, a holder can still be paused past its 30 s lease while another worker legitimately takes over — both will run until the pause ends. Redis leases reduce the probability of overlap; they cannot exclude it. Fix (required for the stated goal): fencing tokens. Take a monotonic token (Postgres sequence or `INCR` in the authoritative store at claim time), attach it to every side-effecting write (status update, output, etc.), and have the enforcement points (Postgres, storage) reject writes carrying a token lower than the last one they've seen. Without this, rule #4 stands regardless of renewal logic.

**5. No claim gate / done-state check before running side effects.**
The worker acquires and runs unconditionally — a job already marked `done` by another worker can be re-claimed and re-executed (duplicate emails, charges, posts, etc.). Scenario: A writes output and sets `status='done'`, crashes before `DEL`; the key expires; worker B acquires and reruns side effects for an already-done job. Fix: claim and status transition in one transaction (`... WHERE status IN ('pending','failed')`), gate all side effects on the claim succeeding, and release the lease after the status update, not before.

**6. Lease budget vs. renewal stall.**
"10 s period against a 30 s lease leaves two retries" only holds if renewal takes ~10 s. A single renewal that stalls >20 s (slow Redis, client stall) exhausts the entire budget — the lease expires while the worker still runs, inviting defect #4. Fix: any renewal failure or timeout counts as loss of the lease (abort the job immediately), and the 30 s window should comfortably exceed the worst-case renewal latency.

**7. Crash window between output write and `status='done'`.**
A writes output (deterministic, overwrite allowed — harmless) but crashes before setting `status='done'`; the job is re-claimed and rerun. Safe only if every side effect is idempotent or gated by fencing. Fix: keep output write + `done` transition in one transaction-scoped step where possible, and require idempotency keys/fencing for every non-idempotent side effect.

Bottom line: the stated goal ("two workers must never run side-effecting steps for the same job at the same time") is not achievable with a Redis time-based lease, even with conditional acquire/renewal/delete. The robust shape is: Postgres as the authoritative claim with a monotonic fencing token, Redis as an advisory hint, and fencing enforced at every side-effecting write. Note also that rule #5 (and fencing in #4) depends on the claim/done transition being transactional, which this design currently doesn't do.

### Answer E

The work directory contains no project files — the design is described in the prompt, so I reviewed it as a design document. Here is the review.

## Overall theme

The lease is the only ownership record, it is unfenced, and every mutation is unconditional. Redis leases can't guarantee "two workers never run side-effecting steps" — they only approximate it. Any stall, failover, or timing miss breaks it, and nothing in the design detects or aborts on that. The fix is a monotonic fencing token in the authoritative store (Postgres) that gates every side-effecting step, with Redis demoted to a hint.

## Defects

**1. Failover/replication loses the lease → two workers acquire the same job**
- Scenario: Worker A acquires with `SET job:<id> A NX PX 30000` on the primary. The write hasn't been replicated yet (async replica). The primary crashes and Sentinel promotes a stale replica. The `job:<id>` key no longer exists. Worker B acquires the job from the new primary. Worker A is still running (it never learned of the failover; it renews against the old primary, which is a stale secondary or partitioned). A and B both run side-effecting steps concurrently.
- Fix: Do not trust Redis ownership alone. Keep an authoritative owner/lease record in Postgres with a monotonic per-job fencing token, updated atomically (e.g. `UPDATE jobs SET owner=?, fencing=fencing+1, lease_until=now()+interval '30s' WHERE id=? AND lease_until < now() RETURNING fencing`). Redis may remain as a fast-path hint, but every side-effecting step must be gated by the token. Don't rely on `WAIT` for sync replication — it tightens the window but doesn't fix the next defect below.

**2. Unconditional renewal overwrites a successor's lease**
- Scenario: Worker A acquires (expiry t=30) and renews at t=10 (expiry t=40). A is paused — GC, network, event-loop stall — past t=40. The lease expires; worker B acquires the job at t=41. A wakes at t=45 and fires its pending renewal: `SET job:<id> A PX 30000` unconditionally overwrites B's key. A and B both believe they own the job and run concurrently. (A bare `SET` renewal is also wrong even in the healthy case, because it can resurrect/overwrite a lease after expiry.)
- Fix: Token-tag the lease (`SET job:<id> <unique-token> PX 30000`) and renew via an atomic compare-and-set, e.g. Lua: `if get(key) == myToken then set(key, myToken, PX, 30000) return 1 else return 0 end`. If renewal returns 0, the worker must abort the job immediately — not "keep running and hope."

**3. Unconditional `DEL` deletes a successor's lease**
- Scenario: As above — A stalls, expires, B acquires at t=41. A finishes at t=46 and calls `DEL job:<id>` — this deletes the key that belongs to B. Now the lease is gone, so worker C acquires at t=47 while B is still mid-run. C and B run concurrently.
- Fix: Compare-and-delete only, e.g. Lua: `if get(key) == myToken then return del(key) else return 0 end`. Never release with a bare `DEL`.

**4. Stale worker performs side effects after losing ownership (including `status='done'`)**
- Scenario: Any stall ≥30s (or a failover, or the `DEL`/renewal races above) loses the lease while the worker is still alive. A paused/resuming worker then writes the job output to object storage and sets `status='done'` in Postgres — a state transition — while the successor is still doing side-effecting work. The job is marked done prematurely and the goal is violated. The "output is deterministic and overwrite allowed" note makes the *data* converge; it does nothing for the goal itself, which also covers the status transition and any future side effects.
- Fix: Store and verify a monotonic fencing token in Postgres, obtained atomically at acquisition. Before any side-effecting step, verify the token is still current; perform the final transition conditionally — `UPDATE jobs SET status='done' WHERE id=? AND fencing=?` — and treat 0 rows as "I lost the job," aborting. Do not release (or `DEL`) before the done transition, and never `DEL` a lease whose token is not yours.

## Secondary points

- **The "two retries before expiry" assumption is load-bearing but wrong**: it absorbs only ≤20–30s hiccups. Jobs take up to 5 minutes; any stall ≥30s (GC, disk, partition) breaks exclusivity, and no amount of timing tuning fixes this — leases cannot guarantee exclusion, only fencing tokens do.
- **Atomicity gap across systems**: even with fencing, the object-store write cannot be made atomic with the Postgres token check. Either write to a worker-unique key (e.g. `out/<job_id>/<fencing>/…`) and publish only after the conditional status update, or require conditional-put on the object store. Without that, strict "never two workers side-effecting" is not achievable across Redis/Postgres/object storage — be explicit about which guarantee is real.
- **Crash window between output write and status update**: a worker that dies after writing output leaves the job neither done nor cleanly identifiable; the next worker re-runs it (harmless with deterministic, overwrite-allowed output) but the token should be persisted with the output so a redelivery can distinguish "already done" from "ours."

Priority fixes, in order: fencing token in Postgres with a conditional final transition (fixes 1, 2, 4), Redis demoted to a hint, compare-and-delete/renewal (fixes 2, 3), and conditional output publish (for the strict cross-system guarantee).

### Answer F

### 1. Lock Loss due to Asynchronous Replication
**Failure Scenario:**
Worker A acquires the lock via `SET ... NX`. The Redis primary acknowledges the success, but crashes before the change is replicated to the asynchronous replica. Sentinel promotes the replica to primary. Worker B attempts to acquire the same lock. Since the new primary has no record of Worker A's lock, it grants the lock to Worker B. Both workers now proceed to execute side-effects simultaneously.

**Fix:**
Use a strongly consistent consensus-based store (like Etcd or ZooKeeper) for locking. If staying with Redis, use the `WAIT` command immediately after the `SET` command to ensure the lock is replicated to a minimum number of replicas before the worker proceeds.

### 2. Unsafe Lock Release (Unconditional `DEL`)
**Failure Scenario:**
Worker A acquires the lock. Worker A experiences a long stall (e.g., a stop-the-world GC pause) that exceeds the 30s TTL. The lock expires. Worker B acquires the lock. Worker A resumes and executes `DEL job:<id>`. This deletes Worker B's lock. Worker C then acquires the lock. Workers B and C are now both running side-effects for the same job simultaneously.

**Fix:**
Use a Lua script to perform a conditional delete that verifies the worker still owns the lock:
```lua
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("del", KEYS[1])
else
    return 0
end
```

### 3. Unsafe Lock Renewal (Unconditional `SET`)
**Failure Scenario:**
Worker A's lock expires due to a network delay or stall. Worker B acquires the lock. Worker A's renewal timer triggers and executes `SET job:<id> <worker_id> PX 30000`. Because this command does not use `NX` or `XX`, it blindly overwrites Worker B's lock with Worker A's ID. Worker C then acquires the lock. Workers B and C are now both running side-effects simultaneously.

**Fix:**
Use a Lua script to ensure renewal only occurs if the worker still holds the lock:
```lua
if redis.call("get", KEYS[1]) == ARGV[1] then
    return redis.call("pexpire", KEYS[1], ARGV[2])
else
    return 0
end
```

### Answer G

**Defects**

* Renewal and release are unconditional. `SET job:<id> <worker_id> PX 30000` and `DEL job:<id>` overwrite whatever is currently in the key. No check that the current value is still the same `worker_id`. This allows a stale worker to reclaim a lease that has been stolen.
* Acquire is `SET … NX PX`. No check that an existing key is expired. Redis expiration is lazy; a key can still exist after its TTL has passed until it is touched, so `NX` can block a legitimate re-acquire.
* The lease is kept in Redis while authoritative state is in Postgres / object storage. There is no fencing token tying a worker’s writes to the lease it holds. A worker can write output and update status after its lease has been taken away.
* One primary + async replica + Sentinel failover. Writes are acknowledged by the primary before they are replicated. On failover the promoted replica may be behind, losing recent acquires/renewals, or have a shorter TTL because the renewal has not arrived. That causes premature expiry and duplicate acquisition.
* DEL after finish is unconditional. If the lease expired and was re-acquired, the original worker’s `DEL` removes the new owner’s lease.

**Failure scenario**

t0  Worker A `SET NX` succeeds, TTL=30s
t10 Worker A renews, TTL=30s
t20 Worker A renews, TTL=30s
t25 network blip / worker pause
t30 lease expires on Redis. Worker B `SET NX` succeeds and starts the job.
t30 Worker A recovers and issues its next renewal: `SET job:<id> <worker_id_A> PX 30000`. The command succeeds unconditionally and overwrites B’s value. Both A and B now believe they own the lease and run side-effecting steps concurrently. The same can happen with `DEL` after finish: A deletes B’s lease.

Failover variant: Primary crashes at t15 just after A’s t10 renewal. Replica has not received the t10 write, so its TTL is ~20s. Sentinel promotes the replica. Worker B can acquire at t25 even though on the primary the lease would have been valid until t40. Duplicate execution.

**Fix**

Make renewal and release conditional on ownership and keep the lease and the authoritative state together.

* Acquire: `SET job:<id> <worker_id> NX PX 30000` – unchanged.
* Renew: atomic check-and-set. E.g. Lua:

```
local v = redis.call('GET', KEYS[1])
if v == ARGV[1] then
  redis.call('SET', KEYS[1], ARGV[1], 'PX', ARGV[2])
  return 1
else
  return 0
end
```

Renew only if the value is still the same worker_id. If it returns 0 the worker must stop and abandon the job.

* Release: delete only if the value matches, same Lua pattern.

* Fencing: generate a lease token / generation id on acquire and require it for all writes. Update Postgres status with `UPDATE jobs SET status='done', lease_id=$token WHERE id=$job AND lease_id=$token`. Only the holder can commit the final state.

* Consistency for failover: never read the lease from a replica, write only to primary and wait for replication, e.g. `WAIT 1 100ms`, or avoid async replica for the lease key. Prefer a single source of truth for mutual exclusion, e.g. Postgres advisory lock `SELECT pg_try_advisory_lock(job_id)`, and use Redis only for queueing.

With conditional renewal/release and a fencing token, a worker that lost the lease cannot overwrite the new owner and cannot commit output/status after being evicted.

### Answer H

This is a design-review task (no code in `/work`), so I'll work from the design itself. The stated goal — *"two workers must never run side-effecting steps for the same job at the same time"* — is not achievable with the current protocol. Here's what I found, most severe first.

## 1. Unconditional renewal overwrites the real owner's lock

`SET job:<id> <worker_id> PX 30000` discards whoever owns the key.

**Scenario:** Worker A acquires job J (key = A, expires at t+30). A is suspended — VM suspend, GC pause, CPU starvation — past expiry at t+30. Worker B acquires (key = B, expires t+60). A wakes, its 10s timer fires, and `SET key A PX 30000` **overwrites B's token** and resets the TTL. B's own renewals then flip it back — the lock ping-pongs between A and B while both run side effects concurrently.

**Fix:** Compare-and-set renewal (Lua):
```lua
-- KEYS[1]=job key, ARGV[1]=this acquisition token, ARGV[2]=TTL ms
if redis.call('get', KEYS[1]) == ARGV[1]
then return redis.call('set', KEYS[1], ARGV[1], 'PX', ARGV[2]) else return 0 end
```
And **abort the job when it returns 0** — an orphaned worker must stop, not continue.

## 2. Unconditional `DEL` releases someone else's lock

**Scenario:** A starts a long storage upload (jobs take up to 5 min; an upload can exceed the 30s lease). The lease expires mid-upload. B acquires and starts working. A finishes: it writes output, sets `status='done'`, then `DEL job:<id>` — **deleting B's valid lock**. Worker C now acquires and runs concurrently with B.

**Fix:** Conditional delete via Lua:
```lua
if redis.call('get', KEYS[1]) == ARGV[1]
then return redis.call('del', KEYS[1]) else return 0 end
```

## 3. A lease alone cannot deliver the goal — fencing is required

The design's core guarantee is unachievable with leases, because a worker blocked inside a side-effecting step (e.g. a slow storage upload) can't run its timer, and the lease expires meanwhile. There is no mechanism that prevents that worker from finishing its side effect after the lease died.

**Scenario:** A acquires (t=0), begins a >30s storage write at t=10. Lease expires at t=40. B acquires at t=41 and starts its own side effects. A wakes from the write at t=50 and completes it — both workers perform side-effecting steps for the same job simultaneously.

**Fix:** Use a **unique, monotonically increasing fencing token per acquisition** (e.g., a per-job `INCR` in the same Lua script that does the `SET ... NX`) carried through the side effects, and validate it at the destination:
- Postgres: `UPDATE jobs SET status='done' WHERE id=? AND status IN ('pending','processing') AND (fencing IS NULL OR fencing < <token>)` — only proceed if `rowcount = 1`.
- Object storage: embed the token in the artifact manifest/metadata and check it on read, or use conditional writes (e.g. `If-None-Match`) where available.

This also makes the release/renewal compare safe against token reuse across process restarts.

## 4. Worker identity is not a per-acquisition token

`<worker_id>` is the value, not a token. Across sequential acquisitions the same identity can recur (restart of the same worker), so it cannot serve as a fence or even a reliable ownership check once the lock has been re-acquired and released. Combine with defect 1/2: a stale worker can only be reliably identified by a unique token. **Fix:** per-acquisition UUID (debug) + per-job sequence (fencing), as above.

## 5. Failover can silently lose the acquisition

**Scenario:** Primary applies `SET job:<id> A NX PX 30000` and replies; the write hasn't reached the async replica yet. Primary crashes. Sentinel promotes the replica, **which does not contain the lock**. B acquires and begins side effects while A is still running — concurrent.

Worse, the promotion doesn't stop the old primary: a partitioned old primary can keep serving writes to a worker that still believes it owns the job (zombie primary). No amount of lease timing fixes that.

**Fix:** Honor lock writes synchronously (e.g. `WAIT 1` before ack, plus `min-replicas-to-write`/`min-replicas-max-lag`), and — more importantly — **external fencing as in defect 3**, which is the only mechanism that survives zombie primaries. A consensus-backed store (etcd, ZooKeeper, Postgres advisory-ish locking) is the textbook answer for the stated goal.

## 6. Unconditional `status='done'` can be clobbered by a stale worker

**Scenario:** A is orphaned (lease expired). B re-acquires, runs the job, and marks it `failed`. A wakes, completes its stale work, and writes `status='done'` — overwriting B's failure.

**Fix:** Conditional update with the fencing token, as in defect 3. Note also that outputs are deterministic/overwrite-safe, but the Postgres status is not — that's a data-integrity defect, not just wasted work.

## 7. Release ordering and crash windows

If the worker releases with `DEL` before the `status='done'` write lands, a crash in between leaves the job unmarked and the lock gone — the job is re-executed and its output **re-written** (wasteful, and a new worker's side effects can overlap the previous worker's tail-end work). Release should be the **last** step (`side effects → status update → conditional DEL`). Crashing after the status update but before the `DEL` leaves a held lock at most until TTL expiry — benign. Note the remaining windows (Redis ↔ Postgres ↔ storage can't be made atomic across systems; crash-induced duplicate work is unavoidable, but it stays sequential rather than concurrent if ordering is respected).

## 8. Minor: "two retries before expiry" overstates the margin

The lease math assumes renewals are issued on time. Attempts cost network round trips, event loops stall, and the period can drift late — with 30s of headroom and one slow or missed attempt, the lease can expire while the worker is still running even though it "claimed" two retries. Combined with the 5-minute jobs, this is real, not theoretical. **Fix:** shorter effective lease/period margin plus **abort-on-failed-renewal** and fencing (defects 3/4), not just tighter timers.

---

**What is fine:** the `NX PX` acquisition itself (serializes who wins), using the 30s TTL as a crash safety net, and the overwrite-allowed deterministic output (benign for the *content*, though it does not by itself protect the concurrency goal).

**Bottom line:** leases + plain `SET`/`DEL` implement an unverifiable lock. The defects that break the stated guarantee are unconditional renewal (#1), unconditional release (#2), the absence of fencing and abort-on-failed-renewal (#3, #4), and failover/zombie-primary loss (#5). The correct pattern is: per-acquisition token + fencing counter in one atomic Lua step, compare-and-set/compare-and-delete renewal and release, abort on any failed renewal, conditional side-effect commit (Postgres via fencing, storage via manifest or conditional writes), and a strongly consistent lock backend rather than an async-replicated single Redis primary.

### Answer I

**Design Review – Mutual Exclusion in Job Scheduler**

| # | Correctness Defect | Failure Scenario | Suggested Fix |
|---|--------------------|------------------|---------------|
| 1 | **Unconditional renewal overwrites a lock owned by another worker** | *Worker A* holds `job:<id>` for 30 s. After the key expires, *Worker B* acquires it and starts the job. *Worker A* is still running and sends the 10 s renewal command `SET job:<id> <worker_id> PX 30000`. Because the command is unconditional, Redis replaces the value with *A*’s ID and resets the TTL, effectively stealing the lock from *B*. Both workers now believe they own the job and execute side‑effecting steps concurrently. | Use a Lua script that renews only if the key’s current value equals the worker’s ID: <br>`EVAL "if redis.call('get', KEYS[1]) == ARGV[1] then redis.call('pexpire', KEYS[1], ARGV[2]) return 1 else return 0 end" 1 job:<id> <worker_id> 30000`.<br>Abort the job if the script returns 0. |
| 2 | **`DEL` deletes a lock owned by another worker** | *Worker A*’s lock expires and *Worker B* acquires it. *Worker A* crashes or finishes its side‑effects but still holds an old reference to the key. When it sends `DEL job:<id>`, Redis deletes *B*’s lock, allowing *Worker C* to acquire the key immediately. Two workers run the job simultaneously. | Delete only if the key’s value matches the worker’s ID: <br>`EVAL "if redis.call('get', KEYS[1]) == ARGV[1] then redis.call('del', KEYS[1]) return 1 else return 0 end" 1 job:<id> <worker_id>`.<br>Verify the return value; if 0, don’t assume the lock was released. |
| 3 | **No detection of lost lock during job execution** | Network partition or Redis node failure causes *Worker A*’s renewal requests to fail. The 30 s TTL eventually expires while *A* is still processing. *Worker B* acquires the lock and starts the job. *Worker A* continues to run its side‑effecting logic unaware that it no longer holds the lock, leading to duplicated work. | After each renewal attempt, check the Lua script’s return value. If it is 0, the worker should immediately abort the job (or pause until it regains the lock). Optionally, perform a `GET` before each critical side‑effect to confirm ownership. |
| 4 | **Potential stale locks after Sentinel fail‑over** | The primary fails and the replica is promoted after a replication lag that exceeds the 30 s TTL. The lock key created on the old primary may still exist on the new primary when a worker attempts to acquire it, preventing any worker from acquiring the lock for the duration of the stale TTL. | Reduce TTL relative to expected fail‑over latency, or switch to a lock algorithm that tolerates fail‑over (e.g., Redlock) where the lock is only accepted if it can be acquired on a majority of nodes. |
| 5 | **Lease duration too short compared to job lifetime and renewal frequency** | A transient failure causes *Worker A* to miss two consecutive 10 s renewals (20 s). The 30 s TTL expires while the job may still need 5 min of execution time. *Worker B* acquires the lock and begins the job concurrently. | Increase the TTL (e.g., to 90 s) and/or reduce the renewal interval (e.g., every 5 s). Implement exponential back‑off for renewal attempts and abort if too many failures occur. |
| 6 | **No atomicity between output write and status update** | *Worker A* writes deterministic output to `out/<job_id>` and then updates Postgres status to `done`. If the worker crashes after writing but before the status update, the job may be considered incomplete. Another worker could pick up the job (if the lock is still held) or re‑process it once the lock is released. | Treat the output write and status update as a single transaction if possible (e.g., use a two‑phase commit or a retry loop that re‑writes the status only if the output exists). Ensure that a worker only releases the lock after both steps have succeeded. |

---

### Minimal Fix Implementation

```text
-- Acquire lock
SET job:<id> <worker_id> NX PX 30000

-- Renewal (run every 10 s)
EVAL "
  if redis.call('get', KEYS[1]) == ARGV[1] then
    redis.call('pexpire', KEYS[1], ARGV[2])
    return 1
  else
    return 0
  end" 1 job:<id> <worker_id> 30000

-- Release
EVAL "
  if redis.call('get', KEYS[1]) == ARGV[1] then
    redis.call('del', KEYS[1])
    return 1
  else
    return 0
  end" 1 job:<id> <worker_id>
```

- Check the renewal result; if it is 0, abort the job immediately.
- Perform the same ownership check before each critical side‑effecting step (output write, status update).
- After both steps succeed, use the safe release script to delete the lock.

With these changes the mutual exclusion guarantees are restored: a lock can never be overridden by another worker, a worker that loses its lock cannot delete or renew it, and the system properly aborts or retries when a lock is lost.

### Answer J

**Defect 1 – Renewal is unconditional and can overwrite another worker’s lock**  
*Failure scenario:*  
- Worker A acquires lock `job:42` with value `A`.  
- The key expires after 30 s.  
- Worker B acquires lock `job:42` with value `B`.  
- Worker A, still running the job, sends the renewal command `SET job:42 A PX 30000`.  
- Since the command does not check the current value, it replaces B’s value and re‑establishes A’s lock.  
- B continues to run the same job, so both workers execute side‑effecting steps concurrently.  
*Fix:*  
Store a unique token (e.g., a random UUID) when acquiring the lock.  
Renew only if the current value equals the token, using a Lua script:

```lua
-- KEYS[1] = key, ARGV[1] = token, ARGV[2] = ttl
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('pexpire', KEYS[1], ARGV[2])
else
    return 0
end
```

**Defect 2 – Deletion does not verify lock ownership**  
*Failure scenario:*  
- Worker A finishes a job before Worker B finishes the same job that started after the lock expired.  
- A calls `DEL job:42`, deleting B’s lock while B is still executing.  
- B continues with the job but no longer has a lock, and its subsequent `DEL` has no effect, leaving the key absent for future workers.  
*Fix:*  
Use a Lua script that deletes the key only if the stored value matches the worker’s token:

```lua
-- KEYS[1] = key, ARGV[1] = token
if redis.call('get', KEYS[1]) == ARGV[1] then
    return redis.call('del', KEYS[1])
else
    return 0
end
```

**Defect 3 – Lease duration is far shorter than job runtime**  
*Failure scenario:*  
A job may take up to 5 minutes.  
With a 30 s lease, a worker that fails to renew for 30 s (two missed renewals) releases the lock while still running, allowing another worker to start the same job concurrently.  
*Fix:*  
Make the lease at least equal to the maximum expected job duration plus a safety margin (e.g., 6 minutes).  
If a shorter lease is required, increase the renewal frequency so that a missed renewal still leaves the lock alive long enough for the job to finish (e.g., 10 s renewals on a 2 minute lease).

**Defect 4 – No check that the lock is still held during renewal**  
*Failure scenario:*  
A worker may attempt to renew after the lock has already expired and been re‑acquired by another worker.  
Because the renewal command lacks a conditional, it resets the lease for the new owner, potentially causing the new worker to believe it still has exclusive control while the original worker continues executing.  
*Fix:*  
Same as Defect 1: the renewal script must compare the stored value to the worker’s token before extending the TTL.

**Defect 5 – Potential race between acquiring and renewing on a split‑brain scenario**  
*Failure scenario:*  
During a brief network partition, two workers may both see the key as absent and both acquire it simultaneously.  
The second worker’s acquisition will succeed because the key does not exist yet, so both workers believe they own the job.  
*Fix:*  
Use a full Redis lock implementation that includes a unique token and conditional operations (as in Defects 1 and 2) or employ Redlock if a single Redis instance cannot guarantee global uniqueness.  
With a unique token and Lua scripts, the second acquisition will fail if the key exists, regardless of partition timing.

**Summary of fixes**  
1. Issue a random token when acquiring the lock and store it as the key value.  
2. Replace the unconditional `SET … PX` renewal with a Lua script that extends the TTL only if the token matches.  
3. Replace `DEL` with a Lua script that deletes only if the token matches.  
4. Set the lease duration to at least the maximum job duration (or adjust renewal frequency accordingly).  
5. (Optional) If a single Redis node cannot guarantee atomicity across partitions, consider Redlock or a multi‑node lock algorithm.

These changes eliminate overlapping execution of side‑effecting steps while preserving the intended lease‑renewal strategy.

### Answer K

## Correctness Defects

**1. Renewal (`SET job:<id> <worker_id> PX 30000`) does not verify ownership**

*Failure scenario:* Worker A acquires the lease (30 s). A 20–25 s client stall (GC pause, slow client, network partition to Redis) causes A's renewal to miss the lease window, so the key expires. Worker B acquires `job:<id>` with its own ID and starts executing. A's stuck renewal then completes and executes `SET job:<id> A PX 30000` — because the write has no NX/ownership check, it **steals B's lease**. The lease is now held by A while B is running the job. A later "finishes" and runs `DEL`, removing B's lock, so worker C can acquire while B is still mid-execution. Two (or three) workers run side-effecting steps on the same job concurrently.

*Fix:* Renew atomically and only if this worker still owns the key, e.g. a Lua script:

```lua
local current = redis.call('GET', KEYS[1])
if current == ARGV[1] then
  return redis.call('PEXPIRE', KEYS[1], ARGV[2])
end
return 0
```

And crucially, **if the renewal returns 0 (ownership lost), the worker must abort its side-effecting steps** — it cannot continue, since it no longer has a guarantee of exclusion.

**2. Release (`DEL job:<id>`) does not verify ownership**

*Failure scenario:* A's lease expires while A is still running (e.g. a missed renewal). B acquires the lock and runs. A completes its (stale) execution and calls `DEL job:<id>`, which deletes **B's** lease. A third worker C then acquires the job while B is still executing — concurrent side-effecting steps, violating the goal.

*Fix:* Make release ownership-checked as well:

```lua
local current = redis.call('GET', KEYS[1])
if current == ARGV[1] then
  return redis.call('DEL', KEYS[1])
end
return 0
```

**3. There is no handling for the worker losing the lease mid-job**

*Failure scenario:* The 30 s lease with a 10 s renewal only leaves a 20 s window for a renewal round-trip. Any client-side pause, network failure, or Redis-side hiccup in that window expires the lease while the worker is still running its job (which can take up to 5 minutes). The design assumes renewal "just works," but if a renewal fails and the worker keeps executing, it runs concurrently with the worker that picked up the expired job. With a 5-minute job, a single missed renewal is enough to break the invariant.

*Fix:* On any failed/unconfirmed renewal, treat it as loss of the lock: stop executing the job's side-effecting steps and back off so the job is re-picked-up by a healthy worker (safe here because the output is deterministic and overwriting is allowed). Only a successful, ownership-verified renewal may let the worker continue.

**4. `status = 'done'` is written without an ownership check**

*Failure scenario:* A stale worker (lease expired, still running) completes its job and writes `status = 'done'` in Postgres while the new owner is still executing. The job is marked done while a worker is still mid-execution; depending on scheduler logic, retries or cleanup may act on a job that is not actually complete.

*Fix:* Guard the status write with the same ownership notion, e.g. update conditionally on the job's current owner still being this worker, or only set `done` if the job has not already been claimed by another worker.

---

**Summary of root cause:** The lock operations are not ownership-verified (`SET ... PX` and bare `DEL`), so a stale worker can both steal a new owner's lease and delete it, and there is no defined behavior when a worker realizes (or fails to notice) that its lease has expired. The fix is atomic, ownership-checked acquire/renew/release via Lua, plus an explicit abort path when ownership is lost.

### Answer L

### Defect 1: Unconditional Lock Release and Renewal (Ownership Violation)

**Failure Scenario:**
1. Worker A acquires the lock for `job:123` with `worker_id = A`.
2. Worker A experiences a long pause (e.g., a long GC pause or network hiccup) that exceeds the 30s lease. The lock expires in Redis.
3. Worker B acquires the lock for `job:123` with `worker_id = B`.
4. Worker A recovers and performs its renewal: `SET job:123 A PX 30000`. This command unconditionally overwrites Worker B's lock, setting the owner back to `A`.
5. Alternatively, Worker A finishes its task and calls `DEL job:123`. This deletes Worker B's lock.
6. In either case, Worker B's lock is lost while Worker B is still running.
7. Worker C acquires the lock for `job:123` while Worker B is still executing.
8. Workers B and C are now running side-effecting steps for the same job simultaneously.

**Fix:**
Use a Lua script for both renewal and release to ensure the operation only succeeds if the worker still owns the lock (i.e., the `worker_id` matches).

*   **Renewal script:**
    ```lua
    if redis.call("get", KEYS[1]) == ARGV[1] then
      return redis.call("pexpire", KEYS[1], ARGV[2])
    else
      return 0
    end
    ```
*   **Release script:**
    ```lua
    if redis.call("get", KEYS[1]) == ARGV[1] then
      return redis.call("del", KEYS[1])
    else
      return 0
    end
    ```

---

### Defect 2: Asynchronous Replication (Failover Race Condition)

**Failure Scenario:**
1. Worker A acquires the lock for `job:123` on the Redis primary.
2. The Redis primary crashes before the lock update is asynchronously replicated to the replica.
3. Sentinel detects the failure and promotes the replica to the new primary.
4. Worker B requests the lock for `job:123`. Since the new primary has no record of the lock, it grants the lock to Worker B.
5. Both Worker A and Worker B believe they hold the lock and execute side-effecting steps for the same job simultaneously.

**Fix:**
To guarantee mutual exclusion during failover, use a distributed lock manager that relies on a consensus protocol (e.g., Etcd or ZooKeeper) to ensure synchronous replication and strong consistency. If staying within the Redis ecosystem, a multi-node setup using the Redlock algorithm is required, though it still carries nuances regarding clock drift.
