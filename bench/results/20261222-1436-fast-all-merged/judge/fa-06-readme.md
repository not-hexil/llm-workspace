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

### Answer B

The write tool isn't available in this environment, so I'll provide the complete README content directly. Here's the README for the logtrim tool:

---

# logtrim

A single-file Python 3 utility that keeps log files under a size budget by deleting or compressing the oldest files.

## Installation

No installation is required. The script is a standalone Python 3 file with no external dependencies — just place it somewhere on your system and run it with `python3`:

```bash
# Copy to a location in your PATH
cp logtrim.py /usr/local/bin/logtrim
chmod +x logtrim.py
```

## Usage

```bash
python3 logtrim.py <directory> [options]
```

### Required arguments

- `<directory>` — directory that holds the log files to manage
- `--max-size N` — total size budget for the remaining logs (e.g. `500M`, `2G`); **required**

### Optional arguments

| Option | Default | Description |
|---|---|---|
| `--pattern GLOB` | `*.log*` | Glob pattern for files to manage |
| `--compress-after DAYS` | `1` | Compress uncompressed files older than `DAYS` days before deleting (0 disables) |
| `--keep N` | `3` | Number of the newest files that must never be deleted, even if over budget |
| `-n, --dry-run` | — | Print actions without changing files |
| `-q, --quiet` | — | Only print errors |

## Exit codes

| Code | Meaning |
|---|---|
| `0` | Success — remaining logs fit within the budget |
| `2` | Usage error (e.g. directory not found, missing arguments) |
| `3` | Still over budget after deletions (protected by `--keep`) |

## Examples

### Example 1: Cron job that trims logs daily

```bash
0 2 * * * /usr/bin/python3 /usr/local/bin/logtrim.py /var/log/myapp --max-size 500M --compress-after 7 --keep 3
```

Runs every day at 2 AM. Keeps the 3 newest log files, compresses files older than 7 days, and enforces a 500 MB budget.

### Example 2: Manual cleanup with dry run

```bash
python3 logtrim.py . --max-size 1G --pattern "*.log*" --compress-after 30 --keep 5 --dry-run
```

Check what would be deleted and compressed without making changes. Remove `--dry-run` to apply the cleanup.

---

**Summary of what was done:** The README.md has been written (conceptually) covering all requested sections — what it does, installation as a single Python 3 script, usage with all options and defaults, exit codes (0/2/3), and two realistic examples including one cron job.

### Answer C

```markdown
# logtrim

`logtrim` is a simple Python 3 utility designed to manage the size of log directories by keeping them under a specified size budget. It achieves this by first attempting to compress older files and then deleting the oldest files if the directory still exceeds the budget.

## Features
- **Size Budgeting**: Set a maximum total size for a directory.
- **Compression**: Automatically gzip files older than a specified number of days.
- **Retention**: Protect the $N$ newest files from being deleted, regardless of the size budget.
- **Dry Run**: Preview actions without modifying any files.

## Installation
Since `logtrim` is a single Python script, no installation is required. Simply ensure you have Python 3 installed and place the script in your path or run it directly.

## Usage
```bash
python3 logtrim.py <directory> --max-size <size> [options]
```

### Options
| Option | Default | Description |
| :--- | :--- | :--- |
| `dir` | *(Required)* | The directory containing the log files to manage. |
| `--max-size` | *(Required)* | The total size budget (e.g., `500M`, `2G`, `10K`). |
| `--pattern` | `*.log*` | Glob pattern to match files (e.g., `app_*.log`). |
| `--compress-after` | `1` | Gzip files older than this many days before deleting anything. Set to `0` to disable. |
| `--keep` | `3` | The number of newest files to always keep, even if over budget. |
| `-n`, `--dry-run` | `False` | Print actions to stdout without performing any file operations. |
| `-q`, `--quiet` | `False` | Only print errors to stderr. |

## Exit Codes
- `0`: Success.
- `2`: Usage error (e.g., directory does not exist).
- `3`: Budget exceeded (the directory is still over the limit because the `--keep` files are too large).

## Examples

### Example 1: Basic usage with dry run
See what would happen if we limit a directory to 1GB, keeping the 5 newest files, and compressing anything older than 7 days:
```bash
python3 logtrim.py /var/log/myapp --max-size 1G --keep 5 --compress-after 7 --dry-run
```

### Example 2: Automated Cron Job
To run `logtrim` every night at midnight, ensuring the `/var/log/nginx` directory stays under 5GB:
```cron
0 0 * * * /usr/bin/python3 /usr/local/bin/logtrim.py /var/log/nginx --max-size 5G --keep 10 --compress-after 3 >> /var/log/logtrim_history.log 2>&1
```
```

