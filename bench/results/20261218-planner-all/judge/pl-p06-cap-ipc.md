# Task pl-p06-cap-ipc

## Prompt

Plan adding capability-based synchronous IPC (seL4/Zircon-style) to a Rust microkernel that currently uses
global integer process ids for messaging. Cover the object model, the syscall surface, the migration path for
existing servers, and the security properties you will test.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Per-process capability table (handles) referencing kernel objects; rights bits and rights attenuation on transfer
2. Endpoint objects with send/receive/call/reply semantics and reply capabilities
3. Capability transfer inside messages and revocation strategy
4. Migration path: compatibility shim mapping old pid messaging onto endpoints, servers ported one by one
5. Fast path / zero-copy considerations for small messages (register-based transfer)
6. Tests for confinement: no ambient authority, forged handle rejected, revoked capability unusable

## Answers

### Answer A

I don't have a file-write tool available in this session, so I'll deliver the full plan here.

---

# Plan: Capability-Based Synchronous IPC for the Microkernel

## 0. Assumptions

The current kernel identifies processes by **global integer PIDs** and has a message-passing primitive that routes by PID (likely with some ambient trust model — any process can message any other). The goal is a seL4/Zircon-style model: **capabilities are the only authority**, IPC is **synchronous**, and existing servers migrate incrementally without breaking the system.

---

## 1. Object Model

### 1.1 Kernel objects

Introduce a typed kernel object table. Every object is referenced only through capabilities.

| Object type | Purpose |
|---|---|
| `Thread` | Scheduling context + IPC endpoint state (call/reply slots). |
| `Endpoint` | The IPC rendezvous channel (seL4-style sync endpoint or Zircon channel pair). |
| `Vmo` | Contiguous memory region (frames for the kernel's own use, user buffers later). |
| `Event` | Lightweight signal/notification object (for edge-triggered wakeups, timers later). |
| `Process/AddressSpace` | Page-table ownership; initially just holds address space root + capability space pointer. |

Object lifetime is **reference-counted by capabilities only**. An object dies when the last cap to it is gone (dropped, revoked, or space torn down). No name-based destruction.

### 1.2 Capabilities

A capability is an unforgeable, kernel-owned handle: `{ object_id, rights: RightsBitSet, extra: Option<SenderRights> }`.

- Capabilities live in a per-address-space **CSpace** (capability space): a sparse array indexed by 32-bit CSpace slots. Userspace passes slots, never raw pointers.
- `Rights` is a bitset intersected on every derivation (seL4 model). At minimum:

```
READ, WRITE          // access to Vmo contents
CALL                 // may invoke on the endpoint's server side
REPLY                // may reply to a pending call
SEND, RECEIVE        // endpoint transfer rights
MANAGE               // derive/revoke caps to this object
GRANT                // re-authorize (minter-like) — v1: allow revoke-only
MAPPING              // map Vmo into an address space
```

- **Derivation is explicit and checked**: `cape_copy`, `cape_mint`, `cape_derive` syscalls. The kernel intersects rights; no way to widen.
- **Unforgeability**: userspace never sees an object ID it can present directly — every IPC operation takes a CSpace slot, and the kernel walks the caller's CSpace. (Optional hardening: per-slot epoch counter to defeat slot-reuse ABA; keep for v2.)

### 1.3 IPC semantics (synchronous)

- `ipc_call(cap_slot, &mut msg)`: blocks the calling thread until the endpoint's holder of `CALL`-side pairing performs a rendezvous. One message in flight per thread per endpoint pair.
- The server executes on its **own thread** (seL4 model: no kernel IPC threads); it uses `ipc_reply` / `ipc_cancel`.
- Message format: fixed-size inline transfer (e.g. 4–12 words, matching a seL4-sized message or Zircon handle bag + payload) plus optional **capability transfer** in the message (send/recv caps across endpoints).
- **Scheduling**: synchronous priority-inheritance-style coupling — when a client blocks in `call`, the server inherits (temporarily) the client's priority; on reply/cancel, it's restored. This prevents priority inversion on the sync path.
- **Cancelability**: a blocked `call` can be canceled by the client (`ipc_cancel`), and a blocked server can have its pending call canceled by the client (seL4 "badged" cancel) so the server can be killed without leaking state.
- Deadlock detection is deliberately **not** in the kernel (seL4 stance); instead the design guarantees acyclic *capability graphs by construction* at the driver level, and tests cover it.

---

## 2. Syscall Surface

New syscalls; keep the old PID-message syscall working during migration (see §3).

```
# Capability management
cspace_create() -> slot                     # new CSpace for a new AS
cape_copy(src_slot, dst_slot)               # intersect rights; dst must be empty or GRANT-capable
cape_mint(src_slot, dst_slot)               # mint a cap with *reduced* rights only
cape_revoke(slot)                           # recursively revoke derivations (needs MANAGE on ancestors)
cape_get_info(slot) -> (ObjectType, Rights, Depth)

# IPC
ipc_call(slot, msg_ptr) -> ReplyStatus      # sync; msg carries inline words + optional caps
ipc_reply(slot, msg_ptr) -> ReplyStatus     # server replies to the thread it was called by
ipc_cancel(slot)                            # cancel a pending call (client-side or on server)
ipc_wait_any(mask, opts) -> (slot, event)   # multiplex: wait on several endpoints/events

# Object ops (typed by object, addressed by slot)
obj_alloc(type, size/hint) -> slot
vmo_map(slot, as_id, vaddr, rights)         # only with MAPPING
vmo_unmap(slot, vaddr)
event_trigger(slot) / event_wait(slot)

# Migration shim (temporary, removed after Phase 3)
legacy_send(pid, msg_ptr)                   # kernel-internal adapter, see §3
legacy_bind(pid, endpoint_slot)
```

Key invariants enforced in-kernel:

1. Every syscall argument that names an object is a **slot in the caller's CSpace** — never a PID for a capability object.
2. Rights checks happen at derivation time *and* use time (double-check, since rights can be revoked).
3. A thread can hold at most one pending `call` per endpoint (avoids rendezvous ambiguity).

---

## 3. Migration Path for Existing Servers

Three phases, each independently shippable; the system must boot and pass its test suite at every phase boundary.

### Phase 0 — Kernel groundwork (no userspace change)
- Land object table, CSpace, capability types, and the new syscalls.
- Existing PID messaging stays untouched; kernel keeps an internal "legacy PID → pseudo-capability" mapping where the kernel fabricates a `SEND`-only cap on the process's message endpoint on behalf of any process (ambient permission preserved). **This is the compatibility seam.**

### Phase 1 — Dual-path servers
- For each server (device drivers, FS, etc.) in priority order:
  1. Add a shim: at boot, server requests endpoints for exactly the PIDs it used to talk to via `legacy_bind`, obtains real caps, and switches its hot path to `ipc_call`/`ipc_reply`.
  2. Keep the legacy path as fallback behind a config flag.
- Order of migration: leaf servers first (drivers with few clients), then core services, then anything that messages the kernel itself.

### Phase 2 — Revoke ambient authority
- Replace `legacy_send`'s fabricate-any-cap behavior with **explicit grants**: a small `init`/`ns` server holds `MANAGE` caps and grants `SEND`/`CALL` to servers at boot according to a declarative policy file (like Zircon's directory + capability routing).
- Remove the "any process can message any PID" fallback; `legacy_send` now returns `EACCES` unless a grant exists. Any server that breaks at this point is one you want to find.

### Phase 3 — Remove the shim
- Delete `legacy_send`/`legacy_bind`, delete global-PID addressing from the message API, and enforce that no kernel-internal path can bypass CSpace. PIDs may remain as opaque *observability* identifiers (for `ps`-style tools) but carry no authority.

**Rollback safety**: each phase is a separate bootable image + policy; the policy file makes Phase 2 rollback a config change, not a reflash.

---

## 4. Security Properties to Test

Split into **enforcement tests** (must hold under all inputs, property-tested) and **isolation tests** (must hold under fault injection).

### 4.1 Capability enforcement
| # | Property | Test method |
|---|---|---|
| S1 | **No unforgeable reference**: a slot from CSpace A never resolves in CSpace B; raw object IDs passed as syscall args are rejected (API shape test). | Fuzz syscall args with values ≥ slot width, IDs from other spaces. |
| S2 | **Rights monotonicity**: a derived cap never has rights ⊄ parent's rights. | Property test: random derivation chains, assert `rights(child) ⊆ rights(parent)`. |
| S3 | **No capability resurrection after revoke**: after `cape_revoke`, all derivations of that cap fail, including caps already handed out. | Revoke-then-use on every derived object type; check kernel state via debug syscall (test-only). |
| S4 | **Slot reuse safety**: close/reopen a slot; stale handles/caps referencing the old object fail. | Deterministic slot-recycling harness + randomized close/reuse fuzz. |
| S5 | **No privilege escalation via IPC**: `ipc_call` transfers only what the message says; server cannot gain client rights. | Message fuzzing; assert server's CSpace unchanged after hostile calls. |

### 4.2 Isolation & liveness
| # | Property | Test method |
|---|---|---|
| S6 | **Fault containment**: a server crashing mid-call leaves the client's state recoverable (reply with error, or pending-call cleared); no kernel object leak. | Fault injection: kill server between `call` and `reply`; assert client unblocks and refcounts drop. |
| S7 | **Cancel correctness**: `ipc_cancel` never leaves a dangling pending-call slot; repeated/cancel-after-reply races are safe. | Race harness with concurrent cancel vs reply. |
| S8 | **Priority inheritance correctness**: a chain of sync calls never allows a low-priority server to preempt a high-priority client. | Priority-trace tests; also stress under many blocked clients. |
| S9 | **Resource exhaustion**: creating/revoking caps in tight loops doesn't leak object-table entries or CSpace entries. | Refcount audit syscall + loop soak test. |
| S10 | **Legacy removal**: after Phase 3, no syscall path accepts a bare PID as authority. | Negative test suite: every syscall probed with PID-shaped args. |

### 4.3 Tooling
- Model the kernel object graph + CSpace in a small abstract model (or use the existing kernel test framework) and run **randomized state-machine testing** against the real kernel comparing observable behavior.
- Add a debug-only `debug_cap_audit` syscall (compile-gated out of release) that dumps refcounts and derivation depths, used by S3/S9.

---

## 5. Execution Order & Risks

1. **Weeks 1–3**: object table, CSpace, caps, `cspace_create`/`cape_copy`/`cape_mint` + S1/S2 tests.
2. **Weeks 3–6**: endpoints, `ipc_call`/`ipc_reply`/`ipc_cancel`, priority inheritance + S6/S7/S8.
3. **Weeks 6–8**: Vmo/Event, rights-revocation machinery + S3/S4.
4. **Weeks 8+**: per-server migration (Phase 1), then policy/grants (Phase 2), then shim removal (Phase 3).

**Main risks**: (a) the compatibility seam in Phase 0 accidentally becoming permanent — mitigate by making `legacy_send` emit a boot-time warning count per call site; (b) deadlocks in the capability graph after ambient authority removal — mitigate by building the dependency policy file *before* Phase 2 and running the whole system under a cycle-detector in CI; (c) performance regression from CSpace walks on the hot IPC path — mitigate with a per-thread resolved-cap cache keyed by slot+epoch (kernel-internal, not visible to userspace).

### Answer B

I don't have a file-writing tool in this environment, so the plan is presented here directly. I'll note the assumption that the workspace is greenfield and that "existing" means the described architecture (Rust microkernel, global integer PIDs for messaging, syscall ABI, preemptive scheduling, per-process address spaces).

# Capability-Based Synchronous IPC — Design & Migration Plan

**Context:** The kernel currently communicates via global integer process ids (PIDs), e.g. `send(pid, msg)` / `recv(...)`. The goal is seL4/Zircon-style capability-based synchronous IPC: messaging authority is no longer ambient via global PIDs but is handed out as unforgeable, rights-scoped handles.

---

## 1. Goals and non-goals

**Goals**
- Replace global integer-PID addressing with capability-based addressing for IPC.
- Synchronous rendezvous semantics (sender and receiver must both be waiting), with optional timeout and non-blocking variants.
- Rights-scoped, derived (mint → grant → transfer) capabilities with a bounded derivation depth.
- A staged migration path so existing servers keep working during rollout, without the kernel silently widening authority.
- A security/test program covering confinement, unforgeability, rights monotonicity, revocation, and rendezvous atomicity.

**Non-goals**
- Async/one-way notifications (a notification object can be added later; design hooks left in place).
- Memory management, scheduling, or process-creation redesign — those stay as-is.
- Removing PIDs entirely (they remain as an observability/debug identifier); the security boundary is capability-based, not PID-based.

---

## 2. Current state and target

**Today:** global PID integer space; any reachable process that knows a peer's PID may send to it. This is a *naming* authority problem: knowledge of an id equals the right to communicate with that process.

**Target:** object-capability model. A process can communicate with another process only if it holds a capability (an unforgeable handle) granting the required rights. Knowledge of a PID is useless without the corresponding capability.

---

## 3. Object model

### 3.1 Capabilities

A capability is a 64-bit handle value carrying **no** meaning beyond its lookup in the kernel's capability table. The kernel, not the client, owns the table and the mapping.

```
CapId { index: u32, generation: u32 }   // packed into u64; opaque to userspace
```

- **Unforgeability:** the client supplies only the u64; the kernel validates `(index < table.len)`, `generation == slot.generation`, the slot is non-empty, the slot's owner is the current process, and — critically — the slot's **rights and object type** match what the syscall requires before acting on it.
- **Generation counters** make reused slots safe (stale handle → `InvalidCap`), preventing ABA confusion. (Global or per-table counter; per-slot is simplest.)
- **No auto `Send`/`Sync`** on capability values at the type level tokens; capabilities are values passed in syscall args, never dereferenceable userspace pointers.

### 3.2 Rights

Rights are a bitmap over the endpoint object. Proposed set:

| bit | meaning |
|-----|---------|
| `SEND` | may participate in a synchronous send / rendezvous-send |
| `RECV` | may receive from the endpoint |
| `GRANT` | may mint derived capabilities (reduced-rights children) |
| `TRANSFER` | may hand the cap to another process via `cap_transfer` |
| `DELETE` | may destroy this cap |

**Rights arithmetic (monotone):** derived caps only *lose* rights: `child.rights = child.requested & parent.rights & parent.remaining_grants`. No syscall path may add rights. This is enforced centrally — all rights-widening must go through the kernel, never the caller.

### 3.3 Objects

- **Endpoint** — the rendezvous IPC channel (the only object type in this phase). Fields:
  - `type` (object tag), `owner` (owning process), `rights-derivation depth` (remaining derivation depth at creation, bounded to a constant, e.g. 2–4),
  - `state` (per the rendezvous state machine in §4),
  - slot bookkeeping for the single sender/receiver,
  - a small bounded buffer or copy-at-commit semantics for the message,
  - a per-endpoint wait-queue.
- **(Optional later) Notification** — one-way, non-copyable signal object, e.g. for interrupts/events; design the rights/object skeleton so it slots in without reworking the capability table.
- **No global PID → endpoint mapping** in the kernel except through the explicit legacy bridge (§5). PIDs are never used for authorization.

### 3.4 Object lifecycle & derivation

- Creation: `cap_alloc(endpoint, rights, parent?, depth?)`.
  - `parent` absent → root cap created with requested `depth ≤ MAX_DERIVE_DEPTH`.
  - `parent` present → child cap; must be ≤ remaining parent grants/rights (enforced). Child's depth budget = `parent.remaining_depth − 1`.
