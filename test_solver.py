"""
test_solver.py - tests for Person 1 (solver.py).  Run:  python -m unittest -v test_solver
Every solved schedule is re-audited by `audit()` below, which is written independently of the model
(plain loops over the output rows), so a modelling bug cannot hide behind itself.
"""
import json
import os
import unittest
from collections import defaultdict

import solver
from solver import State, apply_update, build_candidates, build_usage, event_cost, event_roles, run_all, solve_version

HERE = os.path.dirname(os.path.abspath(__file__))
FAST = {"stage_time_limit": 15, "num_workers": 4}


# ----------------------------------------------------------------------------- independent auditor
def audit(case, ver, prev=None):
    """Returns a list of violation strings (empty = schedule is fully valid)."""
    bad = []
    EV = {e["id"]: e for e in case["events"]}
    VN = {v["id"]: v for v in case["venues"]}
    WV = {w["id"]: w for w in case["volunteers"]}
    T, L = case["time_units"], case["day_length"]
    spk_static = {s["id"]: set(s.get("unavailable_units", [])) for s in case.get("speakers", [])}
    tau = ver["tau"]
    live = [a for a in ver["assignments"] if a["status"] != "cancelled"]
    if len(ver["assignments"]) != len(case["events"]):
        bad.append("every event must appear exactly once")
    vb, sb, wb, hours = defaultdict(set), defaultdict(set), defaultdict(set), defaultdict(int)
    for a in live:
        e, v = EV[a["event_id"]], VN[a["venue_id"]]
        d = e["duration"]
        if a["end"] - a["start"] != d:
            bad.append(f"{a['event_id']}: wrong duration")
        if a["start"] < 0 or a["end"] > T:
            bad.append(f"{a['event_id']}: outside timetable")
        if a["start"] // L != (a["end"] - 1) // L:
            bad.append(f"{a['event_id']}: crosses a day boundary")
        if v["capacity"] < e["attendees"]:
            bad.append(f"{a['event_id']}: capacity {v['capacity']} < {e['attendees']}")
        if not set(e.get("required_facilities", [])) <= set(v["facilities"]):
            bad.append(f"{a['event_id']}: facility missing in {v['id']}")
        if a["cost"] != event_cost(case, e, v):
            bad.append(f"{a['event_id']}: cost mismatch")
        units = range(a["start"], a["end"])
        for k in units:
            if k in vb[v["id"]]:
                bad.append(f"{a['event_id']}: venue {v['id']} double-booked at {k}")
            vb[v["id"]].add(k)
            if a["speaker_id"]:
                if k in sb[a["speaker_id"]]:
                    bad.append(f"{a['event_id']}: speaker {a['speaker_id']} double-booked at {k}")
                sb[a["speaker_id"]].add(k)
        if e.get("speaker") and not a["speaker_id"]:
            bad.append(f"{a['event_id']}: speaker missing")
        if a["speaker_id"] and a["speaker_id"] not in (e.get("speaker_options") or [e.get("speaker")]):
            bad.append(f"{a['event_id']}: illegal speaker {a['speaker_id']}")
        if a["start"] > tau:                                   # upcoming: current disruptions apply
            if ver["closed_venues"].get(v["id"], 10 ** 9) <= a["end"] - 1:
                bad.append(f"{a['event_id']}: scheduled in closed venue {v['id']}")
            sp = a["speaker_id"]
            if sp and (ver["cancelled_speakers"].get(sp, 10 ** 9) <= a["end"] - 1
                       or any(k in spk_static.get(sp, ()) for k in units)):
                bad.append(f"{a['event_id']}: speaker {sp} unavailable")
        need = event_roles(e)
        got = defaultdict(int)
        seen = set()
        for vv in a["volunteers"]:
            w = WV[vv["volunteer_id"]]
            if vv["volunteer_id"] in seen:
                bad.append(f"{a['event_id']}: volunteer used twice")
            seen.add(vv["volunteer_id"])
            if vv["role"] != "General" and vv["role"] not in w["skills"]:
                bad.append(f"{a['event_id']}: {w['id']} lacks skill {vv['role']}")
            avail = set()
            for x0, x1 in w.get("available_windows", [[0, T]]):
                avail.update(range(x0, x1))
            if not set(units) <= avail:
                bad.append(f"{a['event_id']}: {w['id']} not available")
            for k in units:
                if k in wb[w["id"]]:
                    bad.append(f"{a['event_id']}: volunteer {w['id']} double-booked at {k}")
                wb[w["id"]].add(k)
            hours[w["id"]] += d
            got[vv["role"]] += 1
        for r, n in need.items():
            if got[r] != n:
                bad.append(f"{a['event_id']}: role {r} has {got[r]}, needs {n}")
    for wid, h in hours.items():
        if h > WV[wid].get("max_hours", 8):
            bad.append(f"{wid}: {h}h exceeds cap")
    spend = sum(a["cost"] for a in live)
    if spend != ver["summary"]["total_spend"]:
        bad.append("ledger: spend mismatch")
    if ver["summary"]["remaining_funds"] != ver["budget"] - spend:
        bad.append("ledger: remaining mismatch")
    if case.get("budget_mode", "total") == "total" and spend > ver["budget"]:
        frozen_spend = sum(a["cost"] for a in live if a["status"] == "completed")
        # unavoidable only when money already spent on frozen history exceeds the cut budget
        # and nothing upcoming was added on top of it
        if not (ver["summary"].get("frozen_overspend") and spend == frozen_spend):
            bad.append(f"budget exceeded: {spend} > {ver['budget']}")
    used = {vv["volunteer_id"] for a in live for vv in a["volunteers"]}
    if ver["summary"]["unassigned_volunteers"] != len(WV) - len(used):
        bad.append("unassigned volunteer count wrong")
    for a in ver["assignments"]:
        if a["status"] == "cancelled" and (a["venue_id"] or a["cost"] or a["volunteers"]):
            bad.append(f"{a['event_id']}: cancelled event holds resources")
    if prev:                                                   # history must never change
        pb = {a["event_id"]: a for a in prev["assignments"]}
        for a in ver["assignments"]:
            p = pb[a["event_id"]]
            if p["status"] == "cancelled" and a["status"] != "cancelled":
                bad.append(f"{a['event_id']}: cancelled event reappeared")
            if p["status"] != "cancelled" and p["start"] <= tau:
                keys = ("venue_id", "start", "end", "speaker_id", "volunteers", "cost")
                if a["status"] != "completed" or any(a[k] != p[k] for k in keys):
                    bad.append(f"{a['event_id']}: frozen event changed")
    return bad