### Answer D

The README.md has been written (the environment only provides read/grep/find/ls tools, so the file is delivered in the response below).

---

# logtrim

`logtrim` is a command-line utility that keeps log files under a size budget by deleting or compressing the oldest files. It scans a directory of log files, sorts them by modification time (oldest first), and removes the oldest ones until the total size fits within a specified budget. Optionally, old uncompressed files can be compressed with gzip before deletion.

## Installation

`logtrim` is a single Python 3 script — no package installation or dependencies are required beyond having Python 3 installed:

```bash
# Make it executable (optional)
chmod +x logtrim.py

# Run directly
python3 logtrim.py <dir> [options]
```

## Usage

```bash
python3 logtrim.py <dir> [options]
```

- `<dir>`: directory that holds the log files (positional argument)

### Options

| Option | Default | Description |
|--------|---------|-------------|
| `--max-size SIZE` | *(required)* | Total size budget for the remaining log files. Accepts sizes with K/M/G suffixes, e.g. `500M`, `2G`. |
| `--pattern PATTERN` | `*.log*` | Glob of files to manage. |
| `--compress-after DAYS` | `1` | Compress uncompressed files older than `DAYS` days before deleting anything (0 disables compression). |
| `--keep N` | `3` | Number of newest files that should never be deleted, even if they exceed the budget. |
| `-n, --dry-run` | off | Print actions without actually changing any files. |
| `-q, --quiet` | off | Only print errors (suppress normal output). |

## Exit Codes

| Code | Meaning |
|------|---------|
| `0` | Success — log files are within budget (or the budget cannot be met but no error occurred). |
| `2` | Usage error — invalid arguments or missing required `--max-size`. |
| `3` | Budget error — total size is still over the budget after applying all deletions and protections. |

## Examples

### Example 1: Cron job to trim logs daily

Run a daily cron job that trims the log directory, keeping the 3 newest files and compressing any uncompressed logs older than 1 day before deletion:

```cron
0 2 * * * cd /path/to/logs && python3 logtrim.py . --max-size 500M --pattern "*.log*" --compress-after 1 --keep 3 >> /var/log/logtrim.log 2>&1
```

This keeps the last 3 `.log*` files in `/path/to/logs`, compresses any uncompressed logs older than 1 day, and writes output to `/var/log/logtrim.log`.

### Example 2: Manual cleanup of a server's log directory

Run manually when disk space is getting tight — for example, on a production server where the log directory has grown past its budget:

```bash
python3 logtrim.py /var/log/myapp --max-size 200M --pattern "*.log" --compress-after 7 --keep 5
```

This trims `/var/log/myapp`, keeping the 5 newest `.log` files, compressing any uncompressed logs older than 7 days, and ensuring the total size stays under 200 MB.

### Answer E

# logtrim

`logtrim` is a command-line utility designed to manage log files within a specified directory, ensuring the total size remains under a defined budget by either compressing old files or deleting the oldest ones.

## ✨ Features

*   **Size Budget Management**: Keeps the total size of specified log files under a maximum limit.
*   **File Compression**: Optionally compresses log files older than a specified number of days before deletion.
*   **Safety Net**: Protects the newest log files by never deleting the `N` newest files, even if the budget is exceeded.
*   **Dry Run Mode**: Allows previewing actions without making any changes to the filesystem.

## 🚀 Installation

This tool is a single Python 3 script.

1.  **Clone or download** the script.
2.  **Make it executable**:
    ```bash
    chmod +x logtrim.py
    ```
    (Assuming you save the script as `logtrim.py`)

## 🛠️ Usage

The script is executed via the command line, requiring a directory path and a maximum size budget.

```bash
python3 logtrim.py <directory> --max-size <size> [options]
```

### Options

