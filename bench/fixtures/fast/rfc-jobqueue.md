# RFC 0042: Move background jobs from Redis to Postgres

Status: Accepted (2026-12-10) · Authors: Priya Natarajan, Tomás Ferreira · Reviewers: Ade Okafor, Lena Vogt

## Background

The current job system uses Redis lists with a BRPOPLPUSH-based reliable queue. It was introduced in 2021 when traffic was a tenth of today's. Since then, three classes of problems have appeared: jobs lost during Redis failover, the lack of transactional enqueue with business data, and operational load from running a separate Redis cluster per region.

## Goals

Transactional enqueue: a job is enqueued if and only if the business transaction commits. At-least-once delivery with visibility timeouts. Per-tenant fairness so one tenant cannot starve others. Operability with existing Postgres tooling (backups, PITR, monitoring).

## Non-goals

Exactly-once processing (handlers stay idempotent). Cross-region job routing. Replacing the cron scheduler, which stays as is.

## Load profile

Measured over the last 90 days: average 1,100 jobs/s, peak 4,200 jobs/s (Black Friday), 95 % of payloads under 2 KiB. The target is p99 enqueue latency under 15 ms inside the business transaction, and p99 pickup latency under 250 ms.

## Decision

Use a `jobs` table in the existing primary Postgres cluster. Workers claim jobs with `SELECT ... FOR UPDATE SKIP LOCKED LIMIT n` ordered by `(priority, run_at)`, set `locked_until = now() + visibility`, and delete on success. Per-tenant fairness uses a round-robin over tenants with ready jobs (one claim query per tenant batch). Partition `jobs` by day of `created_at` so completed partitions can be dropped instead of vacuumed.

## Alternatives considered

1. **Kafka.** Rejected: no transactional enqueue with our Postgres writes without an outbox, per-job retries and delays are awkward, and it adds a new system to operate.
2. **Keep Redis, add Redis Sentinel.** Rejected: failover can still lose acknowledged writes (asynchronous replication), and enqueue stays non-transactional.
3. **Amazon SQS.** Rejected: data residency rules for EU tenants and no transactional enqueue.

## Benchmarks

Run on a db.r6g.4xlarge equivalent, 16 vCPU, with the production schema. Columns: workers, payload bytes, claimed jobs/s, p99 enqueue ms, p99 claim ms.

| workers | payload | jobs/s | p99 enqueue ms | p99 claim ms |
| --- | --- | --- | --- | --- |
| 1 | 256 | 521 | 1.4 | 3.5 |
| 1 | 1024 | 471 | 1.6 | 3.5 |
| 1 | 4096 | 433 | 2.5 | 3.4 |
| 2 | 256 | 874 | 1.6 | 3.9 |
| 2 | 1024 | 849 | 1.8 | 3.8 |
| 2 | 4096 | 704 | 2.4 | 3.8 |
| 4 | 256 | 1642 | 2.0 | 4.6 |
| 4 | 1024 | 1462 | 2.2 | 4.8 |
| 4 | 4096 | 1295 | 3.1 | 4.5 |
| 8 | 256 | 2708 | 2.7 | 6.0 |
| 8 | 1024 | 2802 | 2.9 | 6.4 |
| 8 | 4096 | 2253 | 3.8 | 6.3 |
| 16 | 256 | 4801 | 4.2 | 10.2 |
| 16 | 1024 | 4624 | 4.4 | 9.9 |
| 16 | 4096 | 4001 | 5.3 | 9.7 |
| 32 | 256 | 8352 | 7.0 | 16.0 |
| 32 | 1024 | 8453 | 7.2 | 16.7 |
| 32 | 4096 | 6966 | 7.9 | 16.9 |
| 64 | 256 | 15658 | 12.8 | 28.0 |
| 64 | 1024 | 15386 | 13.0 | 28.3 |
| 64 | 4096 | 13219 | 13.8 | 27.7 |

At 64 workers and 1 KiB payloads the setup sustains roughly 9,500 jobs/s, more than twice the observed peak.

## Rollout

