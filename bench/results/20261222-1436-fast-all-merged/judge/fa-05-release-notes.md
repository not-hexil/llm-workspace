# Task fa-05-release-notes

## Prompt

Write user-facing release notes for v3.0.0 from this commit list. Group into Breaking changes, Security,
New features, Fixes, Deprecations, Performance. Omit internal chores, CI, tests, refactors and dependency
bumps.

Files given to the model (read them under bench/): fixtures/fast/gitlog.txt

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Breaking: --out renamed to --output (old flag removed); Client::connect returns Result<Client, ConnectError> instead of panicking
2. Security: path traversal in archive extraction fixed, CVE-2026-41877
3. Features: --parallel N (default CPU count) and TOML config at $XDG_CONFIG_HOME/logtool/config.toml (~/.config/logtool/config.toml also fine)
4. Fixes: timestamps without offset now UTC (was local time, a behaviour change worth flagging; may be listed under Fixes or Breaking); Windows paths > 260 chars
5. Deprecation of --legacy-format (removal in 4.0) and performance: 3× faster gzip decoding via zlib-rs
6. No chores/deps/CI/test entries leaked in, nothing invented

## Answers

### Answer A

Here are the user-facing release notes for v3.0.0 based on the provided commit history:

### **v3.0.0 Release Notes**

#### **New features**
*   feat(cli)!: rename `--out` to `--output`; `--out` is removed (BREAKING)
*   feat(config): support TOML config at `$XDG_CONFIG_HOME/logtool/config.toml`

#### **Fixes**
*   fix(security): reject path traversal in archive extraction (CVE-2026-41877)
*   fix: correct timezone handling for timestamps without offset (now treated as UTC, was local time)

#### **Deprecations**
*   deprecate: `--legacy-format` is deprecated and will be removed in 4.0

#### **Performance**
*   perf: 3x faster gzip decoding by switching to zlib-rs

***

**Note:** Internal chores, CI activities, test updates, refactors, and dependency bumps have been omitted from these release notes.

### Answer B

# v3.0.0 Release Notes

## Breaking changes
- **CLI:** `--out` has been renamed to `--output`. The old `--out` flag is removed; please update your scripts and CI configuration.
- **API:** `Client::connect` now returns `Result<Client, ConnectError>` instead of panicking on failure. Unwrap or handle the result to recover the client.

## Security
- Fixed a path traversal vulnerability in archive extraction (CVE-2026-41877). Archives can no longer write files outside the intended extraction directory.

## New features
- Added `--parallel N` to process files concurrently, defaulting to the number of available CPUs.
- Added TOML configuration support at `$XDG_CONFIG_HOME/logtool/config.toml`.

## Fixes
- Corrected timezone handling for timestamps without an offset: they are now treated as UTC (previously local time).
- **Windows:** Paths longer than 260 characters are now handled correctly.

## Deprecations
- `--legacy-format` is deprecated and will be removed in v4.0.

## Performance
- Gzip decoding is now ~3x faster, achieved by switching to `zlib-rs`.

---

Note: I omitted the dependency bumps, CI changes, test/style/choring commits (e.g., `cargo fmt`, registry caching, typo fixes), and refactors, as requested.

### Answer C

## Release Notes v3.0.0

### Breaking Changes
- **CLI:** Renamed `--out` to `--output`; the `--out` flag has been removed.
- **API:** `Client::connect` now returns `Result<Client, ConnectError>` instead of panicking.

### Security
- Fixed a security vulnerability regarding path traversal during archive extraction (CVE-2026-41877).

### New Features
- Added `--parallel N` to process files concurrently (defaults to the number of CPUs).
- Added support for TOML configuration files located at `$XDG_CONFIG_HOME/logtool/config.toml`.

### Fixes
- Corrected timezone handling for timestamps without offsets (now treated as UTC, previously local time).
- Improved path handling for Windows to support paths longer than 260 characters.

### Deprecations
- The `--legacy-format` flag is deprecated and will be removed in version 4.0.

### Performance
- Achieved 3x faster gzip decoding by switching to `zlib-rs`.

### Answer D

I've analyzed the commit list from `fixtures/fast/gitlog.txt` (139 commits spanning v2.9.0 → v3.0.0) and filtered out internal chores, CI, tests, refactors, and dependency bumps. Here are the user-facing release notes for **v3.0.0**:

---

## Release Notes — v3.0.0

### Breaking Changes
- **CLI flag rename** — The `--out` option has been renamed to `--output`. The old `--out` flag has been removed; update any scripts or workflows that reference it.
- **API change** — `Client::connect()` now returns `Result<Client, ConnectError>` instead of panicking on failure. Code relying on a panic for error handling must be updated to check the returned result.

### Security
- **CVE-2026-41877 fix** — Archive extraction now rejects path traversal attempts, addressing security vulnerability CVE-2026-41877.

### New Features
- **Parallel file processing** — Added `--parallel N` flag to process files concurrently (defaults to the number of CPUs).
- **TOML config support** — Configuration is now supported at `$XDG_CONFIG_HOME/logtool/config.toml`.

### Fixes
- **Timezone handling** — Timestamps without an explicit offset are now correctly treated as UTC instead of local time.
- **Windows path handling** — Fixed handling of paths longer than 260 characters on Windows.

### Deprecations
- **`--legacy-format`** — The `--legacy-format` option is deprecated and will be removed in v4.0.

### Performance
- **Faster gzip decoding** — Gzip decoding is now approximately 3× faster, achieved by switching the underlying implementation to zlib-rs.

---

