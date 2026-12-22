# Task pl-p07-cpp-to-rust

## Prompt

A 40k-line C++17 network daemon (epoll, custom memory pools, protobuf config) has recurring use-after-free
bugs. Plan an incremental migration to Rust that keeps it shippable every week.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Strangler approach: pick leaf modules first (parsers, protocol codecs) behind a stable C ABI/cxx bridge
2. Ownership rules at the FFI boundary documented (who frees, lifetimes, no Rust panics across FFI)
3. Build integration (cargo + CMake/Corrosion or similar) and a single test suite exercising both
4. Differential/fuzz testing of rewritten components against the C++ originals
5. Plan for the event loop: keep C++ epoll loop initially or switch to a Rust reactor, with justification
6. Measurable milestones and rollback criteria (perf and crash-rate metrics)

## Answers

### Answer A

Migrating a performance-critical C++ daemon to Rust while maintaining weekly shippability requires a **Strangler Fig** strategy. You cannot do a "big bang" rewrite; instead, you must wrap the existing system in a safety layer and slowly replace its internals.

Given the specific technical stack (epoll, custom memory pools, Protobuf), here is a 4-stage incremental migration plan.

---

### Phase 1: Infrastructure & Safety Net (Weeks 1–4)
**Goal:** Stabilize the current C++ build and enable safe interop.

