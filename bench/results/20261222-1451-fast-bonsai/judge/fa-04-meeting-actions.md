# Task fa-04-meeting-actions

## Prompt

Extract the action items from this meeting transcript as a list: owner, task, due date. Then list any
decisions made. Leave out chit-chat and anything that was proposed but rejected or cancelled.

Files given to the model (read them under bench/): fixtures/fast/transcript.md

## Rubric (score each item 0 = missing/wrong, 1 = partial/vague, 2 = fully correct and specific)

1. Aiko: billing migration script reviewed and merged by Wed Dec 23
2. Dev: Kafka container readiness check in CI by Tue Dec 29
3. Sam: update the PagerDuty on-call schedule today (relative or absolute date both fine) (swap: Jonas takes Jan 5–11, Sam takes Feb 2 week)
4. Jonas: prototype streaming CSV exports by Jan 9; Maria: send Northwind an update by tomorrow
5. Decisions include: no blanket CI retries; no temporary row-limit bump for Northwind
6. Excludes the cancelled release blog post item and the rejected retry/limit proposals; no invented items

## Answers

### Answer A

## Action items

| Owner | Task | Due date |
|-------|------|----------|
| Aiko | Review and merge the billing tables migration script (only blocker for release 3.2) | Wed, Dec 23 |
| Dev | Add a proper readiness check for the Kafka container (root cause of ~1-in-6 CI failures) | Tue, Dec 29 |
| Sam | Update the PagerDuty schedule for the on-call swap (Jonas → Jan 5–11, Sam → Feb 2 week) | Today, Dec 19 |
| Jonas | Prototype streaming CSV exports for Northwind (not before the release) | Jan 9 |
| Maria | Send Northwind an update with the Jan 9 streaming-exports date | Tomorrow, Dec 20 |

## Decisions

- **No blanket retries** for flaky CI — Maria rejected retrying the whole job three times; a proper Kafka readiness check will be used instead.
- **No temporary row-limit bump for Northwind** — Maria rejected Dev's proposal as it would make the timeouts worse.
- **Aiko's release blog post action item dropped** — Marketing is writing it now.
- **On-call swap confirmed** — Jonas takes Jan 5–11, Sam takes his Feb 2 week; no objections raised.

*(Note: next sync scheduled for Monday, Dec 28.)*

### Answer B

## Action items

| Owner | Task | Due date |
|-------|------|----------|
| Aiko | Review and merge the billing tables migration script (release 3.2 blocker) | Wednesday, Dec 23 |
| Dev | Add a proper readiness check for the Kafka container (fix flaky CI) | Tuesday, Dec 29 |
| Sam | Update the PagerDuty schedule for the on-call swap | Today (Dec 19) |
| Jonas | Prototype streaming exports for Northwind (CSV streamed instead of built in memory) | Jan 9 |
| Maria | Send Northwind an update with the Jan 9 date | Tomorrow (Dec 20) |

## Decisions made

- **No blanket retries** for the flaky CI integration suite (one failure in six is attributed to slow Kafka container startup); root cause will be addressed with a readiness check instead.
- **No temporary row-limit bump** for Northwind — it would make the 50,000-row export timeouts worse.
- **On-call swap approved:** Jonas takes the Jan 5–11 week; Sam takes Jonas's Feb 2 week.
- **Release blog post:** marketing is writing it now, so Aiko's action item is dropped.

Excluded as chit-chat: mute/audibility/screen-sharing remarks, "let me share my screen," coffee break offers, repeated filler lines, and the "covered that last week" digressions.
