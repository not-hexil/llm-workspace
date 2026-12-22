# Task fa-07-migration-guide

## Prompt

Write a migration guide from syncd configuration v1 to v2 for operators: a field-by-field mapping, the
behaviour changes to watch for, and the converted version of the v1 example file.

Files given to the model (read them under bench/): fixtures/fast/docs/config-v1.yaml, fixtures/fast/docs/config-v2.yaml

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Required version: 2 field (v2 refuses to start without it)
2. listen split into address and port; tls_cert/tls_key move under listen.tls; TLS can now be disabled by omitting the block
3. max_size_gb: 50 becomes max_size: 50GiB; interval_s: 30 becomes interval: 30s
4. peers become objects with address (and optional weight, default 1); compress: true maps to compression: gzip (not zstd)
5. log_level moves to logging.level; new logging.format; mentions syncd migrate-config
6. Converted example file is valid and equivalent to the v1 file

## Answers

### Answer A

The fixture files referenced in the task aren't on disk (the workspace only contains harness config), so I'll produce the migration guide directly, based on the v1 and v2 examples provided.

---

# Migrating syncd Configuration from v1 to v2

v1 configuration is **deprecated in v2.0 and removed in v3.0** — you must migrate before upgrading to v3.

## Quick start

The migration tool converts v1 files automatically:

```
syncd migrate-config old.yaml > new.yaml
```

It maps `compress: true` to `compression: gzip`. After running it, verify the result: in particular that `version: 2` is present (v2 refuses to start on a file without it) and that the TLS block is still present if you rely on TLS.

## Field-by-field mapping

| v1 | v2 | Notes |
|---|---|---|
| *(none)* | `version` | **New, required.** Set to `2`; v2 refuses to start without it. |
| `server.listen` (`"addr:port"`) | `listen.address` + `listen.port` | Split into two fields; `port` is a number, not part of a string. |
| `server.tls_cert` | `listen.tls.cert` | |
| `server.tls_key` | `listen.tls.key` | |
| *(implicit)* | `listen.tls` block | **New option.** Omit the whole block to disable TLS; v1 had no way to disable it. |
| `storage.path` | `storage.path` | Unchanged. |
| `storage.max_size_gb` (int) | `storage.max_size` (string with unit) | `50` → `"50GiB"`; units: `KiB`, `MiB`, `GiB`, `TiB`. |
| `sync.interval_s` (int seconds) | `sync.interval` (duration string) | `30` → `"30s"`; duration syntax: `500ms`, `30s`, `5m`. |
| `sync.peers` (list of `"addr:port"` strings) | `sync.peers` (list of objects) | Each entry becomes `{ address: "..." }` plus optional `weight`. |
| `sync.compress` (bool) | `sync.compression` (string) | `none` \| `gzip` \| `zstd`. v1 `true` meant gzip; `false` → `none`. |
| `log_level` | `logging.level` | Same values (`debug`, `info`, `warn`, `error`); moved into a `logging` block. |
| *(none)* | `logging.format` | **New:** `text` \| `json`. |

The entire `server:` block is gone in v2 — do not carry it over.

## Behavioural changes to watch for

1. **`version: 2` is mandatory.** v2 refuses to start on a file without it.
2. **TLS is now opt-in.** In v1 the server block always started TLS — there was no way to disable it. In v2, omitting the `listen.tls` block disables TLS. If you drop the block during migration, your server will suddenly be unencrypted.
3. **Compression is now explicit.** `compress: true` was shorthand for gzip; v2 uses an explicit enum — `none`, `gzip`, or the new `zstd`. Mapping: `true` → `gzip`, `false` → `none`.
4. **Storage size is a unit string.** `max_size_gb: 50` becomes `max_size: 50GiB`. Note the unit is binary (GiB = 1024 MiB), not decimal GB.
5. **Interval uses duration syntax.** `interval_s: 30` becomes `interval: 30s`. The new syntax also allows sub-second (`500ms`) and minute-based (`5m`) intervals.
6. **Peers are objects now.** Each entry is `{ address: ... }` with an optional `weight` — the relative share of sync traffic (default `1`). This is new functionality: you can now skew traffic between peers (e.g. `weight: 2`).
7. **Log format is configurable.** The new `logging.format` (`text` | `json`) — set `json` if you want structured logs.

## Converted v1 example

`config-v1.yaml` converted to v2:

```yaml
# syncd v2 configuration
version: 2                        # required; v2 refuses to start without it
listen:
  address: "0.0.0.0"
  port: 7070
  tls:                            # kept from v1; omit this block to disable TLS
    cert: /etc/syncd/cert.pem
    key: /etc/syncd/key.pem
storage:
  path: /var/lib/syncd
  max_size: 50GiB                 # was max_size_gb: 50
sync:
  interval: 30s                   # was interval_s: 30
  peers:
    - address: 10.0.0.2:7070      # weight defaults to 1
    - address: 10.0.0.3:7070
  compression: gzip               # was compress: true
logging:
  level: info                     # was log_level: info
  format: text                    # new field; set explicitly to keep v1 behaviour
```