# ----------------------------------------------------------------------------- mini-case builder
def mk(events, venues=None, vols=None, budget=10 ** 6, T=24, L=8, speakers=None, mode="total"):
    ev = []
    for i, e in enumerate(events):
        d = {"id": f"E{i+1}", "name": f"Event {i+1}", "attendees": 50, "duration": 2, "priority": 2,
             "roles": {"Technical": 1, "Security": 1, "Registration": 1}, "required_facilities": ["mic"],
             "speaker": None, "base_cost": 1000, "per_attendee_cost": 0}
        d.update(e)
        ev.append(d)
    ven = venues or [{"id": "V1", "capacity": 100, "rent_per_hour": 500,
                      "facilities": ["mic", "projector", "computers", "stage"]}]
    if vols is None:
        vols = [{"id": f"W{i}", "skills": [["Technical", "Security", "Registration"][i % 3]], "max_hours": 8}
                for i in range(12)]
    return {"time_units": T, "day_length": L, "budget": budget, "budget_mode": mode,
            "cost_params": {"volunteer_meal_cost_per_hour": 0, "contingency_rate": 0},
            "events": ev, "venues": ven, "volunteers": vols,
            "speakers": speakers or [{"id": f"S{i}", "unavailable_units": []} for i in range(1, 5)], "updates": []}


def v0(case, state=None):
    return solve_version(case, state or State(case["budget"]), -1, None, "V0", FAST)


def by_id(ver):
    return {a["event_id"]: a for a in ver["assignments"]}


