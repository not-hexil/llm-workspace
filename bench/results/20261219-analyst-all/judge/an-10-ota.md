# Task an-10-ota

## Prompt

Design an over-the-air update system for 200,000 embedded Linux devices in the field. Facts:
  - The root filesystem image is 400 MB; a typical release changes about 5 % of it.
  - Devices are on metered cellular data capped at 50 MB per device per month, and connections drop often.
  - Power can be cut at any time, including during an update.
  - A bad release must never brick devices, and an attacker must not be able to install an old,
    vulnerable signed release.
Cover the partition layout, download, install, boot and rollback, signing, and rollout.

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Notices the full 400 MB image exceeds the 50 MB/month cap; uses delta updates (binary diffs or chunk-based like casync/zchunk) with resumable downloads spread across days or months; handles devices on many old versions (delta chains or a content-chunked store)
2. A/B slots with atomic switch; bootloader boot counter/health check with automatic rollback on failed boot
3. Power-cut safety: the active slot is never written; verification of the inactive slot before switching
4. Signed metadata and images (e.g. TUF-style roles) plus anti-rollback via a monotonic version counter (hardware/secure storage)
5. Staged rollout with health telemetry, automatic halt, and cohort selection
6. Key management: offline root key, key rotation, revocation

## Answers

### Answer A

I've finished reading the documentation. Now I'll provide the complete OTA update system design.

---

# OTA Update System Design for 200,000 Embedded Linux Devices

## 0. Design Goals and Constraints Recap

| Constraint | Design Implication |
|---|---|
| 400 MB rootfs, ~5% (~20 MB) changes per release | **Delta/chunked updates are mandatory** — full images (400 MB) can never cross a 50 MB/month link |
| Metered cellular, **50 MB/device/month**, frequent drops | Resumable, chunk-verified downloads; on-device **bandwidth budgeter**; CDN-backed distribution |
| **Power can be cut at any time**, incl. mid-update | A/B dual-slot + write-to-inactive-only + atomic commit flag + boot-retry ("trybot") auto-rollback |
| Bad release must **never brick** a device | Never touch the active slot; offline verification before boot; automatic rollback; recovery path |
| Attacker must not install **old, validly-signed** release | **Anti-rollback monotonic counter** in hardware-protected storage (eMMC RPMB), enforced device-side |

**Key insight up front:** Because a full image (400 MB) exceeds the monthly cap (50 MB) by 8×, there is *no* viable full-image fallback over this link. The design must therefore rely on **content-addressed chunk deltas** that are robust to arbitrary version gaps, not just version-to-version diffs.

---

## 1. Partition Layout

### 1.1 Recommended layout (A/B dual-slot)

```
┌─────────────┬──────────┬────────────────────────────────────────────┐
│ Region      │ Size     │ Purpose                                    │
├─────────────┼──────────┼────────────────────────────────────────────┤
│ bootloaders │ 2×1 MB   │ U-Boot A/B (redundant, golden + fallback)  │
│ uboot-env   │ 2×64 KB  │ Redundant boot-control env (boot select,   │
│             │          │ trybot counter, OTA state, anti-rollback*) │
│ boot A      │ 32 MB    │ kernel + dtb + initramfs (slot A)          │
│ boot B      │ 32 MB    │ kernel + dtb + initramfs (slot B)          │
│ rootfs A    │ 450 MB   │ Active root filesystem (slot A)            │
│ rootfs B    │ 450 MB   │ Inactive root filesystem (slot B)          │
│ data        │ varies   │ Persistent user data / config (never OTA'd)│
│ recovery    │ 32 MB    │ Minimal recovery image (break-glass reflash)│
│ ota-state   │ 1 MB     │ Double-buffered OTA transaction journal    │
└─────────────┴──────────┴────────────────────────────────────────────┘
  * anti-rollback counter lives in eMMC RPMB, not in flash env (see §5.3)
```

**Storage math:** 2×450 MB rootfs + 2×32 MB boot + overhead ≈ **~1.1 GB**, fits comfortably on a 2 GB eMMC. The cost of A/B is ~450 MB of extra flash; the benefit is atomic, power-cut-safe updates with automatic rollback. If flash is severely constrained, the alternative is a single slot with `dm-verity` + a snapshot/overlay during update (Mender "single-copy" style), but that complicates atomicity and is **not recommended** here.

### 1.2 Rootfs internal structure
- **Read-only rootfs** with `dm-verity` (or `dm-integrity`) for runtime tamper detection.
- **Writable overlay** (tmpfs or a small overlayfs upper) for `/etc`, `/var`, runtime state — keeps the base image immutable and verifiable.
- **Persistent data** on the separate `data` partition, so OTA never touches user data.
- Rootfs is built **content-addressed** (see §3.2) so chunks can be deduplicated across versions.

### 1.3 Why A/B over single-slot + delta
- A/B gives a **guaranteed good copy** at all times: the inactive slot always holds a bootable (previous) image.
- Power-cut safety reduces to "never write the active slot," which is trivially enforceable.
- Rollback is a single boot-flag flip, not a re-image.

---

## 2. Download

### 2.1 Content-addressed chunked deltas (the core bandwidth mechanism)

Instead of shipping version-to-version `bsdiff`/`xdelta3` patches (which blow up in size when a device is many versions behind, and require the device to be on an exact base), use **content-addressed storage (CAS)**:

- Each release is split into **content-defined chunks** (e.g., via `casync`-style or ostree-style chunking). Each chunk is addressed by its SHA-256.
- The device maintains a **local chunk store** of chunks it already has (populated from its current rootfs and prior updates).
- A release **manifest** lists every chunk + its hash + the assembled deployment hash.
- The device compares the manifest against its local chunk store and downloads **only missing chunks**.

**Why this wins:**
- Works across **arbitrary version gaps** — a device 10 versions behind only downloads the chunks it's missing, not a 10-version delta chain.
- **Deduplicates** shared chunks between releases (the ~95% unchanged content is already local → ~0 bytes transferred for it).
- Typical transfer ≈ the true 5% change (~20 MB), and often less after dedup.
- Each chunk is independently hash-verified as it arrives → corruption is caught per-chunk, not at the end.

### 2.2 Resumable, drop-tolerant transfer
- **HTTPS with `Range` requests** (`Accept-Ranges: bytes`). On connection drop, the device resumes from the last verified byte/chunk. Downloads are **idempotent**.
- Chunks are downloaded to a **staging area on the inactive slot** (or a download partition) — never the active slot.
- Per-chunk SHA-256 verified on arrival; the **full deployment hash** is verified after assembly, before the slot is marked bootable.
- **Certificate pinning** (or at minimum strict TLS with a pinned CA) to the update server/CDN.

### 2.3 On-device bandwidth budgeter (the 50 MB/month cap)
- The OTA client maintains a **monthly byte counter** (persisted, reset on calendar-month boundary, synced with server-side accounting for anomaly detection).
- Before starting/resuming a download, the client checks `used_this_month + estimated_bytes <= cap`.
  - **If over budget:** defer the download (retry next window or next day). Non-security updates are always deferrable.
  - **Critical security updates:** a policy flag (`critical=true` in the manifest) may allow exceeding the cap or prioritizing over other traffic — this is a deliberate, auditable policy decision, off by default.
- **Prioritization:** security-critical releases jump the queue; routine feature releases wait.
- **Retry budget:** reserve headroom (e.g., 10–20% of cap) for retries after drops, so a flaky link doesn't permanently stall an update.

### 2.4 Fleet-scale distribution (200k devices)
- Naive origin: 200k × 20 MB = **4 TB per release** — an origin server cannot serve this.
- **CDN** in front of the update server; origin offloads chunk/manifest serving to edge caches.
- **Staggered rollout** (§6) spreads the load over days, not minutes.
- Manifest + chunk endpoints are **cacheable and content-addressed** (immutable URLs keyed by hash) → high CDN hit rate.
- Optional: **peer-assisted** delivery is generally *not* recommended over metered cellular (peers may be on the same carrier/cap); rely on CDN + staging.

---

## 3. Install

### 3.1 The install transaction state machine

All state is persisted in the **double-buffered `ota-state` journal** (and mirrored in redundant U-Boot env). Every transition is an atomic write.

