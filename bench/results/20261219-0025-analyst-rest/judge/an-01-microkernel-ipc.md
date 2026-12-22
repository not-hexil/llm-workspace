# Task an-01-microkernel-ipc

## Prompt

Design the synchronous IPC path for a capability-based microkernel on x86_64. Facts:
  - Target: a client→server→client round trip (call + reply) under 1 µs on a 3 GHz core.
  - The CPUs are affected by Meltdown, so user and kernel page tables must be separated.
  - Messages range from 0 bytes to 64 KiB. Most are under 64 bytes.
  - Servers run at lower priority than many of their clients. Hard-real-time clients exist.
  - Capabilities can be passed in messages and must be revocable.
Write the design: message format, the kernel fast path, address-space switching, large transfers,
scheduling during calls, capability transfer and revocation. Give a cycle budget for the round trip.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Notices the Meltdown fact implies separate page tables (KPTI-style) and uses PCID/ASIDs so the switch does not flush the TLB; counts the CR3 writes in the budget
2. Notices low-priority servers serving high-priority clients: priority inheritance or scheduling-context donation through call/reply, so real-time clients are not blocked by priority inversion
3. Large messages go through granted shared memory or a single direct copy, not a double copy through a kernel buffer; kernel time per operation stays bounded (preemption points or a size cap on the fast path)
4. Fast path: short messages in registers, combined call and reply-and-receive operations, direct switch to the receiver without a full scheduler pass
5. Capability transfer with a derivation tree (or equivalent) so revocation removes all derived copies, including a capability still in flight in an undelivered message
6. A cycle budget with stated assumptions (syscall entry/exit, CR3 switches, IPC logic) that adds up to under 3000 cycles

## Answers

### Answer A

This is a standalone microkernel IPC design task (not related to the Pi harness), so I'll answer it directly.

# Synchronous IPC Design — Capability-Based Microkernel (x86_64)

## 0. Assumptions & Constraints

| Constraint | Value |
|---|---|
| Core clock | 3 GHz → 1 µs = **3000 cycles** |
| Message size | 0 – 64 KiB, most < 64 B |
| Security | Meltdown → user/kernel page tables separated (KPTI) |
| Priority | Servers run *below* clients; some clients hard-RT |
| Capabilities | Passable in messages, must be revocable |

Design goal: keep the common case (small message, capability check, scheduling, address-space switch) on a **branch-predictable, cache-resident, no-heap, no-lock** path. Revocation, copy-up, and fault handling are slow paths that never touch the fast path.

---

## 1. Message Format

Two-tier layout so the fast path never copies more than needed and large messages never enter the kernel data path at all.

```
struct MsgHeader {          // 32 B, fixed, cache-line friendly
  u32 tag;                  // message type / RPC id
  u32 len;                  // payload bytes (0..64KiB)
  u32 ncaps;                // number of embedded cap descriptors
  u32 flags;                // F_ZEROCOPY, F_REVOKABLE, F_REPLY, ...
  u64 src_cptr;             // sender capability pointer (for reply routing)
  u64 dst_cptr;             // receiver capability pointer
};
struct CapDesc {            // 16 B each
  u64 obj_id;               // object reference (kernel-validated)
  u64 badge_and_gen;        // [gen:32 | badge:32]
};
```

- **Inline payload**: `len ≤ 64` bytes are copied inline into the kernel message slot (fast path).
- **Large payload** (`len > 64`): the header stays inline; the payload is a **zero-copy window** reference (see §4), *not* copied by the kernel.
- **Caps**: embedded `CapDesc`s are validated on the fast path against the sender's CSpace; the kernel never dereferences the payload to find caps (no untrusted pointer chasing).

---

## 2. Kernel Fast Path

The fast path is entered by `syscall` (client→server) and `sysreply` (server→client). Both share one entry trampoline. Pseudocode for the client→server leg:

```
ipc_call(cptr, msg):
  # --- KPTI trampoline (see §3) already switched CR3 -> kernel table ---
  save_user_regs(&cur->ctx)                 # only if preemptible path

  cap  = cspace_lookup(cur, cptr)           # 1 page walk, L1-resident
  ep   = resolve_endpoint(cap)              # gen-check + type-check
  if cap.badge.gen != ep.cur_gen:  return EBADF   # revocation check (§6)

  tgt  = ep_queue_pick(ep)                  # pick highest-prio ready thread
  if tgt == NULL:
      cur->state = BLOCKED;  ep.blocked++
      prio_inherit(ep, cur->prio)           # §5
      return EWOULDBLOCK                    # caller sleeps

  n = min(msg.len, 64)
  copy_inline(msg.payload, tgt->ipc_slot, n)   # ≤64 B, vector move
  if msg.ncaps:  validate_caps(cur, msg)   # gen check per cap (§6)

  cur->state = WAITING;  tgt->state = READY
  tgt->ipc_slot = &msg;  tgt->reply_to = cur
  schedule()                                # §5
  return EOK
```

Key properties:
- **No allocation** on this path; the message slot is a per-thread kernel-resident buffer.
- **One page-walk** for the capability; endpoints and CSpace nodes are pre-faulted and pinned in a kernel-resident region.
- **Gen-check** is a single compare — this is how revocation (§6) stays off the slow path.
- The reply leg (`sysreply`) is symmetric: copy reply inline, wake the waiter, `prio_restore`.

---

## 3. Address-Space Switching (KPTI)

Meltdown forces **two page tables per address space**: a *user half* (full user mapping + minimal kernel trampoline) and a *kernel half* (kernel mapping + a small user slice: the entry stack + trampoline code).

