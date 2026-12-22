# Raw notes: checkout outage 2026-12-17 (times UTC)

- 14:02 deploy of payments-svc v8.4.0 starts (canary skipped: "small change", per #deploys)
- 14:05 deploy done on all 12 pods
- 14:09 first alert: checkout error rate 7% (threshold 2%)
- 14:11 on-call (Rui) acks, sees "connection pool exhausted" in payments-svc logs
- 14:14 Rui suspects DB; DB dashboards normal (CPU 30%, connections 410/1000)
- 14:20 error rate 38%; incident declared SEV-1, Hana is incident commander
- 14:26 Hana asks what changed; v8.4.0 diff shows HTTP client timeout to fraud-api changed 2s -> 30s (config default renamed: FRAUD_TIMEOUT_MS -> FRAUD_TIMEOUT; old env var ignored, new default 30s)
- 14:29 fraud-api p99 is 9s since 13:50 (their own degradation, separate ticket FRA-221)
- 14:31 decision: roll back payments-svc to v8.3.2
- 14:38 rollback complete; error rate falls to 4%
- 14:45 error rate 0.6%, back to normal
- 15:10 SEV-1 closed
- Impact: ~31 min of elevated errors, ~4,100 failed checkouts, est. revenue at risk 62k EUR (finance to confirm)
- Chat 14:33 Rui: "the pool waits on fraud calls, 30s each, pool size 50, so it drains in seconds"
- Chat 15:20 Hana: "we need canary for every payments deploy, no exceptions"
- Chat 15:22 Lars: "config renames need a deprecation path; we've hit this before (INC-88)"
- Follow-ups mentioned: enforce canary in deploy pipeline (owner: Lars), support old env var name with warning (owner: Rui), alert on pool saturation (owner: Rui), ask fraud team for RCA of FRA-221 (owner: Hana)
