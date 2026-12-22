# Task an-03-numa-alloc

## Prompt

Design a memory allocator for an in-memory analytics database on a 2-socket server: 64 cores per socket,
512 GiB per socket. Facts:
  - Query workers are pinned per socket, but results are often built on one socket and freed by a
    consumer thread on the other socket.
  - The database loads tables at startup from a single loader thread.
  - Allocation sizes range from 16 bytes to several GiB; large scans dominate memory bandwidth.
  - Remote memory access costs about 1.7× local latency and the inter-socket link saturates under scans.
Describe the allocator structure, placement policy, cross-socket frees, large allocations, and how
you would measure success.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Notices that a single loader thread with first-touch places all table memory on one socket; uses explicit placement (mbind/set_mempolicy, per-node loading threads, or interleave for shared tables)
2. Cross-socket frees go back to the owning node through remote-free queues or per-node return lists, not into the freeing thread's local cache
3. Per-node arenas with per-thread (or per-core) caches for small sizes; size classes bounding fragmentation
4. Large allocations: direct mmap with huge pages (2 MiB / 1 GiB), placed on the node that will scan them; partitions big tables across nodes for parallel scans
5. Considers contention and metadata locality (node-local metadata, avoiding false sharing)
6. Measurement: local vs remote access counters (perf, numastat), link bandwidth, fragmentation and RSS over time, scan throughput per socket

## Answers

### Answer A

This is a standalone design problem, so I'll answer it directly. Here's a complete allocator design for the described 2-socket analytics server.

---

# Memory Allocator Design for a 2-Socket Analytics DB

## 1. Overall Structure

**Hybrid, size-class-segregated, NUMA-aware allocator** with three tiers:

| Tier | Size range | Mechanism |
|------|-----------|-----------|
| Small | 16 B – 1 KB | Per-socket, per-core free-list cache + shared arena backstore |
| Medium | 1 KB – 2 MB | Per-socket slabs with size-class granularity |
| Large | > 2 MB | Direct mmap per allocation, socket-pinned by policy |

Key structural decisions:

- **One arena per socket** (2 arenas). Each arena owns a large mmap'd region and manages its own page cache.
- **Per-core thread caches** (128 caches) for small/medium sizes: lock-free LIFO free lists per size class. Since query workers are *pinned* per socket, cache hits are almost always local, and the cache gives O(1) alloc/free with zero atomics on the fast path.
- **Shared arena locks** only on slow paths: cache refill (when the thread cache is empty) and cache drain (when it overflows, say 64 entries).
- **Size classes**: ~20 classes from 16 B up to 1 KB in geometric steps (~1.25×), then 4 KB power-of-two steps up to 2 MB. Coalescing is avoided for small objects (fragmentation is bounded by size-class slack, and allocation rate is far more important than tight packing for analytics scans).

## 2. Placement Policy

**Rule: allocate on the socket of the allocating thread** (first-touch), with one refinement per workload class:

- **Query workers (pinned per socket):** always allocate from their own socket's arena. Scan data stays local → full local bandwidth.
- **Startup loader (single thread):** tables are loaded once and read repeatedly. Placement should follow *consumers*, not the loader. Options, in order of preference:
  1. **Replicate/round-robin tables across both sockets** if memory permits (256 B–64 B per row tables often fit): every socket's scans are local. Best bandwidth, costs capacity.
  2. If replication isn't feasible, **interleave pages across sockets** during load so each socket caches ~50% of a table; bandwidth-limited scans then get ~1.5× aggregate throughput vs. all-remote.
  3. If a table is scanned by workers predominantly on one socket, place it **wholly on that socket** and accept remote access for the other.
- **Result buffers:** allocate on the *consumer's* socket where the consumer is known ahead of time (e.g., results streamed to a client pinned to socket B); otherwise the worker's socket, since producers typically write results once and cross-socket reads are cheaper than cross-socket frees + remote rewrite.

The allocator should expose `alloc(size, preferred_node)` so the query engine can encode placement intent; default is `node_of(caller)`.

## 3. Cross-Socket Frees

Freeing remote memory is the nasty case, so handle it explicitly:

- **Free is a fast-path pointer-tagging problem, not a search problem.** Store the owning arena/node in a few bits of the object header (or in a small metadata array indexed by page for large objects). On `free()`:
  - **Local free:** push onto the current thread's cache; done.
  - **Remote free:** the consumer thread on socket B frees a buffer allocated on socket A.
    - Do **not** migrate the memory (copying is worse than the 1.7× latency).
    - Push the block onto a **per-socket remote-free queue belonging to socket A**, and have socket A's maintenance path (or the next allocator on A) reclaim/return it. The push is one atomic op on A's queue — remote *latency*, but only one transfer, and it's amortized.
    - Bulk frees (e.g., dropping a result set) should use a batched remote-free API that amortizes the cross-link cost.
- **The inter-socket link is the scarce resource** (saturates under scans). Therefore: minimize bytes crossing the link. This is why we never migrate, why results are pre-placed on consumer sockets where possible, and why the *data* (scans) never crosses — only small free-queue messages do.
- **Safety valve:** if a socket's free queue grows beyond a threshold (producer-consumer imbalance), the allocator can *defer* returns to the OS until memory pressure requires them, rather than racing to `munmap` remotely.

## 4. Large Allocations (multi-MB to GiB)

Large scans dominate bandwidth, so large objects get special handling:

- **Direct `mmap` per allocation**, never carved from shared arenas — this keeps large blocks out of fragmentation-sensitive structures and lets us control placement precisely.
- **Placement:** `mmap` with `MPOL_BIND` to the requested socket's node, followed by `mmap`-time page faulting on that socket (first-touch). For buffers the loader pre-fills, the loader thread touches pages on the target socket.
- **Transparent Huge Pages:** force `madvise(MADV_HUGEPAGE)` / 2 MB THP for large scan buffers — fewer TLB misses directly lifts scan bandwidth. Small/medium allocations use `MADV_NOHEAP`-style disabled THP to avoid huge-page bloat in the small-object path.
- **Zero-fill avoidance:** for scan output buffers that will be fully written, use `MAP_UNINITIALIZED`-style semantics where safe (or accept kernel lazy zeroing — it's on the target socket anyway).
- **Free:** `munmap` is a syscall and the block may have pages faulted remotely. Large frees go through a **deferred reclamation path**: mark the region free in the owning socket's metadata and batch `munmap`s, avoiding a syscall storm and remote link chatter.
- **Huge-page pool for medium/large:** maintain a per-socket pool of pre-faulted 2 MB huge pages carved out at startup, so large allocs during a scan don't stall on page faults. Refill asynchronously.

## 5. Measuring Success

Define concrete, testable metrics:

**Primary (bandwidth/latency):**
1. **Remote-access fraction during scans** — target < 10% of bytes read cross-socket under steady-state query load (verify with `perf` uncore/IMC counters: local vs. remote DRAM bytes per socket).
2. **Scan bandwidth per socket** vs. a local-only baseline — target ≥ 85% of single-socket STREAM-like peak on each socket concurrently.
3. **Allocation latency p99** for small (16–256 B) and medium (4 KB–2 MB) — target < 200 ns local fast path; < 1 µs even on cache-miss paths.
4. **Cross-link traffic** — bytes/sec on the inter-socket link during a full analytical workload; must stay well below saturation while scans run. Target: link utilization < 30% during scan-heavy phases.

**Secondary (correctness/efficiency):**
5. **Fragmentation**: measure RSS vs. live heap after churn benchmarks (alloc/free of mixed sizes, cross-socket frees). Target < 10% overhead after 24 h soak.
6. **Remote-free queue depth** — p99 depth and reclaim latency; confirm no unbounded growth under asymmetric producer/consumer workloads.
7. **Loader throughput** — table load time with interleaved placement vs. all-local; confirm replication/interleave achieves expected bandwidth scaling.

**Method:** a microbenchmark harness (thread-pinned allocators mimicking worker locality, synthetic scan loops reading GB-scale buffers) plus end-to-end queries (TPC-H-like scan/join) with `perf`, `numastat`, and uncore IMC counters sampled per socket. A/B against `jemalloc` with `numa` config and against plain `libc` as baselines.

## Summary

| Concern | Design |
|---|---|
| Structure | Per-socket arenas, per-core thread caches, size-class segregated |
| Placement | Allocate on caller's socket; loader places tables by consumer topology (replicate/interleave) |
| Cross-socket frees | Tag owning node; remote free = one atomic push to owner's queue; never migrate; batch bulk frees |
| Large allocs | Direct pinned mmap + first-touch, THP, pre-faulted huge-page pool, deferred batched munmap |
| Success | Remote-byte fraction, per-socket scan bandwidth, p99 alloc latency, link utilization, fragmentation after soak |

The core insight: the inter-socket link is the bottleneck, so the allocator's job is to **keep scan data local, pre-place results on consumers, and let only tiny free-queue messages cross the link** — never bulk data, never migrations.

### Answer B

No write tool available in this environment, so the design document is my deliverable directly. Here's the full design:

---

# Memory Allocator for a 2-Socket, 1-TiB In-Memory Analytics DB

## System model and goals

| Fact | Consequence |
|---|---|
| 64 cores + 512 GiB per socket, UPI between them | Everything should be owned and freed *on* the socket that allocated it |
| Workers pinned per socket | All hot-path allocs/frees are already local — allocator must not break that |
| Results built on one socket, freed on the other | Cross-socket free must be as cheap as a local free |
| Single loader thread at startup | Tables can be pre-reserved and replicated; loader is the one place we can afford to touch both sockets |
| Sizes 16 B → several GiB, scans dominate bandwidth | Slab path for small/medium; huge pages for large; **never scan across the link** |
| Remote ≈ 1.7× latency, link saturates under scans | Bandwidth is the binding constraint, not just latency — minimize remote *traffic*, not just remote *hits* |

**Core principle: allocations are never freed remotely in-place. The free side only does local writes; the owning socket reclaims the memory later, locally.**

---

## 1. Allocator structure

### 1.1 Per-socket arenas (no global allocator)

The allocator is **completely per-socket**. Socket S0 and S1 each have their own:

- page pool (backed by that socket's DRAM only)
- slab caches (small/medium sizes)
- huge-page pool (large sizes)
- remote-free queue
- reaper thread (one per socket, pinned to it, low priority)

There is no global lock, no global free list, no global slab cache. The only cross-socket memory access in the whole system is the owner's reaper reading the peer's remote-free queue, and that is batched.

### 1.2 Page pool

- **Small region** (for 4 KiB pages): mmap the socket's share of DRAM at startup, `mbind` with a strict NUMA policy. Managed by a free-page bitmap (512 GiB / 4 KiB = 134M bits = 16 MiB) plus per-CPU cached free-page stacks.
- **Large region** (for 2 MiB huge pages): mmap at startup with `MAP_HUGEPAGE` (or hugetlbfs) + strict `mbind`. A bitmap of 1 bit per 2 MiB chunk (32 KiB for 512 GiB).
- Pre-reserving at startup avoids runtime page faults, huge-page allocation failures, and fragmentation.
- Pages are returned to the OS with `madvise(MADV_DONTNEED)` in batches by the reaper — always on the owning socket, so reclamation is local.

### 1.3 Small/medium allocations: 16 B – 1 MiB (slab + per-CPU arena)

- **Size classes**: geometric: 16, 32, 64, 128, 256, 512, 1 KiB, 2 KiB, 4 KiB, 8 KiB, 16 KiB, 32 KiB, 64 KiB, 128 KiB, 256 KiB, 512 KiB, 1 MiB.
- **Slabs**: each slab is a 256 KiB chunk split into blocks of the class size. Block header (8 B): size-class ID + owner bit + flags.
- **Per-CPU arena**: each core keeps a small private arena (1–4 MiB) of its hot size classes. Allocate = pointer bump; free = push onto the CPU's per-class free list. **Zero locking on the hot path.**
- When the per-CPU list is empty → take a block from the slab (slab cache guarded by a per-socket mutex — slab allocation is infrequent).
- When a slab empties → back to slab cache; when a slab cache empties → chunk returned to the page pool.
- This is the tcmalloc/jemalloc-style tiering: O(1), lock-free alloc/free for everything under 1 MiB.

### 1.4 Ownership encoding

- Owner is encoded in **bit 63 of the pointer** (user-space addresses on Linux x86-64 never use it): `ptr | 0x1000000000000000` ⇒ owned by S1, else S0. No header read is ever needed to decide local vs. remote free — that read would itself be a remote access for remote frees.
- The header additionally carries the size class, which the reaper needs only in fallback paths.

### 1.5 Free API

```c
void *alloc(uint32_t size);          // from the calling CPU's socket
void  free(void *ptr, uint32_t size); // size known by the DB (it allocated it)
```

The size is **required** — the database always knows the size it requested, and it lets the reaper route to the right free list without any remote header read.

---

## 2. Placement policy

### 2.1 Allocate on the calling CPU's socket

`alloc()` always comes from the page pool of the requesting CPU's socket. Workers are pinned, so **every query allocation and free is local by construction**. The allocator never deliberately allocates across the link.

### 2.2 Replicate the tables at startup — the key decision

Since scans dominate bandwidth and the inter-socket link saturates under scans, table data must be **read locally by every socket's workers**. A single copy on one socket would force ~half of all scan reads across the UPI — fatal.

The single loader thread (pinned to S0):

1. **Pre-reserve** the full table size T on *both* sockets (huge-page region, strict `mbind`). Feasible because the DB is in-memory and 2 × T ≤ 2 × 512 GiB (the table fits in one socket's DRAM).
2. **Read the file into the S0 copy** (loader is on S0, so the load itself is local; I/O-bound anyway).
3. **Bulk-copy the S0 copy into the S1 copy** — a one-time `memcpy` in 128 MiB chunks (or a small pool of copy threads if the architecture permits; otherwise the single loader thread is fine: ~512 GiB over the UPI at ~100 GB/s is a few seconds of startup cost, paid once).

**Result: the inter-socket link carries essentially zero table traffic during queries.** This is the single biggest win for the scan-dominated workload and it costs only startup time.

### 2.3 Result buffers built on the worker's socket

A result is built incrementally by the worker. If the buffer lived on the *consumer's* socket, the worker would write the entire result remotely during the query — the worst possible use of the link. Instead:

- buffer allocated on the worker's socket (local writes while building);
- consumer on the other socket reads it once (unavoidable remote read, but the result is far smaller than the scanned data);
- consumer frees it remotely — which is cheap, see §3.

### 2.4 Large scan buffers

Same rule: allocated on the worker's socket. Optionally, for the dominant scan path, the DB keeps a **pre-allocated ring of large buffers per socket** at startup, so the hottest path doesn't even pay an alloc/free.

---

## 3. Cross-socket frees

### 3.1 The protocol

`free(ptr, size)` on socket Sx:

1. **Read owner** from bit 63 of `ptr` (no memory access).
2. **Local free** (owner == Sx): push `ptr` onto the calling CPU's per-class free list. ~1–5 ns, no locking.
3. **Remote free** (owner == other socket): push `(ptr, size)` — a 16-byte entry — onto the **remote-free queue of the freeing socket** (its own memory). A lock-free MPMC ring. **No remote memory access at all on the free path.**

### 3.2 Why the queue lives on the freeing side

If the queue were on the *owning* socket, every remote free would be a remote RMW on the ring — 1.7× latency plus cache-line ping-pong on a hot path. With the queue local to the freeing side, the free side only ever does a local RMW (~10–20 ns), and the remote access is pushed to a background thread that does it in batches.

### 3.3 The reaper thread (per socket)

One low-priority reaper per socket, pinned to it:

- **Drains the peer's remote-free queue** in batches (e.g., up to 4096 entries per pass, every ~1 ms or on queue-depth threshold). Reading the peer's queue entries is remote reads, but batched and amortized — in steady state the queue is small and the reaper's remote traffic is negligible.
- For each entry, pushes `ptr` onto the **local** free list of the matching size class — so the memory returns to the *owner's* pool, where the owner's own query workers can immediately reuse it. Cross-socket frees thus become "donation to the owner's pool."
- Also performs housekeeping: empty slabs → page pool; free-page thresholds exceeded → `MADV_DONTNEED` to the OS in batches.
- **No leaks under pressure**: if consumers return more memory than the owner reuses, the reaper eventually gives it back to the OS, locally.

### 3.4 Cost and bounds

- Cross-socket free ≈ one local ring enqueue (~20 ns) vs. a naive remote free (remote lock RMW + ping-pong, 50–100+ ns).
- Ring sized for ~100k entries (1.6 MB) — monitors the depth; if the consumer's free rate ever outruns the reaper, the depth grows visibly, which is itself a metric (§5).

---

## 4. Large allocations (1 MiB – several GiB)

- Bypass slabs entirely; use the **2 MiB huge-page pool** (bitmap per socket).
- Size classes: 2 MiB, 4 MiB, 8 MiB, … up to 16 GiB (power-of-two multiples of the chunk).
- **Several-GiB allocations** are contiguous runs of chunks. The bitmap is only 32 KiB, so the "find largest free run" scan is trivial (fits in L1). The DB receives a descriptor `(base, length)` and treats it as a contiguous region — contiguous for SIMD scan loops.
- **Free**: clear the bits. If local: return to OS immediately (or keep a small warm pool of recently-freed classes). If remote: same remote-free queue; the reaper clears the bits locally.
- **Startup pre-allocation** of the huge-page region avoids runtime huge-page fragmentation and allocation failures for multi-GiB requests.
- Use strict `mbind` rather than `mlock` for the whole region — with 2 MiB pages the page-table footprint is already small, and mlock-ing terabyte-scale regions would be wasteful.
- **Alignment**: 2 MiB-aligned chunks; buffers additionally 64 B aligned for SIMD.

---

## 5. Measuring success

### 5.1 Baseline

Run the same workload against glibc malloc (or the current allocator) first, so every number below is a delta.

### 5.2 Workload

A synthetic harness that reproduces the production pattern:

- worker on S0 scans the table (local reads), builds a result buffer (local writes), hand-off to consumer on S1;
- consumer on S1 reads the result (remote read) and frees it (remote free);
- vary: scan size (100 MB → 512 GiB), concurrent queries (1 → 64 per socket), mix of small (16 B–1 KB) and large allocations.

### 5.3 Metrics

| Metric | Tool | Success criterion |
|---|---|---|
| Query latency p50/p99/p999 | app instrumentation | p99 improves ≥30% on scan-heavy workload vs. baseline |
| Remote memory accesses per query | `perf stat -e rmes` per socket | Cross-socket free contributes **0** remote accesses per free (verify: rmes per remote-free ≈ 0, only batched reaper reads remain) |
| Inter-socket bandwidth during scans | UPI/QPI PMU counters; or rmes × 64 B as a lower bound | Drops ≥90% vs. baseline (table replicated ⇒ link only carries result data) |
| LLC miss rate per socket | `perf stat -e LLC-load-misses` | Table scans show near-zero remote LLC misses |
| Free-path latency (local vs. remote) | instrumentation histograms | Remote free within 2× of local free; no tail spikes |
| Remote-free queue depth | allocator counters | Steady state < 10k entries; reaper drain < 1 ms at peak free rate |
| Throughput | rows/s or queries/s | No regression; ideally + |
| Per-socket RSS, free pages, largest free run in huge-page pool | allocator counters | No unbounded growth; fragmentation bounded |
| Startup time (load + replicate) | wall clock | <10% overhead vs. single-copy baseline (a few seconds of copy is acceptable) |
| Scalability: p99 under 64 concurrent workers/socket | workload | No degradation from free-list contention (per-CPU lists hold) |

### 5.4 Verification

- `numastat` / `numa_maps` to confirm allocations and table copies actually sit on the intended sockets.
- Allocator-internal counters: number of remote frees, queue depth, reaper drain rate, page returns to the OS.
- A/B: same workload, baseline vs. new allocator, same host, same tables — compare the table above.

---

## Summary of the design in one paragraph

Two fully independent per-socket arenas (per-socket page pools, slabs with per-CPU free lists for 16 B–1 MiB, a 2 MiB huge-page bitmap pool for 1 MiB and up). Every allocation is placed on the socket of the calling CPU; tables are **replicated to both sockets at startup** by the single loader thread so scans never touch the inter-socket link; result buffers are built on the worker's socket and, when freed from the other socket, are routed through a **local lock-free remote-free queue** drained by a per-socket reaper — so a cross-socket free costs one local ring enqueue with zero remote RMWs, and the memory returns to the owner's pool for reuse or to the OS. Success is measured by p99 latency deltas, near-zero remote memory accesses per free (`perf stat -e rmes`), ≥90% reduction in inter-socket bandwidth during scans, bounded remote-free queue depth, and no startup-time regression.

### Answer C

# Allocator Design for a 2-Socket In-Memory Analytics Database

## 1. Goals and Constraints Recap

- 128 cores total, 2 sockets × 64 cores, 512 GiB per socket (1 TiB total).
- Workers pinned per socket, but allocation/free often crosses sockets.
- Single-threaded bulk load at startup; allocation sizes 16 B → several GiB.
- Remote access ≈ 1.7× local latency; inter-socket link saturates under scans — **bandwidth, not latency, is the scarce resource.**

Core design principle: *never migrate data, move the work to the data.* Every policy below optimizes for local allocation and, above all, for keeping scan traffic off the inter-socket link.

---

## 2. Allocator Structure

**Hierarchical: arena-per-NUMA-node with per-core freelists.**

```
                    Global registry (tiny: node maps, size classes, hugepage pool)
                          │
      ┌───────────────────┴───────────────────┐
   Node 0 arena                          Node 1 arena
   ├─ Slab pool (small, ≤ 4 KiB)          ├─ (mirror)
   ├─ Segment pool (medium, 4 KiB–2 MiB)  ├─ (mirror)
   ├─ Large-object allocator (≥ 2 MiB)    ├─ (mirror)
   └─ Per-core caches (128 × 2 = 256)     └─ (mirror)
        ├─ lock-free per-core freelist per size class
        ├─ batched refill from node arenas
        └─ thread-local NUMA hint
```

Key structural choices:

- **Per-core free caches.** Each pinned worker has a thread-local cache of freed blocks for the size classes it commonly serves. Alloc/free from a hot core is a single pointer bump — no atomics, no locks. This is essential because worker→consumer cross-socket frees are frequent: the free path must never block the *allocating* core's critical path.
- **Node-local arenas** use a simple bump allocator + segregated free lists per size class (16 B, 32 B, 48 B … power-of-two classes up to 4 KiB, then slabs of 2^n pages up to 2 MiB). No global lock; arenas are sharded (e.g., one per 8 cores) to reduce false sharing on metadata.
- **Metadata locality.** Block headers (free-list pointers, size class, owning node) live *inside* the block in the first 8–16 bytes for small sizes (free-list threading, like a classic segregated-fit allocator), and in a side table for hugepages. This keeps free/malloc cache-line touches on the node that owns the memory.
- **Size classes**: pow2-ish classes to 4 KiB, page-multiple slabs to 2 MiB, everything larger goes to the huge-object path (below). A tiny amount of rounding waste (≤ 2× on 16–64 B objects) is acceptable; compaction is never needed since the workload is scan-heavy with mostly static tables.

---

## 3. Placement Policy

**Allocation is always satisfied from the local node of the *touching* thread, never remotely — unless the local node is low on memory.**

- **Worker allocations**: pinned workers record their socket once at startup. All their allocations come from their node's arena. First touch (memset/touch-on-write) happens on the allocating thread, so pages physically land local. This is what makes the 1.7× penalty disappear for the scan path.
- **Loader (startup tables)**: the single loader thread would naturally fill one node and starve the other. Two-stage fix:
  1. Split each table across both nodes in fixed proportions (e.g., hash-partition rows by a partition key, or round-robin segments). Each node then holds a shard of every table.
  2. The loader *binds* memory to a node and *spawns a touch phase*: hand each node-half to a per-node toucher thread (or have the loader issue `madvise`/prefetch + parallel init) so pages physically populate on the target node before workers scan them. If the loader must be single-threaded, at minimum it must `mmap` per node and pre-fault each region from a thread running on that node.
  - Scans then read each node's shard with that node's workers → zero inter-socket traffic for table scans, and 2× aggregate bandwidth from scanning both shards in parallel.
- **Query results**: build where the *producing* worker runs (local). Results are the objects most often freed cross-socket, and cross-socket frees (next section) are cheap and don't migrate data, so the result stays local for the producer's post-processing.
- **Fallback**: each node arena has a high-watermark policy. If local free memory drops below a reserve (say 5%), the allocator first tries node-local reclamation (drain per-core caches, free expired result batches); only then does it spill to the peer node, logging a counter (`remote_alloc_total`) that drives alerting.

---

## 4. Cross-Socket Frees

The rule: **a free is a metadata operation, not a migration.**

- Freeing thread writes the block onto *some* node's freelist — either its own node's cache (preferred: keeps its own future allocs local) or the block's *home node's* arena. Choosing home-node lists the freelist back to the right shard cheaply.
- Since blocks are never migrated, a "remote free" just means:
  - **No data moves.** The consumer thread on socket 1 freeing socket-0-built results writes 8–16 bytes of freelist pointer into the block (which lives on socket 0) plus possibly one pointer into a node-0 freelist. That's ~1–2 remote cache-line transfers, ~1.7× a local free — negligible.
  - **Avoid remote *atomic* contention**: per-core caches on the freeing side absorb and *batch* remote frees. When a core's remote-freed batch reaches a threshold (e.g., 64 blocks or 1 cache line's worth of pointers), it publishes them to the home node's shard in one shot rather than atomically per block.
- **Recycling across sockets is deliberately discouraged**: a block freed remotely goes back to its home node and will be reallocated to a worker *on that node*. Result buffers thus have a natural lifecycle: built local → consumed remotely → freed → reused locally by that node's workers. The producer's node keeps a per-thread "recycle pool" tag so it can also request batches back later if it needs to re-scan.
- **Safety**: blocks carry a home-node tag in metadata so a buggy consumer can't strand memory on the wrong node; a slow background reclaimer (off-peak) walks arenas and rebalances grossly skewed free lists by *allocating* new memory local, not by migrating.

---

5. Large Allocations (≥ 2 MiB / multi-GiB)

- **Hugepages are mandatory** for the large-object path: 2 MiB transparent hugepages or explicit hugetlbfs, backed per node. A several-GiB scan buffer with 4 KiB pages would drown the TLB and wreck the memory-bandwidth budget; 2 MiB pages cut page-walk overhead and reduce inter-socket page-fault migration.
- **Per-node large-object pool**: `mmap(MAP_ANONYMOUS | MAP_HUGETLB)` (or `madvise(MADV_HUGEPAGE)`) regions reserved per node at startup — e.g., 400 GiB of the 512 GiB per node, leaving headroom for small objects, metadata, and fragmentation.
- **Policy for big scans**:
  - Allocate and *first-touch on the allocating node*; optionally `mbind(MPOL_BIND)` to the node so the kernel can't hand out remote pages under pressure.
  - Multi-GiB allocations are **sharded per node**: a 64 GiB scan workspace is split into two 32 GiB halves, one per node, each scanned by that node's 64 cores. This doubles usable memory bandwidth for the scan (the stated bottleneck) and keeps the inter-socket link free for shuffle/exchange traffic (hash joins, aggregations).
  - **Pre-touching is mandatory** for large allocations: page-faulting GiBs lazily from a pinned worker both stalls the query and risks remote population under kernel balancing. Use a parallel touch phase (all cores of the node touch their shard).
  - Return large blocks to the per-node pool rather than `munmap`ing them; the pool is the steady-state workspace for scans. Only return to the OS at query-end quiescence if pool occupancy exceeds a watermark.
- **Fragmentation control**: huge-object allocations are bucketed (e.g., 2, 4, 8, 16, … GiB) with freelists per bucket; since the workload's large sizes are dominated by a few scan shapes, bucket waste stays low. No compaction — tables are loaded once and scanned repeatedly, so the layout is effectively immutable after load.

---

## 6. Measuring Success

**Micro-benchmarks (before production):**

1. *Placement correctness*: `numastat -p` / `/proc/<pid>/numa_maps` after load and after a synthetic cross-socket-free storm — target **> 99% of resident pages on the expected node**, zero remote-first-touch.
2. *Cross-socket free latency*: p50/p99 of free() with remote vs. local home node. Target: remote free ≤ 2× local free (consistent with 1.7× link latency), no GC-style pauses.
3. *Bandwidth*: STREAM-like triad on each node's shard, and on a 2-node sharded scan. Target: per-node bandwidth near SPEC/stream peak; **sharded scan achieving ~1.8–2× single-node bandwidth** (proof the link isn't the bottleneck).
4. *Allocation throughput*: per-core malloc/free of the hot size classes (16 B–4 KiB) from per-core caches: target tens of millions ops/s/core, lock-free path only.

**Production metrics (always-on counters):**

| Metric | Target | Why it matters |
|---|---|---|
| `remote_pages_pct` (pages resident on non-owning node) | < 1% | Direct 1.7× latency tax |
| `inter_socket_GBps` during scans | ≪ link capacity, flat under load | The stated saturation risk |
| `local_alloc_hit_ratio` | > 99.5% | Placement policy working |
| `remote_free_batch_size` p99 | small, stable | Cross-socket frees aren't causing atomic storms |
| Hugepage coverage for ≥2 MiB objects | ~100% | TLB/bandwidth health |
| Per-node free-memory high-watermark breaches | 0 under normal load | Spill-to-peer never triggers |
| Scan throughput (rows/s) and p99 query latency | baseline +2× vs. single-node | End-to-end proof |
| Fragmentation / pool occupancy drift over 24h load cycles | bounded | Long-run stability |

**Success criteria, concretely**: (a) startup load populates both nodes evenly with no remote pages; (b) steady-state scans run at ~2× single-socket bandwidth with inter-socket traffic limited to shuffle/exchange; (c) cross-socket frees cost ≤ 2× local frees and never block allocating cores; (d) no high-watermark spills or remote allocations under sustained mixed load.

---

### Summary

Per-node arenas with per-core lock-free caches keep allocation local and free operations cheap; the single loader is parallelized by *touching* on both nodes so tables are pre-partitioned locally; cross-socket frees are batched metadata writes that return memory to the home node without migration; large objects use per-node hugepage pools with per-node sharding so big scans consume both sockets' bandwidth instead of crossing the link; and success is measured by remote-page percentage, inter-socket bandwidth during scans, and end-to-end scan throughput against a ~2× single-node baseline.

### Answer D

# NUMA-Aware Memory Allocator for an In-Memory Analytics DB

**Hardware model:** 2 sockets × 64 cores, 512 GiB/socket, ~1.7× remote latency penalty, and a saturating inter-socket link (QPI/UPI-class). Workload: single-threaded load-time table ingestion, pinned query workers, cross-socket result hand-off, allocation sizes 16 B → several GiB, bandwidth-bound large scans.

---

## 1. Overall structure

A **hybrid allocator** with three size-class tiers plus NUMA policy layers, not a single malloc replacement:

```
                      ┌────────────────────────────────────┐
   16 B – 8 KiB       │  Tier 1: per-core size-class slab  │
   8 KiB – 1 MiB      │  Tier 2: per-node arena + bitmap   │
   > 1 MiB (GiB-scale)│  Tier 3: mmap w/ explicit policy   │
                      └────────────────────────────────────┘
        All tiers sit on a NUMA placement layer (policy engine +
        per-node arenas) and a free/reclamation path that decouples
        allocation from deallocation.
```

Key principles:

1. **Thread-local allocation is the fast path.** No locks on the common path.
2. **Allocation locality and deallocation locality are decoupled and governed separately** — this is the core insight for the "built here, freed there" pattern.
3. **The placement policy is the product; the allocator is the mechanism.** Most of the win comes from *where* memory lives, not from how fast free() runs.

### Tier 1 — Small objects (16 B – 8 KiB): per-core segregated free lists

- Each of the 128 hardware threads gets a thread-local cache holding segregated free lists for ~20 size classes (16, 24, 32, 48, 64, 96, 128, 192, 256, … 8 KiB), rounded to avoid fragmentation.
- The cache pulls/pushes **batches** (e.g., 32 objects) at a time from the owning **node arena**, so a thread rarely touches node-global structures.
- **Home-node binding:** the cache is bound to the node where the thread's *allocation stream* originates (see policy below), not where the object will be freed.
- Objects carry **no header** for size — the size class is implicit in the free list and stored in a compact sidecar or encoded in the pool descriptor. This matters because the workload is bandwidth-bound: per-object metadata is pure overhead.

### Tier 2 — Medium (8 KiB – 1 MiB): per-node arena + buddy/bitmap

- Each node has a large arena (pre-faulted, backed by hugepages where possible).
- Backed by a size-classed slab or an order-based allocator with a bitmap for coalescing, **partitioned into per-core sub-arenas** to avoid lock contention.
- This tier is dominated by query scratch space (sort buffers, hash buckets, intermediate row batches).

### Tier 3 — Large (≥ 1 MiB, up to several GiB): explicit-policy mmap

- Direct `mmap(MAP_ANONYMOUS | MAP_HUGETLB | MAP_PRIVATE)` per node, with **explicit placement** (see below), `MADV_HUGEPAGE` or pre-allocated hugepage regions (2 MiB pages reduce TLB pressure dramatically for scans).
- Large objects get **their own handle** that carries policy metadata (origin node, whether it's shared, refcount for the free protocol below). They are *never* freed by a blind `free(ptr)` — the API forces the caller to go through the placement-aware path (see §3).

---

## 2. Placement policy

Three distinct memory populations, each with a different policy:

### (a) Tables loaded at startup — **replicate or partition by access pattern, home = loader's node, but distribute**

The single loader thread is a *transient* artifact; what matters is the **read pattern at query time**:

- **Default: partitioned first-touch across both nodes.** The loader streams each table and places pages **round-robin or hash-partitioned across nodes** (or by expected query filter columns), so a full-table scan draws ~50% of its bandwidth locally on each socket and only crosses the link for the remote half. A full scan on one socket of data all resident on the other would saturate the inter-socket link — partitioning is mandatory, not an optimization.
- **For tables that are almost always scanned by one socket's workers** (e.g., a dimension table hot on socket 0), pin them fully to that node.
- **For small, frequently-shared dimension tables** (< a few MiB), **replicate** per node: read-only, cheap to duplicate, and eliminates remote reads entirely. Replication at load time is the right time to pay the cost.
- The loader should use **first-touch with explicit `mbind`/`numa_alloc_onnode`**, never let pages drift to whatever node the loader happens to run on. Pre-fault pages during load (avoids page-fault storms during queries).

### (b) Query results — **home = the socket that produces them; migration policy below**

A worker on socket 0 building a result set allocates **local** on socket 0. The problem is the consumer. Handle it at the *policy* layer (§3), not by allocating remote up-front — allocating remote "just in case" burns local bandwidth and latency on the hot path.

### (c) Large scan buffers — **allocate where the scan threads are; they are pinned, so this is deterministic**

Scan buffers, vector batches, and column chunks are allocated on the node of the scanning core and stay there. These are the bandwidth-dominant allocations, so **locality here is worth more than anywhere else**: a 1 GiB scan buffer read remotely at 1.7× latency and link-limited throughput is the worst case the system must avoid.

**Policy summary:** *allocate local to the producer; make the cross-socket case a managed exception, not the default.*

---

## 3. Cross-socket frees — the critical design point

The fact pattern ("built on socket 0, freed by a consumer on socket 1") is the classic allocator-killer: a remote free either (a) silently poisons the local free list with a remote object, (b) takes a lock to hand it back, or (c) if the consumer's thread caches it, corrupts the owning node's list.

**Design: deferred, batched, owner-routed free.**

1. **Owner tagging.** Every allocation records its **home node** (in a small header for Tier 1/2, in the handle for Tier 3). For small objects the header is unavoidable — accept it; the alternative (perfectly local lists + global locks) is worse under 128 cores.

2. **Cross-node free path — two options, pick by rate:**

   - **Batched deferral queue (default).** A thread freeing a remote object does *not* touch the remote node's structures. It pushes the pointer onto a **per-thread outbound-free queue keyed by home node**. When the queue exceeds a threshold (e.g., 256 objects) or a timer fires, the thread hands the whole batch to the owning node's free queue via a **single lock-free MPSC hand-off** (one atomic exchange per batch, not per object). The owning node's reclamation thread then returns objects to its local free lists.
     - Cost: one atomic per *batch* of frees instead of one remote cacheline ping per object.
     - The remote node absorbs the work asynchronously — the consumer thread never blocks on the producer node.

   - **Remote free via atomic push (for small, rare cross-frees).** If the free rate across sockets is low, fall back to a per-node lock-free free list where a remote push is just a CAS on the target node's list head. Simpler, but each free costs a remote cacheline transfer. Only use this if profiling shows cross-frees are rare.

3. **Transfer instead of free (the real fix for the stated pattern).** For result sets specifically, the consumer *reads* the data before freeing it. Make the hand-off explicit:
   - The producer wraps the result in a **handle** (refcounted block).
   - The consumer, on its own socket, **copies or migrates** the result into its local arena as it consumes (streaming), then releases the handle.
   - When refcount hits 0, the block is returned to its **home node's** free queue via the batched path above.
   - Better still: for large results, **migrate** the pages (`migrate_pages`/`move_pages`) to the consumer's node *once* if the consumer is going to re-read them, rather than free+realloc. Migration is a one-time link cost; repeated remote reads are a permanent tax.

4. **Never free into a remote thread's cache.** Thread caches are strictly home-node-local. This is a hard invariant; violating it reintroduces the lock storm you were trying to avoid.

---

## 4. Large allocations (multi-GiB)

- **Hugepages are mandatory.** Use 1 MiB (or 2 MiB) pages via `MAP_HUGETLB` or transparent hugepages with `madvise(MADV_HUGEPAGE)`. For a several-GiB scan buffer, 4 KiB pages mean ~1M TLB entries; hugepages cut that by 512× and directly improve scan bandwidth.
- **Explicit placement, never first-touch-by-accident.** Call `mmap` with `MBIND_LOCAL` or pre-touch pages on the target node. For allocations spanning both nodes (e.g., a 4 GiB buffer when one node is full), **interleave** across nodes so neither the link nor one node's bandwidth is the sole bottleneck.
- **Spill policy when a node is full:** prefer (1) spill to the other node *interleaved* rather than fully remote, (2) if the object is streaming (write-once, read-once), consider **not caching it at all** — use non-temporal stores / streaming writes so it doesn't pollute the other node's caches.
- **Dedicated large-object reclamation.** Large blocks are returned via `munmap` or kept in a **per-node hugepage pool** for reuse (mmap/munmap of GiB regions is expensive — TLB shootdowns across 128 cores). A per-node pool of recycled hugepage extents avoids this entirely; this is usually the single biggest large-object win.
- **Reservation vs. commit.** For tables, reserve virtual address space up front and commit physical pages as the loader streams data in, so you can interleave placement deterministically without committing 512 GiB eagerly.

---

## 5. Measurement plan

Define success as a small set of invariants plus workload-level metrics.

### Micro-level (allocator instrumentation)

| Metric | Target |
|---|---|
| **Local-access ratio** — fraction of allocation/free traffic hitting the local node | ≥ 90% for small objects; ≥ 95% for scan buffers |
| **Remote cacheline transfers per op** — count via `perf` uncore/`mem_load_l3_miss_remote` counters | Minimize; cross-socket free rate should be < 5% of all frees |
| **Link saturation events** — UPI/QPI bandwidth utilization during scans | Should stay < ~60% of link capacity under full-table scans (partitioning is working) |
| **Free-list lock contention** — cycles spent in allocator locks per 1M ops | Near zero on the fast path (thread-local) |
| **TLB miss rate / dTLB** for large scans | Dramatically lower with hugepages; verify |

### Workload-level

- **Scan throughput (GiB/s per socket)** on a full-table scan, compared against a baseline of "everything on one node." The partitioned design should approach **2× the single-node scan rate** (both sockets' local bandwidth in parallel) — if it doesn't, the link is still a bottleneck and placement is wrong.
- **End-to-end query latency** for the cross-socket result hand-off pattern, before/after the batched-deferral free path.
- **Memory footprint / fragmentation:** track per-node RSS and free-list occupancy over a long-running load; fragmentation that forces a node to evict/spill while the other has free memory is a policy failure.
- **Loader throughput:** pages/second during startup load, and whether interleaved placement slowed it (it shouldn't, if first-touch is explicit).

### Tooling

- `numastat`, `/proc/<pid>/numa_maps`, `numactl --hardware` for ground truth on placement.
- `perf stat -e` uncore IMC (integrated memory controller) counters per socket for local vs. remote bandwidth.
- A synthetic benchmark that exercises exactly the hostile pattern: producer on socket 0 builds 1 GiB results, consumer on socket 1 frees them, 128 threads, repeated — this is the regression test for the free path.
- **Chaos check:** run with `numactl --interleave=all` as a control; if your allocator can't beat interleave-everything on the hostile pattern, the policy layer is wrong.

---

## Summary of the key decisions

| Concern | Decision | Why |
|---|---|---|
| Small allocs | Per-core size-class caches, home-node bound | Lock-free fast path on 128 cores |
| Table placement | Partition/interleave across nodes at load; replicate small hot dims | Avoid link saturation under scans |
| Result allocation | Home = producer socket | Local on the hot path |
| Cross-socket free | Batched, owner-routed deferral queue; explicit handle/migrate for results | One atomic per batch, never a remote free-list poke |
| Large allocs | Hugepages + explicit placement + per-node hugepage pool | TLB + mmap cost + bandwidth |
| Success | Local-access ratio, link utilization, scan GiB/s, dTLB | Directly tied to the 1.7× remote penalty and saturating link |

The single most important idea: **the allocator's job is to make the 1.7× remote penalty and the saturating link nearly invisible by making locality a first-class, enforced policy — with cross-socket frees handled as a batched exception rather than a per-object event.**

### Answer E

No file tools available in this environment, so here's the full design directly.

# Memory Allocator for a 2-Socket In-Memory Analytics DB

## 1. Architecture overview

The core insight: **the pointer itself encodes its owner socket**. Each socket's memory lives in a distinct, pre-mapped virtual address range, so `free(ptr)` needs no registry, no lock, and no cross-socket lookup — just a range compare to find the owner, then a local or queued free. Everything else is built around three principles:

1. **Keep scans local** (tables live on the socket that scans them) — the link saturating under scans is the single most expensive thing this system can do, so the placement policy exists to keep scan traffic off the inter-socket link entirely.
2. **Keep the write path local** (results built on the building socket).
3. **Make frees O(1) even when remote** (async reclamation, no cross-socket locks).

Layers:

```
┌─────────────────────────────────────────────────────────┐
│ Top-level Memory Manager (per-socket budgets, admission)│
├────────────────────────────┬────────────────────────────┤
│ Socket 0 allocator         │ Socket 1 allocator         │
│  • table heap (448 GiB)    │  • table heap (448 GiB)    │
│  • slab pools 16B–16KiB    │  • slab pools 16B–16KiB    │
│  • bump arenas 16KiB–1MiB  │  • bump arenas 16KiB–1MiB  │
│  • large mmap >1MiB        │  • large mmap >1MiB        │
│  • reclamation thread      │  • reclamation thread      │
└────────────────────────────┴────────────────────────────┘
        remote free queues (lock-free, one per socket)
```

## 2. Allocator structure

### 2.1 Per-socket arenas and memory budgets

At startup each socket mmaps a private 512 GiB VA region as **explicit 2 MiB huge pages** (hugetlb). This matters a lot:

- 4 KiB pages: 512 GiB → 134M page-table entries → ~1 GiB of page tables per socket, constant TLB pressure during GiB scans.
- 2 MiB pages: 512 GiB → 262K entries → ~2 MiB of page tables. ~512× less, and the scan loop touches a TLB-resident window.

Split each socket's 512 GiB:

| Region | Size | Use |
|---|---|---|
| Table heap | 448 GiB (87.5%) | Loaded tables (static after startup) |
| Query scratch | 56 GiB (11%) | Slab pools + bump arenas + result buffers |
| Reserve | 8 GiB (1.5%) | Headroom / allocator bookkeeping |

Tables should be **mlocked** (or protected via cgroup memory.max with swap off) so they never swap out.

### 2.2 Slab pools: 16 B – 16 KiB

11 size classes: 16, 32, 64, 128, 256, 512, 1K, 2K, 4K, 8K, 16K.

- Each object has a 16-byte header: atomic refcount (8 B) + size/flags (8 B). Aligned to 8 B (16 B for the class).
- **64 per-CPU free lists per size class** (one per core). The fast path is always lock-free: alloc pops from the local core's list; free pushes to it.
- If the local list is empty, allocate a fresh 256 KiB **chunk** from the heap and split it; if a chunk is fully drained, return it to a chunk cache (per-CPU + global fallback).
- The global fallback is only touched when local lists run dry — with 64 cores and per-CPU lists, this is rare, so a simple per-socket mutex (or per-CPU steal like jemalloc) is fine.
- Rationale: with 64 cores per socket all hammering one shared slab, a single lock would become the allocation bottleneck. Per-CPU lists give O(1) alloc/free with no contention in the common case.

### 2.3 Bump arenas: 16 KiB – 1 MiB

- A query allocates an **arena region** (start 1 MiB, grow to ≤ 64 MiB) from the scratch heap and bump-allocates within it: O(1), cache-friendly, no per-object bookkeeping.
- The query's result buffers live in this arena. The arena is freed as a whole when its last reference is dropped (see §4) — one free call instead of hundreds of object frees.
- This is the standard analytics-DB arena pattern (ClickHouse's Arena, DuckDB's block allocator) and it makes the end-of-query cost O(1) regardless of how much the query touched.

### 2.4 Large allocations: > 1 MiB

- **Bypass the allocator entirely**: direct `mmap` from the socket's reserved huge-page region (`MAP_FIXED` within the reserved range, or `mmap` + `mbind`), no header, no free list.
- `MMAP_POPULATE` for anything ≥ 1 GiB so the region is resident before the first scan instead of paying a page-fault storm mid-scan.
- 512-byte alignment (allocate size + 512 B, round up to page) to keep the scan loop SIMD-friendly.
- Free = `munmap`, deferred through the reclamation thread so remote frees don't tear down pages on the consumer's thread.

### 2.5 Reclamation thread

One per socket, pinned to that socket's CPUs. It:

- drains the socket's remote free queue (see §4),
- returns fully-free chunks to the heap,
- releases dead bump arenas,
- batches `munmap` calls.

This keeps all reclamation work on the owning socket, on a dedicated core, off the query worker threads.

## 3. Placement policy

### Tables → owner the query worker's socket

- Each table is assigned to exactly one socket (hash of table ID, or balanced by size); very large tables (> ~100 GiB) are **range-sharded** with one shard per socket.
- The loader `mbind`s each table region to its assigned socket (the loader thread itself is pinned to socket 0, so the bind is explicit — this is the one place the single loader thread must act "remotely").
- Rationale: query workers are pinned per socket, so a table local to the worker's socket means **scan traffic never crosses the inter-socket link**. This is the direct fix for "the link saturates under scans." A worker on socket A should never be scanning a table living on socket B in the steady state.

### Results / scratch → producer-local

- Result buffers are allocated on the socket where the query worker builds them.
- Tradeoff analysis: the builder *writes* the result at full scan bandwidth (hot path, remote writes cost 1.7× plus link bandwidth); the consumer *reads* it (if at all) and then *frees* it (one pointer handoff). Placing the buffer on the producer's socket makes the expensive operation local and only the cheap one remote. The alternative — allocate on the consumer's socket so the free is local — moves the 1.7× cost onto the entire scan's write path and strictly worsens the link load. **Producer-local wins.**
- If the result is GiB-sized and the consumer streams it back over the link, use a bounded handoff ring with backpressure so the (local) scan doesn't stall and the link doesn't get saturated by one query's result; the link then carries only result traffic, which is bounded and predictable.

### Threads

- Query workers: pinned per socket (given).
- Reclamation threads: one per socket, pinned to that socket.
- Loader: single thread, pinned to socket 0; allocates on both sockets via `mbind` (see §5).

## 4. Cross-socket frees

This is the mechanism that makes "built on one socket, freed on the other" cheap.

**Ownership by pointer range.** Socket 0's memory occupies one VA range, socket 1's another (disjoint, known at startup). `free(ptr)` is:

```c
void free(void *ptr) {
    socket_t owner = (ptr < R1_START) ? 0 : 1;   // 1–2 range compares, ~1 ns
    if (owner == this_socket)
        local_free(ptr);                          // slab list / arena release / munmap
    else
        remote_queue[owner].push(ptr);            // lock-free, one remote store, few ns
}
```

- **Local free** is exactly what a local thread would do: push onto the per-CPU slab list, release a bump arena, or munmap.
- **Remote free** enqueues the pointer on the *owning* socket's lock-free free queue and returns immediately. The owning socket's reclamation thread performs the actual reclaim. There is **no lock ever taken across sockets** — the only cross-socket memory traffic is the queue push (a single remote atomic store) and, once per buffer, the atomic refcount decrement at handoff.

**Refcounting for handoff.** A result buffer's header carries an atomic refcount:

1. Builder allocates the buffer in the query arena, sets rc = 2.
2. At handoff, the builder atomically decrements to 1 (releases its own reference). The consumer on socket B holds the pointer.
3. When the consumer finishes, it atomically decrements to 0 and enqueues the pointer onto socket A's remote free queue.
4. Socket A's reclamation thread reclaims: returns the arena to the heap (or munmap for large allocations).

Because enqueueing only happens when rc hits 0, **no thread is ever using the buffer while it's being reclaimed** — no epoch/hazard machinery needed, no cross-socket synchronization of the buffer itself.

**Batching.** The consumer accumulates pointers in a per-thread batch (e.g., 64 entries or ~1 ms) before flushing to the remote queue, amortizing the remote stores and keeping the queue shallow.

**Why not the alternative designs:**

- *Global pointer→owner registry*: adds a lookup (and likely a lock) to every free — rejected; the pointer already encodes ownership.
- *Consumer-socket-owned results*: makes the scan's write path remote (expensive) to make one free local (cheap). Rejected.
- *Synchronous remote free* (call the owning socket's allocator over the link): adds a round trip to every free. Rejected in favor of async queueing.

## 5. Large allocations (detailed)

- **Threshold at 1 MiB**: above it, slab/arena bookkeeping pays more than the mmap overhead. Direct `mmap` from the socket's huge-page region; free via `munmap` (deferred through reclamation).
- **Huge pages** for everything: the entire socket region is 2 MiB pages, so a GiB-sized allocation is only 512 pages — trivial TLB footprint, and the kernel's page-fault handling is much cheaper.
- **Pre-faulting**: `MMAP_POPULATE` for ≥ 1 GiB allocations so the first scan pass doesn't interleave page faults with data processing.
- **Alignment**: page-aligned by construction; add a 512 B guard for SIMD alignment.
- **No metadata**: large allocations carry no header; the pointer range still identifies the owner, so cross-socket frees work identically.
- **Batched munmap** in the reclamation thread avoids syscalls on the hot path and lets the OS release page ranges in bulk.

## 6. The single loader thread

The loader is one thread, pinned to socket 0. For each table at startup:

1. **Pick the target socket** (hash, or range-shard for multi-GiB tables).
2. **Carve the region** from that socket's table heap (bump-carve from the pre-mapped 448 GiB region — one operation per table, no per-row allocation).
3. **`mbind` to the target socket** — essential, since the loader's CPU is on socket 0 but the table may live on socket 1.
4. **Populate**: large `read()` chunks (4 MiB) into the region, or `mmap` the file with `MMAP_POPULATE` and copy; then `madvise(MADV_POPULATE_READ)` so tables are fully resident before the first query.

Key properties: the loader only touches the **table heap** (never scratch), its allocations are all large and batched (few syscalls, zero per-object cost), and pre-faulting means the first query never pays page-fault latency. The loader's single-threaded nature is fine because the cost is I/O-bound (disk), not allocation-bound.

## 7. Admission control

- Per-socket scratch cap (56 GiB) is a **hard limit**: when exceeded, the allocator returns NULL and the query engine aborts that query with a clean OOM error — the kernel OOM killer never sees a problem, and one socket can't starve the other.
- Per-query scratch cap (e.g., 4 GiB) prevents a single query from monopolizing scratch.
- Table heap is static (no eviction) — tables are loaded once and live; if table drops are ever needed, they free whole regions (munmap), which is cheap.

## 8. Measuring success

### Microbenchmarks (per size class; 1 thread vs. 64 threads per socket)

- ns/op alloc and free (slab, arena, mmap paths) — compare against a baseline (glibc malloc).
- Cross-socket free: ns/op and remote-queue depth over time — must not grow unboundedly.
- Scan bandwidth: local vs. remote GB/s (STREAM-style, socket-pinned) — confirm the 1.7× remote penalty and find the link saturation point.
- Remote access latency microbenchmark to verify the 1.7× model.

### End-to-end workload metrics

- p50/p99/p999 query latency for: (a) local-only workloads, (b) cross-socket result workloads (build on A, free on B).
- Throughput (queries/sec) under saturated load.
- **Inter-socket link utilization** via PMU UPI counters (Intel PMU / AMD RSMI) — target: link carries only result traffic and stays below ~50–60% utilization during scans, never saturating.
- Cross-NUMA cache-line traffic via c2c (LTTG) — local/remote byte ratio.
- TLB pressure: `perf stat -e dTLB_load_miss,iTLB_load_miss` — validates the huge-page choice.
- Allocator overhead: % of query CPU time in alloc/free (allocator counters) — target < ~2–3%.

### Liveness and correctness

- Reclaim lag: time from `free()` to physical release — target < 1 ms p99; remote queue depth < 1000.
- No leaks: per-socket usage returns to baseline after each query (assert in tests).
- No double-free / use-after-free: ASan + debug canary mode over a synthetic workload exercising cross-socket handoff.
- OOM behavior: fill scratch to the cap; verify new queries fail cleanly while running queries continue.
- 24-hour soak: zero OOM kills, zero allocator errors.

### Concrete success criteria

- p99 latency of the cross-socket result workload within **~10% of single-socket baseline**.
- Scan throughput within **~5% of local-only baseline**.
- Inter-socket link **not saturated** under the standard scan workload.
- Cross-socket free adds **< 0.5%** to end-to-end query time.

### A/B tests that validate the key decisions

- Producer-local vs. consumer-local result placement → confirms the placement choice.
- 2 MiB huge pages vs. 4 KiB pages → confirms TLB/bandwidth gains.
- Per-CPU free lists vs. global-locked slab → confirms the contention-free alloc design under 64-core load.

---

**Summary of the design in one sentence:** per-socket arenas with per-CPU slab pools, bump arenas, and direct huge-page mmaps; tables placed on the scanning socket to keep scans off the inter-socket link; results placed on the building socket; cross-socket frees resolved by pointer-range ownership with async lock-free reclamation queues on the owning socket.

### Answer F

# NUMA Allocator Design for In-Memory Analytics DB

## 1. Allocator Structure

Three layers, one per allocation regime:

| Layer | Sizes | Mechanism |
|-------|-------|-----------|
| **Small pool** | 16 B – 256 KB | Per-socket (ideally per-core) size-class free lists in thread-local storage; ~64 size classes, power-of-2-ish steps. O(1) alloc/free, no atomics on the fast path. |
| **Mid pool** | 256 KB – 64 MB | Slab allocator backed by `mmap(MAP_ANONYMOUS | MAP_POPULATE)` chunks per socket; page-level placement tracked in a radix tree so the first touch determines locality. |
| **Large pool** | > 64 MB | Direct `mmap` per allocation (hugetlbfs-backed when possible), own metadata, never pooled. |

Key structural elements:
- **Per-socket heap arenas** (64 cores/socket → one arena per core, shared read-mostly metadata).
- **Global registry**: radix tree mapping `virtual_addr → {socket, size class, owner hint}`. One lock per socket, sharded — only consulted on free and on large allocs.
- **Placement table**: tracks per-socket free-page watermarks and NUMA balancing targets.
- **No central allocator lock on the fast path**: small allocs resolve to the calling thread's socket arena via thread-local state.

## 2. Placement Policy

- **First-touch + owner-hint policy.** The loader thread is single, so it allocates everything; instead of placing on socket 0, the loader stripes tables across *both* sockets proportional to which workers will scan them. Since query workers are pinned per socket, scan traffic is then local by construction — this is the single biggest win for the bandwidth-saturated scan path.
- **Thread affinity rule:** a worker's allocations prefer its socket; if that socket's free pages drop below a high watermark, spill to the remote socket *and record it* (the radix tree stores "remote" so free can fix it).
- **Large scans:** allocate scan buffers on the socket that *scans*, not the socket that produced the data, so the streaming read is local. Use hugepages (1 GiB on this hardware class) to cut TLB misses during bandwidth-bound scans.
- **Read-mostly tables:** after load, pages are read-only; optionally `madvise(MADV_HUGEPAGE)` and keep them resident — no migration after startup.

## 3. Cross-Socket Frees (the critical path)

Producers on socket A, consumers freeing on socket B. Policy:

1. **Free to the owning socket, not the freeing thread's socket.** On free, the radix tree lookup tells us the memory's home socket; hand the block back to that socket's free list (with a remote-release lock per arena, or a small per-socket lock-free MPSC queue of cross-socket frees).
2. **Why not free locally?** Freeing on the remote socket would leave the block on a foreign free list; the next alloc from the home socket would then pull remote memory, permanently polluting locality. Returning it home keeps pages where they belong at a cost paid once, at free time, off the scan path.
3. **Batching:** cross-socket frees accumulate in a per-thread drain buffer; when it exceeds a threshold (e.g., 64 blocks or 1 ms), a helper thread migrates them in bulk. Frees are cheaper than the latency if amortized.
4. **Never migrate actively.** After load, don't chase pages with NUMA balancing — you'd be moving data across the very link that saturates during scans. Only *new* allocations follow the placement policy.
5. **Small cross-socket frees** still go home via the radix tree (cheap, O(log n)); large buffers are returned via the remote socket's map.

## 4. Large Allocations (several GiB)

- Direct `mmap` with `MAP_HUGETLB` (or 2 MiB transparent hugepages fallback); no pooling, no size classes.
- **Placement decided at scan time**, not load time: the executor passes the consuming socket as an argument, so the mapping is populated on the scanning socket.
- Since scans saturate the inter-socket link, large allocations that straddle the "built on A, consumed on B" boundary should be **split**: allocate per-chunk (e.g., 256 MB) and place each chunk on the socket of the worker that will read it. A 2 GiB scan result consumed cross-socket then moves as 8 local 256 MB chunks rather than one remote stream.
- Large frees return pages to the kernel immediately (`munmap`) — no pooling needed at that granularity; keep a small cached-hugepage buffer to avoid kernel zeroing cost on the next scan.

## 5. How to Measure Success

**Primary metrics:**
- **Remote-access ratio** — fraction of bytes read/written from the non-local socket. Target: < 5% of scan traffic. Measured via PCM / `perf` uncore IMC counters (local vs. remote DRAM accesses).
- **Inter-socket link utilization during scans** — must stay well below saturation; measure via QPI/UPI counter (uncore PMU). Before/after comparison is the headline number.
- **Effective scan bandwidth** (GB/s per socket) vs. local-memory baseline — the gap is the NUMA penalty you removed.

**Secondary:**
- Allocation latency p99/p50 for small and large paths (fast path should be ~50–100 ns).
- Free-path cross-socket traffic volume (bytes migrated per second).
- Fragmentation: free-byte histogram per socket over a 24 h run.
- Loader startup time (placement striping shouldn't slow it much; `MAP_POPULATE` does).

**Method:** microbenchmark (churn of cross-socket alloc/free at realistic ratios) + end-to-end query suite (TPC-H style) with and without the policy, on the real 2-socket box. Success = remote ratio and link utilization drop materially while scan bandwidth approaches the local-only ceiling and allocation latency stays flat.
