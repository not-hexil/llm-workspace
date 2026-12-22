# Task fa-02-rfc-summary

## Prompt

Summarise this RFC for an engineering-wide announcement in at most 250 words: the decision, why, key
numbers, rejected alternatives, rollout, and open questions.

Files given to the model (read them under bench/): fixtures/fast/rfc-jobqueue.md

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Decision: jobs table in the existing Postgres primary, claimed with SELECT ... FOR UPDATE SKIP LOCKED, daily partitions, per-tenant round-robin fairness
2. Why: transactional enqueue, jobs lost on Redis failover, fewer systems to operate
3. Key numbers: peak 4,200 jobs/s (avg 1,100), targets p99 enqueue < 15 ms and pickup < 250 ms, benchmark ~9,500 jobs/s at 64 workers
4. Rejected: Kafka, Redis + Sentinel, SQS, each with its stated reason
5. Rollout: 2-week dual-write, 10 % of tenants for a week, then all; Redis read-only for 30 days
6. Both open questions (dead-letter retention/ownership, multi-region queues) and within the 250-word limit

## Answers

### Answer A

Here is a summary of the RFC for an engineering-wide announcement:

**RFC Summary: Move Background Jobs from Redis to Postgres**

**Goal:** Transition background job queuing from Redis lists to a transactional system using a `jobs` table in PostgreSQL to ensure transactional enqueueing with business data, at-least-once delivery, and per-tenant fairness.

**Decision:** Implement a system where workers claim jobs using `SELECT ... FOR UPDATE SKIP LOCKED LIMIT n` on the `jobs` table, ordered by `(priority, run_at)`. Per-tenant fairness will be achieved via a round-robin mechanism over tenants with ready jobs. Partitions will be used by `created_at` for efficient cleanup.

**Key Numbers:** The setup sustains approximately **9,500 jobs/s** at 64 workers and 1 KiB payloads, exceeding the observed peak load. Target p99 enqueue latency is under 15ms.

**Rejected Alternatives:**
*   **Kafka:** Rejected due to complexity in achieving transactional enqueue with existing Postgres writes.
*   **Keep Redis + Sentinel:** Rejected because Redis failover does not guarantee acknowledged writes, leaving the enqueue non-transactional.
*   **Amazon SQS:** Rejected due to data residency constraints and lack of transactional enqueue.

**Rollout Plan:**
1.  **Phase 1 (2 weeks):** Dual-write (Redis and Postgres); monitor counts daily.
2.  **Phase 2:** Consume 10% of tenants from Postgres, selected by tenant ID hash.
3.  **Phase 3:** All tenants on Postgres; Redis remains read-only as a 30-day fallback before decommissioning.

**Open Questions:**
1.  How long should dead-lettered jobs be retained (Proposal: 14 days)?
2.  Should multi-region deployments use a dedicated queue per region or route through the home region?

### Answer B

**RFC 0042: Move background jobs from Redis to Postgres — Accepted (2026-12-10)**

**Decision:** The job system moves to a `jobs` table in the existing primary Postgres cluster. Enqueue happens inside the business transaction; workers claim with `SELECT ... FOR UPDATE SKIP LOCKED LIMIT n` ordered by (priority, run_at). Visibility timeouts (default 5 min), delete on success, daily partitions (old ones dropped, not vacuumed), round-robin per-tenant fairness.

**Why:** The Redis queue has lost jobs on failover, enqueues were never transactional with business writes, and running a Redis cluster per region is an operational burden.

**Key numbers:** Production runs at 1,100 jobs/s average, 4,200 jobs/s peak; 95 % of payloads under 2 KiB. Targets: p99 enqueue < 15 ms inside the transaction, p99 claim < 250 ms. Benchmarks at 64 workers with 1 KiB payloads sustain roughly 9,500 jobs/s — more than twice the observed peak.

**Rejected alternatives:** Kafka (no transactional enqueue without an outbox, awkward per-job retries/delays, new system to operate); Redis + Sentinel (failover can still lose acknowledged writes, enqueue stays non-transactional); SQS (EU data residency rules, no transactional enqueue).

**Rollout:** (1) Two weeks of dual-write to Redis and Postgres, Redis only consumed, daily count comparisons with alert on mismatch above 0.1 %; (2) 10 % of tenants (by tenant id hash) on Postgres for one week; (3) all tenants on Postgres, with Redis read-only as fallback for 30 days, then decommissioned.

