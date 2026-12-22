# Task an-12-plugin-sandbox

## Prompt

Design a sandbox for third-party plugins in a desktop note-taking app (Linux, macOS, Windows). Facts:
  - Plugins must read and write only files the user explicitly selects in a dialog.
  - Plugins may call exactly one HTTPS API host each, declared in their manifest.
  - A buggy plugin must not freeze the app or use unbounded memory.
  - Plugins are written by unknown authors and installed from a community catalogue.
Choose the isolation technology, then design file access, network access, resource limits, the host
API, and distribution.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. File access by capability handles (open file descriptors/tokens granted by the host dialog), not by path strings; avoids symlink and TOCTOU path tricks
2. Network allowlist enforced by the host (proxy or host-side fetch API), checking the resolved address too; addresses DNS rebinding/redirects to other hosts
3. Resource limits: CPU time via fuel/epoch interruption or OS limits, memory caps, and the plugin can be killed without freezing the UI (separate thread/process)
4. Isolation choice justified (e.g. WASM with WASI capabilities vs OS process sandboxes per platform) with trade-offs across the three OSes
5. Host API designed against confused-deputy abuse: least privilege per plugin, no generic 'run command' or 'read any note' without permission
6. Distribution: signed plugins, catalogue review, update integrity, revocation/kill switch

## Answers

### Answer A

There's no write tool available in this environment (only read/grep/find/ls), and the workspace is empty, so I'll deliver the design directly here as a complete design document.

---

# Plugin Sandbox Design — Desktop Note-Taking App

## 0. Threat model & requirements recap

Plugins come from **unknown authors via a community catalogue** → treat every plugin as **actively hostile**, not merely buggy. Constraints to satisfy:

| # | Requirement | Security property needed |
|---|-------------|--------------------------|
| R1 | Read/write only user-selected files | Capability-based, no ambient FS access |
| R2 | Exactly one HTTPS host, declared in manifest | Egress allowlist enforced host-side |
| R3 | Buggy plugin must not freeze app / use unbounded memory | Isolation + CPU/memory metering + watchdog |
| R4 | Unknown authors, community catalogue | Signing, least-privilege at runtime, supply-chain checks |

The design goal is **defense in depth**: even if the catalogue is compromised or a plugin is malicious, the runtime enforces least privilege regardless.

---

## 1. Isolation technology — **WebAssembly (WASM) via Wasmtime**

Each plugin is a WASM module running in its own Wasmtime instance. The host mediates *every* capability through host functions; WASI provides the base system interface.

**Why WASM wins over the alternatives for these constraints:**