- **Revocation:** `cap_revoke(cap)` destroys the cap and walks the derivation tree, destroying all descendants, restoring their slots, and cancelling/re-waking any pending rendezvous on affected endpoints. Revocation of a caller's own cap releases the endpoint’s last-owner de-registration (see §3.5).
- **Process exit:** the kernel iterates the dying process’s cap table, destroying caps; any endpoints whose last capability is gone are destroyed; processes blocked in a rendezvous on such an endpoint are unblocked with `EndpointDestroyed`.

### 3.5 Capability table (kernel-side)

```
struct CapTable {
    slots: Vec<Slot>,
    free:  FreeList,
    quota: usize            // per-process slot bound
}
struct Slot {
    generation: u32,
    object:    ObjectId,    // index into global object table
    owner:     ProcessId,   // for confinement & teardown
    rights:    Rights,
    parent:    Option<CapId>,   // back-pointer for revocation traversal
    depth:     u8,
}
```

- Quota per process caps the *number* of live caps (bounds DoS).
- Objects have a global object table `{type, refcount, state}` with the spawn-side `owner` for teardown accounting.
- Endpoint slots stay alive as long as ≥1 capability exists; destroying the last cap frees the object.

---

## 4. Syscall surface

Conventions: every syscall takes a **cap value**, never a raw object id. All calls fail closed. Returns `0`/handle on success; `Err(code)` otherwise. All args validated before state change.

| syscall | args | effect | failure modes |
|---------|------|--------|----------------|
| `cap_alloc(object_type, rights, parent?, depth?)` | u32 type, u64 rights, i64 parent(cap), u32 depth | Creates a new cap. If `parent` empty → root cap. Else child of parent with `rights ⊆ parent.rights` and `depth ≤ parent.remaining_depth`. | `EInvalidCap`, `ERights` (requested rights not subset), `EDepth`, `EQuota`, `EInvalidType` |
| `cap_mint(parent_cap, child_rights, depth)` | cap, u64, u32 | Mints a child capability in the *current* process (rights reduced; depth bounded). | same as alloc |
| `cap_transfer(cap, target_pid, msg?)` | cap, u64 pid, i64 reply_cap? | Moves the cap into target's table (single ownership). Optionally delivers a message as part of the grant (Zircon-style bootstrap exchange). Requires `TRANSFER` on the cap, or `TRANSFER` + `GRANT` combos as defined. No duplication: source slot is invalidated on success. | `EInvalidCap`, `ERights` (missing TRANSFER), `ENoTarget`, `ERevoked` |
| `cap_delete(cap)` | cap | Destroys this cap (descendant handling per rules: children keep living as orphaned? — see §3.4). | `EInvalidCap`, `ERights` |
| `cap_revoke(cap)` | cap | Destroys cap **and all descendant caps**, cancels pending rendezvous on affected endpoints. | `EInvalidCap`, `ERights` (missing DELETE/REVOKE right) |
| `endpoint_send(cap, msg)` | cap, msg payload + len | Synchronous rendezvous send. | `EInvalidCap`, `ERights` (missing SEND), `ENotFound`, `EEndpointDestroyed`, `ETimeout` (if timeout passed) |
| `endpoint_send_timeout(cap, msg, timeout_ns)` | … | As above, with abort after timeout. | … `ETimeout` |
| `endpoint_trysend(cap, msg)` | … | Non-blocking. | `EInvalidCap`, `ERights`, `EWouldBlock` |
| `endpoint_recv(cap, buf, max_len)` | cap, buf, len | Synchronous rendezvous receive. | `EInvalidCap`, `ERights` (missing RECV), `ENotFound`, `EEndpointDestroyed`, `ETimeout` |
| `endpoint_tryrecv(cap, buf, max_len)` | … | Non-blocking, `EWouldBlock` on no peer. | … |
| `endpoint_get_info(cap)` | cap | introspection: object type, rights, depth budget, remaining grants. | `EInvalidCap` |
| `query_self` | — | Returns current process identity (for bootstrap & shim). | never fails |

**Error codes** (stable ABI): `EINVAL`, `EINVALID_CAP`, `EINVALID_RIGHTS`, `EDEPTH_EXCEEDED`, `EQUOTA_EXCEEDED`, `EREVOKE_CONFLICT`, `EAFTL/timeout`, `EOUTDATED`(stale cap), `EWouldBlock`, `EEndpointDestroyed`, `ENotPermitted`, `ENoTarget`.

**ABI conventions:** all caps are u64; rights are u64 bitmap; messages are (ptr, len) pairs validated against the caller’s address space; no integer is ever interpreted as a pointer or object id.

---

## 5. Kernel internals

### 5.1 Rendezvous state machine (per endpoint)

```
        ┌─────────┐   sender waits   ┌──────┐   receiver waits   ┌─────────┐
   ∅    │ Empty   │ ─────────────→   │ ...  │ ──────────────→   │ Rendezv.│
        └─────────┘                  └──────┘                  └─────────┘
             │              receiver waits first / sender sends first       │ wake both
             │                                                              ▼
             └─────────────────── abort ────────────────────────────────> Empty (both sides resumed)
```

- **Commit semantics:** at the rendezvous, both sides enter a commit phase; the message is copied at commit (bounds-checked against the destination address space). Either the whole message is delivered and both sides wake with full commit, or *nothing* is delivered and both sides wake with an abort error. **No partial delivery is observable.** This is the single most important ordering guarantee.
- **Preemption/signals:** the sender’s state is canceled cleanly if it is destroyed or times out while waiting; the receiver is then unblocked with `EEndpointDestroyed`/abort and the endpoint returns to `Empty`.
- **Wake-ups:** both parties are unblocked by the endpoint (wait queue), not by the scheduler, which keeps the logic synchronous and local.
- **Ordering:** only one send-and-receive pair per endpoint at a time.

### 5.2 Scheduler integration

- Senders and receivers block on the endpoint wait-queue, not on a sleep-timer.
- Timeout via a per-block timeout entry destroyed on rendezvous completion.
- Endpoint destruction wakes all waiters with abort (fail-closed).

### 5.3 Revocation traversal

`cap_revoke(cap)`:
1. Walk the derivation tree (children held in a lightweight back-pointer chain or a per-parent child list).
2. For each descendant: invalidate its slot (generation bump), destroy its back-pointer, release its owned object if it was the last cap.
3. For each affected endpoint: cancel any pending rendezvous on it and wake the relevant waiters with `EEndpointDestroyed`.
4. Invalidate the root cap slot.

### 5.4 Rust specifics

- `Rights` as `bitflags!`; `CapId` a newtype wrapping `u64`; `CapTable`/`ObjectTable` under kernel-internal locks (spinlock/`Mutex` per table; no global locks on the hot path beyond per-endpoint locks for state transitions).
- All syscalls do input validation before invoking kernel state; all internal objects constructed via private constructors only.
- No userspace-visible pointers in kernels; `Captable`/`ObjectTable` in kernel space, never referenced from userspace.
- No `unsafe` beyond the validated syscall/address-space boundary; no `static mut`.
- Auditability: small, well-separated modules — `caps`, `endpoints`, `rendezvous`, `revoke`, `table` — each unit-testable.

### 5.5 Entry point and root process

- The **root/init process** is granted the single root capability at kernel init (built-in: the kernel installs a root cap into the boot process’s table at boot).
- All other authority flows from explicit grants. There is no other source of rights.

---

## 6. Migration path for existing servers

Existing servers use global-PID `send(pid, msg)`. The safest approach is a **kernel bridge + userspace shim** that keeps legacy calls working, while explicit capabilities make the new model available to migrated servers.

### Phase 0 — Instrumentation & inventory
- Trace legacy PID-based traffic (counts by pid pair) to build a dependency graph.
- Enumerate the server components, their call sites, and expected invariants.

### Phase 1 — Kernel dual-mode bridge (no userspace change)
- Add capability-based objects + syscalls; **keep legacy syscalls intact**.
- For every process, kernel creates a hidden **default endpoint** (kernel-owned, rights `SEND|RECV`) used by the legacy path: `send(pid, msg)` resolves `pid → process`, then rendezvous on its default endpoint. This preserves legacy semantics exactly.
- Legacy path is `#[cfg(legacy_ipc)]`-gated so it can be removed later.
- Legacy mode never *grants* new authority beyond the existing naming model; it is an exact re-implementation of the old semantics on top of the new object model.

### Phase 2 — Userspace shim (opt-in)
- `libc`-level shim: `send_to(pid, msg)` keeps the same ABI but, if a shim-granted endpoint cap exists in the shim table for that pid, uses `endpoint_send` on it; otherwise falls back to the legacy syscall (via the kernel bridge).
- Shim is generated/maintained alongside the migration; it is *not* used to widen any authority. `query_self` is used to bootstrap.
- Explicit grants to servers happen through the existing process-creation path: the migrated server receives the endpoint cap for the *specific* services it may talk to (e.g. from its parent at launch/create time), not just a PID.

### Phase 3 — Per-server migration
- One server at a time: patch call sites to use the shim or raw `endpoint_send`; verify by behavior + fuzz tests; flip that server into cap mode in the launch harness; legacy path kept for everyone else.
- Each migration PR includes: (a) the call-site change, (b) the cap-grant contract (parent grants exactly the siblings the server needs), (c) regression test with legacy fallback off for that server.
- Launch harness passes the explicit grant set per server (parent → child), so a migrated server never needs the PID-based authority.

### Phase 4 — Default flip & teardown
- All servers migrated; flip the kernel default to capability-only for IPC; the `legacy_ipc` bridge is cfg’d out; legacy syscalls removed from the ABI (or kept as thin-failsafe shims that log and return `ENotPermitted`).
- Final tests: legacy-callers attempt the old path and get a clean error.

**Rollback:** at any point before Phase 4, re-enable the legacy bridge and boot with legacy clients. Fail-closed at every gate.

---

## 7. Security properties & test plan

**Properties to verify (each maps to a test or proof-of-concept):**

| # | Property | Test approach |
|---|----------|----------------|
| P1 | **Unforgeability** — a process can only use caps it was given | Fuzz syscalls with fabricated cap values / random slot indices / stale generations; every attempt must fail `EInvalidCap`/`ERevoked`. Concurrency: try-to-use a cap concurrently with its revocation. |
| P2 | **Confinement** — no PID-based communication after migration; no cross-process send/recv on unheld endpoints | Launch processes *without* grants; attempt to send on peer pids; attempt `endpoint_send` on arbitrary endpoint ids; must fail. Full-system integration test with an adversary process. |
| P3 | **Rights monotonicity** — derived cap rights are ⊆ parent rights | Property tests (random rights/parent depth) + syscall-level checks: `mint(parent, child_rights)` with `child_rights ⊄ parent.rights` must fail; root-created caps with oversized rights must be rejected. |
| P4 | **Revocation correctness** — revoking a cap destroys descendants; no post-revoke use | Build parent/child trees; revoke parent; verify parent+all children invalidated; attempt all inherited caps → fail; check endpoints on affected trees return `EEndpointDestroyed` to blocked waiters. |
| P5 | **Transfer integrity** — transfer moves authority exactly once, to the authorized target | `cap_transfer(p, target)`: verify sender slot invalidated, target receives the cap with rights ⊆ granted, and no duplicate handle exists anywhere; attempt transfer to an unauthorized/malformed target; attempt to transfer a cap with missing `TRANSFER` right. |
| P6 | **Rendezvous atomicity** — message delivered atomically or not at all; no partial delivery; no observable intermediate state | Syscall-level integration: one side blocked in send while the peer is killed/times out; assert the other side either completed fully or resumed with an abort error; no partial message visible on either side. Also: rendezvous under forced preemption. |
| P7 | **Fail-closed** — any invalid input rejects with error and no state change | Fuzzing: arbitrary cap values, rights bitmaps, depths, sizes, targets; assert no mutation on failure (`CapTable`, object table checksums or invariant checks). |
| P8 | **Bounded resources** — per-process quota; global object bounds; no leak on process exit | Stress: allocate to quota limit; verify `EQuotaExceeded`; kill processes mid-rendezvous and verify cleanup (wait queue empty, endpoint objects freed, slots reclaimed). |
| P9 | **Liveness** — no lost wakeup; timeout fires; rendezvous always completes or aborts | Harness: many concurrent send/recv pairs on many endpoints; use seeded deterministic scheduler; assert every blocked caller is resumed within a bound (or timeout). Timeout path: force-delay receiver, receiver must still resume exactly once. |
| P10 | **Stale-handle ABA** — a recycled slot after revocation must not be usable | Rapid allocate→revocation→reuse; assert stale generation fails; verify slot reuse. |
| P11 | **No cross-process leakage** — transferred/granted caps carry only intended contents; (message bytes) never leak to unauthorized observers | Inspect the transfer path; verify no shared memory pages/user-managed buffers are readable cross-process. |
| P12 | **Syscall input validation** — arbitrary args reject cleanly | `cargo-fuzz` over the syscall dispatcher; `proptest` over cap/rights/depth/size space; enforce zero panics/fuzz-crash-free. |

**Additional test classes**
- **Unit tests:** capability table ops (alloc/mint/revoke/transfer), object lifecycle, rendezvous state machine transitions, rights arithmetic, revocation traversal, process teardown.
- **Property tests (proptest):** rights-subset monotonicity; transfer-with-target-mismatch; revocation ⇒ all descendants invalidated; table invariants (no orphan objects, no double-release).
- **Syscall-level integration:** boot a minimal microkernel test harness in `no_std`/embedded mode; spawn processes; drive transfers and rendezvous; verify fail-closed behavior.
- **Deterministic concurrency stress:** seeded scheduler; concurrent send/recv on shared endpoints (same sender, different receivers; two concurrent receivers racing); assert no lost wakeups, no partial delivery, no deadlock.
- **Fuzzing:** `cargo-fuzz` on the syscall parser/dispatcher; input grammar includes raw cap values, rights, depths, message sizes, target pids; assert no panics or invalid state.
- **Migration-mode tests:** run full suite against the `legacy_ipc` bridge with a mixed-mode fleet; verify the legacy path stays exact-re-implementation, and that migrated servers don’t touch the legacy path.
- **Coverage & invariant checking:** table-size accounting invariants, object-refcount invariants, slot generation monotonicity — assert in debug builds and in CI.

---

## 8. Deliverables & milestones

| Milestone | Contents |
|-----------|----------|
| **M0 — Capability model core** | Cap table + object table + rights arith; all validation; unit tests. |
| **M1 — Endpoint rendezvous** | Objects + state machine; scheduler integration; timeout; unit + property tests. |
| **M2 — Kernel syscalls** | `cap_alloc/mint/transfer/revoke/delete`, `endpoint_send/recv` (+ try/timeout variants); syscall fuzzer. |
| **M3 — Migration shim** | Legacy bridge + userspace shim + launch harness grants; integration tests in dual mode. |
| **M4 — Per-server migration** | Server-by-server rollout; each PR self-contained (call-site + grant contract + regression test). |
| **M5 — Flip** | Legacy path removed; final suite green; document ABI change. |

**Open questions to resolve before M0**
- Maximum derivation depth (target 2–4?) and revocation semantics for orphans (destroy vs. keep).
- Whether `cap_transfer` should also *move* messages inline (Zircon-style bootstrap) or be strictly capability-only (seL4-style, messages separate).
- Timeout/wait semantics: optional timeouts on blocking calls, or carry-only rendezvous.

---

## Summary of the design

The change is fundamentally: **named authority → object authority**. PIDs remain for observability and launch harness wiring, but the security boundary is the capability table. The rendezvous path is made correct (atomic commit, no partial delivery, fail-closed aborts) and the kernel’s object lifecycle is strict (quota, session teardown, revocation). The migration path keeps legacy servers alive while migrating one-by-one behind an explicit grant contract, and the security program systematically exercises unforgeability, confinement, rights monotonicity, revocation, and rendezvous atomicity.

**If you want, the natural next step is a kernel-side Phase 0:** ship `M0` (capability table + object skeleton + the `cap_alloc`/`cap_delete`/`cap_mint` syscalls and their tests), which gives you a real, tested base to put every other syscall on.