# ----------------------------------------------------------------------------- tests
class FullSampleRun(unittest.TestCase):
    """The 30 event / 10 venue / 50 volunteer festival with speaker cancel, 2 venue closures, 30% budget cut."""

    @classmethod
    def setUpClass(cls):
        cls.case = solver.load_case(os.path.join(HERE, "p1_sample_input.json"))
        cls.versions = run_all(cls.case, {"stage_time_limit": 40, "num_workers": 8})

    def test_every_version_passes_independent_audit(self):
        prev = None
        for v in self.versions:
            self.assertEqual(audit(self.case, v, prev), [], v["version"])
            prev = v

    def test_baseline_saves_all_events_within_budget(self):
        s = self.versions[0]["summary"]
        self.assertEqual(s["events_running"], 30)
        self.assertLessEqual(s["total_spend"], 500000)

    def test_budget_cut_is_enforced_and_costs_events(self):
        last = self.versions[-1]
        self.assertEqual(last["budget"], 350000)
        self.assertLessEqual(last["summary"]["total_spend"], 350000)
        self.assertGreater(last["summary"]["events_cancelled"], 0)

    def test_history_is_frozen_and_completed_count_grows(self):
        done = [v["summary"]["events_completed"] for v in self.versions]
        self.assertEqual(done, sorted(done))
        self.assertGreater(done[-1], 0)

    def test_speaker_cancellation_respects_event_history(self):
        v0 = by_id(self.versions[0])
        v1 = by_id(self.versions[1])

        old = v0["E19"]
        new = v1["E19"]
        tau = self.versions[1]["tau"]

        if old["start"] <= tau:
            self.assertEqual(new["status"], "completed")
            self.assertEqual(new["speaker_id"], "S3")
        else:
            self.assertEqual(new["status"], "scheduled")
            self.assertEqual(new["speaker_id"], "S9")
    def test_only_disrupted_events_move(self):
        for v in self.versions[1:]:
            moved = [a for a in v["assignments"] if a["status"] == "moved"]
            caused = [a for a in moved if not any("REOPTIMISED" in r for r in a["reasons"])]
            self.assertGreaterEqual(len(caused), len(moved) - 2, v["version"])   # at most a small knock-on

    def test_every_cancellation_has_a_reason(self):
        for v in self.versions:
            for a in v["assignments"]:
                if a["status"] == "cancelled":
                    self.assertTrue(a["reasons"], a["event_id"])

    def test_stage_values_are_lexicographically_consistent(self):
        v = self.versions[0]
        st = {s["stage"]: s for s in v["solver"]["stages"]}
        self.assertEqual(sum(a["status"] != "cancelled" for a in v["assignments"]), 30)
        self.assertGreater(st["stage1w_weighted_completion"]["value"], 0)
        self.assertEqual(st["stage3_total_cost"]["value"], v["summary"]["total_spend"])
        self.assertEqual(v["solver"]["status"], "OPTIMAL")


class DemoWorkshop(unittest.TestCase):
    """200-person workshop loses its room; replacements seat 120 and 220."""

    def setUp(self):
        fac = ["mic", "projector", "computers"]
        self.venues = [{"id": "VORIG", "capacity": 250, "rent_per_hour": 1000, "facilities": fac},
                       {"id": "VSMALL", "capacity": 120, "rent_per_hour": 400, "facilities": fac},
                       {"id": "VBIG", "capacity": 220, "rent_per_hour": 3000, "facilities": fac}]
        self.ev = [{"attendees": 200, "required_facilities": ["projector", "computers"], "base_cost": 5000}]

    def first_plan(self, budget):
        case = mk(self.ev, self.venues, budget=budget)
        base = v0(case, State(budget, {"VBIG": 0}))          # original plan: only VORIG fits 200 people
        self.assertEqual(by_id(base)["E1"]["venue_id"], "VORIG")
        return case, base

    def after_closure(self, case, base, budget):
        a = by_id(base)["E1"]
        st = State(budget, {"VORIG": a["start"] - 1})
        return solve_version(case, st, a["start"] - 2, base, "V1", FAST)

    def test_moves_to_220_seat_room_and_rejects_120(self):
        case, base = self.first_plan(20000)
        v1 = self.after_closure(case, base, 20000)
        a = by_id(v1)["E1"]
        self.assertEqual((a["status"], a["venue_id"]), ("moved", "VBIG"))
        self.assertIn("VSMALL: CAPACITY_EXCEEDED: 120 < 200", a["rejected_options"])
        self.assertEqual(audit(case, v1, base), [])

    def test_cancelled_when_220_seat_room_is_unaffordable(self):
        case, base = self.first_plan(20000)
        tight = base["summary"]["total_spend"] + 500                 # VBIG costs 4000 more than VORIG
        v1 = self.after_closure(case, base, tight)
        a = by_id(v1)["E1"]
        self.assertEqual(a["status"], "cancelled")
        self.assertIsNone(a["venue_id"])                             # never the cheap 120-seat room
        self.assertTrue(any("BUDGET_EXCEEDED" in r for r in a["reasons"]))
        self.assertTrue(any("CAPACITY_EXCEEDED: 120 < 200" in r for r in a["rejected_options"]))

    def test_cancelled_when_220_seat_room_is_also_unavailable(self):
        case, base = self.first_plan(20000)
        a = by_id(base)["E1"]
        st = State(20000, {"VORIG": a["start"] - 1, "VBIG": a["start"] - 1})
        v1 = solve_version(case, st, a["start"] - 2, base, "V1", FAST)
        self.assertEqual(by_id(v1)["E1"]["status"], "cancelled")