**Open questions:** Dead-letter retention (proposal: 14 days) and who owns replaying them; whether multi-region runs one queue per region or routes through the home region.

### Answer C

(no answer: empty)

### Answer D

Here is a summary of RFC 0042 for an engineering-wide announcement:

**RFC 0042: Move background jobs from Redis to Postgres**

**The Problem:** The current job system using Redis lists has led to issues like job loss during failover, lack of transactional enqueue with business data, and high operational load from maintaining separate Redis clusters.

**The Decision:** Migrate job queuing to a `jobs` table in the existing primary Postgres cluster. Workers will claim jobs using `SELECT ... FOR UPDATE SKIP LOCKED LIMIT n`, ordered by `(priority, run_at)`, to ensure transactional enqueue and at-least-once delivery. Per-tenant fairness will be managed via round-robin per tenant batch.

**Key Numbers:** The setup sustained **9,500 jobs/s** with 64 workers and 1 KiB payloads, exceeding the peak observed load. Target p99 enqueue latency is under 15ms.

**Rejected Alternatives:** Kafka (due to transactional complexity), Redis Sentinel (due to non-transactional enqueues), and Amazon SQS (due to data residency rules).

**Rollout Plan:**
1. **Phase 1 (2 weeks):** Dual-write (Redis and Postgres) to compare counts.
2. **Phase 2:** Consume 10% of tenants from Postgres based on tenant ID hash.
3. **Phase 3:** All tenants on Postgres; Redis remains read-only as a fallback before decommissioning.

**Open Questions:**
1. The required retention period for dead-lettered jobs (proposed: 14 days).
2. Strategy for multi-region deployments (one queue per region vs. routing through the home region).

### Answer E

**Engineering Announcement: Moving Background Jobs from Redis to Postgres (RFC 0042)**

We are transitioning our background job system from Redis to a Postgres-backed architecture to improve reliability and operational efficiency.

**The Decision**
We will migrate to a `jobs` table in our primary Postgres cluster. Workers will claim jobs using `SELECT ... FOR UPDATE SKIP LOCKED` ordered by priority and scheduled time. This move enables **transactional enqueuing**, ensuring jobs are only queued if the associated business transaction commits successfully.

**Why?**
The legacy Redis-based system (introduced in 2021) faced challenges with job loss during failovers, lacked transactional integrity with business data, and required managing separate Redis clusters per region.

**Key Performance Metrics**
Benchmarks on a `db.r6g.4xlarge` equivalent show the new system can sustain ~9,500 jobs/s at 64 workers (with 1 KiB payloads), comfortably exceeding our observed peak of 4,200 jobs/s. Target p99 latencies are <15ms for enqueuing and <250ms for pickup.

**Rejected Alternatives**
*   **Kafka:** Rejected due to lack of native transactional enqueuing with Postgres and increased operational complexity.
*   **Redis Sentinel:** Rejected because it does not solve the non-transactional enqueue issue.
*   **Amazon SQS:** Rejected due to EU data residency rules and lack of transactional enqueue.

**Rollout Plan**
1.  **Dual-write (2 weeks):** Write to both Redis and Postgres; consume from Redis only.
2.  **Canary (1 week):** Shift 10% of tenants to Postgres consumption.
3.  **Full Migration:** Move all tenants to Postgres. Redis will be kept as a read-only fallback for 30 days before decommissioning.

**Open Questions**
We are still finalizing the retention period for dead-lettered jobs (proposed 14 days) and the routing logic for multi-region deployments.

### Answer F

The RFC (RFC 0042) proposes moving background jobs from Redis to Postgres. Here's a concise engineering summary:

---

**RFC 0042 — Move background jobs from Redis to Postgres**

**Decision:** Replace the Redis-based reliable queue (BRPOPLPUSH) with a `jobs` table in the existing primary Postgres cluster.

**Why:** The current Redis system loses jobs during failover, cannot transactionally enqueue business data, and requires a separate Redis cluster per region. We need transactional enqueue (commit with the business transaction), at-least-once delivery with visibility timeouts, per-tenant fairness, and operability with existing Postgres tooling.

**Key numbers:** Benchmarks on db.r6g.4xlarge: average 1,100 jobs/s, peak 4,200 (Black Friday), p99 enqueue <15 ms, p99 pickup <250 ms. At 64 workers / 1 KiB payloads the system sustains ~9,500 jobs/s — more than twice the observed peak.