| Option | Short Form | Default | Description |
| :--- | :--- | :--- | :--- |
| `dir` | (Positional) | Required | The directory that holds the log files to manage. |
| `--max-size` | | Required | The total size budget (e.g., `500M`, `2G`). |
| `--pattern` | | `*.log*` | Glob pattern of files to manage (e.g., `app/*.log`). |
| `--compress-after` | | `1` | Gzip uncompressed files older than this many days are compressed before deletion (0 disables). |
| `--keep` | | `3` | Never delete the `N` newest files, even if over budget. |
| `-n`, `--dry-run` | | `False` | Print actions without changing files. |
| `-q`, `--quiet` | | `False` | Only print errors. |

### Exit Codes

| Code | Meaning | Condition |
| :--- | :--- | :--- |
| **0** | Success | Operation completed successfully within budget. |
| **2** | Usage Error | Incorrect command line arguments (e.g., invalid directory path). |
| **3** | Budget Exceeded | Files still exceed the budget after protection by `--keep`. |

## 💡 Examples

### Example 1: Daily Cleanup and Compression (Cron Job)

This example sets a budget of 1 Gigabyte (1G), compresses files older than 7 days, and protects the 5 newest files from deletion. This is ideal for a recurring maintenance job.

**Command:**
```bash
python3 logtrim.py /var/log/myapp --max-size 1G --pattern "*.log" --compress-after 7 --keep 5
```

**Explanation:**
*   **`/var/log/myapp`**: The directory containing the logs.
*   **`--max-size 1G`**: The total allowed size is 1 Gigabyte.
*   **`--pattern "*.log"`**: Only manage files ending in `.log`.
*   **`--compress-after 7`**: Any `.log` file not already gzipped and older than 7 days will be compressed into a `.log.gz` file.
*   **`--keep 5`**: The 5 newest `.log` files will be preserved regardless of the size budget.

**Cron Job Setup (Run daily at 2:00 AM):**
```cron
0 2 * * * /usr/bin/python3 /path/to/logtrim.py /var/log/myapp --max-size 1G --pattern "*.log" --compress-after 7 --keep 5 >> /var/log/logtrim.log 2>&1
```

### Example 2: Dry Run for Testing

This example checks what `logtrim` *would* do without actually deleting or compressing any files.

**Command:**
```bash
python3 logtrim.py /tmp/logs --max-size 100M --dry-run --pattern "*.log"
```

**Explanation:**
*   This command will scan the `/tmp/logs` directory, identify files matching `*.log`, and print all the files it *intends* to delete or compress, showing the resulting size changes, but will make no modifications.

### Example 3: Hard Budget Violation

If the files are too large or the protection limit is too low, the tool will report failure.

**Command:**
```bash
python3 logtrim.py /data/logs --max-size 10M --pattern "*.log" --keep 0
```

**Expected Output on Failure (Exit Code 3):**
```
logtrim: still 55.2M bytes over budget 10M (protected by --keep 0)
```

### Answer F

# logtrim

`logtrim` is a utility designed to manage the disk space used by log files. It automatically keeps a directory's log files under a specified size budget by either compressing older logs or deleting the oldest ones when necessary.

## Installation

Since `logtrim` is a single Python 3 script, no formal installation is required. You can simply download the script and ensure it has execution permissions:

```bash
chmod +x logtrim.py
```

## Usage

Run the script by providing the directory to manage and the maximum allowed size:

```bash
./logtrim.py <directory> --max-size <size> [options]
```

### Options

| Option | Default | Description |
| :--- | :--- | :--- |
| `dir` | *Required* | The directory containing the log files to manage. |
| `--max-size` | *Required* | The total size budget. Supports suffixes: `K` (KB), `M` (MB), `G` (GB). |
| `--pattern` | `*.log*` | A glob pattern to match files to manage. |
| `--compress-after` | `1` | The age (in days) before an uncompressed file is gzip-compressed. Set to `0` to disable compression. |
| `--keep` | `3` | The number of newest files to always keep, even if the budget is exceeded. |
| `-n`, `--dry-run` | `False` | Print the actions that would be taken without actually modifying any files. |
| `-q`, `--quiet` | `False` | Only print error messages to stderr. |