1.  **Hybrid Build System:** Integrate `cargo` into your existing build system (CMake/Bazel). Use `cmake-cargo` or similar to ensure a single `make` or `ninja` command builds both languages.
2.  **Safe FFI Layer:** Do **not** use raw `bindgen`. Introduce the [**`cxx` crate**](https://cxx.rs/). It provides safe, statically-checked bridges between C++ and Rust, handling string/vector conversions and object lifetimes much more gracefully than raw C FFI.
3.  **Sanitizer Enforcement:** To address the UAF bugs, mandate **AddressSanitizer (ASan)** and **UndefinedBehaviorSanitizer (UBSan)** in your CI/CD pipeline immediately. This creates a "baseline of truth" for the C++ code before you start touching it.
4.  **Weekly Deliverable:** A unified build system where a Rust "Hello World" can be called from the C++ daemon and pass through existing integration tests.

### Phase 2: The "Leaf" Migration - Configuration & Protobuf (Weeks 5–12)
**Goal:** Replace low-risk, low-dependency modules to prove the pipeline.

1.  **Protobuf Migration:** Replace the C++ Protobuf generation with [**`prost`**](https://github.com/tokio-rs/prost) in Rust. 
    *   **Strategy:** Use `cxx` to pass serialized buffers between the two. Rust handles the parsing (safe) and passes the resulting data structures (or C++ compatible wrappers) back to the C++ logic.
2.  **Config Parser:** Move the configuration loading logic (YAML/JSON/TOML) to Rust. Configuration is a "leaf" node—it has no dependencies on the networking core, making it the perfect first target.
3.  **Weekly Deliverable:** The daemon uses Rust for all configuration loading and Protobuf deserialization, while the core logic remains C++.

### Phase 3: The "Hard" Parts - Memory & Data Processing (Weeks 13–24)
**Goal:** Tackle the UAF-prone memory pools and data handling.

1.  **Memory Pool Strategy:** The custom memory pools are likely the source of your UAFs. You have two choices:
    *   **The "Opaque Handle" Approach:** Keep the pools in C++, but wrap the pointers in Rust `structs` that implement `Drop`. When the Rust object goes out of scope, it calls a C++ function to release the memory back to the pool.
    *   **The "Ownership Shift" Approach (Recommended):** Start moving data ownership to Rust. Use `bytes::Bytes` for reference-counted buffers. This effectively replaces your custom pool logic with a battle-tested, thread-safe mechanism.
2.  **Data Processing Pipeline:** Migrate the logic that operates on the buffers (the "workers") to Rust. By moving the *logic* to Rust, you leverage the borrow checker to prove that no UAF can occur during processing.
3.  **Weekly Deliverable:** A significant portion of the "business logic" is now Rust-based, running on data managed by either the C++ pool (via safe wrappers) or Rust's own memory management.

### Phase 4: The Core - Epoll & Event Loop (Weeks 25+)
**Goal:** Replace the networking backbone.

1.  **The Async Bridge:** You cannot easily "mix" an `epoll` loop in C++ with `tokio` in Rust without massive complexity. 
2.  **Incremental Event Hand-off:** 
    *   Keep the C++ `epoll` loop as the master.
    *   When a socket event occurs, pass the file descriptor (FD) or the raw buffer to a Rust "worker" thread/task.
    *   Eventually, move the entire loop to **`tokio`** or **`mio`**. This is the final stage where the C++ code becomes a thin client or is retired entirely.
3.  **Weekly Deliverable:** The networking core is fully async Rust, with the remaining C++ components acting as legacy plugins.

---

### Summary of Risk Mitigation

| Risk | Mitigation Strategy |
| :--- | :--- |
| **FFI Overhead** | Use `cxx` to minimize boundary crossings; pass references/pointers instead of copying large buffers. |
| **UAF in C++** | Continuous ASan/MSan in CI; prioritize moving "data consumers" to Rust to reduce C++ pointer surface area. |
| **Build Complexity** | Standardize on a single build orchestration tool from Day 1. |
| **Regression** | Maintain 100% coverage of integration tests; the "shippable" requirement means every Rust-C++ boundary must be tested as a unit. |

### The "Shippable Every Week" Rule
To ensure you never break the build:
1.  **No "Rust-only" branches:** All Rust code must be integrated into the `main` branch immediately.
2.  **Atomic PRs:** A PR should either: (a) Improve the build infra, (b) Add a new Rust module, or (c) Replace a specific C++ function with a Rust one.
3.  **Automated Rollback:** If the hybrid build fails the ASan check, the CI must block the merge.

### Answer B

Before the plan, one honest constraint: the workspace contains **no daemon source code** — it's essentially empty (only `.home/.pi/agent/` metadata). So I can't audit real files, line counts, or function call graphs. What follows is a rigorous plan built to be correct *given* the shape you described (40k lines, epoll, custom pools, protobuf config), with explicit discovery gates where the real codebase must be inspected. Don't treat any assumption about module names as fact until Phase 0 verifies it.

---

## 0. Ground rules / principles

1. **Ship every week** — the migration is a series of small, merged, deployable changes, not a phase that ends in a flag day.
2. **Strangler-fig, not big-bang** — Rust absorbs modules incrementally; C++ remains the shell until its module set is empty.
3. **Eliminate the bug class, not the symptom** — the recurring UAFs live in lifetime-heavy code (custom pools, epoll ownership, raw pointers). Don't transliterate that code into Rust; replace it with Rust ownership so the bug class disappears.
4. **No module crosses the boundary at a hot path unnecessarily** — FFI crossings are rare and coarse-grained.
5. **Every commit to main must be buildable and deployable** — no "migration branches."

---

## Phase 0 — Discovery & baseline (Weeks 0–3, no code changes)

Goal: a truthful module map and a reproducible baseline.

- **Inventory**: split the 40k lines into modules: event loop (epoll), memory pools, protobuf config, connection lifecycle, protocol parsing/serialization, timers, logging/metrics, main. Record approximate lines per module and identify the exact UAF hotspots (pool alloc/free sites, raw pointer ownership, `shared_ptr` misuse, lifetime of epoll-registered state vs. connection teardown).
- **Baseline benchmarks**: establish the perf/throughput/latency numbers for the current daemon (this is the gate for every future phase).
- **Bug accounting**: record UAF frequency/locations with sanitizers (ASan/LeakSanitizer). Expect the pool + epoll-ownership code to dominate.
- **Build audit**: verify the build produces one deployable artifact today. If it doesn't, fix that first — you cannot keep "shippable weekly" otherwise.
- **Build artifacts for tests**: capture a golden-master: protocol-level trace/replay of live traffic or a recorded session corpus to use as behavioral regression tests.

Output: `module_map.md`, baseline numbers, UAF inventory, test corpus. **Gate:** do not start migration until this is signed off.

---

## Phase 1 — Test & safety harness (Weeks 2–4)

- Stand up CI that runs the full suite on every PR; add ASan/TSan and fuzzing (libFuzzer on the config parser and protocol decoder are the highest-value targets, since protobuf parsing is where trust boundaries live).
- Introduce a **behavior-capture harness**: run the C++ daemon under traffic replay (recorded sessions / synthetic load) and diff responses. This is what lets you merge Rust-behavior changes weekly with confidence.
- Establish performance regression gates (e.g., p99 latency, throughput within ±5%). Any phase that blows the gate must be rolled back, not "tuned later."

---

## Phase 2 — Boundary design (Weeks 3–5, design only)

Two realistic shapes:

| | A: Rust core + C ABI (C++ shell) | B: C++ shell + Rust leaf modules |
|---|---|---|
| Boundary | coarse, at lifecycle events | narrow, at leaves |
| Build | single artifact, static linking | single artifact, static linking |
| Risk | early, deliberate | gradual, small |

**Recommendation**: A, but applied incrementally — start by defining the boundary contract, then migrate leaf modules behind it. Key rules:

- Boundary crossing takes **owned, immutable data** (parsed config, job descriptors), not borrowed lifetimes. No `&mut` references or raw pointers across the boundary.
- No crossing on the hot per-packet path; the event loop stays in one language at a time.
- The Rust side exposes a **C ABI** (`cdylib` or static lib) with a versioned ABI and a single entrypoint like `init`/`step`/`destroy`, so the C++ shell can call it and later swap to calling native Rust.
- Both language stacks are built in the same artifact; linking C++ and Rust into one binary is well-trodden (avoid dynamic-lib loading; it re-adds a deploy/flag-day problem to every release).

---

## Phase 3 — Migration order (Weeks 4–30+, one or two modules per phase)

Order is chosen by **risk × leverage**: start where Rust wins and the blast radius is small; end with the epoll loop, which carries the most behavioral subtlety.

1. **Config loading & validation** (protobuf config). Pure function, high value, low risk. Replace protobuf parsing with Rust's `prost`, keeping the schema byte-compatible; validate config once, pass immutable parsed config down instead of re-parsing per-connection. Boundary entrypoint #1.
2. **Utility / pure layers** (time, hashing, string handling, protocol-independent helpers). Leaf-only, trivial.
3. **Memory pools — challenge, don't transliterate.** Custom pools exist to batch alloc/free and reduce fragmentation, and they're a large part of the UAF surface. In Rust, most pools become unnecessary: typed arenas (`bumpalo`-style) where profiling shows them to pay off, or plain `Vec`/`Box` for the rest. **Do not port the C++ pool interface** — port the *behavior* (capacity, reuse pattern) only where a benchmark justifies it. This is the single biggest UAF-reduction lever; treat it as a hard requirement, not an option. This module is also the reason the existing daemon is fragile — never merge a "Rust version of the same pool with the same lifetimes" as a win.
4. **Connection state & lifecycle.** Move connection setup/teardown into Rust; the epoll loop passes events. UAF in this area typically comes from connection teardown racing in-flight state — Rust ownership (`Arc<Mutex<Connection>>` for the few shared cases, or better, message-passing per connection) eliminates the pattern.
5. **Timer / scheduler**. Often a self-contained subsystem; portable.
6. **Event loop (epoll)**. Last. Two options:
   - **Port the epoll loop to Rust** with `polling`/`mio`-style abstraction — keeps behavior close, acceptable for a daemon that must preserve epoll-specific tuning.
   - **Adopt a runtime** (`tokio`) for the new Rust core — big win in developer velocity, but changes scheduling semantics and needs a perf gate. 
   **Decide via a week-4 experiment**, not by taste: port the hot loop minimally and measure against the baseline. If a runtime beats it by >10% at equal correctness, adopt it; otherwise stay on `polling`/`mio`. This is the riskiest phase and the one place performance parity matters most.
7. **Protocol handlers / business logic**. Fully Rust once the loop is Rust.

Each module migration follows the same ritual:
- Pure Rust implementation with unit tests (protocol correctness, edge cases).
- Behavioral diff against golden corpus.
- Perf regression gate.
- Merge, deploy (flag-gated if it's user-facing), verify, expand.

---

## Phase 4 — Convergence & cutover (Weeks 26–40ish)

- C++ shell shrinks to: construction, event loop admission, top-level wiring, and one flag for rollback.
- Feature flag `use_rust_core` gates the whole Rust path. Ship it dark; ramp 1% → 25% → 50% → 100% over 2–3 weeks; keep rollback by flag-flip.
- Final flag removal is the release where the daemon becomes "pure Rust" — at which point the UAFs should have stopped *by construction*.

---

## Weekly ship-ability mechanics

- **One deployable artifact** from main, every week: C++ + growing Rust static lib.
- **Strangler gates**: a PR that migrates module X must not change behavior for existing traffic beyond module X.
- **Feature flag + single-binary static linking**, so rollback is a config flip, not a restart.
- **CI gates every PR**: unit, behavioral diff, perf regression, sanitizers on the C++ side. A failing gate blocks the release.
- **No main-line branches**; migration happens in main with merges.

---

## Risks & mitigations

| Risk | Mitigation |
|---|---|
| epoll semantics differ subtly | Keep epoll loop behind a Rust abstraction; gate on behavioral corpus + perf parity; do not adopt a runtime until proven |
| Behavior drift in protocol handling | Golden corpus + shadowing/diffing before flag flip |
| Perf regression from foreign/abstraction layers | Baseline numbers; ±5% perf gate; only runtime adoption if it wins |
| Boundary misuse (borrow across FFI) | Coarse boundary, immutable owned data only, lint the API |
| Two implementations persist too long (double maintenance) | Every phase must shrink C++ line count; track `cpp_lines` as a KPI weekly |
| Rust reimplementing pools without need | Benchmark before adopting an arena; the pool is a symptom |

---

## Definition of done

- C++ main is ≤ ~2k lines (wiring + flags); Rust owns all connection/stateful logic.
- Zero known UAF classes in the new core (enforced by construction, verified by ASan/libFuzzer).
- Behavioral diff passes on full traffic corpus; perf within ±5%.
- Feature flag removed; daemon is single-language.

---

## Honest caveats

- **I could not inspect the actual code** — the workspace is empty. Phase 0 above is non-negotiable; every "40k lines, epoll, pools" assumption is unverified. The module names, order, and sizes should be adjusted from the real inventory.
- **Timeline is a rough estimate** (≈9–12 months for a 40k-line C++ daemon), not a promise. The critical path is the event-loop phase and behavior-capture quality.
- **Weekly ship-ability is a discipline, not a tool**: it holds if main-line branches never happen, CI is mandatory, and the strangler gates are enforced. If the team can't sustain that cadence, the correct move is to slow the migration and keep shipping, not to let the migration break releases.

If you want, the next concrete step is Phase 0: give me the repo (or its structure) and I can turn the module map into a real, line-count-level breakdown and sequence the first migration PR.

### Answer C

Since the workspace is empty, this is a planning deliverable. Here's the plan.

# Incremental C++17 → Rust Migration Plan (40k LOC network daemon)

**Strategy: "islands of Rust" under a stable C ABI seam, strangler-fig by subsystem, weekly shippable.**

## 1. Ground rules (non-negotiable, week 0)

1. **No big-bang rewrite.** Every week's HEAD builds, passes tests, and can ship. The migration is invisible to users until completion.
2. **Define the seam first.** The daemon's riskiest assets are the epoll event loop and connection lifecycle. Rust code enters via a **C ABI boundary** (`extern "C"`), so the existing binary remains the executable and Rust is a library the daemon calls into.
3. **Fuzz/ASan/TSan in CI from day 0** on both sides. The recurring UAFs are the acceptance criteria for each migrated component.
4. **One owner per migration slice**, with a written "definition of done" (see §6).

## 2. Characterize before migrating (Weeks 1–2)

You can't safely extract code you don't understand, and you must prove the bugs are caught first:

- **Build a regression harness for the UAFs.** Run the daemon under ASan + a synthetic traffic generator that reproduces each known crash (connection teardown races, timer races, config reload). Add each crash to a **crash corpus** used as the CI gate.
- **Static audit for ownership violations:** `clang-tidy` (bugprone/use-after rules), `cppcheck`, and a manual map of the 5–10 highest-churn files (git log) — those contain the UAFs.
- **Produce a dependency diagram** of the 40k lines: protocol parsing, session state, memory pools, epoll loop, config, logging, metrics. Rank components by **(risk × churn ÷ interdependency)**.
- Decide the Rust toolchain story now: `cxx` or `autocxx` for the boundary (I recommend **`cxx`** — explicit, auditable, no build-magic), `cargo` vendored, CI runs `cargo clippy -- -D warnings`, `cargo test`, and the C++ ASan suite.

## 3. Migration order (risk-first, dependencies last)

Migrate **leaf components first** (few dependencies, easy to validate, build confidence), but **prioritize the components with known UAFs** once confidence exists. Concretely:

| Phase | Component | Why here |
|---|---|---|
| 1 | **Config parsing/validation** (protobuf config handling) | Pure logic, no I/O, protobuf already defined — Rust `prost` is a drop-in; eliminates a whole class of lifetime bugs. |
| 2 | **Logging + metrics** | Trivially shippable, unblocks everyone, exercises the C ABI seam (Rust writes into C++ buffers or vice versa). |
| 3 | **Custom memory pool replacement** | This is where the UAFs live. Replace pool *allocation bookkeeping* first (keep C++ allocation sites), then move pools behind Rust-owned arenas. Rust's ownership model makes pool UAFs unrepresentable. |
| 4 | **Protocol message parsing/serialization** | Pure functions over byte buffers — ideal for `fuzz target` equivalence testing against the old C++ parser (differential fuzzing). |
| 5 | **Session/connection state machine** | The heart of the UAFs. Migrate the *state transitions* first (pure logic + tests), leaving I/O in C++. Then move the I/O into **tokio** (or a small epoll wrapper like `mio`) as a full subsystem swap. |
| 6 | **Epoll event loop** | Last, because it's the skeleton. By now everything it calls is Rust, so the "loop" becomes a thin tokio/mio runtime; the C++ main becomes a bootstrap that hands off and exits. |

**Memory pools get special treatment:** don't rewrite them naively. First make the C++ pools thread-safe and instrumented (detect double-free/use-after-free at the pool level with quarantine + canaries), *then* replace them. The instrumentation gives you the data to prove the Rust version is equivalent under load.

## 4. The weekly shippability mechanism

Each week ships via one of these patterns, never a mixed state that can't roll back:

- **Feature-flagged dual paths:** new Rust module compiled in, C++ path kept behind a runtime flag (`--legacy-config` / `--rust-config`). Default off in staging, on after 1 week of canary, then flip default, then **delete the C++ code the following week**. Dead code is the enemy of momentum.
- **ABI shim for in-progress swaps:** while a component is half-migrated, the seam is a `virtual`/function-pointer table so C++ can call either implementation. One seam per component, removed on completion.
- **Rollback plan per slice:** every slice has a documented one-line revert (the flag default). Test rollback in staging before promoting.
- **Release cadence:** Monday slice-start, Wed code-complete, Thu staging + crash-corpus replay, Fri canary 5% → 50% → 100% Mon. Anything not green by Friday drops a week; the plan absorbs this by keeping slices small.

## 5. Handling the hard parts

- **The epoll loop ↔ tokio impedance mismatch.** Don't force tokio into the whole loop at once. Two viable end-states: (a) full tokio rewrite of I/O, or (b) keep epoll in C++ but move *all logic* into Rust callbacks (`mio`-style). Pick (a) only if the team knows tokio; otherwise (b) is lower-risk and still removes all UAF surfaces.
- **Protobuf:** use `prost` on the Rust side; keep wire-format compatibility by pinning proto schema versions and adding a **round-trip test** (C++ encode → Rust decode and vice versa) in CI.
- **FFI safety:** every `extern "C"` function gets a Rust-side `catch_unwind` + panic=abort policy, and C++ callers treat Rust pointers as opaque with documented lifetimes. Add `#[no_mangle]` boundary types that are all owned (`Arc`, `Box`), never borrowed across the boundary — borrowed pointers across FFI are how you reintroduce UAFs.
- **Threading model:** audit whether pools are per-thread or shared. Rust makes this explicit (`Send`/`Sync`); expect to redesign 2–3 shared-mutable structures. Budget 1 week per redesign, not zero.

## 6. Definition of done (per slice)

1. Crash-corpus replay passes under ASan (Rust side: `loom` for concurrent state machines if needed).
2. Differential test vs. old C++ implementation on 1M+ synthetic messages.
3. Performance within 5% baseline on a load test (bench in CI).
4. Old code path deleted or flag-scheduled for deletion next week.
5. Runbook + rollback documented.

## 7. Timeline (realistic: ~6–8 months)

- **W1–2:** Harness, crash corpus, dependency map, ABI/toolchain setup. *(Nothing shipped, everything de-risked.)*
- **W3–6:** Config + logging/metrics slices. First Rust in production.
- **W7–12:** Memory pools + protocol parsing (with differential fuzzing). The UAF-heavy zones come under test coverage here even before migration.
- **W13–20:** Session state machines, then I/O swap.
- **W21–26:** Event loop handoff, delete legacy code, remove seams.
- **Buffer:** 20% schedule slack built in — weekly drops are expected and the plan survives them because slices are independent.

## 8. Exit criteria

The migration is done when: the C++ executable is gone, `cargo` produces the daemon binary, the crash corpus has been green for 30 days under ASan/loom in staging + production, and pool-level instrumentation confirms zero double-frees under peak load.

---

**Biggest risk to call out:** the temptation to skip §2 and start rewriting the epoll loop because it "looks like the bug source." The UAFs are usually in *ownership contracts between* components, not in the loop itself — migrating leaf components first, with the crash corpus as a permanent gate, is what makes this shippable weekly instead of a 12-month branch that never lands.

Want me to turn this into concrete artifacts — e.g., a `cxx` boundary sketch for the config slice, a CI pipeline spec, or the differential-fuzz harness design?

### Answer D

Migrating a 40k-line C++ network daemon to Rust while maintaining weekly shippability is a high-stakes operation. A "big bang" rewrite will fail. Instead, you must use the **Strangler Fig Pattern**: incrementally replacing specific functionalities with Rust until the C++ core is eventually hollowed out.

The primary goal is to target the **Use-After-Free (UAF)** vulnerabilities by moving ownership-sensitive logic into Rust's borrow checker.

### The Strategy: The "Safety-First" Incremental Migration

#### Phase 1: Foundation & Observability (Weeks 1–4)
*Goal: Stabilize the C++ baseline and enable a dual-language build system.*

1.  **Unified Build System:** Integrate `Cargo` into your existing build system (likely CMake). Use `corrosion` (a CMake-to-Cargo bridge) to allow C++ to call Rust crates seamlessly.
2.  **Sanitizer Hardening:** Before writing Rust, you must know exactly where the UAFs are. Integrate **AddressSanitizer (ASan)** and **LeakSanitizer (LSan)** into your CI/CD. You cannot migrate what you cannot measure.
3.  **FFI Strategy:** Adopt the [`cxx`](https://github.com/dtolnay/cxx) crate immediately. Do **not** write manual `extern "C"` bindings for complex logic; `cxx` provides much safer, bridge-style interop that manages lifetimes and handles C++/Rust type conversions more robustly.
4.  **Weekly Milestone:** A CI pipeline that compiles both C++ and Rust, runs existing C++ tests, and executes a small "Hello Rust" test suite.

#### Phase 2: The Data Layer (Weeks 5–12)
*Goal: Move the most "surface-area" prone code—Protobuf parsing—to Rust.*

1.  **Protobuf Migration:** Use `prost` in Rust to generate bindings from your `.proto` files. 
2.  **The "Safe Parser" Pattern:** 
    *   Keep the network socket in C++.
    *   Pass the raw byte buffer from C++ to a Rust function via `cxx`.
    *   Rust parses the buffer into a safe, owned struct.
    *   Return the parsed data (or a serialized version) back to C++.
3.  **Why this works:** UAFs often occur during complex parsing or when handling malformed packets. Moving parsing to Rust eliminates a massive class of memory corruption bugs.
4.  **Weekly Milestone:** Every week, migrate one or more specific Protobuf message types from C++ logic to Rust logic.

#### Phase 3: Logic & State Machines (Weeks 13–24)
*Goal: Move the protocol state machine (the "brain") to Rust.*

1.  **Isolate the State:** Identify the object that manages connection states (e.g., `Session` or `Connection` objects). 
2.  **Ownership Transfer:** 
    *   The C++ `epoll` loop still handles the raw FD.
    *   When an event occurs, C++ calls into Rust.
    *   The *state* of that connection is now stored in a Rust `HashMap<Fd, ConnectionState>`.
    *   `ConnectionState` uses Rust's ownership (`Box`, `Arc`) to ensure that when a connection is dropped, all associated memory is cleaned up.
3.  **Addressing Memory Pools:** Instead of C++ manual pools, use Rust's standard allocator for these state objects. If the pools must remain for performance, wrap them in a safe Rust abstraction that prevents returning a pointer to a "freed" pool slot.
4.  **Weekly Milestone:** A single protocol sub-state (e.g., `Handshake`, `Heartbeat`) is fully managed by Rust.

#### Phase 4: The I/O Core (Weeks 25–40+)
*Goal: Move the event loop and memory management to Rust.*

1.  **The `mio` / `tokio` Integration:** Once the logic is safe, move the reactor. Replace the custom `epoll` loop with `mio` (low-level) or `tokio` (high-level).
2.  **The Final Pivot:** At this stage, the C++ code is reduced to a thin wrapper around the Rust `main`. 
3.  **Memory Pool Replacement:** Replace the custom C++ memory pools with high-performance Rust allocators (like `jemalloc` or `mimalloc`) or specialized Rust crates like `bumpalo` for per-request allocation.

---

### Risk Mitigation Matrix

| Risk | Mitigation Strategy |
| :--- | :--- |
| **FFI Overhead** | Minimize crossings. Instead of calling Rust for every byte, pass large buffers or entire "work units." |
| **Deadlocks** | Avoid shared mutable state between C++ and Rust. Use message passing (channels) where possible. |
| **Complexity Creep** | strictly follow the `cxx` bridge. Do not allow "raw pointer soup" to leak into Rust. |
| **Performance Regression** | Run continuous benchmarks (using `criterion` in Rust and `Google Benchmark` in C++) to ensure the FFI and new allocators don't degrade throughput. |

### Summary of the Weekly "Shippable" Workflow
1.  **Monday:** Implement/Refactor a single component/message in Rust.
2.  **Tuesday-Wednesday:** Write `cxx` glue and integration tests.
3.  **Thursday:** Run full suite (ASan + Rust Tests + Integration Tests).
4.  **Friday:** Merge and deploy.

**The result:** You aren't just rewriting; you are systematically injecting memory safety into the most critical paths of your daemon, one protobuf message and one state machine at a time.

### Answer E

Since I don't have a file-writing tool in this environment and there's no daemon source in `/work` to inspect, I'll deliver the plan directly. Here it is:

---

# Incremental C++ → Rust Migration Plan
**Target:** ~40k-line C++17 daemon (epoll, custom memory pools, protobuf config) with recurring UAF bugs
**Constraint:** ship every week; no big-bang rewrite

## Guiding principles

1. **Strangler fig, never big bang.** Rust grows module-by-module behind stable interfaces; C++ deletes module-by-module.
2. **The bridge is a first-class product.** All interop goes through one thin, well-tested C-ABI layer (or `cxx`/autocxx if the code is amenable). No ad-hoc casts between worlds.
3. **Ownership is the API.** Every module boundary must be expressible as "Rust owns this, C++ borrows that" with explicit lifetimes/drop rules. UAFs happen at boundaries — the bridge is where the bugs were, so make the bridge Rust-typed.
4. **Never migrate two hard things in one week** (e.g., event loop + memory allocator together).
5. **Every weekly increment is behind a flag and reversible.**

---

## Phase 0 — Groundwork (Weeks 1–3)

**Week 1: Instrument & triage**
- Build the daemon with `-fsanitize=address,undefined` in a shadow/CI environment. Get a list of every UAF crash signature, call stack, and the owning module.
- This inventory *drives sequencing*: modules where UAFs cluster get migrated early and get extra fuzzing.
- Add core dump collection + symbolization to staging.

**Week 2: Characterization test harness**
- Build a golden-test suite: recorded request/response pairs (including protobuf config parsing), fuzz seeds for the wire parsers (`cargo-fuzz`-style via libFuzzer harnesses later), and a load-replay script against staging.
- Add a **differential runner**: given the same input, compare C++ vs (future) Rust outputs byte-for-byte. This harness pays for itself in every later phase.
- Set up `cargo` + **Corrosion** in the CMake build so C++ targets can consume Rust static libs, plus `cbindgen` (or `cxx`) for the header/bridge generation. Ship nothing user-facing yet; this week is build plumbing only.

**Week 3: Boundary inventory & contracts**
- Map the dependency graph. Identify leaf modules with (a) no custom-pool usage, (b) no shared mutable state with the event loop, (c) stable or protobuf-defined interfaces.
- Candidates in almost every daemon like this: **metrics emission, logging, health checks, config load/validate/reload (prost replaces protobuf-C++ here), rate limiting, connection bookkeeping structs.**
- Write down the C-ABI contract for each boundary (opaque pointer in, error code out, explicit init/destroy).

**Week 3 ship:** build system + tests + instrumentation, no behavior change.

## Phase 1 — First Rust modules behind the bridge (Weeks 4–7)

**Week 4:** Migrate **one leaf module** (pick logging or metrics — low blast radius, easy golden tests). Pattern to establish:
- Rust crate per module, `cbindgen`-generated header, `#[no_mangle] extern "C"` API with opaque types and explicit lifetimes.
- C++ calls it; Rust owns all allocation. **This immediately removes a class of UAF from that module.**
- Feature flag `use_rust_<module>` with runtime rollback; differential tests in CI.

**Week 5:** Migrate **protobuf config handling** to `prost`. Config is a natural first win: it's pure data, fully specified by the `.proto` files (shared source of truth — both languages keep generating from the same protos). Validate with config-diff tests: every existing config file must parse to identical behavior.

**Week 6:** Migrate **one more leaf** (health checks / rate limiter). By now the bridge tooling, CI pattern, and rollback playbook are proven; the second and third modules go faster.

**Week 7:** **Hardening week.** Fix bridge bugs, strengthen fuzzing on whatever crossed the boundary, tune the rollback tooling. Ship only the safety work. (A week with no new migration is still a shippable week.)

## Phase 2 — The risky middle (Weeks 8–15)

This is where UAFs actually live: the epoll loop and the connection state machine.

**Weeks 8–9: Extract pure logic out of the loop.**
Most epoll daemons have protocol codecs, request dispatchers, and state machines tangled with raw IO. Split them:
- Rust owns **codec + dispatcher + per-connection state** (pure, testable, no IO).
- C++ keeps the **epoll loop and socket syscalls**, calling Rust for decisions ("read 64 bytes → Rust returns `NeedMore` / `Frame` / `Close`").
- This is the key move: the UAF-prone lifetimes (handler callbacks holding dangling `Connection*`) become Rust borrow-checked types, while the OS-facing loop stays untouched.

**Weeks 10–11: Migrate remaining handlers** one protocol/message type at a time, each behind its own flag, each verified by the differential runner.

**Weeks 12–13: IO layer decision.** Two options, pick by evidence from Phase 2:
- **(a) Keep C++ epoll, Rust logic** — if the loop is stable and simple, leave it. Least risk.
- **(b) Replace the loop with Rust `mio`/`tokio`** — do this as a *parallel stack*: Rust implements the full server, C++ implements the old one; a supervisor process runs both against replayed/shadow traffic and diffs results before any cutover. Only cut over per-listener canaries (1% traffic) if shadow traffic agrees for ≥1 week.

**Weeks 14–15: Memory allocator.** Do **not** migrate the custom pools concurrently with the event loop. Options:
- Wrap existing pools behind Rust `GlobalAlloc`/arena types so Rust code allocates from them (cheap, safe, keeps perf characteristics).
- Or replace with Rust arenas/`jemalloc` if profiling shows the pools are a bottleneck or a UAF source (freed-block reuse is exactly what ASAN caught). Decide with data from Phase 0's triage list.

## Phase 3 — Decommission (Weeks 16+)

- Delete migrated C++ code paths, then the bridge functions only they used. The bridge should shrink monotonically.
- Remove dead flags; one release cycle after each removal.
- Post-migration: run the daemon under Miri on the pure-logic crates, keep cargo-fuzz in CI permanently.

---

## Weekly shipping discipline (applies every week)

| Gate | Requirement |
|---|---|
| Correctness | Golden + differential tests green; new code fuzzed |
| Safety | ASAN/UBSAN shadow build clean for touched modules |
| Reversibility | Every change behind a runtime flag; documented rollback in <1 commit |
| Observability | Crash rate, p50/p99 latency, UAF-signature count tracked per release |
| Review | Any code crossing the C ABI needs a second reviewer + written ownership note (who owns, who drops) |

## Risk register

1. **Bridge bugs become new UAFs** → mitigate: opaque pointers only, explicit create/destroy, no borrowed structs across the boundary, fuzz the bridge.
2. **Performance regression at the boundary** → mitigate: batch calls (pass buffers/frames, not per-byte), measure weekly with the load-replay harness; set a p99 regression budget (e.g., +2%) that blocks a flag from going to 100%.
3. **Two stacks drift** → mitigate: shared `.proto` files, shared integration test corpus, differential runner in CI from Week 2.
4. **Team velocity dips** (Rust learning curve) → mitigate: Phase 0 includes a Rust onboarding spike; leaf-module migrations double as training.
5. **Scope creep into "while I'm here" refactors** → forbid in migration weeks; hardening weeks exist for this.

## Success criteria

- Week ~7: zero UAF signatures in migrated modules; build/rollback machinery proven.
- Week ~13: connection state machine in Rust; UAF class structurally eliminated (borrow checker).
- Week ~16+: C++ footprint down to epoll syscalls + bridge; crash rate and on-call UAF pages → 0.

---

Want me to adapt this to specifics? If you can point me at the actual repo (or paste the dependency/module layout and the ASAN crash list from Phase 0), I can sequence the concrete modules and draft the first C-ABI contract.

### Answer F

The working directory is empty, so there's no live code to inspect — I'll deliver the migration plan as a planning artifact. Here it is.

---

# Incremental C++ → Rust migration plan for a 40k-line network daemon

**Goal:** eliminate the recurring use-after-free (UAF) class of bugs by moving to Rust, while keeping the daemon shippable every week. The driver is memory safety, so the plan front-loads the code where UAFs live (connection lifecycle, buffers, callbacks) and back-loads the hardest part (the epoll loop itself).

---

## 1. Guiding principles

1. **Strangler-fig, not big-bang.** Port module-by-module; the C++ daemon stays the outer shell and calls into Rust via a C ABI. Nothing is "half-shipped" — every increment is independently deployable and rollback-able.
2. **Attack the bug class early.** UAFs in a daemon come from freed-while-referenced connections/buffers and dangling pool pointers. Rust's ownership model kills that class at the boundary where you port it. Prioritize those modules over easy ones.
3. **One shippable increment per week.** Each increment must pass the full test suite, be behind a feature flag, and be rollback-able without a redeploy.
4. **Prove parity before switching.** Shadow-run / compare outputs before flipping traffic to a ported path.

---

## 2. Phase 0 — Foundations & measurement (Week 0)

Before touching code, get observability and a decision on interop:

- **Instrument to find the real UAF sites.** Run the daemon under **ASan/UBSan** (and valgrind if ASan is too slow) to build a map of where frees/references collide. This tells you which modules to port first and gives you regression tests.
- **Decide the interop mechanism.** Two viable options:
  - **`cxx` crate** — safe, ergonomic bidirectional C++↔Rust bindings; lowest friction for a gradual port.
  - **Hand-rolled C ABI** (`extern "C"` + `bindgen`/`cbindgen`) — more manual, zero extra runtime dep, maximum control.
  - *Recommendation:* `cxx` for the gradual port; drop to a raw C ABI only if you hit a binding limitation.
- **Set up a dual-language build** (CMake + Cargo via `corrosion`, or CMake driving `cargo build`) so one CI pipeline builds both.
- **Protobuf:** adopt **`prost`** on the Rust side; keep `protoc` generating both. Don't hand-translate `.proto`.

---

## 3. Phase 1 — Establish interop + port a leaf (Weeks 1–2)

- Build the FFI layer and a **parity test harness** (run C++ path and Rust path on the same input, diff outputs).
- Port a **pure, dependency-free leaf module** first — e.g. checksumming, config validation, a parser. No shared state, no ownership complexity. This validates the toolchain, the build, and the parity harness with low risk.
- **Ship it** behind a flag. This is your first weekly increment and it de-risks everything after.

---

## 4. Phase 2 — Port the UAF hotspots (Weeks 3–6)

This is where the payoff is. Port, in order of bug-density:

1. **Buffer / message framing** — the objects most often freed-then-referenced.
2. **Per-connection state & protocol handlers** — the callback/timer/lifetime tangle that causes most UAFs.
3. **Custom memory pools** — replace pool usage with Rust's allocator + `Arc`/`Rc` ownership *inside the ported boundary*. You don't rewrite the whole pool at once; you stop the Rust side from depending on it.

Keep the C++ **epoll loop as the dispatcher**: it calls into Rust connection handlers across the C ABI. The event loop still owns the fd set; Rust owns the per-connection state with correct lifetimes.

**Ship each sub-module separately**, each behind its own flag, each gated by parity tests.

---

## 5. Phase 3 — Port the event loop / core (Weeks 7–10)

The hardest part, done last once the surrounding code is proven:

- Migrate the **epoll loop itself** to Rust (`mio` or `epoll` crate), or keep C++ as a thin shim if full port isn't worth it.
- By now the FFI surface is small and the parity harness covers the core, so the risk is contained.
- This is the point where the custom memory pool can be **fully removed** — Rust's allocator + ownership replaces it.

---

## 6. Phase 4 — Cleanup (Week 11+)

- Delete dead C++ paths, the custom pool, and the FFI shims that are no longer needed.
- Remove feature flags once a path is proven stable in production.
- Retro-fit the ASan/UBSan regression tests as permanent Rust tests.

---

## 7. Weekly shippability discipline (the non-negotiable part)

Every week, the increment must satisfy all of:

| Check | Requirement |
|---|---|
| **Tests** | Full suite green, incl. the UAF regression tests from Phase 0 |
| **Flag** | New path behind a feature flag, default **off** |
| **Rollback** | Flip flag off = instant revert, no redeploy |
| **Parity** | Shadow-run / diff against the C++ path before enabling |
| **Canary** | Enable on a small slice first, watch metrics, then ramp |

Never ship an increment that breaks parity or can't be rolled back by a flag.

---

## 8. Key risks & mitigations

- **FFI overhead on the hot path.** Mitigate by porting coarse-grained units (whole connection handlers, not per-packet calls) so you cross the boundary less.
- **Ownership across the boundary.** Use `cxx`'s type safety; avoid raw pointers crossing the ABI. Keep C++ and Rust state clearly separated at the seam.
- **Two sources of truth during transition.** The parity harness is the single source of truth for "is the port correct." Invest in it early.
- **Team ramp-up.** Phase 1's leaf port is also a training increment — get the team fluent on a low-stakes module before the hotspots.

---

**Bottom line:** Weeks 0–2 de-risk tooling and interop on a leaf; Weeks 3–6 kill the UAF bug class by porting connection lifecycle and buffers to Rust with correct ownership; Weeks 7–10 move the epoll core and retire the custom pool; cleanup follows. Every week ships behind a flag, gated by parity tests and a canary, so the daemon stays shippable and rollback-able throughout.

Want me to write this to a file (e.g. `MIGRATION_PLAN.md`), or draft the Phase 1 FFI scaffold / parity harness as concrete code?

### Answer G

I can only read files here — no write tool is available — so I'll deliver the plan directly.

# Incremental C++17 → Rust Migration Plan

**Goal:** Replace a 40k-line C++17 epoll daemon with Rust, one shippable slice per week, while eliminating the recurring use-after-free bugs. No big-bang rewrite; the C++ remains the system of record until each slice is proven.

## 0. Guiding principles

- **Strangler-fig migration, not rewrite.** The running daemon stays C++ at runtime; Rust code enters only through a stable C FFI boundary. We chop off C++ functions one at a time and reroute them to Rust.
- **Correctness is the whole game.** UAF bugs come from raw ownership. Rust's borrow checker is the fix, so the migration *is* the bugfix. We verify each slice is behaviorally identical before cutting it over.
- **Every week ships an integrated, testable daemon.** No "it compiles but isn't wired in" weeks.
- **Preserve the observable contract** (wire protocol, protobuf config schema, metrics, log format) across the boundary so ops never notices.

## 1. Foundation (Week 1 — no behavior change yet)

Set up the skeleton so subsequent weeks are trivial merges, not setup work.

- **Build system:** Cargo workspace with the Rust crate as a C library (`crate-type = ["cdylib", "staticlib"]`). Link the Rust `.so`/`.a` into the existing C++ linker step (Bazel/CMake/Make already present).
- **FFI boundary spec:** A single `ext.rs`/`extern "C"` module with a strict ABI rulebook — no `String`/`Vec`/`&str` across the boundary; only `*const c_char`, `*mut c_void`, explicit lengths, and opaque `Box::into_raw` tokens. This is the single most important discipline.
- **Two test tiers:**
  - *Contract tests:* golden input files (protobuf configs, raw packet captures) captured from the live C++ daemon today, stored as fixtures. These are re-run against Rust verbatim.
  - *Differential fuzzing:* feed identical bytes to C++ and Rust implementations; assert identical outputs (this is how you prove equivalence without a 1:1 rewrite).
- **CI gate:** "FFI audit" — `cargo` + a grep/clang-tidy check that no non-`extern "C"` types cross the boundary.

**Deliverable:** C++ still runs unchanged; Rust crate builds and the contract test harness runs against C++ output. Zero risk.

## 2. Build a "proxy oracle" for verification

Before cutting anything, stand up a **differential testing harness**:

- Capture representative traffic + configs from the running daemon.
- Run each fixture through both the C++ path and the future Rust path; assert output equality (config parse, message framing, connection lifecycle decisions).
- This harness is what makes weekly cuts safe and lets us ship confidently.

## 3. Slice ordering — peel from the edges inward

Order matters. Cut out code with **the least live state and the sharpest contract first**, to build momentum and tooling, then tackle the dangerous stuff once the harness proves it.

| Priority | Slice | Why here | UAF-relevant Rust fix |
|---|---|---|---|
| A (start) | **Protobuf config parsing** | Isolated, pure function, huge fixture set, easy golden tests | No manual `delete`/`new` → no dangling |
| A | **Wire message (de)serialization / framing** | Stateless, byte-in→byte-out, perfect for differential tests | Buffer overflow + use-after-free eliminated by owned `Vec`/`Bytes` |
| B | **Per-connection state machine** (read/parse/emit loop) | Core loop, but each conn is a value | Rc/RefCell or channel-based ownership kills the conn-lifetime UAF |
| B | **Memory pool → typed arena (`rmpc`/`dlmalloc`-free arena)** | Directly replaces the buggy pool | Pool + freed-pointer UAF → explicit arena lifetimes |
| C | **epoll driver** | Touches the scary part last, after harness is trusted | Ownership of sockets via `OwnedFd`/`epoll` no dangling fds |
| C | **Threading / worker pool / shared state** | Final, hardest concurrency | `Arc<Mutex>`/`mpsc`/`tokio` replace raw shared pointers |

Do the **pool** before the **epoll driver**: replacing the arena first removes the single biggest UAF source, and the arena has clean unit tests.

## 4. Rewriting pattern per slice

For each function moved to Rust, follow the same four steps so every week is mechanically safe:

1. **Capture** the current C++ behavior into a golden fixture (if not already captured).
2. **Port** to idiomatic Rust — resist the urge to mirror C++ memory model. Use `Option`/`Result`, owned types, and channels for lifetime; do *not* hand-roll `Box::into_raw` lifetimes.
3. **Dual-run** under the differential harness until outputs match on all fixtures + fuzzing.
4. **Cut over** the FFI redirect in C++, deploy as a canary, watch the new metrics.

## 5. Keeping it shippable every week

- **Each slice is a reversible branch** (one per week) merged to main. The C++ side still builds and runs independently; Rust is opt-in behind a feature flag until its slice is proven.
- **Roll-forward, not rollback risk:** because it's additive via FFI, a bad slice is turned off by a config flag, not a risky revert.
- **Weekly definition of done:** builds green, contract tests pass on C++ and Rust, canary deployed, metrics nominal, *then* promote.
- **Keep C++ compiling the whole time.** Don't delete the C++ function until Rust passes and is live.

## 6. Concrete weekly roadmap (12-week skeleton)

- **W1:** Build system + FFI rulebook + contract-test harness + CI FFI audit.
- **W2:** Config parser (protobuf) + its golden tests; differential harness live against C++.
- **W3:** Message framing/serialization layer.
- **W4:** Memory pool → typed arena (first big UAF removal); pool tests.
- **W5:** Per-connection state machine.
- **W6:** First canary rollout of {config + framing + pool}; production metrics.
- **W7:** epoll driver.
- **W8:** Threading/worker pool + shared state (`Arc`/channels).
- **W9–W10:** Remaining glue, auth/feature modules, full protocol coverage in differential tests.
- **W11:** Remove C++ feature flag, delete deprecated C++ code, lock the ABI.
- **W12:** Cleanup, docs, decommission C++ build path, post-mortem on UAF remediation.

(Adjust width to team size; a careful team does 1–2 slices/week.)

## 7. How this kills the UAFs specifically

- **Owned values + borrow checker** remove the class of dangling-pointer bugs (no manual `delete`; no double-free).
- **Arena/typed pools** give allocation lifetimes instead of raw free lists.
- **`Arc`/`mpsc`/channels** replace shared raw pointers; no more use-after-free on pooled/reused connections.
- **`OwnedFd` + `unsafe` at the epoll FFI** localizes the last unsound spots behind a documented, minimal unsafe block.
- **Differential fuzzing** catches any residual behavioral divergence before it reaches prod.

## 8. Risks & mitigations

- *FFI unsoundness sneaks in* → enforce the "no non-`extern "C"` types across the boundary" rule in CI; keep every `unsafe` block tiny and documented.
- *Diverging behavior slips through* → the differential harness is the gate; no cutover without a green dual-run.
- *Performance regression* → benchmark the Rust slice vs C++ in CI per slice; FFI cost is bounded by the length-passing rulebook.
- *Scope creep on "the hard parts"* → keep epoll/threads for last and always behind the proven harness.

---

Want me to scaffold the actual Cargo workspace + the W1 FFI rulebook and contract-test harness as real files in `/work`? I can create those now (I just can't write via my read-only tools — I'd need a write tool or you can tell me the exact repo layout to target).

### Answer H

I don't have file-write access in this session, so here's the plan in full — it's self-contained and ready to paste into the repo as `MIGRATION.md`.

---

# Incremental C++ → Rust Migration Plan: 40k-line epoll Daemon

## 0. Guiding principles

1. **Strangler fig, not rewrite.** Never a "big-bang switch." Every week the daemon compiles, passes tests, and ships from a single binary that mixes C++ and Rust.
2. **Move boundaries, not guts, first.** Port leaf modules with narrow interfaces before touching the epoll loop, which is the scariest code in the codebase.
3. **Differential testing is the safety net.** Both implementations run in parallel where cheap (shadow mode, packet replay) until they agree.
4. **The use-after-free class of bugs is the forcing function.** Rust's borrow checker kills the entire bug class *in ported code*; the win compounds. Track crash rate per component to prove value each week.

---

## Phase 0 — Foundations (Weeks 1–2)

**Goal: zero behavior change, infrastructure only.**

- **Toolchain/CI:** Add Rust toolchain (pinned via `rust-toolchain.toml`), cargo build step in CI, `#![deny(unsafe_op_in_unsafe_fn)]`, clippy, `cargo-deny` for supply chain, `cargo-fuzz` scaffolding. Build must be hermetic (vendored deps or locked registry mirror).
- **FFI bridge decision — use the `cxx` crate**, not autocxx or hand-rolled headers:
  - Rust exposes a stable `extern "C"` surface; C++ calls into it. Direction of dependency: **C++ → Rust**, one-way. This keeps the C++ side "dumb caller" and lets the Rust side grow.
  - Alternative if the team resists cxx: thin `extern "C"` shims with C header stubs. Avoid `bindgen`-generating C++ headers into Rust for the *porting* phase — it drags C++ assumptions in. (You can revisit bindgen for read-only constants later.)
- **Baselines & telemetry:**
  - Run the daemon under ASan/UBSan in a staging lane and a fuzz lane *before* any porting; record the current crash signature inventory (this validates your UAF hypothesis and gives you a regression list).
  - Add metrics: connection churn, messages/sec, p50/p99 latency, RSS, and **crash rate by component** if you can attribute crashes to subsystems (log tags or signal handlers).
- **Define the memory strategy now (don't port pools yet):**
  - Keep the custom pools in C++ for now. In Rust, start with the system allocator, then swap in **mimalloc or jemalloc** crate — usually faster than the bespoke pools and eliminates a whole category of pool-lifetime bugs.
  - The custom pools are a candidate for *deletion*, not translation. Punting them is a feature of the plan, not a failure.
- **Golden harness:** Build a **packet-replay / record-replay harness**: capture real traffic (pcap or app-level frame logs), replay deterministically against a daemon instance, compare outputs byte-for-byte. This is your week-over-week proof of equivalence.

**Deliverable:** CI green, replay harness working, ASan baseline recorded. Nothing ships behaviorally different.

---

## Phase 1 — Port the config & control plane (Weeks 3–5)

Lowest risk, highest confidence-builder. The protobuf config layer is pure data transformation — ideal first Rust module.

**Week 3: Config parsing/validation.**
- Port protobuf config → internal typed config structs to Rust (using `prost`).
- C++ calls the Rust validator via FFI at startup. Keep the old C++ parser behind a flag for one release; compare parsed outputs in CI (both parsers must produce identical normalized config — a cheap, high-value differential test).
- Ship with the Rust path as default, C++ as fallback flag.

**Week 4: Stats/metrics/logging sinks.**
- Port the metrics aggregation and structured logging to Rust. These are read-mostly, side-effect-light, and heavily exercised. Bugs here are loud, not silent.

**Week 5: Protocol framing / codec (the pure parts).**
- Port message encode/decode (framing, checksums, protobuf serialization) to Rust. This is *pure logic* — no sockets, no lifetimes, trivially unit-testable and fuzzable with `cargo-fuzz` / AFL++.
- Differential-test every frame against the C++ codec on the replay corpus.

**Weekly ship ritual (from here on):** one module ported, feature-flagged, differential-tested on the replay corpus, canary-deployed to 1% of fleet for ≥48h, then 100%. Rollback = flip the flag.

---

## Phase 2 — Stateless logic extraction (Weeks 6–9)

Pull business logic out of the connection-handling spaghetti into Rust modules that take inputs and return outputs. The C++ keeps owning sockets; Rust owns *decisions*.

- **Rate limiting / quota / policy decisions** → Rust. Pure functions: `(request_state) -> allow/deny`. Easy to fuzz, easy to diff.
- **Session state machine (the pure transitions)** → Rust. Model connection lifecycle as a data-driven state machine; C++ drives it, Rust computes transitions. This is where UAF bugs love to hide (dangling session pointers), so isolating the state machine in Rust removes the pointer hazard.
- **Serialization of wire structures** → Rust with `prost`, validated against replay.

By end of Phase 2, a large fraction of the 40k lines is Rust *logically*, even though C++ still owns the event loop.

---

## Phase 3 — The event loop: the hard part (Weeks 10–16)

Two viable strategies. **Recommend Strategy A** unless the team is deeply experienced with tokio.

### Strategy A (recommended): Keep epoll in C++, migrate connection handling beneath it
- Introduce a Rust-side **connection handler API**: C++ epoll loop receives an fd + event, calls `rust_handle_event(conn_id, event, buf)`. Rust owns per-connection state (which now can't be use-after-free'd because it's Rust-owned).
- The C++ epoll loop shrinks to a thin dispatcher over time.
- **mio** crate is the natural bridge if you want Rust to eventually own the `epoll` calls directly while keeping the same edge-triggered semantics — this lets you migrate the loop *without* adopting tokio's runtime, avoiding a second big change at once.

### Strategy B: Adopt tokio and port the loop
- Bigger single step, but converges on the idiomatic target. Only choose this if you can afford a longer parallel-run window and have tokio experience.
- If chosen, do it *after* Phase 2 so the loop is calling into mostly-Rust logic already.

**Week-by-week in Phase 3:**
- Wk 10–11: Rust connection-state structs + handle-event FFI; C++ dispatches to Rust for a *single* connection type (lowest-traffic one).
- Wk 12–13: Shadow-run both handlers on the same fd events in staging; assert identical state transitions on replay.
- Wk 14–15: Flip the low-traffic connection type to Rust-only in canary. Watch crash-rate and latency dashboards.
- Wk 16: Extend to the next connection type. (This is deliberately slow — the loop is where regressions hurt.)

---

## Phase 4 — Finish & delete (Weeks 17+)

- Port remaining connection types one at a time using the Phase 3 pattern.
- **Delete the custom memory pools** once Rust-owned state is the norm; switch Rust allocators to mimalloc/jemalloc and benchmark.
- Remove C++ fallback flags after two clean releases.
- Final cleanup: strip dead C++, reduce the binary to Rust core + thin C++ epoll shim (or fully Rust if Strategy B).

---

## Risk controls (apply every week)

| Risk | Mitigation |
|---|---|
| Silent behavior drift | Replay-corpus differential tests gate every merge; byte-exact output comparison |
| FFI ABI/UB bugs | `cxx` typed boundaries; ASan/UBSan in CI on the mixed binary; fuzz the FFI surface |
| Latency regression from FFI overhead | Benchmark hot paths each week; batch FFI calls (pass buffers, not per-byte) |
| Rollback needed | Feature flag per module; canary → 1% → 100% with 48h soak |
| Team skill gap | Phase 0 includes Rust onboarding; pair C++ authors with Rust reviewers; keep ported modules small and reviewable |
| "Half-ported" zombie code | Strict rule: a module is either fully C++ or fully Rust behind a flag — never two live implementations of the *same* logic in prod long-term |

## Success metrics to report weekly
- Lines ported / % of daemon in Rust
- Crash rate (especially UAF signatures) — expect monotonic decrease
- p50/p99 latency delta vs. baseline
- Replay-diff pass rate (must be 100%)
- Open fuzz findings

---

### Why this ordering works
Config/codec/state-logic first buys you the FFI bridge, the differential harness, and team confidence on *boring* code before you touch epoll. By the time you reach the event loop (Phase 3), the dangerous pointer-owning logic is already in Rust, so the loop migration is mostly about *wiring*, not *re-deriving semantics*. That's what keeps it shippable weekly instead of stalling for a quarter.

Want me to adapt this to a specific constraint — e.g., hard deadline, team size, or whether you'd rather jump straight to tokio (Strategy B)?

### Answer I

I have enough context. Since the workspace is empty and this is a planning task, I'll deliver the plan directly.

## Incremental C++17 → Rust migration plan for the network daemon

Below is a week-by-week plan that keeps the daemon shippable every release while steadily eroding the C++ footprint and eliminating the use-after-free class of bugs.

---

### 1. Strategy in one line

Keep the C++ binary as the **shippable spine** and add a **stable C-ABI layer**, then rewrite one subsystem at a time into Rust and swap it in behind that boundary. The product never changes shape, so every week produces a shippable binary — the boundary just moves.

```
   external clients / config / logging
                        │
        ┌─────────────────┴──────────────────┐
        │  C++ spine  ◄── FFI (C ABI, no C++ types) ──►  Rust subsystems
        │  (event loop, lifecycle, config load,   │     (started as stubs,
        │   connection accept, shutdown)           │     grown one at a time)
        └─────────────────┴──────────────────┘
                        │
                  real network sockets
```

**Why this kills UAF:** Rust code cannot express or hit a use-after-free — ownership and lifetimes are checked at compile time. The old C++ UAFs live behind FFI where they still exist, so the *new* code is UAF-proof and the old code is progressively removed rather than rewritten in place.

---

### 2. The shippable seam — the C-ABI contract

The whole plan hinges on a **dumb, stable C ABI** that never changes shape. Treat it as a versioned API surface.

Rules that make weekly shipping safe:
- **No C++ types cross the boundary.** Only `void*`, `uint32_t`, fixed arrays, and plain-struct "fat pointers" (`{ptr,len}`) cross FFI.
- **Ownership is explicit per call.** Every function states who owns the argument and who owns the result (documented as "caller frees"/"callee owns"). This is exactly where the current C++ UAFs leak, so making it explicit is the first defense.
- **Strings are `{const char*`, `size_t`}`, and the string outlives only the call** — or is explicitly freed with a companion `*_release` function. Never leak `std::string`/`String` across the line.
- **Errors are an enum + optional `void* result`**, not exceptions across FFI. Exceptions never cross.
- **Stringly-typed handles for long-lived objects** (connections, buffers, config): the daemon hands Rust a `conn_id: u64` and looks things up in its own tables. Rust never holds a raw C++ pointer past a call.

Skeleton of a single contract point (to be generated and frozen):

```c
// FFI contract, frozen as v1 of the boundary
typedef struct { const char* data; uint32_t len; } rust_str;

// Caller owns the returned connection handle; free with daemon_conn_release.
int64_t daemon_conn_new(const rust_str* addr);

// callee borrows *self for the duration of the call only.
rust_str daemon_conn_read(int64_t self, void* scratch_buf, uint32_t cap, uint32_t* out_len);

void daemon_conn_release(int64_t self);
```

Deliverable this sprint: a `ffi/` directory with the generated header, a Rust `#[repr(C)]` mirror crate, and a doctests-file proving each contract point.

---

### 3. Build & CI that compiles both languages every commit

Two build trees that share one test matrix, so "shippable" is machine-enforced.

- **Keep building the C++ daemon** with its current system (CMake/Make). Do **not** switch CI to Rust until the C++ subtree is a thin shim.
- **Add a Rust workspace** (`Cargo.toml`) that builds the FFI shim crate (`ccbi`) plus the subsystem crates. The shim crate declares `#[no_mangle] extern "C"` functions and is linked into the existing C++ binary via a static lib.
- **One Makefile/CMake target** that links Rust static libs into the C++ binary (`target/release/libccbi.a` linked last). Shipping target unchanged.
- **CI gates:**
  - `cargo fmt`, `cargo clippy -D warnings`, `cargo build`.
  - **FFI fuzzer** (libFuzzer/`cargo test`) over every contract point — this is where UAF, OOB, and mismatched-ownership in the shim get caught before merge.
  - **ABI guard**: a committed `abi_hash.txt` = hash of the C header + `cbindgen` output. Any accidental change to the contract fails CI until reviewed. This is the single most important safety net for weekly incremental shipping.
  - Existing C++ test suite still runs; new Rust tests run in the same pipeline.

---

### 4. Concurrency model — map before you rewrite

The daemon is epoll-driven. **Do not rip out the event loop first.** Decide the Rust concurrency model per subsystem so you don't inherit C++ threading footguns:

- **Event loop stays C++/epoll** initially (it's the UAF-rich core and tightly coupled). New code plugs in via a registered callback the C++ loop calls — no Rust touching `pollfd`/fds until a subsystem is fully owned by Rust.
- **For Rust-owned subsystems, prefer explicit `tokio` async** for network handlers; map "one connection = one task" to C++ "one connection = one object", but note the difference (Rust can drop the task cleanly → no dangling ref → no UAF).
- **Shared state = `Arc<T>` + `Mutex/RwLock`**, never raw shared pointers. The C++ side's shared-ownership UAFs die here by construction.

---

### 5. Migration ordering — decouple, then demote

Order by **(coupling × value × UAF risk)**, highest first. Do **decoupled leaf modules** before the tangled core.

1. **Protobuf config parsing (week 1–2).** Pure, offline, low coupling, high value. Use `protobuf`/`prost` in Rust, validate config there, return an opaque config handle. Near-zero runtime risk; immediately removes a whole class of parse bugs.
2. **Connection/request buffer pool (week 3–4).** Replace the custom memory pool — this is a primary UAF source. Rust owns arena/`mmap`-backed pools; C++ hands byte ranges as `{ptr,len}` that are validated on return. Eliminates pool-use-after-free.
3. **Per-message protocol codec (week 5–6).** Stateless transform of buffers — easiest to verify, good first "real" rewrite.
4. **Authentication / auth-token lifecycle (week 7–8).** Where leaks and double-frees live; Rust ownership removes the class.
5. **Metrics, logging adapters, health checks (week 9–10).** Thin, isolated, high visibility.
6. **Accept loop + connection lifecycle (week 11–12).** The last, hardest core. Only now is the event loop thin enough to move to Rust/`tokio` if desired.
7. **Event loop teardown → `tokio` (optional, post-core).** Do only if the thin shim makes it low-risk.

Each step: stub in Rust → stub serves read path → grow to full path → A/B test → promote.

---

### 6. The weekly iteration template (repeatable)

Every week follows the same loop so shipping is mechanical:

1. **Pick one subsystem slice**; freeze its contract point in `ffi/`.
2. **Rust stub** implementing the exact C ABI (returns canned ok/empty).
3. **Link into C++ binary**, gate behind a **feature flag + dark-traffic ratio** (start 0% → 1% → 10% → 100%).
4. **Tests:** unit + the point's FFI contract test + property tests (round-trips, invariant checks).
5. **Observability:** new metrics per subsystem (latency, error rate, drop count) + a dash.
6. **Rollout & rollback:** flag flips both ways in <1 min; the C++ path is still the fallback, so rollback is just flipping the flag back.
7. **Freeze the hash** of the contract; commit.

**Definition of done each week:** CI green (both trees), FFI fuzzer clean, dark-traffic at target ratio with no regression vs. C++ baseline, `abi_hash` committed, and the C++ code that *was* that subsystem marked `// OBSOLETE: rust-<subsystem>` with a removal date.

---

### 7. Testing & behavior-parity strategy

- **Golden/property tests:** feed identical inputs to the C++ path and the Rust path, assert equal outputs (for stateless codecs/config/validate). This is the strongest parity guarantee.
- **Chaos/dark traffic:** route a growing percentage of live traffic through Rust; alert if error rate or p99 diverges from C++ baseline.
- **The FFI fuzzer** over the contract is non-negotiable and runs on every commit — it is what makes weekly shipping safe across a language boundary.
- **Deterministic regression suite** for the old UAF repros, now expected to *never fire* in Rust-owned code.

---

### 8. Risk management & rollback

| Risk | Mitigation |
|---|---|
| FFI boundary drift causes UAF in the shim | `abi_hash` CI gate + fuzzer on every commit |
| Ownership confusion across the line | Fat-pointer + explicit ownership comments on every contract; review checklist |
| Rust rewrite changes behavior subtly | Golden tests + dark-traffic A/B + flag rollback |
| Core event loop is too coupled to move | Leave it C++ longest; rewrite inside-out via callbacks |
| Performance regressions in Rust | Per-subsystem p99 metric + alert vs C++ baseline |
| Team over-rewrites too fast | Ordered by coupling; stub-first, grow slowly |

---

### 9. End state

- C++ survives only as a thin lifecycle/shim layer, then shrinks to nothing.
- **Zero use-after-free possible in Rust code** — the class is structurally eliminated, not merely fixed.
- Shipping is **flag-driven and reversible every week**; the C++ path is always the fallback until the very last core rewrite.

---

**Fastest first move for next week:** set up the dual build (keep C++ building, add Cargo workspace), generate `cbindgen` header into `ffi/`, add the `abi_hash` + FFI-fuzzer CI gates, and start with the **protobuf config parser** as week-1 slice.

Want me to scaffold the actual repo for week 1 (Cargo workspace, `ffi/` header, `cbindgen` config, and the CI `abi_hash`/fuzzer gates)?

### Answer J

I don't have file-write or shell tools available in this session (only read/grep/find/ls), so I'll deliver the plan directly here. This is the complete migration plan:

---

# Incremental C++17 → Rust Migration Plan

**System:** ~40k LOC network daemon — epoll event loop, custom memory pools, protobuf config. **Driving problem:** recurring use-after-free (UAF) bugs. **Constraint:** ship every week, no big-bang rewrite.

## Core strategy: Strangler Fig, C++ stays host

The C++ binary remains the process and the epoll host for the entire migration. Rust modules slide in behind a C ABI facade, one slice at a time, each behind a runtime feature flag with a C++ fallback. "Done" means *the UAF bug class is eliminated*, not "100% Rust" — a thin C++ epoll shim may remain permanently, and that's an acceptable outcome.

**Key diagnosis first:** your custom memory pools are almost certainly amplifying the UAFs. Pools recycle freed memory quickly, so dangling pointers hit *valid-but-wrong* data → silent corruption and heisenbugs instead of crashes. Two consequences:

1. **Week-1 win, independent of Rust:** add quarantine/poisoning to the existing pools — delay reuse of freed blocks, fill with a canary pattern, verify on alloc. This converts silent corruption into immediate, reproducible crashes under ASan. This is the single highest-leverage change you can make.
2. The pools disappear naturally as code moves to Rust ownership (later, optionally replaced by a scoped arena or mimalloc — custom allocators are rarely worth it without profiling evidence).

**FFI direction:** C++ calls into Rust (not the reverse) for Phases 1–2. Use `cxx` or `cbindgen` + `extern "C"`. This keeps the proven event loop intact while Rust grows. The event loop migrates last (Phase 3), and only if the data says it's worth it.

---

## Phase 0 — Safety net & foundations (Weeks 1–2)

*Nothing migrates yet. Make bugs findable and the toolchain ready.*

1. **Sanitizers in CI + staging:** ASan + UBSan on every PR; TSan for event-loop threads. Triage every finding.
2. **Pool quarantine/poisoning** (above). Target: every historical UAF now reproduces deterministically.
3. **Regression harness:** every known UAF crash → an ASan-gated test. This suite gates every migration PR forever.
4. **Inventory & heat map:** module dependency graph, LOC per module, and crash-hotspot analysis from the bug tracker. Identify where UAFs cluster (near-certain: connection/session state + pool-allocated buffers). This picks the Phase 1/2 targets.
5. **Build integration:** wire `cargo` into the existing CMake/Make build (corrosion or FetchContent). One command builds the whole daemon; CI runs C++ and Rust tests together.
6. **FFI bridge scaffold:** stand up a hello-world Rust module end-to-end behind a flag. Prove the pipeline before any real code.
7. **Golden/characterization tests:** capture current C++ outputs on production-like inputs (redacted captured traffic) for each module slated for migration. These become the differential-test oracle.
8. **Benchmarks:** latency/throughput/memory baseline, so FFI overhead is measurable, not argued.

**Exit gate:** staging ASan-clean (or triaged), UAFs reproducible, hello-world FFI module merged behind a flag, baseline recorded.

---

## Phase 1 — Pure-logic leaves (Weeks 3–6)

*Migrate modules with no I/O and no lifetime entanglement. Prove the bridge, build team muscle, ship real value.*

Targets, in order:

| Module | Why it's safe | Validation |
|---|---|---|
| **Protobuf config parse + validate** | Pure function: bytes → validated config. Keep `.proto` as single source of truth; generate both C++ and Rust (prost) | Dual-run: parse with both, diff, serve C++, log mismatches |
| **Protocol codecs** | Encode/decode as pure functions over buffers | Differential fuzzing C++ vs Rust |
| **Checksums, rate limiting, stats/metrics** | Small, no pointers, no I/O | Golden tests + fuzz |

Mechanics per module:
- Runtime flag, default C++.
- **Dual-run + diff logging** for stateless logic — this is your equivalence proof.
- **Canary ramp:** 1% → 10% → 50% → 100%, auto-rollback on SLO violation (crash rate, p99, error rate).
- Fuzz the Rust implementation (`cargo-fuzz`/libFuzzer) *and* differential-fuzz against C++.

**Exit gate:** config + codecs + stats at 100% canary with **zero diff mismatches for ≥1 week**; FFI overhead <2% p99 on migrated paths; UAF regression suite green.

---

## Phase 2 — Connection/session state machines (Weeks 7–12)

*The UAF epicenter, and the real payoff. Per-connection state and buffer lifetimes move to Rust.*

**Design:**
- Rust owns connection state as a struct behind an **opaque handle** (`ConnHandle`). C++ holds the handle — never the internals.
- C++ epoll loop stays host: registers fds, receives events, calls Rust callbacks (`conn_on_readable(handle, buf)`). Rust owns the semantics.
- **Explicit paired create/destroy** (`conn_new`/`conn_free`); tests assert handle count returns to zero (leak detection).
- Pool-allocated connection objects replaced by Rust-owned allocations; the C++ pool serves only unmigrated code.

**Why this kills the bug class:** once connection state is a Rust struct, "use after free" becomes "use of an invalidated handle" — a value with a documented lifetime, borrow-checked inside Rust and debug-asserted at the boundary. The heisenbug class doesn't get fixed; it gets *structurally impossible* in migrated code.

**Mechanics:** migrate one connection *class* at a time (control-plane first, data-plane later). Shadow-run where feasible; canary by connection class otherwise. MIRI on boundary tests in CI. Every PR gated on the ASan UAF suite.

**Exit gate:** ≥80% of connection state Rust-owned; **UAF reports → 0 for 4 consecutive weeks**; pool usage confined to unmigrated modules; crash rate ≤ baseline.

---

## Phase 3 — Event loop (Weeks 13–18)

*Riskiest migration; do it last — and be willing not to do it.*

**Decision gate:** after Phase 2, audit the remaining C++ (epoll loop, timers, signals, shutdown). Is it a bug source or entangled with migrated code?
- **Yes** → rewrite the loop in Rust (`mio`, or raw epoll via `nix`). C++ shrinks to a bootstrap shim: parse args, init, hand off to Rust `main`. Order: fd dispatch → timers → signals → graceful shutdown (drain, flush, exit).
- **No** → keep the C++ epoll loop as a **permanent thin shim** dispatching to Rust handlers. This is a valid, documented end state. Do not rewrite for purity.

If rewriting: shadow-run the new loop on a mirrored/subset listener (compare outcomes without serving), canary per listener/port, kill switch reverts to the C++ loop. Exit gate: graceful shutdown tested under load; no p99 or connection-drain regressions.

---

## Phase 4 — Cleanup (Week 19+)

- Delete every dead C++ path — dead code is a maintenance and safety liability.
- Retire the custom pools; remaining C++ hot-path users move to mimalloc/jemalloc unless profiling proves the custom pool earns its keep.
- Remove flags that have been at 100% for ≥4 weeks (the C++ fallback goes with them).
- Post-mortem: what did Rust actually catch? Feed findings back into any remaining C++.

---

## Weekly-shippability mechanics (apply every phase)

- **Trunk-based, flag-guarded.** Every migration merge lands on main behind a runtime flag, default C++. No long-lived migration branches.
- **Friday rule:** if a step isn't shippable by Friday, the flag stays off; work continues behind it. Every weekly release contains the latest stable state.
- **No half-states in production.** Every merge is one of: fully C++, fully Rust behind a flag, or dual-run-with-diff.
- **Kill switch per component**, config-driven — revert without redeploy.
- **Timeboxed fallback deletion:** a C++ path is deleted only after its Rust replacement has run at 100% for ≥4 weeks. This is what prevents permanent double-maintenance.
- **Scope control:** freeze new C++ features in modules slated for migration.

## FFI safety rules (CI- and review-enforced)

1. All `unsafe` confined to one `ffi` module per crate; two reviewers required on FFI code.
2. No raw pointers across the boundary except opaque handles with documented ownership and lifetime.
3. **Panics never cross the boundary:** `catch_unwind` at every `extern "C"` entry → log → safe error code.
4. No `Send`/`Sync` assumptions across the boundary without explicit thread-affinity documentation (epoll loops are typically single-threaded or per-thread — state which).
5. `cargo-geiger` + unsafe audit in CI; MIRI on all boundary tests; `clippy::undocumented_unsafe_blocks` denied.
6. Value semantics by default across the boundary; borrowed slices/arenas only after profiling justifies them.

## Testing strategy

- Golden/characterization tests captured **before** each migration.
- Differential testing: identical input → C++ vs Rust, compare.
- Differential fuzzing: libFuzzer/cargo-fuzz against both implementations.
- ASan-gated UAF regression suite on **every** PR.
- MIRI on all FFI boundary tests.
- Integration: full daemon with Rust modules enabled, replaying captured traffic scenarios.
- Load tests: p99 latency + connection drain under load vs. Phase 0 baseline.

## Metrics

| Metric | Target |
|---|---|
| UAF/ASan reports per week | → 0 (the whole point) |
| Crash rate, p99 latency, error rate | ≤ Phase 0 baseline at all times |
| Diff mismatches in dual-run | 0 before any flag flip |
| FFI overhead on migrated paths | <2% p99 |
| % connection state Rust-owned | Track per phase gate |
| Weeks ending without a shippable release | 0 |

## Risks & mitigations

| Risk | Mitigation |
|---|---|
| FFI overhead in hot paths | Migrate whole subsystems, not per-call; batch boundaries; benchmark from Phase 0 |
| Permanent double-maintenance | Hard 4-week timebox on C++ fallback deletion (above) |
| Team Rust skill gap | Start with pure-logic leaves; pair on FFI code; training in Weeks 1–2 |
| Scope creep / rewrite temptation | Hard phase gates: no Phase 2 work before Phase 1 is stable in prod for 1 week |
| Event-loop rewrite fails | It's last and optional; thin C++ shim is an accepted end state |
| Migration stalls mid-week | Friday rule + flags: unfinished work simply stays dark |

## Rough timeline (2–4 engineers, ~25–30k migratable LOC)

| Weeks | Phase | Ships |
|---|---|---|
| 1–2 | 0: Safety net | ASan CI, pool quarantine, UAF repro suite, FFI scaffold |
| 3–6 | 1: Pure logic | Config, codecs, stats in Rust behind flags |
| 7–12 | 2: State machines | Connection classes in Rust; **UAF class eliminated** |
| 13–18 | 3: Event loop | Rust loop *or* documented thin shim |
| 19+ | 4: Cleanup | Dead code deleted, pools retired |

Value ships from **week 3**; the motivating bug class is structurally dead by **week 12**; full cleanup by ~month 6.

---

If you can point me at the actual daemon repo (it isn't in `/work`), I'll ground this in reality: map the real modules, find where the UAFs cluster, and turn Phases 1–2 into a concrete module-by-module worklist with the FFI facade signatures already sketched.

### Answer K

# Incremental C++ → Rust Migration Plan

## Guiding principles

- **Never stop shipping.** Every week the binary improves; no "feature freeze weeks."
- **Rust owns memory safety at boundaries, not the whole program.** Each migrated module eliminates a class of bugs; the rest of the system still relies on the C++ safety net.
- **Fix forward, don't rewrite in place.** The recurring use-after-free (UAF) bugs tell you where the dangerous code lives; migrate those edges first *after* stabilizing.

---

## Phase 0 — Stop the bleeding (Week 1–2, pure C++)

You can't safely migrate while UAFs are landing in prod. Cheap wins first:

1. **Run a debug/ASAN build in CI and staging continuously.** `-fsanitize=address,undefined` on every PR. Triage the backlog; anything ASAN reports this week gets fixed this week.
2. **Turn off the custom memory pools** in debug builds (`malloc` + ASAN redzones instead). Pools that hide lifetimes are likely a root cause; you want them visible during the migration.
3. **Add leak/lifetime guardrails**: `clang-tidy` rules, `cppcheck`, valgrind smoke tests on the event loop.
4. **Write down the ownership model**: for each struct that has been UAF'd, add a header comment documenting who owns it and for how long. This becomes the contract for the Rust port.

**Exit criteria:** zero known UAFs open, ASAN green in CI for 2 consecutive weeks.

---

## Phase 1 — Foundations (Week 2–4)

Set up the interop scaffolding so migration is boring later.

1. **Build system**: CMake stays as the top-level driver; add a CMake ExternalProject/custom-command that runs `cargo build` and links `libdaemon_rs.a`. C++ → Rust is a library link; Rust never calls back into C++ directly in this phase.
2. **FFI policy — C ABI only, no C++ types across the boundary.** Rust exposes `extern "C"` functions with primitive/pointer types and opaque handles. Use a `#[repr(C)]` handle table in Rust; C++ holds `u32`/`void*` ids.
3. **Ownership rule at the boundary:** C++ owns its data while calling in; Rust never stores a borrowed C++ pointer across the call. If Rust must retain state, it copies. This single rule eliminates the most common port-introduced UAF.
4. **CI:** cargo-clippy, `cargo miri` (fast tests), `cargo audit`, fuzz harnesses (`cargo-fuzz` / `libFuzzer` via C ABI) for every parser. Rust gets the same fuzz coverage C++ had.
5. **Protobuf:** both sides keep generated code; Rust uses `prost`, C++ keeps the existing stubs. Add a schema-compat check so a proto change can't silently break the other side.

---

## Phase 2 — Migrate leaf modules (Week 4–8)

Order: **lowest risk, highest bug density first.** Roughly:

| Order | Module | Why |
|---|---|---|
| 1 | Config parsing / validation (protobuf-adjacent) | Pure logic, no lifetimes, likely fuzz targets |
| 2 | Stats/metrics, logging, utils | Pure, easily diffable against C++ output |
| 3 | Protocol message codecs | Pure functions, great for property tests |
| 4 | Anything with a known UAF that is *not* in the event loop | The whole point |

For each module:
- Port to Rust, expose via the C ABI shim.
- **Differential test**: run both implementations on the same inputs in a test harness and diff outputs.
- Ship behind a runtime flag (`--use-rust-config`), default off → default on after a soak week.

**Weekly shippability:** each module lands behind a flag, so rollback = flip a flag, not a revert-and-redeploy.

---

## Phase 3 — The dangerous middle (Week 8–16)

This is where the custom pools and the epoll loop live. Do **not** port the epoll loop yet.

1. **Replace the custom memory pools module-by-module** with Rust-owned arenas/`Vec`s *underneath* the existing C++ API, one allocator call-site at a time. This is where the UAF class dies — Rust's borrow checker is applied to the exact code that kept biting you.
2. **Extract state machines from the C++ handlers** into Rust structs behind the handle table: connection state, session state, timers. The C++ side keeps the raw fds and calls `rust_conn_handle_event(id, ev)`; Rust owns the logic. This shrinks the C++ surface area weekly.
3. Keep C++ owning the **epoll fd registration** for now — that's the last thing to move.

**Exit criteria:** no custom pools in the hot path; all session/connection logic is Rust; remaining C++ is glue + I/O syscall layer.

---

## Phase 4 — Event loop and syscall layer (Week 16–24)

Two options; pick based on team comfort:

- **(a) Port to `tokio`/`mio`**: replace epoll entirely. Highest payoff, highest risk.
- **(b) Keep epoll in C++, make it a dumb driver**: Rust calls `rust_loop_add_fd`, `rust_loop_wait`, `rust_loop_drain_events`; C++ only does `epoll_wait` and dispatch. Lower risk, keeps the proven syscall layer, and is a shippable end-state on its own.

Recommend **(b) first**, evaluate (a) later with real data. Ship behind the same flag pattern; run both paths in shadow mode on staging (C++ result serves, Rust result logged and diffed) before flipping.

---

## Phase 5 — Removal (Week 24+)

- Delete migrated C++ paths only after ≥4 weeks of Rust-only in prod with no regression.
- Then delete the pools, the shims, and the flags. Keep the differential-test harnesses as regression tests.

---

## Weekly operating rhythm

- **One migration PR per week max** touching a new module; each is flag-gated and revertible.
- **Dashboard**: count of open UAF-class bugs by module — must be monotonically decreasing.
- **Rule:** if a week's migration causes a prod incident, roll back the flag and spend the next week on hardening, not the next module.
- **No feature work in a module being migrated** — freeze it until it's Rust, so you're not porting a moving target.

## Key risks

1. **FFI bugs becoming new UAFs** — mitigated by the C-ABI + copy-at-boundary rule and miri/fuzz in CI.
2. **Perf regressions** from copying at boundaries — benchmark every module port against C++ before the flag flips; hot-path modules (Phase 3) get benchmark gates in CI.
3. **Team split-brain** — one owner per module; the C++ owner owns the port until it's Rust.

The end state: a small C++ syscall driver (or none), Rust core logic and memory management, and the UAF class eliminated at the compiler level rather than by review.

### Answer L

Before the plan, one important fact: `/work` contains no source tree — no `.git`, no `CMakeLists.txt`, no build system, no tests. There is no 40k-line C++ daemon present in this environment (only the agent config under `.home/.pi/`), and the task is planning, not execution. So this is a written plan for the daemon as you described it — the first phase of the plan is precisely about validating these assumptions against the actual repository. I won't invent file names, line counts, or owners that don't exist.

Also note: I have read/search/list tools only — no build or run tools — so the plan is a design + execution document, not a code change. A stable Rust toolchain is present (`/opt/rustup/toolchains/{1.100.1,stable}-x86_64-unknown-linux-gnu`, with cargo/clippy/fmt/miri-adjacent tools), which matters for the CI/dataflow sections below.

---

# Incremental Migration Plan: C++17 Daemon → Rust

## 1. Posture in one paragraph

Strangler-fig, inward-out. The C++ daemon remains the only binary that ships, every week, forever. Rust enters as components behind a typed FFI seam, one component at a time, each proven by differential tests against the C++ behavior, each shipped behind a flag with a rollback path. We never do a big-bang rewrite, never mix allocator ownership across the boundary, and never let a week's release depend on the migration being "done". The exit is: all components Rust, C++ deleted, seam removed.

## 2. Assumptions to validate in Phase 0

These are inferred from your description (40k LOC, C++17, epoll, custom memory pools, protobuf config, recurring UAFs) and must be confirmed against the actual repo:

- Single daemon process (no plugins?), Linux/epoll-only target, deployment via some pipeline (CI/CD, canary or not).
- Custom memory pools are the UAF hotspot (likely the root cause behind the recurring bugs — the plan targets this directly).
- Config is static protobuf files read at startup and on reload; no network-mutated config in the same process lifetime.
- Recurring UAF proofs exist (crash dumps/sanitizer reports); if not, Phase 0 adds instrumentation.
- Team: assumes 2–3 engineers comfortable in both stacks + existing C++ engineers participating in review.
- Weekly ship cadence and rollback machinery already exist; if not, they're built in Phase 0.

If any assumption is wrong, adjust the sequencing (e.g., pools may move earlier or later) — do not run the plan on unvalidated premises.

## 3. Sequencing principle: migrate inward from the leaves

Leaves are stateless/pure; the outer glue is stateful. So dependency order:

```
config parsing → memory pools → codec/protocol → reactor (epoll) → business logic → startup/glue → main
```

Each component migrates as a **whole**, behind a stable ABI, before its dependents move. The business logic never depends on a half-migrated leaf.

## 4. Target architecture

```
daemon/
  C++ (existing, shrinking)          Rust workspace
  ├─ main/startup  ──►  calls       crates/
  │   └─ config loader ◄── FFI       ├─ daemon-core        (types, errors, config primitives)
  │   └─ memory pools ◄── FFI       │  (no unsafe)
  │   └─ codec/protocol ◄── FFI      ├─ daemon-config      (protobuf → typed)
  │   └─ reactor ◄── FFI            ├─ daemon-pool        (arenas/pools, opaque handles)
  │   └─ business logic ◄── FFI      ├─ daemon-codec      (msg encode/decode)
  └─ main                           ├─ daemon-reactor     (epoll via mio/rustix)
                                    └─ daemon-bridge     (FFI surface, extern "C")
```

**Crate layout rules**:
- `daemon-core` and `daemon-config`: pure, `#![deny(unsafe_code)]`, no epoll.
- `daemon-pool`, `daemon-codec`, `daemon-reactor`: `#![deny(unsafe_code)]` in the logic; `daemon-bridge` may allow `unsafe` with per-line justification comments and review gate.
- `daemon-bridge` is the only crate allowed to know about the C++ side; everything else is plain Rust.
- `.proto` files remain the **single source of truth** for config/messages; both stacks generate bindings from the same schema. Never maintain two schemas.

**FFI strategy** (per component):
- Build Rust as a staticlib linked into the daemon binary (`staticlib`; `cdylib` later for plugins). Panics must never unwind across FFI — every `extern "C"` wrapper catches panics and maps them to error codes.
- Use the `cxx` crate for the seam (generates safe C++ wrappers + headers from Rust declarations) — or, at minimum, `extern "C"` + manually maintained headers with careful `#[repr(C)]`. No Rust types cross the boundary by value; only opaque handles, `i32`/`u64`, and C-strings/lengths.
- Opaque handles: `Box<T>` / `Arena<T>` on the Rust side is represented as an opaque pointer + explicit free function. C++ wraps it in an RAII class whose destructor calls the free function. Never hand out raw mutable pointers; all mutation goes through function calls.
- Ownership rule, enforced by code review and CI lint: **memory allocated on one side is freed by the same side.** Rust-allocated buffers are returned to C++ with a `rust_*_free` companion. Never pass a Rust `*mut u8` to C++ for `free()`/`delete`, never let C++ allocate into Rust memory.
- Error model: `Result<T, FfiError>` internally; the FFI returns an `i32` status plus a thread-local error string with a manual free function. No panics, no exceptions, no unwind across the boundary.
- Batch, don't chat: the hot path must not cross FFI per-packet. Prefer `process_events(&[Event]) -> &[Response]` style batch APIs, sized so a full read of a socket batch costs one FFI call. Measure FFI call rate per second in canary.

**Feature-flag gates**: the C++ binary takes `--component=<name>=cpp|rust|canary` and the canary canary defaults. Same flag drives the weekly release checklist. Rollback = one-line flag flip or redeploy of the last-good binary.

## 5. Phase plan

Timeline assumes ~2–3 migration engineers and weekly ship cadence; adjust for your real team. "Ship" = Friday release gate (§8).

### Phase 0 — Baseline & foundations (Weeks 0–2) — *ship gate: no Rust code, but CI + gates green*

- Recon: confirm the actual architecture (epoll usage, pool design, protobuf usage, build system), write **ADR-000** (posture) + ADR-001 (FFI strategy).
- **Baseline capture** (required before touching anything): golden-master fixtures (sample configs → serialized output; recorded socket/message streams), p99 latency, RSS, throughput, current UAF rate from logs/san reports.
- Instrumentation: tracing/logging (existing C++ logging; add lightweight metrics hooks).
- Build the Rust workspace skeleton, `rust-toolchain.toml` (pinned stable; nightly only on jobs that need Miri/sanitizers), `deny(unsafe_code)` lints, `cargo audit`/`cargo deny`, `cargo-semver-checks`, CI job running `cargo check/test/clippy/fmt` on every PR.
- Characterization tests: golden-master harness that runs against the existing C++ binary (output bytes + event stream), committed as fixtures. **This is the single most important deliverable of Phase 0** — every later phase is proven against it.
- ADR: build-system integration (CMake drives `cargo build`; staticlib into the daemon).

**Exit criteria**: CI skeleton green, golden masters committed, latency baseline on record, weekly ship gate established with zero Rust changes.

### Phase 1 — Vertical slice: config loader (Weeks 2–6) — *ship gate: canary-tested Rust config*

First real migration; everything learned here generalizes.

- `.proto` → Rust bindings via `prost` (or the `protobuf` crate if closer type-compat with cpp-protobuf is needed — ADR the choice; if `prost`, record the explicit type-mapping rules: `bytes` vs `string`, map ordering, proto3 `optional` presence).
- `daemon-core` + `daemon-config`: pure, no unsafe; load + validate + serialize through the same schema.
- `daemon-bridge`: `rust_config_load(path) -> (opaque handle | error)`; `rust_config_get(handle, key) -> string`; `rust_config_free(handle)`.
- `cxx` shim + C++ RAII wrapper `RustConfig`.
- Differential test: golden-master serialized bytes + event stream vs C++ loader, plus `proptest` over config shapes.
- Canary: `--component=config=rust` on a canary node; shadow mode (both run, compare outputs) for at least one soak.

**Weekly ship**: each week the release gate proceeds; this release includes the Rust config behind `--component=config=canary`, default = C++.

**Exit criteria**: differential + proptest pass, canary 48h clean, zero new incidents, golden masters byte-identical.

### Phase 2 — Memory pools (Weeks 6–12) — *the UAF fix*

The recurring UAFs almost certainly live here. Migrate the pool subsystem, not just its callers.

- Design ADR: per-scope arenas (`bumpalo`-style for request-scoped batches) + generational indices (`generational-arena` or `slab`) for long-lived objects referenced by handle. Eliminates whole classes of UAF (no dangling `void*`; generational indices detect stale handles).
- Rule: pool memory is allocated/freed only by Rust. C++ code keeps its `void*`-ish pool API behind the shim: `rust_pool_new/alloc/reset/free`, opaque handles, explicit free. No cross-free, ever.
- Canary → migrate all pool clients in C++ via RAII wrappers (`RustPool`, `RustPoolObject(&ptr)` with `Drop`).
- Differential + stress: pool saturation, growth, reset, free-under-load; 24–72h soak; long-run report on allocation counts vs C++ baseline.
- **Exit criteria**: pool UAFs eliminated in canary (zero repro in soak), RSS parity (within a few %), throughput unchanged.

### Phase 3 — Reactor (epoll loop) (Weeks 12–18)

- **Do not** switch to io_uring mid-migration. Keep epoll semantics identical; pin down trigger mode (edge vs level), `EPOLLONESHOT`, `EPOLLET`, re-arm rules — write a parity ADR before writing code.
- Implementation: ` mio` + `rustix` (thin, closest to current design) or `tokio` if the team wants a full async story — ADR it; `mio`/`rustix` is the lower-risk choice for a codebase organized around raw epoll.
- Rust owns: fd registration, event processing, buffer management, epoll registration/deregistration. C++ keeps: business-logic entry points and glue.
- Bridge API: `rust_reactor_register(fd, events) -> handle`; `rust_reactor_poll(events_out, max) -> count`; `rust_reactor_deregister(handle)`. Buffer ownership stays in Rust; C++ gets slices with borrow scope only.
- Differential test: instrument both stacks to record event streams; compare in replay mode. Soak + latency regression (must stay within baseline within a few % p99).
- **Exit criteria**: differential green, latency parity, soak clean.

### Phase 4 — Codec / protocol / business logic (Weeks 18–26)

- One component at a time (e.g., frame decoder, message dispatcher, handlers), each behind a batch FFI API, each proven by golden-master + differential shadow mode.
- Config-reloaded paths, connection churn, flow control — all in `proptest` where possible.
- Delete the migrated C++ code **only** after parity is proven on canary — dead code with two live paths is the classic "migration debt".

### Phase 5 — Outer glue & tail (Weeks 26+)

- Startup sequence, config reload, shutdown, main: last. By now nearly everything is Rust; the C++ binary is a thin shell calling `rust_*_main`-adjacent functions.
- Once the seam has zero C++ callers left, remove the shim and the `cxx` bridge; delete orphaned headers/build flags in the same release (they're dead weight and contain the oldest bugs).
- **Exit criteria**: no Rust components left behind; seam removed; C++ deleted. (This may be trăng-fig complete in 12–24 months; that's fine — Phase 0–4 deliver the risk reduction in the first half.)

## 6. Testing & verification strategy

| Layer | What | Tool |
|---|---|---|
| Characterization | Golden-master fixtures (config bytes, message streams, event sequences) | Phase 0 + committed fixtures |
| Unit/proptest | Pure logic (config, codec, pools) | `proptest`, `criterion` (perf baselines) |
| Fuzzing | Config/parser/codec decode paths | `cargo-fuzz` (libfuzzer), ≥24h continuous CI nightly |
| UB/memory | Pure Rust components | Miri (nightly job), nightly ASan/UBSan jobs, valgrind on Rust side |
| C++ side | Existing suite + ASan/UBSan/TSan at all times | unchanged, plus golden-master harness |
| Differential | Shadow mode on canary: old + new run side by side, outputs compared | weekly canary |
| Soak | 24–72h runs; canary → production rollout | deploy infra |
| Performance | p99 + RSS + throughput vs baseline, every release | release gate |

**The golden-master fixtures are non-negotiable and must be committed before Phase 1 starts.** Without them, the migration has no oracle. Everything else is secondary.

## 7. Build, CI, weekly ship

- **Build system**: CMake remains the driver (it owns the C++ binary); it invokes `cargo build --release` for the bridge staticlib. Reproducible: `Cargo.lock` committed, `rust-toolchain.toml` pinned (stable; nightly pinned only for miri/sanitizer jobs).
- **CI gates per PR**: `cargo fmt --check`, `clippy --deny warnings`, `cargo test`, `cargo deny check`, `cargo audit`, golden-master differential, fuzz smoke (5–10 min), FFI signature check.
- **Weekly ship gate (Friday)**: CI green both stacks → golden masters green → canary on at least one node, 48h → zero P0/P1 → release tag. If the gate fails, ship proceeds with the **last good** binary; the Rust component is flag-disabled in that release. "Ship every week" means the gate is cheap and green most weeks — if a migration week can't ship, the migration is too big.
- **Kill switch**: `--component=<name>=cpp` on the running binary; restart required. Config reload path does not change component selection mid-flight (ship a restart via rolling deploy if needed).
- **Release hygiene**: weekly release = one component advanced + the previous components still flagged on; rollback = redeploy prior tag (binary remains built every week; never delete history).

## 8. Meaning of "shippable every week" — what the release really is

Each weekly release contains:
- C++ stack intact (ships, runs, is the only thing that does).
- Latest Rust component(s) compiled in behind flags, default off.
- Golden masters green for the new component.
- If the gate is red: previous binary tagged as "current".

The weekly cadence is the **verification cadence** — it's what keeps the migration incremental and visible. It is not a deadline for migration completion.

## 9. Risk register

| Risk | Mitigation |
|---|---|
| Semantic drift in epoll/pools/protobuf | Characterization golden masters; differential shadow mode; ADR per component |
| FFI panics/unwinds | `extern "C"` wrappers + `catch_unwind`, never unwind, gate on panics in CI canary |
| Cross-side memory ownership | Rule: one side allocates + frees; opaque handles; RAII wrappers; `deny(unsafe_code)` in logic crates; CI lint |
| Chatty FFI on the hot path | Batch APIs; measure FFI calls/sec; criterion + canary perf |
| Partial-migration complexity | Each component is whole-migrated before its dependents move; C++ code deleted promptly after parity |
| Canary/production theater | Real canary (48h, production-like traffic or replay), not just "tests pass" |
| Team skills | 2–3 engineers cross-trained; monthly enablement; rotate C++/Rust reviewers |
| Dependency churn | Pinned lockfile; `deny(unsafe_code)`; `cargo deny`/`audit` in CI |
| Scope creep | Phase gates with exit criteria; ADRs; "no migration inside a ship week unless it's behind flags" |

## 10. Governance

- **ADR cadence**: one ADR per phase (and per major sub-decision), committed with the code. ADR-000 (posture) and ADR-001 (FFI strategy) in Phase 0.
- **Weekly 15-min sync**: gate result, canary health, UAF repro count, next component.
- **Weekly dashboard**: migrated-component %, UAF repro count, P0/P1 incidents, p99 latency vs baseline, FFI call rate, canary status.
- **Metrics to kill the migration on** (go/no-go): if any week shows new UAFs attributable to the Rust side, or p99 regressing >10%, or canary failure — roll back, fix, re-canary; don't paper over.

## 11. First-week tasks (day 1 → Friday)

1. Confirm the actual repo, branch strategy, build system, deploy pipeline; write ADR-000 (posture) and ADR-001 (FFI strategy).
2. Capture: config golden masters; message-stream traces; p99 + RSS + throughput baseline; list of UAF repro artifacts.
3. Create the Rust workspace, `rust-toolchain.toml`, `deny(unsafe_code)` lints, `cargo deny`/`audit`/`clippy`/`fmt` CI jobs.
4. Write the golden-master harness and commit fixtures.
5. Pick the vertical slice (config loader recommended) and draft its ADR (prost vs protobuf, RAII shape, test plan).
6. Confirm the weekly ship gate: who runs it, what the Friday checklist is, what the flag name is, what rollback means.

## 12. Open questions to resolve before the Week 1 deadline

- Where is the actual C++ source? (Not in `/work` — this plan is a template; Phase 0 must start by locating it.)
- What does the deploy pipeline look like (canary? rolling? manual)?
- Is there an existing soak/load environment?
- Are the custom pools actually the right thing to keep, or can they be replaced wholesale in Phase 2?
- How large is the test suite today? (If golden masters don't exist, Phase 0 takes longer; don't start Phase 1 until they do.)
- How do config reloads and live migration interact (accept-only-on-restart vs rolling-safe selectors)?
- Is there a performance SLO (latency p99, throughput)? If not, baseline becomes the SLO for the first three phases.
- Team: who ships weekly, who owns the migration, when do engineers switch context?

---

**Bottom line.** Don't rewrite the daemon. Stand up the seam, migrate one component at a time (config → pools → reactor → protocol), prove each with golden masters + differential shadow mode, ship it weekly behind a flag, and delete the C++ code only after parity is proven. The first phase buys the oracle and the weekly cadence; the middle phases buy the memory-safety win that's actually driving this.

One honest caveat: given no source tree is present, nothing in this plan is verified against the real codebase — Phase 0 is where it gets validated. If you point me at the actual repo, I can convert this into a concrete, file-by-file week-by-week work order.
