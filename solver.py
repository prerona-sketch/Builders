"""
solver.py - PERSON 1 (Core Optimization & Search Space Lead)

Implements
  1. Candidate pre-filtering with machine-readable rejection reasons
     (capacity, facilities, closures, speaker, day boundary, staffing, budget).
  2. CP-SAT lexicographic stages: priority-weighted completions -> stability -> minimum cost -> workload balancing.
  3. History freezing: events whose start <= tau are locked (venue, slot, speaker, volunteers, cost)
     and only reserve resources; everything later is re-optimised.

Hook for Person 2: pass params={"extra_stages": [fn, ...]}. Each fn(ctx) returns
(name, "max"|"min", linear_expr). They run after Stage 3 with Stages 1-3 locked in.
ctx has: model, x, z, u, cands, upcoming, EV, case, frozen_ids, prev_by.

Time model: integer units, time_units total (default 24), day_length units per day.
An event occupies [start, start+duration) (half-open) and may not cross a day boundary.

Run:  python solver.py sample_input.json -o sample_output.json
"""
from __future__ import annotations

import os
import argparse
import json
import math
import time
from collections import defaultdict
from dataclasses import dataclass, field

from ortools.sat.python import cp_model

DEFAULTS = {"stage_time_limit": 20.0, "num_workers": 8, "extra_stages": [], "seed": 1,
            "default_stability": True,
            # order of lexicographic stages: weighted | stability | cost | extra
            "stage_order": ["weighted", "stability", "cost", "extra"],
            "preferred": {},            # event_id -> preferred start slot (baseline timetable)
            "allow_reinstate": False,   # True: events cancelled earlier may come back
            "deadline": None}           # absolute time.time() after which we stop refining and keep the best   # last-resort tie-break; Person 2 may replace it with a full Stage 5