class HistoryFreezing(unittest.TestCase):

    def test_started_event_keeps_cancelled_speaker(self):
        case = mk([
            {
                "speaker": "S1",
                "speaker_options": ["S1", "S2"]
            }
        ], T=8, L=8)

        base = v0(case)
        original = by_id(base)["E1"]

        tau = original["start"]

        state = State(case["budget"])
        apply_update(state, {
            "type": "speaker_cancellation",
            "speaker": "S1",
            "effective_time": tau
        })

        updated = solve_version(
            case, state, tau, base, "V1", FAST
        )

        event = by_id(updated)["E1"]

        self.assertEqual(event["status"], "completed")
        self.assertEqual(event["speaker_id"], "S1")
        self.assertEqual(event["start"], original["start"])
        self.assertEqual(event["venue_id"], original["venue_id"])
class Pruning(unittest.TestCase):
    def test_capacity_and_facility_reasons(self):
        case = mk([{"attendees": 200, "required_facilities": ["stage"]}],
                  [{"id": "A", "capacity": 120, "rent_per_hour": 1, "facilities": ["mic", "stage"]},
                   {"id": "B", "capacity": 300, "rent_per_hour": 1, "facilities": ["mic"]}])
        c, r = build_candidates(case, State(10 ** 6), -1, ["E1"], build_usage(case, {}), 10 ** 6)
        self.assertEqual(c["E1"], [])
        self.assertEqual(r["E1"]["venues"]["A"], "CAPACITY_EXCEEDED: 120 < 200")
        self.assertEqual(r["E1"]["venues"]["B"], "FACILITY_MISSING: stage")

    def test_day_boundary_starts_are_removed(self):
        case = mk([{"duration": 3}], T=8, L=4)
        c, _ = build_candidates(case, State(10 ** 6), -1, ["E1"], build_usage(case, {}), 10 ** 6)
        self.assertEqual(sorted({x["s"] for x in c["E1"]}), [0, 1, 4, 5])

    def test_starts_only_after_tau(self):
        case = mk([{}], T=8, L=8)
        c, _ = build_candidates(case, State(10 ** 6), 3, ["E1"], build_usage(case, {}), 10 ** 6)
        self.assertEqual(min(x["s"] for x in c["E1"]), 4)

    def test_closure_blocks_overlapping_windows_only(self):
        case = mk([{"duration": 2}], T=8, L=8)
        c, _ = build_candidates(case, State(10 ** 6, {"V1": 5}), -1, ["E1"], build_usage(case, {}), 10 ** 6)
        self.assertEqual(max(x["s"] for x in c["E1"]), 3)          # window [3,5) ends before unit 5

    def test_events_are_never_dropped_by_pruning(self):
        case = mk([{"attendees": 90}, {"attendees": 500}])
        c, _ = build_candidates(case, State(10 ** 6), -1, ["E1", "E2"], build_usage(case, {}), 10 ** 6)
        self.assertEqual(set(c), {"E1", "E2"})
        self.assertGreater(len(c["E1"]), 0)


