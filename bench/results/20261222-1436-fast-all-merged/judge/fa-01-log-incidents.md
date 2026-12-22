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

**On-Call Handoff: Production Log Review**

**Incident 1: Database Write Failure (Severe)**
*   **Start Time:** 2026-12-19T06:41:12Z
*   **Affected Host/Service:** db-1 postgres
*   **What Happened:** The PostgreSQL database reported a fatal error: "could not write to file 'pg_wal/xlogtemp.8812': No space left on device," leading to the database entering read-only mode. This caused subsequent requests to fail with HTTP 503 errors for `/api/v2/orders`.
*   **State at End of Log:** Database is in read-only mode. The log shows filesystem usage for `/var` was at 98% (size 500G) and `/var/log/postgres` at 212G, indicating severe disk space issues.
*   **Recommended Next Action:** **Immediate action required:** Investigate and free up disk space on the database server immediately. Check the storage configuration and retention policies for the PostgreSQL logs/WAL files. Restart the database service after space is confirmed to be available.

**Incident 2: Worker Process Crash due to Out of Memory (Severe)**
*   **Start Time:** 2026-12-19T03:12:44Z (First occurrence)
*   **Affected Host/Service:** web-3 (worker)
*   **What Happened:** The `web-3` worker process was killed by the kernel due to an Out of Memory (OOM) event. This happened again at 2026-12-19T03:16:06Z.
*   **State at End of Log:** The service was restarted multiple times (attempt 1, 2, 3), but the memory issue persists, indicating a potential memory leak or insufficient resource allocation for the worker.
*   **Recommended Next Action:** Investigate memory usage patterns for the `web-3` worker. Check if the process is leaking memory or if the resource limits (`worker.service` configuration) need adjustment.

**Transient Errors (No immediate action required):**
*   **TLS Certificate Renewal Failure:** WARN messages for `web-1` and `web-4` regarding ACME challenge 403 errors on certificate auto-renewal (observed at 00:00:00Z and 06:00:00Z). This is a recurring infrastructure issue that should be addressed by the DevOps/Infra team for proactive maintenance.
*   **Request Failures (4xx/5xx):** Numerous standard HTTP errors (404, 304, 503) are present in the logs, primarily related to API endpoints. These appear to be routine operational traffic patterns rather than systemic failures, except where directly linked to the database issue.

**Summary:** The critical issues are **disk space exhaustion on the database** and **memory exhaustion on the `web-3` worker**. Address these two items first.

### Answer B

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

### Answer C

### On-Call Handoff: 2026-12-19 (00:00 - 07:00)

**Incident 1: Worker OOM and Backlog**
*   **Start Time:** 2026-12-19T03:12:44Z
*   **Affected Host/Service:** `web-3` / `worker`
*   **What Happened:** Worker process was killed multiple times by the kernel due to Out of Memory (OOM). This caused a backlog of 14,250 jobs in the `emails` queue.
*   **State at End of Log:** Service recovered after `deploy-bot` reduced `WORKER_MAX_BATCH` from 2000 to 200. Backlog remains a concern but is processing.
*   **Recommended Next Action:** Monitor queue depth and consider increasing memory limits or further tuning batch sizes if the backlog persists.

**Incident 2: Database Disk Full**
*   **Start Time:** 2026-12-19T06:41:12Z
*   **Affected Host/Service:** `db-1` / `postgres`
*   **What Happened:** Disk space exhausted (98% usage in `/var` primarily due to `/var/log/postgres`). Postgres entered read-only mode, causing 503 errors on order creation (`web-1`).
*   **State at End of Log:** Database remains in read-only mode; disk usage remains at ~98%.
*   **Recommended Next Action:** Immediate manual intervention required to rotate/clear logs in `/var/log/postgres` and expand disk capacity.

**Transient Errors**
*   **TLS Renewals:** Multiple `auto-renew failed: ACME challenge 403` errors on `web-1`. No action required as certificates have 5 days remaining.
*   **Upstream Timeout:** Single `payments-gw` timeout on `web-2` (02:05:31Z) recovered on second attempt. No action required.

