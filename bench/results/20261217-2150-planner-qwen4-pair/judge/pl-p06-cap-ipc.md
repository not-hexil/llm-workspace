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

### Answer B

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

### Answer C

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

### Answer D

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