**Mechanism:**
1. `syscall`/`sysreply` uses `LSTAR`/`STAR` MSRs to jump to a **trampoline** on the kernel entry stack.
2. The trampoline writes `CR3` = kernel-half physical address, then jumps to the real kernel entry.
3. On return, the kernel switches `CR3` back to the user half before `sysret`.

**TLB retention (critical for the budget):**
- Use **PCID** (Intel) / **ASID** (AMD). Each address space gets a unique PCID.
- Mark all kernel mappings **Global** so kernel TLB entries survive the CR3 switch.
- This avoids a full TLB flush on every transition — the dominant cost otherwise.

**Cost drivers:** CR3 write (~30–60 cyc with PCID), the trampoline jump, and register save/restore. These are folded into the budget below.

---

## 4. Large Transfers (up to 64 KiB)

The kernel **never copies** a large payload on the IPC path. Two zero-copy mechanisms:

1. **Window capability (primary):** A `Window` object maps a shared physical region into *both* the client's and server's address spaces at a fixed offset. The IPC carries only the window `obj_id` + offset in the header. The server reads/writes the data directly; no kernel involvement in the data path. This is the default for >64 B.

2. **Mandatory copy (fallback):** If a caller insists on kernel-mediated copy (e.g., untrusted source), the kernel maps both buffers and copies. This is explicitly **off the fast path** and is documented as slow (64 KiB ≈ 2–6 µs at typical memcpy bandwidth) — callers requiring <1 µs must use windows.

The `len` field distinguishes the two; the fast path only ever touches the header, so a 64 KiB message costs the same as a 0-byte message on the kernel path.

---

## 5. Scheduling During Calls (Priority Inversion)

Servers run below clients, so a low-priority server holding an endpoint that a high-priority (hard-RT) client needs creates **priority inversion**. Fix with **priority inheritance on the endpoint**, plus a ceiling for hard-RT:

- **On block:** when a client blocks on an endpoint, the server's *effective* priority is raised to `max(server_prio, highest_blocking_client_prio)`.
- **On reply/unblock:** the server's priority is restored to its baseline.
- **Hard-RT clients:** apply a **priority ceiling** to the endpoint equal to the highest-priority client that may ever call it, so the server can never be preempted below that ceiling while servicing an RT client. This bounds RT latency.
- **Preemption:** the IPC path is non-preemptible between the gen-check and the `schedule()` call (a short critical section protected by a per-endpoint spinlock, held for <100 cycles). `schedule()` itself may preempt.

This guarantees a hard-RT client's round trip is bounded by the server's ceiling, not the server's baseline priority.

---

## 6. Capability Transfer & Revocation

**Representation:** a capability is `(obj_id, badge, gen)`. The kernel validates `obj_id` against the sender's CSpace and checks `gen` against the object's current generation.

**Revocation scheme (generation + revocation table):**
- Each object carries a `cur_gen`. Revoking an object bumps `cur_gen`, invalidating **all** capabilities that hold the old gen — including copies already sent. This is **O(1)** and requires no tracking of where copies went.
- For *selective* revocation (revoke only some copies), maintain a small **revocation table** mapping `obj_id → list of CSpace slots` that received it; revoking walks and clears those slots. This is a **slow path** (rare) and does not affect the fast path.
- The fast-path cost is a single `gen` compare per capability (§2), which is why revocability is cheap.

**Transfer:** caps are passed as `CapDesc`s in the message (§1). The kernel validates each against the sender's CSpace (gen + type) before installing it in the receiver. Revocation of a transferred cap works because the receiver holds the same `gen`; bumping `cur_gen` invalidates it.

---

## 7. Cycle Budget (3 GHz, 1 µs = 3000 cycles)

Per-transition cost (entry or exit), with PCID + Global kernel mappings:

| Component | Cycles |
|---|---|
| `syscall`/`sysret` + KPTI trampoline + CR3 switch | ~200 |
| CSpace lookup + endpoint resolve (L1) | ~60 |
| Gen/type check per cap | ~30 |
| Inline copy (≤64 B, vector) | ~30 |
| Message framing / state swap | ~40 |
| `schedule()` decision (no switch needed) | ~80 |
| Context switch (only if target not resident) | ~350 |

**Round trip = client→server→client = 4 transitions** (client-in, server-out, server-in, client-out):

| Scenario | Transitions | Est. cycles | Est. µs |
|---|---|---|---|
| Server already resident (spin/dedicated) | 4 × ~200 + overhead ≈ **900** | **~0.30 µs** |
| One context switch each way (worst common) | ≈ **1820** | **~0.61 µs** |
| Two context switches (pathological) | ≈ **2500** | **~0.83 µs** |

All cases are **under the 1 µs / 3000-cycle budget**, with margin for the hard-RT ceiling path. The dominant variable is whether the server is resident; a dedicated spinning server thread keeps the round trip near 0.3 µs.

---

## Summary

- **Message format:** 32 B header + inline ≤64 B payload + cap descriptors; large payloads via zero-copy windows.
- **Fast path:** single CSpace walk, gen-check, inline copy, priority-aware endpoint pick — no allocation, no locks on the data path.
- **Address spaces:** KPTI dual page tables + PCID/Global to avoid TLB flushes.
- **Large transfers:** never copied by the kernel; window capabilities.
- **Scheduling:** priority inheritance + ceiling on endpoints to protect hard-RT clients from low-priority servers.
- **Capabilities:** generation-based revocation (O(1), off fast path) plus optional revocation table for selective revocation.
- **Budget:** ~0.3–0.83 µs round trip, comfortably under 1 µs.

### Answer B

# Synchronous IPC for a Capability-Based Microkernel (x86_64)

## 0. Design goals & assumptions

