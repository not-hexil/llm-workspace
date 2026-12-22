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

### Action Items
- **Aiko**: Migration script review and merge, December 23
- **Dev**: Add a proper readiness check for the Kafka container, December 29
- **Sam**: Update the PagerDuty schedule, today
- **Jonas**: Prototype streaming exports, January 9

### Decisions Made
- Release 3.2 is feature-complete.
- Aiko owns the billing migration.
- Blanket retries will not be used to hide flakiness; a readiness check will be implemented instead.
- Sam and Jonas agreed to a swap: Jonas will take the January 5–11 week, and Sam will take the February 2 week.
- Northwind's CSV exports will be streamed instead of built in memory; a temporary row limit bump was rejected as it would worsen timeouts.
- Aiko is no longer responsible for writing the release blog post; Marketing is handling it.

### Answer B

**Action Items:**

*   **Owner:** Aiko, **Task:** Review and merge the billing migration script, **Due Date:** Wednesday the 23rd.
*   **Owner:** Dev, **Task:** Add a proper readiness check for the Kafka container, **Due Date:** Tuesday the 29th.
*   **Owner:** Jonas, **Task:** Prototype streaming exports for Northwind, **Due Date:** January 9th.
*   **Owner:** Maria (eng manager), **Task:** Send Northwind an update with the streaming export date, **Due Date:** Tomorrow.
*   **Owner:** Sam, **Task:** Update the PagerDuty schedule, **Due Date:** Today.

**Decisions Made:**

*   The release 3.2 is feature-complete, with the only blocker being the migration script for the billing tables.
*   Blanket retries for the flaky CI job will not be implemented; a proper readiness check for the Kafka container will be added instead.
*   The on-call rotation for January 5th is swapped: Jonas takes it (Jan 5-11), and Sam takes Jonas's February 2nd week.
*   The action item for Aiko to write the release blog post was dropped, as marketing is writing it now.
*   The suggestion to give Northwind a temporary row limit bump was rejected because it would make the timeouts worse.

### Answer C

Here's the extraction from the transcript:

## Action Items (owner, task, due date)

1. **Aiko** — Review and merge the billing migration script (the only blocker for the 3.2 release) — **Due: December 23, 2026**
2. **Dev** — Add a proper readiness check for the Kafka container (to replace blanket retries) — **Due: Tuesday, December 29, 2026**
3. **Sam** — Update the PagerDuty schedule so it isn't forgotten — **Due: Today (December 19, 2026)**
4. **Jonas** — Prototype streaming exports for Northwind's CSV (not before the release) — **Due: January 9, 2027**
5. **Aiko** — Send Northwind an update about the streaming export prototype date — **Due: Tomorrow (December 20, 2026)**

## Decisions Made

1. **No blanket retries for flaky CI jobs** — Maria agreed with Dev that hiding flakiness with blanket retries is not acceptable; the team will use proper readiness checks instead.
2. **On-call swap confirmed** — Sam swaps the January 5 week with Jonas; Jonas takes January 5–11 and Sam takes February 2.
3. **No temporary row limit bump for Northwind** — Maria rejected the proposal (streaming exports is the fix, and a row limit bump would make timeouts worse).
4. **Next meeting: Monday, December 28.**
5. **Release blog post** — Marketing is writing it; Aiko's action item to write it was dropped.

*(Excluded as chit-chat or rejected proposals: repeated "I think we covered that last week," the blanket retry idea itself, the row-limit bump proposal, and the coffee break suggestions.)*

### Answer D

**Action Items:**

*   **Owner:** Aiko, **Task:** Review and merge the billing migration script, **Due Date:** Wednesday the 23rd.
*   **Owner:** Dev, **Task:** Add a proper readiness check for the Kafka container, **Due Date:** Tuesday the 29th.
*   **Owner:** Jonas, **Task:** Prototype streaming exports, **Due Date:** January 9th.
*   **Owner:** Maria (eng manager), **Task:** Send Northwind an update with the streaming export date by tomorrow.

**Decisions Made:**

*   Aiko owns the billing migration, due December 23.
*   Dev will add the readiness check for the Kafka container by Tuesday the 29th.
*   Jonas will prototype streaming exports by January 9th.
*   The action item for Aiko to write the release blog post was dropped because Marketing is writing it now.
*   No temporary row limit bump for Northwind exports will be done, as it would make timeouts worse.

### Answer E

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

### Answer F

I've reviewed the transcript and extracted the substantive items. Here's the breakdown:

## Action Items (owner, task, due date)

1. **Aiko** — Review and merge the migration script for the billing tables — **Due: December 23**
2. **Dev** — Add a readiness check for the Kafka container (to address flaky CI) — **Due: Tuesday, December 29**
3. **Sam** — Update the PagerDuty schedule so it isn't forgotten — **Due: today (December 19)**
4. **Jonas** — Prototype streaming exports for Northwind's CSV exports — **Due: January 9**
5. **Aiko** — Send Northwind an update with the prototype date — **Due: December 20 (by tomorrow)**

## Decisions Made

1. **3.2 release is feature-complete** (Jonas).
2. **The only blocker for the release is the migration script for the billing tables** (Maria/Aiko).
3. **No blanket retries on flaky CI** — Dev will implement a proper readiness check for the Kafka container instead (agreed by Maria and Jonas).
4. **Aiko owns the billing migration, due December 23.**
5. **On-call rotation swap:** Sam takes January 5–11, Jonas takes February 2 week (confirmed by both).
6. **Northwind escalation:** exports time out above 50,000 rows; Aiko will send Northwind an update with the prototype date by tomorrow.
7. **Release blog post action item dropped** — Marketing is writing it now, so Aiko's task was removed from the action items.

Items excluded: all chit-chat (screen-sharing confirmations, "I was on mute," coffee break jokes), and the proposed but rejected temporary row-limit bump for Northwind ("Let's not do that").

### Answer G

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

### Answer H

### Action Items
*   **Aiko:** Migration script reviewed and merged, December 23
*   **Dev:** Add a proper readiness check for the Kafka container, December 29
*   **Sam:** Update the PagerDuty schedule, Today
*   **Jonas:** Prototype streaming exports, January 9

### Decisions
*   **Release 3.2:** Feature-complete; migration script is the only blocker.
*   **CI Flakiness:** Rejected blanket retries; will use a readiness check for the Kafka container instead.
*   **On-call Rotation:** Sam and Jonas swapped weeks (Jonas takes Jan 5–11, Sam takes Feb 2 week).
*   **Northwind Escalation:** Will implement streaming CSV exports; rejected a temporary row limit bump as it would worsen timeouts.
*   **Release Blog Post:** Action item for Aiko cancelled as Marketing is now writing it.
