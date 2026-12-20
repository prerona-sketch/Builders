"""
adapter.py - glue between schemas.py (official request/response) and solver.py / fallback.py.

optimize(req)  ->  (OptimizationResponse, meta)
  1. OptimizationRequest -> solver case/state/previous plan (money scaled x100 to integers)
  2. CP-SAT with a deadline; greedy fallback on failure
  3. solver version -> OptimizationResponse (+ change log with reason codes)
  4. validate.py checks as a zero-trust gate; if CP-SAT's answer fails, try the greedy plan and keep the better one

Assumptions (each one is a question for the team, see README):
  * frozen/COMPLETED  <=>  slot <= now   (same rule validate.py uses)
  * cost = cost_per_slot*duration + base_cost + VOL_RATE*volunteers*duration  (validate.VOL_RATE)
  * budget_is_remaining=True : request budget is money available for upcoming events (usable = budget + spent on completed)
    budget_is_remaining=False: request budget is the festival total (usable = budget)
  * closures / speaker cancellations last from update.at_slot to the end of the festival
"""
from __future__ import annotations

import time

import validate
from fallback import greedy_version
from schemas import (ChangeLogItemOutput, ImpactSummary, OptimizationRequest, OptimizationResponse,
                     ScheduledEventOutput)
from solver import State, event_roles, solve_version, workload_balance_stage

SCALE = 100
DEFAULT_ORDER = ["weighted", "stability", "cost", "extra"]

PROFILES = {
    "requirements_compliant": DEFAULT_ORDER
}

def _scaled(x):
    return int(round(float(x) * SCALE))


# --------------------------------------------------------------------------- request -> solver inputs
def to_case(req: OptimizationRequest):
    n = req.time.days * req.time.slots_per_day
    events = []
    for e in req.events:
        events.append({"id": e.id, "name": e.name, "attendees": e.attendance, "duration": e.duration,
                       "priority": e.priority, "roles": dict(e.roles), "min_volunteers": e.min_staff,
                       "required_facilities": list(e.required_facilities), "speaker": e.speaker,
                       **({"speaker_options": [e.speaker] + [b for b in e.backup_speakers if b != e.speaker]}
                          if e.speaker and e.backup_speakers else {})})
    case = {"time_units": n, "day_length": req.time.slots_per_day,
            "budget_mode": "remaining_for_upcoming" if req.budget_is_remaining else "total",
            "events": events,
            "venues": [{"id": v.id, "capacity": v.capacity, "rent_per_hour": v.cost_per_slot,
                        "facilities": list(v.facilities), "closed_units": list(v.closed_slots)} for v in req.venues],
            "volunteers": [{"id": w.id, "skills": list(w.skills), "max_hours": w.max_hours,
                            "available_units": list(w.available_slots)} for w in req.volunteers],
            "speakers": [{"id": s.id, "unavailable_units": list(s.unavailable_slots)} for s in req.speakers]}
    table = {}
    for e, ev in zip(req.events, events):
        staff = sum(event_roles(ev).values())
        table[e.id] = {v.id: _scaled(v.cost_per_slot * e.duration + e.base_cost + validate.VOL_RATE * staff * e.duration)
                       for v in req.venues}
    case["cost_table"] = table

    upd = req.update
    base_budget = upd.new_budget if upd and upd.type == "budget_change" else req.budget
    state = State(budget=_scaled(base_budget))
    if upd and upd.type == "speaker_cancel":
        state.speaker_out_from[upd.speaker] = upd.at_slot
    if upd and upd.type == "venue_close":
        for vid in upd.venues:
            state.venue_closed_from[vid] = upd.at_slot

    cs = req.current_schedule
    prev = None
    if cs:
        dur = {e.id: e.duration for e in req.events}
        meta = {e["id"]: e for e in events}
        listed = {ev.id for ev in cs.events}
        rows = []
        for ev in cs.events:
            e = meta[ev.id]
            row = {"event_id": ev.id, "name": e["name"], "priority": e["priority"], "attendees": e["attendees"],
                   "duration": dur[ev.id], "moved_from": None, "reasons": [], "rejected_options": []}
            if ev.status == "CANCELLED":
                row.update(status="cancelled", venue_id=None, start=None, end=None, speaker_id=None, volunteers=[], cost=0)
            else:
                row.update(status="scheduled", venue_id=ev.venue, start=ev.slot, end=ev.slot + dur[ev.id],
                           speaker_id=getattr(ev, "speaker", None) or e["speaker"], cost=_scaled(ev.cost),
                           volunteers=[{"volunteer_id": w, "role": "General"} for w in ev.volunteers])
            rows.append(row)
        for e in events:                         # events the previous schedule never mentioned
            if e["id"] not in listed:
                rows.append({"event_id": e["id"], "name": e["name"], "priority": e["priority"], "attendees": e["attendees"],
                             "duration": e["duration"], "status": "cancelled", "venue_id": None, "start": None,
                             "end": None, "speaker_id": None, "volunteers": [], "cost": 0, "moved_from": None,
                             "reasons": [], "rejected_options": []})
        prev = {"version": "prev", "assignments": rows}
        tau = max(cs.now, upd.at_slot) if upd else cs.now
        now = upd.at_slot if upd else cs.now
    elif upd:
        tau, now = upd.at_slot, upd.at_slot
    else:
        tau, now = -1, 0
    return case, state, prev, tau, now