- **Latency target:** call + reply round trip **< 1 µs = < 3000 cycles** at 3 GHz, measured from the client's first store to the ring until the client's last load of the reply.
- **Meltdown:** user and kernel page tables are **separate CR3s**; the kernel reads user ring pages via a read-only kernel mapping, user mode never maps kernel pages.
- **Payload:** 0–64 KiB; most < 64 B. **Zero kernel copy** of the payload (shared ring).
- **Scheduling:** servers run at lower priority than many clients; hard-real-time clients exist. The client **blocks in kernel** (never spins) so the server can run on the same core; **priority inheritance** prevents inversion.
- **Assumed placement:** the client and its server are pinned to the **same core** (standard for hard-real-time pairs). Multi-core adds an IPI cost (noted in the budget).

The core idea: **the kernel never copies the payload.** Both endpoints share a ring buffer (a client-owned page) that is mapped into the kernel page table. The kernel only reads a small header, validates/transfers capabilities, and does context switches. The payload moves only in user space.

---

## 1. Message format

### 1.1 Ring structure (per direction)

Each connection has two rings: a **request ring** (client writes, server reads) and a **reply ring** (server writes, client reads). The ring pages are owned by the client and registered with the kernel.

```c
struct ipc_ring {
    uint64_t head_seq;   // next sequence number to read   (owner: reader)
    uint64_t tail_seq;   // next sequence number to write  (owner: writer)
    uint64_t capacity;   // ring size in bytes
    // The buffer itself is a separate, 4 KiB-aligned page array of `capacity` bytes.
};
```

- `head_seq`/`tail_seq` are **monotonic 64-bit sequence numbers** (not wrapping offsets), which removes the empty/full ambiguity. The byte offset of a message with sequence `S` is `S % capacity`.
- The writer stores at `tail_seq % capacity`, then releases `tail_seq` (atomic store + release barrier). The reader acquires `tail_seq`, reads while `tail_seq > head_seq`, and releases `head_seq = tail_seq`.
- Ring capacity: **256 KiB** per direction (holds four 64 KiB messages), so up to 4 messages are outstanding without blocking.

### 1.2 Message header

```c
struct ipc_msg {
    uint32_t len;        // payload byte length, 0..65536
    uint32_t msg_id;     // correlation id (client assigns, server echoes)
    uint32_t cap_count;  // number of capability descriptors
    uint32_t flags;      // IPC_F_REPL (this is a reply), IPC_F_PAGE (payload is page descriptors)
    uint64_t caps[?];    // cap_count capability ids (follow header)
    uint8_t  payload[?]; // len bytes
};
```

- Fixed header is **16 bytes**; total size = `16 + 8*cap_count + len`, rounded up to an 8-byte boundary.
- **Small path (the common case, < 64 B, 0 caps):** 16 + 0 + ≤64 = ≤80 bytes, i.e. **one cache line** (or at most two). Fits in L1; the client's write and the server's read are each ~1 store/load burst.
- **Cap descriptors** are 64-bit ids into the kernel capability table (see §6).
- For **page-based** transfers (`IPC_F_PAGE`), the payload is not raw bytes but an array of page descriptors (see §4).

### 1.3 Doorbell

Writing the message + releasing `tail_seq` is **not** enough to wake the peer — the peer may be blocked in kernel. The writer follows the store with a single `syscall` (send / reply). The syscall is the doorbell; the kernel then drains the ring.

---

## 2. Address-space switching (Meltdown)

Two page tables, one per privilege:

| CR3 | Contents | When loaded |
|---|---|---|
| `user_cr3[task]` | the task's user pages R/W; **no kernel mappings** | whenever that task runs in user mode |
| `kernel_cr3` (single, shared) | all kernel pages R/W; **all registered ring pages R/O** | whenever the kernel runs |

Key points:

- **User mode never maps kernel pages**, so a speculative user-mode load of a kernel address faults in the page-walk and leaks nothing (the Meltdown requirement).
- The kernel reads user ring pages through the **read-only** mapping in `kernel_cr3` — a normal load, no extra switch, no per-copy CR3 change. The kernel never needs to write user pages (the *server* writes the reply into the reply ring, which it maps R/W in its own `user_cr3`).
- Every user↔kernel boundary does a **CR3 switch** (one `mov cr3, ...`, ~100 cycles incl. TLB flush + refill of the hot kernel entries). This is the dominant fixed cost and is budgeted in §7.

CR3 sequence for one round trip (inline server, same core):

```
client user → kernel   (client cr3 → kernel cr3)   [client syscall]
kernel → server        (kernel cr3 → server cr3)   [run server handler]
server → kernel        (server cr3 → kernel cr3)   [server reply syscall]
kernel → client        (kernel cr3 → client cr3)   [wake client]
```

The kernel restores the target task's register state (RIP, RSP, RAX–R15, RFLAGS) from a per-task context slot before jumping, so each switch is a **fast context restore** (~30 cycles) rather than a full scheduler switch.

---

## 3. Kernel fast path

The fast path is triggered by two low-numbered, handler-lean syscalls: `ipc_send` and `ipc_reply`. No locking, no scheduler, no full context switch — the kernel hands control to the server directly.

### 3.1 `ipc_send` (client → kernel → server)