# --------------------------------------------------------------------------- data helpers
def load_case(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def event_roles(e):
    roles = {r: int(n) for r, n in e.get("roles", {}).items() if n > 0}
    extra = int(e.get("min_volunteers", 0)) - sum(roles.values())
    if extra > 0:
        roles["General"] = roles.get("General", 0) + extra
    return roles


def staff_count(e):
    return sum(event_roles(e).values())


def event_cost(case, e, v):
    if case.get("cost_table"):                       # adapter-supplied exact costs (scaled integers)
        return case["cost_table"][e["id"]][v["id"]]
    p = case.get("cost_params", {})
    raw = (e.get("base_cost", 0) + e.get("per_attendee_cost", 0) * e["attendees"]
           + v["rent_per_hour"] * e["duration"]
           + p.get("volunteer_meal_cost_per_hour", 0) * staff_count(e) * e["duration"])
    return int(round(raw * (1 + p.get("contingency_rate", 0))))


def speaker_options(e):
    if e.get("speaker_options"):
        return list(e["speaker_options"])
    return [e["speaker"]] if e.get("speaker") else [None]


def vol_units(w, T):
    if "available_units" in w:                       # explicit slot list (official schema)
        return {k for k in w["available_units"] if 0 <= k < T}
    units = set()
    for a, b in w.get("available_windows", [[0, T]]):
        units.update(range(a, min(b, T)))
    return units


@dataclass
class State:
    budget: int
    venue_closed_from: dict = field(default_factory=dict)    # venue_id -> first closed unit
    speaker_out_from: dict = field(default_factory=dict)     # speaker_id -> first unavailable unit

    def clone(self):
        return State(self.budget, dict(self.venue_closed_from), dict(self.speaker_out_from))


def apply_update(state, upd):
    """Mutates state for one disruption and returns tau (history is frozen up to and including tau)."""
    t = upd["effective_time"]
    kind = upd["type"]
    if kind == "speaker_cancellation":
        sp = upd["speaker"]
        state.speaker_out_from[sp] = min(t, state.speaker_out_from.get(sp, t))
    elif kind == "venue_closure":
        for v in upd["venues"]:
            state.venue_closed_from[v] = min(t, state.venue_closed_from.get(v, t))
    elif kind in ("sponsor_withdrawal", "budget_change"):
        if "new_budget" in upd:
            state.budget = int(upd["new_budget"])
        elif "budget_reduction_pct" in upd:
            state.budget = int(round(state.budget * (1 - upd["budget_reduction_pct"] / 100)))
        elif "amount" in upd:
            state.budget = int(state.budget - upd["amount"])
    else:
        raise ValueError(f"unknown update type {kind}")
    return t


# --------------------------------------------------------------------------- pre-filtering
def build_usage(case, frozen):
    """Resources already consumed by frozen (completed / ongoing) events."""
    use = {"venue": defaultdict(set), "speaker": defaultdict(set), "vol": defaultdict(set),
           "hours": defaultdict(int), "spend": 0}
    for a in frozen.values():
        units = range(a["start"], a["end"])
        use["venue"][a["venue_id"]].update(units)
        if a.get("speaker_id"):
            use["speaker"][a["speaker_id"]].update(units)
        for vv in a["volunteers"]:
            use["vol"][vv["volunteer_id"]].update(units)
            use["hours"][vv["volunteer_id"]] += a["duration"]
        use["spend"] += a["cost"]
    return use


def build_candidates(case, state, tau, event_ids, use, cap):
    """Returns (cands, reasons). cands[eid] = [{v,s,sp,cost}], reasons[eid] = {venues:{vid:str}, other:[str]}.
    Only invalid (event, venue, start, speaker) tuples are pruned - events are never dropped here."""
    T, L = case["time_units"], case["day_length"]
    EV = {e["id"]: e for e in case["events"]}
    VN = {v["id"]: v for v in case["venues"]}
    spk_static = {s["id"]: set(s.get("unavailable_units", [])) for s in case.get("speakers", [])}
    vols = case["volunteers"]
    vu = {w["id"]: vol_units(w, T) for w in vols}
    vcl = {v["id"]: set(v.get("closed_units", [])) for v in case["venues"]}
    cands, reasons = {}, {}
    for eid in event_ids:
        e = EV[eid]
        d = e["duration"]
        roles = event_roles(e)
        out, vrej, cnt = [], {}, defaultdict(int)
        ok_venues = []
        for v in case["venues"]:
            if v["capacity"] < e["attendees"]:
                vrej[v["id"]] = f"CAPACITY_EXCEEDED: {v['capacity']} < {e['attendees']}"
            elif not set(e.get("required_facilities", [])) <= set(v.get("facilities", [])):
                miss = sorted(set(e["required_facilities"]) - set(v["facilities"]))
                vrej[v["id"]] = "FACILITY_MISSING: " + ",".join(miss)
            else:
                ok_venues.append(v)
        used_venue = set()
        for s in range(max(0, tau + 1), T - d + 1):
            if s // L != (s + d - 1) // L:
                cnt["DAY_BOUNDARY"] += 1
                continue
            win = range(s, s + d)
            # venue-independent checks: staffing and speaker
            free_w = defaultdict(int)
            avail = [w for w in vols if all(u in vu[w["id"]] and u not in use["vol"][w["id"]] for u in win)
                     and use["hours"][w["id"]] + d <= w.get("max_hours", 8)]
            staff_ok = True
            for r, n in roles.items():
                have = sum(1 for w in avail if r == "General" or r in w["skills"])
                if have < n:
                    staff_ok = False
            if not staff_ok:
                cnt["STAFFING_SHORT"] += 1
                continue
            sps = []
            for sp in speaker_options(e):
                if sp is None:
                    sps.append(None)
                elif (state.speaker_out_from.get(sp, 10 ** 9) <= s + d - 1
                      or any(u in spk_static.get(sp, ()) for u in win)
                      or any(u in use["speaker"][sp] for u in win)):
                    continue
                else:
                    sps.append(sp)
            if not sps:
                cnt["SPEAKER_UNAVAILABLE"] += 1
                continue
            if len(sps) > 1 and sps[0] == speaker_options(e)[0]:
                sps = sps[:1]            # backups are offered only where the booked speaker cannot make the window
            for v in ok_venues:
                if state.venue_closed_from.get(v["id"], 10 ** 9) <= s + d - 1 or any(k in vcl[v["id"]] for k in win):
                    cnt["VENUE_CLOSED"] += 1
                    if v["id"] in state.venue_closed_from:
                        vrej.setdefault(v["id"], "VENUE_CLOSED from unit %d" % state.venue_closed_from[v["id"]])
                    else:
                        vrej.setdefault(v["id"], "VENUE_CLOSED at some slots")
                    continue
                if any(u in use["venue"][v["id"]] for u in win):
                    cnt["VENUE_BUSY"] += 1
                    continue
                c = event_cost(case, e, v)
                if c > cap:
                    cnt["BUDGET_EXCEEDED"] += 1
                    continue
                used_venue.add(v["id"])
                for sp in sps:
                    out.append({"v": v["id"], "s": s, "sp": sp, "cost": c})
        for v in ok_venues:                      # venue-level wording for venues that never worked
            if v["id"] not in used_venue and v["id"] not in vrej:
                vrej[v["id"]] = "NO_FEASIBLE_START: blocked by speaker, day boundary, staffing or time (see event reasons)"
        other = [f"{k}: {n} start/venue options" for k, n in sorted(cnt.items())]
        cands[eid], reasons[eid] = out, {"venues": vrej, "other": other}
    return cands, reasons


def workload_balance_stage(ctx):
    """Minimize the maximum total workload of any volunteer."""

    model = ctx["model"]
    u = ctx["u"]
    EV = ctx["EV"]
    volunteers = ctx["case"]["volunteers"]
    frozen_hours = ctx["frozen_hours"]

    upper_bound = max(
        (
            max(w.get("max_hours", 8), frozen_hours.get(w["id"], 0))
            for w in volunteers
        ),
        default=0
    )

    max_workload = model.NewIntVar(
        0, upper_bound, "max_volunteer_workload"
    )

    for w in volunteers:
        wid = w["id"]

        upcoming_hours = sum(
            EV[eid]["duration"] * var
            for (eid, volunteer_id, role), var in u.items()
            if volunteer_id == wid
        )

        total_hours = frozen_hours.get(wid, 0) + upcoming_hours

        model.Add(total_hours <= max_workload)

    return (
        "stage4_min_max_volunteer_workload",
        "min",
        max_workload
    )

# --------------------------------------------------------------------------- core model
def solve_version(case, state, tau, prev, label, params=None):
    P = {**DEFAULTS, **(params or {})}
    t0 = time.time()
    T = case["time_units"]
    EV = {e["id"]: e for e in case["events"]}
    VN = {v["id"]: v for v in case["venues"]}
    prev_by = {a["event_id"]: a for a in prev["assignments"]} if prev else {}

    frozen, cancelled_earlier = {}, set()
    for eid, a in prev_by.items():
        if a["status"] == "cancelled":
            if not P["allow_reinstate"]:
                cancelled_earlier.add(eid)
        elif a["start"] <= tau:
            frozen[eid] = a
    upcoming = [e["id"] for e in case["events"] if e["id"] not in frozen and e["id"] not in cancelled_earlier]
    use = build_usage(case, frozen)
    mode = case.get("budget_mode", "total")
    cap = state.budget - use["spend"] if mode == "total" else state.budget
    overspent = cap < 0
    cap = max(cap, 0)
    cands, reasons = build_candidates(case, state, tau, upcoming, use, cap)

    m = cp_model.CpModel()
    x, z, u = {}, {}, {}
    by_ev = defaultdict(list)
    ven_k, spk_k = defaultdict(list), defaultdict(list)
    vol_ivs, vol_hours = defaultdict(list), defaultdict(list)
    vols = case["volunteers"]
    vu = {w["id"]: vol_units(w, T) for w in vols}

    for eid in upcoming:
        if not cands[eid]:
            continue
        e, d = EV[eid], EV[eid]["duration"]
        z[eid] = m.NewBoolVar(f"z_{eid}")
        starts = defaultdict(list)
        for i, c in enumerate(cands[eid]):
            var = m.NewBoolVar(f"x_{eid}_{i}")
            x[eid, i] = var
            by_ev[eid].append(var)
            starts[c["s"]].append(var)
            for k in range(c["s"], c["s"] + d):
                ven_k[c["v"], k].append(var)
                if c["sp"]:
                    spk_k[c["sp"], k].append(var)
        m.Add(sum(by_ev[eid]) == z[eid])
        # start indicators and a start variable shared by every volunteer interval of this event
        st = {s: m.NewBoolVar(f"st_{eid}_{s}") for s in starts}
        for s, xs in starts.items():
            m.Add(st[s] == sum(xs))
        S = m.NewIntVarFromDomain(cp_model.Domain.FromValues(sorted(set(starts) | {0})), f"S_{eid}")
        m.Add(S == sum(s * st[s] for s in st))
        roles = event_roles(e)
        elig = {}                                          # volunteer -> roles they can fill here
        for w in vols:
            rr = [r for r in roles if r == "General" or r in w["skills"]]
            if rr and use["hours"][w["id"]] + d <= w.get("max_hours", 8):
                elig[w["id"]] = rr
        for r, n in roles.items():
            m.Add(sum(u.setdefault((eid, wid, r), m.NewBoolVar(f"u_{eid}_{wid}_{r}"))
                      for wid, rr in elig.items() if r in rr) == n * z[eid])
        for wid, rr in elig.items():
            p = m.NewBoolVar(f"p_{eid}_{wid}")
            m.Add(p == sum(u[eid, wid, r] for r in rr))     # one role per volunteer per event
            for s in starts:                                # volunteer must be free for the whole window
                if not all(k in vu[wid] and k not in use["vol"][wid] for k in range(s, s + d)):
                    m.AddImplication(p, st[s].Not())
            vol_ivs[wid].append(m.NewOptionalFixedSizeIntervalVar(S, d, p, f"iv_{eid}_{wid}"))
            vol_hours[wid].append((d, p))
    for lst in ven_k.values():
        m.AddAtMostOne(lst)
    for lst in spk_k.values():
        m.AddAtMostOne(lst)
    for wid, ivs in vol_ivs.items():
        if len(ivs) > 1:
            m.AddNoOverlap(ivs)                            # half-open intervals: back-to-back is allowed
    for w in vols:
        lim = w.get("max_hours", 8) - use["hours"][w["id"]]
        if vol_hours[w["id"]]:
            m.Add(sum(d * var for d, var in vol_hours[w["id"]]) <= lim)
    cost_expr = sum(cands[eid][i]["cost"] * var for (eid, i), var in x.items())
    m.Add(cost_expr <= cap)
    count_expr = sum(z.values()) if z else 0
    prio_expr = sum((5 - EV[eid]["priority"]) * var for eid, var in z.items()) if z else 0

    # hint with the previous plan so unaffected events tend to stay put
    for (eid, i), var in x.items():
        a = prev_by.get(eid)
        c = cands[eid][i]
        m.AddHint(var, 1 if a and a["status"] != "cancelled" and a["venue_id"] == c["v"]
                  and a["start"] == c["s"] and a.get("speaker_id") == c["sp"] else 0)

    stage_log, solver, status_txt = [], None, "NO_CANDIDATES"
    ctx = dict(
    model=m,
    x=x,
    z=z,
    u=u,
    cands=cands,
    upcoming=upcoming,
    EV=EV,
    case=case,
    frozen_ids=set(frozen),
    prev_by=prev_by,
    frozen_hours=use["hours"]
)
    if z:
        stab, has_stab = 0, False
        for (eid, i), var in x.items():
            a, c = prev_by.get(eid), cands[eid][i]
            if a and a["status"] != "cancelled":
                has_stab = True                    # same start 6, same venue 4, same speaker 3, each kept volunteer 1 (a room change keeps the time slot)
                stab += (6 * (a["start"] == c["s"]) + 4 * (a["venue_id"] == c["v"]) + 3 * (a.get("speaker_id") == c["sp"])) * var
            elif P["preferred"].get(eid) == c["s"]:
                has_stab = True                    # baseline: stay on the published timetable where possible
                stab += 10 * var
            if not (a and a["status"] != "cancelled"):
                opts = speaker_options(EV[eid])
                if len(opts) > 1 and c["sp"] == opts[0]:
                    has_stab = True                # no previous plan: prefer the booked speaker over a backup
                    stab += 3 * var
        for (eid, wid, r), var in u.items():
            a = prev_by.get(eid)
            if a and a["status"] != "cancelled" and wid in {q["volunteer_id"] for q in a["volunteers"]}:
                stab += var
        wt_expr = sum((5 - EV[eid]["priority"]) * var for eid, var in z.items())     # priority 1 (critical) weighs 4 ... priority 4 weighs 1
        lib = {"count": ("stage1_completed_events", "max", count_expr),
               "weighted": ("stage1w_weighted_completion", "max", wt_expr),
               "priority": ("stage2_priority_coverage", "max", prio_expr),
               "cost": ("stage3_total_cost", "min", cost_expr)}
        stages = []
        for key in P["stage_order"]:
            if key == "extra":
                stages += [fn(ctx) for fn in P["extra_stages"]]        # Person 2: Stage 4 (workload) ...
            elif key == "stability":
                if P["default_stability"] and has_stab:
                    stages.append(("stage5_stability_default", "max", stab))
            else:
                stages.append(lib[key])
        count_val = None
        solver = cp_model.CpSolver()
        solver.parameters.max_time_in_seconds = P["stage_time_limit"]
        solver.parameters.num_workers = P["num_workers"]
        solver.parameters.random_seed = P["seed"]
        cut_short = False
        snap = {}                                   # values of the last solution a stage actually found
        for name, sense, expr in stages:
            if P["deadline"]:
                left = P["deadline"] - time.time()
                if stage_log and left <= 0:
                    cut_short = True
                    break
                solver.parameters.max_time_in_seconds = max(0.5, min(P["stage_time_limit"], left))
            if name == "stage2_priority_coverage" and count_val == len(z):
                # every schedulable event is already scheduled, so the priority score is a constant
                stage_log.append({"stage": name, "value": sum((5 - EV[q]["priority"]) for q in z),
                                  "proven_optimal": True, "seconds": 0.0, "skipped": True})
                continue
            (m.Maximize if sense == "max" else m.Minimize)(expr)
            _t = time.time()
            st = solver.Solve(m)
            if st not in (cp_model.OPTIMAL, cp_model.FEASIBLE):
                if snap and stage_log and stage_log[0]["proven_optimal"]:   # a later stage ran out of time: keep the earlier solution
                    cut_short = True
                    stage_log.append({"stage": name, "value": None, "proven_optimal": False,
                                      "seconds": round(time.time() - _t, 2), "skipped": True,
                                      "note": f"no improvement found ({solver.StatusName(st)}); earlier stage kept"})
                    break
                raise RuntimeError(f"{name}: solver status {solver.StatusName(st)}")
            val = int(round(solver.ObjectiveValue()))
            snap = {var.Index(): solver.Value(var) for var in list(x.values()) + list(z.values()) + list(u.values())}
            m.Add(expr >= val) if sense == "max" else m.Add(expr <= val)
            m.ClearHints()
            for var in list(x.values()) + list(z.values()):
                m.AddHint(var, solver.Value(var))
            if name == "stage1_completed_events":
                count_val = val
            stage_log.append({"stage": name, "value": val, "proven_optimal": st == cp_model.OPTIMAL,
                              "seconds": round(time.time() - _t, 2)})
        status_txt = "OPTIMAL" if (all(s["proven_optimal"] for s in stage_log) and not cut_short) else "FEASIBLE_TIME_LIMIT"

    chosen = {}
    for (eid, i), var in x.items():
        if snap[var.Index()]:
            chosen[eid] = cands[eid][i]

    def volfn(eid, c):
        return sorted(({"volunteer_id": w, "role": r} for (ee, w, r), var in u.items()
                       if ee == eid and snap[var.Index()]), key=lambda q: (q["role"], q["volunteer_id"]))
    info = {"status": status_txt, "stages": stage_log, "seconds": round(time.time() - t0, 2),
            "candidates": {eid: len(c) for eid, c in cands.items()}}
    return assemble(case, state, tau, prev_by, frozen, cancelled_earlier, chosen, volfn, reasons, cands,
                    label, mode, overspent, info)


def assemble(case, state, tau, prev_by, frozen, cancelled_earlier, chosen, volfn, reasons, cands,
             label, mode, overspent, solver_info):
    """Turns a chosen plan {event_id: candidate} into the version dict. Shared by CP-SAT and the greedy fallback."""
    EV = {e["id"]: e for e in case["events"]}
    vols = case["volunteers"]
    # ---------------- extract
    assigns = []
    for e in case["events"]:
        eid = e["id"]
        pa = prev_by.get(eid)
        base = {"event_id": eid, "name": e["name"], "priority": e["priority"], "attendees": e["attendees"]}
        if eid in frozen:
            a = dict(pa)
            a["status"] = "completed"
            a["moved_from"] = None
            a["reasons"] = []
            a["rejected_options"] = []
            assigns.append(a)
        elif eid in chosen:
            c = chosen[eid]
            d = e["duration"]
            volunteers = volfn(eid, c)
            moved = bool(pa and pa["status"] != "cancelled" and (pa["venue_id"] != c["v"] or pa["start"] != c["s"]))
            why = []
            if pa and pa["status"] != "cancelled":
                pv, ps = pa["venue_id"], pa["start"]
                if state.venue_closed_from.get(pv, 10 ** 9) <= pa["end"] - 1 and moved:
                    why.append(f"PREVIOUS_VENUE_CLOSED: {pv} closed from unit {state.venue_closed_from[pv]}")
                if pa.get("speaker_id") and pa["speaker_id"] != c["sp"]:
                    why.append(f"SPEAKER_SUBSTITUTED: {pa['speaker_id']} -> {c['sp']}")
                elif moved and state.speaker_out_from.get(pa.get("speaker_id"), 10 ** 9) <= pa["end"] - 1:
                    why.append(f"PREVIOUS_SPEAKER_UNAVAILABLE: {pa['speaker_id']} from unit "
                               f"{state.speaker_out_from[pa['speaker_id']]}")
                if moved and not why:
                    why.append("REOPTIMISED: cheaper or required by higher-priority events")
            reinst = bool(pa and pa["status"] == "cancelled")
            if reinst:
                why.append("REINSTATED: budget or resources now allow this event")
            assigns.append({**base, "reinstated": reinst, "status": "moved" if moved else "scheduled", "venue_id": c["v"],
                            "start": c["s"], "end": c["s"] + d, "duration": d, "speaker_id": c["sp"],
                            "volunteers": volunteers, "cost": c["cost"],
                            "moved_from": ({"venue_id": pa["venue_id"], "start": pa["start"]} if moved else None),
                            "reasons": why,
                            "rejected_options": [f"{v}: {t}" for v, t in sorted(reasons[eid]["venues"].items())
                                                 if moved]})
        else:
            if eid in cancelled_earlier:
                why = list(pa.get("reasons", [])) or ["CANCELLED_EARLIER"]
                rej = pa.get("rejected_options", [])
            else:
                rej = [f"{v}: {t}" for v, t in sorted(reasons[eid]["venues"].items())]
                why = list(reasons[eid]["other"])
                if cands.get(eid):
                    best = min(c["cost"] for c in cands[eid])
                    why.insert(0, f"NOT_SELECTED: lower priority or resources/budget exhausted "
                                  f"(cheapest feasible option INR {best}, priority {e['priority']})")
                else:
                    why.insert(0, "NO_FEASIBLE_CANDIDATE")
                if pa and pa["status"] != "cancelled":
                    pv = pa["venue_id"]
                    if state.venue_closed_from.get(pv, 10 ** 9) <= pa["end"] - 1:
                        why.append(f"PREVIOUS_VENUE_CLOSED: {pv} closed from unit {state.venue_closed_from[pv]}")
                    if state.speaker_out_from.get(pa.get("speaker_id"), 10 ** 9) <= pa["end"] - 1:
                        why.append(f"PREVIOUS_SPEAKER_UNAVAILABLE: {pa['speaker_id']}")
            assigns.append({**base, "status": "cancelled", "venue_id": None, "start": None, "end": None,
                            "duration": e["duration"], "speaker_id": None, "volunteers": [], "cost": 0,
                            "moved_from": ({"venue_id": pa["venue_id"], "start": pa["start"]}
                                           if pa and pa["status"] != "cancelled" else None),
                            "reasons": why, "rejected_options": rej})
    live = [a for a in assigns if a["status"] != "cancelled"]
    spend = sum(a["cost"] for a in live)
    used_vols = {vv["volunteer_id"] for a in live for vv in a["volunteers"]}
    return {"version": label, "tau": tau, "budget": state.budget, "budget_mode": mode,
            "assignments": assigns,
            "summary": {"total_spend": spend, "remaining_funds": state.budget - spend,
                        "unassigned_volunteers": len(vols) - len(used_vols),
                        "events_running": len(live), "events_completed": len(frozen),
                        "events_cancelled": len(assigns) - len(live), "frozen_overspend": overspent},
            "closed_venues": dict(state.venue_closed_from), "cancelled_speakers": dict(state.speaker_out_from),
            "solver": solver_info}


def run_all(case, params=None):
    """V0 from the full case, then one version per update, freezing history at each update time."""
    state = State(budget=int(case["budget"]))
    versions = [solve_version(case, state, -1, None, "V0", params)]
    for i, upd in enumerate(case.get("updates", []), 1):
        tau = apply_update(state, upd)
        v = solve_version(case, state.clone(), tau, versions[-1], f"V{i}", params)
        v["update"] = upd
        versions.append(v)
    return versions



def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("input")
    ap.add_argument("-o", "--output", default="sample_output.json")
    ap.add_argument(
        "--version-dir",
        default="output",
        help="Directory for individual version JSON files"
    )
    ap.add_argument(
        "--time-limit",
        type=float,
        default=DEFAULTS["stage_time_limit"]
    )

    a = ap.parse_args()

    case = load_case(a.input)
    versions = run_all(
        case,
        {"stage_time_limit": a.time_limit}
    )

    # Save all versions together (existing behaviour).
    with open(a.output, "w", encoding="utf-8") as f:
        json.dump({"versions": versions}, f, indent=1)

    # Save each version separately.
    os.makedirs(a.version_dir, exist_ok=True)

    for v in versions:
        version_file = os.path.join(
            a.version_dir,
            f"{v['version']}.json"
        )

        with open(version_file, "w", encoding="utf-8") as f:
            json.dump(v, f, indent=1)

    # Print summary.
    for v in versions:
        s = v["summary"]

        print(
            f"{v['version']:3s} "
            f"tau={v['tau']:>3} "
            f"spend={s['total_spend']:>7} "
            f"remaining={s['remaining_funds']:>7} "
            f"running={s['events_running']:>2} "
            f"cancelled={s['events_cancelled']:>2} "
            f"unassigned_vol={s['unassigned_volunteers']:>2} "
            f"[{v['solver']['status']}, {v['solver']['seconds']}s]"
        )


if __name__ == "__main__":
    main()