```
 IDLE ──manifest verified──► UPDATE_AVAILABLE
      │
      ▼
 DOWNLOADING ──chunks complete──► APPLYING_DELTA
      │  (resume on drop)              │
      │                                ▼
      │                            VERIFYING  (slot checksum / verity)
      │                                │ pass
      ▼                                ▼
 (old slot untouched)          READY_TO_BOOT  (set boot flag → slot B, "test")
                                             │
                                             ▼
                                          TESTING  (booted B, trybot armed)
                                          │            │
                                    health OK      fail / trybot expire
                                          │            │
                                          ▼            ▼
                                     COMMITTED      ROLLBACK
                          (counter→N, mark B good)  (boot flag → A)
```

### 3.2 Install procedure (step by step)
1. **Fetch & verify manifest** (signed, §5). Confirm target model, version ≥ anti-rollback floor, hashes.
2. **Budget check** (§2.3). Defer if over cap and not critical.
3. **Download missing chunks** to the **inactive slot's** staging area; resume on drops; verify each chunk.
4. **Assemble & apply** the new rootfs into the inactive slot (chunk assembly / delta application). **The active slot is never written.**
5. **Offline verification:** compute the assembled slot's hash / rebuild its `dm-verity` Merkle root and compare to the manifest. Also verify the **boot partition** (kernel/initramfs) signature + hash.
6. **Arm the switch:** set the boot attribute to point at the inactive slot **with a `test` flag**, and arm the **trybot counter** (§4). This is the single atomic "commit point."
7. **Reboot** into the new slot.
8. **Health check** in early userspace (§4.2). On success → **COMMIT**: mark slot good, clear `test` flag, **increment the anti-rollback counter to N** (§5.3). On failure → **ROLLBACK**.

### 3.3 Power-cut safety analysis (the critical property)
Because **only the inactive slot is ever written**, and the boot flag is a single atomic write:

| Power cut during… | Active slot state | On reboot |
|---|---|---|
| Manifest download | Untouched | Resume: re-verify manifest |
| Chunk download | Untouched | Resume via `Range`; re-verify chunks |
| Delta apply / assemble | Untouched | Discard partial inactive slot, resume later |
| Offline verify | Untouched | Re-verify or restart |
| **Boot-flag write** | Untouched (flag is double-buffered → resolves to exactly one consistent value) | Either old slot (retry update) or new slot (continue to TESTING) |
| TESTING / health check | New slot may be bad, but old slot intact | trybot expires → auto-rollback to old slot |

**Invariant:** at every instant, at least one fully-bootable, verified slot exists. A power cut can at worst force a resume or a rollback — it can never leave the device unbootable.

---

## 4. Boot and Rollback

### 4.1 Bootloader A/B logic with trybot
- U-Boot (or bootloader) reads the boot attribute + trybot counter from redundant env / state journal.
- On each boot into a `test` slot, the bootloader **increments a boot-retry counter** (Android-`bootctrl` / RAUC-`trybot` style).
- The OS, once healthy, calls a **"mark good"** operation that clears the `test` flag and resets the counter.
- If the counter exceeds **N attempts** (e.g., 3–7) without "mark good," the bootloader **automatically falls back to the other slot**. This catches "boots but crashes / fails health check" without any user or server involvement.
- A hardware/software **watchdog** reboots on hang; repeated watchdog reboots increment the same trybot counter → eventual rollback.

### 4.2 Health check (the commit gate)
A small early-userspace service (systemd unit or initramfs script) that:
- Verifies critical services started (init, networking, OTA agent, app).
- Optionally runs a smoke test (filesystem mount, key services reachable).
- On success → invokes **"mark good"** (commit path, increments anti-rollback counter).
- On failure → triggers **rollback** (flip boot flag to the other slot, reboot).
- This is what converts "a bad release" from "bricked device" into "automatic rollback + telemetry report."

### 4.3 Rollback semantics
- **Automatic (local):** trybot expiry or health-check failure → bootloader boots the previous slot. No server needed. Works offline, survives power cuts.
- **Manual (remote):** fleet backend can issue a rollback command, but see the anti-rollback caveat in §6.3 — you generally **cannot** downgrade a device that already committed a newer version; you **fix forward**.

### 4.4 Recovery path (last resort)
- A minimal **recovery partition** (or USB/SD reflash mode) allows re-imaging a device whose both slots are corrupted (e.g., bootloader-level failure). This is the only scenario that could "brick," and it's covered by an out-of-band recovery path.

---

## 5. Signing

### 5.1 Two-layer signing
1. **Artifact signing:** the update bundle (chunks/manifest/delta) is signed with a **release signing key**.
2. **Manifest signing:** the manifest (version, target model/hw-rev, channel/ring, chunk hashes, deployment hash, `min_version`, `critical` flag) is signed. The device verifies the **manifest signature first**, then uses the manifest's hashes to verify the **artifact**.

The device holds a **public-key ring** (not a single key) to support rotation.

### 5.2 Key management
- **Offline root / HSM:** the root signing key lives in an HSM or air-gapped signing server. It signs **release-signing keys** (and rotation events), not every release.
- **Release signing keys:** used to sign individual releases; compromised keys can be revoked by publishing a signed rotation/revocation manifest (which is itself monotonic — see below).
- **Key rotation:** embed multiple public keys; a signed manifest authorizes activating/revoking keys. Revocation is recorded in the monotonic anti-rollback state so a revoked key can't be "un-revoked" by replaying an old manifest.
- **Secure boot chain:** the bootloader verifies the signed kernel/initramfs; `dm-verity` verifies the rootfs at runtime. OTA updates the boot partitions too, and they're verified with the same chain. The device only ever boots signed, verified code.

### 5.3 Anti-rollback (the downgrade-attack defense) — the crucial piece
**Signing alone does not prevent downgrade.** An attacker with a *validly-signed old* image could reinstall it, because it passes signature checks. The defense is a **monotonic version counter** that the device refuses to go below:

- Store a **security version / monotonic counter** in **eMMC RPMB** (Replay Protected Memory Block) — a hardware-backed, power-loss-safe, **non-rollbackable** storage region. (Fallback if no RPMB: redundant U-Boot env with a sequence number + signed write, weaker but workable.)
- **Enforcement rule (device-side):** the OTA client and bootloader refuse to install/boot any artifact whose `version` (or `min_version`) is **less than** the stored counter.
- **When to increment:** increment the counter to **N only when version N is confirmed healthy (COMMIT)**. Rationale:
  - If N fails health check and rolls back to N−1, the counter stays at N−1 → the device can **retry N or move to N+1**, and rollback to N−1 remains consistent.
  - Once N is confirmed good, counter → N, and the device can **never run < N** again.
- **Defense in depth:** the server also refuses to serve versions below a device's recorded version, but **server-side checks are advisory** — the device-side RPMB check is the actual guarantee (a compromised/MITM'd server cannot force a downgrade).
- **Residual risk:** a full reflash / RPMB wipe loses the counter. Mitigations: RPMB is hardware-protected; the fleet backend tracks each device's highest version and alerts on anomalies; a **break-glass** signed "recovery" manifest (see §6.3) can authorize a controlled override.

---

##.  Rollout

### 7.1 Staged / phased rollout with health gates
Never push 200k devices at once. Promote through cohorts, gated on telemetry:

```
canary (1% ≈ 2k) ──► 5% (10k) ──► 25% (50k) ──► 50% (100k) ──► 100% (200k)
      │                  │             │              │
   health gate       health gate   health gate    health gate
 (boot-success,     (+)           (+)            (+)
  crash rate,
  rollback rate)
```
- **Health-gate criteria** (auto-promote only if met, e.g.): boot-success ≥ 99.5%, rollback rate < 0.5%, crash/panic rate within baseline, no spike in "stuck in TESTING" devices.
- **Kill switch:** if a cohort breaches thresholds, **halt the rollout** immediately and freeze further promotion.