### Answer C

To transition a Rust microkernel from global integer PID-based IPC to a capability-based synchronous IPC (similar to seL4 or Zircon), I propose the following design.

### 1. Object Model

The fundamental shift is from an **identity-based** model ("Who is the recipient?") to an **authority-based** model ("What can you access?").

#### Core Components
*   **Capabilities (Caps):** A kernel-protected pointer to an object combined with a set of permissions (e.g., `Send`, `Receive`, `Grant`, `Call`). Capabilities are stored in the kernel and cannot be forged by user-space.
*   **Capability Space (CSpace):** Each process owns a private CSpace, which is a kernel-managed table (often a radix tree for efficiency) mapping integer indices (local to the process) to actual Capability objects.
*   **Endpoints (EP):** The primary IPC object. An Endpoint acts as a rendezvous point.
    *   Processes hold capabilities to Endpoints to communicate.
    *   A `Send` capability allows sending a message.
    *   A `Receive` capability allows waiting for a message.
*   **Badges:** Capabilities to an Endpoint can be "badged" with a kernel-provided, unforgeable integer. When a message is received via a badged capability, the receiver knows the sender's identity (or their specific role) via the badge, without needing a global PID.
*   **Reply Capabilities:** To facilitate synchronous "Call" semantics, the kernel automatically generates a single-use, ephemeral "Reply Capability" in the receiver's CSpace when a client performs an `ipc_call`. This allows the server to respond to the client and then immediately lose the ability to talk back.

---

### 2. Syscall Surface

The new syscall API replaces global PID lookups with local CSpace index lookups.

| Syscall | Description |
| :--- | :--- |
| `cap_mint(obj_type, perms) -> cap_idx` | Creates a new capability from a kernel object (e.g., creating an Endpoint). |
| `cap_copy(src_idx, dest_idx)` | Copies a capability within the same CSpace or to another process. |
| `cap_delegate(cap_idx, target_proc, dest_idx)` | Transfers a capability to another process's CSpace. |
| `ipc_call(cap_idx, msg)` | **Synchronous Call:** Blocks the caller. Uses the capability at `cap_idx` to send a message and automatically creates a `ReplyCap` for the receiver. |
| `ipc_reply(reply_cap_idx, msg)` | **Synchronous Reply:** Uses a `ReplyCap` to send a response and unblock the original caller. |
| `ipc_wait(cap_idx)` | **Synchronous Receive:** Blocks the caller until a message is sent to the endpoint specified by `cap_idx`. |
| `cap_revoke(cap_idx)` | Invalidates a capability and all derived capabilities (if using a capability derivation tree). |

---

### 3. Migration Path for Existing Servers

To prevent a "big bang" migration that breaks all existing services, I recommend a three-phase approach:

**Phase 1: The "PID-as-Capability" Shim**
*   The kernel reserves a range of indices in a "Global Capability Table."
*   Mapping: `Global_Cap(PID_X) -> Internal_Endpoint_for_Process_X`.
*   Legacy syscalls like `send(pid, msg)` are implemented as wrappers: they look up the `Global_Cap(pid)` and perform an `ipc_call` on that capability.
*   **Result:** Old binaries continue to work, but they are implicitly using capabilities.

**Phase 2: Capability-Native SDK**
*   Introduce a new Rust crate for system services that uses the new `ipc_call` and `cap_delegate` semantics.
*   Servers are updated to request specific capabilities (e.g., "I need a capability to the Disk Driver") during initialization rather than hardcoding PIDs.

**Phase 3: Deprecation**
*   Once all core services are updated, the "Global Capability Table" and the legacy PID-based syscalls are removed from the kernel.

---

### 4. Security Properties and Testing

The primary goal is to ensure the **Principle of Least Privilege** and **Isolation**.

#### Properties to Validate
1.  **Isolation:** A process cannot communicate with any other process unless it holds a valid capability to an Endpoint shared with that process.
2.  **Unforgeability:** A process cannot create a capability or modify its permissions (e.g., turning a `Send` cap into a `Receive` cap).
3.  **Confidentiality:** Messages cannot be intercepted by a third party (e.g., via "PID guessing") because there is no global namespace to target.
4.  **Revocation Integrity:** When a capability is revoked, all subsequent attempts to use derived capabilities must fail immediately.

#### Testing Strategy
*   **Unit Testing (Kernel):** Exhaustive testing of CSpace operations (copy, move, delegate) to ensure no leaks or double-frees of capability objects.
*   **Property-Based Testing (Rust `proptest`):**
    *   Generate random sequences of `mint`, `delegate`, `call`, and `revoke`.
    *   **Invariant:** "If `process_A` has not been granted a capability to `endpoint_X`, `process_A.ipc_call(endpoint_X)` must always return `Err(InvalidCapability)`."
*   **Negative Testing:**
    *   Attempt to use an out-of-bounds CSpace index.
    *   Attempt to use a `Send` capability as a `Receive` endpoint.
    *   Attempt to use a `ReplyCap` more than once.
*   **Fuzzing:** Use `cargo-fuzz` on the syscall entry points to ensure that malformed capability indices or invalid object types do not cause kernel panics.

### Answer D

Transitioning from a PID-based messaging system to a capability-based system is a fundamental shift from **identity-based security** (who you are) to **authority-based security** (what you hold). 

In the current system, any process can attempt to message any PID. In the new system, a process can only communicate with an object if it holds a valid `Capability` to an `Endpoint`.

---

### 1. Object Model

The core of the new model revolves around unforgeable tokens (capabilities) that reside in kernel-managed memory, not user space.

#### A. Core Objects
*   **Endpoint**: A kernel object that acts as a rendezvous point for synchronous IPC. It maintains a queue of blocked threads (senders/receivers).
*   **Capability (Cap)**: A structure containing:
    *   `ObjectPtr`: A pointer to the kernel object (e.g., an Endpoint).
    *   `Rights`: A bitmask defining allowed operations (`SEND`, `RECV`, `GRANT`, `CALL`).
    *   `Badge`: A kernel-defined integer or bitmask used to identify the sender's authority without revealing their identity (prevents PID spoofing).
*   **CNode (Capability Node)**: A kernel-managed array of Capabilities belonging to a specific process (the "C-Space").
*   **CSpace**: The collection of CNodes available to a process, forming its total set of reachable objects.

#### B. Capability Derivation (The "Tree")
Capabilities can be derived from existing ones. If a process has a capability with `GRANT` rights, it can create a new capability with diminished rights and pass it to another process. This allows for fine-grained delegation.

---

### 2. Syscall Surface

