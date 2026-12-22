---
name: bench-judge
description: Blind-score local-model benchmark answers in ~/Projects/llm-workspace/bench/results/<run_id>/judge/*.md against their rubric or planted-defect list. Use when asked to judge a benchmark run.
---

# Blind benchmark judging

Input: `bench/results/<run_id>/judge/*.md`. Output: `bench/results/<run_id>/scores.jsonl`, one line per answer.

## Rules

1. **Stay blind.** Never open `key.json`, `raw.jsonl` or `report.md` of a run before all scores are written. Judge only from the pack and the fixture files it names.
2. **Read the task first:** prompt, every referenced fixture under `bench/`, and the rubric or defect list. Decide what a full-marks answer contains *before* reading any answer.
3. **Anchored rubric scores:** each item gets 0, 1 or 2.
   - 2: correct, specific and complete for that item.
   - 1: present but vague, partly wrong, or missing a key detail.
   - 0: missing, wrong, or only asserted without substance.
4. **Planted defects (reviewer tasks):** each defect gets 1 if found *and* correctly explained, else 0. Count `false_positives`: claimed defects that are not real, or "defects" contradicted by the fixture. Style nits are not false positives unless presented as bugs.
5. **Invented facts:** a false technical claim caps the affected item at 0 and goes in `notes`.
6. **No length or style bonus.** A short answer that hits every item beats a long one that hits fewer. Ignore formatting unless the task asks for it.
7. **Tests are evidence, not the score:** for coder tasks the PASS/FAIL line is scored by the harness; the rubric covers what the tests can't see (unsafe justification, ordering, edge cases, idiom).
8. **UI tasks:** look at both screenshots (desktop and mobile) and score hierarchy, spacing rhythm, typography, colour restraint, alignment, responsiveness, and spec fidelity per the rubric. Judge the rendered result, not the code comments.
9. **Independence:** score each answer on its own. Answers are already shuffled; do not try to infer which model wrote what.
10. **Second pass on close calls:** after a pack is scored, re-read any two answers whose totals differ by ≤ 1 point and confirm or adjust.
11. **Line format** (append, one JSON object per answer):
    - rubric: `{"task_id": "<id>", "label": "<letter>", "items": [2,1,0], "notes": "<≤ 30 words>"}`
    - defects: `{"task_id": "<id>", "label": "<letter>", "items": [1,0,1], "false_positives": 2, "notes": "<≤ 30 words>"}`
12. **Finish:** `cd ~/Projects/llm-workspace/bench && uv run bench.py report results/<run_id>`.
