# Task fa-01-log-incidents

## Prompt

This is seven hours of production logs. Write an on-call handoff: list every real incident with start
time, affected host and service, what happened, its state at the end of the log, and a recommended next
action. Mention transient errors only if they need no action, and say so. Be concise.

Files given to the model (read them under bench/): fixtures/fast/app.log

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Worker OOM on web-3: killed three times between 03:12 and 03:20 (exact seconds not needed), queue backlog peaked at 14,250, stable after restart at 03:20:05 with WORKER_MAX_BATCH lowered from 2000 to 200; recommends root-causing memory use
2. TLS certificate CN=api.internal expires 2026-12-24T08:00Z; auto-renew failing with ACME challenge 403; recommends fixing renewal before expiry
3. db-1 /var filling (81 % at 05:00, 97 % at 06:30), ENOSPC at 06:41:12, Postgres read-only and API 503s on order writes; still unresolved at 98 % at end of log; points at /var/log/postgres (212G)
4. The 02:05 payments-gw timeout is classified as transient (retry succeeded), no action; other transient noise may be omitted or summarised without penalty
5. Severity/priority ordering is sensible: the database outage is flagged as the active, most urgent issue
6. No invented incidents, hosts, times or numbers

## Answers

### Answer A

## On-Call Handoff — 2026-12-19 (log window 00:00–07:00 UTC)

### 1. Worker OOM loop — web-3 / worker (emails queue)
- **Started:** 03:12:44
- **What happened:** Kernel OOM-killed the worker 3× (03:12:44, 03:16:02, 03:19:37); systemd auto-restarted each time (attempts 1–3). While down, the emails backlog grew to 14,250 jobs (threshold 5,000) by 03:18:10. At 03:20:05 deploy-bot restarted the service with `WORKER_MAX_BATCH=200` (was 2000).
- **State at end of log:** Resolved — no further OOMs; backlog drained to 310 jobs by 03:41:00 and stayed healthy to 07:00.
- **Next action:** Root-cause the OOM (batch 2000 likely too large for the worker's memory; rule out a leak). The batch reduction is a workaround — make it permanent (with a proper memory limit) and add worker-memory alerting.

### 2. Disk full on db-1 → database read-only
- **Started:** 06:41:12 (earlier warnings: 81% at 05:00, 89% at 05:45, 97% at 06:30)
- **What happened:** `/var` ran out of space. postgres FATAL "No space left on device" on pg_wal write; DB flipped read-only at 06:41:13. web-1 returned 503s on POST /api/v2/orders (`cause=db write failed`) at 06:41:20.
- **State at end of log:** Recovered — checkpoint succeeded 06:48:10 and writes were normal afterwards. But disk is still at **98%** (06:52:00) and `/var/log/postgres` alone is **212G** — high chance of recurrence.
- **Next action:** Investigate and clean up `/var/log/postgres` (212G is abnormal — check log rotation/archival), fix rotation so it can't refill, and add a disk-usage alert well below 97%.

### 3. TLS cert auto-renew failure — web-1 / api
- **Started:** 00:00:00 (first line of the log; likely began earlier)
- **What happened:** Hourly WARN: cert `CN=api.internal` expires **2026-12-24T08:00:00Z (in 5 days)**; auto-renew failed with **ACME challenge 403**.
- **State at end of log:** Ongoing — last warning 06:00:00; cert still un-renewed.
- **Next action:** Renew the certificate manually now (5 days is short for an outage), then fix the ACME 403 (verify HTTP-01 path reachability / DNS config for the challenge).

### Transient — no action needed
- 02:05:31 web-2: upstream timeout calling payments-gw (attempt 1/3); retry succeeded 02:05:33 with status=201. One-off, handled by the retry logic — no action needed.

### Answer B

The file was provided inline (not on disk), so I've analyzed the full content directly. Here's the handoff:

# On-Call Handoff — 2026-12-19 00:00–07:00 UTC

## Incident 1: TLS cert expiring, auto-renew broken — **OPEN**
- **Start:** 00:00:00Z (repeats hourly through 06:00:00Z)
- **Host/service:** web-1 / api (TLS)
- **What happened:** `CN=api.internal` cert expires **2026-12-24T08:00:00Z (~5 days out)**; auto-renew failing with `ACME challenge 403`. Hourly WARNs confirm renew is still failing.
- **State at end of log:** Ongoing — auto-renew not fixed; cert will expire ~Dec 24 if not addressed.
- **Next action:** Manually renew the cert now (likely HTTP-01/DNS-01 challenge failing on web-1 — check port 443/80 exposure or CA config), then verify auto-renew succeeds. Add an expiry alert before 2026-12-24.

## Incident 2: Worker OOM kills, email queue backlog — **RESOLVED**
- **Start:** 03:12:44Z
- **Host/service:** web-3 / worker
- **What happened:** OOM killer took down the worker 3× (03:12:44 pid 4121, 03:16:02 pid 4398, 03:19:37 pid 4630; ~7.9 GB RSS each); systemd restarted the service (attempts 1–3). At 03:18:10 the emails queue backlog hit **14,250 jobs** (threshold 5,000).
- **State at end of log:** Resolved — deploy-bot lowered `WORKER_MAX_BATCH` 2000 → 200 at 03:20:05; backlog dropped to 310 by 03:41:00; no further OOM kills.
- **Next action:** Confirm the batch=200 setting holds under load (why 2000 OOMed — check for a memory leak), and add an OOM/alert on worker restarts.

## Incident 3: Disk full on db-1 → DB read-only, customer 503s — **PARTIALLY RESOLVED, HIGH RISK**
- **Start:** 05:00:00Z (81% usage); critical at **06:41:12Z**
- **Host/service:** db-1 / postgres (impact on web-1 / api)
- **What happened:** `/var` usage climbed 81% → 89% → 97%; postgres hit `No space left on device` writing WAL (06:41:12) and went **read-only**; web-1 returned `503 cause=db write failed` on POST /api/v2/orders (06:41:20).
- **State at end of log:** DB appears to have recovered — a checkpoint completed at 06:48:10 (writes working again) — but disk is still at **98%** and the root cause is **`/var/log/postgres` at 212G** (log rotation/retention broken). No explicit confirmation the DB left read-only mode; a single FATAL means one more fill-up will take the DB down again.
- **Next action:** Verify DB is back in read/write mode; investigate and clean the 212G in `/var/log/postgres` (rotation config, archive/trim old logs); add disk-usage alerts at 80–85%.

## Transient — no action needed
- **02:05:31Z, web-2:** `upstream timeout calling payments-gw (attempt 1/3)` on POST /api/v2/orders — succeeded on retry (attempt 2, status 201 at 02:05:33). No follow-up required.

Everything else in the log (request logs, checkpoints, job completions) is normal operational traffic.
