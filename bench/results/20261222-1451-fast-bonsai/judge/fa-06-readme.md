# Task fa-06-readme

## Prompt

Write a README.md for this tool: what it does, installation (it is a single Python 3 script), usage,
every option with its default, exit codes, and two realistic examples (one cron job).

Files given to the model (read them under bench/): fixtures/fast/docs/logtrim.py

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Explains the algorithm: oldest first, optional gzip of files older than --compress-after days, then delete oldest until under budget, never touching the --keep newest files; symlinks skipped
2. Documents all options exactly: dir, --max-size (required, K/M/G), --pattern (*.log*), --compress-after (1, 0 disables), --keep (3), -n/--dry-run, -q/--quiet
3. Exit codes 0 ok, 2 not a directory, 3 still over budget (protected by --keep); mentioning that argparse usage errors also exit 2 is a plus, not required
4. Examples are valid invocations, including a correct cron line
5. Installation instructions fit a single-file script (copy, chmod +x, python3)
6. No invented options or behaviour

## Answers

### Answer A

I checked the environment: the `logtrim.py` script isn't actually on disk (it was provided as inline context), and the `fixtures/fast/docs/` directory doesn't exist yet. I also only have read-only tools available here (no file-write tool), so I can't create the file directly.

Below is the complete `README.md`, ready to save to `fixtures/fast/docs/README.md`. It's written strictly from the script's behavior, with every option/default, the exit codes, and two examples (one a cron job).

```markdown
# logtrim

Keep log files under a total size budget by compressing or deleting the oldest files.

## What it does

`logtrim` looks at the log files in a directory, keeps the total size below a budget you set, and trims the oldest files to get there. It does two things, in order:

1. **Compress** old uncompressed log files with `gzip` (optional, controlled by `--compress-after`).
2. **Delete** the oldest files until the total size fits under the budget.

Files are considered oldest-first (by modification time), so the most recent logs are always the first to be kept. The `--keep` N newest files are protected and never deleted, even if that leaves you over budget.

## Installation

`logtrim` is a single self-contained Python 3 script with no third-party dependencies. It ships with a `#!/usr/bin/env python3` shebang, so you just need a working Python 3.

Run it directly:

```sh
python3 logtrim.py /var/log/myapp --max-size 500M
```

Or make it executable and use the shebang:

```sh
chmod +x logtrim.py
./logtrim.py /var/log/myapp --max-size 500M
```

To use it as a regular command, install it into your `PATH`:

```sh
sudo install -m 0755 logtrim.py /usr/local/bin/logtrim
logtrim /var/log/myapp --max-size 500M
```

## Usage

```
logtrim DIR --max-size SIZE [--pattern GLOB] [--compress-after DAYS] [--keep N] [-n] [-q]
```

`DIR` is the directory that holds the log files. `--max-size` is the total size budget for all managed files.

## Options

| Option | Default | Description |
| --- | --- | --- |
| `DIR` | — (required) | Directory that holds the log files. |
| `--max-size SIZE` | — (required) | Total size budget, e.g. `500M` or `2G`. Accepts `K`, `M`, `G` suffixes, or a bare byte count. |
| `--pattern GLOB` | `*.log*` | Glob of files to manage. |
| `--compress-after DAYS` | `1` | Before deleting anything, gzip uncompressed files older than DAYS days. `0` disables compression. |
| `--keep N` | `3` | Never delete the N newest files, even if that leaves you over budget. |
| `-n`, `--dry-run` | off | Print the actions that would be taken without changing any files. |
| `-q`, `--quiet` | off | Only print errors; suppress normal output. |

Notes:

- Only regular files matching the pattern are managed; symbolic links are ignored.
- `--compress-after` never touches the `--keep` newest files, and never compresses files that already end in `.gz`.
- In a dry run, the budget is computed from the current (uncompressed) sizes, because no files are actually changed.

## Exit codes

| Code | Meaning |
| --- | --- |
| `0` | Success — total size is within budget. |
| `2` | Usage error (e.g. `DIR` is not a directory). |
| `3` | Still over budget after deleting every deletable file (the `--keep` newest files were protected). An explanation is printed to stderr. |

## Examples

### Example 1 — One-off trim

Keep the logs in `/var/log/myapp` under 500 MB, compress anything older than 3 days, and protect the 5 most recent files:

```sh
logtrim /var/log/myapp --max-size 500M --compress-after 3 --keep 5
```

Dry-run first to see what would happen:

```sh
logtrim /var/log/myapp --max-size 500M --compress-after 3 --keep 5 -n
```

### Example 2 — Cron job

Run every hour at :15, keeping the application logs under 1 GB and keeping the last 7 files:

