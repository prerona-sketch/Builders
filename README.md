# ResilientFest – Festival Crisis Manager

## 1. Project Overview

ResilientFest is a festival scheduling and crisis-management system. It creates an event schedule subject to venue, speaker, volunteer, staffing, time and budget constraints, then adapts the schedule when disruptions occur.

The project demonstrates constraint-based optimization using Google OR-Tools CP-SAT, a greedy fallback, independent schedule validation, a FastAPI backend and a frontend crisis simulator.

The demonstration dataset is synthetic. It is used to exercise the system and does not represent verified real-world festival data.

## 2. Demonstration Scenario

The synthetic festival contains:

- 5,000 attendees as the overall festival scenario assumption.
- 30 events.
- 10 venues.
- 50 volunteers.
- 3 days, with 8 time slots per day.
- Initial festival budget: INR 5,00,000.

The demonstration processes three disruptions in order:

1. Speaker S3 cancels.
2. Venues V05 and V03 close.
3. Sponsor withdrawal reduces the budget to INR 3,50,000.

The system generates four schedule versions:

| Version | Description |
|---|---|
| V1 | Initial festival schedule |
| V2 | Schedule after speaker cancellation |
| V3 | Schedule after venue closures |
| V4 | Schedule after budget reduction |

Each new version uses the previous schedule as its starting point, preserving completed or frozen events and recording changes.

## 3. Architecture

The project uses the following components:

| File | Responsibility |
|---|---|
| `schemas.py` | Pydantic v2 request and response models |
| `solver.py` | CP-SAT optimization model and scheduling constraints |
| `adapter.py` | Converts API data into solver inputs and coordinates optimization |
| `fallback.py` | Greedy fallback scheduler |
| `validate.py` | Independent schedule and resource validation |
| `scoring.py` | Calculates the five evaluation-category proxy scores |
| `demo_data.py` | Generates the synthetic festival and disruption data |
| `demo_runner.py` | Runs the four-version demonstration |
| `main.py` | FastAPI application and API endpoints |
| `static/index.html` | Frontend interface (served by `main.py`) |
| `test_solver.py` | Solver, constraints, history and disruption tests |
| `test_api.py` | API and integration tests |
| `test_scoring.py` | Scoring tests |
| `test_schemas.py` | Schema tests |
| `test_validate.py` | Validator tests: valid versions pass, one broken copy per rule fails its own check |
| `gen_outputs.py` | Regenerates `output/V1-V4` (official format) from the demo festival |

### Optimization workflow

1. Validate and parse the request using Pydantic.
2. Generate feasible event-placement candidates.
3. Remove candidates violating hard constraints.
4. Run CP-SAT lexicographic optimization.
5. Independently validate the generated schedule.
6. Use the greedy fallback if the CP-SAT result is unavailable or fails validation.
7. Validate the fallback result.
8. Return the schedule and solver metadata.

## 4. Optimization Method

### CP-SAT

Google OR-Tools CP-SAT is the primary optimization engine.

The requirements-compliant lexicographic objective order is:

1. **Priority-weighted completion:** maximize the priority-weighted value of scheduled events.
2. **Stability:** minimize unnecessary changes to the previous schedule.
3. **Cost:** minimize total scheduling cost.
4. **Workload balancing:** apply the additional volunteer workload-balancing objective.

The objectives are optimized sequentially. Each completed stage is locked before proceeding to the next stage.

The objective order is configured in `adapter.py` and is also the default in `solver.py`.

### Greedy fallback

If CP-SAT cannot produce a usable validated result, the system attempts a greedy fallback.

The fallback considers event priority, schedule stability, candidate availability and cost while respecting hard scheduling constraints.

It is feasibility-oriented and does not guarantee the same optimization quality as CP-SAT.

### Independent validation

The validation module independently checks the returned schedule.

Checks include:

- Venue capacity and availability.
- Venue and speaker conflicts.
- Volunteer availability and overlapping assignments.
- Volunteer maximum-hour limits.
- Required staffing and role constraints.
- Budget and event-cost reconciliation.
- Frozen event history.
- Change-log consistency.

The system does not rely solely on the optimizer's own result to declare a schedule valid.

## 5. Scheduling Constraints and Assumptions

The system models the following constraints:

- Events must fit within the festival time horizon.
- Events cannot cross a day boundary.
- Venues must have sufficient capacity and required facilities.
- Venues cannot host overlapping events.
- Speakers cannot be assigned to overlapping events.
- Volunteers must be available and cannot be double-booked.
- Volunteer hour limits must be respected.
- Required staffing and role skills must be satisfied when provided.
- The schedule must respect the available budget.
- Completed or frozen events must not be unnecessarily reoptimized.

### Rules the whole team follows

| Rule | Definition |
|---|---|
| Frozen events | An event with `slot <= now` is frozen. Its room, volunteers and cost never change. |
| Same-day events | An event must finish on the day it starts (`slot // 8 == (slot + duration - 1) // 8`). |
| Event cost | room cost per slot x duration + base cost + INR 200 x volunteers x duration. |
| Unassigned volunteers | Volunteers with **no SCHEDULED (upcoming) event** in this version. Work on completed events does not count as current duty, so the number grows as the festival progresses. |
| Priority | Priority 1 is the most critical and 4 the least. The solver, fallback and scoring all weight an event by `5 - priority`. |
| Backup speakers | Optional `backup_speakers` on an event lists qualified substitutes. A backup is used only where the booked speaker is unavailable (for example after a cancellation). The event then carries a `speaker` field, and the change log records a `SPEAKER_SUBSTITUTED` entry. Without backups, an affected event moves to another slot or is cancelled. |
| Empty lists | `speakers=[]` means speaker information is optional. `available_slots=[]` means a volunteer is never available. |
| Cancelled events | Stay in `events` with status `CANCELLED` and no slot, venue, cost or volunteers. |
| Impact of an update | Every version after the baseline carries an `impact` object (moved, cancelled, spend before and after, events running, unassigned volunteers) plus a one-line `summary`, shown in the UI above the change log. |

### Synthetic data limitations

The demonstration dataset is generated by `demo_data.py`. Its values are assumptions, not verified festival records.

The demo does not populate every optional advanced input field, such as venue facilities, volunteer skills and event-specific role requirements. These fields are supported by the schemas and scheduling implementation and are exercised by dedicated tests.

### Budget and cost

The demonstration starts with INR 5,00,000 and applies the sponsor withdrawal to reduce the festival budget to INR 3,50,000.

The implementation uses:

- Venue rental cost multiplied by event duration.
- Event base cost.
- Volunteer cost of INR 200 per volunteer per time slot.

The budget interpretation is controlled by `budget_is_remaining` in the request:

- `false` (used by the demo): the budget is the festival total. Money already spent on completed events counts against it, so the INR 3,50,000 cap applies to total spend.
- `true`: the budget is the money still available for upcoming events. Usable budget is the budget plus what completed events already cost.

## 6. Scoring Methodology

The project implements five scoring categories with the following weights:

| Category | Weight |
|---|---:|
| Completion | 30 |
| Budget efficiency | 20 |
| Resource allocation | 20 |
| Adaptation | 20 |
| Consistency | 10 |
| **Total** | **100** |

The exact formulas were not specified in the supplied requirements. Therefore, the formulas implemented in `scoring.py` are transparent team-defined proxy formulas, not official hackathon scoring formulas.

### Completion – 30 points

Uses priority-weighted completion:

Completed event priority value divided by total input event priority value.

The raw number of completed events is also reported separately.

### Budget efficiency – 20 points

Compares the implementation's reference cost against actual completed-event costs.

The reference cost is based on a calculated feasible venue, event base cost and minimum staffing cost. It is an implementation-defined benchmark, not a verified market-price estimate.

### Resource allocation – 20 points