The new syscalls will operate on `cap_idx` (an index into the process's CNode) rather than `pid`.

| Syscall | Parameters | Description |
| :--- | :--- | :--- |
| `cap_call` | `cap_idx`, `msg_buffer` | **Atomic Send + Wait**: Sends a message to an endpoint and blocks until a reply is received. This is the primary way clients interact with servers. |
| `cap_send` | `cap_idx`, `msg_buffer` | **Synchronous Send**: Sends a message and blocks until the receiver accepts it. |
| `cap_recv` | `cap_idx`, `msg_buffer` | **Synchronous Receive**: Blocks until a message arrives on the endpoint. |
| `cap_reply` | `cap_idx`, `msg_buffer` | **Reply**: Sends a response to the caller of the current session (using a transient "Reply Capability" generated during `cap_call`). |
| `cap_mint` | `cap_idx`, `badge` | **Minting**: Creates a new capability from an existing one, adding a `badge` to identify the source. |
| `cap_transfer` | `cap_idx`, `target_idx`, `cap_to_move` | **Granting**: Moves a capability from the caller's C-Space to a receiver's C-Space via an IPC message. |

---

### 3. Migration Path for Existing Servers

To prevent a "big bang" rewrite, we will use a **Shim/Proxy Layer**.

1.  **Phase 1: Shadow PIDs (Compatibility Layer)**
    *   The kernel maintains a mapping: `PID -> CapabilityIndex`.
    *   When a legacy `send(pid, msg)` is called, the kernel looks up the Capability for that PID in a "System Service CNode" and performs a `cap_send`.
    *   Servers still think they are receiving messages from PIDs, but the kernel is actually performing capability-based dispatch under the hood.

2.  **Phase 2: Capability-Aware Wrappers**
    *   Update the Rust standard library/kernel crate to provide a `CapHandle` type.
    *   Rewrite server loop logic to use `cap_recv` instead of `recv(pid)`.
    *   The server uses the `badge` provided by the kernel to determine which "legacy PID" the caller represents.

3.  **Phase 3: Deprecation and Removal**
    *   Mark `send(pid)` as `#[deprecated]`.
    *   Eventually remove the PID lookup table, forcing all communication through explicit capability exchange (usually during process spawning).

---

### 4. Security Properties & Testing

The move to capabilities must be validated against several formal properties.

#### A. Properties to Test
*   **Confidentiality (Isolation)**: A process $P_1$ cannot influence or observe the state of process $P_2$ unless $P_1$ holds a capability to an object owned by $P_2$ or a shared endpoint.
*   **Integrity (Unforgeability)**: It must be mathematically impossible for a user-space process to create a capability by bit-manipulating integers. All capabilities must be modified only via kernel syscalls.
*   **Authority Delegation (Principle of Least Privilege)**: A process can delegate a subset of its rights (e.g., `SEND` but not `GRANT`) to a child without increasing its own attack surface.
*   **No Ambient Authority**: A process should have no "default" permissions. Every action must be backed by an explicit capability.

#### B. Test Suite Strategy
1.  **Fuzzing the C-Space**: Use a fuzzer to attempt invalid `cap_idx` accesses (out of bounds, uninitialized, or wrong type) to ensure the kernel returns `Err(InvalidCapability)` and never panics.
2.  **Capability Leak Tests**: In a controlled test environment, verify that if a capability is not explicitly transferred via IPC, it cannot be reached by any other process.
3.  **Revocation Tests**: If the kernel implements revocation, test that destroying a parent capability transitively invalidates all derived child capabilities.
4.  **Concurrency Stress Test**: Since IPC is synchronous, test for deadlocks in the kernel's endpoint queues when multiple processes attempt to `call` each other simultaneously.

### Answer E

There's no kernel tree in `/work` to inspect, so I've produced the plan as a design document you can drop into the repo (e.g. `docs/capability-ipc-plan.md`). Here it is:

---

# Plan: Capability-Based Synchronous IPC (seL4/Zircon style)

Goal: replace global integer PIDs as the addressing mechanism for synchronous RPC with unforgeable, rights-carrying capabilities, without breaking existing servers overnight.

## 1. Object model

**Kernel objects (each a CNode entry):**
| Object | Contents | Notes |
|---|---|---|
| `CNode` | array of capability slots (the root of the tree) | one per address space; `cap_tbl` register points here |
| `Endpoint` | queue + one outstanding-call slot per side (client thread list, server thread list, queued call buffer) | synchronous RPC channel |
| `VMO` | byte buffer / physical frame mapping | for shared memory fast paths |
| `ASPool` / `Frame` | address-space handles and physical memory | needed by drivers later |

**Capabilities** are `{ cspace_root_idx, path: &[usize], rights: Rights }` — unforgeable, copyable, mutable only via `cap_mutate`. `Rights` is a `bitflags` type (`Read, Write, Send, Receive, Call, Reply, Mute, Grant, Map, ...`); every syscall re-checks rights against the object type (seL4's derivation rules, simplified).

**Key invariants:**
- A process can only name objects reachable by a path from its own CSpace; there is no global namespace.
- Rights monotonically shrink on copy (`Grant` controls minting), never grow.
- Endpoint objects are *pair-wise*: the server's endpoint cap and the client's endpoint cap share one kernel object; `Send`/`Receive`/`Call`/`Reply` rights gate which direction each side may use it.

**Kernel data structures:** global `CNodeTable` (per-AS root allocation), `ObjectTable` (refcounted objects), per-thread `cap_tbl` base. All indices are typed newtypes (`CNodeIdx`, `ObjectIdx`) — no bare `usize` in the ABI.

## 2. Syscall surface

Minimal seL4/Zircon hybrid (sync messaging first, memory ops later):

```
cap_new      (cnode, slot)                      -> install root endpoint/vmo from kernel-privileged setup
cap_copy     (src_path, dest_cnode, dest_slot, rights)
cap_mutate   (path, rights_delta)               // re-derive rights, never exceed grant
cap_delete   (path)
invoke       (call_path, args_ptr, badged_args) -> blocking sync RPC (seL4 `call` + `reply` fused)
yield        (recv_path)                        // wait for a call if none pending
reply        (recv_path, args_ptr)              // unblock caller
setup        (frame, vaddr, rights)             // phase 2: map shared memory
```

`invoke` semantics: copy small message inline (≤ `MSG_MAX`, e.g. 256 bytes) from caller thread's stack-registered buffer; queue if server busy; block caller until `reply`. Revoked/muted endpoint → `#fault`-equivalent error, no silent delivery. All syscalls validate: CNode depth, slot occupancy, rights, and `badged_args` (Zircon-style port rights check so a client can't spoof `Reply` from another thread).

## 3. Migration path for existing servers

Existing servers use `send(pid, msg)`. Two-phase migration, both phases live in the same kernel:

**Phase 0 — shim.** Keep `send(pid, msg)` syscalls but route them through a kernel-reserved **"legacy proxy" endpoint per process**: on boot, kernel auto-creates CNode 0 entries mapping each legacy PID to a hidden endpoint + a badge carrying the true PID. Existing servers compile and run unchanged; the shim costs one extra hop.

**Phase 1 — dual ABI.** Add new syscall numbers (`invoke`/`reply`/`cap_*`). Provide a userspace crate `ipc-legacy` with:
- `CapabilityServer`: holds root CNode, exports `resolve(name) -> Cap` (a name-service driver, replacing implicit PID trust).
- `ServerAdapter<T>`: wraps existing request handlers, converting `invoke` args → old message structs, so **server logic doesn't change** — only its transport.

**Phase 2 — cutover.** Migrate servers one at a time (drivers, then services). When the last legacy sender is gone, delete the proxy endpoints and make PID-based syscalls `#not_implemented`/fault. Kill-switch: kernel boot param `legacy_ipc={on,off}`.

Ordering rule: migrate *clients* first where a service has both old and new endpoints (service dual-binds), so no server needs to change at all during client-side migration.

## 4. Security properties to test

Formal-leaning property tests + integration tests:

1. **No forgery/unreachability:** process A cannot obtain a cap to an object B owns without an explicit `cap_copy` with a `Send` right — fuzz CSpace paths, assert every `invoke` fails with `#access_denied` for out-of-tree paths.
2. **Right monotonicity:** copying with `Grant` absent cannot expand rights; `cap_mutate` beyond granted set always faults. Property test: random op sequences, invariant `rights ⊆ grantable_rights` holds.
3. **Badged-reply integrity:** a thread without `Reply` on the endpoint cannot call `reply`; a client can't inject replies from another thread's badge (concurrent stress test).
4. **No confused-deputy / global-PID leakage:** after migration, no syscall accepts an integer PID; assert `send(pid, msg)` faulted. Grep test over syscall table.
5. **No use-after-free of caps:** delete endpoint while a call is in flight → queued message dropped, both threads unblocked with `#revoked`, no dangling refcount (KMSAN-style check / refcount assertions in debug kernel).
6. **Denial-of-service bounds:** a server that never replies blocks caller indefinitely — test `#timeout`/cancel path and CSpace exhaustion limits; per-AS quota on queued messages.
7. **Migration equivalence:** replay the old PID-message trace through the shim, diff observable server behavior against the native `invoke` path — byte-identical for a corpus of drivers.

**Test harness:** `sel4test`-style unit tests in-kernel (property tests over random cap trees), plus a userspace `itest` crate doing syscall-level fuzzing; run under `cargo test` on the host-architecture kernel target and on QEMU for the real one.

## 5. Milestones
1. CNode/Cap/Object core + `cap_copy/mutate/delete` + unit tests (2 wks)
2. `Endpoint` + fused `invoke`/`reply`/`yield` (3 wks)
3. Legacy proxy shim + dual-ABI build, boot all existing servers on shim (1 wk)
4. `ipc-legacy` adapters, migrate drivers one by one (2–3 wks)
5. Security test suite (items 1–7) + remove legacy syscalls (2 wks)

---

Want me to also sketch the `Rights` bitflags, the `invoke` kernel-side flow as Rust pseudocode, or scaffold the crate layout?

### Answer F

Before I present the plan, two honesty notes:

1. **The working tree is empty** — `/work` contains only a `.pi` config directory. There is no existing Rust microkernel here to inspect. I've therefore written the plan against the baseline you described (blocking synchronous messaging addressed by global integer process ids, a fixed syscall table, trusted-ish servers). Concrete module names in the plan are marked as such and should be reconciled against real code before implementation.
2. **This harness exposes no file-write tool** (only `read`/`grep`/`find`/`ls`), so I can't persist the plan to disk. I've provided the full plan inline below; if you want it as a file, drop it into your repo — or supply the actual kernel sources and I can adapt it.

---

# Plan: Capability-based synchronous IPC (seL4/Zircon-style)

## 1. Why move away from global pids

| Property | Global-pid messaging | Capability-based messaging |
|---|---|---|
| Authorization | Any process knows any pid → ambient authority | Reaching a peer requires holding a capability to its endpoint |
| Attenuation | Not possible; "send to pid N" == full target authority | Cloning an endpoint capability narrows rights (send-only, recv-only, no-forward, …) |
| Revocation | None | Kernel-resident grant tree; a grantor can invalidate inherited caps |
| Reuse safety | Pid recycling makes stale handles resolvable | Generation-tagged handles fail loudly |
| Auditability | Audit logs `(sender pid, receiver pid)` | Audit logs `(grantor, grantee, rights)` — authority is explicit |

Failure modes being closed: confused deputy (servers used as proxies to victims they shouldn't reach); stale-pid confusion (client's `send` targeting a recycled pid); uncontrolled authority spread (a process told "you may send to pid N" can in fact reply, flood, or wait indefinitely).

## 2. Object model

**Capability** — not a global identifier. Exposed to user space as `(index, generation, rights)`; the kernel validates `(index, generation)` against the holder's Capability Table (CTE) on every use, and checks rights per operation. User space never reads CTE contents.

**Rights lattice** (endpoint objects — the only type in phase 1):

| Bit | Meaning |
|---|---|
| `RECV` | `recv` on the endpoint |
| `SEND` | `call`/`send` on the endpoint |
| `REPLY` | reply path of an in-flight rendezvous |
| `GRANT` | may clone/insert derived caps into other CTEs |
| `REVOKE` | may invalidate a subtree derived from this cap |
| `DELETE` | may destroy the endpoint |

Semantics:
- `clone(src, requested)` → effective rights = `src_rights ∩ requested`; `EPERM` if requested exceeds the source's held rights. Attenuation is **monotonic** — rights can only shrink.
- `grant(src, dst_cte, new_index, rights)` → kernel-mediated insert into another process's CTE; sender must hold `GRANT`; destination must accept the insert (acceptance gate, open question O2).
- `revoke(src, dst_index?)` → invalidate a specific derived cap, or the whole subtree derived from `src`.
- `delete` → kernel frees the endpoint; all caps to it invalidate.

Later object types (Task/Scheduler, memory/frames) follow the same model with their own rights sets; kept out of scope here.

## 3. Syscall surface

Baseline (legacy) vs. new, in strict mode:

| Baseline | Status |
|---|---|
| `spawn(path, args) -> pid` | unchanged ABI, new semantics: returns `(pid, initial_caps)`; per-process `legacy_mode` flag keeps old behavior in compat mode |
| `send(pid, msg)` | deprecated → `call(cap, msg, timeout)` (rendezvous) or `send(cap, msg)` (channel mode) |
| `recv()` | deprecated → `recv(cap, timeout)` |
| `wait()` | unchanged (notifications unchanged, cap-mediated) |

New syscalls: `endpoint_create → cap`; `endpoint_clone(src, rights) → cap`; `endpoint_grant(src, dst_cte, idx, rights)`; `endpoint_revoke(src, dst_index?)`; `endpoint_delete(src)`; `call(cap, msg, timeout) → reply`; `recv(cap, timeout) → msg`; `send(cap, msg)` (channel mode only). Shim-mode-only `legacy_send(pid, msg)` resolves pid→endpoint via a kernel-resident map, per-process flag, and is audit-logged.

All IPC syscalls are capability-mediated: **no syscall takes a raw pid**. Pids remain for scheduling and diagnostics; they never route messages.

Errors: `EINVAL` (bad cap/index), `EPERM` (missing right), `EFAULT` (bad buffer), `ETIMEDOUT` (timeout), `enomem` (table/quota), `ESTALL` (counterparty dead — fault propagation).

## 4. IPC semantics (synchronous rendezvous)

Primary model — seL4-style `call`:
1. Caller resolves cap → endpoint + rights (`SEND` + `REPLY`).
2. Facility: push CTE state, block in IPC core, register timeout and sentry.
3. Kernel matches caller with a concurrent `recv` on the same endpoint; both parties unblock atomically.
4. Message and reply delivered by copy-in/copy-out; **no shared addresses**.
5. Caller unblocks with reply on acceptance; on timeout, unblocks with `ETIMEDOUT`, endpoint returns to a clean state (no half-delivered messages).

Failure handling: dead counterparty → caller faulted `ESTALL` (not a hang); `REPLY` consumed exactly once per call (late reply → `EPERM`); every blocking op carries a timeout enforced by the IPC core; no spinning — only sleep/wake. Optional Zircon-style buffered channel mode (`send`/`recv`) is deferred to avoid phase-1 risk.

## 5. Migration path for existing servers

- **Phase 0 — Inventory.** Enumerate every `send(pid, …)`/`recv()` call site; build caller→callee table; classify each as trusted-at-boot / long-lived / dynamic; confirm messages are compatible with copy-in/copy-out blocking semantics.
- **Phase 1 — In-kernel shim.** Kernel keeps a per-boot pid→endpoint map; `legacy_send(pid, msg)` resolves through it; `legacy_mode` flag per process; `libcapshim` in user space implements the old ABI over caps, linkable into unmodified servers; every legacy call logged `(pid, target, bytes)`.
- **Phase 2 — Server-by-server.** Init migrates first: creates root endpoints, tracks pid→cap explicitly, hands caps to spawned processes. Each trusted server: accepts cap-bearing spawn arguments, `endpoint_create`s its inbound endpoint, uses `call(cap, …)`/`recv(cap, …)`, passes client-facing caps onward — then flips `legacy_mode=false`, rebuilds against caps-only entry points, and passes the full regression suite. Clients are migrated next: caps from init/launcher at spawn, or from a trusted intermediate server that holds the client's target cap legitimately. Per-server audit: zero `legacy_send` remaining for that server.
- **Phase 3 — Strict enforcement.** Legacy path compiled out; pid→endpoint map destroyed; pid→scheduling-only. Audit sources grants, not sends.

Security invariants across phases: (1) strict mode has zero ambient authority; (2) until a server flips, it may use ambient authority, but blast radius is bounded (a server still cannot exceed boot-granted rights) and every legacy call is logged; (3) no pid-discovery remains in phase 3.

## 6. Security properties to test

1. **Non-forgeability** — fabricated caps (OOB index, reused generation, swapped pair, zeroed memory) → fault/kill, never silent delivery. CTE contents unreadable from user space.
2. **Isolation / no ambient authority** — no cap ⇒ no `send`/`recv`, regardless of pid knowledge. Statically enumerate IPC syscalls and trace one flow end-to-end to prove no user path resolves pids to targets.
3. **Attenuation monotonicity** — clone with requested ⊄ source → `EPERM`; with ⊆ → effective = source ∩ requested, never more. Property tests over random rights sets.
4. **No confused deputy** — a server receiving a forwarded send-only cap cannot `REPLY`/`GRANT`/`REVOKE`; injected-cap test at the trust boundary.
5. **Revocation** — immediate invalidation on `revoke`; grant-tree revocation; stale caps after `delete` fail via generation bump; revocation does not overreach (unrelated caps unaffected).
6. **No stale-handle confusion** — CTE slot reuse → stale `(index, gen)` fails; pid reuse does nothing.
7. **Per-syscall right checks** — `endpoint_clone`/`grant`/`revoke`/`delete` enforce `GRANT`/`REVOKE`/`DELETE` etc.; comprehensive matrix in unit tests.
8. **Liveness** — timeouts always terminate a blocked call; dead counterparty → `ESTALL`; kernel never hangs.
9. **DoS / resource accounting** — CTE size, endpoint count, in-flight call count, and message length capped; overflow → `ENOMEM`, never unbounded growth.
10. **Auditability** — every grant/revoke/clone/delete logged with source, destination, rights, caller; replay one migration flow and verify every event appears.
11. **Regression** — existing suite stays green through phases 1–3; migrated servers behave identically in compat and strict modes.

Test pyramid: unit (rights lattice, CTE alloc/free/revoke) → property (attenuation, stale-cap rejection, random interleavings) → integration (2+ process rendezvous, grant/insert, revocation) → concurrency (thousands of processes/caps) → fuzz (random syscall args; no panic/hang/corruption) → audit-replay → regression.

## 7. Implementation outline

- **Data structures:** `Cap { index, generation, rights, target, grant_root }`; per-process CTE `Vec<CapEntry>`; endpoint graph with parent/child list for revocation; grant log sink.
- **Locking:** per-CTE lock + sharded endpoint table; no global lock held across user-visible blocking.
- **Syscall plumbing:** new ABI table; `libcap` (new) stubs; `libcapshim` compat wrapper.
- **IPC core:** blocking queues keyed by endpoint; timeouts via existing timer/watchdog; fault propagation to waiting callers.
- **Scheduling:** add endpoint-blocked state; unlock on kernel-visible IPC event.
- **Audit:** new log sink; grant/revoke/clone/delete events.

## 8. Open questions / decisions needed

- **O1 — Primary IPC model:** rendezvous `call` (seL4-style) vs. buffered channel `send`/`recv` (Zircon-style). Default: rendezvous; channel mode optional.
- **O2 — Grant style:** kernel-mediated insert with a destination acceptance gate vs. two-step clone + explicit transfer. Default: kernel-mediated arbitrated insert.
- **O3 — Naming/hierarchy:** flat CTE + explicit grants (default) vs. named capability tree / cnodes (later). Root authority stays in init.
- **O4 — Revocation granularity:** per-object vs. whole-subtree (default: subtree by `REVOKE` holder).
- **O5 — Timeouts:** relative vs. absolute (default: relative, kernel-enforced).

## 9. Definition of done

- Strict mode on: no `legacy_send`, no pid→endpoint map; pids remain scheduling-only.
- Every server migrated; audit confirms zero legacy calls; test pyramid green; property/fuzz suites pass; audit log replay matches recorded grants.

---

Two things would materially improve this plan: (1) the actual kernel source in the tree (or a spec of the existing syscall surface) so I can reconcile module names and the migration order per call site, and (2) your call on the open questions — especially **O1** (rendezvous vs. channel) and **O2** (grant style), since they drive the ABI. Happy to revise the plan once those land.

### Answer G

This directory contains no microkernel source, so this is a greenfield design task. Here's the plan.

---

# Plan: Capability-based synchronous IPC (seL4/Zircon style) for a Rust microkernel

## 0. Goals & non-goals

**Goal.** Replace the current "global integer PID → message" model with an object-capability model where authority is carried by unforgeable kernel objects, and IPC is a synchronous, rights-transferring rendezvous.

**Non-goals for phase 1.** No distributed IPC, no capability persistence across reboots, no fine-grained memory-rights beyond the standard set. Keep the legacy PID syscall surface working behind a shim so existing servers keep booting.

---

## 1. Object model

### 1.1 Core types

```rust
// A capability is an unforgeable reference. In the kernel it is an index
// into a CSpace slot; user-space holds a 64-bit "cap" token that is only
// meaningful to the kernel when paired with the owning CSpace.
pub struct Cap {
    cspace_root: CSpaceId,   // which space this cap lives in
    slot: u32,               // slot index in that space
    // The *type* and *rights* live in the kernel-side VObject, not here,
    // so a user can never forge a type/right by writing the token.
}

pub enum VObj {
    Endpoint(Endpoint),
    CNode(CNode),
    VSpace(VSpace),
    Thread(Thread),          // TCB
    Frame(Frame),            // raw memory (transfer frames, shared pages)
    Untyped,
}

pub struct Endpoint {
    id: EndptId,
    call_thread: Option<ThreadId>,   // blocking caller
    reply_thread: Option<ThreadId>,  // blocking reply-waiter
    // rendezvous state: exactly one of idle / call_pending / reply_pending
    state: RendezvousState,
}

pub struct CSpace {
    slots: Vec<CapSlot>,             // capacity is fixed; no grow
}

pub struct CapSlot {
    cap: Option<CapRef>,             // kernel-owned handle
    rights: Rights,                  // AND-ed with derived caps
}
```

### 1.2 Rights

```rust
bitflags! {
    pub struct Rights: u64 {
        const READ    = 1<<0;   // read message / read object metadata
        const WRITE   = 1<<1;   // write message / mutate
        const SEND    = 1<<2;   // send on endpoint / transfer cap out
        const RECV    = 1<<3;   // recv on endpoint / receive cap in
        const GRANT   = 1<<4;   // may mint/derive child caps
        const MINT    = 1<<5;   // may create new caps of this type
        const REVOKE  = 1<<6;   // may revoke descendants
        const MAP     = 1<<7;   // may map underlying object into a VSpace
    }
}
```

### 1.3 CSpaces and hierarchies

- Every thread has a **root CSpace** pointer in its TCB. A process = one CSpace + one or more Threads.
- A **CNode** is a capability whose payload is a list of slots; it can contain other caps (endpoints, frames, child cnodes). This gives a *hierarchy* — the standard seL4 way to namespace caps without global names.
- **Untyped memory** is re-typed on demand via `object_retype` into endpoints/cnodes/frames/threads. This is how a process creates its own caps without a global allocator.

### 1.4 Synchronous IPC rendezvous

A single **Endpoint** object mediates a call:

- Caller performs `invoke(endpoint, send: TransferFrame, caps: CapSlice)` → blocks.
- Kernel wakes the callee thread bound to the endpoint, copies the transfer frame and *transfers* the listed caps into the callee's CSpace (or into a receive frame), and blocks the caller until the callee issues `reply`.
- On `reply(endpoint, recv: TransferFrame, caps: CapSlice)` the roles reverse atomically.

Key invariants:
- **Exactly-once**: an endpoint delivers each call to exactly one thread; no dup, no loss.
- **Rights transfer is atomic** with the data — a cap is moved, not copied, so the sender can't keep using it.
- **Single shared frame**: one transfer frame per rendezvous, zero-copy where possible.

### 1.5 Thread/TCB

Each TCB holds: CSpace root pointer, VSpace pointer, fault endpoint (for cap faults / page faults), IPC state, priority. Threads are the only schedulable unit; the kernel is the scheduler.

---

## 2. Syscall surface

One multiplexed `invoke` entry (seL4 style) plus a small set of typed calls. All take `Cap` tokens + slot indices, never raw pointers to kernel structures.

```rust
// Core IPC
fn call(ep: Cap, xfer: TransferFrame, send_caps: &[Cap],
        recv_caps: &[Cap]) -> IpcResult;          // blocking send, wait reply
fn reply(ep: Cap, xfer: TransferFrame, send_caps: &[Cap]) -> IpcResult;
fn yield_call() -> IpcResult;                      // non-blocking poll
fn cancel_badge(thread: ThreadId) -> IpcResult;    // unblock a blocked thread

// CSpace management
fn cspace_map(dst_cnode: Cap, slot: u32, cap: Cap, rights: Rights) -> IpcResult;
fn cspace_copy(src: Cap, src_slot: u32, dst: Cap, dst_slot: u32,
               rights: Rights) -> IpcResult;        // derive (mint)
fn cspace_mint(src: Cap, src_slot: u32, dst: Cap, dst_slot: u32,
               rights: Rights) -> IpcResult;
fn cspace_revoke(root: Cap, subtree_root: Cap) -> IpcResult; // revoke descendants
fn cspace_mutate(root: Cap, slot: u32, new_rights: Rights) -> IpcResult;
fn cspace_delete(root: Cap, slot: u32) -> IpcResult;

// Address space
fn vspace_map(vs: Cap, va: VAddr, frame: Cap, flags: MapFlags) -> IpcResult;
fn vspace_unmap(vs: Cap, va: VAddr) -> IpcResult;

// Object lifecycle
fn object_retype(src: Cap, src_slot: u32, obj_type: ObjType,
                 size_bits: u8, dst: Cap, dst_slot: u32) -> IpcResult;
fn object_unbind(src: Cap, src_slot: u32) -> IpcResult;

// Scheduling / introspection
fn sched_configure(thread: Cap, sched_params: SchedParams) -> IpcResult;
fn sched_control(op: SchedOp) -> IpcResult;
fn thread_set(thread: Cap, arg: ThreadSet) -> IpcResult;
fn thread_get(thread: Cap) -> ThreadState;
```

**Fault handling.** Cap faults and IPC errors are *not* returned as errors to the same thread — they are delivered as a **fault message to the thread's fault endpoint**, so a supervisor can recover. This keeps the error path capability-checked too.

---

## 3. Migration path for existing servers

Existing servers speak `send(pid, buf)` / `recv(pid)`. We keep them alive with a thin shim, then migrate incrementally.

**Phase A — Shim layer (no server changes).**
- Kernel maintains a **PID→cap registry**: on `task_create`, the kernel allocates a CSpace and stores a *service endpoint cap* under a well-known slot.
- Legacy `send(pid, ...)` is translated to: resolve `pid` → service endpoint cap → `call(ep, ...)`. The transfer frame is zero-copied.
- This preserves exact existing semantics; the only change is that the kernel now *routes by cap lookup* instead of a global id table.

**Phase B — Bootstrap & root task.**
- At boot, the kernel builds an initial CSpace for the **root task** containing: a cnode, the init endpoint, a frame for the init module, and the VSpace. No global PIDs are needed for the new path.
- `task_create` now returns a **capability to the new task's root CSpace** (plus a handle), rather than just a PID. Servers can be given caps directly at launch.

**Phase C — Dual-path servers.**
- Provide a library (`cap-ipc`) that wraps both the old `send(pid)` and new `call(cap)` APIs so a server can be migrated service-by-service.
- Add a **compatibility endpoint object** that translates between the legacy message format and the new transfer-frame format, so partially-migrated systems interoperate.

**Phase D — Sunset the shim.**
- Once all servers use caps, the PID registry becomes read-only/unused and is removed. The PID type stays only as a debug/introspection token, never as an authority.

**ABI stability.** Version the `invoke` ABI (major/minor) and keep a `compat` feature flag so old servers built against the old header still load.

---

## 4. Security properties to test

These are the properties the test suite must prove, mapped to concrete test cases.

### 4.1 Capability unforgeability
- **T1:** A user cannot construct a valid `Cap` token for a CSpace it doesn't own; the kernel rejects tokens whose `(cspace_root, slot)` don't resolve.
- **T2:** Writing a cap into a slot does not let a process *change* the cap's type/rights (rights live kernel-side).
- **T3:** Re-typing untyped memory cannot produce an endpoint with rights the process wasn't granted.

### 4.2 CSpace isolation
- **T4:** Process A cannot read/write Process B's CSpace slots (no cross-space slot access without an explicit cap to B's cnode).
- **T5:** A cap cannot be used to reach a slot in another CSpace unless a cnode in that space is reachable.