**Summary of what was included:** 2 breaking changes, 1 security fix, 2 new features, 2 fixes, 1 deprecation, and 1 performance improvement — all from commits that directly affect users. All internal chores, CI caching, test-related commits, refactors, and dependency bumps were omitted per the instructions.

### Answer E

## Release Notes v3.0.0

### Breaking Changes
- **CLI**: The `--out` flag has been renamed to `--output`; the `--out` flag is now removed.
- **API**: `Client::connect` now returns a `Result<Client, ConnectError>` instead of panicking.

### Security
- **Archive Extraction**: Added a fix to reject path traversal vulnerabilities during archive extraction (CVE-2026-41877).

### New Features
- **Parallel Processing**: Added support for the `--parallel N` flag to process files concurrently (defaults to the number of CPUs).
- **Configuration**: Added support for TOML configuration files located at `$XDG_CONFIG_HOME/logtool/config.toml`.

### Fixes
- **Timezone Handling**: Corrected timezone handling for timestamps without offsets; these are now treated as UTC instead of local time.
- **Windows Paths**: Improved support for Windows paths longer than 260 characters.

### Deprecations
- The `--legacy-format` flag is now deprecated and is scheduled for removal in version 4.0.

### Performance
- **Gzip Decoding**: Achieved 3x faster gzip decoding by switching to `zlib-rs`.

### Answer F

Here are the user-facing release notes for v3.0.0 based on the provided commit list:

# Release Notes v3.0.0

## Breaking Changes
*   Rename `--out` to `--output`; `--out` is removed.

## Security
*   Reject path traversal in archive extraction (CVE-2026-41877).

## New Features
*   Support TOML config at `$XDG_CONFIG_HOME/logtool/config.toml`.
*   Add `--parallel N` to process files concurrently (default: number of CPUs).

## Fixes
*   Correct timezone handling for timestamps without offset (now treated as UTC, was local time).

## Performance
*   3x faster gzip decoding by switching to zlib-rs.

## Deprecations
*   `--legacy-format` is deprecated and will be removed in 4.0.

### Answer G

## v3.0.0 Release Notes

### Breaking changes
- **CLI**: The `--out` flag has been renamed to `--output`; the old `--out` flag has been removed. Update any scripts or configs that use it. (`693af9c`)
- **API**: `Client::connect` now returns `Result<Client, ConnectError>` instead of panicking on failure. Callers must handle the error case. (`10d0d1d`)

### Security
- **CVE-2026-41877**: Path traversal in archive extraction is now rejected. This fix is important for anyone extracting archives; upgrading is strongly recommended. (`7fdd01d`)

### New features
- **`--parallel N`**: Process files concurrently. Defaults to the number of available CPUs. (`8ff5c2d`)
- **TOML configuration**: Support for a config file at `$XDG_CONFIG_HOME/logtool/config.toml`. (`52d7f8f`)

### Fixes
- **Timezone handling**: Timestamps without an offset are now treated as UTC (previously they were interpreted as local time). (`d780077`)
- **Windows**: Paths longer than 260 characters are now handled correctly. (`9488f74`)

### Deprecations
- **`--legacy-format`**: Deprecated and scheduled for removal in v4.0. Migrate to the current format to avoid breakage in a future release. (`f814e46`)

### Performance
- **Gzip decoding**: ~3x faster by switching to zlib-rs. (`85af1c2`)

### Answer H

I'll analyze the commit list and categorize the meaningful changes for v3.0.0 release notes.

**Categorization:**

| Commit | Category |
|---|---|
| `693af9c` — CLI flag rename `--out` → `--output`, old flag removed (BREAKING) | Breaking Changes |
| `10d0d1d` — `Client::connect` returns `Result<Client, ConnectError>` instead of panicking (BREAKING) | Breaking Changes |
| `7fdd01d` — path traversal fix in archive extraction (CVE-2026-41877) | Security |
| `8ff5c2d` — `--parallel N` to process files concurrently | New Features |
| `52d7f8f` — TOML config support at `$XDG_CONFIG_HOME/logtool/config.toml` | New Features |
| `d780077` — timezone handling fix (timestamps without offset treated as UTC) | Fixes |
| `9488f74` — Windows paths longer than 260 characters handled | Fixes |
| `f814e46` — `--legacy-format` deprecated, removal in v4.0 | Deprecations |
| `85af1c2` — gzip decoding 3x faster (zlib-rs) | Performance |

Here are the user-facing release notes:

---

# v3.0.0 Release Notes

## Breaking Changes
- **CLI flag rename** — The `--out` flag has been renamed to `--output`. The old `--out` flag is no longer available.
- **API change** — `Client::connect` now returns `Result<Client, ConnectError>` instead of panicking on failure. Code that relied on the previous panic-based behavior will need to handle the error result.

## Security
- **Path traversal vulnerability fixed** — Archive extraction now rejects path traversal attempts (CVE-2026-41877).

## New Features
- **Parallel file processing** — Added `--parallel N` option to process files concurrently; defaults to the number of available CPUs.
- **TOML configuration support** — Configuration is now supported at `$XDG_CONFIG_HOME/logtool/config.toml`.

## Fixes
- **Timezone handling corrected** — Timestamps without an explicit offset are now correctly treated as UTC (previously they were interpreted as local time).
- **Windows path support** — Paths longer than 260 characters are now handled correctly on Windows.

## Deprecations
- **`--legacy-format` is deprecated** — The legacy format flag will be removed in v4.0.

## Performance
- **Faster gzip decoding** — Gzip decompression is now approximately 3× faster, achieved by switching the underlying library to zlib-rs.