# --------------------------------------------------------------------------- solver output -> response
def _reason(a, o_status):
    """(reason_code, human text) for a changed event, from the solver's reasons."""
    import re
    rs = a.get("reasons", [])
    caps = []                                    # nearest-size venues that were too small, e.g. "V07 rejected, capacity 120 < 200"
    for r in a.get("rejected_options", []):
        m = re.match(r"(\S+): CAPACITY_EXCEEDED: (\d+) < (\d+)", r)
        if m:
            caps.append((int(m.group(2)), f"{m.group(1)} rejected, capacity {m.group(2)} < {m.group(3)}"))
    rej = [t for _, t in sorted(caps, reverse=True)[:2]]
    joined = " ".join(rs)
    if "SPEAKER_SUBSTITUTED" in joined and "PREVIOUS_VENUE_CLOSED" not in joined:
        return "SPEAKER_SUBSTITUTED", next(r for r in rs if "SPEAKER_SUBSTITUTED" in r).split(": ", 1)[1].replace("->", "replaced by backup")
    if "PREVIOUS_VENUE_CLOSED" in joined:
        code = "VENUE_CLOSED"
        text = next(r for r in rs if "PREVIOUS_VENUE_CLOSED" in r).split(": ", 1)[1].replace("unit", "slot")
        return code, "; ".join([text] + rej)
    if "PREVIOUS_SPEAKER_UNAVAILABLE" in joined:
        who = next(r for r in rs if "PREVIOUS_SPEAKER" in r).split(": ")[-1]
        return "SPEAKER_CANCELLED", f"speaker {who} cancelled and the event has no other feasible slot"
    if any(r.startswith("NOT_SELECTED") for r in rs):
        m = re.search(r"INR (\d+), priority (\d)", rs[0])
        extra = f": cheapest option would cost {int(m.group(1)) / SCALE:,.0f} (priority {m.group(2)})" if m else ""
        return "BUDGET_LIMIT", "dropped to fit the budget; lower priority and higher cost than events kept" + extra
    if a["status"] == "cancelled":
        return "NO_FEASIBLE_SLOT", "no feasible venue, slot or staff" + ("; " + rs[1] if len(rs) > 1 else "")
    if a.get("reinstated"):
        return "REINSTATED", "budget or resources now allow this event"
    return "REOPTIMISED", "rescheduled to make room for higher-priority events"


