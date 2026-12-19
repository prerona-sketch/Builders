# Person 1 - Core Solver (solver.py)

## Run
    pip install ortools
    python make_sample_input.py                      # writes sample_input.json (30 events, 10 venues, 50 volunteers)
    python solver.py sample_input.json -o sample_output.json
    python -m unittest -v test_solver                # 41 tests, about 30 s

## What it does
1. **Pre-filter** (`build_candidates`): removes only invalid (event, venue, start, speaker) tuples and records why
   (`CAPACITY_EXCEEDED: 120 < 200`, `FACILITY_MISSING`, `VENUE_CLOSED from unit N`, `SPEAKER_UNAVAILABLE`,
   `DAY_BOUNDARY`, `STAFFING_SHORT`, `BUDGET_EXCEEDED`). Events are never dropped here.
2. **CP-SAT**: Stage 1 max events, Stage 2 max priority, Stage 3 min cost. Each optimum is locked before the next stage.
   Volunteers are assigned inside the model (exact role counts, skills, shifts, 8 h cap, no double booking).
3. **History freezing**: events with previous start <= tau keep venue, slot, speaker, volunteers and cost; they only
   reserve resources. Events cancelled earlier stay cancelled. Intervals are half-open [start, end).
4. **Default stability tie-break** (runs last): unaffected events stay where they were.

## Contract
Input: see `sample_input.json` (events, venues, volunteers, speakers, budget, updates).
Update types: `speaker_cancellation`, `venue_closure`, `sponsor_withdrawal` (`budget_reduction_pct` | `new_budget` | `amount`).
Output: `{"versions": [V0..Vn]}`; each version has `assignments` (all events, with status completed/scheduled/moved/cancelled,
venue, start, end, speaker, volunteers with roles, cost, moved_from, reasons, rejected_options), `summary`
(total_spend, remaining_funds, unassigned_volunteers, events_running, events_completed, events_cancelled), and `solver` info.
These key names are OUR contract; rename them in one place if the organisers publish an official schema.

## For Person 2 (stages 4 and 5, validate.py)
`solve_version(..., params={"extra_stages": [fn]})`: `fn(ctx)` returns `(name, "min"|"max", expr)` and runs after Stage 3.
Use `ctx["u"]` (volunteer role vars) for workload balancing. Set `"default_stability": False` if you supply your own Stage 5.

## Assumptions
- Budget is the festival total (`budget_mode: total`): money spent on frozen events counts against it.
  Use `remaining_for_upcoming` if the organisers mean the cut budget is only for future events.
- Cancelled events cost nothing. Contingency is `cost_params.contingency_rate`.
- Speaker substitution uses `speaker_options` listed on the event.
- Speed: V0 takes about 14 s on a 1-core sandbox; later versions take 2-6 s. More cores help (CP-SAT runs 8 workers).