| Option | Memory safety | Cross-platform (one artifact) | Capability model | Tight resource limits | Verdict |
|--------|--------------|-------------------------------|------------------|----------------------|---------|
| **WASM / Wasmtime** | ✅ by construction | ✅ same `.wasm` on Linux/macOS/Win | ✅ capability broker | ✅ linear-memory cap + fuel/epoch | **Chosen** |
| Node worker / V8 isolate (Electron) | ❌ weak boundary (same process; V8 sandbox isn't adversarial-hardened) | ✅ | ❌ none | ⚠️ loose | Rejected as primary |
| Native subprocess + OS sandbox (seccomp / AppContainer / macOS Sandbox) | ✅ | ❌ per-platform native builds | ⚠️ partial | ✅ OS-level | Fallback only |

Key wins: **memory-safe by construction** (kills whole bug classes), **one artifact for all three OSes**, **capability-based** (no ambient authority — a plugin literally cannot touch a file or socket it wasn't handed a capability for), and **hard, portable resource ceilings**. WASI p2 + a custom host function surface covers exactly the capabilities a note plugin needs (file I/O, HTTP, KV state) without granting POSIX.

**Trade-offs acknowledged:** WASI maturity is still evolving; no full POSIX; native-library plugins would need a different path. That's acceptable here because the required capability set is small and host-mediated.

**Fallback:** if a plugin must be native (perf / native libs), run it as a separate OS process wrapped in an OS sandbox (seccomp-notify on Linux, `sandbox_init`/Seatbelt on macOS, AppContainer + Job Object on Windows) with the same broker semantics. This is more complex and platform-specific, so it's the escape hatch, not the default.

### Architecture

```
┌────────────────────────── App (host process) ──────────────────────────┐
│  Plugin Manager   Capability Broker   Egress/HTTP Proxy   Watchdog     │
│        │                 │                    │               │        │
│   ┌────┴────┐      ┌─────┴─────┐       ┌──────┴──────┐   ┌────┴────┐   │
│   │ Wasmtime │◄────►│ grants +   │◄────►│ host allow-  │   │ epoch/  │   │
│   │ instance │ funcs│ quotas     │      │ list + TLS   │   │ fuel    │   │
│   │ (1/plugin)│     └───────────┘       └─────────────┘   └─────────┘   │
│   └─────────┘                                                            │
│      Plugin WASM (untrusted code)                                        │
└──────────────────────────────────────────────────────────────────────────┘
```

---

## 2. Manifest

A signed `manifest.json` declares identity and the *only* capabilities the plugin may ever request. The host rejects any runtime request outside this manifest.

```jsonc
{
  "id": "com.example.spellcheck",
  "name": "Spellcheck",
  "version": "1.2.0",
  "publisher": "ed25519:<pubkey-fingerprint>",   // pinned at install
  "entrypoint": "spellcheck.wasm",
  "permissions": {
    "network": { "host": "api.example.com", "port": 443, "scheme": "https" }, // exactly one
    "files":   { "scope": "user-selected", "modes": ["read", "write"] },        // never ambient
    "storage": { "kv": true },
    "resources": {
      "maxMemoryMB": 128,
      "cpuBudgetMs": 200,        // per invocation
      "wallClockMs": 5000        // hard kill ceiling
    }
  }
}
```

Rules enforced by the host:
- **Exactly one** network host; any second host → hard reject.
- File scope is always `user-selected`; there is no manifest path that grants ambient FS.
- Resource limits are the *upper bound*; the broker may impose stricter per-call limits.

---

## 3. File access (R1)

**No ambient filesystem access.** The WASM fd table starts empty and the plugin has no raw file I/O — every file operation is a host function that checks a capability table.

Flow:
1. Plugin calls `host.openFile(grantId, mode)`.
2. Host resolves `grantId` → a **FileGrant** the user created via a native file dialog. Host **canonicalizes** the path (resolve symlinks, normalize), re-verifies it matches the grant, and checks mode.
3. Host opens the file itself and returns an **opaque handle id** (never a raw fd the plugin could reuse or pass to another plugin).
4. `read`/`write`/`close` operate by handle id; the broker verifies the handle belongs to *this* plugin and is in its grant set.

Safety properties:
- **Path-traversal proof:** canonicalize before compare; reject `..`, symlinks out of scope, and UNC/alternate data streams. A grant for `/notes/a.md` never reaches `/notes/a.md/../../etc/passwd`.
- **Scope precision:** user can grant a single file *or* a directory prefix; host records exactly what was granted.
- **Revocation:** grants are authoritative and revocable at runtime; revoking invalidates outstanding handles immediately.
- **No cross-plugin leakage:** handles are per-plugin; a plugin cannot touch another plugin's grants.

---

## 4. Network access (R2)

**No direct sockets.** WASM is built without `wasi-sockets`; the only network path is the host function `host.httpRequest(...)`, which the **Egress Proxy** validates before any connection is made:

- Enforce `scheme == https`, `host == manifest.host`, `port == 443`. Anything else → reject.
- Host performs TLS + certificate validation (optionally cert pinning per publisher).
- Per-plugin **rate limit + request quota**; response bodies are **size-capped** so a plugin can't exhaust memory via a giant response.
- Requests are async with a timeout; the UI thread never blocks.

Because the allowlist is a single host enforced host-side *before* egress, a malicious plugin physically cannot reach a second host or a non-HTTPS endpoint.

---

## 5. Resource limits (R3)

Three independent ceilings, all enforced by Wasmtime / the broker:

| Limit | Mechanism | Effect on violation |
|-------|-----------|---------------------|
| **Memory** | Wasmtime `MemoryConfig` max pages (default 128 MB, per manifest) | Allocation beyond cap traps inside the instance — app never OOMs |
| **CPU** | **Epoch interruption** (host bumps epoch on a timer) + optional **fuel metering** for deterministic accounting | Plugin is interrupted when it exceeds its CPU budget |
| **Wall clock** | Per-invocation timeout in the broker | Instance is torn down (store dropped) on timeout |

**Watchdog:** if a plugin exceeds any budget or hangs, the host drops its Wasmtime instance — the crash/hang is contained to that instance; the app and other plugins are unaffected.

**No freeze:** all host API calls are async with timeouts and run off the UI thread; a slow/busy plugin can never block the note-taking UI.

---

## 6. Host API

A small, capability-gated surface. Every call is validated against the capability table, metered, and timed out.

```
Files      openFile(grantId, mode) → handleId
           read(handleId, len) / write(handleId, bytes) / close(handleId) / stat(handleId)
Network    httpRequest(method, path, headers, body)   // proxied, single-host enforced
Storage    kv.get(key) / kv.set(key, val) / kv.delete(key)   // scoped per plugin
Events     onNoteChanged(cb) / emit(event)            // read-only note signals
Logging    log(level, msg)                            // rate-limited, scrubbed
```

Design principles: **capability-gated** (no call works without the right grant), **metered** (counts against CPU/memory/network quotas), **timed out** (no unbounded work), **scoped** (KV is per-plugin; events are read-only).

---

## 7. Distribution & supply chain (R4)

- **Signing:** each plugin ships as `plugin.wasm` + `manifest.json`, signed by the author with **ed25519**. The app **pins the publisher key at install** and verifies the signature on every load. Catalogue compromise alone can't ship unsigned/mis-signed code.
- **Catalogue controls:** automated scanning, publisher reputation, version pinning, and a **revocation list** (key or version revoked → refused at load).
- **Least privilege at runtime regardless of catalogue trust** — the manifest is a request, the broker is the authority.
- **Update flow:** verify signature → check revocation → **show the user a capability diff** (e.g., "now requests network to a new host") before applying.
- **Blast radius:** even a fully compromised plugin is confined to its declared single host, its user-granted files, and its resource ceilings.

---

## 8. Summary of decisions

1. **Isolation:** WASM via Wasmtime, one instance per plugin, capability broker in the host. (Native-process + OS-sandbox as fallback.)
2. **Files:** no ambient access; user-dialog grants → canonicalized FileGrants → opaque per-plugin handles; traversal-proof; revocable.
3. **Network:** no sockets; host-proxied `httpRequest` enforcing exactly one manifest HTTPS host on :443, with quotas and size caps.
4. **Resources:** memory cap + epoch/fuel CPU budget + wall-clock timeout + watchdog; all async so the UI never freezes.
5. **Host API:** small, capability-gated, metered, timed-out surface.
6. **Distribution:** ed25519-signed plugins, pinned publisher keys, revocation list, capability-diff on update, runtime least-privilege independent of catalogue trust.

This satisfies R1–R4 with defense in depth: the runtime enforces least privilege even against a malicious author or a compromised catalogue.

### Answer B

# Plugin Sandbox Design — Desktop Note-Taking App

## 1. Isolation technology: WebAssembly (Wasmtime)

Plugins run as **WASM modules in an embedded Wasmtime runtime, one instance per plugin**, inside the app's own process.

| Option | Verdict |
|---|---|
| Node `vm` module / bare JS eval | Rejected — documented escape vectors, no memory or CPU isolation |
| Separate process + OS sandbox (seccomp/Sandbox/Job Objects) | Viable but painful cross-platform; macOS needs signed code + entitlements for every plugin; weaker CPU/memory determinism |
| Renderer/extension process (Electron-style) | Rejected — shares trust domain, one bug can reach app state |
| **WASM (Wasmtime + WASI)** | **Chosen** — uniform across Linux/macOS/Windows, no OS sandbox needed, deterministic CPU limits via fuel, hard memory caps, capability-based file access by construction |

Rationale against the facts:
- **Unknown authors:** WASM is memory-safe by construction; a plugin cannot touch app memory or the host OS except through explicitly imported host functions.
- **No freezes / bounded memory:** fuel and linear-memory limits are enforced by the runtime, not by trusting plugin code.
- **Cross-platform:** identical sandbox semantics on all three OSes; no per-platform sandbox machinery.

Plugin authors write TypeScript (or Rust/Go); the toolchain compiles to a `wasm32` module. Only the compiled `.wasm` and manifest are shipped — no interpreter or JIT is given to untrusted code.

## 2. File access

Plugins never receive paths. The host is the only actor that can touch disk:

1. **User-initiated grants.** The app opens a native file picker; the user selects a file (or folder for folder-grant plugins). The host records a **capability**: `{pluginId, grantId, path, resolvedPath, mode: read|write}`.
2. **WASI preopened directories.** For folder grants, only the selected directory is preopened in the WASI context; the plugin cannot reach anything else. For single-file grants, the plugin gets no filesystem import at all — it uses the host API (§5) with a capability token.
3. **Canonicalization discipline.** The host resolves symlinks, stores the real path, and re-validates the resolved path against the grant on *every* operation (guards against the file being replaced/moved mid-session).
4. **Revocation.** Grants are listed in the app's permission UI, revocable at any time; revocation takes effect on the next call. Per-plugin access is never shared with other plugins.
5. **Writes.** Write-mode grants are requested explicitly and confirmed by the user. Large writes go through the host with size caps so a plugin can't fill the disk through the app.

## 3. Network access

- The WASI context **imports no sockets**. The only network primitive is a host function: `plugin_fetch(pluginId, token, method, url, headers, body) -> Response`.
- **Allowlist enforcement:** the host parses the URL and requires the hostname to exactly match one of the hosts declared in the manifest (scheme `https`, default port; no userinfo tricks; IP literals must resolve and be checked against the allowlist).
- **SSRF defense:** the host resolves DNS itself and rejects private/link-local/loopback ranges, and re-checks every redirect hop against the allowlist (redirects disabled by default, opt-in per host).
- **Limits:** per-plugin rate limit (e.g. 30 req/min), request body ≤ 1 MB, response ≤ 8 MB, 15 s timeout, concurrency ≤ 4 per plugin.
- The host issues TLS (system trust store), so plugins never see or configure certificates; no `http://`, no raw TCP, no WebSockets in v1.

## 4. Resource limits (buggy plugin containment)

Enforced by Wasmtime, per plugin instance:

| Limit | Mechanism | Default |
|---|---|---|
| CPU | **Fuel metering** — instance is interrupted when fuel expires | 20M instructions per host call; refilled per call, not per session |
| Wall clock | Host watchdog; cancels the fuel/epoch interrupt if a call exceeds deadline | 10 s per call |
| Memory | Wasmtime linear-memory max | 64 MB (configurable in manifest up to 256 MB) |
| Stack | WASM stack limit | 1 MB |
| Output | Response/log/storage write size caps | 8 MB / 64 KB / 1 MB |
| Threads | None available (single-threaded WASI) | — |

Failure semantics: a trap, OOM, or timeout **kills only that plugin's instance**. The app shows "Plugin X crashed / is rate-limited," marks it degraded, and restarts it lazily on next use. Repeated crashes → plugin auto-disabled with a notification. The app process is never exposed to a plugin fault path, and host functions are called with validated arguments (no untrusted pointer/length assumptions since WASM can't produce them).

## 5. Host API

A narrow, versioned, capability-token-based RPC over a flatbuffer/JSON boundary (host calls in, host functions imported):

- **`file.read/grantId`, `file.write(grantId, data)`** — operate only on tokens the host handed out; host re-validates grant.
- **`net.fetch(...)`** — as §3.
- **`storage.get/set/delete`** — per-plugin key-value store inside app data dir (namespace = plugin ID); caps per key and per plugin.
- **`log.info/warn/error`** — rate-limited, prefixed with plugin ID, viewable in a diagnostics panel.
- **`app.onEvent(...)`** — subscription to whitelisted lifecycle/edit events (e.g. `noteOpened`, `appStarted`); event payloads are minimal DTOs, never raw app state.
- **Contributions (declarative, manifest-driven):** commands, menu items, note-editor transforms (e.g. markdown extensions), settings pane. Contributions are validated against a schema and executed by the host — the plugin can't inject arbitrary UI code.

Design rules: every call is asynchronous with cancellation; the API is versioned with a compatibility window; there is no import for time, randomness beyond a seeded CSPRNG, environment variables, process spawning, or clock access beyond `performance.now()`-style monotonic tick.

## 6. Manifest & distribution

**Manifest (signed, schema-validated):**
```json
{
  "id": "com.example.spellcheck",
  "version": "1.2.0",
  "api": "host-api@1",
  "entrypoint": "plugin.wasm",
  "network": { "hosts": ["api.spellcheck.example"] },
  "permissions": { "files": "on-demand", "storage": "1mb" },
  "limits": { "memoryMB": 64, "cpuPerCallMs": 10000 },
  "contributions": [ ... ]
}
```

**Distribution pipeline:**
1. Author builds → produces `plugin.wasm` + `manifest.json`.
2. Author signs a digest of both with an **Ed25519 key**; the key is registered with the catalogue.
3. **Community catalogue**: an index of signed packages; the index itself is signed by the catalogue operator. Installation requires: valid author signature, hash match, index entry present.
4. **Catalogue review (lightweight, automated):** manifest schema check, host-allowlist sanity (no bare IPs / known-bad hosts), contribution schema check, static scan of the WASM for suspicious imports.
5. **Install:** package extracted to a read-only, app-owned directory; nothing executes until the user enables the plugin. Enabling triggers a **permission prompt** listing network hosts and storage caps. File grants are requested at first use, by the user, in the picker.
6. **Updates:** downloads are signature-verified the same way; updates require the same permissions re-approval only if the manifest's permissions grew. Users can pin versions.
7. **Abuse response:** the catalogue index carries a revocation list; the app checks it at startup and on each install/update, and can force-disable a plugin (kill switch) without waiting for an app release.

## Summary of trust boundaries

- **Untrusted:** plugin WASM code. Can only do what its imports allow.
- **Trusted (app):** file dialog, capability store, HTTP client, storage, event broker, signature verification.
- Every privileged action is a host function call that is authenticated by plugin identity, authorized against manifest + user grants, and rate/size limited — so a buggy or malicious plugin is confined to its fuel, its 64 MB, its allowlisted host, and the files the user explicitly picked.

### Answer C

# Plugin Sandbox Design — Desktop Note-Taking App

## 1. Isolation Technology (choice)

**Chosen: each plugin is a WebAssembly module (`.wasm`) executed in a dedicated, per-plugin host process (a small Rust binary, `pluginhost`), itself locked down with OS-level sandboxing as defense in depth.**

Why this combination:

| Requirement | How it's met |
|---|---|
| Unknown authors, cross-platform | WASM is data, not code — identical semantics on Linux/macOS/Windows, zero kernel surface. No three-way divergence of sandbox code. |
| No raw file/network access | WASM has no syscalls. Every I/O is a host-API call, so file and network policy is enforced in one place, in our own code. |
| Can't freeze the app | Plugin runs in its own process. A freeze only freezes that process; the app kills it via heartbeat timeout. The main process never runs plugin code. |
| Bounded memory/CPU | WASM linear memory is an explicit, capped allocation; host time-slices calls; OS limits are a second wall. |

**Alternatives considered and rejected:**
- *Native processes + OS sandbox only* (user namespaces/seccomp on Linux, `sandbox-exec` on macOS, Job Objects/AppContainer on Windows): correct but requires maintaining three divergent sandbox layers, and untrusted native code keeps the full syscall surface, demanding a per-OS seccomp allowlist.
- *Embedded browser per plugin (CEF/WebView2)*: heavy; browser network policy is coarse-grained (no per-host restriction), and it carries its own attack surface.
- *WASM in-process (wasmtime inside the app)*: wasm is fault-isolated (OOB reads trap, don't crash the host), but a hung plugin loop can't be killed from another thread of the same process — you'd risk taking the app down. A separate process is needed for killability, so in-process gains nothing.

**Architecture (per plugin session):**

```
┌─────────────────────────────────────────────────────────┐
│  Main app (Electron/Tauri/native, own process)          │
│  • native file dialog  • grant store (keychain)         │
│  • launches pluginhost, authenticates over IPC          │
│  • heartbeat watchdog (kill after 500 ms silence)       │
└──────────────────────────────┬──────────────────────────┘
                               │ IPC (unix socket / named pipe, one-time token)
                               ▼
┌─────────────────────────────────────────────────────────┐
│  pluginhost (our Rust binary, per plugin, sandboxed)    │
│  • wasmtime instance (memory cap 512 MiB)               │
│  • host API: fs_* / http_fetch / timers / log           │
│  • path registry: opaque IDs only                       │
│  • single-host network policy                          │
└───────────────────────┬─────────────────────────────────┘
                        ▼
          ┌───────────────────────┐
          │ plugin.plugin.wasm    │  ← unknown author's code,
          │ (data, no syscalls)   │    no OS access at all
          └───────────────────────┘
```

---

## 2. File Access

**Rule: plugins ever see opaque path IDs, never real paths.**

1. **Grant via native dialog.** The main app shows the OS-native file picker. The user selects files and/or directories, each with an explicit read / write scope checkbox.
2. **Grant store.** Grants are persisted per (plugin, version) in an OS-encrypted store (Keychain / Credential Manager / libsecret). Re-prompted on first launch and whenever the manifest changes. Grants are revocable from settings.
3. **Handoff over IPC.** The app sends absolute paths to `pluginhost` over the authenticated IPC channel — the only entity that ever sees raw paths is the main app.
4. **Path registry.** The host canonicalizes each path (resolves symlinks) and assigns opaque IDs:
   - `fs_list_dir(id) → [{id, name, kind, size, mtime}]`
   - `fs_read_file(id, offset?, length?) → bytes`
   - `fs_write_file(id, bytes) → bytesWritten`
   - No delete, no rename, no path string in any API.
5. **Containment enforced per call.** On every operation the host re-resolves ID → canonical path and verifies it is still inside a granted root (prefix match on the canonical form). Symlinks that escape the grant are rejected — this closes the classic symlink-escape.
6. **Operational limits.** 25 MiB per file operation, ≤1000 open files, 1 GiB write quota per granted directory per session, to bound disk and memory.
7. **Scope discipline.** Writes only to paths granted with write scope; read-only grants can never be written.

---

## 3. Network Access

**Rule: exactly one host, enforced by the host, not the plugin.**

- The manifest declares exactly one `apiHost` — a hostname (no wildcards, no IPs, no ports, no subdomain tricks).
- The only network API is `http_fetch`. Before any request is issued, the host verifies:
  - scheme is `https`, port is 443 (no explicit ports, no IP literals)
  - host matches `apiHost` exactly (case-insensitive)
  - redirects only to the same host (cross-host redirects rejected)
  - proxies disabled (system proxy env vars ignored)
  - strict TLS validation (no self-signed certs, no verification bypass)
- **Limits:** 30 s timeout, 10 MiB response cap, ≤4 concurrent connections, ≤100 req/min, ≤50 MiB/min per session.
- **Defense in depth:** the host process is the *only* network client (its OS-level sandbox permits nothing else), and the WASM module has no network capability at all — so the manifest host is the sole reachable destination, by construction.
- Optional hardening: the manifest may carry an SPKI pin for `apiHost` (catalog-signed) so the app can pin the API's certificate.

---

## 4. Resource Limits

| Resource | Limit | Mechanism |
|---|---|---|
| Plugin memory | 512 MiB | wasmtime linear-memory max + OS limit (below) |
| CPU | 1 core | Linux: cgroup `cpu.max=100000/100000`; macOS: `RLIMIT_CPU` hard cap; Windows: `SetProcessAffinityMask` to 1 core |
| Wall-clock per call | 10 ms slice, 5 min hard cap per long operation, cancellable by user | Host time-slicing of wasm execution + `request_cancel()` |
| Total session CPU | 60 min (macOS) / cgroup (Linux) / affinity (Windows) | `RLIMIT_CPU` / cgroup / affinity |
| Processes | 1 per plugin | `pids.max=1` (Linux); host does not fork |
| Session deadline | 30 min, user-cancellable | Host timer + app cancel message |
| Timers | ≤1000, interval ≥10 ms | Host-managed, no raw `timer` syscalls |

**OS-level locking down of `pluginhost` (defense in depth):**
- **Linux:** new user+mount namespaces, cgroup v2 (`memory.max=512M`, `cpu.max=100000/100000`, `pids.max=1`), seccomp-bpf allowlist of the syscalls wasmtime needs, optional AppArmor profile.
- **macOS:** `sandbox-exec` profile generated at launch — file read/write only for the granted paths (dynamic profile), no other file access; `setrlimit(RLIMIT_AS, 512M)` + `RLIMIT_CPU`.
- **Windows:** Job Object with `JobObjectMemoryLimit=512M` and `JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | NO_INHERIT`; 1-core affinity; no seccomp equivalent, so the WASM boundary is the primary control and the Job Object the second.

**Freeze containment:** the host sends a heartbeat to the main app every 100 ms. If the app sees silence for 500 ms (infinite loop or hang), it kills the process. The app's UI never blocks on plugin work; all plugin calls are asynchronous over IPC.

---

## 5. Host API

Everything the plugin can touch is in this table. The manifest declares which groups it may use; the host rejects calls to undeclared APIs.

```
fs        list_dir(id) → [ {id, name, kind, size, mtime} ]
          read_file(id, offset?, length?) → bytes
          write_file(id, bytes) → bytesWritten
http      fetch(url, method, headers?, body?) → {status, headers, body}
time      now() → epoch ms
          setTimeout(cb, ms) / setInterval(cb, ms)   // host-managed
log       log("info"|"warn"|"error", msg)
session   reportProgress(pct)
          requestCancel() → bool
          getGrantMeta() → {readCount, writeCount}    // no paths
```

- All fallible functions return a typed `Result`; wasm traps (OOM, abort) are caught by the host and reported to the app as a plugin error.
- Buffers are `Uint8Array`s across the boundary — no string-based path or URL leakage.
- Errors from the host are opaque to the plugin (no stack traces, no file system metadata beyond what's granted).

**Main app ↔ pluginhost IPC:** unix socket (Linux/macOS) or named pipe/localhost socket (Windows), authenticated with a one-time random token passed at spawn. Message schema is fixed: `grant`, `cancel`, `log`, `status`, `kill`. No raw bytes from the plugin to the app.

---

## 6. Distribution

**Model: a community catalogue is the trust root; the app embeds its public key and verifies everything.**

**Package contents** (per plugin, per version):
```
manifest.json   ← signed by the catalogue key
plugin.wasm     ← signed, sha256 in manifest
assets/         ← optional, hashed in manifest
```

**`manifest.json`:**
```json
{
  "name": "markdown-lint",
  "version": "1.4.0",
  "wasmSha256": "…",
  "apiHost": "api.markdownlint.dev",   // the one allowed host
  "apiVersion": "≥2.1",
  "minAppVersion": "3.2.0",
  "apis": ["fs", "http", "time", "log"],
  "fileScopes": ["read", "write"],
  "author": "…", "license": "MIT", "description": "…"
}
```

**Flows:**
1. **Catalogue** (`https://plugins.notetapp.example.com`, HTTPS, SPKI-pinned by the app) serves versioned packages. Authors submit packages; the catalogue signs each with its Ed25519 key (author key + catalogue co-signature gives attribution and revocation).
2. **Install:** app downloads the package → verifies catalogue signature + wasm hash → shows a **permission summary** ("This plugin may call `api.markdownlint.dev` and read/write files you select") → user confirms → installed to the app data dir (`~/.NoteApp/plugins/<name>@<version>/`).
3. **Run:** at every launch the app re-verifies signature + hash (detects tampering).
4. **Updates:** app checks the catalogue for new versions (signature-verified); user confirms, optional auto-update.
5. **Revocation:** the catalogue publishes a revocation list (short TTL, checked at launch); revoked plugins are disabled and the user is told.
6. **Moderation:** catalogue shows ratings, report counts, and download counts; reported plugins are reviewed before re-listing.
7. **Developer mode:** "load local plugin" for testing — no signature check, but the *identical* sandbox applies (no trust advantage).

**Why compiled WASM only (no source execution):** unknown authors → the security boundary is the API surface, which is only meaningful if the code cannot call the OS directly. Source may be published alongside for peer review, but it is never executed by the app.

---

## 7. Threat Model (what this stops)

| Threat | Defense |
|---|---|
| Malicious plugin reading the user's whole disk | No raw paths; host containment check per call; symlinks canonicalized |
| Plugin exfiltrating notes to an attacker | Only `apiHost` reachable, host-enforced; rate/size limits; no other network |
| Plugin crashes/freezes the app | Separate process; heartbeat watchdog; app never runs plugin code |
| Plugin exhausts memory/CPU | 512 MiB wasm cap + OS limit; 1-core cap; per-call time budget; session deadline |
| Malicious/compromised catalogue | Ed25519 signatures verified against embedded root key; TLS pin; hash check at every launch |
| Symlink escape / path traversal | Canonicalize-then-contain on every operation; IDs only |
| Plugin learning where files live | Paths never exposed — only IDs and names |

The key design property: **the host API is the entire security boundary.** The OS sandbox, WASM, and process isolation are all layers *around* that boundary, so a bug in one layer doesn't hand the plugin the filesystem or the network.

### Answer D

# Plugin Sandbox Design for a Desktop Note-Taking App

## 1. Isolation technology: WebAssembly (WASM) runtime

Run every plugin as a **WASM module** inside an embedded runtime (e.g., Wasmtime or WasmEdge, or a thin layer like Extism). Each plugin gets its own instance with:

- **No WASI** — no `syscalls`, no sockets, no filesystem access from inside the sandbox. Every capability is an explicit host function.
- **Linear memory capped at N MB** (e.g., 128 MB) — hard, runtime-enforced limit; unbounded allocation traps cleanly.
- **Fuel metering** (instruction counting) — a tight loop can't run forever; the host interrupts it and returns a budget-exceeded error.
- **Single-threaded per instance** — no thread-safety bugs to audit.

Why not alternatives: Electron sandboxed renderers are cross-platform but weaker against untrusted code (shared JIT, fuzzy CPU limits); raw OS process sandboxes (seccomp/Seatbelt) are brittle across the three platforms. WASM gives one uniform, capability-based model on Linux/macOS/Windows.

If plugins must be written in JS, compile JS→WASM (QuickJS embedded as a module) and keep the same host boundary. Fallback option: V8 isolates with `--max-old-space-size` + a watchdog thread, but WASM is stronger.

## 2. File access

The plugin **never** receives paths or file handles it can open itself.

1. The **host** shows the native file picker (outside the sandbox).
2. On user selection, the host resolves and canonicalizes the path, then **opens the file itself** and registers it in a handle table.
3. The plugin receives an **opaque capability token** (a small integer ID). All file I/O goes through host functions like `file_read(token, offset, len)`.
4. The handle records: canonical path, mode (read/write), size cap, and optional expiry. The host re-checks mode and size on every operation; a stale path check happens at grant time.

This satisfies "only files the user explicitly selected" and eliminates TOCTOU/path-traversal attacks because the sandbox never sees a path.

## 3. Network access

- The manifest declares exactly **one HTTPS host** (e.g., `api.example.com`).
- The sandbox exposes only `http_request(token, method, path, headers, body)`. There are no raw socket primitives.
- The **host-side network proxy** enforces the allowlist: it resolves the declared hostname itself (DNS pinning), verifies the TLS certificate matches that host, and rejects anything else — even if the plugin tries to encode a different URL or IP in the request.
- Per-plugin request quota (e.g., 60 req/min, 1 MB body) enforced by the host.

## 4. Resource limits

| Resource | Mechanism |
|---|---|
| Memory | WASM linear-memory page cap per instance; trap on exceed |
| CPU | Fuel metering per call + a host watchdog thread that cancels runaway calls; the app UI thread is never blocked (calls run on a worker thread) |
| Data crossing the boundary | Max serialized size on every host-function arg/result (bounded copy) |
| Concurrency | Max N active plugins; extras queued |
| Disk | Per-plugin storage quota via host KV/file APIs |

## 5. Host API

Small, capability-based, audited surface — no generic "exec" or "filesystem" escape hatches:

- `notes.search / read / write` — scoped to the user's note workspace
- `kv.get / set` — plugin-private storage, quota-limited
- `settings.get` — read-only, namespaced to the plugin
- `events.subscribe` — scoped event bus (e.g., note-changed)
- `notify` — user-visible notifications (rate-limited)
- `http_request` — as above, bound to the manifest-declared host

Every call is validated for type/size in the host, logged for audit, and subject to per-API quotas.

## 6. Distribution

- Packages are **signed archives** (Ed25519) containing the `.wasm` module + `manifest.json`; the catalogue publishes signatures and checksums; the app verifies both before install and before every update.
- The **manifest** declares: name, version, API-version range, entrypoint hash, the single network host, and requested capabilities.
- On install, the user sees and approves the capability list (e.g., "network: api.example.com", "storage: 5 MB").
- Catalogue submissions require manifest review and signature verification; plugins are pinned to a compatible host API version so sandbox guarantees can't silently change under an old plugin.

**Summary:** WASM runtime + capability tokens for user-picked files + host-enforced single-host HTTPS proxy + fuel/memory caps + a tiny audited host API + signed catalogue packages. Each of the four facts maps to a hard, enforceable boundary rather than a convention.

### Answer E

# Plugin Sandbox Design — NoteApp (cross-platform note app)

## 1. Decision summary

| Concern | Choice |
|---|---|
| Isolation technology | **WebAssembly (WASM)** module, run in a **dedicated supervised child process** per plugin, with OS-level limits as backstop |
| Runtime | Wasmtime (audit-tracked) with threads disabled; Wasmer as lighter alternative |
| File access | Host-implemented FFI; user-selected paths granted as **opaque handles**; no raw paths ever reach the plugin |
| Network access | Single host-provided `http.fetch` (HTTPS only); manifest declares exactly one host; strict URL policy |
| Resource limits | 512 MiB WASM memory cap + OS rlimit/job object; CPU budgets enforced by supervisor sampling + OS CPU limits; per-op and per-session I/O quotas |
| Host API | Closed JSON-RPC surface (`fs.*`, `http.fetch`, `log`, `clock`, `random`, `ui.*`); no other system access |
| Distribution | Signed `.plugin` packages (Ed25519) from a community catalogue over HTTPS; signature + manifest policy verified on install **and every load** |

---

## 2. Threat model

- **Untrusted plugin code** (arbitrary, buggy, or malicious; any language the author compiles to WASM).
- **Hosts the plugin runs on**: Linux, macOS, Windows — different OS sandboxing primitives, so the security boundary must be uniform.
- **Trust anchors**: the app binary itself (signed, from the vendor), the catalogue (pinned public key), the user (explicit file grants).
- **Goals**: (a) plugin cannot freeze or OOM the app; (b) plugin touches only user-selected files; (c) plugin talks only to one declared HTTPS host; (d) catalogue supply chain is verifiable and revocable.

---

## 3. Isolation technology: WASM in a supervised child process

### 3.1 Why WASM + separate process

| Requirement | How it's satisfied |
|---|---|
| Memory safety (no crashes of the app) | WASM is a memory-safe language: no pointer arithmetic into host memory, no buffer overflows, no use-after-free. The plugin's heap is its linear memory, fully owned by the runtime. |
| Unbounded memory | Runtime hard-caps linear memory (512 MiB, page-granular growth). OOM → trap → instance aborted. OS rlimit/job object caps process RSS as backstop. |
| No freezing | Plugin never runs on the UI thread — it's a child process. A busy loop is detected by CPU-time sampling and **killed** (SIGKILL). UI stays responsive; error is shown. |
| Closed file/network API | WASM has zero native access. The only ways out are the host FFI, which the supervisor implements with policy. |
| Cross-platform uniformity | One runtime, one API, one process model — no seccomp/Seatbelt/AppContainer divergence in the primary boundary. |
| Unknown authors | No dynamic code generation in WASM (no `eval`/`Function`), deterministic binary, small attack surface, trivially signed. |

### 3.2 Alternatives considered (rejected)

- **JS engine (V8/QuickJS) in-process**: GC heap grows unboundedly until caps; long GC pauses can freeze UI if in-process; dynamic code (`eval`) available to untrusted authors; weaker bounds.
- **Native subprocess + OS sandboxes only (seccomp / Seatbelt / AppContainer)**: works, but requires three divergent sandbox stacks, and every language still needs an FFI layer — same work as WASM, with less uniformity and no built-in memory safety.
- **Containers (bubblewrap/firejail)**: too heavy for per-plugin lifecycle, inconsistent on Windows.
- **WASM in-process (worker thread only)**: a busy loop cannot be preempted — the thread can't be killed safely, so "must not freeze / unbounded" degrades to "UI still responsive but core starved". The separate process removes this entirely.

### 3.3 Process model

```
┌────────────────────────────────────────────────────────────┐
│ NoteApp (main process)                                     │
│  • UI thread (never touches plugin code)                   │
│  • Plugin Manager: supervisor, grants, policy, audit log   │
│  • Owns the real filesystem + TLS stack (the only process  │
│    with real I/O for plugins)                              │
└────────────────────────┬───────────────────────────────────┘
                         │ unix socket (POSIX) / named pipe (Windows)
                         │ JSON-RPC 2.0, length-prefixed, ≤16 MiB/msg
┌────────────────────────┴───────────────────────────────────┐
│ noteapp-plugin-host (child process, one per plugin)        │
│  • Wasmtime instance: linear memory ≤512 MiB, no threads   │
│  • Translates plugin FFI calls → JSON-RPC to supervisor    │
│  • seccomp/Seatbelt/job object: only IPC syscalls allowed  │
│  • Empty env (except socket path), empty read-only cwd     │
└────────────────────────────────────────────────────────────┘
```

- The supervisor creates the socket (private temp path, `0600`); the child is spawned with only that path in its environment.
- All plugin I/O flows: **plugin (WASM) → plugin host → IPC → supervisor → real file/network**. The child process has no filesystem or network privileges at all — the supervisor is the only gate. (Optional optimization later: pass file descriptors via `SCM_RIGHTS` to avoid copy overhead for large notes.)

### 3.4 Defense-in-depth around the child process

- **Linux**: seccomp-bpf allowlist (`send/recv/close/mmap/mprotect/madvise/brk`), cgroup v2 `memory.max` + `cpu.max`, `RLIMIT_CPU`.
- **macOS**: Seatbelt sandbox profile + `RLIMIT_AS`/`RLIMIT_CPU`.
- **Windows**: job object with `JOB_OBJECT_LIMIT_MEMORY` + `JOB_OBJECT_LIMIT_SWRITCHING`; no other privileges.

---

## 4. File access

### 4.1 Grant model — opaque handles, explicit dialog

1. Plugin calls `fs.request_access(mode, purpose)`; `mode` ∈ `{read, write}`, `purpose` is a human-readable string (e.g., "Read notes to build weekly summaries").
2. Supervisor pauses the plugin and opens the **native file/folder picker** (NSOpenPanel / Win32 dialog / GTK-`xdg`).
3. User picks files/folders. Supervisor shows a confirmation summary: selected paths + read/write mode. User approves.
4. Supervisor creates a **grant**: a set of (resolved path, mode) pairs, each with an opaque ID. The plugin receives only grant IDs and fds — **it never sees a path string**.
5. Plugin uses handles for all operations; the supervisor resolves them.

Properties:

- **No path discovery**: the plugin cannot enumerate the filesystem, guess paths, or open anything outside its grants. `fs.list_dir` only works on granted directories.
- **Manifest-gated**: `fs.request_access` only works if the manifest declares `files:read` / `files:write`; the install summary discloses this.
- **Revocable**: user can revoke any grant from plugin settings; handles are invalidated immediately and in-flight operations fail.
- **Re-consented on update**: any plugin update revokes all grants; the plugin must request them again.

### 4.2 Escapes prevented (all checked by the supervisor, on resolved paths)

- `..` traversal, absolute paths, and names resolved outside the grant root → rejected.
- **Symlinks**: resolved before the containment check; a symlink escaping the grant root is rejected.
- `fs.create`/`fs.delete` operate only inside a granted root; deletion is logged to the audit log.
- Writes are done to a temp file + atomic rename; partial writes can't corrupt the target note.

### 4.3 Audit log

The supervisor records every fs operation (op, resolved path, bytes, timestamp) and every network request (URL, bytes, timestamp). The user sees a "Recent activity" view in plugin settings — important for transparency with unknown authors.

---

## 5. Network access

### 5.1 Single-host policy

- Manifest declares exactly one host: `"api": { "host": "api.example.com" }`. No network permission and no declared host ⇒ zero network access (no `http.fetch` at all).
- The only network entry point is host-provided `http.fetch(method, url, headers, body)`. The plugin has no sockets, no DNS, no WebSocket, no plain HTTP.
- Supervisor validates every URL before the request:
  - scheme must be `https`, port 443;
  - host must **exactly** match the declared host (case-insensitive, trailing slash ignored);
  - IP literals, other hosts, and subdomain wildcards are rejected;
  - TLS verified against the system CA bundle (no custom CAs; optional certificate public-key pin in manifest for stricter authors).
- This means the plugin can exfiltrate note data **only to the host the user already saw at install time** — that's the residual risk, mitigated by full transparency (see §5.3).

### 5.2 Network quotas (per plugin instance, per session)

| Limit | Value |
|---|---|
| Request body | ≤ 5 MiB |
| Response body | ≤ 5 MiB |
| Rate | ≤ 10 req/s, ≤ 100 req/min |
| Session volume | ≤ 100 MiB total |
| Timeouts | 5 s connect, 15 s total |

All TLS is performed by the supervisor's HTTPS client (e.g., Rust `reqwest`); the plugin only ever sees status/headers/body.

### 5.3 Transparency

- Install summary and plugin settings show the declared API host prominently ("This plugin sends data to api.example.com").
- The audit log shows every request; the UI can show a running counter ("This plugin sent 3.2 MB to api.example.com this session").

---

## 6. Resource limits

| Resource | Limit | Enforcement |
|---|---|---|
| WASM linear memory | ≤ 512 MiB per instance | Runtime hard cap; OOM → trap → instance aborted, error to UI |
| Process RSS | ≤ 768 MiB | `RLIMIT_AS` (Linux/macOS), job object (Windows) |
| CPU per op | ≤ 2 s (fs), ≤ 10 s (http), ≤ 30 s (compute) | Supervisor enforces deadline around each host API call; timeout → kill |
| CPU per session | ≤ 15 min | `RLIMIT_CPU` (SIGXCPU → process dies), cgroup `cpu.max` / job object CPU cap as backstop |
| CPU with no API activity | kill if CPU time grows > 5 s within 10 s window | Supervisor samples process CPU time every 100 ms (`/proc`, `getrusage`, `GetProcessTimes`); catches infinite loops that never call the host |
| Threads | none | Runtime configured with threads disabled |
| Stack | 1 MiB WASM stack | Runtime; deep recursion → trap → abort |
| Open fds per instance | ≤ 64 | Supervisor policy |
| Per-op buffer size | ≤ 8 MiB | Supervisor policy |
| Dir listing | ≤ 10 000 entries per call | Supervisor policy |
| IPC message size | ≤ 16 MiB | Both ends enforce; oversized messages are dropped |

**Freeze guarantee**: the UI thread never executes plugin code; the plugin is a separate process that the supervisor can kill at any moment; every long operation has a supervisor deadline; OS CPU limits guarantee a worst-case process death even if the supervisor itself is temporarily blocked. A buggy plugin's failure mode is always "plugin stopped, error shown", never "app frozen".

---

## 7. Host API

Closed, versioned surface. Plugin exposes an `on_event` entry point; the supervisor pushes app events (`note:opened`, `note:saved`, `note:created`, `timer`). Plugin calls go out via JSON-RPC.

### 7.1 Plugin → Supervisor

| Method | Signature (conceptual) | Notes |
|---|---|---|
| `fs.request_access` | `(mode, purpose) → grant_id` | Opens native dialog; blocks until user decides |
| `fs.open` | `(grant_id, mode) → fd` | Only for granted paths |
| `fs.read` | `(fd, buf_ptr, len) → n` | Host reads/writes plugin's linear memory directly |
| `fs.read_all` | `(fd) → (ptr, len)` | Host-allocated buffer; free with `host.free` |
| `fs.write` | `(fd, buf_ptr, len) → n` | Atomic on close/sync |
| `fs.sync` | `(fd) → ok` | |
| `fs.list_dir` | `(fd) → [names]` | Grant root only |
| `fs.create` | `(fd, name) → fd` | New file inside granted root only |
| `fs.delete` | `(fd, name) → ok` | Inside granted root only; audited |
| `fs.close` | `(fd) → ok` | |
| `http.fetch` | `(method, url, headers, body) → (status, headers, body)` | Single network entry; policy-checked |
| `log` | `(level, msg) → ok` | Capped at 1 KiB/msg; routed to app log + audit |
| `clock` | `() → unix_ms` | Host-provided |
| `random` | `(n) → bytes` | CSPRNG; n ≤ 64 KiB |
| `host.free` | `(ptr) → ok` | Free host-allocated buffers |
| `ui.show_message` | `(text) → ok` | Inline toast in app UI (text ≤ 200 chars) |
| `ui.register_hook` | `(event) → ok` | Subscribe to app events |
| `heartbeat` | `() → ok` | Keeps instance alive during compute (supervisor uses this + CPU sampling) |

### 7.2 Supervisor → Plugin

`plugin.exit`, `plugin.grant_revoked(grant_id)`, `plugin.timeout`. The plugin must handle these gracefully; otherwise the supervisor kills the process.

### 7.3 Manifest schema (embedded in package, signed)

```json
{
  "schema_version": 1,
  "id": "org.example.math-notes",
  "name": "Math Notes",
  "version": "1.0.0",
  "api_version": "1.0",
  "author": { "name": "Jane Doe", "public_key": "ed25519-hex…" },
  "permissions": ["files:read", "files:write", "network"],
  "api": { "host": "api.example.com" },
  "entry": { "file": "main.wasm", "sha256": "…" },
  "min_app_version": "2.0",
  "description": "…"
}
```

On every load the supervisor validates: signature, schema, `permissions` ⊆ known set, `api_version` supported, `api.host` is a valid hostname (no IPs/wildcards), `entry.sha256` matches the binary.

### 7.4 Plugin language

Any language with a WASM target (Rust, C, C++, Go, JS). The app ships a plugin SDK with FFI stubs for the API above; `api_version` in the manifest gates feature availability.

---

## 8. Distribution

### 8.1 Package format

`.plugin` = ZIP containing `manifest.json`, `main.wasm`, optional `assets/`, plus an **Ed25519 signature** by the author over the canonical manifest JSON + the WASM binary's SHA-256.

### 8.2 Catalogue

- The app's "Plugins" tab talks to the catalogue over HTTPS with a **pinned catalogue public key** (built-in, rotatable via app updates).
- The catalogue serves a signed index: per-plugin `{plugin_id, version, author_public_key, sha256, download_url, permissions, api_host, updated_at}` plus a signed **blocklist** (plugin IDs / author keys).
- Download the `.plugin`, verify SHA-256 against the index, then verify the author's signature.

### 8.3 Install flow

1. User clicks Install → app fetches and verifies the index.
2. Download `.plugin` → verify hash + author signature.
3. Validate manifest (schema, permissions, API host, version compatibility).
4. **Show user the summary**: name, author, permissions, API host, version — user approves.
5. Extract to the per-user plugin dir (read-only):
   - Linux: `~/.local/share/NoteApp/plugins/<id>/`
   - macOS: `~/Library/Application Support/NoteApp/plugins/<id>/`
   - Windows: `%LOCALAPPDATA%\NoteApp\plugins\<id>\`
6. First run starts the plugin process; file grants are obtained lazily via the dialog.

### 8.4 Updates

- App checks the index periodically (and on demand). New version → download + verify.
- **Author key change** on update → strong warning ("Update is signed by a different author") and explicit confirmation.
- **Permission changes** → show diff and require confirmation; grants are revoked and re-requested.

### 8.5 Revocation and supply-chain failure

- Compromised author / plugin → added to the signed blocklist → app refuses to load it (existing installs are uninstalled on next check).
- Compromised catalogue → index signature fails → app blocks updates, keeps local plugins working, shows a warning.
- Manual install (user pastes a `.plugin` file) is supported but labeled **"unverified author"** and requires explicit confirmation.

---

## 9. Failure modes and user experience

| Failure | Behavior |
|---|---|
| WASM trap / crash | Process dies → supervisor detects → "Plugin crashed" banner → user can retry or uninstall |
| Timeout / busy loop | Supervisor kills process → "Plugin timed out" banner; no app impact |
| OOM | Runtime trap → same as crash; memory freed automatically |
| Revoked grant mid-operation | In-flight op fails with clean error; plugin notified via `plugin.grant_revoked` |
| Network limit hit | Request rejected with error to plugin; user sees quota in settings |
| Catalogue unavailable | App works offline with installed plugins; "no updates" notice |

Key UX principles: **consent at install** (what it can do), **consent at runtime** (which files), **transparency always** (API host, activity log), **recovery without loss** (killing a plugin never corrupts notes — writes are atomic).

---

## 10. Residual risks

1. **Data exfiltration to the declared host** — inherent to the one-host model; mitigated by install-time disclosure, per-session volume display, and audit logs. The user accepts this by choosing the plugin.
2. **The supervisor is the trust boundary** — it runs trusted app code that enforces all policy; mitigated by the small API surface, code review, and fuzzing of the host API (path traversal, symlink escape, size/rate abuse, malicious manifests).
3. **Cross-platform limit divergence** — Windows lacks cgroups/`RLIMIT_CPU`; the job object + supervisor sampling covers it, but the kill mechanism is the primary guarantee everywhere, keeping behavior uniform.
4. **IPC overhead** — every byte of file data crosses the socket once more; acceptable for note-sized files, with the `SCM_RIGHTS` optimization available if it ever becomes an issue.

The core invariant: **the plugin is a memory-safe binary with zero native access, whose only possible actions are the explicit, policy-checked, logged, killable operations the supervisor implements** — so unknown authors get a useful sandbox, and the worst case for a buggy plugin is always a dead process and an error message, never a frozen or starved app.

### Answer F

# Plugin Sandbox Design for a Desktop Note-Taking App

## 1. Isolation Technology Choice

**Decision: Web Workers + a capability-based host API, with a V8 isolate for plugin execution; OS process isolation as a second layer where available.**

Rationale for the constraints:

| Requirement | What it rules out |
|---|---|
| Unknown authors, community catalogue | Direct in-process JS execution, Node integration, native addons |
| Freeze-free, bounded memory | Unbounded execution in the UI thread |
| File/network mediation | Unrestricted syscalls, raw sockets |

- **Electron/Tauri-style app**: use `utilityProcess` (Electron) or a separate worker (Tauri) per plugin, running inside a V8 isolate with **no Node integration**.
- **No native code**: plugins are JavaScript (or WASM) only. No `node:fs`, no `child_process`, no `require`. This eliminates the entire native-escape class.
- **Why not a full container/VM?** Overkill for a desktop app and poor UX on Windows without WSL2/Docker. A V8 isolate (same engine as the app) gives ~5–15 ms startup, tiny footprint, and deterministic termination — far better for many plugins.
- **Why not a plain Worker?** Workers alone don't cap memory or enforce network policy; the isolate needs an explicit capability broker, which we design below.

If the host app is built on a native shell (e.g., GTK/Qt), substitute a **sandboxed helper process** (bubblewrap on Linux, App Sandbox on macOS, Job Objects on Windows) running a V8/deno_core isolate — the API contract below is identical.

---

## 2. File Access

**Model: user-granted, per-file handles only. No path strings, no directory walking.**

- The plugin never receives a path. It receives an opaque **`FileHandle` capability**:
  ```js
  plugin.files["notes.md"] // → FileHandle, minted by host
  ```
- **Grant flow**: plugin calls `host.requestFileAccess({ mode: "read" | "readwrite" })` → host opens the native file dialog → on selection, host mints a handle valid only for that inode. Handles are **revocable** (host UI: "Revoke access" per plugin) and **persisted as permissions**, not re-requested silently.
- **Enforcement**: the handle holds the OS file descriptor opened by the host process. The plugin worker can only issue operations through the capability; there is no way to construct a path.
- **TOCTOU safety**: host opens the file with `O_NOFOLLOW` (Linux/macOS) / equivalent on Windows, and re-validates on each op. Writes go through a **write buffer + atomic rename** so a crashed plugin can't leave a half-written note.
- **Size caps**: per-file read cap (e.g., 10 MB) and total per-plugin cap (e.g., 100 MB), enforced in the broker, not the plugin.
- **Scopes**: access is per-file by default. A "folder access" mode exists only if the user explicitly grants it, and then it is still enforced by the broker (path prefix + realpath resolution, no symlink escape).

---

## 3. Network Access

**Model: one host per plugin, declared at install, mediated by the host process.**

- **Manifest declaration** (required field):
  ```json
  {
    "id": "com.example.spellcheck",
    "network": { "host": "api.example.com", "port": 443 }
  }
  ```
- **No sockets in the plugin.** `fetch`/`XMLHttpRequest` inside the worker are disabled. The plugin calls `host.api.fetch(...)`; the broker forwards to the declared host over an HTTPS connection the **host process owns**.
- **TLS validation stays with the host** — the plugin never sees certificates, preventing downgrade attacks.
- **Enforcement details**:
  - Exact host match (no wildcard subdomains unless manifest says so explicitly and the user approves).
  - Port fixed to 443; redirects are followed by the broker only if the target is the same host.
  - Per-plugin rate limit (e.g., 30 req/min) and payload cap (e.g., 1 MB request / 5 MB response).
- **User controls**: on first network call, a one-time prompt ("Allow `spellcheck` to contact api.example.com?"), remembered per plugin; revocable in settings.
- **No localhost/private-IP access**: the broker refuses to resolve/connect to RFC1918, loopback, link-local, or metadata IPs — blocking SSRF pivots into the user's LAN.

---

## 4. Resource Limits

Three independent layers so one failure mode doesn't kill the app:

| Limit | Mechanism | Default |
|---|---|---|
| **CPU / time** | Watchdog: each plugin runs in its own worker; broker enforces a **hard wall-clock budget per call** (e.g., 5 s per host-API call) and cancels/terminates the worker on overrun. Long-running work must checkpoint via the host API. | 5 s/call, 30 s background task |
| **Memory** | V8 isolate heap limit via `--max-old-space-size` equivalent / isolate allocation limits; broker tracks aggregate handle+buffer usage. Worker is killed and reloaded if exceeded. | 64 MB heap, 128 MB total |
| **I/O & concurrency** | Broker serializes per-plugin: max 1 concurrent file write, max 4 concurrent API requests, queued beyond that. | as listed |
| **Crash policy** | Worker crash → auto-restart with backoff, max 3 restarts/min, then plugin is suspended and user notified. Plugin state never corrupts the app because all mutations go through the broker (transactional writes). | — |

The key invariant: **the plugin worker is always killable, and killing it is always safe**, because the host process owns all stateful resources (file descriptors, sockets, buffers).

---

## 5. Host API

Minimal, capability-based, async-only, versioned:

```js
// Injected globals — nothing else exists in the sandbox
host.files          // FileHandle map (granted capabilities)
host.api.fetch()    // mediated network, single declared host
host.storage        // per-plugin key/value store (quota: 1 MB), for settings/cache
host.events         // subscribe to app events the plugin opted into (e.g., "file:changed")
host.ui             // showNotification, openExternal (https only, user-confirmed)
host.log            // structured logging, capped ring buffer
host.manifest       // read-only own manifest
```

Design rules:
- **No `window`, no DOM, no `eval`, no timers beyond host-brokered ones.** Only the globals above exist.
- Everything is **promise-based with timeouts**; a call that never resolves is canceled by the broker.
- **Structured cloning only** across the boundary — no shared memory, no function smuggling, so the sandbox can't be probed.
- API is **versioned** (`apiVersion: 2`) with a compatibility window; old plugins keep working or get a clear migration notice.
- All calls are **audited** (plugin id, op, target, size, timestamp) and visible to the user in a permissions screen.

---

## 6. Distribution

From a community catalogue, the trust chain matters as much as the sandbox:

1. **Signed packages**: each plugin is a zip containing `manifest.json`, code, and assets, **signed by the author's key**. The catalogue stores the signature; the app verifies it on install and on every update. Author keys are user-visible and revocable.
2. **Catalogue as index, not execution**: the catalogue serves metadata + signed artifacts over HTTPS with pinned certs; the app never executes anything fetched live without verification.
3. **Install-time review**: on install, the user sees the manifest in human-readable form — "wants read/write to files you pick", "will contact api.example.com", declared permissions only. No silent permission expansion: **updates that add a network host or permission scope require re-approval**.
4. **Updates**: delta-updated, signature-verified, and **the running plugin is restarted in a fresh isolate** on update (no hot-patching state).
5. **Reputation/kill-switch**: the catalogue can publish revocations (compromised key, malicious plugin); the app checks revocations on launch and before updates.
6. **Isolation survives distribution**: because code only runs in the sandboxed worker with brokered capabilities, a malicious-but-signed plugin can still only do what the user approved — the sandbox is the real boundary, signatures just establish provenance.

---

## Threat-model summary

| Threat | Mitigation |
|---|---|
| Freeze the app | Per-call wall-clock watchdog + killable worker; UI thread never runs plugin code |
| Unbounded memory | Isolate heap caps + broker-tracked buffers + kill/restart policy |
| Read arbitrary files | Opaque FileHandle capabilities; no paths in the sandbox |
| SSRF / LAN pivot | Single declared host, host-owned TLS, private-IP blocklist |
| Malicious update | Signature verification + permission re-approval + revocation feed |
| Escape via prototype/eval | Structured-clone boundary, no DOM/Node globals, audited API surface |

The core principle tying it together: **the plugin worker is treated as hostile and disposable — every resource it touches is owned, sized, and time-limited by the host process, and the user's explicit grants are the only source of its capabilities.**