class Constraints(unittest.TestCase):
    def test_back_to_back_events_share_a_venue(self):                # half-open intervals
        case = mk([{}, {}], T=4, L=4)
        v = v0(case)
        self.assertEqual(v["summary"]["events_running"], 2)
        self.assertEqual(audit(case, v), [])

    def test_venue_never_double_booked(self):
        case = mk([{} for _ in range(5)], T=12, L=12)
        v = v0(case)
        self.assertEqual(audit(case, v), [])
        self.assertEqual(v["summary"]["events_running"], 5)

    def test_single_volunteer_cannot_be_double_booked(self):
        vols = [{"id": "T1", "skills": ["Technical"], "max_hours": 8},
                {"id": "S1", "skills": ["Security"], "max_hours": 8},
                {"id": "S2", "skills": ["Security"], "max_hours": 8},
                {"id": "R1", "skills": ["Registration"], "max_hours": 8},
                {"id": "R2", "skills": ["Registration"], "max_hours": 8}]
        venues = [{"id": f"V{i}", "capacity": 100, "rent_per_hour": 100, "facilities": ["mic"]} for i in range(2)]
        case = mk([{}, {}], venues, vols, T=4, L=4)
        v = v0(case)
        self.assertEqual(v["summary"]["events_running"], 2)           # forced into different time slots
        a, b = (x for x in v["assignments"])
        self.assertTrue(a["end"] <= b["start"] or b["end"] <= a["start"])
        self.assertEqual(audit(case, v), [])

    def test_volunteer_hour_cap(self):
        vols = [{"id": "T1", "skills": ["Technical"], "max_hours": 4},
                {"id": "S1", "skills": ["Security"], "max_hours": 8},
                {"id": "R1", "skills": ["Registration"], "max_hours": 8}]
        case = mk([{"duration": 3}, {"duration": 3}], vols=vols)
        v = v0(case)
        self.assertEqual(v["summary"]["events_running"], 1)           # 3h + 3h would be 6h > 4h cap
        self.assertEqual(audit(case, v), [])

    def test_role_level_staffing_shortage_cancels_event(self):
        vols = [{"id": "T1", "skills": ["Technical"]}, {"id": "S1", "skills": ["Security"]},
                {"id": "R1", "skills": ["Registration"]}]
        case = mk([{"roles": {"Technical": 1, "Security": 2, "Registration": 1}}], vols=vols)
        v = v0(case)
        a = by_id(v)["E1"]
        self.assertEqual(a["status"], "cancelled")
        self.assertTrue(any("STAFFING_SHORT" in r for r in a["reasons"]))

    def test_volunteer_availability_window_respected(self):
        vols = [{"id": f"W{i}", "skills": [["Technical", "Security", "Registration"][i % 3]],
                 "available_windows": [[4, 8]]} for i in range(6)]
        case = mk([{"duration": 2}], vols=vols, T=8, L=8)
        v = v0(case)
        self.assertGreaterEqual(by_id(v)["E1"]["start"], 4)
        self.assertEqual(audit(case, v), [])

    def test_speaker_never_in_two_events_at_once(self):
        venues = [{"id": f"V{i}", "capacity": 100, "rent_per_hour": 100, "facilities": ["mic"]} for i in range(2)]
        case = mk([{"speaker": "S1"}, {"speaker": "S1"}], venues, T=4, L=4)
        v = v0(case)
        self.assertEqual(v["summary"]["events_running"], 2)
        self.assertEqual(audit(case, v), [])


class Budget(unittest.TestCase):
    def test_count_beats_priority_and_price(self):
        case = mk([{"base_cost": 2500, "priority": 4}, {"base_cost": 2500, "priority": 4},
                   {"base_cost": 6500, "priority": 1}], budget=7000)     # each event also pays rent 1000
        v = v0(case)
        self.assertEqual(v["summary"]["events_running"], 2)          # two cheap events beat one critical one
        self.assertEqual(by_id(v)["E3"]["status"], "cancelled")

    def test_priority_decides_when_counts_tie(self):
        case = mk([{"base_cost": 4000, "priority": 3}, {"base_cost": 4000, "priority": 1}], budget=5000)
        v = v0(case)
        self.assertEqual(by_id(v)["E2"]["status"], "scheduled")
        self.assertEqual(by_id(v)["E1"]["status"], "cancelled")

    def test_budget_boundary_exact_and_one_rupee_less(self):
        case = mk([{"base_cost": 4000}])
        exact = event_cost(case, case["events"][0], case["venues"][0])
        self.assertEqual(v0(mk([{"base_cost": 4000}], budget=exact))["summary"]["events_running"], 1)
        self.assertEqual(v0(mk([{"base_cost": 4000}], budget=exact - 1))["summary"]["events_running"], 0)

    def test_cheaper_adequate_venue_is_preferred(self):
        venues = [{"id": "BIG", "capacity": 300, "rent_per_hour": 2000, "facilities": ["mic"]},
                  {"id": "MID", "capacity": 100, "rent_per_hour": 500, "facilities": ["mic"]}]
        v = v0(mk([{"attendees": 80}], venues))
        self.assertEqual(by_id(v)["E1"]["venue_id"], "MID")

    def test_frozen_spend_counts_against_total_budget(self):
        case = mk([{"base_cost": 4000}, {"base_cost": 4000}], T=8, L=8, budget=100000)
        base = v0(case)
        first = min(base["assignments"], key=lambda a: a["start"])
        tau = first["start"]
        cut = first["cost"] + 100                                     # only the frozen event is affordable
        v1 = solve_version(case, State(cut), tau, base, "V1", FAST)
        self.assertEqual(v1["summary"]["events_completed"], 1)
        self.assertLessEqual(v1["summary"]["total_spend"], cut)
        self.assertEqual(audit(case, v1, base), [])

    def test_remaining_budget_mode_ignores_frozen_spend(self):
        case = mk([{"base_cost": 4000}, {"base_cost": 4000}], T=8, L=8, budget=100000, mode="remaining_for_upcoming")
        base = v0(case)
        first = min(base["assignments"], key=lambda a: a["start"])
        second = max(base["assignments"], key=lambda a: a["start"])
        v1 = solve_version(case, State(second["cost"] + 10), first["start"], base, "V1", FAST)
        self.assertEqual(v1["summary"]["events_running"], 2)

    def test_frozen_overspend_is_flagged(self):
        case = mk([{"base_cost": 4000}, {"base_cost": 4000}], T=8, L=8, budget=100000)
        base = v0(case)
        first = min(base["assignments"], key=lambda a: a["start"])
        v1 = solve_version(case, State(10), first["start"], base, "V1", FAST)
        self.assertTrue(v1["summary"]["frozen_overspend"])
        self.assertEqual(v1["summary"]["events_running"], 1)          # only the frozen one remains


