# Task fa-10-postmortem

## Prompt

Turn these raw notes into a blameless postmortem: summary, impact, timeline, root cause and contributing
factors, what went well, and action items with owners.

Files given to the model (read them under bench/): fixtures/fast/docs/incident-notes.md

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Root cause: config rename FRAUD_TIMEOUT_MS to FRAUD_TIMEOUT silently ignored the old variable, raising the fraud-api timeout from 2 s to 30 s; with a pool of 50 and slow fraud-api (p99 9 s) the connection pool exhausted
2. Contributing factors: canary skipped, fraud-api degradation (FRA-221), repeat of a known pattern (INC-88), no pool-saturation alert, initial DB suspicion
3. Impact: elevated errors 14:09–14:45 (the notes say ~31 min, the times give ~36; either is fine, flagging the mismatch is a plus), ~4,100 failed checkouts, ~62k EUR at risk pending finance confirmation
4. Accurate timeline including deploy 14:02, alert 14:09, SEV-1 14:20, rollback decision 14:31, recovery 14:45
5. All four action items with correct owners (Lars canary enforcement; Rui old env var with warning; Rui pool alert; Hana FRA-221 RCA)
6. Blameless tone (no blaming individuals) and no invented facts

## Answers

### Answer A

I've confirmed the available tools are read-only (read/grep/find/ls), so I'll deliver the postmortem as the document content. Here's the blameless postmortem:

---

# Blameless Postmortem: Checkout Outage — 2026-12-17

**Severity:** SEV-1 | **Service:** payments-svc | **Incident Commander:** Hana | **On-call:** Rui

## Summary

On 2026-12-17, a deployment of **payments-svc v8.4.0** (canary skipped) changed the effective HTTP client timeout for the fraud-api call from **2s to 30s**. This was an unintended side effect of a config-default rename: the old env var `FRAUD_TIMEOUT_MS` was silently ignored, and the new default `FRAUD_TIMEOUT` was set to 30s.

Because fraud-api was *independently* degrading at that time (p99 9s, since 13:50 — separate ticket FRA-221), the longer timeout let each fraud call hold a connection for up to 30s. With a connection pool size of 50, the pool drained in seconds and checkout requests started failing.

A rollback to **v8.3.2** restored normal operation. The incident lasted ~31 minutes of elevated errors and resulted in ~4,100 failed checkouts.

## Impact

- **~31 min** of elevated checkout errors (14:09 – ~14:40 UTC)
- **~4,100 failed checkouts**
- **Est. revenue at risk: 62k EUR** (pending finance confirmation)
- Declared SEV-1 at 14:20; closed 15:10

## Timeline (UTC)

| Time | Event |
|------|-------|
| 13:50 | fraud-api degradation begins (p99 9s) — separate ticket FRA-221 |
| 14:02 | payments-svc v8.4.0 deploy starts (canary skipped: "small change") |
| 14:05 | Deploy complete on all 12 pods |
| 14:09 | First alert: checkout error rate 7% (threshold 2%) |
| 14:11 | On-call (Rui) acks; sees "connection pool exhausted" in payments-svc logs |
| 14:14 | Rui suspects DB; DB dashboards normal (CPU 30%, connections 410/1000) |
| 14:20 | Error rate 38%; SEV-1 declared; Hana takes incident command |
| 14:26 | Hana identifies the change: v8.4.0 diff shows fraud-api timeout 2s → 30s (config default renamed `FRAUD_TIMEOUT_MS` → `FRAUD_TIMEOUT`; old env var ignored, new default 30s) |
| 14:29 | Confirmed fraud-api p99 9s since 13:50 (FRA-221) |
| 14:31 | Decision: roll back payments-svc to v8.3.2 |
| 14:38 | Rollback complete; error rate falls to 4% |
| 14:45 | Error rate 0.6%; back to normal |
| 15:10 | SEV-1 closed |

## Root Cause

The config-default rename silently changed the effective fraud-api HTTP client timeout. The old env var `FRAUD_TIMEOUT_MS` (previously in effect at 2s) was ignored, and the new default `FRAUD_TIMEOUT` was set to **30s**. This turned a short, bounded external call into a long-blocking one — a change that was not intended as a behavior change and not caught in review.

## Contributing Factors