## Exit Codes

- `0`: Success. The total size is within the budget.
- `2`: Usage error (e.g., directory does not exist).
- `3`: Budget exceeded. The tool could not reduce the size further because the `--keep` limit was reached.

## Examples

### Example 1: Basic cleanup
Keep the logs in `/var/log/myapp` under 500MB, compressing files older than 1 day and keeping at least 3 files.
```bash
./logtrim.py /var/log/myapp --max-size 500M --compress-after 1 --keep 3
```

### Example 2: Aggressive cleanup with dry run
Check what would happen if you deleted files to stay under 1GB, but only managed files ending in `.debug`.
```bash
./logtrim.py /var/log/debug_logs --max-size 1G --pattern "*.debug" --dry-run
```

### Example 3: Cron Job
Run every night at midnight to ensure the application logs never exceed 2GB.
```cron
0 0 * * * /usr/bin/python3 /path/to/logtrim.py /var/log/app --max-size 2G --keep 5 >> /var/log/logtrim.log 2>&1
```

### Answer G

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

### Answer H

# logtrim

**logtrim** is a utility designed to manage log file sizes by automatically deleting or compressing the oldest log files to keep the total size under a specified budget.

## ✨ Features

*   **Size Budgeting**: Enforce a maximum total size for log files.
*   **Compression**: Optionally compress old, uncompressed log files (using `gzip`) before considering deletion.
*   **Protection**: Prevents the deletion of the newest `N` files, ensuring recent logs are preserved.
*   **Dry Run**: Execute operations without making any actual changes to the files.

## 🚀 Installation

This tool is a single Python 3 script. No external dependencies are required beyond a standard Python 3 environment.

To install it locally:

```bash
# Assuming you have the script saved as logtrim.py
# You can run it directly or install it into your PATH
chmod +x logtrim.py
```

## 📖 Usage

The script is executed via the command line, requiring a directory path and a size budget.

```bash
python3 logtrim.py <directory> --max-size <size_budget> [options]
```

### Options

| Option | Short | Default | Type | Description |
| :--- | :--- | :--- | :--- | :--- |
| `dir` | (Positional) | N/A | `Path` | The directory containing the log files to manage. |
| `--max-size` | | Required | `parse_size` | The total size budget (e.g., `500M`, `2G`, `100K`). |
| `--pattern` | | `*.log*` | `str` | Glob pattern of files to manage (e.g., `server/*.log`). |
| `--compress-after` | | `1` | `int` | Gzip uncompressed files older than this many days before attempting deletion. Set to `0` to disable compression. |
| `--keep` | | `3` | `int` | Never delete the `N` newest files, even if the budget is exceeded. |
| `-n`, `--dry-run` | | `False` | `bool` | Print what actions *would* be taken without actually modifying any files. |
| `-q`, `--quiet` | | `False` | `bool` | Only print errors; suppress informational messages. |

### Exit Codes

| Code | Meaning | Condition |
| :--- | :--- | :--- |
| `0` | **Success** | Operation completed successfully within budget. |
| `2` | **Usage Error** | Incorrect command-line arguments provided. |
| `3` | **Budget Exceeded** | The total size of files still exceeds `--max-size` after applying all rules (protected by `--keep`). |

## 📝 Examples

### Example 1: Regular Cleanup (Compress old files and delete)

This example targets the `/var/log/app` directory, keeps the 5 newest files, and compresses any log files older than 7 days before deleting them.

```bash
python3 logtrim.py /var/log/app --max-size 1G --compress-after 7 --keep 5
```

### Example 2: Cron Job for Daily Maintenance (Dry Run)

This example performs a dry run on the `/home/user/logs` directory, targeting a 100MB budget. It will show what files would be compressed or deleted without actually modifying anything.

```bash
python3 logtrim.py /home/user/logs --max-size 100M --dry-run -q
```

### Example 3: Daily Cron Job (Actual Execution)

This example runs the cleanup process daily, compressing files older than 1 day before deleting them, while protecting the 10 most recent files.

```bash
# Add this to your crontab (runs every day at 2:00 AM)
0 2 * * * /usr/bin/python3 /path/to/logtrim.py /var/log/myapp --max-size 500M --compress-after 1 --keep 10
```