class Freezing(unittest.TestCase):
    def two_event_plan(self):
        venues = [{"id": f"V{i}", "capacity": 100, "rent_per_hour": 100 * (i + 1), "facilities": ["mic"]}
                  for i in range(3)]
        case = mk([{"duration": 1}, {"duration": 1}], venues, T=8, L=8)
        base = v0(case)
        return case, base

    def force_plan(self, case, items):
        """Builds a previous-version dict with chosen (event, venue, start); volunteers come from the solver."""
        base = v0(case)
        pool = base["assignments"][0]["volunteers"]
        out = []
        for eid, vid, s in items:
            e = next(x for x in case["events"] if x["id"] == eid)
            v = next(x for x in case["venues"] if x["id"] == vid)
            out.append({"event_id": eid, "name": e["name"], "priority": e["priority"], "attendees": e["attendees"],
                        "status": "scheduled", "venue_id": vid, "start": s, "end": s + e["duration"],
                        "duration": e["duration"], "speaker_id": e.get("speaker"), "volunteers": pool,
                        "cost": event_cost(case, e, v), "moved_from": None, "reasons": [], "rejected_options": []})
        return {"version": "V0", "tau": -1, "budget": case["budget"], "assignments": out,
                "summary": {}, "closed_venues": {}, "cancelled_speakers": {}}

    def test_event_starting_exactly_at_tau_is_frozen_even_if_its_venue_closes(self):
        case, _ = self.two_event_plan()
        prev = self.force_plan(case, [("E1", "V0", 5), ("E2", "V0", 6)])
        v1 = solve_version(case, State(10 ** 6, {"V0": 5}), 5, prev, "V1", FAST)
        a = by_id(v1)
        self.assertEqual((a["E1"]["status"], a["E1"]["venue_id"], a["E1"]["start"]), ("completed", "V0", 5))
        self.assertEqual(a["E2"]["status"], "moved")                  # start 6 > tau -> must leave closed V0
        self.assertNotEqual(a["E2"]["venue_id"], "V0")
        self.assertIn("PREVIOUS_VENUE_CLOSED: V0 closed from unit 5", a["E2"]["reasons"])
        self.assertEqual(audit(case, v1, prev), [])

    def test_frozen_event_blocks_resources_for_others(self):
        case, _ = self.two_event_plan()
        prev = self.force_plan(case, [("E1", "V0", 5), ("E2", "V1", 6)])
        v1 = solve_version(case, State(10 ** 6, {"V1": 6}), 5, prev, "V1", FAST)
        a = by_id(v1)
        self.assertFalse(a["E2"]["venue_id"] == "V0" and a["E2"]["start"] == 5)
        self.assertEqual(audit(case, v1, prev), [])

    def test_previously_cancelled_events_stay_cancelled(self):
        case = mk([{"attendees": 999}, {}])
        base = v0(case)
        self.assertEqual(by_id(base)["E1"]["status"], "cancelled")
        v1 = solve_version(case, State(10 ** 6), 0, base, "V1", FAST)
        self.assertEqual(by_id(v1)["E1"]["status"], "cancelled")
        self.assertEqual(audit(case, v1, base), [])

    def test_unaffected_upcoming_events_keep_their_slot(self):
        case, base = self.two_event_plan()
        v1 = solve_version(case, State(10 ** 6), -1 + 0, base, "V1", FAST)
        for a in v1["assignments"]:
            p = by_id(base)[a["event_id"]]
            self.assertEqual((a["venue_id"], a["start"]), (p["venue_id"], p["start"]))


