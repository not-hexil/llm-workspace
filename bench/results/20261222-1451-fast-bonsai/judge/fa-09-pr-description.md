# Task fa-09-pr-description

## Prompt

Write a pull request title and description for this diff: what changed, why, behaviour changes, and how
a reviewer should test it.

Files given to the model (read them under bench/): fixtures/fast/docs/pr.diff

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. New repeatable --exclude GLOB option that skips matching files
2. Compression now writes to a .gz.part temp file and renames atomically, so a crash cannot leave a truncated .gz
3. Sort order now breaks mtime ties by name (deterministic); file listing factored into managed()
4. Behaviour changes are described accurately; nothing false about the dry-run path (it still reuses the list from before compression)
5. Concrete test plan (e.g. exclude pattern, interrupted compression, dry-run, equal mtimes)
6. No invented changes

## Answers

### Answer A

The repo contains only the fixture diff, so here's the PR write-up based on it:

---

**Title:** logtrim: add `--exclude` globs and make gzip creation atomic

**Description:**

## What changed

- **New `--exclude GLOB` option** (repeatable): files matching any of the given globs are skipped entirely — not compressed, not deleted, and not counted toward the size total. Example: `--exclude 'audit*'`.
- **File listing factored into `managed()`**: applies the pattern + exclude filters and sorts by `(st_mtime, name)` — oldest first, with name as a deterministic tie-break.
- **Atomic gzip creation**: the compressed file is now written to `<name>.gz.part` and moved into place with `os.replace()` after `copystat`, instead of being written directly to `<name>.gz`. The original is unlinked only after the `.gz` exists.

## Why

- A crash mid-`copyfileobj` in the old code could leave a truncated `.gz` — and the original would then be unlinked, losing the data. Writing to a temp file and renaming makes the `.gz` appear only when complete.
- Operators need a way to keep specific files (e.g. audit logs) out of trim/compress scope.
- Sorting by mtime alone was non-deterministic for files with equal mtimes (order came from `glob()`); the name tie-break makes "oldest first" stable across runs.

## Behaviour changes

- Files matching an `--exclude` glob are now invisible to every stage: they are not compressed, not deleted, and not included in `total`.
- Ties in mtime are now ordered by filename rather than glob order.
- On a crash during compression you may now find a stale `.gz.part` left behind (harmless — it doesn't match the log pattern and is never picked up by trim), whereas before you could lose the original file.
- Dry-run behaviour is unchanged: the file list is not recomputed after the (skipped) compression pass.

## How to test

1. Set up a scratch dir with `a.log` (old), `b.log` (old, same mtime as `a.log` to check the tie-break), `c.log` (new), and `audit_1.log` (old).
2. Dry run with `--exclude 'audit*'`: verify `audit_1.log` is not listed for compression or deletion and is excluded from the total.
3. Dry run without `--exclude`: verify ordering is oldest-first with the name-based tie-break.
4. Real run with small `--compress-after` and `--keep`: verify `.gz` files are created, originals deleted, and mtimes preserved (`copystat`).
5. Crash test: start compression of a large file and `kill -9` the process mid-run — verify the original `.log` is intact and no truncated `.gz` exists (a `.gz.part` may remain).
6. Verify exclusion also respects the `--keep` budget: excluded files must not count toward the "N newest" that are never deleted.

---

### Answer B

Here's a pull request title and description for the diff:

---

**Title:**
`Add --exclude globs, atomic gzip, and deterministic sort`

**Description:**

## What changed

1. **New `--exclude GLOB` flag (repeatable)** — skip any file whose name matches a given glob from all management (neither compression nor deletion). Example: `--exclude 'audit*'`.
2. **Atomic gzip compression** — `.gz` files are now written to a temp `<name>.gz.part` file, metadata is copied, then the temp is atomically renamed into place via `os.replace()`, and only then is the original deleted.
3. **Deterministic ordering** — the file list is sorted by `(mtime, name)` instead of `mtime` alone, so ties in modification time are broken by filename.
4. **Refactor** — file selection is consolidated into a single `managed()` helper, reused for both the initial scan and the post-compression re-scan, so `--exclude` is applied consistently everywhere.

## Why

- `--exclude` lets you protect specific files (e.g. audit logs) from trimming while still trimming the rest.
- A crash mid-compression can no longer leave a truncated `.gz`; the original is only removed after a valid `.gz` exists.
- Sorting by `(mtime, name)` makes the ordering — and therefore which files get compressed/deleted — fully deterministic, which matters for reproducibility and testing.

## Behaviour changes

- Files matching any `--exclude` glob are ignored entirely (previously there was no way to protect a file).
- For files with identical `mtime`, the lexicographically earlier name is now treated as "older" and is the one that gets compressed/deleted.
- On normal runs the output is unchanged; the difference only appears under crash conditions (no truncated `.gz`) and when using `--exclude`.
- Caveat: a leftover `.gz.part` may remain after a crash. It won't match a `.gz` pattern, but could itself be picked up on a later run if it matches the glob pattern.

## How to test

1. **Exclude** — Create old `log1.log`, `log2.log`, and `audit.log` in a temp dir, then run:
   ```
   python logtrim.py <dir> --compress-after 1 --keep 1 --exclude 'audit*'
   ```
   Verify: `audit.log` is untouched; the others are compressed/deleted per budget. Try a second glob with `--exclude 'audit*' --exclude 'keep*'`.
2. **Atomic gzip** — On a successful run, verify the result is a valid archive (`gunzip -t`) and the original is gone. For the crash path, inspect the code: it must write to `<name>.gz.part`, `copystat`, then `os.replace`, then `unlink`. (A live kill test is flaky, so a review of the ordering is sufficient.)
3. **Deterministic sort** — Create `a.log` and `b.log` with the same `mtime` (e.g. `touch -d`), run with `--keep 1`, and confirm the compressed/deleted file is `a.log` (lexicographically first).
4. **Dry-run** — Run with `-n` and confirm no files change and `--exclude` is respected.
5. **Regression** — Run with no `--exclude` and confirm compression/deletion behaves as before.

---

Want me to save this to a file (e.g. `PR.md`) or adjust the tone/length?