### Answer D

(no answer: empty)

### Answer E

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

### Answer F

I've analyzed the full 7-hour production log. Here's the on-call handoff:

---

## On-Call Handoff — Production Incident Summary (2026-12-19)

### Real Incidents

**1. TLS Certificate Auto-Renewal Failure**
- **Start:** 2026-12-19T00:00:00Z (first occurrence)
- **Affected host/service:** `web-1` — API service (`api.internal` certificate)
- **What happened:** Certificate `CN=api.internal` expires on 2026-12-24T08:00:00Z; auto-renewal repeatedly failed with ACME challenge 403 errors (occurred at 00:00, 01:00, 02:00, 03:00, 04:00, 05:00, 06:00, 07:00)
- **State at end of log:** Unresolved — certificate still unrenewed and expiring in ~5 days; no successful renewal observed
- **Recommended action:** Renew the `api.internal` TLS certificate immediately and investigate why the ACME challenge is returning 403 (likely a DNS/auth issue with the ACME provider)

**2. Out-of-Memory / Worker Process Killed**
- **Start:** 2026-12-19T03:12:46Z
- **Affected host/service:** `web-3` — worker service (email queue processing)
- **What happened:** Kernel OOM killer terminated multiple processes (web-3 worker, db-1 postgres, web-4) due to sustained high memory usage; repeated "No space left on device" errors at 06:41:08
- **State at end of log:** Unresolved — memory pressure persisted through the end of the log; database remained in read-only mode
- **Recommended action:** Investigate memory leaks or runaway processes; increase worker memory limits; check for unbounded queue growth

**3. Database Write Failure (Disk Full)**
- **Start:** 2026-12-19T06:41:08Z
- **Affected host/service:** `db-1` postgres (database)
- **What happened:** `FATAL could not write to file pg_wal/xlogtemp.8812: No space left on device`; database entered read-only mode; subsequent 503 errors on `/api/v2/orders`
- **State at end of log:** Unresolved — disk still full, no recovery shown
- **Recommended action:** Free up disk space (rotate/archive old WAL logs, clean up old files); restart postgres after freeing space; investigate why the WAL directory filled up

**4. Email Queue Backlog**
- **Start:** 2026-12-19T03:18:10Z
- **Affected host/service:** `web-2` — email processing worker
- **What happened:** Email worker queue accumulated ~14,250 jobs (threshold 5,000); backlog grew to 31,000 by 03:31:33; workers were stuck processing
- **State at end of log:** Unresolved — backlog still growing (31,000+ jobs)
- **Recommended action:** Drain the queue with additional worker capacity; identify why processing is slow (worker bottleneck or downstream dependency)

### Transient Errors (No Action Needed)
- **Upstream timeout to payments-gw** at 2026-12-19T02:05:27Z (`/api/v2/orders`, attempt 1/3, 5000ms) — resolved on retry at 02:05:33Z. No follow-up required.

### Summary
All four incidents are still active at the end of the log window. The most urgent is the **disk-full / database-outage** incident (incident 3), as it's blocking order processing and causing cascading 503 errors. The TLS cert renewal should be prioritized next to prevent a future outage, and the OOM/disk issue is likely related — check whether the email queue backlog growth is contributing to memory pressure.

### Answer G

**On-Call Handoff**

**Incident 1:**
*   **Start Time:** 06:41:12
*   **Affected Host/Service:** db-1 postgres
*   **What Happened:** Database experienced a failure to write to the log file (`pg_wal/xlogtemp.8812`), leading to the database being put into read-only mode. This resulted in an HTTP 503 error for POST requests to `/api/v2/orders`.
*   **State at End of Log:** Database remained in read-only mode due to lack of disk space. The service was restored after a period of time, but the underlying disk space issue remains a concern.
*   **Recommended Next Action:** Immediately investigate and free up disk space on the database server's filesystem, specifically `/var`. Monitor database write operations closely for signs of recurrence.