class Speakers(unittest.TestCase):
    def test_backup_speaker_replaces_cancelled_speaker(self):
        case = mk([{"speaker": "S1", "speaker_options": ["S1", "S2"]}])
        base = v0(case)
        st = State(10 ** 6, speaker_out_from={"S1": 0})
        v1 = solve_version(case, st, -1, base, "V1", FAST)
        a = by_id(v1)["E1"]
        self.assertEqual((a["status"], a["speaker_id"]), ("scheduled", "S2"))
        self.assertIn("SPEAKER_SUBSTITUTED: S1 -> S2", a["reasons"])

    def test_no_backup_cancels_after_speaker_leaves(self):
        case = mk([{"speaker": "S1"}], T=8, L=8)
        base = v0(case)
        s = by_id(base)["E1"]["start"]
        v1 = solve_version(case, State(10 ** 6, speaker_out_from={"S1": 0}), -1, base, "V1", FAST)
        a = by_id(v1)["E1"]
        self.assertEqual(a["status"], "cancelled")
        self.assertTrue(any("SPEAKER_UNAVAILABLE" in r for r in a["reasons"]))

    def test_speaker_cancellation_only_affects_later_units(self):
        case = mk([{"speaker": "S1", "duration": 1}], T=8, L=8)
        v1 = solve_version(case, State(10 ** 6, speaker_out_from={"S1": 3}), -1, None, "V0", FAST)
        self.assertLess(by_id(v1)["E1"]["start"], 3)


class Contracts(unittest.TestCase):
    def test_apply_update_changes_state(self):
        s = State(500000)
        self.assertEqual(apply_update(s, {"type": "speaker_cancellation", "speaker": "S3", "effective_time": 7}), 7)
        self.assertEqual(s.speaker_out_from, {"S3": 7})
        apply_update(s, {"type": "venue_closure", "venues": ["V1", "V2"], "effective_time": 9})
        self.assertEqual(s.venue_closed_from, {"V1": 9, "V2": 9})
        apply_update(s, {"type": "sponsor_withdrawal", "budget_reduction_pct": 30, "effective_time": 12})
        self.assertEqual(s.budget, 350000)

    def test_extra_stage_hook_for_person_2(self):
        case = mk([{"duration": 1}, {"duration": 1}], T=8, L=8)

        def earliest(ctx):                                           # example Stage 4: prefer early starts
            expr = sum(ctx["cands"][e][i]["s"] * var for (e, i), var in ctx["x"].items())
            return ("stage4_early_starts", "min", expr)
        v = solve_version(case, State(10 ** 6), -1, None, "V0", {**FAST, "extra_stages": [earliest]})
        self.assertEqual([s["stage"] for s in v["solver"]["stages"]][-1], "stage4_early_starts")
        self.assertEqual(sorted(a["start"] for a in v["assignments"]), [0, 1])   # one venue, 1h each
        self.assertEqual(audit(case, v), [])

    def test_output_is_json_serialisable_and_complete(self):
        v = v0(mk([{}]))
        json.dumps(v)
        for k in ("assignments", "summary", "solver", "tau", "budget"):
            self.assertIn(k, v)
        for k in ("total_spend", "remaining_funds", "unassigned_volunteers"):
            self.assertIn(k, v["summary"])

    def test_same_input_gives_same_objective_values(self):
        case = mk([{"base_cost": 3000}, {"base_cost": 5000}, {"base_cost": 4000}], budget=9000)
        a, b = v0(case), v0(case)
        self.assertEqual([s["value"] for s in a["solver"]["stages"]], [s["value"] for s in b["solver"]["stages"]])


if __name__ == "__main__":
    unittest.main(verbosity=2)