1. **Canary skipped on the payments deploy** ("small change") — the change reached all 12 pods without any live-traffic validation, so it was never seen failing against real fraud-api latency.
2. **No deprecation path for the config rename** — the old env var was dropped rather than kept (with a warning) through a transition, so the effective timeout changed with no signal to operators.
3. **fraud-api was already degrading** (p99 9s, FRA-221) — a pre-existing issue in a dependency made the new long timeout catastrophic rather than merely slower.
4. **No alert on pool saturation** — "connection pool exhausted" was discovered via logs after the fact rather than surfaced by an early warning.
5. **30s default for a synchronous external call** — an aggressive default that compounds poorly with a fixed-size connection pool.

## What Went Well

- **Fast detection:** the error-rate alert fired ~3 minutes after the deploy (14:09).
- **Quick ack and investigation:** Rui acknowledged immediately and read the logs; the initial DB suspicion was ruled out fast by checking dashboards, avoiding a rabbit hole.
- **Rapid root-cause identification:** Hana pinpointed the actual change by 14:26 and made the rollback decision promptly at 14:31.
- **Clean, fast rollback:** executed in ~7 minutes (14:31 → 14:38); error rate dropped to 4% then 0.6% by 14:45.
- **Clear communication:** the team surfaced process gaps transparently in the debrief (Rui's pool-mechanics explanation; Hana and Lars's calls on canary and config-rename handling).
- **No blame:** the root cause is a system/config-design issue, not an individual mistake.

## Action Items

| # | Action | Owner |
|---|--------|-------|
| 1 | Enforce canary in the deploy pipeline for all payments deploys | Lars |
| 2 | Support the old env var name (`FRAUD_TIMEOUT_MS`) with a deprecation warning | Rui |
| 3 | Add alerting on connection pool saturation | Rui |
| 4 | Request RCA of FRA-221 from the fraud team | Hana |

---

Note: I attempted to write this to `fixtures/fast/docs/postmortem-checkout-outage-2026-12-17.md`, but the only tools available in this environment are read-only (read/grep/find/ls), so I couldn't create the file on disk. The full postmortem is above — let me know if you'd like a different filename, format (e.g., JSON or a template), or wording tweaks.

### Answer B

I only have read-only file tools in this environment, so I can't create the file on disk — here's the postmortem, formatted for direct use (e.g. `fixtures/fast/docs/postmortem-checkout-outage-2026-12-17.md`):

---

# Postmortem: Checkout Outage — 2026-12-17

**Severity:** SEV-1
**Services:** payments-svc, checkout (upstream), fraud-api (degraded)
**Duration:** ~31 min of elevated errors (14:09 – 14:45 UTC); SEV-1 closed 15:10 UTC
**Incident Commander:** Hana
**On-Call:** Rui

## Summary

At 14:02 UTC, payments-svc v8.4.0 was deployed to all 12 pods without a canary phase. The release contained an HTTP client timeout change for fraud-api calls (2s → 30s) that came with a config default rename (`FRAUD_TIMEOUT_MS` → `FRAUD_TIMEOUT`); the old environment variable was ignored, so the new 30s default applied to every pod.

Around the same time, fraud-api itself was degrading (p99 ≈ 9s, since 13:50 UTC, tracked as FRA-221). With 50 connections in the pool and each fraud call taking ~30s to time out, the pool drained in seconds, and checkout error rates escalated from 7% to 38%. The rollback to v8.3.2 was executed at 14:31 UTC and complete at 14:38 UTC, after which error rates returned to normal by 14:45 UTC.

## Impact

- ~31 minutes of elevated checkout error rates (peaked at 38% around 14:20 UTC)
- ~4,100 failed checkouts
- Estimated revenue at risk: 62k EUR (pending confirmation from finance)
- Affected customers experienced failed/failed-to-complete payments; fraud-api degradation (FRA-221) impacted fraud checks as a secondary issue

## Timeline (all times UTC)