def to_response(req, sol, now, warnings):
    cs = req.current_schedule
    A = {a["event_id"]: a for a in sol["assignments"]}
    events, spend_int, frozen_int = [], 0, 0
    for e in req.events:
        a = A[e.id]
        if a["status"] == "cancelled":
            events.append(ScheduledEventOutput(id=e.id, status="CANCELLED"))
            continue
        status = "COMPLETED" if a["start"] <= now else "SCHEDULED"
        spend_int += a["cost"]
        if a["status"] == "completed":
            frozen_int += a["cost"]
        events.append(ScheduledEventOutput(id=e.id, status=status, slot=a["start"], venue=a["venue_id"],
                                           volunteers=[q["volunteer_id"] for q in a["volunteers"]],
                                           cost=a["cost"] / SCALE,
                                           speaker=a.get("speaker_id") if a.get("speaker_id") != e.speaker else None))
    upd = req.update
    base = (upd.new_budget if upd and upd.type == "budget_change" else req.budget)
    total_spend = spend_int / SCALE
    usable = base + frozen_int / SCALE if req.budget_is_remaining else base
    if total_spend > usable + 1e-9:
        warnings.append(f"spend {total_spend} exceeds budget {usable} because frozen history already cost more; "
                        "usable_budget raised to spend (schema cannot express an overspend)")
        usable = total_spend
    busy = {w for ev in events if ev.status == "SCHEDULED" for w in ev.volunteers}   # upcoming duty only (schema rule D2)
    unassigned = [w.id for w in req.volunteers if w.id not in busy]

    log = []
    if cs:
        old = {ev.id: ev for ev in cs.events}
        new = {ev.id: ev for ev in events}
        for e in req.events:
            o, n = old.get(e.id), new[e.id]
            if o is None:
                continue
            code = action = None
            if o.status != "CANCELLED" and n.status == "CANCELLED":
                action = "CANCELLED"
            elif o.status == "CANCELLED" and n.status != "CANCELLED":
                action = "REINSTATED"
            elif o.status != "CANCELLED" and (o.slot, o.venue) != (n.slot, n.venue):
                action = "MOVED" if o.slot != n.slot else "RELOCATED"
            elif o.status != "CANCELLED" and set(o.volunteers) != set(n.volunteers):
                action = "RESTAFFED"
            elif o.status != "CANCELLED" and (o.speaker or e.speaker) != (n.speaker or e.speaker):
                action = "RESTAFFED"
            if not action:
                continue
            if action == "RESTAFFED" and (o.speaker or e.speaker) != (n.speaker or e.speaker):
                code, text = "SPEAKER_SUBSTITUTED", (f"speaker {o.speaker or e.speaker} cancelled; backup speaker "
                                                     f"{n.speaker or e.speaker} takes over in the same slot and venue")
            elif action == "RESTAFFED":
                code, text = "RESTAFFED", "volunteers reassigned to keep the plan feasible"
            else:
                code, text = _reason(A[e.id], o.status)
            if action in ("MOVED", "RELOCATED") and o.venue:
                text = f"{text} (was {o.venue} slot {o.slot})"
            log.append(ChangeLogItemOutput(event=e.id, action=action, reason_code=code, reason=text,
                                           cost_delta=round(n.cost - o.cost, 2)))
    impact = None
    if cs:
        label = {"speaker_cancel": "Speaker cancellation", "venue_close": "Venue closures",
                 "budget_change": "Budget cut"}.get(upd.type if upd else None, "Update")
        n = lambda a: sum(1 for x in log if x.action == a)
        moved = n("MOVED") + n("RELOCATED")
        run_before = sum(1 for e in cs.events if e.status != "CANCELLED")
        run_after = sum(1 for e in events if e.status != "CANCELLED")
        change = round(total_spend - cs.total_spend, 2)
        impact = ImpactSummary(
            update=label, moved=moved, cancelled=n("CANCELLED"), reinstated=n("REINSTATED"),
            restaffed=n("RESTAFFED"), spend_before=cs.total_spend, spend_after=round(total_spend, 2),
            spend_change=change, events_running_before=run_before, events_running_after=run_after,
            unassigned_before=len(cs.unassigned_volunteers), unassigned_after=len(unassigned),
            volunteers_never_used=len({w.id for w in req.volunteers} - {x for ev in events for x in ev.volunteers}),
            summary=(f"{label}: {moved} moved, {n('CANCELLED')} cancelled"
                     f"{', %d reinstated' % n('REINSTATED') if n('REINSTATED') else ''}. "
                     f"Spend {cs.total_spend:,.0f} -> {total_spend:,.0f} ({change:+,.0f}). "
                     f"Events running {run_before} -> {run_after}. "
                     f"Unassigned volunteers {len(cs.unassigned_volunteers)} -> {len(unassigned)}."))
    return OptimizationResponse(version=(cs.version + 1) if cs else 1, now=now, usable_budget=round(usable, 2),
                                events=events, total_spend=round(total_spend, 2),
                                remaining_funds=round(usable - total_spend, 2),
                                unassigned_volunteers=unassigned, change_log=log, impact=impact)