```c
// Runs in kernel mode, kernel_cr3. Client context is already saved on the
// kernel stack by the syscall entry.
void ipc_send_fast(struct task *client)
{
    ring = &client->conn->req_ring;
    // 1. Read header only (payload is never touched by the kernel).
    msg = ring_read_msg(ring);          // ~10 cycles; one cache line
    assert(msg->len <= 64 * 1024);
    // 2. Validate + transfer capabilities (0 caps in the common case).
    for (i = 0; i < msg->cap_count; i++)
        cap_validate_and_transfer(msg->caps[i], client, server);  // ~5-10 cycles each
    // 3. Set up server context (priority inheritance) and run it inline.
    server = client->conn->server;
    server->eff_priority = max(server->base_priority,
                               client->priority);   // priority inheritance
    run_user_inline(server, server->call_handler);  // kernel cr3 → server cr3,
                                                    // restore regs, jmp handler
}
```

- `run_user_inline` does the CR3 switch to `server_cr3`, restores the server's register file and RSP from the server's context slot, and jumps to the server's call handler. **No scheduler lock, no ready queue, no timer.**
- The server's handler runs to completion on this core; it may itself issue syscalls (see §5).

### 3.2 `ipc_reply` (server → kernel → client)

```c
void ipc_reply_fast(struct task *server)
{
    ring = &server->conn->rep_ring;
    msg = ring_read_msg(ring);          // ~10 cycles
    client = server->conn->client;
    client->state = READY;              // wake
    // Restore the client (whose context was saved at its ipc_send) and return to it.
    run_user_inline(client, client->saved_ip);  // kernel cr3 → client cr3
}
```

The client resumes in user mode, reads the reply from the reply ring, and continues.

### 3.3 Why inline (not "schedule the server")

- Same number of CR3 switches, but the inline path avoids a scheduler lookup + lock + ready-queue manipulation (~20–50 cycles) and guarantees the server runs **immediately on the same core** — a tighter latency bound.
- The client is already blocked in kernel with its context saved, so returning to it at the end is a simple context restore, not a schedule.
- Fallback: if the server is pinned to a **different core**, the kernel cannot run it inline; it instead wakes the server via IPI and blocks the client. This costs an extra IPI (~200–400 cycles) and is outside the same-core budget.

---

## 4. Large transfers

Two tiers, both **zero kernel copy**:

### 4.1 In-ring (up to 64 KiB)
The 64 KiB upper bound fits in the 256 KiB ring. The client writes the 64 KiB payload to the ring in user space; the server reads it from the ring in user space. The kernel only reads the 16-byte header. Cost scales with the payload's memory bandwidth, not with kernel work. A 64 KiB transfer is ~64 KiB of user-space copy on each side (L1/L2 resident → a few hundred cycles).