```cron
15 * * * * /usr/local/bin/logtrim /var/log/myapp --max-size 1G --compress-after 2 --keep 7 >> /var/log/logtrim.cron.log 2>&1
```
```

If you'd like, I can adjust the tone, add a "How it works" section, or reformat the options into prose instead of a table. Just let me know.

### Answer B

I've reviewed the script thoroughly. Note: this environment only provides read-only tools (read/grep/find/ls), and the script exists only as the inline file you shared — there is no write capability, so I can't create the file on disk. Here is the complete `README.md`, ready to save at `fixtures/fast/docs/README.md`:

---

```markdown
# logtrim

Keep log files under a size budget by compressing or deleting the oldest files.

`logtrim` looks at a directory of log files (matched by a glob pattern), gzips
uncompressed files older than a configurable age, and then deletes the oldest
files until the remaining total size fits the budget. The N newest files are
never deleted, even if that leaves the directory over budget.

## What it does

1. Lists all regular files in `dir` matching `--pattern` (symlinks are
   ignored), ordered oldest first by modification time.
2. If `--compress-after` is non-zero, every file older than that age — except
   the `--keep` newest — is gzip-compressed in place (`app.log` →
   `app.log.gz`), the original is deleted, and the mtime is preserved on the
   `.gz`.
3. While the total size exceeds `--max-size`, the oldest deletable files
   (everything except the `--keep` newest) are deleted, one at a time.
4. If the budget is still exceeded because the protected files are too large,
   the overage is reported on stderr and the tool exits non-zero.

Compressed files (e.g. `app.log.gz`) also match the default pattern `*.log*`,
so they count toward the budget.

## Installation

`logtrim` is a single Python 3 script (3.6+) with no dependencies beyond the
standard library.

```sh
chmod +x logtrim.py

# Option A: invoke by path
./logtrim.py /var/log/app --max-size 500M

# Option B: install on the PATH
sudo cp logtrim.py /usr/local/bin/logtrim
```

## Usage

```
logtrim DIR --max-size SIZE [OPTIONS]
```

## Options

| Option                | Default  | Description                                                                 |
|-----------------------|----------|-----------------------------------------------------------------------------|
| `DIR`                 | —        | Directory that holds the log files (required positional argument)           |
| `--max-size SIZE`     | —        | Total size budget. Accepts `K`, `M`, `G` suffixes (e.g. `500M`, `2G`); bare numbers are bytes (required) |
| `--pattern GLOB`      | `*.log*` | Files to manage (regular files only, symlinks ignored)                     |
| `--compress-after DAYS` | `1`    | Gzip uncompressed files older than DAYS days before deleting anything; `0` disables compression |
| `--keep N`            | `3`      | Never delete the N newest files, even over budget                          |
| `-n`, `--dry-run`     | off      | Print actions without changing files                                        |
| `-q`, `--quiet`       | off      | Only print errors                                                           |

Notes:

- `--compress-after` applies only to files outside the `--keep` set and only
  to files whose suffix is not already `.gz`.
- In `--dry-run` mode the final summary is based on the uncompressed sizes,
  since nothing is actually changed.
- On success the tool prints `total N bytes, budget M` (suppressed with
  `-q`).

## Exit codes

| Code | Meaning                                                                    |
|------|----------------------------------------------------------------------------|
| `0`  | Success: all managed files fit within the budget                          |
| `2`  | Usage error (e.g. `DIR` is not a directory, missing `--max-size`)         |
| `3`  | Still over budget after compressing and deleting; the excess is in the `--keep`-protected files |

## Examples

### Example 1: keep an application's logs under 500 MB

```sh
./logtrim /var/log/app --max-size 500M --compress-after 3 --keep 5
```

This gzips every `.log` file older than 3 days, then deletes the oldest
uncompressed logs until the directory fits in 500 MB. The 5 newest files are
never deleted. Run it with `-n` first to preview what would happen:

```sh
./logtrim /var/log/app --max-size 500M --compress-after 3 --keep 5 -n
```

### Example 2: nightly cron job

In a user's crontab (or `/etc/cron.d/logtrim`):

```cron
# Trim /var/log/nginx to 1 GB nightly at 02:00: compress anything
# older than a week, never delete the 10 newest, stay quiet on success
0 2 * * * /usr/local/bin/logtrim /var/log/nginx --max-size 1G --compress-after 7 --keep 10 --quiet
```

With `-q`, cron only receives output on failure (e.g. exit code `3` when the
protected logs alone already exceed the budget).
```

---

To put it on disk, run:

```sh
mkdir -p fixtures/fast/docs && cat > fixtures/fast/docs/README.md <<'EOF'
…(content above)…
EOF
```