### 7.2 Targeting and scheduling
- **Device grouping** by model, hardware revision, region, carrier, and **channel/ring** (canary → stable). The manifest service returns the correct artifact per device.
- **Bandwidth-aware scheduling:** stagger cohorts over days to stay within CDN capacity and per-device caps; respect the 50 MB/month budgeter (§2.3).
- **Priority lanes:** security-critical (`critical=true`) updates are promoted faster and may bypass deferral, under an auditable policy.

### 7.3 The anti-rollback / bad-release tension (important)
Because anti-rollback forbids installing *older* versions, **you cannot simply "downgrade" a cohort that already committed a bad release.** Consequences:
- The primary recovery for a bad release is **fix-forward**: ship a corrected N+1 quickly and promote it.
- Keep a **break-glass "recovery" manifest**: a specially-signed, authorized artifact that is permitted to override the anti-rollback floor for a controlled recovery (e.g., roll a stuck cohort back to a known-good version). This must be tightly scoped (signed, logged, alerting on every use) because it weakens the downgrade guarantee.
- This is exactly **why** canary + health gates + kill switch matter: preventing a bad release from reaching many devices is far cheaper than recovering them.

### 7.4 Telemetry & fleet backend
- Devices report: update lifecycle events (download/apply/commit/rollback), boot counts, trybot expiries, health-check results, and current version.
- Backend aggregates per-cohort metrics to drive the health gates, detect stuck devices, and alert on anomalies (e.g., a device whose reported version is below its fleet-recorded version → possible downgrade/rollback abuse).
- The backend also maintains **per-device version history** for audit and for the anti-rollback cross-check.

### 7.5 Release pipeline
`build → test → sign (HSM) → publish to CDN → stage in ring → promote through cohorts → 100%`. Every artifact is immutable and content-addressed; every step is logged and signed.

---

## 8. Failure-Mode Summary

| Failure | Detection | Recovery |
|---|---|---|
| Power cut mid-download | Incomplete state journal | Resume via `Range`; active slot untouched |
| Power cut mid-apply | Inactive slot partial | Discard partial, resume; active slot untouched |
| Power cut mid-boot-flag write | Double-buffered flag resolves to one value | Boot old (retry) or new (continue) — always bootable |
| Corrupt/incomplete chunk | Per-chunk SHA-256 fail | Re-download that chunk |
| Bad assembled image | Offline hash / verity verify fail | Don't boot it; re-download / fix-forward |
| New version boots but crashes | Health check fail / watchdog | trybot expiry → auto-rollback to old slot |
| New version hangs | Watchdog reboot → trybot increments | Auto-rollback after N reboots |
| Bad release reaches fleet | Cohort health-gate breach | Kill switch halt + fix-forward (or break-glass recovery) |
| Attacker replays old signed image | Device-side RPMB anti-rollback check | Refuse install/boot (version < counter) |
| Both slots corrupt | Bootloader detects no bootable slot | Recovery partition / USB-SD reflash (out-of-band) |

---

## 9. Implementation Notes (build vs. buy)

This design maps cleanly onto existing, production-proven frameworks — you can implement it yourself or adopt one:
- **RAUC** (Linux): A/B bundles, `trybot` rollback, signed manifests, `min_version` — closest match to this design.
- **Mender**: A/B or single-copy, delta updates, signed artifacts, staged rollout with device groups + monitoring.
- **SWUpdate**: A/B + delta (xdelta3/bsdiff), signed bundles, rollback.
- **ostree**: content-addressed, atomic, refcounted deployments with built-in rollback — the strongest fit for the **chunked-delta** requirement (§2.1) and arbitrary-version-gap robustness.

**Recommendation:** A/B slot layout (§1) + content-addressed chunk deltas (§2.1, ostree/casync-style) + trybot health-gated rollback (§4) + RPMB anti-rollback counter (§5.3) + CDN-backed phased rollout with health gates and fix-forward recovery (§7). If adopting a framework, **RAUC** or **ostree-based Mender** are the best starting points; customize the budgeter (§2.3) and the RPMB anti-rollback enforcement, which are the two pieces most tightly coupled to your specific constraints.

---

### One-paragraph summary
Use **A/B dual rootfs slots** so updates always write to an inactive, verified-then-booted slot and the active slot is never touched — making every power cut safe. Transfer updates as **content-addressed chunk deltas** (~20 MB, robust to version gaps, resumable over HTTPS) under an **on-device 50 MB/month budgeter**, distributed via **CDN** to absorb 200k devices. Boot with a **trybot health-gated rollback** so a bad release auto-reverts without bricking. Enforce **anti-rollback with a monotonic counter in eMMC RPMB**, incremented only on confirmed-good commit, so a validly-signed old image can never be reinstalled. Roll out in **phased cohorts with telemetry health gates and a kill switch**, recovering bad releases by **fix-forward** (with a tightly-scoped break-glass recovery path), since anti-rollback forbids simple downgrade.

### Answer B

# Over-the-Air Update System Design — 200k Embedded Linux Devices

## 1. Goals & Threat Model (drives every choice)

| Requirement | Mechanism |
|---|---|
| Metered 50 MB/month, ~5% delta | **Bundled A/B with compressed deltas** (~20–25 MB per update) |
| Frequent drops | **Resumable, range-download, chunk-verified** |
| Power loss anytime | **Never overwrite the running slot**; atomic slot switch; boot counters + rollback |
| Bad release can't brick | **Two-slot A/B**, health check with auto-rollback, staged rollout with halt |
| No rollback attack (old vulnerable signed image) | **Anti-rollback version counter fused in signed manifest + secure boot** |

---

## 2. Partition Layout

```
/dev/mmcblk0
├── p1  boot (FAT)          # bootloader + FIT image, signed
├── p2  ubi/env             # bootloader env: slot flags, boot counts, tryboots
├── p3  rootfs_A (squashfs) # read-only, dm-verity enabled
├── p4  rootfs_B (squashfs) # identical layout
├── p5  data    (ext4/f2fs) # shared, survives updates
├── p6  state   (overlay)   # writable config overlay for rootfs
├── p7  ota-staging (f2fs)  # download area, ~1 GB, outside A/B
└── p8  recovery / fallback initrd (tiny, always bootable)
```

Key points:

- **A/B (dual rootfs)**: the updater writes to the *inactive* slot; the active one is never touched. Power loss mid-write corrupts only the inactive slot → reboot into the still-good active slot.
- **squashfs + dm-verity** on rootfs: kernel verifies every block at boot against a root hash stored in the **verified boot chain**. Corruption or tampering → unbootable → triggers rollback.
- **Overlay filesystem** for `/etc` writes so rootfs stays read-only and verifiable.
- **Separate staging partition** for downloads so partial updates can never collide with either rootfs.
- Bootloader: **U-Boot (or bootloader + A/B-aware shim like Mender/RAUC-style `bootcount` logic)** with a small fallback initrd in `recovery` for last-resort boot.

Boot chain that anchors security:

```
ROM → signed SPL/bootloader → signed kernel+DTB+initrd → dm-verity rootfs → userspace systemd/RAUC agent
```

Every stage verifies the next signature and refuses to boot unverified images. This is what makes "refuse to boot old signed-vulnerable release" enforceable.

---

## 3. Update Artifact Format

Per release, the OTA server publishes:

```
release.manifest.json (signed, see §5)
  version: 2024.18.3
  base_versions: ["2024.17.1", "2024.17.2"]   # deltas only valid from these
  rollback_lock: 2024.18.0                     # monotonic anti-rollback
  delta_uri, delta_sha256, delta_size
rootfs_A.img / rootfs_B.img (full, for recovery, optional)
```

**Delta generation** (server-side, e.g. `casync`, `mender` module images, or `xdelta3`/`bsdiff` per-file):
- Input: currently deployed rootfs + new rootfs → chunked, content-addressed diff.
- 400 MB image, ~5% change → **~20 MB raw, ~15–20 MB compressed** with zstd. Fits the 50 MB/mo cap with room for a couple of updates/month.

**Client-side application:**
1. Verify manifest signature + download integrity (per-chunk sha256, Merkle tree over chunks → resumable).
2. Reconstruct new rootfs image in staging (or onto inactive slot directly for block-based deltas).
3. Compute the resulting rootfs hash, **verify against manifest before activating** (hash of full new rootfs — cheap on-device with SHA256).
4. Set bootloader to boot inactive slot with `tryboot` flag.