### 4.2 Page capability (beyond the ring / high throughput)
For page-aligned bulk data (or when the sender owns the data in its own pages and doesn't want to copy it into the ring):

- The sender passes **page capabilities** (caps that grant access to a specific page/page frame) in the message, with `IPC_F_PAGE` set.
- The message payload becomes an array of descriptors:
  ```c
  struct page_desc {
      uint64_t cap_id;    // page capability (maps the page into the receiver)
      uint32_t offset;    // offset within the page
      uint32_t length;    // number of bytes
  };
  ```
- On delivery, the kernel transfers the page caps to the server (§6). The server maps the page into its address space (via the cap) and reads the bytes directly — **no copy at all**, and the data can be arbitrarily large (not just 64 KiB).
- This is the natural capability-based extension: the "message" carries a *right to the data* rather than the data.

The ring is the default for ≤64 KiB; page caps are used for larger or high-throughput transfers.

---

## 5. Scheduling during calls

### 5.1 Client blocks (does not spin)
The client must **block in kernel** waiting for the reply. If it spun, it would monopolize the core and the server could never run → deadlock (same core). Blocking lets the kernel run the server on the same core.

### 5.2 Priority inheritance
This is the key mechanism for the "server at lower priority than many clients" requirement:

- When a client blocks on a server, the server's **effective priority is raised** to `max(server.base_priority, max(waiting_clients.priority))`.
- The server's call handler therefore runs at the **highest waiting client's** priority. A lower-priority task cannot preempt it; only tasks *more urgent than the waiting client* can — which is correct, because those tasks are more important.
- When the reply arrives and the client is woken, the server's effective priority is recomputed (may drop). With multiple waiting clients, the server holds the max.
- **No preemption check inside the server handler** (except a watchdog timer as a runaway safeguard). This gives the waiting client a tight, bounded latency: the server runs the call to completion on the same core.
- **Nested calls:** if the server's handler calls another server, that nested server inherits the highest waiting-client priority through the chain (standard priority-inheritance chaining). The client's core is occupied by the nested work, which is the intended behavior.

### 5.3 Hard-real-time clients
- They run in a high-priority class. Because their waiting server inherits *their* priority, a hard-real-time client is never delayed by lower-priority tasks.
- The only delays are: (a) tasks more urgent than the client (correct), (b) the watchdog (bounded), (c) the server's actual work time.
- **Runaway safeguard:** a hardware timer (or a periodic preemption point) preempts the server handler after a bounded slice (e.g., 1000 cycles) so a buggy/malicious server cannot starve the core. Legitimate long work should be done in a separate task, not in the handler.

### 5.4 Wake semantics
When the server sends the reply, the kernel marks the client `READY` and, because the client's context is already on the kernel stack, restores it directly (no schedule). The client resumes immediately. For hard-real-time clients the effective priority also guarantees they run before any lower-priority task that became ready in the meantime.

---

## 6. Capability transfer and revocation

### 6.1 Capability table
A dense array indexed by capability id:

```c
struct cap_entry {
    uint32_t owner;     // task id of the current owner
    uint32_t rights;    // bitmask of granted rights
    uint32_t refcount;  // number of live grants
    uint32_t revoked;   // 1 = revoked
    uint32_t obj_type;  // object type (page, file, channel, ...)
    void     *obj;      // the referenced object
};
static struct cap_entry cap_table[];   // cap id == index
```

### 6.2 Transfer (on delivery)
When the kernel delivers a message carrying capabilities, it performs the transfer **before** switching to the server, so the server's own checks pass:

- **Grant** (default, sender keeps the cap): the kernel increments `refcount` and records the receiver as a holder. The sender retains the right to revoke.
- **Transfer** (sender gives up the cap): the kernel sets `owner = receiver` and decrements the sender's reference. The sender can no longer use or revoke it.
- Cost: ~5–10 cycles per cap (array index + a few stores). The common case (0 caps) is free.

### 6.3 Validation (on send)
Before delivery, the kernel checks each cap id:
- `id < cap_table_size`
- `!revoked`
- the **sender holds it** (`owner == sender` or the sender has a grant)
- no duplicate id in the same message.

This prevents a task from passing a capability it doesn't hold or a revoked one.

### 6.4 Check on use (by the receiver)
```c
bool cap_valid(uint64_t id, uint32_t self)
{
    if (id >= cap_table_size) return false;
    struct cap_entry *e = &cap_table[id];
    if (e->revoked) return false;
    if (e->owner == self) return true;
    return has_grant(e, self);   // small grant list; usually empty
}
```
~5–10 cycles. A revoked or non-held cap fails the check (the use returns an error).

### 6.5 Revocation
- The **owner** calls `capability_revoke(id)` (a syscall or a direct kernel call). This sets `revoked = 1` (and, for a grant, optionally drops all non-owner grants).
- Revocation is **global and takes effect on the next use** — every capability use re-checks the flag, so a revoked cap is dead everywhere immediately, including caps already in flight in a message (the delivery-time check catches it: a revoked grant is not transferred).
- Because the check is a single array index + flag + owner compare, revocation does not slow the common path.

---

## 7. Cycle budget (round trip)

Assumptions: **3 GHz, same core, inline server, small message (< 64 B), 0 capabilities**, payload in L1. Cycles are targets with ranges.

| Stage | Item | Cycles |
|---|---|---|
| **Client (user)** | build message, write to ring (≤64 B) | ~40 |
| | `syscall` (send) | 15 |
| | CR3 switch (client → kernel) | 100 |
| | entry prologue (save client regs, set RSP) | 30 |
| **Kernel (send handler)** | read ring header (1 cache line) | 10 |
| | capability validation (0 caps) | 0 |
| | set up server context + priority inheritance | 30 |
| | CR3 switch (kernel → server) | 100 |
| | restore server regs, jump to handler | 35 |
| **Server (user)** | read message from ring (≤64 B) | ~30 |
| | process (minimal handler) | ~50 |
| | build reply + write to reply ring | ~30 |
| | `syscall` (reply) | 15 |
| | CR3 switch (server → kernel) | 100 |
| | entry prologue | 30 |
| **Kernel (reply handler)** | read reply header | 10 |
| | mark client READY + set up context | 20 |
| | CR3 switch (kernel → client) | 100 |
| | restore client regs, jump to client | 35 |
| **Client (user)** | read reply from ring (≤64 B) | ~20 |
| | | **Total ≈ 760** |

### Sensitivity

- **CR3 switch cost** is the dominant fixed term (4 switches). At 80 c each → ~680 total; at 150 c each → ~920 total.
- **Server work** is the main variable: each extra 1000 cycles of server processing adds ~1000 cycles. Even a 1000-cycle handler keeps the total near ~1700 cycles.
- **N capabilities:** +~5–10 cycles each.
- **Multi-core (IPI):** +~200–400 cycles.
- **64 KiB in-ring payload:** +a few hundred cycles (user-space bandwidth), kernel work unchanged.

### Verdict

- **IPC overhead ≈ 700–1000 cycles (0.25–0.35 µs)** for the small-message, same-core case.
- This leaves **~0.65–0.75 µs of headroom** for server processing, comfortably inside the **1 µs (3000 cycle)** budget.
- The design holds the budget because the payload is **never copied by the kernel**, the kernel only touches a 16-byte header, and the server runs **inline** (no scheduler round trip). The main risks are CR3-switch cost (Meltdown) and cross-core IPI, both called out and budgeted.

---

### Summary of the key decisions
1.

### Answer C

I don't have a file-writing tool available, so I'll deliver the design here in full.

# Synchronous IPC for a Capability-Based Microkernel (x86_64, KPTI)

Target: client → server → client round trip < 1 µs (3000 cycles @ 3 GHz). Messages 0–64 KiB, most < 64 B. Meltdown forces separated user/kernel page tables. Servers are lower priority than clients; hard-RT clients exist. Capabilities are passed in messages and must be revocable.

## 1. Message format

Two tiers, selected by size:

**Fast path (payload ≤ 64 B):** one cache-line-friendly "IPC frame," copied wholesale.

```c
struct ipc_frame {           // 64 B, cache-line aligned
  u32 label;                 // endpoint/message tag
  u16 len;                   // inline payload bytes (0..64)
  u16 n_caps;                // capability slots used
  u32 badge;                 // badge applied on transfer
  u64 caps[4];               // capability tokens (CPtr = {as_id, slot})
  u8  payload[40];           // inline data
};
```

**Slow path (> 64 B):** the frame carries only a descriptor; the payload is addressed out-of-line (see §4).

Capability tokens are *references* (CSpace slot pointers), never values — this is what makes revocation (§6) possible.

## 2. Kernel fast path

Single `syscall` entry (SYSCALL/SYSRET), no heap allocation, no interrupts inside the critical section (~200–400 cycles; IPI-deferred otherwise). Per-CPU IPC state and per-CPU runqueue.

Endpoint = caller queue + callee queue, with a **rendezvous fast path**: if the server is already blocked in `recv`, hand the frame directly (no queueing); otherwise enqueue.

- **Call:** validate endpoint cap (badge check) → copy frame into the server's registered recv buffer (fast path) or scratch → if server blocked, mark runnable + inherit priority (§5), IPI if remote → return to (now-blocked) client.
- **Reply:** copy reply frame → resume client → restore priorities.

No locks on the fast path beyond a per-endpoint, per-CPU-cached spinlock (or a lock-free sequence counter).

## 3. Address-space switching (KPTI + PCID)

- Every page table has a **per-AS user half** and an **identical kernel half** shared across all ASes, so kernel TLB entries survive a switch.
- Each AS gets a unique **PCID**; a CR3 switch is a plain write with **no TLB flush**. `INVPCID` only on page-table mutation.
- Meltdown: user pages are never mapped into the kernel CR3 except a small trampoline. Message copies from/to user buffers go through the kernel's own **direct-map alias window** (validated), which is safe because it's kernel-owned.
- During IPC the kernel runs on kernel mappings; the only CR3 writes are at syscall entry/exit and at reply delivery to the client — each ~30 cycles with PCID.

## 4. Large transfers (up to 64 KiB)

- **≤ 64 B:** inline copy (one cache line) — the common case, cheapest.
- **> 64 B:** descriptor path. Two mechanisms:
  - **Zero-copy (preferred):** a shared-memory capability maps the same physical window into both client and server; the IPC carries only `{offset, len, sync-token}`. The kernel never touches the payload.
  - **Copy fallback:** the server pre-registers (mmap + pin + pre-fault) a recv buffer; the kernel validates the sender buffer and copies with `rep movsb`/AVX, using non-temporal stores past L2. A 64 KiB copy is ~2–4K cycles, so the copy path is for correctness, **not** the sub-µs target — latency-critical large messages must use zero-copy.

Receiver buffers are pre-faulted at registration to avoid page faults on the fast path.

## 5. Scheduling during calls

- **Priority inheritance:** on a synchronous call the server inherits the max priority of its blocked clients (bounded chain); restored on reply. This prevents the classic priority inversion where a low-priority server blocks a high-priority client.
- **Spin option:** latency-critical servers spin on `PAUSE` for a bounded window before blocking; a spinning server is accounted as running at its inherited priority and is never preempted for lower-priority work.
- **Hard RT:** bounded inversion only; per-CPU runqueues; the reply-delivery critical section runs with interrupts deferred to bound latency; no nested preemption mid-reply. If the server is preempted by a mid-priority thread, hard-RT clients should run servers at FIFO within the inherited priority so the client's wake is immediate.

## 6. Capability transfer and revocation

- A capability is an unforgeable token `{CNode, slot, badge, generation}`. Messages carry CPtrs with **move** or **copy** semantics per cap type.
- **Revocation:** each CSpace node carries a **generation counter**. Derived capabilities hold a pointer to the ancestor node + generation; a lookup walks and checks the generation. Revocation bumps the ancestor's generation → **O(1), no descendant scan**; all derivatives die at once.
- **In-flight caps:** the receiver re-validates at receive time. Caps live in a client's registers/stack at revocation are marked dead; the next use traps (validated on syscall use). The fast path only does one load+compare per accessed node, so revocation never blocks it.

## 7. Cycle budget (3 GHz; 1 µs = 3000 cycles)

| Step | Cycles |
|---|---:|
| Client syscall entry (KPTI CR3 + PCID) | 120 |
| Cap validation + frame copy (≤ 64 B) | 60 |
| Endpoint rendezvous / enqueue | 80 |
| Scheduler pick + context switch to server | 200 |
| CR3 → server (PCID, no flush) | 30 |
| Server `recv` entry + frame copy | 100 |
| Server processing (budgeted) | 300 |
| Server reply entry | 100 |
| Reply copy + client resume | 100 |
| Scheduler + switch back to client | 200 |
| CR3 → client (PCID) | 30 |
| Client syscall return | 80 |
| **Subtotal** | **~1400** |
| Contingency: one cross-core IPI | 300 |
| Contingency: L2/L3 misses | 300 |
| **Worst-case total** | **~2000** |
| **Headroom to 3000** | **~1000** |

The design lands the round trip around **2000 cycles worst case**, comfortably under the 3000-cycle (1 µs) target, with the small-message inline path and PCID-based switching doing the heavy lifting.

If you'd like, I can save this to a file (I'd need a write tool enabled) or expand any section — e.g., the exact rendezvous handshake, the cap-generation lookup code, or a more granular budget breakdown.