### 4.3 Rights derivation & revocation
- **T6:** A derived cap's rights are a **subset** of the parent's (`mint`/`copy` AND-ed with granted rights). Attempting to mint with more rights fails.
- **T7:** `cspace_revoke` invalidates all descendant caps; subsequent use of a revoked cap faults (delivered to fault endpoint, not silently).
- **T8 (seL4 caveat):** Revoke is *not* atomic with a concurrent in-flight use — document this and test that a revocation racing with an active IPC does not corrupt state (the in-flight call completes or is cancelled deterministically).

### 4.4 IPC rendezvous semantics
- **T9:** Exactly-once delivery — a call is delivered to exactly one thread; no duplicate or lost calls under concurrent senders.
- **T10:** Capability transfer is atomic and *moves* the cap — after a send, the sender's slot is empty and cannot be reused.
- **T11:** No info leak across the transfer frame — the frame is zeroed/reused safely; a receiver never sees the sender's prior contents.
- **T12:** A blocked caller cannot be woken by a third party except via the legitimate reply/cancel path.

### 4.5 Memory & fault safety
- **T13:** No cross-process writable aliasing unless a frame is explicitly mapped into both Vsaces.
- **T14:** Cap faults / page faults are delivered to the fault endpoint and do not leak kernel state to the faulting thread.
- **T15:** Kernel-side Rust structures (CSpace slot arrays, endpoint state) are memory-safe under fuzzed syscall sequences (use `cargo-fuzz`/`kani` on the syscall dispatch + object table).

### 4.6 Migration-specific
- **T16:** During the shim phase, a legacy `send(pid)` resolves to the same endpoint cap that the new path uses — no divergence in routing.
- **T17:** After sunset, no code path grants authority via a PID.

---

## 5. Suggested implementation order

1. Define `VObj`, `Rights`, `Cap`, `CSpace` types + kernel object table (Rust, `no_std`).
2. Implement `invoke` dispatch + endpoint rendezvous state machine.
3. Implement CSpace map/copy/mint/revoke + `object_retype`.
4. Add the PID→cap shim so current servers boot unchanged (Phase A).
5. Build root-task bootstrap + `cap-ipc` library (Phases B/C).
6. Land the test suite for §4 properties; gate CI on T1–T17.
7. Sunset the shim (Phase D).

---

Want me to turn this into a concrete `Cargo.toml` + module skeleton (`kernel/src/{object,cap,cspace,ipc,syscalls}.rs`) with the type definitions and the rendezvous state machine stubbed out, so you have a compilable starting point?

### Answer H

I don't have a file-write tool in this session, so here is the complete plan inline. (Note: `/work` contains no kernel source — only `.home/.pi` — so this plan targets the system as you described it: a Rust microkernel with global integer PIDs for messaging. If you point me at the repo later, I can turn each phase into concrete changes.)

# Capability-Based Synchronous IPC for the Rust Microkernel

A seL4/Zircon-style redesign of the messaging layer. Two axes of change: **authority moves from numbers (PIDs) to capabilities (unforgeable kernel references)**, and **messaging becomes a synchronous kernel rendezvous** instead of a fire-and-forget queue keyed by PID.

---

## 1. Object model

### 1.1 Kernel objects

All kernel objects live in one global kernel object table (`ObjectTable`, index-addressed like an inode table, entries allocated from a static pool — no heap in the kernel). Every object has a type tag and a reference count.

| Object | Purpose | Notes |
|---|---|---|
| `Untyped` | Raw physical memory; the *only* source of derived objects | Rooted at boot from the firmware/bootloader memory map |
| `CSpace` | Capability storage: a CSpace is a tree of CNode pages indexed by a slot number | CSpace slots are addresses `slot: u32` (offset within a CSpace); each CSpace root is a capability |
| `Endpoint` | Synchronous rendezvous channel | Stateful only in which threads are blocked on it (caller/callee/replier queues) |
| `Thread` (TCB) | Registers, fault frame, priority, **one CSpace**, **one reply cap**, blocked-state | A thread's identity is *its CSpace*, not a PID |
| `AddressSpace` (VSpace) | Page-table root | Mapped frames via mapping ops on the AS cap |
| `Frame` | Physical page(s), optionally device MMIO | Grantable/mappable per rights |
| `IRQControl` / `IRQ` | Interrupt binding | Bound to an endpoint; delivered as an IPC notification (phase 2) |

No object is reachable unless a capability to it exists in some CSpace — the object table itself is never exposed to userspace.

### 1.2 Capabilities

```rust
// Kernel-side, never dereferenced from userspace.
struct Cap {
    obj: ObjectRef,          // index into ObjectTable + typestate
    rights: Rights,          // see below
    badge: u64,              // provenance tag, stamped on derivation
}

struct Rights(u32);          // bitflags, e.g.
// GRANT | CALL | REPLY | MAP | WRITE | PAGE | NDRO | IRQ_CONTROL ...
```