Combines:

- Staffing coverage.
- Volunteer workload balance.

### Adaptation – 20 points

Evaluates schedule changes against the change log, using change matching and reason quality.

### Consistency – 10 points

Penalizes validation errors, overlapping volunteer assignments and discrepancies between event costs and total spend.

See `scoring.py` for the exact implementation.

## 7. Installation

Recommended environment: Python 3.12.

Create and activate a virtual environment:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

Install dependencies:

```powershell
pip install -r requirements.txt
```

## 8. Running the Application

Start the FastAPI server:

```powershell
uvicorn main:app --reload --port 8000
```

Open:

- Application: http://localhost:8000
- API documentation: http://localhost:8000/docs
- Health check: http://localhost:8000/health

The application serves its frontend from the `static` directory when that directory is available.

### Deployment (Render)

`render.yaml` and `Procfile` are included.

1. Push the repository to GitHub.
2. On Render choose **New > Blueprint** (or **New > Web Service**) and select the repository.
3. Build command: `pip install -r requirements.txt`. Start command: `uvicorn main:app --host 0.0.0.0 --port $PORT`.
4. After the deploy, open `/health` (expected `{"status":"ok"}`) and then the root URL for the application.

CP-SAT can be slow on small free instances. If it does not finish inside its time limit the system uses the greedy fallback, and every plan is validated before it is returned.

## 9. API Endpoints

### POST `/api/v1/optimize`

Accepts an `OptimizationRequest` and returns an optimized schedule.

Optional query parameters:

- `profile`: optimization profile.
- `time_budget`: solver time budget in seconds, clamped between 1 and 120.
- `force_fallback`: forces the greedy fallback when true.

Response metadata is also provided through headers:

- `X-Engine`
- `X-Solve-Seconds`
- `X-Validator-Errors`
- `X-Solver-Warnings`

### POST `/api/v1/validate`

Independently validates a supplied request and response.

### GET `/api/v1/demo`

Returns the synthetic demonstration input.

### GET `/api/v1/profiles`

Returns the available optimization profiles.

### GET `/health`

Returns the application health status.

## 10. Running the Demonstration

Run:

```powershell
python demo_runner.py
```

The demonstration processes the baseline and the three disruptions in sequence.

## 11. Running Tests

Run the complete test suite:

```powershell
python -m pytest -v
```

Run individual test modules:

```powershell
python -m pytest -v test_solver.py
python -m pytest -v test_api.py
python -m pytest -v test_scoring.py
python -m pytest -v test_schemas.py
python -m pytest -v test_validate.py
```

The regression suite contains 101 tests. `test_solver.py::FullSampleRun` uses time-limited CP-SAT stages, so on a heavily loaded machine it can occasionally miss its limit; rerun it on its own if it does.

## 12. Sample Files

- `sample_input.json`: small sample optimization request (one 200-person event and one 120-seat room).
- `sample_output.json`: the matching response (the event is cancelled with a reason). Check it with `python validate.py sample_input.json sample_output.json`.
- `output/V1.json` to `output/V4.json` and `output/V{n}_request.json`: the four demo versions (baseline, speaker cancellation, venue closures, budget cut) in the official format. Regenerate with `python gen_outputs.py`.
- `p1_sample_input.json`: larger sample input.
- `bad_input.json`: invalid-input example.
- `Festival_Crisis_Manager_Updated_Requirements.txt`: project requirements reference.

## 13. Technology Stack

- Python 3.12
- Google OR-Tools CP-SAT
- Pydantic v2
- FastAPI
- Uvicorn
- Pytest
- HTML, CSS and JavaScript

## 14. Important Implementation Notes

- CP-SAT is the primary optimization engine.
- The greedy fallback is not guaranteed to be optimal.
- Schedule validation is performed independently.
- The four-version demonstration uses synthetic data.
- Scoring formulas are team-defined proxies, not official formulas.
- The implementation reports solver status and validation information so that optimization results can be inspected.