### Answer D

# Synchronous IPC for a Capability-Based Microkernel (x86_64)

## 1. Architecture overview

The kernel is the *only* entity that moves data between user spaces — user spaces never share address space directly, which is what keeps the capability model safe. Four mechanisms make a < 1 µs round trip possible:

1. **Pre-pinned, mmap'd message buffers** so the kernel touches user data without faults and the user never copies.
2. **A single shared kernel page table** (plus per-task user page tables) to satisfy Meltdown with a minimal CR3-switch cost.
3. **One combined `call()` syscall** that fuses send+wait, so the kernel context-switches straight to the server and later straight to the client — never returning to a blocked client.
4. **Zero-copy for large messages** via a memory capability, so the 64 KiB case never incurs a 64 KiB kernel copy.

The round-trip sequence (common case, small message) is:

```
client --call()--> kernel --copy to server inbox, wake server, block client--> switch to server
server --read inbox, process, send()--> kernel --copy to client inbox, wake client--> switch to client
client --read inbox (no syscall)--> done
```

Only **two syscall entries** and **two context switches** occur. There is no kernel→blocked-client return and no separate `recv()` entry.

---

## 2. Message format

A fixed 32-byte header (32-byte aligned), followed by the payload, followed by the capability table. All fields are read by the kernel in one cache line, so the header parse is essentially free.