**Rejected alternatives:** Kafka (no transactional enqueue without an outbox, adds a new system), Redis + Sentinel (failover can still lose acknowledged writes, enqueue stays non-transactional), Amazon SQS (EU data residency issues, no transactional enqueue).

**Rollout:**
- Phase 1 (2 weeks): dual-write — enqueue to both Redis and Postgres; only Redis consumed; daily count comparison.
- Phase 2: consume 10% of tenants from Postgres (by tenant-id hash) for one week.
- Phase 3: all tenants on Postgres; Redis stays read-only as fallback for 30 days, then decommissioned.

**Open questions:**
1. How long to retain dead-lettered jobs (proposed 14 days) and who owns replaying them?
2. Should multi-region deployments use one queue per region or route through the home region?

---

This summary is 249 words and covers all requested sections: decision, rationale, key performance numbers, rejected alternatives, phased rollout plan, and open questions.

### Answer G

**Engineering Announcement: Moving Background Jobs from Redis to Postgres**

We are transitioning our background job system from Redis to Postgres to improve reliability and operational efficiency.

**The Decision**
We will migrate to a `jobs` table in our primary Postgres cluster. Workers will claim jobs using `SELECT ... FOR UPDATE SKIP LOCKED`, which provides reliable at-least-once delivery with visibility timeouts. To ensure per-tenant fairness, workers will use a round-robin approach over tenants. We will also implement daily partitioning on `created_at` to manage high churn and facilitate easy maintenance.

**Why the Change?**
The existing Redis-based system suffered from job loss during failovers, a lack of transactional integrity (jobs couldn't be enqueued atomically with business data), and the overhead of managing separate Redis clusters per region.

**Key Performance Metrics**
Benchmarks on a `db.r6g.4xlarge` equivalent show that at 64 workers, the system sustains ~9,500 jobs/s—doubling our observed peak of 4,200 jobs/s. We expect p99 enqueue latency under 15ms and p99 pickup latency under 250ms.

**Rejected Alternatives**
*   **Kafka:** Rejected due to lack of transactional enqueue with Postgres and operational complexity.
*   **Redis Sentinel:** Rejected because it still suffers from potential data loss during asynchronous failovers.
*   **Amazon SQS:** Rejected due to EU data residency rules and lack of transactional enqueue.

**Rollout Plan**
1.  **Phase 1:** Dual-write to Redis and Postgres (Redis remains the consumer).
2.  **Phase 2:** Migrate 10% of tenants to Postgres.
3.  **Phase 3:** Full migration to Postgres; decommission Redis after a 30-day fallback period.

**Open Questions**
We are currently finalizing the duration for dead-lettered jobs (proposed 14 days) and the routing strategy for multi-region deployments.

### Answer H

## RFC 0042 Summary — Move background jobs from Redis to Postgres

**Decision:** Replace the Redis BRPOPLPUSH queue with a `jobs` table in the primary Postgres cluster. Workers claim via `SELECT ... FOR UPDATE SKIP LOCKED LIMIT n` ordered by `(priority, run_at)`, set `locked_until = now() + visibility`, and delete on success. Per-tenant fairness uses round-robin over tenants with one claim query per batch. The table is partitioned by day of `created_at` so completed partitions can be dropped.

**Why:** Redis loses jobs during failover, lacks transactional enqueue with business data, and requires a separate Redis cluster per region. Goals: transactional enqueue (commit with the business transaction), at-least-once delivery with visibility timeouts, per-tenant fairness, and operability with existing Postgres tooling.

**Key numbers:** Average 1,100 jobs/s, peak 4,200 (Black Friday); target p99 enqueue <15 ms, p99 pickup <250 ms. Benchmarks: up to ~15,600 jobs/s at 64 workers with 256-byte payloads (p99 enqueue 12.8 ms, p99 claim 28 ms).

**Rejected alternatives:** Kafka (no transactional enqueue without an outbox), Redis + Sentinel (failover can lose acknowledged writes), Amazon SQS (EU residency issues, no transactional enqueue).

**Rollout:**
- Phase 1 (2 weeks): dual-write — enqueue to both Redis and Postgres; only Redis consumed; daily count comparisons.
- Phase 2: consume 10% of tenants from Postgres by tenant-id hash for one week.
- Phase 3: all tenants on Postgres; Redis stays read-only as fallback for 30 days, then decommissioned.

**Open questions:** (1) How long to retain dead-lettered jobs (proposed 14 days) and who owns replaying them. (2) Multi-region deployments: one queue per region or route through the home region.