| Time | Event |
|------|-------|
| 13:50 | fraud-api p99 rises to ~9s (degradation begins; later tracked as FRA-221) |
| 14:02 | payments-svc v8.4.0 deploy starts — canary skipped ("small change", per #deploys) |
| 14:05 | Deploy complete on all 12 pods |
| 14:09 | First alert: checkout error rate 7% (threshold 2%) |
| 14:11 | On-call (Rui) acks; sees "connection pool exhausted" in payments-svc logs |
| 14:14 | Rui suspects the DB; DB dashboards normal (CPU 30%, connections 410/1000) |
| 14:20 | Error rate 38%; incident declared SEV-1, Hana incident commander |
| 14:26 | v8.4.0 diff reviewed: HTTP client timeout to fraud-api changed 2s → 30s; config default renamed `FRAUD_TIMEOUT_MS` → `FRAUD_TIMEOUT`, old env var ignored, new default 30s |
| 14:29 | Confirmed fraud-api p99 at ~9s since 13:50 (their own degradation, FRA-221) |
| 14:31 | Decision: roll back payments-svc to v8.3.2 |
| 14:33 | Rui: "the pool waits on fraud calls, 30s each, pool size 50, so it drains in seconds" |
| 14:38 | Rollback complete; error rate falls to 4% |
| 14:45 | Error rate 0.6%, back to normal |
| 15:10 | SEV-1 closed |

## Root Cause

The v8.4.0 change increased the payments-svc HTTP client timeout for fraud-api from 2s to 30s. Because fraud-api was concurrently degraded (p99 ≈ 9s), each fraud call now blocked a connection in the pool for much longer than before. With a pool size of 50 and calls taking up to 30s, the pool drained within seconds of the rollout, causing checkout requests to fail with "connection pool exhausted".

The root cause was a **combination of two issues, neither of which alone would have caused the outage**:
1. The timeout increase (via the renamed config default) — the deploy changed effective behavior that the old configuration had explicitly pinned.
2. fraud-api degradation (FRA-221) — made the slower timeout actually harmful.

## Contributing Factors

- **Canary skipped**: The "small change" was rolled out to all 12 pods at once, so the pool-exhaustion failure mode was never observed at low traffic before full rollout.
- **Config rename without a deprecation path**: Renaming `FRAUD_TIMEOUT_MS` → `FRAUD_TIMEOUT` silently ignored the old env var. The team's intended 2s value never took effect; the new default (30s) applied. This mirrors INC-88.
- **No alert on pool saturation**: The first signal was the downstream checkout error rate; a direct pool-saturation alert would have pointed at the client side earlier.
- **Initial misdirection**: On-call initially suspected the DB, which added a few minutes before the diff was examined (though this was resolved quickly).
- **Fraud-api degradation with no alert to consumers**: The fraud-api issue had been running since 13:50 (before the deploy) without alerting payments-svc/checkout operators.

## What Went Well

- **Fast alerting**: Error rate crossed the 2% threshold and alerted at 14:09, only 7 minutes after full rollout.
- **Quick acknowledgement**: On-call acked at 14:11 and began triage immediately.
- **Prompt SEV-1 declaration**: Declared at 14:20 as error rate hit 38%, with a clear incident commander.
- **Fast root-cause identification**: The v8.4.0 diff was reviewed and the causal change identified by 14:26, and the fraud-api degradation was confirmed by 14:29 — ~16 minutes after the first alert.
- **Swift, effective mitigation**: Rollback decision at 14:31, complete by 14:38; error rates back to normal by 14:45.
- **Clear communication**: Root-cause mechanics were documented in chat in real time ("the pool waits on fraud calls, 30s each, pool size 50, so it drains in seconds").
- **Action items captured with owners** while the incident was still fresh.

## Action Items

| # | Action | Owner |
|---|--------|-------|
| 1 | Enforce canary in deploy pipeline for payments-svc (no exceptions) | Lars |
| 2 | Support old env var name (`FRAUD_TIMEOUT_MS`) with a deprecation warning so config renames don't silently change effective values | Rui |
| 3 | Add alert on connection pool saturation for payments-svc | Rui |
| 4 | Request RCA from fraud team for FRA-221 and review why the degradation wasn't surfaced to consumers | Hana |
| 5 | Confirm revenue impact (~62k EUR) with finance | Finance (to confirm) |

---

Let me know if you'd like a different structure (e.g., a one-paragraph executive summary, severity definitions, or a separate "timeline of mitigation" section) or if you want it saved to a specific path — I'll need write access or a shell tool for that.