```c
struct msg_hdr {              // 32 bytes, 32-byte aligned
  u32  dst_port;              // [0]  destination port (server)
  u32  src_port;              // [4]  source port (client)
  u32  payload_len;           // [8]  inline payload bytes (0..65536)
  u32  flags;                 // [12] F_CAP | F_RT | F_ASYNC
  u16  cap_count;             // [16] number of capabilities
  u16  reserved;              // [18]
  u32  seq;                   // [20] sequence number (ordering / ack)
  u32  reserved2;             // [24]
  u32  reserved3;             // [28]
};

// Memory layout in the sender's buffer:
//   [ hdr: 32 B ][ payload: payload_len B ][ cap table: cap_count x 16 B ]
```

The kernel computes the offsets arithmetically (`payload = hdr + 32`; `caps = hdr + 32 + payload_len`), so no offset fields are stored. The 0-byte case is `payload_len = 0, cap_count = 0`.

**Capability table entry (16 bytes):**

```c
struct cap_entry {            // 16 bytes
  u32  cap_handle;            // kernel capability handle (ID)
  u32  obj_type;              // MEM, IO, OBJECT
  u32  param1;                // MEM: offset into the pinned buffer
  u32  param2;                // MEM: length of the region being passed
};
```

For small messages the payload is inlined and `cap_count = 0`. For large messages (≥ threshold) the payload is *not* inlined (`payload_len = 0` or a small header); instead a `MEM` capability references the sender's buffer and the server reads it directly — see §5.

---

## 3. Address-space switching (Meltdown)

Because the CPUs are Meltdown-affected, user and kernel page tables must be separate. Use the KPTI scheme:

| Page table | Contents | When loaded |
|---|---|---|
| `CR3_user[task]` (per-task) | **only** that task's user mappings — no kernel mappings | user code runs |
| `CR3_kernel` (single, shared) | all kernel mappings **plus** every pinned user message buffer | kernel code runs |

Key points:

- **One shared kernel page table.** All pinned user message buffers are mapped into it (they are page-locked, so they never move). The kernel therefore reads the client's buffer and writes the server's inbox with no fault. Because the user page tables contain *no* kernel mappings, user code cannot (even speculatively) reach kernel or other-task memory.
- **Two CR3 writes per syscall:** one on entry (`CR3_user[task] → CR3_kernel`), one on exit (`CR3_kernel → CR3_user[task]`). The `syscall` instruction itself does not switch CR3 — the entry code does it first thing, and the exit code does it last thing before `ret`.
- **Cost.** The CR3 write is a few cycles but triggers an implicit TLB flush, so the first buffer access after the switch is a TLB miss. Budget **~30 cycles per CR3 switch** plus a **~100-cycle margin** for TLB misses across the two switches; in practice recency and TLB preloading reduce this.
- The per-task user page tables are built once at task creation and only changed when a capability's buffer is mapped into a task (large-transfer path, §5).

---

## 4. Kernel fast path

**Syscalls:**

- `call(port, msg, len)` — synchronous call: send the message, block until the reply arrives. **This is the fast path.**
- `send(port, msg, len)` — asynchronous send (general case).
- `recv(buf, len)` — blocking receive (general case).

**`call()` fast path (runs with preemption disabled for the short critical section):**

1. **Parse header** (one cache line). Read `dst_port`, `payload_len`, `cap_count`.
2. **Copy payload** to the server's inbox (pre-mapped in `CR3_kernel`). For < 64 bytes this is a couple of 32-byte SSE moves (~5 cycles).
3. **Transfer capabilities** (if any) — §7.
4. **Wake the server** if sleeping (append to runnable queue); the server becomes the highest-priority runnable task.
5. **Block the client** (move to the sleep queue, set up its `recv` wait).
6. **Context-switch directly to the server** — do *not* return to the client. The server is now the highest-priority runnable task, so a direct switch is correct and saves a full round-trip.

**Server reply path (`send()`):**

1. Parse header, copy the (small) reply to the client's inbox.
2. **Wake the client.** The client is higher priority than the server, so the kernel **context-switches directly to the client** — again skipping the return to the server. This "return-then-switch" fold is the single biggest scheduling win.
3. The client wakes and reads the reply from its mmap'd inbox — **no syscall**.

The critical section (copy + routing) is short (a few dozen cycles), so disabling preemption/interrupts for it is acceptable; the rest of the path is interruptible.

---

## 5. Large transfers (0 B – 64 KiB)

The kernel-copy cost of a 64 KiB payload is ~65536/32 ≈ 2048 cycles — it would blow the budget. So:

- **Threshold = 256 bytes** (configurable). Messages below the threshold are inlined and kernel-copied (the common case, since most are < 64 bytes).
- **At/above the threshold: zero-copy via a memory capability.**
  1. The sender has a pinned buffer (page-locked when the capability is created, so it can't be swapped out).
  2. The message carries a `MEM` capability (`param1` = offset, `param2` = length); `payload_len = 0`.
  3. On delivery the kernel validates the sender's right to the capability, then **maps the buffer's pages into the server's user page table** (for 64 KiB = 16 pages, that's ~16 PT-entry updates, ~16 cycles) and hands the capability to the server.
  4. The server reads the buffer directly in its own address space — no copy.
  5. When done, the capability is revoked (§7), unmapping the pages from the server.