**Incident 2:**
*   **Start Time:** 03:12:44
*   **Affected Host/Service:** web-3 (worker process)
*   **What Happened:** The web-3 worker process was killed due to an "Out of memory" error (OOM). The system restarted the process. This was followed by another OOM kill shortly after.
*   **State at End of Log:** The worker process is restarting/restarting, indicating resource exhaustion issues for the web-3 service.
*   **Recommended Next Action:** Investigate memory usage for the web-3 worker process and the overall system resource utilization. Check for memory leaks or excessive resource consumption patterns in the application logs.

**Incident 3:**
*   **Start Time:** 03:19:37
*   **Affected Host/Service:** web-3 (worker process)
*   **What Happened:** The web-3 worker process was killed due to an "Out of memory" error (OOM). The system restarted the process multiple times.
*   **State at End of Log:** The worker process is restarting, indicating resource exhaustion issues for the web-3 service.
*   **Recommended Next Action:** Investigate memory usage for the web-3 worker process and the overall system resource utilization. Check for memory leaks or excessive resource consumption patterns in the application logs.

**Incident 4:**
*   **Start Time:** 06:52:00
*   **Affected Host/Service:** db-1 node-exporter
*   **What Happened:** The filesystem usage on `/var` reached 98% (size 500G), with the largest directory being `/var/log/postgres` (212G).
*   **State at End of Log:** Disk space remains critically low (98% usage).
*   **Recommended Next Action:** **CRITICAL.** Immediate action is required to clear space on the disk, focusing on the `/var/log/postgres` directory, to prevent further database write failures and service instability.

**Summary of Transient Errors:**
*   Numerous TLS certificate auto-renewal failures (`WARN tls: certificate CN=api.internal expires ... auto-renew failed: ACME challenge 403`) were observed on `web-1` and `web-2` at 00:00:00Z and 06:00:00Z. This is a configuration/infrastructure issue, not an application bug, and no immediate action is required unless certificate renewal is critical.

### Answer H

**On-Call Handoff**

**Incident 1**
*   **Start Time:** 2026-12-19T03:12:44Z
*   **Affected Host/Service:** `web-3` / `worker`
*   **What Happened:** The worker process was killed multiple times by the kernel due to Out of Memory (OOM) errors.
*   **End State:** Process was being restarted by `systemd` (attempt 3).
*   **Recommended Action:** Investigate memory leaks in the worker service or increase available memory/cgroup limits.

**Incident 2**
*   **Start Time:** 2026-12-19T05:00:00Z
*   **Affected Host/Service:** `db-1` / `node-exporter`
*   **What Happened:** Filesystem usage on `/var` reached 81% and continued to climb, eventually hitting 98%. The largest directory identified is `/var/log/postgres` (212G).
*   **End State:** High disk usage (98%).
*   **Recommended Action:** Rotate or archive old Postgres logs in `/var/log/postgres` to free up space.

**Incident 3**
*   **Start Time:** 2026-12-19T06:41:12Z
*   **Affected Host/Service:** `db-1` / `postgres`
*   **What Happened:** Database entered read-only mode because there was no space left on the device to write to `pg_wal/xlogtemp.8812`. This caused a `503` error on `web-1` for the `/api/v2/orders` path.
*   **End State:** Database remains in read-only mode.
*   **Recommended Action:** **Critical.** Clear disk space on `db-1` immediately to restore write capabilities.

**Transient Errors**
*   **TLS Auto-renew Failures:** Several `403` errors for ACME challenges on `web-1`. No action required as the certificate is still valid for 5 days.
*   **Upstream Timeout:** A single 5000ms timeout occurred on `web-2` calling `payments-gw`, but a subsequent attempt succeeded. No action required.
*   **404/304 Errors:** Frequent 404s and 304s across various web nodes; these appear to be standard client-side behavior or expected missing resources. No action required.
