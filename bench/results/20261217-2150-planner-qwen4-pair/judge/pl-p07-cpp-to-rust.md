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

### Answer B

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

### Answer C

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

### Answer D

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