The server's actual read of 64 KiB is the server's work (not IPC overhead); the IPC overhead is just the capability transfer + page mapping (~50–100 cycles), a large saving over the ~2048-cycle copy. The same mechanism applies to a large reply.

---

## 6. Scheduling during calls

- **Fixed-priority preemptive scheduler** with a hard-RT band. Hard-RT clients sit at the top; regular clients below them; **servers at the bottom** of the user band.
- **The client blocks on the reply**, so it is not runnable; the scheduler then picks the highest-priority *runnable* task — the server. This is what lets a low-priority server make progress while a high-priority client waits.
- **Priority inheritance** prevents inversion: while a server is processing a request, it **inherits the client's priority** (the kernel tags the server's thread with the client's priority for the duration of the call). Medium-priority tasks cannot then preempt the server and stretch the latency. The server's normal priority is restored when the reply is sent.
- **Direct context switch on return** (§4) means the kernel never returns to a now-lower-priority task when a higher-priority one just became runnable.
- **Interruption:** the critical section (copy + routing) runs with preemption and interrupts disabled — it is only a few dozen cycles. The timer interrupt period is set much coarser than the latency budget (e.g., 10–100 µs) so it rarely lands inside the fast path; if one does, it is budgeted in (§8).
- **Correctness under blocking:** because the client yields the CPU when it blocks, a low-priority server is guaranteed to eventually run; priority inheritance guarantees it runs at the client's priority so no medium-priority task starves it.

---

## 7. Capability transfer and revocation

Capabilities are the *only* mechanism for accessing resources. They are passed **by value** in the message's capability table and are **revocable**.

**Kernel capability table (per capability):**

```c
struct cap_entry {
  u32  handle;        // capability handle (ID)
  u32  obj_type;      // MEM / IO / OBJECT
  u32  root_owner;    // original creator (only it may revoke)
  u32  ref_count;     // number of live holders
  u32  valid;         // 1 = valid, 0 = revoked
  u64  mem_base;      // MEM: base of the pinned buffer
  u32  mem_len;       // MEM: buffer length
};
```

**Transfer (on message delivery):**

1. The kernel checks `owner == sender` for each capability in the message (rejects if the sender doesn't hold it).
2. For each, increment `ref_count` and, for a `MEM` capability, map the buffer into the receiver's user page table (this is the zero-copy path, §5). The receiver now holds the capability and can use it.

**Revocation (by the `root_owner`):**

1. `revoke(handle)` → kernel sets `valid = 0`.
2. Unmap the object from **every holder's** address space (remove the PT entries). Because capabilities are passed by value, many tasks may hold copies — the kernel walks the holder list and unmaps from each.
3. Flush the affected tasks' TLBs so the unmap takes effect immediately (otherwise a stale TLB entry would let a holder read freed memory).
4. Clear the holder list, `ref_count = 0`.

After revocation, any holder's access to the buffer faults (the page is unmapped), and the kernel rejects the capability on any further use. Revocation is a **slow path** (page-table updates + TLB flushes) and is intentionally kept off the fast path — it is rare and not part of the round-trip latency budget.

---

## 8. Cycle budget for the round trip (3 GHz)

Assumptions: **common case** — message < 64 bytes, client and server on the same core (co-located; the hard-RT client can be pinned with its server), buffers L1-resident, simple server operation, `call()` fast path.

Per-operation costs (3 GHz core):

| Operation | Cycles |
|---|---|
| `syscall` instruction | ~2 |
| CR3 switch (user↔kernel, incl. TLB flush) | ~30 |
| syscall entry (syscall + CR3 + save + entry code) | ~70 |
| context switch (save/restore + CR3 + ret) | ~150 |
| read 32-B header (L1) | ~5 |
| copy < 64 B (SSE) | ~5 |
| wake a task / block a task | ~20 each |

**Round-trip breakdown:**

| # | Phase | Operation | Cycles |
|---|---|---|---|
| 1 | client | `call()` syscall entry | 70 |
| 2 | kernel | parse header + copy payload to server inbox | 10 |
| 3 | kernel | wake server + block client | 40 |
| 4 | kernel | context switch → server | 150 |
| 5 | server | read message from inbox | 5 |
| 6 | server | process (simple op) | 100 |
| 7 | server | prepare reply | 10 |
| 8 | server | `send()` syscall entry | 70 |
| 9 | kernel | copy reply to client inbox + wake client | 30 |
| 10 | kernel | context switch → client | 150 |
| 11 | client | read reply from inbox (no syscall) | 5 |
| | | **Nominal total** | **~640** |
| | margin: timer interrupt | | +50 |
| | margin: TLB misses (2 switches) | | +100 |
| | margin: scheduling variability | | +100 |
| | | **Budgeted total** | **~890 cycles** |

**890 cycles ≈ 0.30 µs at 3 GHz — well under the 1 µs (3000 cycle) target.** The largest single terms are the two context switches (150 each) and the server's own processing (100, a nominal simple operation). Notes:

- **Server processing is the dominant variable.** The budget assumes a simple server (pass-through / small lookup). A heavier server adds its own cycles 1:1 to the round trip.
- **Cross-core case:** if the client and server are on different cores, add the cross-core cache-line transfer for the inbox counter write (~50–150 cycles). Co-locating the hard-RT client with its server removes this.
- **Large transfer:** the zero-copy path replaces the ~2048-cycle 64 KiB copy with a ~50–100-cycle capability transfer, so the budget actually *improves* for large messages.

The design meets the sub-µs target with roughly a 3× margin, while keeping the capability model intact (capabilities pass by value, are revocable, and never expose raw addresses) and honoring the Meltdown constraint through the separated page tables.
