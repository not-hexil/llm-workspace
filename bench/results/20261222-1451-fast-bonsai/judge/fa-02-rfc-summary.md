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

**RFC 0042: Move background jobs from Redis to Postgres — Accepted (2026-12-10)**

**Decision:** The job system moves to a `jobs` table in the existing primary Postgres cluster. Enqueue happens inside the business transaction; workers claim with `SELECT ... FOR UPDATE SKIP LOCKED LIMIT n` ordered by (priority, run_at). Visibility timeouts (default 5 min), delete on success, daily partitions (old ones dropped, not vacuumed), round-robin per-tenant fairness.

**Why:** The Redis queue has lost jobs on failover, enqueues were never transactional with business writes, and running a Redis cluster per region is an operational burden.

**Key numbers:** Production runs at 1,100 jobs/s average, 4,200 jobs/s peak; 95 % of payloads under 2 KiB. Targets: p99 enqueue < 15 ms inside the transaction, p99 claim < 250 ms. Benchmarks at 64 workers with 1 KiB payloads sustain roughly 9,500 jobs/s — more than twice the observed peak.

**Rejected alternatives:** Kafka (no transactional enqueue without an outbox, awkward per-job retries/delays, new system to operate); Redis + Sentinel (failover can still lose acknowledged writes, enqueue stays non-transactional); SQS (EU data residency rules, no transactional enqueue).

**Rollout:** (1) Two weeks of dual-write to Redis and Postgres, Redis only consumed, daily count comparisons with alert on mismatch above 0.1 %; (2) 10 % of tenants (by tenant id hash) on Postgres for one week; (3) all tenants on Postgres, with Redis read-only as fallback for 30 days, then decommissioned.

**Open questions:** Dead-letter retention (proposal: 14 days) and who owns replaying them; whether multi-region runs one queue per region or routes through the home region.

### Answer B

(no answer: empty)