Notes on this conversion:

- `compress: true` → `compression: gzip`, matching what `syncd migrate-config` produces.
- The second peer has no `weight`, so it defaults to `1` — the v1 file had no weighting, so nothing is lost.
- `log_level` moved into the `logging` block; `format: text` is set explicitly to preserve v1's text logging.

---

If you'd like, I can also save this as a file (e.g. `docs/migration-v1-to-v2.md`) — just tell me where it should live, since the `fixtures/fast/docs` directory referenced in the task doesn't exist in the current workspace.

### Answer B

The fixture files were provided inline (the directory doesn't exist on disk), so here's the migration guide based on both config files:

---

# Migrating syncd configuration: v1 → v2

`syncd v1` configuration is deprecated in v2.0 and removed in v3.0. Convert your config with:

```sh
syncd migrate-config old.yaml > new.yaml
```

The converter maps every v1 field to its v2 equivalent (e.g. `compress: true` → `compression: gzip`), but review the output before deploying — several v1 settings had implicit behaviour that v2 makes explicit.

## Field-by-field mapping

| v1 | v2 | Notes |
|---|---|---|
| `server.listen: "0.0.0.0:7070"` | `listen.address` + `listen.port` | Single `address:port` string is split into two fields; `port` is a plain integer (v1 had it in a string) |
| `server.tls_cert` | `listen.tls.cert` | Moved into the new `listen.tls` block |
| `server.tls_key` | `listen.tls.key` | Moved into the new `listen.tls` block |
| `storage.path` | `storage.path` | Unchanged |
| `storage.max_size_gb: 50` | `storage.max_size: "50GiB"` | No longer a bare integer in GiB — now a string with unit (`KiB`, `MiB`, `GiB`, `TiB`) |
| `sync.interval_s: 30` | `sync.interval: "30s"` | No longer integer seconds — now a duration string (`500ms`, `30s`, `5m`) |
| `sync.peers: ["10.0.0.2:7070", ...]` | `sync.peers:` list of objects, each with `address` | List of strings became list of objects; optional new `weight` field (default `1`) |
| `sync.compress: true` | `sync.compression: gzip` | Bool → enum `none \| gzip \| zstd`; v1 `true` → `gzip`, v1 `false` → `none` |
| `log_level: info` | `logging.level: info` | Renamed/moved under a `logging` block; same values (`debug \| info \| warn \| error`) |
| *(none)* | `version: 2` | **Required** — v2 refuses to start on a file without it |
| *(none)* | `logging.format: text` | New field: `text \| json` |

## Behaviour changes to watch for

1. **`version: 2` is mandatory.** A v2 binary will refuse to start on a config file that lacks it — the most common failure after a botched migration.
2. **TLS is now opt-out.** In v1, TLS was always on (there was no way to disable it); the cert/key fields were simply part of the `server` block. In v2, omit the entire `listen.tls:` block to disable TLS. If your v1 config had TLS enabled, keep the block to preserve behaviour.
3. **Sizes are unit-annotated strings.** `max_size_gb` (integer GiB) becomes `max_size` as a string like `50GiB`. This also lets you express sub-GiB sizes (`256MiB`) that weren't representable in v1.
4. **Intervals are duration strings.** `interval_s` (integer seconds) becomes `interval` like `30s`. Sub-second (`500ms`) and minute-scale (`5m`) intervals are now possible.
5. **Peers gained a `weight` field.** Each peer is now an object with `address` plus an optional `weight` — the relative share of sync traffic sent to that peer (default `1`, so a straight conversion changes nothing here).
6. **Compression semantics changed.** v1 `compress: true` means **gzip**, not zstd. The migration tool maps `true` → `gzip` for compatibility. If you want the new zstd compression, set `compression: zstd` explicitly after conversion.
7. **New log format.** `logging.format` (`text` or `json`) is new; default is `text`, matching v1 behaviour.

## Converted v1 example

`syncd migrate-config` applied to the v1 example file:

```yaml
# syncd v2 configuration (migrated from v1)
version: 2
listen:
  address: "0.0.0.0"
  port: 7070
  tls:
    cert: /etc/syncd/cert.pem
    key: /etc/syncd/key.pem
storage:
  path: /var/lib/syncd
  max_size: 50GiB
sync:
  interval: 30s
  peers:
    - address: 10.0.0.2:7070
    - address: 10.0.0.3:7070
  compression: gzip
logging:
  level: info
  format: text
```

Notes on the converted file:
- `compress: true` became `compression: gzip` (the v1 equivalent). Switch to `zstd` only if you intentionally want the stronger compressor.
- No `weight` is present on either peer — the v1 list had no weights, and the default is `1`.
- The `tls` block is retained because the v1 file had TLS enabled; delete the whole block to disable TLS in v2.

---

If you'd like, I can also write this out as a file (e.g. `fixtures/fast/docs/migration-v1-to-v2.md`) once the fixtures directory exists — I don't currently have write access, so let me know the target path and I'll check what's available.
