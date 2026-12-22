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

The file-writing tools aren't available in this environment, so I'll present the completed blameless postmortem directly here. The analysis is fully based on the raw incident notes you provided.

---

# Postmortem: Checkout Outage — 2026-12-17

**Status:** Closed (SEV-1) · **Incident Commander:** Hana · **Severity:** SEV-1 · **Duration:** ~31 minutes of elevated error rate (14:09 → 14:40 UTC)

---

## Summary

On 2026-12-17, a deployment of `payments-svc` v8.4.0 caused a checkout outage lasting approximately 31 minutes. The change increased the HTTP client timeout to the fraud API from **2s → 30s** (a config default rename: `FRAUD_TIMEOUT_MS` → `FRAUD_TIMEOUT`, with the old env var silently ignored). This caused the payment service's connection pool (size 50) to exhaust as checkout requests held connections waiting for fraud API responses that were now 15× slower. The on-call engineer rolled back to v8.3.2, and error rates returned to normal within minutes.

---

## Impact

- **Duration:** ~31 minutes of elevated checkout error rate
- **Error rate peak:** 38% (threshold: 2%)
- **Failed checkouts:** ~4,100
- **Revenue at risk:** ~62,000 EUR (finance to confirm)
- **Service affected:** checkout flow via `payments-svc`
- **Customer-facing impact:** degraded checkout experience

---

## Timeline (UTC)