Because deltas are content-addressed chunks, downloads are **naturally resumable** (HTTP Range requests), and a corrupted chunk is re-fetched without restarting the whole download.

---

## 4. Download & Install Lifecycle (crash-safe state machine)

Bootloader/persistent state in `ubibootenv` (or a small `ota-state` file with journaling):

```
states: INSTALLED(active) → DOWNLOADING → DOWNLOADED →
        INSTALLING → TRYING → GOOD | (auto) → ROLLBACK
```

Rules that guarantee power-cut safety:

- The **active slot is never written to**. All writes go to staging/inactive.
- Every state transition is written **durably (fsync + atomic rename)** *before* the action that depends on it.
- If power dies in `DOWNLOADING`: on reboot, resume the download (chunks already verified are kept).
- If power dies in `INSTALLING`: inactive slot is half-written, but it's marked `unbootable`; bootloader boots active slot.
- If power dies in `TRYING`: bootloader keeps the boot attempt count; on repeated failures (e.g., 3 tries, or watchdog/health hook fails), it **flips back** to the previous slot automatically.

**Health check (`GOOD` transition)** — the new slot must self-certify before being marked permanent:
- Userspace "update agent" runs after boot: checks critical services, network, app heartbeat, disk, and a canary workload.
- Only when healthy (within N minutes) does the agent run `mark-good`, clearing tryboot and incrementing the **rollback lock** (§5).
- If it never becomes healthy, the fallback initrd/recovery reboots into the old slot.

---

## 5. Signing & Anti-Rollback (prevents downgrade to old vulnerable release)

This is the subtle part. Standard "verify signature" is not enough — an attacker can replay an *older but still-validly-signed* release.

Defense in depth:

1. **Sign everything with an offline key.** Manifests signed with Ed25519 via `minisign`/`fwupd`-style or a custom tool; rootfs hash committed inside the manifest. Signing key lives on an offline HSM; only release engineers can sign. Device has the **public key baked into the verified boot chain** (in bootloader + dm-verity root, so it can't be swapped).

2. **Secure boot anchors trust.** Because the bootloader verifies signatures and dm-verity verifies rootfs at every boot, any *unsigned or tampered* image simply won't boot.

3. **Anti-rollback via monotonic counter** — two complementary mechanisms:
   - **In-manifest `rollback_lock`**: each signed manifest carries a monotonically increasing version. The update agent **refuses any manifest whose version < the last successfully applied version**, stored in signed/protected state (a signed log the agent maintains, keyed to the version counter).
   - **Hardware anti-rollback fuse (best)**: on SoCs with efuses/anti-rollback counters (e.g., NXP, STM32MP, Raspberry Pi CM4 OTP, TI), burn a monotonic counter at each *successful* activation. Bootloader/ROM refuses images below the counter. This survives full reflash attempts.
   - **Version in verified state**: store the applied version in a part of the state that is part of the dm-verity/signed chain (or append-only signed journal) so the attacker can't roll it back by tampering.

4. **Manifest freshness**: include a timestamp + server-issued nonce in the manifest, plus require the device to present its current state (version, anti-rollback counter) to the OTA server. Server refuses to serve a delta older than the device's version. This prevents MITM downgrade during download.

5. **Signature verification of the *delta*, not just the result**: verify the delta's hash matches the manifest, then reconstruct and **verify the full resulting rootfs hash** matches the manifest before marking the slot bootable. Never boot anything whose hash you haven't confirmed against a signature.

---

## 6. Boot & Rollback Flow

```
Power on
  → ROM verifies bootloader sig
  → Bootloader reads A/B flags + boot counters
      ├─ slot A flagged "try", counter > 0 → boot A (trial)
      ├─ no trial / counter exhausted → boot last "GOOD" slot
      └─ both slots fail verity/sig → boot recovery initrd
  → Kernel verifies → dm-verity rootfs → init → update-agent
      ├─ health OK  → mark-good, increment rollback lock, clear tryboot
      └─ health FAIL → reboot, bootloader flips to other slot
```

Rollback is **automatic and local** — no server needed, so it works even if the field device lost connectivity mid-rollout.

---

## 7. Rollout Strategy (fleet of 200k)

Never push to all 200k at once:

1. **Canary**: 10–100 devices (internal/lab + a few field). Watch health telemetry, rollback rate, boot failures.
2. **Batched waves**: e.g., 1% → 5% → 25% → 100%, with soak time (hours–days) between waves. Devices tagged into waves server-side.
3. **Health telemetry** from each device: version, boot count, rollback events, verity failures, delta-apply failures. Aggregate on a dashboard.
4. **Global kill switch**: OTA server can halt a release instantly (revoke the manifest / stop serving deltas) — devices that already *started* installing still self-rollback via health check, so worst case is contained.
5. **Bandwidth shaping**: stagger downloads per wave; deltas are ~20 MB so even 200k devices is ~4 TB total spread over weeks — schedule against the 50 MB/device/month cap (a device can take ~2 updates/month).

---

## 8. Bandwidth Math (sanity check)

- 400 MB image, 5% ≈ 20 MB delta → compressed ~15–20 MB.
- Cap 50 MB/device/month → **2 updates/month** comfortably; deltas for bug-fix releases even smaller.
- Resumable chunked download handles the flaky links; no re-download of already-verified chunks.
- Full 400 MB images are *never* sent in the normal path — only kept server-side for recovery/wiped-device provisioning.

---

## 9. Recommended Off-the-Shelf Foundation

Don't build from scratch unless you must. The design above maps directly to:

- **RAUC** (C-based, A/B, dm-verity, anti-rollback via `RAUC` bundles, kernel-integrated) or
- **Mender** (server + client, delta via `mender` module/casync, artifact-based) or
- **SWUpdate** (Yocto-friendly, A/B, resumable downloads).

Use one of these for the A/B/verity/rollback machinery and implement the **manifest signing + anti-rollback + fleet rollout orchestration** as your custom layer on top. This gets you the hard crash-safety and boot-integrity properties for free while you own the security policy and fleet control.

---

### Summary of the critical invariants

1. **Never write the active slot** → power cuts only ever corrupt the inactive one.
2. **Never boot an unverified image** (secure boot + dm-verity) → tamper = auto-rollback.
3. **Never accept a version below the monotonic lock** (manifest + efuse + signed state) → no downgrade replay.
4. **Never trust a new slot until it proves healthy** → tryboot + health check.
5. **Never push to everyone at once** → canary → waves → kill switch.

### Answer C

No file-writing tool is available, and the working directory is empty — so the deliverable is the design itself. Here it is.

# Over-the-Air Update System — 200,000 Embedded Linux Devices

## Design goals (mapped to your constraints)

| Constraint | Mechanism |
|---|---|
| 400 MB image, ~5 % change/release (~20 MB) | **Block-level delta** updates, not full images |
| 50 MB/device/month cap, flaky links | **Resumable chunked download + server-side quota** |
| Power cut at any time | **A/B dual-bank + verified commit; never touch the live bank** |
| Bad release must never brick | **Health-gated commit + auto-rollback + recovery partition** |
| Attacker can't install old signed release | **Monotonic version + `min_version` policy + CA rotation** |

---

## 1. Partition layout

Dual-bank (A/B) root with an isolated recovery bank and a staging bank. Flash sized ~1.6 GB (example):

```
boot      4 MB    U-Boot. Hardware root of trust here.
recovery  80 MB   Minimal repair rootfs: init + download tools +
                  block writer + reflash. Ultimate anti-brick.
root_a    460 MB  Rootfs bank A (400 MB image + slack)
root_b    460 MB  Rootfs bank B
dl        160 MB  Download staging: holds the delta in full, and a
                  chunk buffer when streaming a full image.
meta      4 MB    Versions, hashes, commit flags, quota state.
data      500 MB  Persistent device data, credentials, logs.
                  (NOT touched by updates — product-sized)
```

**Key invariants:**
- At rest, **both root banks hold the same current version.** This keeps every delta's base = current version, so deltas stay ~20 MB.
- **`data` is independent** and survives any update/rollback.
- `meta` holds the small state the bootloader and agent need; it is verified before use.

The **recovery partition** is the last resort: if both root banks were ever corrupted (shouldn't happen, but defense in depth), U-Boot boots recovery, which can re-download and reflash a bank. This is what makes "never brick" a guarantee rather than a hope.

---

## 2. Update format & download

**Format — block-level delta.** The rootfs is divided into 1 MB blocks. The server computes which blocks changed between the device's current version and the target, and ships:
- a **block table** (~0.4 MB): `block_id → offset, size`,
- the **changed blocks** (~20 MB for a 5 % change).

Why block-level over bsdiff: each block is independently checksummed (cheap per-block resume), application is a plain write-to-offset, and the server can generate a delta from *any* base version on demand (handles a device that is several releases behind).

**Download protocol (survives drops):**
1. Device polls the manifest endpoint at low frequency (e.g. once/day, or on connect), with exponential backoff + jitter. The manifest is only a few KB.
2. Server returns the manifest **plus `quota_remaining`** (server tracks the per-device 50 MB/month budget).
3. Device refuses to start if `quota_remaining < delta_size + overhead`; otherwise it defers to next month.
4. The delta is fetched in ~1 MB chunks. Each chunk is **verified (SHA-256) before write** and stored in `dl`. On reconnect, the device requests only the chunks it lacks (HTTP `Range` or a "fetch missing" API). A dropped connection loses at most one in-flight chunk.
5. When all chunks are present: assemble the delta, verify its hash against the manifest, then verify the **signature**.

**Budget math:** ~20 MB delta + ~10 KB manifest per release → comfortably under 50 MB/month. The server should cap release cadence at ~2/month per device; if a device is behind, the server generates the smallest single delta from its actual base and, if that exceeds the remaining quota, splits it across months. A full 400 MB image is only a fallback (streamed directly into the target bank, buffered in `dl`), used for the rare far-behind/fresh case.

---

## 3. Install

- The delta is applied **only to the inactive bank** (`root_b`), writing each changed block to its offset.
- After all blocks are written, the device computes the **SHA-256 of the whole target partition** and compares it to the manifest's signed `partition_sha256`.
  - Match → mark the bank **`VALID`/`PENDING`** in `meta`.
  - Mismatch → mark it **`INVALID`** (it will never be booted).

Because the result is checked against the server-signed expected hash, a partial or corrupted application is always detected. A power cut mid-apply leaves the inactive bank invalid → the bootloader simply boots the active bank. **No brick.**

**Resync (restores the invariant):** after a successful commit, the old active bank is now behind. The device applies the *same delta* (already in `dl`) to the newly-inactive bank — a local, zero-data-cost operation — bringing both banks to the current version. If this is interrupted by a power cut, that bank is invalid and the device rebuilds it from the active bank (full copy, a rare repair path).

---

## 4. Boot and rollback

**Bootloader (U-Boot) decision:**
1. If a `PENDING` bank is `VALID` → boot it (test).
2. Else boot the `ACTIVE` bank (`VALID`).
3. If neither is valid → boot **`recovery`**.

**Health-gated commit (auto-rollback):**
- After the test bank boots, an early userland **update agent** runs a health check (fs consistency, key services up, no crash loop).
  - **Healthy** → set `boot_ok` → bootloader commits: PENDING → ACTIVE, old ACTIVE → INACTIVE.
  - **Unhealthy** → set `boot_fail` → bootloader reverts to the previous bank and marks the test bank `INVALID`.
- Commit is idempotent; a power cut before the flag is set just re-runs the health check. A counter prevents infinite retry: the same PENDING bank failing N times is forced invalid and rolled back.

**Manual/fleet rollback:**
- Operator command via the management channel → device reboots into the last-good bank.
- **Fleet freeze + rollback:** server broadcasts "stop + roll back"; devices running the bad release revert. Because of A/B, rollback is just "boot the other partition" — fast and reliable.

The last committed bank is **never modified until the new one is confirmed**, so there is always at least one known-good bank to boot.

---

## 5. Signing and anti-rollback

**Key hierarchy:**
1. **Root of trust** — hardware secure boot (SoC secure element / fused key). Holds (or verifies) the OTA root key. Never shipped over the air, never changes. *If no hardware RoT exists*, the root key lives in a small read-only partition that U-Boot verifies first (weaker, but acceptable if U-Boot itself is signed).
2. **Release CA** — certificate signed by the root key and embedded in the device; private key in a server HSM. Signs every manifest.
3. **Manifest** (signed by CA) contains:
   - `version` (monotonic), `min_version`, `expires`
   - per-block hashes, `delta_sha256`, `partition_sha256`
   - CA signature

Verification chain: root key → CA cert → manifest signature → block/delta/partition hashes.

**The critical distinction: a signature proves *authenticity*, not *freshness*.** Anti-rollback is enforced separately:

- **Monotonic version:** device stores `current_version` in `meta`; rejects any manifest with `version <= current_version`.
- **`min_version` policy:** server sets `min_version` to the newest safe version. The device rejects `version < min_version`. This is the direct defense against an attacker replaying an old *validly-signed* release — its version is below `min_version`, so it's refused. A tampered-down `current_version` fails the same check.
- **CA rotation:** periodically (or when a rollback threat appears), the root key signs a new CA cert and a signed update moves the device's trust store to the new CA, dropping the old one. Releases signed by the old CA become cryptographically untrustworthy.
- **Server-side authorization:** the server only serves approved, non-revoked releases (HSM-backed, can't be forged). Old releases are unpublished.

---

## 6. Rollout (fleet of 200k)

**Staged rollout, telemetry-gated:**
1. **Canary** — 1 % (lab + field), observe N hours.
2. **5 %** → **20 %** → **50 %** → **100 %**.
- Each phase gates on metrics: boot success rate, crash rate, error rate, data usage. If the failure rate exceeds a threshold, the rollout **auto-pauses** and affected devices roll back.

**Server side:**
- **Update server** (stateless, horizontally scalable) serves deltas + manifests.
- **Manifest API** — returns latest release, delta plan from the device's base, `quota_remaining`.
- **Telemetry ingest** — boot results, health, version, data usage.
- **Version registry** — published releases, deltas, base versions, revocation status.
- **Per-device state** — current version, quota used, rollout phase (by device-ID hash), holds/revocations.

**Device scheduling (power + data aware):**
- Only download/install when **plugged in / sufficient battery**, and in off-peak windows.
- Poll at low frequency; only download when a new version is available *and* within remaining quota.
- Server enforces the 50 MB/month cap; device double-checks before starting.

**Revocation:**
- **Global freeze** — stops all new updates (bad-release containment).
- **Per-release revocation** — stop serving the release; devices that updated get a rollback command. Devices that never updated are unaffected (A/B keeps them on the good bank).

---

## 7. Failure-mode matrix

| Event | Result |
|---|---|
| Power cut during download | Chunks lost; resume on reconnect. No state corruption. |
| Power cut during delta apply | Inactive bank invalid → boot active. Redownload + retry. |
| Power cut during health check/commit | Re-runs health check on reboot (idempotent). |
| Power cut during resync | Inactive bank invalid → rebuild from active (rare). |
| Bad release (fails health) | Auto-rollback to previous bank. Device stays on known-good. |
| Both banks corrupted (shouldn't happen) | Boot recovery partition → reflash. |
| Attacker replays old signed release | Rejected: `version <= current_version` or `< min_version`; or old CA dropped. |
| Server compromise | Can't forge (HSM key). Signed manifests + root key protect the device. |
| Quota exhausted | Device defers to next month; server tracks & enforces. |

---

## 8. Assumptions / open items

- **Hardware root of trust** assumed (SoC secure boot / secure element). If unavailable, fall back to a signed-early-verified root-key partition and accept the weaker guarantee.
- **NAND write endurance** — 400 MB resync per release is a local write cost; confirm wear-leveling budget for the root banks over device lifetime.
- **Release cadence** should be kept ≤ ~2/month per device to stay inside the 50 MB budget; the server's delta-from-any-base capability is what keeps behind devices catchable.
- **Data partition sizing** is product-specific (shown as 500 MB).
- Decide between **block-level delta (recommended)** and bsdiff based on payload-size vs. implementation complexity.

---

This gives you a system where every update is small enough for the data cap, resumes across dropped links, can never boot a half-written image, automatically rolls back a bad release, and cryptographically + policy-wise refuses to install an old signed release.

Want me to turn any section into concrete detail — e.g., the manifest schema, the U-Boot boot-state machine, or the delta generation tooling?

### Answer D

No write tools available in this environment, so here is the complete design.

# OTA Update System Design — 200k Embedded Linux Devices

## 1. Design principles

1. **A/B partitioning, never in-place.** The running rootfs is never written during an update. An update goes to the inactive slot; only after verification and a confirmed good boot is it promoted. Power loss at any point leaves the device on its last good slot.
2. **Delta-first, full-image fallback.** Normal releases (~5% change ≈ 20 MB raw) ship as a ~10 MB signed change-set — well under the 50 MB/month cap. Major releases ship the full compressed partition image (~150 MB), downloaded in resumable chunks across months or over Wi-Fi.
3. **Signed manifest + monotonic version number.** Every release is signed by a key chained to an immutable root key in the bootloader. Installation is refused unless `release_version > last_good_version` — this is what blocks replay of an old, vulnerable *signed* release.
4. **Verify-then-promote boot.** The bootloader re-verifies slot hash and manifest signature every boot; the OS must report GOOD after a healthy boot or the bootloader reverts to the old slot.
5. **Everything is resumable.** Downloads, copies, and installs persist progress to disk; any power cut or connection drop resumes from the last consistent state.

## 2. Assumptions

- eMMC ≥ 2 GB, U-Boot as bootloader, ext4 rootfs, ARM Cortex-A class CPU (SHA-256 of 450 MB at boot takes well under a second).
- Rootfs is mounted read-only at runtime; all writable state lives in a data partition.
- Kernel ships inside the rootfs image (loaded by U-Boot from the slot partition), so it's updated with the same A/B mechanism.

## 3. Partition layout

| Part. | Size  | Contents |
|-------|-------|----------|
| p1    | 2 MB  | U-Boot, secure-boot state, built-in recovery image (TFTP/HTTP network boot for field repair) |
| p2    | 512 MB | rootfs slot A (ext4) |
| p3    | 512 MB | rootfs slot B (ext4) |
| p4    | 8 MB  | `meta` (ext4): signed manifest, key certificate, per-slot state (version, hash, status), `last_good_version` |
| p5    | 256 MB | `data` (ext4): download chunks, tree manifest, logs, telemetry, temp files |

- "Active" / "target" are logical: the update always targets the non-active slot.
- Target slot is never mounted while the device runs; the agent mounts it read-write only to apply the update (ext4 journal keeps it consistent across power loss).
- First update copies active→target internally (~5 s on eMMC, no network). Thereafter the target holds the previous release, so each update is just: copy active→target, then apply the delta.

## 4. Release artifacts (server side)

Per release the server builds and stores:

- **`manifest.json`** (signed), containing:
  - `release_version` — global monotonically increasing integer
  - `base_version` — the release this delta applies to
  - `type`: `delta` or `full`
  - payload URL, size, SHA-256; tree-manifest URL + hash; full-image URL + hash
  - `status`: `active` / `hold` / `withdrawn`
- **Delta payload** (~8–15 MB): compressed change-set = changed files (path, mode, content), delete list, symlinks and special files. Computed against the base release's rootfs.
- **Full payload** (~150 MB): zstd-compressed exact partition image.
- **Tree manifest** (~4 MB): sorted list of every file in the rootfs as `(path, mode, SHA-256)` — used for logical verification of the delta path (file-level edits make raw partition bytes non-deterministic, so we verify the tree, not the bytes).

Served over HTTPS via CDN with **HTTP Range support** (4 MB chunks).

## 5. Download

- Agent polls the manifest every ~6 h (jittered) over **HTTPS with pinned certificates** (~few KB/day — negligible).
- Accepts a release only if: signature valid, `release_version > last_good_version`, device's cohort is targeted, and **remaining monthly data budget ≥ payload + 10% headroom** (agent tracks cellular usage; if short, it waits for the cap to reset or uses Wi-Fi if available).
- Chunks are fetched with `Range` requests; each chunk's SHA-256 is checked against the manifest and written to `data/downloads/<release>/`; the persisted offset is updated after each chunk. Power loss or connection drop → resume from the offset.
- Retry policy: exponential backoff (1 min → 5 min → 30 min → 2 h, jittered); downloads only in the update window (e.g. 02:00–06:00 local) or when idle; self-throttled (≤512 KB/s on cellular).
- Full-image path streams chunks straight to the target partition (`dd` from HTTP Range) to avoid large temp storage; the partition hash is verified after completion.

**Budget math:** typical delta ≈ 10 MB + manifest ≈ 11 MB ≪ 50 MB/month ✓. A major full release (~150 MB) spans 3+ monthly caps → resumes across months (or Wi-Fi), or the operator raises the cap for that release. The agent is hard-stopped at the budget limit and never overspent.

## 6. Install (on-device agent)

1. **Verify payload**: all chunk hashes → full payload hash.
2. **Check base**: compute the active slot's tree hash (or use the stored tree manifest) and compare to the manifest's base tree. Mismatch (e.g. stale slot from an aborted earlier update) → fall back to full-image install.
3. **Prepare target**: if target is empty/stale, copy active→target (dd, internal).
4. **Apply**:
   - delta: extract change-set to `data/` temp, copy files into the (unmounted) target, preserving mode/symlinks/special files, apply delete list;
   - full: bytes already written to target.
5. **Verify target**:
   - full path: SHA-256 of the whole target partition vs manifest;
   - delta path: walk the target tree, compare every `(path, mode, SHA-256)` against the signed tree manifest.
6. **Record state** (atomic write to `meta`): target slot hash, version, status = `PENDING`.
7. **Reboot** (immediately or at end of update window).

Power loss at any step: on next run the agent re-verifies (chunk offset, target hash vs `meta`) and resumes from the last consistent state. A partially applied target fails verification → re-copy active→target and re-apply. The active slot is never touched, so the device always boots something good.

## 7. Boot and rollback

**Bootloader (U-Boot) flow, every boot:**

1. Read per-slot state from `meta`: `{version, hash, status ∈ {NONE, PENDING, GOOD, BAD}}`.
2. Verify the manifest signature with the root key (chain via release-key certificate). Invalid → recovery mode (network boot), never a dead device.
3. Pick slot to boot:
   - one slot `GOOD` → boot it;
   - a slot `PENDING` with the other `GOOD` → boot the `PENDING` slot (it's the new release);
   - recompute the SHA-256 of the chosen slot's partition and compare to `meta`. Mismatch → mark `BAD`, boot the other.
4. If the booted slot is `PENDING`, the OS must write `GOOD` to `meta` before the next boot. It doesn't (crash, power cut, hang) → next boot reverts to the `GOOD` slot. A hardware watchdog covers the "OS hangs before writing GOOD" case.
5. OS init, as its **first action**: if sanity checks pass (rootfs mounted, critical services up) write `GOOD` + current version; otherwise write `BAD`.
6. Both slots invalid → recovery mode.

**Guarantees:**

- Active slot is never written during an update → power cut mid-update = device simply reboots into the last good slot.
- A new slot is only ever booted after hash + signature verification, and only stays booted after an OS-confirmed GOOD boot. A bad release costs exactly one failed boot, then auto-reverts.
- No scenario in the design writes the only copy of a good rootfs — there are always two slots, and promotion happens only after verification.

## 8. Signing and anti-rollback

**Key hierarchy:**

- **K_root** — embedded in the bootloader flash (read-only, never exposed). The trust anchor; the bootloader verifies everything against it.
- **K_rel** — current release key that signs each release manifest. Its certificate is signed by K_root and stored in `meta`; the device verifies the chain K_rel → K_root. This allows release-key rotation and revocation (a revocation list in the manifest) without touching the immutable root key.

**Protection layers:**

| Threat | Defense |
|--------|---------|
| MitM on cellular link | TLS certificate pinning + signed manifest |
| Forged update | Manifest signature (K_rel → K_root); payload covered by manifest SHA-256 |
| Corrupted download (drops, power) | Per-chunk hashes + resumable download |
| **Replay of old vulnerable signed release** | `release_version` must exceed `last_good_version` (stored in `meta`, updated on GOOD boot) — an old release is validly signed but **rejected by version** |
| Attacker forging a "new" version | Impossible without K_rel/K_root |
| Bad release | A/B + hash verification + GOOD flag + signed revert release (below) |

**Rollback when a bad release already booted successfully** (it's marked GOOD, so it can't auto-revert): the server publishes a **revert release** — a new `release_version` (N+1) whose payload is the previous good rootfs, flagged `revert_to`. Devices on the bad version accept it (higher version, valid signature) and install it. The revert itself goes through a mini-canary.

**Catch-up:** the server keeps the last 3 releases for 90 days, publishing deltas against each; a device behind 3 releases downloads the full image instead.

## 9. Rollout

- **Cohorts:** `hash(device_id)` → stable groups 0–99. Stages:
  1. Internal lab (~100 devices)
  2. Canary 1% (~2,000) — 24–48 h
  3. 5% (~10,000) — 24 h
  4. 25% (~50,000) — 24 h
  5. 100% (200,000)
- **Gates per stage** (from device telemetry): install success ≥ 99.9%, boot-GOOD within 10 min ≥ 99.5%, rollback rate ≤ 0.5%, crash-free first hour ≥ 99.5%, no error-rate regression.
- **Auto-hold:** if a gate fails, the server publishes a signed manifest update (`status: hold`); agents stop accepting the release.
- **Rollback:** as above — signed revert release, staged again.
- **Throttling:** cohort + time-of-day jitter staggers 200k devices; server limits concurrent downloads; agents self-throttle. Total payload for a normal release ≈ 2 TB — spread over 1–2 weeks the CDN handles it.
- **Telemetry:** agent reports download/install/boot outcomes, version, and data usage in small batched messages (included in budget accounting). Server dashboard shows per-stage success and version distribution; alerts on gate failures.

## 10. Failure-mode summary

| Event | Outcome |
|-------|---------|
| Power cut during download | Resume from last verified chunk offset |
| Power cut during A→B copy / delta apply | Target fails verification → re-copy, re-apply; active slot untouched |
| Power cut right after reboot into new slot | OS never wrote GOOD → bootloader reverts to old slot next boot |
| Bad release boots but misbehaves | Auto-revert if it can't confirm GOOD; otherwise signed revert release (N+1) delivered next window |
| Attacker replays old signed release | Rejected: version ≤ `last_good_version` |
| Attacker forges new release | Rejected: invalid signature against K_root chain |
| Both slots corrupted (should be impossible) | U-Boot recovery image → network boot → field repair; device not bricked |

The two properties you asked for fall out of the structure directly: **no bricking** because the active rootfs is never modified and promotion requires verification + OS-confirmed boot; **no old-release rollback** because install acceptance requires both a valid signature *and* a version strictly greater than the last good one.

### Answer E

## OTA Update System Design

### 1. Constraints driving the design

| Constraint | Consequence |
|---|---|
| 400 MB image, 5% delta ≈ 20 MB | Full-image updates (400 MB) are impossible on a 50 MB/month budget → **deltas are mandatory**, with resumable chunked downloads |
| Metered cellular, frequent drops | Resumable downloads (HTTP `Range`), per-chunk checksums, checkpoint state persisted to flash so a power cut never means restart-from-zero |
| Power cut at any moment | Nothing is "committed" until the whole update is downloaded, verified, written, and booted successfully → **A/B dual-slot, atomic switch** |
| Never brick | Bootloader trial/rollback logic; signed, verified images; old slot stays intact until new slot proves it boots |
| No downgrade to vulnerable release | Signed manifests with monotonically increasing version + **anti-rollback counter in tamper-resistant storage**; device refuses images older than the stored minimum |

---

### 2. Partition layout

```
┌────────────┬──────────────┬──────────────┬──────────┬──────────┬─────────┬────────┐
│ boot (A/B) │ rootfs A     │ rootfs B     │ data     │ state    │ scratch │ recover│
│ u-boot env │ kernel+rootfs│ kernel+rootfs│ (persist)│ (small)  │ (delta) │ y/min  │
└────────────┴──────────────┴──────────────┴──────────┴──────────┴─────────┴────────┘
```

- **rootfs A / rootfs B** — two complete slots. The device always runs one; the other is the update target. Size each to fit the full 400 MB image plus headroom, so a *full* image can also be installed when the delta chain is too long (see §4).
- **scratch** — temporary area where delta download is reassembled before it's applied to the inactive slot. Never booted from. Survives reboots (so a dropped download resumes after a power cut).
- **state** — tiny, verifiable, duplicated with CRC: current slot, boot-trial count, **anti-rollback floor**, update policy metadata.
- **data** — user/app data, never touched by updates.
- Boot chain: ROM → verified bootloader (read-only, signed) → U-Boot verifies kernel + dtb in the selected slot → kernel enables `dm-verity` on the rootfs so runtime corruption is detected.

---

### 3. Signing and anti-rollback

- Images/manifests signed offline with **Ed25519** (small signatures, fast on embedded CPUs). Private key lives in an HSM, never on the server that serves updates; serving key and signing key separated.
- Each release carries a **signed manifest**: `{version, base_versions[], image_hash, delta_chunks[], min_kernel, release_date}`. The device verifies the manifest signature *and* the image/delta hashes before writing anything.
- **Anti-rollback (the "old vulnerable release" defense):**
  - Manifests carry a monotonically increasing integer `version`.
  - The device stores `min_allowed_version` in tamper-resistant storage (e.g., eMMC **RPMB** if available; otherwise the redundant state partition written under power-fail-safe protocol).
  - On receiving a manifest, the device rejects it unless `version > min_allowed_version`. A rollback attempt is simply refused, even if correctly signed — this kills replay of old vulnerable builds and downgrade attacks via MITM/compromised server.
  - The bootloader itself is also versioned/signed with the same floor concept, so an attacker can't boot an old verified chain.

---

### 4. Delta generation and download

**Server side** (per release, per device base version):
- Compute binary deltas against every deployed base version using **`zsync`/`bsdiff`/`casync`-style chunking** (casync or RAUC-style is a good fit; casync dedups by content chunk). A 5% change → ~20 MB delta, well inside the 50 MB budget with room for retries.
- Publish the delta as an ordered list of **fixed-size chunks with per-chunk SHA-256**, exposed via HTTP(S) with `Range` support. Chunks are content-addressed so different releases share unchanged chunks — re-download of unchanged parts costs nothing.

**Device side:**
1. Fetch manifest (tiny), verify signature, check version floor.
2. Fetch chunk list; download only missing chunks; resume from a **checkpoint file in scratch** on every retry/power cycle. Use HTTP `Range`, exponential backoff, and jitter so 200k devices don't stampede after a release.
3. After each chunk, verify its hash. When all chunks arrive, reassemble into scratch and verify the whole-image hash from the manifest.
4. Only now is the device allowed to write to the inactive slot.

Budget check: 20 MB delta + manifest + occasional retry ≤ 50 MB/month. A device missing many base versions can be offered a full image across two months, or a delta chain of ≤2 hops; beyond that, schedule a full-image download during a maintenance window (or via Wi‑Firmware-Over‑The‑Air if Wi‑Fi exists) rather than blowing the cap.

---

### 5. Install, boot, and rollback (power-cut safe)

The install sequence uses a **bootloader trial-count** mechanism (U-Boot `bootcount`/A/B with `tryboot`, as in RAUC/Mender):

1. **Write**: apply delta (or image) to inactive slot, writing to a staging area first, then an atomic rename/swap of slot pointers. Each pointer write is a small, CRC'd transaction in state — power cut mid-write leaves the old pointer valid.
2. **Mark trial**: set slot B as "next boot", increment boot-trial counter.
3. **Boot**: bootloader boots the trial slot. A userspace **"boot OK" service** must run within N minutes and explicitly confirm success (this also catches kernel-panics-after-mount that a plain boot flag would miss). On confirmation, counter resets, new slot becomes permanent, old slot is retained.
4. **Failure**: if the trial slot fails to confirm (crash, corruption, watchdog), the bootloader decrements the counter; after N failed attempts it automatically **flips back to the old slot** and reports the failure. No interaction needed — this is the brick-prevention guarantee.
5. **Rollback**: the previous slot remains intact indefinitely, so `rollback` = flip the pointer. `data` is schema-versioned forward-compatible so an old rootfs can still boot over new data.

Power cuts are safe at every step: before confirmation nothing is committed (old slot boots); after confirmation the new slot is permanent; the only shared mutable state (slot pointers, counters) uses duplicate-CRC transactional writes.

---

### 6. Rollout orchestration

- **Staged rollout** keyed by `hash(device_id) % 100`:
  - **Stage 0:** lab/fleet-canary set (hundreds). 24–72 h soak with success/failure telemetry.
  - **Stage 1:** 1% → 5% → 25% → 100%, each stage gated on: install success rate, first-boot success rate, crash rate, and device check-in rate (a device that stops checking in = suspect).
- **Server-side kill switch:** the rollout config is revocable; a manifest can be flagged `retracted`, and devices in the field refuse/roll back from it. Because the anti-rollback floor never goes down, retraction can't re-enable a vulnerable build.
- **Telemetry:** each device reports `{version, slot, attempt_count, error_code, data_used}`; dashboards gate promotion. Throttle server load with per-stage rate limits and device-side jittered retry windows.
- **Bandwidth hygiene:** report `data_used` per update; alert if any campaign approaches the 50 MB cap (indicating a bad delta or a device stuck in a retry loop).

---

### 7. Summary of guarantees

| Threat / failure | Defense |
|---|---|
| Power cut during download | Resumable chunked download; nothing committed until full-image hash verified |
| Power cut during write | Atomic slot-pointer transactions; old slot intact |
| Bad image that boots-crashes | Trial boot + bootcount → auto-flip to old slot |
| Attacker replays old signed release | Signed monotonic version + tamper-resistant rollback floor |
| Attacker tampers image | Ed25519 manifest + SHA-256 chunks + dm-verity |
| 200k-device stampede | Staged rollout, jittered retries, rate-limited CDN |
| 50 MB cap | ~20 MB deltas with chunk dedup and resume |

**Practical building blocks:** RAUC or Mender (A/B + rollback + casync deltas) on top of U-Boot A/B support, Ed25519-signed manifests, RPMB for the rollback floor — all of the above maps cleanly onto existing open-source components rather than requiring a bespoke system.

### Answer F

# Over‑The‑Air Update System Design
**Target:** 200k embedded Linux devices, metered cellular (≤ 50 MB/device/month), arbitrary power loss, no-brick guarantee, anti-rollback.

---

## 1. Partition Layout (A/B Dual-Slot)

```
┌─────────────────────── eMMC / flash ───────────────────────┐
│ boot0/boot1   (uboot, redundant, factory-shaded)           │
│ A_kernel   B_kernel                                          │
│ A_rootfs   B_rootfs     (400 MB each, ext4/squashfs)        │
│ A_data     B_data        (app/user data, preserved)         │
│ factory      (golden recovery + baseline, never modified)   │
│ metadata     (active-slot pointer, boot-attempt counters,   │
│               RPMB-backed rollback counter)                 │
└──────────────────────────────────────────────────────────────┘
```

- **Active slot pointer** lives in a small, redundant `metadata` partition (mirrored across two copies to survive power loss during write).
- **Factory slot**: read-only recovery image; if both A and B fail to boot, the bootloader falls back to it.
- **Boot counter logic**: on boot, bootloader increments attempt counter. If a slot boots 3× without the agent marking it "successful," the bootloader flips the active pointer back to the other slot. This is the rollback safety net independent of the agent.
- The **agent marks success** only after the new system boots, passes health checks, and the update transaction is committed.

---

## 2. Signing & Anti-Rollback

### Signing scheme
- **Ed25519** (small signatures, fast verify).
- Update package signed with a **release key**; package metadata signed by a **metadata key**; both verified by the bootloader/kernel *before* execution (verified boot + dm-verity on rootfs for integrity at runtime).
- Root CA key stored **offline (HSM)**; metadata/release keys in HSM or secure signing service. 2-of-3 threshold for any key rotation.

### Anti-rollback (no old vulnerable release)
1. **Monotonic version counter** embedded in signed metadata.
2. The counter is stored in a **write-once / RPMB-backed region** on the device. The bootloader refuses to boot any image whose version is lower than the stored counter.
3. The agent refuses to install any package whose version ≤ current version.
4. Because the counter is monotonic and RPMB-protected, an attacker cannot replay an old, signed-but-vulnerable release — even if they possess a valid signature for it.

> Note: "never brick" + "no rollback to old" are complementary: the *counter* prevents old releases; the *A/B + factory slot* prevents bricking.

---

## 3. Delta Generation & Package Format

- Rootfs is 400 MB; 5% changes ≈ **20 MB**. Use **bsdiff/vcdiff**-style deltas compressed with **zstd** (level 19–22) → expect **15–25 MB**, well under the 50 MB budget.
- Package contains:
  - `delta.bin` (binary patch old→new)
  - `manifest.json` (old hash, new rootfs SHA-256, version, size)
  - `signature` (over manifest)
- Server **validates** each generated delta against the real target hash before publishing. If a delta exceeds a **size guard (e.g., 30 MB)**, the build is rejected and a fallback to full-image delivery is scheduled for a low-usage window (or deferred).

---

## 4. Download (Resumable, Budget-Aware)

- **HTTP(S) Range requests** + server-side chunked manifest so a dropped connection resumes at byte offset.
- Client maintains `download_state` (offset, chunk hashes) in the metadata partition, written atomically.
- **Quota enforcement**: agent tracks bytes consumed this month; hard-stops at 48 MB (2 MB safety margin). Downloads pause and resume next billing cycle.
- Verify each chunk hash on arrival; verify final package hash against signed manifest before writing.
- **Backoff with jitter** to avoid 200k-device thundering herd on reconnect; prefer Wi‑Fi/off-peak windows when available.

---

## 5. Install & Boot

1. Download + verify → store `delta.bin` in a staging area.
2. Apply delta to the **inactive slot** (never the running one).
3. Verify inactive-slot rootfs hash against signed manifest.
4. Set active pointer to new slot + bump RPMB rollback counter **atomically** (write both, then a commit flag).
5. Reboot. Bootloader verifies signature + version ≥ counter, boots new slot.
6. Agent runs health checks (services up, kernel logs clean, network reachable). On success → mark "successful," clear boot counter, commit. On failure → boot counter expires, bootloader reverts to old slot automatically.

**Power-cut safety:** every step is idempotent and the active pointer is only flipped after the new slot is fully written and verified. Worst case, the device reboots into the old slot or factory slot — never a half-written bootable image.

---

## 6. Rollout

- **Cohort-based staged rollout**: random device IDs bucketed into cohorts; ramp 1% → 5% → 25% → 100% over days.
- **Health telemetry** uploaded post-update (success/failure, boot count, error class). Server monitors failure rate per cohort.
- **Automatic circuit breaker**: if failure rate in a cohort exceeds threshold, pause rollout and alert; previously-updated cohorts remain (they're stable), un-updated cohorts stay on old version.
- **Kill switch / pin**: server can pin a cohort to a version and revoke a bad release's metadata key if a critical flaw is found.
- Rollout scheduling respects the monthly data budget — spread full-image fallbacks across cycles.

---

## 7. Guarantees Recap

| Requirement | Mechanism |
|---|---|
| No brick | A/B + factory slot + boot-attempt counter rollback |
| Power-cut safe | Atomic active-pointer commit, idempotent steps, inactive-slot writes |
| No old vulnerable release | Signed monotonic version + RPMB anti-rollback counter |
| Attacker can't forge | Ed25519 + HSM root CA + verified boot |
| Data budget | ~20 MB deltas + resume + 48 MB client-side cap |
| Scale | Staged cohorts, jittered reconnect, telemetry-driven circuit breaker |

This design keeps typical monthly usage around 20–30 MB/device, leaves headroom for retries, and satisfies every hard constraint with layered, independent safety mechanisms.