- **Caps are values, not addresses.** Userspace holds `(slot: u32)` references into its own CSpace. Userspace can never construct or forge a `Cap` — it can only ask the kernel to move/copy/delete between slots.
- **Derivation rules** (seL4-style, not Zircon's free-form rights): each object type declares which rights it can be derived into and which children it can create. E.g. a frame cap with `MAP|WRITE` can be mapped into an AS with `WRITE`; a CSpace cap can contain other caps; only `GRANT`-bearing caps may be transferred in IPC. Badges may only be *narrowed* on derivation (a child's badge must equal or be derived-from the parent's), preventing badge forgery.
- **Thread-terminated caps:** every cap carries the creating thread's identity implicitly via the CSpace it lives in — revoking a CSpace or thread kills its reachability in one operation.

### 1.3 CSpace structure

- CSpace = radix structure: a root CNode page + optional sub-CNode pages, sized by powers of two (`2^N` slots), mirroring seL4's CNode scheme. Flat arrays are fine for small N but the radix form gives O(log n) slot ops and cheap subtree copy/delete.
- Slot 0 is reserved as the "null slot" and always contains a zero cap (invalid) — this makes the "empty capability" test trivial and catches NULL-slot bugs.

### 1.4 What replaces a PID

- **Server identity = a canonical endpoint cap + a thread cap**, both installed by the *parent* (root task) at spawn and stored in the server's own CSpace. A server knows itself only by its slots.
- The old global PID number becomes a **badge value** used for logging/audit only — never for routing or authority.

---

## 2. Syscall surface

All syscalls take `(slot, ...)` arguments and return `Result<(), Errno>` where `Errno` includes `InvalidCap`, `RightsViolation`, `DeadlineExpired`, `NoCap` (null slot), etc. Nothing is passed by raw kernel pointer.

### 2.1 Capability management

| Syscall | Semantics |
|---|---|
| `cspace_copy(dst, src, badge)` | Derive a copy of `src`'s cap into `dst` with an optionally narrowed badge |
| `cspace_move(dst, src)` | Move: source slot becomes null (atomic revoke-from-source) |
| `cspace_rotate(slots[])` | Permutation for atomic multi-cap setup (avoids partial-failure states) |
| `cspace_delete(slot)` | Revoke one cap and all caps derived beneath it (tracked via derivation counters) |
| `cspace_revoke_subtree(slot)` | Revoke a subtree in one shot (used when a server dies) |
| `cap_get_slot(cap)` | Reverse lookup: which slots reference this object (for debugging/revocation audits) |

### 2.2 IPC (the core)

Synchronous rendezvous on an `Endpoint` object. Message = **up to 8 inline words** (register-style, Zircon-like) + optionally **one transfer frame** (mapped into both ASes for the duration of the call) + **capability grants** (moves of caps into receiver's slots, specified as `(src_slot, dst_slot)` pairs in the message).

| Syscall | Semantics |
|---|---|
| `ipc_call(ep_slot, msg, reply_caps)` | Caller blocks in kernel until callee receives; callee's reply unblocks caller. Transfer frame must be mapped in caller's AS; callee must have it mapped too (checked at rendezvous). |
| `ipc_reply(ep_slot, msg)` | Callee replies to the *reply cap* recorded on its TCB; exactly one reply allowed per call (second attempt → `InvalidCap`). Reply cap is consumed. |
| `ipc_ndelay(ep_slot, deadline, msg)` | Block on endpoint with deadline; used by servers to wait on multiple/one endpoints. Returns which endpoint fired. |
| `ipc_yield()` | Priority-yield; no data. |

Rendezvous rules (seL4 semantics, deliberately simple):
- `call` pairs with a `call` from the other side on the same endpoint, or with `ndelay` + `reply`.
- Endpoint holds at most **one pending caller and one pending replier**; a second caller blocks in a bounded FIFO (max N, e.g. 16) — overflow returns `NoResource` rather than growing kernel memory (DoS bound).
- **Reply ordering:** a thread may only have one outstanding call; nested/unbounded reply stacks are rejected.
- Capability grants in the message are applied **atomically at rendezvous commit** — all slots validated before any mutation, so a failed transfer leaves no partial state (no TOCTOU on slots).
- Timeouts: `deadline: u64` (monotonic ticks); on expiry the blocked thread is resumed with `DeadlineExpired` and the endpoint state is rolled back cleanly.

### 2.3 Thread / object lifecycle

| Syscall | Semantics |
|---|---|
| `tcb_create(entry, stack_frame, cspace_slot, priority)` | Create thread with initial CSpace; root task wires up endpoints |
| `tcb_set_priority` / `tcb_configure` | Scheduling knobs |
| `object_unbind(slot)` | Free an object when its refcount hits 0 and no caps remain |
| `as_map(as_slot, frame_slot, vaddr, rights)` / `as_unmap` | Memory mapping (replaces any legacy "map my PID's buffer" API) |
| `irq_bind(irq_slot, ep_slot)` / `irq_ack` | Phase 2: async notification via endpoint |

### 2.4 Legacy bridge syscalls (migration-only, see §3)

| Syscall | Semantics |
|---|---|
| `legacy_send(pid, buf_ptr, len)` | Translated to `ipc_call` on the endpoint registered for `pid` |
| `legacy_register_endpoint(pid, slot)` | Root-task-only: registers `pid → endpoint cap` in a boot-time-only table |
| `legacy_query(pid)` | Status for old monitoring tools |

These compile behind a `legacy-ipc` cargo feature so the removal is a single feature flip + dead-code-checked deletion.

---

## 3. Migration path for existing servers

Goal: **zero-downtime for the fleet, one server at a time, with the old path permanently available until the last server migrates.**

**Phase 0 — Introduce the object model underneath (no behavior change).**
Land `ObjectTable`, `CSpace`, `Cap`, and the new syscalls, but keep the legacy PID message path as the *default* for all servers. New syscalls exist but nothing calls them yet. Add a kernel-internal registry `pid → endpoint cap` populated at boot from a manifest (the root task already knows the server list; extend bootinfo with endpoint slots per PID).

**Phase 1 — Bridge everything.**
`legacy_send(pid, …)` now internally performs the exact rendezvous the new path would. This is the critical step: it proves the endpoint machinery works against *real, unmodified* server traffic before any server changes. Run with bridge enabled in CI/staging for a full release cycle; instrument counters (`legacy_calls`, `cap_calls`) to measure migration progress.

**Phase 2 — Migrate servers one at a time, simplest first.**
Order: (1) logging/telemetry (leaf servers, easiest to reason about), (2) naming/directory service, (3) drivers, (4) the most complex multiplexing server last. Each server migration is a PR that:
- replaces `send(pid, …)` with `ipc_call(endpoint_slot, …)` using the endpoint cap its parent installed at spawn,
- deletes PID literals from its source,
- adds a test that asserts no legacy syscall is issued (see §4.7).
The kernel keeps accepting both paths throughout. `legacy_register_endpoint` becomes root-task-only and gains a deprecation warning in logs.

**Phase 3 — Cut over boot protocol.**
Root task spawns every server with its canonical endpoint cap + a "self" thread cap in its CSpace. PIDs are demoted to badge values for audit logs only.

**Phase 4 — Remove the bridge.**
When `legacy_calls == 0` for a full release: delete the `legacy-ipc` feature, the PID registry, and the bridge syscalls. Because they were feature-gated and counted, removal is mechanical and reviewable in one commit.

**Rollback plan:** any phase can be reverted by re-enabling the bridge; the bridge is never deleted until Phase 4's zero-usage condition is met for a full release cycle.

---

## 4. Security properties and how each is tested

Testing stack: host-side unit tests (`cargo test`, `miri` for the unsafe CSpace/arithmetic code), QEMU integration tests running a test root task, `cargo fuzz` against the syscall ABI, `loom` for the rendezvous state machine, and property-based tests (`proptest`) for invariants.

| # | Property | Test |
|---|---|---|
| 1 | **Unforgeability** — a cap cannot be synthesized from an integer | Fuzz every syscall with random/garbage slots and out-of-range indices; assert only `InvalidCap`/`InvalidArgs`, never a panic or wrong-object access. Unit test: slot 0 always null. |
| 2 | **No ambient authority** — a thread with an empty CSpace can do nothing but `yield`/`ndelay`/`exit` | Spawn a thread with a zeroed CSpace; assert every syscall returns `NoCap`/`RightsViolation`. |
| 3 | **Isolation** — no cross-AS access without a frame cap; page tables can't be mapped as data; CSpace of another thread is unreachable | Negative tests: map frame from AS-A into AS-B without a cap (must fail); attempt to map a CSpace/object-table page (must fail); read another thread's registers (must fail). |
| 4 | **Move/revoke semantics** — `cspace_move` and IPC grants revoke from source atomically; no duplication | Property test (proptest): after any sequence of copy/move/delete/grant ops, the multiset of live caps is conserved except for intentional derivations; explicit use-after-revoke test (revoke, then use old slot → `InvalidCap`). |
| 5 | **Reply discipline** — exactly one reply per call; reply cap single-use; no nested replies | Integration test: double-reply, reply-without-call, reply to wrong endpoint — all rejected; loom test racing two threads replying to the same call. |
| 6 | **Rendezvous liveness & DoS bounds** — bounded queues, timeouts always terminate, no deadlock under contention | Stress test: N threads calling one endpoint with random deadlines; assert every thread eventually resumes (success or `DeadlineExpired`) within a bound; fuzz deadline values including 0 and MAX. |
| 7 | **Migration safety** — no server can issue legacy syscalls after its migration PR | CI check: grep-based lint + kernel counter assertion (`legacy_calls` for migrated PIDs must stay 0) in the integration test harness. |
| 8 | **Badge integrity** — badges can only narrow; no badge forgery via derivation | Property test: derive chains of caps, assert child badge ⊆ parent badge domain; fuzz `cspace_copy` with badge arguments. |
| 9 | **Memory safety of the kernel itself** | `miri` on CSpace slot arithmetic and refcount code; `cargo fuzz` on the syscall entry points with a harness that models the object table; audit for integer overflow in slot indexing (use `checked_*` + `#[deny(overflowing_literals)]`-style lints). |
| 10 | **Concurrency correctness of the rendezvous FSM** | `loom` model of the endpoint state machine (free/pending-caller/pending-replier) covering all interleavings of call/reply/ndelay/timeout/revoke-during-block. |
| 11 | **Revocation under load** — revoking a cap while a thread is blocked on the related endpoint is safe | Loom + integration: revoke an endpoint/thread cap mid-IPC; assert clean resume, no use-after-free (kernel refcounts verified by a debug-mode leak checker). |
| 12 | **Auditability** — every cap derivation/revocation is logged with badge + caller thread | Debug-build assertion test: log completeness check after a scripted workload. |

Optional stretch goal (noted for later, not in scope for v1): a seL4-style abstract model of the IPC core checked with a prover, or at minimum a TLA+ model of the endpoint FSM to cross-validate the loom tests.

---

## 5. Suggested implementation order

1. `ObjectTable` + `Cap` + `CSpace` with unit tests and miri (weeks 1–2)
2. Capability syscalls (`copy/move/delete/rotate`) + fuzz harness (weeks 2–3)
3. `Endpoint` + rendezvous FSM with loom tests (weeks 3–5)
4. `ipc_call/reply/ndelay` + transfer-frame support (weeks 5–7)
5. Legacy bridge + boot manifest (week 7–8) → **migration Phase 0–1 ship**
6. Server migrations Phase 2–3 (per-server PRs)
7. Phase 4 removal + final security test suite pass

The riskiest piece is step 3 (the rendezvous FSM) — that's where the loom model and the bounded-queue/timeout invariants pay for themselves, and it's the piece I'd build first if you want to de-risk early. Point me at the kernel repo and I'll start with the `ObjectTable`/`CSpace` skeleton and the test harness.

### Answer I

The workspace is empty (no existing microkernel), so I'll deliver the plan as the response itself. Here is the design plan for adding capability-based synchronous IPC to the Rust microkernel.

---

# Capability-based Synchronous IPC — Design Plan

## 0. Scope & working assumptions

The kernel currently exposes a **flat integer PID messaging API** (send/receive by numeric endpoint). We keep that ABI for the migration window but add a first-class **capability object model** on top, modeled on seL4 (typed, untyped, cspace words) and Zircon/Fuchsia (VMOs, ports, rights, `zx_handle_t`).

Two invariants we will not break:
- **Synchronous rendezvous semantics** — a message is delivered by copying into a per-endpoint buffer that is handed to the peer on `msg_send`/`msg_receive` completion. No cross-endpoint copy, no relay.
- **Caps are the only way to name an object.** No bare integers reach the capability-authorized paths.

---

## 1. Object model

### 1.1 Capability = (word, slot, object pointer, rights)

A capability is a machine word that lives in a **capability space (cspace)** — a page array of slots. Each slot holds:

| field | meaning |
|---|---|
| `object: *mut dyn Object` | kernel-owned, ref-counted; not directly exposed to userspace |
| `rights: Rights` | bitmask of permitted operations |
| `word` | the userspace-visible encoded value (slot address + rights + tag) |

The capability word is **self-describing**: the kernel decodes object pointer from the slot address, and rights from the low bits. This is the Zircon/seL4 idea that *the capability carries its own permissions* — dereferencing a copy only grants what the copy carried.

### 1.2 Typed object kinds

```rust
enum ObjectKind {
    MsgEndpoint,   // synchronous rendezvous endpoint
    CSpace,        // root/special cspaces for copying caps
    TCB,           // task control block (thread) — for bind/sched caps
    Vmo,           // virtual memory object (message/frame payload)
    Event,         // one-shot / manual-reset signalling
    AddressSpace,  // an ASpace for mapping remote VMOs
}
```

Every `Object` has an `ObjectKind` + a `Rights` set. This mirrors seL4's tagged words and Zircon's handle rights, and lets a single decoder validate every operation.

### 1.3 Rights model

Rights are a per-kind bitmask. We define them once and filter by kind:

```rust
const RP_READ: u32   = 1 << 0;
const RP_WRITE: u32  = 1 << 1;
const RP_MAP:  u32   = 1 << 2;   // VMO only
const RP_SEND: u32   = 1 << 3;   // MsgEndpoint / TCB only
const RP_RECV: u32   = 1 << 4;   // MsgEndpoint / TCB only
const RP_INITIATE: u32 = 1 << 5; // TCB only (schedule/signal)
const RP_CANCEL: u32   = 1 << 6;
const RP_DUPLICATE: u32 = 1 << 7;
const RP_CREATE:   u32 = 1 << 8; // CSpace only (create new caps)
```

Key property: **rights are inherited, never expanded.** A copied cap carries a *subset* (Zircon `rights` mask at copy time). A server can hand a client a *limited* copy of an endpoint (e.g., `RP_RECV` only), so a compromised client cannot send.

### 1.4 CSpace hierarchy

- Each task owns a **root CSpace** (Zircon `ZX_DEFAULT_ROOT_CAPSPACE_ID` analog).
- Each task also has a **special-purpose CSpace** used for creating new caps and for the "create-and-duplicate" atomics (seL4 `SC_Copier`, Zircon `CreateProcess`).
- The root cspace is where the kernel hands the newly-created task its initial caps (its own endpoint caps, root VMO, etc.).

### 1.5 The message buffer as an object

The synchronous payload buffer is part of the endpoint object. On rendezvous:
1. Sender's buffer pointer + length are recorded in the endpoint's rendezvous cell.
2. Receiver blocks until it calls `msg_receive` on the same endpoint.
3. On completion the kernel copies the receiver's reply buffer *into* the sender's buffer (reply path) or swaps the two buffers.

Because the buffer is owned by the endpoint object and its lifetime is bounded by the rendezvous, there is no use-after-free window once the caps naming the endpoint are correctly rights-checked.

---

## 2. Syscall surface

We add a capability family and a decode/validate layer that sits in front of every syscall. Syscalls are grouped; each takes a capability word and the decoder checks `rights` before dispatch.

### 2.1 Core object creation

| syscall | params | returns |
|---|---|---|
| `cap_create` | `kind, rights, args…` | new cap word in caller's root cspace |
| `msg_endpoint_create` | `rights=RP_SEND|RP_RECV` | endpoint cap |
| `cspace_create` | `initial_rights` | child cspace cap |
| `vmo_create` | `size, flags` | VMO cap |
| `event_create` | `kind (oneshot/manual)` | event cap |

### 2.2 Cap manipulation (the Zircon/seL4 copy/duplicate family)

| syscall | purpose |
|---|---|
| `cap_duplicate` | copy a cap into a target slot, possibly with reduced `rights` |
| `cap_copy` | atomic create-in-target + copy (needs caller's create-cap) |
| `cap_delete` | release a reference; object freed when count hits 0 |
| `cap_revoke` | **irreversible** — remove a cap from *all* cspaces, so a later-compromised copy can't be used |
| `cap_info` | query kind/rights without dereferencing (safe introspection) |

`cap_revoke` is the security-critical primitive: it is what lets a server neutralize a leaked capability. It walks all cspaces (using an LWT / reverse-map index) — see §3.

### 2.3 IPC

| syscall | capability-checked ops |
|---|---|
| `msg_send` | requires `RP_SEND` on the endpoint cap |
| `msg_receive` | requires `RP_RECV` on the endpoint cap |
| `msg_reply` | requires `RP_RECV` (or reply right) — completes the rendezvous |
| `msg_wait_for_reply` | blocking wait on outstanding reply |
| `msg_cancel` | requires `RP_CANCEL` |

### 2.4 Binding / discovery

| syscall | purpose |
|---|---|
| `msg_bind` | register an endpoint under a name in a namespace (or return a well-known cap) |
| `msg_lookup` | resolve a name → endpoint cap (kernel looks up namespace cap) |

This replaces the old "broadcast by PID" discovery with capability hand-off: a new client gets a bind endpoint cap, negotiates, and receives a *limited* endpoint cap.

### 2.5 Common infrastructure

- **`decode_cap(word)`** — single entry point; validates word format, returns `(slot, object, rights)` or an error code. Used by every cap syscall.
- **`check_rights(object, needed)`** — returns `Err(PermissionDenied)` if `object.rights & needed != needed`.
- **`validate_syscall_args`** — bounds checks pointers/lengths *before* any capability work, to prevent writing into arbitrary userspace buffers during copy.

### 2.6 Syscall ABI / dispatch changes

- Add a dispatch table keyed by syscall number; new caps get numbers in a reserved range.
- Each handler signature becomes `fn(ctx, decoded_cap, args) -> Result`. The decoder runs first; this centralizes the rights check and removes per-handler repetition and a whole class of "forgotten rights check" bugs.
- Keep the old `pid_send`/`pid_receive` numbers but **route them through the new decoder**: the integer PID maps to a single well-known endpoint cap in a kernel namespace, so even legacy paths now go through rights-checked dispatch. This is the crux of the migration path (§4).

---

## 3. Migration path for existing servers

Goal: **zero code changes** for servers that keep running under the old PID model, while letting new servers adopt caps. We do this with a compatibility shim, not a rewrite.

### 3.1 The PID↔capability shim

- The kernel maintains a **legacy namespace**: one endpoint cap per historically-valid PID, owned by the task that owns that PID.
- Old `send(pid, msg)` → `msg_send(legacy_endpoint_cap_for(pid))` with `RP_SEND` checked against the shim cap.
- This converts the old flat-address-space model into the new capability model transparently. A server that never sees a capability behaves exactly as before; the *kernel* now enforces rights on its behalf.

### 3.2 Progressive adoption by servers

Servers adopt caps in stages, each deployable independently:

1. **Stage 0 (retained):** keep `pid_send`/`pid_receive` working via the shim.
2. **Stage 1:** servers call `msg_endpoint_create` and expose a **bind endpoint**; they stop advertising the old PID for new connections.
3. **Stage 2:** servers hand clients *limited* endpoint caps (e.g., recv-only) instead of the full endpoint, tightening the blast radius.
4. **Stage 3:** servers adopt `cap_revoke` for any capability they ever distribute, so a leak is reversible.

Each stage is backward compatible with Stage 0 clients, so rollout is incremental and reversible.

### 3.3 ABI/version negotiation

- New IPC header includes a `abi_version` field. Servers and clients both read it; the kernel rejects `abi_version > kernel_supports`.
- `msg_lookup`/`msg_bind` return a capability; old clients that don't understand caps get a well-known legacy fallback endpoint, so the server can degrade gracefully rather than crash.

### 3.4 Migration verification gates

- A **compliance checker** (userland tool, runs at server build/startup) scans the server's syscall log and flags any integer-based send/receive that *could* be a capability — produces a report, not a hard block, so migration is opt-in.
- A kernel test mode (`cap_enforce=strict`) that rewrites legacy integer sends through the shim even for processes that didn't opt in, used in integration testing before shipping.

### 3.5 Task startup caps

On task creation the kernel hands the standard initial set: root cspace, special cspace, a bind endpoint cap, and — if porting an old server — the set of legacy PID endpoints it expects. This is the single point where "the old world" is seeded into the new one.

---

## 4. Security properties to test

We separate **functional** tests from **security** tests. The security tests target the properties that capability models exist to guarantee.

### 4.1 Core security invariants (must-pass, regression-locked)

1. **Rights enforcement.** For every object kind, an operation is denied unless the cap carries the matching right. Matrix-tested across all `(kind, right, operation)` triples; each denial is a distinct test.
2. **No privilege escalation via copy.** A copied cap grants at most the rights of the source cap. Test: hold a send-only cap, copy it, verify the copy cannot receive; verify `cap_duplicate` with a reduced-rights mask cannot create a write-cap from a read-cap.
3. **No capability without an object.** Every userspace cap word must decode to a live object owned by the kernel (no dangling pointers, no forged words). Test by fuzzing `decode_cap` with malformed words and asserting `Err`, never a dereference.
4. **Isolation of cspaces.** A task cannot read/write another task's cspace slots. Test by attempting to forge a slot address in another task's address space and verifying denial.
5. **Reversibility of revocation.** After `cap_revoke`, the capability can no longer be used by *any* holder, and use-after-revoke attempts return `Error` (never a stale success). This is the property that makes leaks survivable.
6. **Rendezvous safety.** The message buffer is only accessible during an active rendezvous by the two participants. Test: a third party that somehow obtains a buffer pointer cannot read another task's reply; the kernel never reuses a freed buffer mid-transaction.

### 4.2 Memory-safety properties

- **No use-after-free of endpoint/buffer objects.** The object refcount and the capability set must stay consistent: deleting all caps to a live-rendezvous object is refused; the object is freed only when both caps are gone *and* no rendezvous is in flight.
- **Copy bounds.** `msg_send`/`msg_receive` length is clamped to the smaller of sender/receiver buffer; overflow attempts are rejected before copy.
- **Pointer validation.** All userspace pointers passed to copy syscalls are validated (accessed via the kernel's safe copy routine, never `ptr.read_unchecked`).

### 4.3 Adversarial / fuzzing tests

- **Cap-word fuzzer:** generate random 64-bit words, run through `decode_cap` and every cap syscall; assert no panic, no OOB, no forged object.
- **Revocation race fuzzer:** spawn N threads copying/replying while the owner revokes concurrently; assert that a revoked cap never delivers a message or corrupts memory.
- **Reply-hijack fuzzer:** two senders contend on one endpoint; assert the rendezvous is always completed by the matching receiver and never cross-talks.

### 4.4 Property-based tests (Rust `proptest`)

- For all caps `c`: `rights(c) ⊆ rights(source)` after copy.
- For all caps `c`: `delete(c)` then `send(c)` is denied.
- For all `(rights_a, rights_b)`: `duplicate_with(rights_b)` yields a cap whose rights `⊆ rights_a ∩ rights_b`.

### 4.5 Migration-path tests

- **Legacy compatibility:** existing servers (compiled only against the old ABI) still function end-to-end through the shim; their integer sends are counted and rights-checked.
- **ABI negotiation:** an `abi_version` mismatch is rejected cleanly (no undefined behavior, no silent downgrade that skips a rights check).
- **Degrade gracefully:** a cap-aware server given a legacy-only client falls back to the well-known endpoint without leaking other clients' data.

### 4.6 Static analysis / enforcement gates

- `#[requires]`-style contract checks (via a lightweight macro or `postcondition`/`precondition` asserts) at `decode_cap` and `check_rights` boundaries — compile-time-annotated, runtime-checked.
- The compliance checker runs in CI; any server that *could* be capability-safe but isn't gets a warning. The `cap_enforce=strict` mode is off by default and flips enforcement of the legacy shim.

---

## 5. Implementation order (phased)

1. **Object + rights model + `decode_cap`/`check_rights`** foundation and unit tests (§1.2–1.3, §4.1.1–1.4).
2. **cspace hierarchy + `cap_create`/`cap_duplicate`/`cap_delete`** with copy-right tests (§1.4, §2.2, §4.1.2–1.3).
3. **Endpoint object + synchronous rendezvous** + `msg_send/reply` with rights checks (§1.5, §2.3, §4.1.6, §4.2).
4. **`cap_revoke` + reverse-map index** (LWT) + revocation tests (§2.2, §4.1.5, §4.3 revocation fuzzer).
5. **Legacy shim + PID↔namespace** + migration tests (§3.1, §3.6, §4.4).
6. **Bind/lookup, ABI negotiation** + server adoption tooling (§2.4, §3.2–3.3).
7. **Fuzzing harness + property tests + CI compliance gate** (§4.3, §4.4, §4.6).

Each phase ships with its security tests green before the next begins — this is what lets us keep the old integer ABI working during migration while progressively tightening enforcement.

---

Want me to turn any section into concrete Rust stub code (e.g., the `decode_cap`/`check_rights` layer, the `Rights` bitflags, or the rendezvous cell), or into the proptest/fuzzer definitions?

### Answer J

I don't have a file-writing tool available (only read/grep/find/ls), and the workspace is empty — there's no kernel source to inspect. So here is the plan itself, with assumptions stated explicitly.

# Plan: Capability-Based Synchronous IPC

**Assumptions** (no code present in `/work`): current kernel uses global integer PIDs with kernel-mediated `send/recv` (likely per-PID mailboxes or a bounce buffer); Rust, `no_std`, syscall layer in Rust with an unsafe FFI boundary. Target semantics: seL4 (CSpace, endpoints, badges, synchronous call) + Zircon (handles, `channel_call` with timeout, out-of-line buffers).

## 1. Object Model

- **Kernel-owned objects** (userspace never holds raw pointers, only capabilities): `CNode` (CSpace node), `CSpace`, `TCB` (thread), `VSpace`, `Frame` (physmem/MMIO), `Endpoint`, `Event`, `IRQ`, `Untyped` (reusable memory pool).
- **Capability** = `(object_ref, rights: u32 bitmask, badge: usize)`. Rights: `Read, Write, Grant, Call, Send, Recv, Map, Unmap, Index`. `Grant` permits delegation; `Index` permits CSpace traversal.
- **CSpace**: radix tree of CNodes per thread; `CPtr` = path `(domain, index)`, not a linear number — this is what kills the PID namespace.
- **Endpoint**: fixed-depth message queue (depth 0..N), two roles bound by `Call`/`Send`/`Recv` rights; badge identifies the peer so a server can authenticate callers without a global name.
- **Revocation**: deleting a CSpace slot must invalidate the object *and* capabilities derived from it. Use a generation counter per CNode slot + mint-tracking (seL4 semantics) rather than Zircon's refcount-only close, so a leaked derived cap can't outlive its parent.
- **Rust specifics**: `#[repr(C)]` message types with fixed word count (seL4-style 12 words inline + frame transfer for large payloads), `zeroize` on message buffers, no heap allocation in the IPC path, `Send`/`Sync` deliberately not implemented on kernel object handles (they're not thread-safe user values).

## 2. Syscall Surface

| Group | Syscalls | Notes |
|---|---|---|
| Cap management | `cap_insert`, `cap_copy`, `cap_mutate`, `cap_delete` | `cap_copy` enforces rights ⊆ original unless `Grant`; badge re-badging allowed |
| Thread | `thread_create(tcb, vspace, cspace, entry, arg)`, `tcb_bind(endpoint, tcb)` | binds endpoint role to a thread |
| **IPC (sync)** | `ipc_call(cap, msg, timeout)` | Zircon-style: send + block for reply, typed errors (`PEER_CLOSED`, `TIMED_OUT`) |
| | `ipc_send` / `ipc_recv` | raw endpoint ops for streaming |
| Memory | `vobj_map`, `frame_repurpose` | zero-copy payload via `Map` right |
| Async | `event_wait`, `event_signal` | complements sync IPC for interrupts |

Every syscall argument that names an object is a `CPtr` validated by the kernel; user pointers are only accepted for message buffers, which are copied into kernel memory.

## 3. Migration Path

1. **Phase 0 — dual stack**: keep PID syscalls working; add a kernel-side `pid → CPtr` translation table so legacy `send(pid)` resolves through the new object layer. Zero server changes.
2. **Phase 1 — broker**: a root task owns the root CSpace and delegates caps on request. Legacy servers obtain caps via a compatibility RPC that returns a `CPtr`; new servers use caps natively.
3. **Phase 2 — adapters**: proxy tasks translate legacy message formats ↔ capability messages; run the existing test suite through both paths (differential testing) before cutover.
4. **Phase 3 — removal**: delete the PID namespace; new boot protocol is ROM → broker → services. PIDs survive only as debug labels, never as authority.

## 4. Security Properties to Test

- **Unforgeability**: fuzz all syscall args with malformed `CPtr`s; kernel must reject, never panic or leak.
- **Revocation completeness**: revoke a slot → object inaccessible from that space; in-flight IPC terminates with `PEER_CLOSED`; derived caps invalidated (test mint chains, not just direct slots).
- **Rights monotonicity**: `cap_copy` cannot increase rights without `Grant`; badge prevents confused-deputy (server A can't impersonate caller B to server C).
- **Endpoint isolation**: role binding prevents a third thread from observing or injecting into a channel.
- **Sync semantics under failure**: timeout, cancel, and thread-kill mid-`ipc_call` must not lose messages, deadlock, or leak kernel memory.
- **Resource exhaustion**: bounded endpoint queues, per-object quotas, no unbounded allocation per message.
- **Isolation**: cross-space memory access requires an explicit `Map` right (test with a deliberately malicious server).
- **Tooling**: `proptest` property tests over the CSpace/revocation state machine; AFL/libFuzzer harnesses on the syscall entry; TLA+ model (or Kani/Creusot proofs) of the IPC rendezvous + revocation race.

## Milestones & Risks

M1 object model + CSpace → M2 endpoint IPC → M3 broker + shims → M4 migration + PID removal → M5 test suite. Main risks: revocation-vs-in-flight races (hardest part; solve with generation counters + a single revocation lock per CNode), CSpace radix-tree lookup cost on the IPC fast path, and ABI stability across the migration window.

### Answer K

No existing code to inspect, so I'll produce the planning document as the deliverable.

---

This is a design task with no existing code in the workspace — so the plan itself is the deliverable. Below is the full plan. I'll also write it to a file so it's reviewable.

## Plan: Capability-based synchronous IPC for a Rust microkernel

### 0. Context and the problem being solved

Currently the kernel messages between tasks using a **global integer PID**. That is a name→handle shortcut with three security-relevant properties we want to eliminate:

1. **No delegation.** To message a foreign server you must know its (global, guessable, mutable) PID. There is no way to pass *authority* to talk to something to a third party.
2. **No type safety.** A PID is just a number; the kernel does not know *what* object it refers to, so it cannot prevent you from sending a `Message` to an object that isn't a mailbox, or calling the wrong method.
3. **No fine-grained rights.** A PID grants "talk to this task" all-or-nothing. seL4/Zircon capabilities instead grant a *specific right* (`CNodeSend`, `CNodeReceive`, `CNodeModify`, typed-object access, `SeL4_Schedule`, etc.) on a *specific* object, and rights are composable, copyable, and can be revoked.

The goal is a seL4/Zircon-style model where **a capability = (pointer to object + type of object + access rights)**, delivered through **capability nodes (cnodes)** and transferred via **synchronous IPC** that carries both *data* and *child capabilities*.

---

### 1. Object model

#### 1.1 Capabilities and capability objects

A **capability** is a reference to an object plus an access right. Capabilities live in **capability nodes (cnodes)**. A cnode is a flat array indexed by an offset; each slot holds either `Empty` or a `(object_pointer, object_type, rights, depth)` entry.

```rust
pub enum ObjectType {
    CNode,            // a cnode itself (for passing cnodes through IPC)
    Mailbox,          // synchronous message endpoint (this kernel's)
    // future: Thread, TCB, Scheduler, AddressSpace, Device, SharedMemory, ...
}

#[derive(Clone, Copy)]
pub struct CapRight: u16 {
    const NONE   = 0;
    const SEND   = 1 << 0;  // send a message to this object
    const RECEIVE  = 1 << 1; // receive reply / a bare reference slot
    const MODIFY   = 1 << 2; // change depth / move / copy out of this cnode
    const UNSAFE    = 1 << 7; // marker: untyped / low-integrity object
}
```

Design choice: **borrow seL4's tag bit**. seL4 encodes object type in the low bit of a cap (`TagInvalid`, `Tag_CNode`, `Tag_Untyped`). We encode `ObjectType` in the cnode slot and validate it on every use, which is the same invariant.

#### 1.2 Cnodes and the depth/forest model (Zircon-style)

To prevent the classic seL4 "cnode attack" (where an attacker floods the global table with a symlink to a high-value cnode, then causes a victim to send a child cap down the path), we adopt **Zircon's depth model**:

- Every capability has a **depth** `0..=MAX_DEPTH` (seL4 uses 6; we can pick 6 as well, giving a 6-level forest).
- When you **receive** a child capability down an IPC path, the receiving cap's depth must increase by the sender's provided depth, and the result must be `≤ MAX_DEPTH`.
- This makes the attack surface a bounded tree rooted at boot-time cnodes rather than a single global table, and makes symlink attacks require the attacker to control a path of a specific bounded depth.

```rust
const MAX_DEPTH: u8 = 6;

// Reject if receiver.depth + child_depth + 1 > MAX_DEPTH
fn can_accept_child(receiver_depth: u8, child_depth: u8) -> bool {
    (receiver_depth as usize) + (child_depth as usize) + 1 <= MAX_DEPTH as usize
}
```

#### 1.3 Typed objects

Objects are heap-allocated in the kernel's page pool and carry a tagged enum:

```rust
enum Obj {
    CNode(CNode),
    Mailbox(Mailbox),   // synchronous endpoint: a queue of one in-flight message + a waiter
    // Thread(Tcb), Sched(Scheduler), Vmo(SharedMemory), Dev(Device)...
}
```

For this phase, only **`Mailbox`** (the synchronous IPC endpoint) and **`CNode`** (holding caps) are required. `Thread`/`Scheduler` come in phase 2.

A **mailbox** is a synchronous endpoint: at most one message is in flight, the sender blocks until the receiver `recv`s, the receiver blocks until a message arrives, and replies are delivered back over the same slot — exactly seL4's `msgsend`/`msgrecv`/`msgreply` semantics.

#### 1.4 Where caps start (bootstrap)

At boot, the trusted root gets a **root cnode** seeded with initial caps: a self-cnode, the scheduler caps, the kernel cnode (for debug/`CNode_Revoke`), and a handful of `Mailbox` caps. Everything else is created later at runtime by the servers themselves. This mirrors seL4's `SEL4_InitialCNode` / the ZX_OK boot caps.

---

### 2. Syscall surface

We replace the `pid`-based `send`/`recv` syscalls with **slot + cnode** operations. The message transport stays synchronous.

#### 2.1 Cnode operations

| Syscall | Zircon equivalent | seL4 equivalent | Purpose |
|---|---|---|---|
| `CNode_New(depth, size)` | `ZX_CNode_Create` | `cap_create`/`CNode_Create` | Allocate a cnode, get a cap into the current cnode |
| `CNode_CreateChild(parent, req_depth, size)` | `ZX_CNode_CreateChild` | — | Allocate a child cnode, receive it as a child cap |
| `CNode_Copy(dest, src, depth)` | `ZX_CNode_Copy` | `msg_send` w/ caps | Copy a cap (or child cnode) across slots with a depth |
| `CNode_Move(dest, src)` | `ZX_CNode_Move` | `CNode_Move` | Atomically transfer a slot |
| `CNode_Revoke(node, slot)` | `ZX_CNode_Revoke` | `CNode_Revoke` | Remove a cap (denial); irreversible |
| `CNode_Accept(endpoint, slot)` | `ZX_CNode_Accept` | `msg_accept` | Accept an incoming connection, get a receiving slot |
| `CNode_Connect(endpoint)` | `ZX_CNode_Connect` | `msg_connect` | Connect to a server's endpoint, get a sending slot |
| `CNode_Pause/Resume/Continue` | — | `CNode_Pause/Resume/Continue` | Atomic snapshot of cnode state (for integrity checks) |

#### 2.2 IPC operations (still synchronous)

| Syscall | Zircon equivalent | seL4 equivalent | Purpose |
|---|---|---|---|
| `Message_Recv(slot)` | `ZX_PortServer_Receive` | `msg_recv` | Block until a message arrives on a receiving slot |
| `Message_Send(slot, data)` | `ZX_PortServer_Send` | `msg_send` | Block sending + optionally transfer child caps |
| `Message_Reply(slot, data)` | `ZX_PortServer_Reply` | `msg_reply` | Reply to the caller, transfer child caps back |
| `Message_Peek` | `ZX_PortServer_Peek` | `msg_peek` | Inspect a waiting message without blocking |
| `Message_Cancel` | — | `msg_cancel` | Abort an in-flight reply |

#### 2.3 The capability-carrying message

The single most important new primitive: **a message payload can include child capabilities.**

```rust
#[derive(Clone)]
pub struct MsgPayload {
    pub data: Vec<u8, 256>,      // up to seL4's 256-byte cap
    pub caps: [Option<ChildCap>; MAX_CAPS_PER_MSG], // seL4 = up to 15
}

pub struct ChildCap {
    pub obj: ObjRef,             // kernel pointer to the object
    pub obj_type: ObjectType,
    pub rights: CapRight,
    pub depth: u8,               // depth assigned to this transferred cap
}
```

`Message_Send`/`Message_Reply` take an optional list of `ChildCap`s. The kernel walks the receiving path, checks `can_accept_child` at each hop, and installs them into the receiver's slot. This is the mechanism by which a server *delegates* authority instead of leaking a PID.

#### 2.4 Call sites

- **Kernel userspace boundary:** a single `syscall(262..)`-style dispatch table; each number maps to one of the above.
- **ABI:** register-based args (cnode handle, slot index, destination slot, depth, message word, cap count) — mirror seL4's register layout where practical so the mental model transfers.

---

### 3. Migration path from integer-PID messaging

We do **not** rip out the old model in one cut. Four coexisting stages:

**Stage 0 — Preserve.** The old `send(pid, msg)` / `recv()` API keeps working unchanged on top of a hidden *compat mailbox*. Existing servers compile and run. No behavior change.

**Stage 1 — Introduce the new surface alongside.** Add the cnode + IPC syscalls and a small `caps` crate. New code uses capabilities; old code is untouched. Provide a **PID→capability shim**: the kernel maintains a secret, per-task table mapping the old integer PIDs to the task's compat-mailbox capability, so legacy servers keep working while the rest of the system moves to caps. This is a *transitional* table, audited for removal.

**Stage 2 — Wrap, don't rewrite.** Provide adapters so a server can keep using PIDs internally but expose a capability endpoint for new clients:
```rust
// Legacy call site, now backed by a capability:
let slot = compat::connect(pid);   // returns a sending Cap instead of a PID
```
Migrations are additive; no server is forced to change at once.

**Stage 3 — Audit, then retire.** Once every server has a capability endpoint and the compat table is empty, remove the PID syscalls and the shim. The object model now only ever sees capabilities, which is the precondition for the security properties in §4.

We'll gate Stage 3 on a kernel-level metric: "count of PIDs still resolved through the compat table == 0" verified in CI.

---

### 4. Security properties to test

The whole point of capabilities is that trust is *explicit and bounded*. We test the following invariants.

**A. No cross-object message leakage via type safety.**
- *Property:* the kernel refuses to route a message to, or invoke a method on, an object whose type/permissions don't authorize it.
- *Test:* fuzz slot indices; assert that sending to a `Thread` slot with no `SEND` right, or to a cnode slot, fails with `E_PERMISSION`/`E_BAD_TYPE`. Property-based test over `(slot, obj_type, right)` triples.

**B. Authority can only flow along the capability graph.**
- *Property:* a task can only ever reference objects it received through a legitimate cap path (bootstrap → copies/receives). No object pointer is obtainable that isn't reachable from a valid slot.
- *Test:* check the object heap — every live object is reachable from some task's cnode forest; assert no dangling/unreferenced caps exist (a "reachability" GC-style audit as a unit test over the kernel heap).

**C. Depth-bound forest prevents symlink/cnode attacks.**
- *Property:* no capability path exceeds `MAX_DEPTH`; no cnode can be expanded beyond its granted size.
- *Test:* adversarial tests that try to force a depth overflow during `CNode_Copy`/`Message_Recv` and assert rejection; stress test with maximally nested child cnodes.

**D. Rights minimization.**
- *Property:* a received capability has exactly the rights granted; extra rights are never implied.
- *Test:* send a `Mailbox` cap with only `SEND`, attempt a `RECEIVE`-style op, assert denial. Fuzz `CapRight` bit combinations.

**E. Revocation is effective and irreversible.**
- *Property:* after `CNode_Revoke`, the slot is `Empty` and any subsequent use is rejected; a revoked cap cannot be "resurrected" by a concurrent copy.
- *Test:* concurrency test spawning many threads that copy + revoke the same slot; assert the revoked state is monotonic (linearizability check).

**F. IPC payload integrity.**
- *Property:* child caps in a message cannot exceed `MAX_CAPS_PER_MSG` or be injected with a wrong `ObjectType`/bogus depth; payload length is bounded.
- *Test:* malformed-message fuzzing at the syscall entry — wrong cap count, depth out of range, object type not in the allowlist.

**G. Legacy-compat table cannot be abused.**
- *Property (during migration):* the PID→cap shim grants only the minimal compat-mailbox right and is not exploitable to enumerate or forge capabilities.
- *Test:* assert the shim table is read-only visible to other tasks, and that no legacy call reveals other tasks' capability slots. Removed in Stage 3 and regression-locked.

**H. Concurrency / TOCTOU.**
- *Property:* cnode operations that must be atomic (Copy/Move/Revoke/Accept) are atomic with respect to other tasks touching the same cnode.
- *Test:* lock-ordering tests, and a randomized concurrent cnode mutation harness checking for lost updates or double-delivery of a child cap.

Testing infrastructure:
- **Property-based tests** (e.g., `proptest`) for A, C, D, F.
- **Deterministic adversarial harnesses** for B, E, G.
- **Concurrency fuzzing** for H, using a fake multi-core scheduler that interleaves kernel threads.
- A **reference model**: an abstract, independently-implemented specification of the capability/depth rules (a "spec kernel") whose behavior is compared against the real kernel's on random traces — a classic seL4-style "the implementation matches the spec" test.

---

### 5. Suggested build order

1. Object model + cnode storage + depth model (§1).
2. `Mailbox` synchronous endpoint + `Message_Recv/Send/Reply` without caps (§2.2).
3. Child-capability transfer through IPC + depth checks (§2.3, §6 C/F).
4. Full cnode syscall surface (§2.1, §6 E/H).
5. Migration shim (§3) + compat table tests (§6 G).
6. Reference-model comparison + full fuzz suite (§6 A–H).

Want me to scaffold the actual Rust modules (`obj.rs`, `cnode.rs`, `ipc.rs`, `caps.rs`, `syscall_table.rs`) with the enums and depth logic above so the plan becomes a working skeleton?

### Answer L

The workspace is empty (no existing kernel source), so this is a greenfield planning task. Here is the plan for adding capability-based synchronous IPC, structured as a design document you can drop into your repo.

---

# Plan: Capability-Based Synchronous IPC for the Microkernel

## 1. Current state & goals

Today, servers exchange messages by naming peers with **global integer process ids** — ambient authority: any process that knows a pid can message it. Goals of this change:

- Replace pid-addressed messaging with **capability-addressed, object-typed messaging**.
- **Synchronous call/reply semantics** (seL4 endpoint style): caller blocks until callee replies; callee blocks on receive.
- Preserve a **migration path** so existing servers keep working during the transition.
- Enforce **least authority**: every operation is gated by rights attached to a capability, not by process identity.

## 2. Object model

### 2.1 Kernel objects (typed, lifetime-managed)

| Object | Purpose | Notable rights |
|---|---|---|
| `Thread` | Execution context, IPC initiator/responder | `invoke`, `reply` |
| `VSpace` | Address space, frame mapping | `map`, `manage` |
| `Endpoint` | Synchronous IPC channel (bidirectional, single in-flight call) | `send`, `receive`, `grant` |
| `Frame` | Physical memory page | `read`, `write`, `map` |
| `IpcBuffer` | Bounded message buffer (seL4-style) | `read`, `write` |
| `CapTable` (CSpace) | Per-process capability namespace | `insert`, `delete`, `enumerate` |
| `Event`/`IRQ` (optional) | Async notification | `signal`, `wait` |

Objects are created via **`cap_retype`**: derive a new object from a capability with sufficient rights (e.g., derive an `Endpoint` from a `Frame`-typed slot, or from a root "derive" capability). Retyping zeroes the object and enforces size/type rules.

### 2.2 Capabilities

A capability is an **opaque kernel handle**: `(object_id, generation, rights)` where `generation` prevents use-after-free (ABA) attacks. Capabilities live in a per-process **capability table (CSpace)**; processes never see raw object ids.

### 2.3 Rights model

Per-capability rights (intersection of seL4 and Zircon models):

- `READ` / `WRITE` — access object contents
- `INVOKE` / `REPLY` — participate in IPC on this endpoint
- `GRANT` — may send this capability to another process
- `MAP` — may map the referenced object into a VSpace
- `MUTE` — may revoke rights on descendants (seL4 `MUTE`-style, for revocation without destroying)
- `DELETE` — may destroy the object

Rules:
- Rights are **monotonically inheritable downward only** if the sender holds `GRANT`; otherwise the kernel strips them.
- **No ambient authority**: messaging requires an `Endpoint` cap with `SEND`/`RECEIVE`; knowing another process's identity confers nothing.
- Endpoint rights are **per-direction and per-call**: a cap can be granted `RECEIVE` only (server role) or `SEND` only (client role).

### 2.4 Synchronous IPC semantics

- **Call**: `ipc_call(endpoint, ipc_buffer_cap, args…)` — blocks the caller until a peer with `RECEIVE` on that endpoint invokes `ipc_reply`, or a timeout/cancel fires.
- **Reply**: `ipc_reply(endpoint, …)` — unblocks the caller, transfers return values, and (optionally) the IPC buffer cap back.
- The **IPC buffer** is passed as a capability, so the kernel never copies into a region the callee can't name. Buffer contents are **zeroed on reply** to prevent leaks.
- One in-flight call per endpoint (seL4 model) simplifies reasoning; multi-call fan-in is a later extension.
- Blocking is **cancellable**: `thread_kill` or a timeout unblocks with a deterministic error code; no unbounded waits.

## 3. Syscall surface

Minimal, orthogonal set (naming follows seL4/Zircon conventions):

```
cap_insert(cap_table, cap)            // add a cap to a CSpace
cap_copy(src_table, src_slot, dst_slot, rights_mask)
cap_delete(cap_table, slot)
cap_retype(src_cap, object_type, size, dst_slot)   // derive/retyped object
cap_mutate(cap_table, slot, rights_mask)           // grant/revoke rights (needs MUTATE)

ipc_call(endpoint_cap, buffer_cap, timeout) -> reply   // synchronous, blocks
ipc_reply(endpoint_cap, buffer_cap) -> ()              // reply to a blocked caller

thread_create(vspace_cap, entry, cap_table_cap)
thread_kill(thread_cap)
vspace_map(vspace_cap, frame_cap, vaddr, rights)
vspace_unmap(vspace_cap, vaddr)
frame_map(frame_cap, ...)            // via cap_invoke for object-specific ops
```

Design notes:
- `ipc_call`/`ipc_reply` are the **only** messaging syscalls; global-pid send/recv are removed from the new ABI (see migration).
- Object-specific operations (map, mute, signal) go through a generic `cap_invoke` or dedicated syscalls — keep the surface small.
- All syscalls validate: capability existence, generation match, rights, object type, and CSpace bounds — in one central `check_cap()` path (single place to audit).

## 4. Migration path for existing servers

Existing servers use `send(pid, msg)` / `recv(pid)`. Strategy: **strangler fig**, three phases.

### Phase 0 — Dual ABI (non-invasive)
- Keep the old pid-based syscall layer running alongside new capability syscalls.
- Introduce a **name-resolution service** (a trusted "bootstrap" process): given a legacy pid or service name, it returns an `Endpoint` capability bound to that service. Servers that migrate first obtain endpoints here.
- The bootstrap service is seeded with a cap table by the loader; it holds `GRANT` on all service endpoints, so it can hand out client-side endpoint caps.

### Phase 1 — Bridge endpoint
- Build a **compatibility bridge**: a kernel-side (or userland) object that translates `send(pid)` into `ipc_call(endpoint_for(pid))`. This lets *unmodified* servers run on the new kernel while their peers migrate.
- The bridge maps pid → endpoint via the name-resolution service; it is the only component that still understands pids.

### Phase 2 — Incremental server migration
- Migrate servers one at a time: replace pid literals with endpoint caps obtained from the name service. Because endpoints are capabilities, a server can expose *multiple* endpoints with different rights (e.g., a public `SEND`-only endpoint and a private `RECEIVE`+`REPLY` endpoint).
- Add a **compatibility shim library** (`legacy_ipc`) so a server can keep its old call sites while the transport underneath becomes capability-based; flip call sites over gradually.
- Test with both old and new servers running concurrently (bridge in place).

### Phase 3 — Removal
- Once no server references pids, delete the pid-addressed syscalls and the bridge. The name-resolution service becomes a normal capability-holding server (no special kernel status).
- Keep a deprecated alias for one release cycle if external tooling depends on it.

**Key migration property:** at no point does a process gain authority it didn't have before — the name service only hands out endpoints that were already registered, and rights are checked at every hop.

## 5. Security properties to test

### 5.1 Authority & isolation
1. **No ambient authority**: a process cannot message or map any object it does not hold a capability for. Fuzz: random syscall sequences with random caps must never touch unheld objects.
2. **Right enforcement matrix**: for every (right, operation) pair, verify allow when held, deny when absent — exhaustively generated from the rights table (property-based tests over the rights matrix).
3. **Grant stripping**: sending a cap without `GRANT` must produce a cap with `GRANT` removed; verify descendants can't re-grant.

### 5.2 Revocation & lifetime
4. **Generation check**: destroying an object and reusing its id must not allow a stale capability to resolve (use-after-free / ABA test).
5. **Mute/revoke**: revoking rights on a descendant cap must take effect immediately and recursively; verify no cached fast-path bypasses it.
6. **No dangling endpoints**: killing a server mid-call must unblock callers with a deterministic error, never leave a half-state.

### 5.3 IPC correctness & confidentiality
7. **Buffer zeroing**: after `ipc_reply`, the IPC buffer contents must not be readable by the callee (leak test across processes).
8. **Type confusion**: a cap retyped as `Frame` must not be usable as `Endpoint` and vice versa; verify type tags are enforced at every syscall.
9. **Call/reply pairing**: a reply must only unblock the exact caller that issued the matching call (no cross-thread reply hijacking); test with multiple threads on one endpoint.
10. **Timeout & cancellation**: blocked calls honor timeouts and `thread_kill`; no unbounded blocking (DoS resistance).

### 5.4 Kernel invariants
11. **CSpace bounds**: out-of-range slot indices, double-insert, and self-referential caps are rejected.
12. **Retype size rules**: deriving objects of insufficient size fails; no partial objects.
13. **Concurrency**: parallel `ipc_call`/`ipc_reply` from many threads under stress (KVM/QEMU integration tests + kernel-level concurrency stress harness) maintain all above invariants.

### 5.5 Test infrastructure
- **Unit tests** in the kernel crate with a mock object table (fast, deterministic).
- **Property-based tests** (e.g., `proptest`) for the rights matrix and cap lifecycle.
- **Integration tests** on QEMU/KVM running real servers, including the migration bridge with old and new servers side by side.
- **Fuzzing** of the syscall interface (cap indices, rights masks, object types) with invariant checks after each sequence.
- **Regression gate**: every property above runs in CI; a failure in any single property blocks the release.

---

## Summary of deliverables

1. **Object model**: typed kernel objects + generational capabilities + per-process CSpace + rights matrix (§2).
2. **Syscalls**: `cap_*` family + `ipc_call`/`ipc_reply` + thread/vspace ops, all routed through one central `check_cap()` (§3).
3. **Migration**: dual ABI → name service → bridge endpoint → per-server migration → pid removal, with a `legacy_ipc` shim (§4).
4. **Security tests**: authority, revocation, IPC confidentiality/correctness, kernel invariants, with unit + property-based + integration + fuzz coverage (§5).

If you point me at the actual kernel repo (it's not in `/work` yet), I can turn this into concrete code: the object/capability types, the `check_cap()` path, and the first syscall stubs.