- Phase 1 (2 weeks): dual-write. Every enqueue goes to Redis and Postgres; only Redis is consumed. Compare counts daily.
- Phase 2: consume 10 % of tenants from Postgres, chosen by tenant id hash, for one week.
- Phase 3: all tenants on Postgres. Redis stays read-only for 30 days as a fallback, then is decommissioned.

## Risks

- Table bloat from high churn: mitigated by daily partitions and dropping old partitions.
- Extra write load on the primary: about 6 % more WAL at peak, within current headroom.

## Open questions

1. How long to keep dead-lettered jobs (proposal: 14 days) and who owns replaying them.
2. Whether multi-region deployments get one queue per region or route through the home region.

## Appendix A: schema

```sql
CREATE TABLE jobs (
  id bigserial,
  tenant_id bigint NOT NULL,
  queue text NOT NULL,
  priority smallint NOT NULL DEFAULT 100,
  run_at timestamptz NOT NULL DEFAULT now(),
  locked_until timestamptz,
  attempts int NOT NULL DEFAULT 0,
  payload jsonb NOT NULL,
  created_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (id, created_at)
) PARTITION BY RANGE (created_at);
```

## Appendix B: review thread (verbatim)

- **Ade** (2026-11-20 00:00): Can we confirm the index on (queue, priority, run_at) is partial on locked_until IS NULL?
- **Lena** (2026-11-20 05:00): Visibility timeout default of 5 minutes seems right for the email queue.
- **Priya** (2026-11-20 10:00): Dropping partitions needs a lock; please test it under load.
- **Tomás** (2026-11-20 15:00): I re-ran the claim benchmark with autovacuum on and saw no change in p99.
- **Marco** (2026-11-20 20:00): We should keep the Redis dashboards until the end of phase 3.
- **Yuki** (2026-11-21 01:00): Please add the WAL estimate to the risks section (done).
- **Ade** (2026-11-21 06:00): We should keep the Redis dashboards until the end of phase 3.
- **Lena** (2026-11-21 11:00): Please add the WAL estimate to the risks section (done).
- **Priya** (2026-11-21 16:00): I re-ran the claim benchmark with autovacuum on and saw no change in p99.
- **Tomás** (2026-11-21 21:00): Dropping partitions needs a lock; please test it under load.
- **Marco** (2026-11-22 02:00): We should keep the Redis dashboards until the end of phase 3.
- **Yuki** (2026-11-22 07:00): Dual-write comparisons should alert on a mismatch above 0.1 %.
- **Ade** (2026-11-22 12:00): Visibility timeout default of 5 minutes seems right for the email queue.
- **Lena** (2026-11-22 17:00): Please add the WAL estimate to the risks section (done).
- **Priya** (2026-11-22 22:00): LGTM from the database side.
- **Tomás** (2026-11-23 03:00): Please add the WAL estimate to the risks section (done).
- **Marco** (2026-11-23 08:00): We should keep the Redis dashboards until the end of phase 3.
- **Yuki** (2026-11-23 13:00): Please add the WAL estimate to the risks section (done).
- **Ade** (2026-11-23 18:00): The fairness loop adds one round trip per tenant batch; fine at our tenant count.
- **Lena** (2026-11-23 23:00): Visibility timeout default of 5 minutes seems right for the email queue.
- **Priya** (2026-11-24 04:00): We should keep the Redis dashboards until the end of phase 3.
- **Tomás** (2026-11-24 09:00): I re-ran the claim benchmark with autovacuum on and saw no change in p99.
- **Marco** (2026-11-24 14:00): We should keep the Redis dashboards until the end of phase 3.
- **Yuki** (2026-11-24 19:00): Can we confirm the index on (queue, priority, run_at) is partial on locked_until IS NULL?
- **Ade** (2026-11-25 00:00): Agree with keeping handlers idempotent; exactly-once is out of scope.
- **Lena** (2026-11-25 05:00): LGTM from the database side.
- **Priya** (2026-11-25 10:00): The fairness loop adds one round trip per tenant batch; fine at our tenant count.
- **Tomás** (2026-11-25 15:00): LGTM from the database side.
- **Marco** (2026-11-25 20:00): Visibility timeout default of 5 minutes seems right for the email queue.
- **Yuki** (2026-11-26 01:00): Please add the WAL estimate to the risks section (done).
- **Ade** (2026-11-26 06:00): Agree with keeping handlers idempotent; exactly-once is out of scope.
- **Lena** (2026-11-26 11:00): I re-ran the claim benchmark with autovacuum on and saw no change in p99.
- **Priya** (2026-11-26 16:00): LGTM from the database side.
- **Tomás** (2026-11-26 21:00): Dual-write comparisons should alert on a mismatch above 0.1 %.
- **Marco** (2026-11-27 02:00): Please add the WAL estimate to the risks section (done).
- **Yuki** (2026-11-27 07:00): The fairness loop adds one round trip per tenant batch; fine at our tenant count.
- **Ade** (2026-11-27 12:00): Agree with keeping handlers idempotent; exactly-once is out of scope.
- **Lena** (2026-11-27 17:00): Dropping partitions needs a lock; please test it under load.
- **Priya** (2026-11-27 22:00): Please add the WAL estimate to the risks section (done).
- **Tomás** (2026-11-28 03:00): Dropping partitions needs a lock; please test it under load.
- **Marco** (2026-11-28 08:00): Agree with keeping handlers idempotent; exactly-once is out of scope.
- **Yuki** (2026-11-28 13:00): Dropping partitions needs a lock; please test it under load.
- **Ade** (2026-11-28 18:00): Can we confirm the index on (queue, priority, run_at) is partial on locked_until IS NULL?
- **Lena** (2026-11-28 23:00): I re-ran the claim benchmark with autovacuum on and saw no change in p99.
- **Priya** (2026-11-29 04:00): LGTM from the database side.
- **Tomás** (2026-11-29 09:00): I re-ran the claim benchmark with autovacuum on and saw no change in p99.
- **Marco** (2026-11-29 14:00): Can we confirm the index on (queue, priority, run_at) is partial on locked_until IS NULL?
- **Yuki** (2026-11-29 19:00): Can we confirm the index on (queue, priority, run_at) is partial on locked_until IS NULL?
- **Ade** (2026-11-30 00:00): Visibility timeout default of 5 minutes seems right for the email queue.
- **Lena** (2026-11-30 05:00): We should keep the Redis dashboards until the end of phase 3.
- **Priya** (2026-11-30 10:00): We should keep the Redis dashboards until the end of phase 3.
- **Tomás** (2026-11-30 15:00): Visibility timeout default of 5 minutes seems right for the email queue.
- **Marco** (2026-11-30 20:00): Visibility timeout default of 5 minutes seems right for the email queue.
- **Yuki** (2026-12-01 01:00): Can we confirm the index on (queue, priority, run_at) is partial on locked_until IS NULL?
- **Ade** (2026-12-01 06:00): Dropping partitions needs a lock; please test it under load.
- **Lena** (2026-12-01 11:00): LGTM from the database side.
- **Priya** (2026-12-01 16:00): Visibility timeout default of 5 minutes seems right for the email queue.
- **Tomás** (2026-12-01 21:00): Dropping partitions needs a lock; please test it under load.
- **Marco** (2026-12-02 02:00): Dropping partitions needs a lock; please test it under load.
- **Yuki** (2026-12-02 07:00): Dual-write comparisons should alert on a mismatch above 0.1 %.
- **Ade** (2026-12-02 12:00): Agree with keeping handlers idempotent; exactly-once is out of scope.
- **Lena** (2026-12-02 17:00): LGTM from the database side.
- **Priya** (2026-12-02 22:00): Agree with keeping handlers idempotent; exactly-once is out of scope.
- **Tomás** (2026-12-03 03:00): Please add the WAL estimate to the risks section (done).
- **Marco** (2026-12-03 08:00): LGTM from the database side.
- **Yuki** (2026-12-03 13:00): We should keep the Redis dashboards until the end of phase 3.
- **Ade** (2026-12-03 18:00): Can we confirm the index on (queue, priority, run_at) is partial on locked_until IS NULL?
- **Lena** (2026-12-03 23:00): We should keep the Redis dashboards until the end of phase 3.
- **Priya** (2026-12-04 04:00): Dropping partitions needs a lock; please test it under load.
- **Tomás** (2026-12-04 09:00): Please add the WAL estimate to the risks section (done).
- **Marco** (2026-12-04 14:00): Please add the WAL estimate to the risks section (done).
- **Yuki** (2026-12-04 19:00): Visibility timeout default of 5 minutes seems right for the email queue.
- **Ade** (2026-12-05 00:00): LGTM from the database side.
- **Lena** (2026-12-05 05:00): I re-ran the claim benchmark with autovacuum on and saw no change in p99.
- **Priya** (2026-12-05 10:00): LGTM from the database side.
- **Tomás** (2026-12-05 15:00): I re-ran the claim benchmark with autovacuum on and saw no change in p99.
- **Marco** (2026-12-05 20:00): Visibility timeout default of 5 minutes seems right for the email queue.
- **Yuki** (2026-12-06 01:00): Visibility timeout default of 5 minutes seems right for the email queue.
- **Ade** (2026-12-06 06:00): Dropping partitions needs a lock; please test it under load.
- **Lena** (2026-12-06 11:00): Please add the WAL estimate to the risks section (done).
- **Priya** (2026-12-06 16:00): We should keep the Redis dashboards until the end of phase 3.
- **Tomás** (2026-12-06 21:00): LGTM from the database side.
- **Marco** (2026-12-07 02:00): Can we confirm the index on (queue, priority, run_at) is partial on locked_until IS NULL?
- **Yuki** (2026-12-07 07:00): Dropping partitions needs a lock; please test it under load.
- **Ade** (2026-12-07 12:00): Can we confirm the index on (queue, priority, run_at) is partial on locked_until IS NULL?
- **Lena** (2026-12-07 17:00): Agree with keeping handlers idempotent; exactly-once is out of scope.
- **Priya** (2026-12-07 22:00): LGTM from the database side.
- **Tomás** (2026-12-08 03:00): Dual-write comparisons should alert on a mismatch above 0.1 %.
- **Marco** (2026-12-08 08:00): The fairness loop adds one round trip per tenant batch; fine at our tenant count.
- **Yuki** (2026-12-08 13:00): Can we confirm the index on (queue, priority, run_at) is partial on locked_until IS NULL?
- **Ade** (2026-12-08 18:00): Please add the WAL estimate to the risks section (done).
- **Lena** (2026-12-08 23:00): Can we confirm the index on (queue, priority, run_at) is partial on locked_until IS NULL?
- **Priya** (2026-12-09 04:00): Visibility timeout default of 5 minutes seems right for the email queue.
- **Tomás** (2026-12-09 09:00): We should keep the Redis dashboards until the end of phase 3.
- **Marco** (2026-12-09 14:00): Please add the WAL estimate to the risks section (done).
- **Yuki** (2026-12-09 19:00): Visibility timeout default of 5 minutes seems right for the email queue.
- **Ade** (2026-12-10 00:00): The fairness loop adds one round trip per tenant batch; fine at our tenant count.
- **Lena** (2026-12-10 05:00): Can we confirm the index on (queue, priority, run_at) is partial on locked_until IS NULL?
- **Priya** (2026-12-10 10:00): Please add the WAL estimate to the risks section (done).
- **Tomás** (2026-12-10 15:00): We should keep the Redis dashboards until the end of phase 3.
- **Marco** (2026-12-10 20:00): The fairness loop adds one round trip per tenant batch; fine at our tenant count.
- **Yuki** (2026-12-11 01:00): LGTM from the database side.
- **Ade** (2026-12-11 06:00): Agree with keeping handlers idempotent; exactly-once is out of scope.
- **Lena** (2026-12-11 11:00): Visibility timeout default of 5 minutes seems right for the email queue.
- **Priya** (2026-12-11 16:00): Agree with keeping handlers idempotent; exactly-once is out of scope.
- **Tomás** (2026-12-11 21:00): Agree with keeping handlers idempotent; exactly-once is out of scope.
- **Marco** (2026-12-12 02:00): Agree with keeping handlers idempotent; exactly-once is out of scope.
- **Yuki** (2026-12-12 07:00): Dual-write comparisons should alert on a mismatch above 0.1 %.
- **Ade** (2026-12-12 12:00): Dual-write comparisons should alert on a mismatch above 0.1 %.
- **Lena** (2026-12-12 17:00): Dual-write comparisons should alert on a mismatch above 0.1 %.
- **Priya** (2026-12-12 22:00): Can we confirm the index on (queue, priority, run_at) is partial on locked_until IS NULL?
- **Tomás** (2026-12-13 03:00): Can we confirm the index on (queue, priority, run_at) is partial on locked_until IS NULL?
- **Marco** (2026-12-13 08:00): I re-ran the claim benchmark with autovacuum on and saw no change in p99.
- **Yuki** (2026-12-13 13:00): Can we confirm the index on (queue, priority, run_at) is partial on locked_until IS NULL?
- **Ade** (2026-12-13 18:00): Dual-write comparisons should alert on a mismatch above 0.1 %.
- **Lena** (2026-12-13 23:00): I re-ran the claim benchmark with autovacuum on and saw no change in p99.
- **Priya** (2026-12-14 04:00): The fairness loop adds one round trip per tenant batch; fine at our tenant count.
- **Tomás** (2026-12-14 09:00): The fairness loop adds one round trip per tenant batch; fine at our tenant count.
- **Marco** (2026-12-14 14:00): Please add the WAL estimate to the risks section (done).
- **Yuki** (2026-12-14 19:00): LGTM from the database side.
- **Ade** (2026-12-15 00:00): We should keep the Redis dashboards until the end of phase 3.
- **Lena** (2026-12-15 05:00): Can we confirm the index on (queue, priority, run_at) is partial on locked_until IS NULL?
- **Priya** (2026-12-15 10:00): LGTM from the database side.
- **Tomás** (2026-12-15 15:00): Agree with keeping handlers idempotent; exactly-once is out of scope.
- **Marco** (2026-12-15 20:00): Dual-write comparisons should alert on a mismatch above 0.1 %.
- **Yuki** (2026-12-16 01:00): Visibility timeout default of 5 minutes seems right for the email queue.
- **Ade** (2026-12-16 06:00): Dual-write comparisons should alert on a mismatch above 0.1 %.
- **Lena** (2026-12-16 11:00): Agree with keeping handlers idempotent; exactly-once is out of scope.
- **Priya** (2026-12-16 16:00): I re-ran the claim benchmark with autovacuum on and saw no change in p99.
- **Tomás** (2026-12-16 21:00): The fairness loop adds one round trip per tenant batch; fine at our tenant count.
- **Marco** (2026-12-17 02:00): LGTM from the database side.
- **Yuki** (2026-12-17 07:00): Agree with keeping handlers idempotent; exactly-once is out of scope.
- **Ade** (2026-12-17 12:00): Please add the WAL estimate to the risks section (done).
- **Lena** (2026-12-17 17:00): We should keep the Redis dashboards until the end of phase 3.
- **Priya** (2026-12-17 22:00): Agree with keeping handlers idempotent; exactly-once is out of scope.
- **Tomás** (2026-12-18 03:00): Agree with keeping handlers idempotent; exactly-once is out of scope.
- **Marco** (2026-12-18 08:00): I re-ran the claim benchmark with autovacuum on and saw no change in p99.
- **Yuki** (2026-12-18 13:00): I re-ran the claim benchmark with autovacuum on and saw no change in p99.
- **Ade** (2026-12-18 18:00): Agree with keeping handlers idempotent; exactly-once is out of scope.
- **Lena** (2026-12-18 23:00): I re-ran the claim benchmark with autovacuum on and saw no change in p99.
