"""
fallback.py - simple greedy planner used when CP-SAT fails, times out with nothing usable, or when the
final answer does not pass the validator.  Same inputs and output format as solver.solve_version, so it can be
swapped in anywhere.  It always respects the hard rules (capacity, venue/speaker/volunteer conflicts, shifts,
hour caps, closures, budget); it is just not optimal.

Order: priority first (1 = critical), events that already had a plan first (stability), then the hardest event
(fewest candidate options).  Each event takes its best candidate: previous slot/venue/speaker, then closest to the
preferred slot, then cheapest.
"""
from __future__ import annotations

import time
from collections import defaultdict

from solver import DEFAULTS, assemble, build_candidates, build_usage, event_roles, vol_units


def greedy_version(case, state, tau, prev, label, params=None):
    P = {**DEFAULTS, **(params or {})}
    t0 = time.time()
    T = case["time_units"]
    EV = {e["id"]: e for e in case["events"]}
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
    vols = case["volunteers"]
    vu = {w["id"]: vol_units(w, T) for w in vols}
    venue_busy, spk_busy, vol_busy = defaultdict(set), defaultdict(set), defaultdict(set)
    hours = defaultdict(int)
    for k, v in use["venue"].items():
        venue_busy[k] |= v
    for k, v in use["speaker"].items():
        spk_busy[k] |= v
    for k, v in use["vol"].items():
        vol_busy[k] |= v
    for k, v in use["hours"].items():
        hours[k] = v

    def rank(eid):
        a = prev_by.get(eid)
        had_plan = bool(a and a["status"] != "cancelled")
        return (EV[eid]["priority"], 0 if had_plan else 1, len(cands[eid]), eid)

    chosen, assigned_vols, spent = {}, {}, 0
    for eid in sorted(upcoming, key=rank):
        e, d = EV[eid], EV[eid]["duration"]
        a = prev_by.get(eid)
        pref = P["preferred"].get(eid)
        prev_vols = {q["volunteer_id"] for q in a["volunteers"]} if a and a["status"] != "cancelled" else set()

        def key(c):
            same = a and a["status"] != "cancelled" and (a["venue_id"], a["start"]) == (c["v"], c["s"])
            ref = a["start"] if same or (a and a["status"] != "cancelled") else (pref if pref is not None else 0)
            return (0 if same else 1, abs(c["s"] - ref), c["cost"], c["s"])

        for c in sorted(cands[eid], key=key):
            win = range(c["s"], c["s"] + d)
            if spent + c["cost"] > cap:
                continue
            if any(k in venue_busy[c["v"]] for k in win):
                continue
            if c["sp"] and any(k in spk_busy[c["sp"]] for k in win):
                continue
            used, picks, ok = set(), [], True
            for r, n in sorted(event_roles(e).items(), key=lambda kv: -kv[1]):
                pool = [w for w in vols if w["id"] not in used
                        and (r == "General" or r in w.get("skills", []))
                        and all(k in vu[w["id"]] and k not in vol_busy[w["id"]] for k in win)
                        and hours[w["id"]] + d <= w.get("max_hours", 8)]
                pool.sort(key=lambda w: (w["id"] not in prev_vols, hours[w["id"]], w["id"]))
                if len(pool) < n:
                    ok = False
                    break
                for w in pool[:n]:
                    used.add(w["id"])
                    picks.append({"volunteer_id": w["id"], "role": r})
            if not ok:
                continue
            venue_busy[c["v"]].update(win)
            if c["sp"]:
                spk_busy[c["sp"]].update(win)
            for q in picks:
                vol_busy[q["volunteer_id"]].update(win)
                hours[q["volunteer_id"]] += d
            spent += c["cost"]
            chosen[eid], assigned_vols[eid] = c, sorted(picks, key=lambda q: (q["role"], q["volunteer_id"]))
            break

    info = {"status": "GREEDY_FALLBACK", "stages": [], "seconds": round(time.time() - t0, 2),
            "candidates": {eid: len(c) for eid, c in cands.items()}}
    return assemble(case, state, tau, prev_by, frozen, cancelled_earlier, chosen,
                    lambda eid, c: assigned_vols[eid], reasons, cands, label, mode, overspent, info)