# --------------------------------------------------------------------------- validation gate
def run_checks(req, resp):
    validate.WARNINGS.clear()
    out = {name: fn(req, resp) for name, fn in validate.CHECKS.items()}
    return out, list(validate.WARNINGS)


def n_errors(checks):
    return sum(len(v) for v in checks.values())


# --------------------------------------------------------------------------- main entry point

def optimize(req: OptimizationRequest, profile=None, time_budget=25.0, force_fallback=False):
    t0 = time.time()
    case, state, prev, tau, now = to_case(req)

    params = {
        "stage_order": PROFILES.get(profile, DEFAULT_ORDER)
            if isinstance(profile, str) or profile is None else profile,
        "preferred": {
            e.id: e.preferred_slot
            for e in req.events
            if e.preferred_slot is not None
        },
        "extra_stages": [workload_balance_stage],
        "allow_reinstate": True,
        "stage_time_limit": 12.0,
        "deadline": t0 + time_budget
    }

    warnings = []
    label = f"V{(req.current_schedule.version + 1) if req.current_schedule else 1}"

    def build(fn):
        sol = fn(case, state.clone(), tau, prev, label, params)
        w = []

        resp = to_response(req, sol, now, w)
        chk, vw = run_checks(req, resp)

        return sol, resp, chk, w + vw

    selected = None

    # --------------------------------------------------
    # 1. Try CP-SAT first.
    # --------------------------------------------------

    if not force_fallback:
        try:
            candidate = build(solve_version)
            sol, resp, chk, w = candidate
            errors = n_errors(chk)

            if errors == 0:
                selected = ("cp-sat", sol, resp, chk, w)
            else:
                warnings.extend(w)
                warnings.append(
                    f"CP-SAT answer failed {errors} validator checks; "
                    "trying greedy fallback"
                )

        except Exception as ex:
            warnings.append(
                f"CP-SAT failed ({type(ex).__name__}: {ex}); "
                "trying greedy fallback"
            )

    # --------------------------------------------------
    # 2. Try greedy only if CP-SAT was unavailable/invalid.
    # --------------------------------------------------

    if selected is None:
        try:
            sol, resp, chk, w = build(greedy_version)
            errors = n_errors(chk)

            if errors == 0:
                selected = ("greedy", sol, resp, chk, w)
            else:
                warnings.extend(w)

                details = "; ".join(
                    f"{name}: {', '.join(str(x) for x in messages)}"
                    for name, messages in chk.items()
                    if messages
                )

                raise RuntimeError(
                    f"Greedy fallback also failed {errors} "
                    f"validator checks. Details: {details}"
                )

        except RuntimeError:
            raise

        except Exception as ex:
            raise RuntimeError(
                "Both optimization paths failed. "
                f"Greedy fallback error: {type(ex).__name__}: {ex}"
            ) from ex

    # --------------------------------------------------
    # 3. Return only a validated result.
    # --------------------------------------------------

    engine, sol, resp, chk, w = selected
    warnings.extend(w)

    meta = {
        "engine": engine,
        "seconds": round(time.time() - t0, 2),
        "solver": sol["solver"],
        "validation_errors": n_errors(chk),
        "warnings": warnings
    }

    return resp, meta
