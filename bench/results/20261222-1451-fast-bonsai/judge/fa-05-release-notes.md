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

### Answer B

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
