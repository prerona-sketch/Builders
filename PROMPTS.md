# PROMPTS.md: how we used AI

> Draft. The Person 2 entries describe the real iterations (paraphrased). Persons 1 and 3: add your own
> prompts in the same format. Replace paraphrases with the exact text from your chat history if you can.

## Ground rule

AI helped us plan, review and write code and tests. **It never decides a schedule.** Every assignment comes
from the deterministic CP-SAT solver (with a greedy fallback), and every plan is re-checked by `validate.py`
before it is returned. Change-log reasons are generated from solver reason codes, not by a language model.

## How to read each entry

**Prompt** (what we asked) -> **What the AI gave** -> **What we checked or changed** -> **Outcome**

---

## Person 2: schema, validator, API contract, tests

### 1. Understand the problem and our part
- **Prompt:** Explain the Crisis Manager problem statement in plain terms, and what the validator person must build.
- **AI gave:** A plain-language breakdown (feasible plan, ordered updates, frozen history, count-only-valid, explain changes) and a list of validator checks.
- **We checked:** Each check against the problem statement wording ("count an event only if all its requirements are met").
- **Outcome:** The list of nine check groups (time, events, venues, speakers, volunteers, money, updates, history, change log), each tagged with its source.

### 2. Review a teammate's plan against our own
- **Prompt:** Compare the team plan with our proposal and list mistakes and parts that are too hard for 48 hours.
- **AI gave:** Inconsistencies (the demo example contradicted itself), the objective order (priority-weighted completions first, stability before cost), the validator must only check and never repair, and parts to drop (roles, skills, facilities, SQLite).
- **We checked:** Each point against the problem statement before accepting it.
- **Outcome:** In-memory Pydantic models plus JSON instead of an 11-table database, and the solver objective order changed.

### 3. Schema edge cases, one decision at a time
- **Prompt:** For each edge case, which behaviour is right? (empty `speakers` list, empty `available_slots`, `preferred_slot=None`, events crossing a day, NaN money, whitespace in IDs, irrelevant update fields, change-log rows for unknown events, `now` range.)
- **AI gave:** A recommendation with a reason and a code snippet for each.
- **We checked:** Each decision against the problem statement and ran bad inputs through the schema to see them rejected.
- **Outcome:** The rules table in `README.md` (frozen means `slot <= now`, same-day events, empty-list meanings, cancelled events stay in the output).

### 4. Validator design
- **Prompt:** Write the validator checks group by group, with the keywords taken from `schemas.py` and the source of every rule.
- **AI gave:** `check_time`, `check_events`, `check_venues`, `check_speakers`, `check_volunteers`, `check_money`, `check_updates`, `check_history`, `check_change_log`.
- **We checked:** Ran the validator on valid files (all pass) and on files with one deliberately broken rule.
- **Outcome:** `validate.py` and `test_validate.py` (one broken copy per rule).

### 5. Integration review of the final project
- **Prompt:** Check the final zip against the hackathon statement, requirement by requirement.
- **AI gave:** A run of the full V1 to V4 demo plus findings: unassigned volunteers were 0 in every version, no impact summary per update, `output/` used an old format, and the schema rejected a valid request that listed a closed room.
- **We checked:** Reproduced each finding before fixing it, then re-ran all tests.
- **Outcome:** Unassigned volunteers now mean "no upcoming duty" (0, 4, 5, 13 across the versions), an `impact` summary on every update, regenerated `output/`, and the two over-strict schema checks removed.

---

## Person 1: solver, fallback, adapter

*Model formulation, pre-filter rejection reasons, history freezing, stage ordering and stress tests.*

|#|Prompt|What the AI gave|What we checked or changed|Outcome|
|---|---|---|---|---|
|1|Does this project meet every requirement, and how many points would it get?|Reviewed 97 tests and the V1–V4 demo, identified possible gaps and estimated project readiness.|Re-ran tests and demos. Corrected two incorrectly identified gaps and found the actual missing backup-speaker support in the schema, adapter and validator.|Identified a genuine missing feature.|
|2|Is there anything you can fix? Do it.|Added optional backup-speaker support, a `SPEAKER_SUBSTITUTED` reason and corresponding tests.|Fixed unnecessary backup selection, restricted backup candidates to unavailable-speaker windows and updated validator tests.|Speaker cancellation no longer loses events (27 → 30 running). 101 tests passed with zero validator errors.|
|3|How do we increase completed events?|Identified budget-related cancellations and inconsistent priority conventions.|Tested an alternative budget interpretation without changing project files. Kept the original budget meaning and documented the assumption.|Priority convention fixed and documented.|
|4|Do all the small possible changes and increase marks.|Suggested stricter priority weighting, timeout improvements and unused-volunteer reporting.|Tested the trade-off (25 vs 26 completed events), guarded timeout handling and retained the changes that were justified.|Improved priority handling and timeout safety. 101 tests passed.|
|5|Compare all three versions and be honest.|Re-scored all three versions using corrected scoring.|Compared completed events, critical events, spending and idle volunteers instead of relying only on proxy scores.|Corrected the reported improvement to approximately 2 points instead of the inflated 6-point figure.|

---

## Person 3: UI, change log, deployment

*UI layout, custom-case interaction, change-log wording, impact display and deployment steps.*

|#|Prompt|What the AI gave|What we checked or changed|Outcome|
|---|---|---|---|---|
|1|Judges run cases through the deployed app. Is our project ready?|Identified that the original page only replayed the demo and the README lacked input/output documentation. Added `/case.html` for custom JSON input, optimization, schedule, change log and validation.|Smoke-tested the page and API locally and added a test confirming that the page is served.|Judges can submit their own scenarios through the custom-case interface. Live verification pending.|
|2|Help deploy the FastAPI project on Render.|Suggested deployment configuration and startup command.|Connected GitHub to Render. Fixed the initial Python 3.14 dependency issue by specifying Python 3.12.7 in `.python-version`.|Successfully deployed the application on Render.|
|3|How should we verify the deployed application?|Suggested checking the live root page and API documentation.|Checked Render deployment logs and HTTP responses. The root endpoint returned HTTP 200 and application startup completed.|Render service is live. Custom-case page still needs live verification.|

---

## What we did not delegate to AI

- The final choice of every rule in the README rules table.
- Verifying that each counted event satisfies every constraint (done by `validate.py`).
- Running the tests and reading the results.