| Time | Event |
|------|-------|
| 14:02 | Deploy of `payments-svc` v8.4.0 started (canary skipped — "small change", per #deploys) |
| 14:05 | Deploy completed on all 12 pods |
| 14:09 | First alert: checkout error rate 7% (threshold 2%) |
| 14:11 | On-call (Rui) acknowledged; logs show "connection pool exhausted" in `payments-svc` |
| 14:14 | Rui suspects DB; DB dashboards normal (CPU 30%, connections 410/1000) |
| 14:20 | Error rate 38%; incident declared SEV-1, Hana is incident commander |
| 14:26 | Hana asks what changed; v8.4.0 diff shows timeout 2s → 30s (rename `FRAUD_TIMEOUT_MS` → `FRAUD_TIMEOUT`; old env var ignored) |
| 14:29 | Fraud API p99 is 9s since 13:50 (fraud team's own degradation, ticket FRA-221) |
| 14:31 | Decision: roll back `payments-svc` to v8.3.2 |
| 14:38 | Rollback complete; error rate falls to 4% |
| 14:45 | Error rate 0.6%, back to normal |
| 15:10 | SEV-1 closed |

**Chat notes:** Rui (14:33) — "the pool waits on fraud calls, 30s each, pool size 50, so it drains in seconds"; Hana (15:20) — "we need canary for every payments deploy, no exceptions"; Lars (15:22) — "config renames need a deprecation path; we've hit this before (INC-88)"

---

## Root Cause and Contributing Factors

### Root Cause

The v8.4.0 release changed the HTTP client timeout for calls to the fraud API from **2 seconds → 30 seconds**. This was a config default rename (`FRAUD_TIMEOUT_MS` → `FRAUD_TIMEOUT`), and the old environment variable name was silently ignored — meaning the new 30s default was applied without any warning or migration path. Because `payments-svc` holds its connection pool open while waiting for fraud API responses, the longer timeout caused connections to be held for up to 30 seconds each. With a pool size of 50 and checkout requests queuing on those connections, the pool exhausted within seconds, and checkout requests began failing with timeouts.

### Contributing Factors

1. **Canary deployment was skipped** — the deploy went straight to all 12 pods without canary validation (per #deploys), so the regression was not caught before full rollout.
2. **No deprecation path for config rename** — the `FRAUD_TIMEOUT_MS` → `FRAUD_TIMEOUT` rename had no warning or fallback, and the old env var was silently ignored, leaving callers without a migration path.
3. **No alert on connection pool saturation** — there was no monitoring/alert for pool exhaustion; the first signal was the error rate threshold (14:09), not a pool-level alarm.
4. **Fraud API degradation (FRA-221)** — the fraud API itself was already degraded (p99 9s since 13:50), and the timeout change amplified its impact on checkout.
5. **No canary guard in deploy pipeline** — the pipeline allowed a single-service deploy to bypass canary checks entirely.

---

## What Went Well

- **Rapid response:** On-call acknowledged within ~9 minutes of first alert (14:11) and escalated to SEV-1 within 9 more minutes.
- **Quick rollback:** Decision made at 14:31, completed by 14:38 — error rate dropped to 4% within 7 minutes of the decision.
- **Recovery:** Error rate returned to 0.6% (below the 2% threshold) within ~5 minutes of rollback (14:45).
- **Clear incident leadership:** Hana was designated incident commander at 14:20.

---

## Action Items

| # | Action | Owner |
|---|--------|-------|
| 1 | Enforce canary deployment in the `payments-svc` deploy pipeline (no deploys to all pods without canary validation) | **Lars** |
| 2 | Support legacy env var name (`FRAUD_TIMEOUT_MS`) with a deprecation warning and fallback to the new config key | **Rui** |
| 3 | Add alerting on connection pool saturation (pool size, wait time, exhaustion events) | **Rui** |
| 4 | Request fraud team's RCA for FRA-221 (the fraud API degradation that compounded this incident) | **Hana** |

---

*Postmortem prepared from the raw incident notes. All times are UTC.*

### Answer B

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

### Answer C

Here is a blameless postmortem based on the provided incident notes.

# Postmortem: Checkout Outage (2026-12-17)

## 1. Summary

On 2026-12-17, a deployment of `payments-svc` v8.4.0 triggered a significant degradation in checkout service performance, leading to a high error rate (up to 38%) and impacting customer checkouts for approximately 31 minutes. The root cause was an unexpected interaction between a configuration change in `payments-svc` and the latency in a dependent service, `fraud-api`, leading to connection pool exhaustion. The incident was resolved by rolling back the `payments-svc` deployment.

## 2. Impact

*   **Duration of Elevated Errors:** ~31 minutes.
*   **Customer Impact:** Approximately 4,100 failed checkouts.
*   **Estimated Revenue at Risk:** 62,000 EUR (Awaiting confirmation from Finance).

## 3. Timeline

| Time (UTC) | Event |
| :--- | :--- |
| 14:02 | Deployment of `payments-svc` v8.4.0 starts (canary skipped). |
| 14:05 | Deployment completes on all pods. |
| 14:09 | First alert: checkout error rate hits 7% (threshold is 2%). |
| 14:11 | On-call engineer (Rui) observes "connection pool exhausted" in `payments-svc` logs. |
| 14:14 | Rui suspects the DB; DB dashboards show normal health. |
| 14:20 | Error rate spikes to 38%; incident declared SEV-1, Hana becomes Incident Commander. |
| 14:26 | Investigation reveals `v8.4.0` diff: HTTP client timeout to `fraud-api` changed from 2s to 30s. |
| 14:29 | `fraud-api` p99 latency is 9s (separate ticket FRA-221). |
| 14:31 | Decision made to roll back `payments-svc` to v8.3.2. |
| 14:38 | Rollback complete; error rate falls to 4%. |
| 14:45 | Error rate returns to normal (0.6%). |
| 15:10 | SEV-1 incident closed. |

## 4. Root Cause and Contributing Factors

**Root Cause:**
The primary trigger was a change in the `payments-svc` configuration: the timeout for the call to `fraud-api` was increased from 2 seconds to 30 seconds.

**Mechanism:**
This longer timeout caused the connection pool in `payments-svc` to drain rapidly under load because the pool size (50) was exhausted waiting for responses from `fraud-api`, which itself was experiencing increased latency (p99 of 9s, noted in ticket FRA-221). The pool drained in seconds, leading to connection exhaustion and checkout failures.

**Contributing Factors:**

*   **Lack of Canary for Payments Deployments:** The deployment bypassed the canary process, exposing the issue to all traffic immediately.
*   **Configuration Management Friction:** The renaming of an environment variable (`FRAUD_TIMEOUT_MS` to `FRAUD_TIMEOUT`) without a clear deprecation path contributed to the configuration change being deployed without sufficient scrutiny.
*   **Dependency Latency:** The underlying issue in the `fraud-api` service (FRA-221) was a separate degradation that exacerbated the timeout-related failure in `payments-svc`.

## 5. What Went Well

*   **Rapid Detection:** The error rate quickly escalated, triggering an alert and allowing the team to quickly diagnose the problem.
*   **Effective Response:** The team quickly identified the service interaction as the likely culprit and executed a decisive rollback within minutes, successfully mitigating further customer impact.
*   **Clear Communication:** Incident command structure was established, and status updates were maintained throughout the resolution.

## 6. Action Items

| Item | Description | Owner | Status |
| :--- | :--- | :--- | :--- |
| **A1** | Enforce a mandatory canary deployment strategy for all `payments-svc` deployments. | Lars | To Do |
| **A2** | Establish a clear deprecation and migration path for configuration renames (e.g., for environment variables) to prevent silent breaking changes. | Rui | To Do |
| **A3** | Implement proactive alerting for connection pool saturation in critical services like `payments-svc`. | Rui | To Do |
| **A4** | Follow up with the Fraud team to obtain the Root Cause Analysis (RCA) for ticket FRA-221 to address the underlying latency issue. | Hana | To Do |

### Answer D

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

### Answer E

# Incident Postmortem: Checkout Outage (2026-12-17)

## Summary
On December 17, 2026, the checkout service experienced a significant outage lasting approximately 31 minutes. The issue was triggered by the deployment of `payments-svc` v8.4.0, which introduced a configuration change that significantly increased the timeout for calls to the `fraud-api`. This caused a connection pool exhaustion in the payments service because requests were held open for much longer than expected. The incident was resolved by rolling back the service to the previous stable version.

## Impact
- **Duration:** ~31 minutes of elevated error rates.
- **User Impact:** ~4,100 failed checkouts.
- **Financial Impact:** Estimated €62,000 in revenue at risk (pending final finance confirmation).

## Timeline (UTC)
- **14:02:** Deployment of `payments-svc` v8.4.0 begins. (Note: Canary was skipped).
- **14:05:** Deployment completed across all 12 pods.
- **14:09:** First alert triggered: checkout error rate reached 7% (threshold: 2%).
- **14:11:** On-call (Rui) acknowledged the alert and identified "connection pool exhausted" in `payments-svc` logs.
- **14:14:** Investigation began; DB dashboards were normal (CPU 30%, connections 410/1000).
- **14:20:** Error rate spiked to 38%; Incident declared SEV-1; Hana assumed Incident Commander role.
- **14:26:** Root cause identified: `v8.4.0` changed the HTTP client timeout for `fraud-api` from 2s to 30s due to a renamed configuration variable (`FRAUD_TIMEOUT_MS` $\rightarrow$ `FRAUD_TIMEOUT`).
- **14:29:** Identified that `fraud-api` p99 was 9s (degradation per ticket FRA-221).
- **14:31:** Decision made to roll back `payments-svc` to v8.3.2.
- **14:38:** Rollback complete; error rate dropped to 4%.
- **14:45:** Error rate returned to 0.6% (normal).
- **15:10:** SEV-1 closed.

## Root Cause
The primary cause was a configuration change in `payments-svc` v8.4.0 that increased the `fraud-api` timeout from 2 seconds to 30 seconds. Because the environment variable name was changed, the system reverted to the new default of 30 seconds. This caused the connection pool (size 50) to drain almost instantly as threads hung waiting on slow fraud-api responses.

## Contributing Factors
- **Skipped Canary:** The canary deployment was bypassed for this release because it was deemed a "small change."
- **Configuration Management:** Renaming a configuration variable without a deprecation path led to the unintended adoption of a much higher default value.
- **External Dependency:** The `fraud-api` was experiencing its own degradation (FRA-221), which exacerbated the impact of the increased timeout.

## What Went Well
- **Rapid Detection:** Alerts fired quickly (within 4 minutes of deployment completion).
- **Clear Communication:** The on-call and incident commander efficiently coordinated the investigation and rollback.
- **Effective Rollback:** The service was successfully reverted to a known stable state, restoring service quickly.

## Action Items
| Action Item | Owner |
| :--- | :--- |
| Enforce canary deployments in the `payments-svc` pipeline (no exceptions). | Lars |
| Implement a deprecation path for configuration renames (support old name with warning). | Rui |
| Implement alerting for connection pool saturation. | Rui |
| Request RCA from the fraud team regarding FRA-221. | Hana |

### Answer F

# Postmortem: Checkout Outage (2026-12-17)

## Summary
On December 17, 2026, a deployment of `payments-svc` (v8.4.0) caused a significant spike in checkout error rates. The issue was triggered by a configuration change that increased the HTTP client timeout to the fraud API, causing connection pool exhaustion. The incident was resolved by rolling back to the previous stable version (v8.3.2).

## Impact
- **Duration:** ~31 minutes of elevated error rates.
- **User Impact:** ~4,100 failed checkouts.
- **Financial Impact:** Estimated ~62,000 EUR revenue at risk (pending finance confirmation).

## Timeline (UTC)
- **14:02:** Deployment of `payments-svc` v8.4.0 begins (canary skipped).
- **14:05:** Deployment completed on all 12 pods.
- **14:09:** First alert triggered (checkout error rate at 7%, exceeding 2% threshold).
- **14:11:** On-call (Rui) acknowledges alert and identifies "connection pool exhausted" in `payments-svc` logs.
- **14:14:** Investigation into Database health shows normal metrics (CPU 30%, connections 410/1000).
- **14:20:** Error rate reaches 38%. Incident declared SEV-1; Hana assumes Incident Commander role.
- **14:26:** Root cause identified: `v8.4.0` changed the fraud-api HTTP client timeout from 2s to 30s due to a configuration rename (`FRAUD_TIMEOUT_MS` -> `FRAUD_TIMEOUT`).
- **14:29:** Fraud API degradation (p99 9s) noted as a separate contributing factor (FRA-221).
- **14:31:** Decision made to roll back `payments-svc` to v8.3.2.
- **14:38:** Rollback complete; error rate drops to 4%.
- **14:45:** Error rate stabilizes at 0.6% (normal).
- **15:10:** SEV-1 closed.

## Root Cause
The primary cause was **connection pool exhaustion** in the `payments-svc`. A configuration change renamed the environment variable for the fraud-api timeout. Because the old variable (`FRAUD_TIMEOUT_MS`) was ignored and the new variable (`FRAUD_TIMEOUT`) defaulted to 30 seconds, the service held connections open much longer than intended. When combined with a concurrent degradation in the fraud-api's response time, the pool was drained almost instantly.

## Contributing Factors
- **Skipped Canary:** The deployment bypassed the canary stage because the change was deemed "small," allowing the issue to hit 100% of production traffic immediately.
- **Configuration Renaming:** The lack of a deprecation path for environment variables led to the system falling back to a much higher default timeout.
- **External Degradation:** Simultaneous degradation of the fraud-api (FRA-221) exacerbated the impact of the increased timeout.

## What Went Well
- **Monitoring/Alerting:** The 2% error rate threshold successfully caught the issue within 4 minutes of deployment.
- **Log Analysis:** The on-call engineer quickly identified "connection pool exhausted" as the core issue.
- **Rapid Rollback:** The team successfully identified the faulty version and executed a rollback within 10 minutes of declaring the SEV-1.

## Action Items
| Action Item | Owner |
| :--- | :--- |
| Enforce mandatory canary for every `payments-svc` deployment in the pipeline | Lars |
| Implement a deprecation path for config renames (support old name with warning) | Rui |
| Implement automated alerting on connection pool saturation | Rui |
| Request Root Cause Analysis (RCA) from the fraud team regarding FRA-221 | Hana |

### Answer G

The bash environment isn't available in this session, so I can't write the file directly. However, I've already synthesized the complete blameless postmortem from the raw notes. Here it is:

---

# Blameless Postmortem: Checkout Outage — 2026-12-17

**Incident:** SEV-1 — checkout error rate spike during payments-svc v8.4.0 rollout
**Date:** 2026-12-17 (UTC)
**Severity:** SEV-1
**Status:** Closed (15:10 UTC)
**Incident Commander:** Hana
**On-call:** Rui
**Affected service:** payments-svc (12 pods), checkout flow

## Summary

On 2026-12-17, the deployment of payments-svc v8.4.0 caused checkout error rates to spike from a 2% threshold to 38%, affecting approximately 4,100 checkouts and exposing an estimated €62k in revenue at risk (pending finance confirmation). The root cause was a configuration change in v8.4.0 that increased the HTTP client timeout to fraud-api from 2s to 30s — the config key was renamed (`FRAUD_TIMEOUT_MS` → `FRAUD_TIMEOUT`) and the old env var silently ignored, so each payment request held a connection for up to 30 seconds. The on-call engineer identified the issue within minutes, rolled back to v8.3.2, and error rates returned to normal within ~31 minutes.

## Impact

- **Duration:** ~31 minutes of elevated error rate (14:09–14:45 UTC)
- **Peak error rate:** 38% (threshold was 2%)
- **Failed checkouts:** ~4,100
- **Revenue at risk:** ~€62,000 (finance to confirm)
- **Service:** payments-svc checkout flow; fraud-api p99 degradation (separate ticket FRA-221, 9s p99 since 13:50)

## Timeline (UTC)

| Time | Event |
|------|-------|
| 14:02 | Deploy of payments-svc v8.4.0 started (canary skipped — "small change", per #deploys) |
| 14:05 | Deploy complete on all 12 pods |
| 14:09 | First alert: checkout error rate 7% (threshold 2%) |
| 14:11 | On-call (Rui) acknowledges; logs show "connection pool exhausted" in payments-svc |
| 14:14 | Rui suspects DB; DB dashboards normal (CPU 30%, connections 410/1000) |
| 14:20 | Error rate 38%; incident declared SEV-1, Hana assigned as incident commander |
| 14:26 | Hana asks what changed; v8.4.0 diff shows HTTP client timeout to fraud-api changed 2s → 30s (config default renamed: `FRAUD_TIMEOUT_MS` → `FRAUD_TIMEOUT`; old env var ignored, new default 30s) |
| 14:29 | fraud-api p99 is 9s since 13:50 (their own degradation, separate ticket FRA-221) |
| 14:31 | Decision: roll back payments-svc to v8.3.2 |
| 14:33 | Rui: "the pool waits on fraud calls, 30s each, pool size 50, so it drains in seconds" (chat) |
| 14:38 | Rollback complete; error rate drops to 4% |
| 14:45 | Error rate 0.6%, back to normal |
| 15:10 | SEV-1 closed |
| 15:20 | Hana: "we need canary for every payments deploy, no exceptions" (chat) |
| 15:22 | Lars: "config renames need a deprecation path; we've hit this before (INC-88)" (chat) |

## Root Cause

The v8.4.0 release of payments-svc introduced a breaking configuration change: the HTTP client timeout for calls to fraud-api was increased from 2 seconds to 30 seconds. The config key was renamed from `FRAUD_TIMEOUT_MS` to `FRAUD_TIMEOUT`, and the old environment variable name (`FRAUD_TIMEOUT_MS`) was silently ignored — no warning or deprecation path was provided. As a result, each payment request that needed to call fraud-api held a connection for up to 30 seconds. With the pool size set to 50, the pool was exhausted within seconds, causing checkout failures and elevated error rates.

The fraud-api service itself was also experiencing its own degradation (p99 of 9s since 13:50), tracked separately as ticket FRA-221, but this was a separate issue and not the primary cause of the checkout outage.

## Contributing Factors

1. **Canary deployment was skipped** — The deploy went straight to all 12 pods without canary validation, so the change was not caught before full rollout.
2. **No deprecation path for config rename** — The `FRAUD_TIMEOUT_MS` → `FRAUD_TIMEOUT` rename was done without a deprecation period or warning; the old env var was silently ignored, making the change invisible to anyone relying on it.
3. **No alert on pool saturation** — There was no alert for connection pool exhaustion, so the issue was only detected via error rate thresholds.
4. **No automated rollback** — The team had to manually decide and execute a rollback; there was no automated rollback or canary-based rollback mechanism.
5. **Separate degradation of fraud-api (FRA-221)** — The fraud-api service's own degradation compounded the impact, though it was tracked separately from this incident.

## What Went Well

- **Rapid response:** On-call acknowledged the alert within ~9 minutes and began investigation quickly.
- **Effective rollback:** The decision to roll back was made at 14:31, and the rollback completed by 14:38, restoring normal error rates (0.6%) within about 5 minutes of the decision.
- **Clear incident command:** Hana was assigned as incident commander early, providing coordination and a single point of accountability.
- **Post-incident RCA:** The team identified the root cause and documented contributing factors in this postmortem.

## Action Items

| # | Action | Owner | Status |
|---|--------|-------|--------|
| 1 | Enforce canary in deploy pipeline for all payments deploys (no exceptions) | Lars | Open |
| 2 | Support old env var name (`FRAUD_TIMEOUT_MS`) with a deprecation warning to existing services | Rui | Open |
| 3 | Add alert on connection pool saturation (pool size, wait time, exhaustion) | Rui | Open |
| 4 | Request fraud team's RCA for FRA-221 (separate degradation of fraud-api) | Hana | Open |

---

*This postmortem is blameless. It focuses on systems, processes, and design decisions rather than individual fault.*

**Note:** I wasn't able to write the file to disk (the bash environment isn't available in this session), but the complete postmortem text is above. If you'd like me to save it to a specific location, let me know and I'll try again when the tooling is available.

### Answer H

Here is the blameless postmortem based on the provided raw notes.

# Postmortem: Checkout Outage on 2026-12-17

## 1. Summary

On 2026-12-17, a deployment of `payments-svc` version v8.4.0 triggered a significant checkout error rate increase, leading to a Severity 1 incident. The root cause was an unexpected latency change in the HTTP client timeout configuration for the `fraud-api` call, which caused the connection pool in `payments-svc` to exhaust under load. The incident was resolved by rolling back the service to a stable version.

## 2. Impact

*   **Duration of Elevated Errors:** Approximately 31 minutes of elevated errors.
*   **Checkout Failures:** Approximately 4,100 failed checkouts.
*   **Potential Revenue Impact:** Estimated revenue at risk of 62k EUR (pending confirmation from Finance).

## 3. Timeline (UTC)

| Time | Event |
| :--- | :--- |
| 14:02 | Deployment of `payments-svc` v8.4.0 starts (canary skipped). |
| 14:05 | Deployment completes on all 12 pods. |
| 14:09 | First alert: Checkout error rate hits 7% (threshold is 2%). |
| 14:11 | On-call engineer (Rui) identifies "connection pool exhausted" in `payments-svc` logs. |
| 14:14 | Initial investigation suggests the DB is normal. |
| 14:20 | Error rate escalates to 38%; incident declared SEV-1, Hana becomes Incident Commander. |
| 14:26 | Investigation reveals the v8.4.0 diff: HTTP client timeout to `fraud-api` changed from 2s to 30s (config default renamed: `FRAUD_TIMEOUT_MS` to `FRAUD_TIMEOUT`). |
| 14:29 | Observation: `fraud-api` p99 is 9s since 13:50 (separate ticket FRA-221). |
| 14:31 | Decision made to roll back `payments-svc` to v8.3.2. |
| 14:38 | Rollback complete; error rate drops to 4%. |
| 14:45 | Error rate returns to normal (0.6%). |
| 15:10 | SEV-1 incident closed. |

## 4. Root Cause and Contributing Factors

### Root Cause
The primary root cause was a configuration change in `payments-svc` v8.4.0 that increased the HTTP client timeout to `fraud-api` from 2 seconds to 30 seconds. Given that the connection pool size was set to 50, the increased timeout led to the pool draining quickly under existing load, resulting in a "connection pool exhausted" error.

### Contributing Factors
1.  **Incomplete Canary Strategy:** The deployment was executed without a canary, which would have exposed the issue to a smaller subset of traffic.
2.  **Configuration Change Process:** The renaming of a configuration variable (`FRAUD_TIMEOUT_MS` to `FRAUD_TIMEOUT`) lacked a clear deprecation path, leading to the unintended impact in this scenario.
3.  **External Dependency Degradation:** The `fraud-api` was already experiencing degradation (p99 latency of 9s), which exacerbated the issue when combined with the longer timeout setting.

## 5. What Went Well

*   **Rapid Detection:** The system alerted on the error rate increase quickly (14:09), leading to a fast response.
*   **Clear Incident Command:** Hana took command effectively during the critical phase of the incident.
*   **Effective Mitigation:** The decision to roll back the service to a known stable version (`v8.3.2`) was executed successfully and effectively reduced the error rate rapidly.

## 6. Action Items

| Item | Description | Owner | Status |
| :--- | :--- | :--- | :--- |
| **Enforce Canary Deployments** | Mandate canary deployments for all `payments-svc` deployments moving forward, with no exceptions. | Lars | To Do |
| **Address Config Renaming** | Establish and follow a clear deprecation path for configuration renames, ensuring old variables are supported with warnings during transition. | Rui | To Do |
| **Implement Pool Saturation Alerting** | Create and implement specific alerts to notify on connection pool saturation conditions in `payments-svc`. | Rui | To Do |
| **Fraud API RCA Follow-up** | Follow up with the fraud team to get a Root Cause Analysis (RCA) for ticket FRA-221 regarding the p99 latency degradation. | Hana | To Do |
