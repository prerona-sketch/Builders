"""End-to-end API tests.  Run:  python -m unittest -v test_api   (about 1 minute)"""
import copy
import json
import os
import unittest

from fastapi.testclient import TestClient

import validate
from adapter import DEFAULT_ORDER, PROFILES, n_errors
from demo_data import build_demo
from demo_runner import run_demo
from main import app

HERE = os.path.dirname(os.path.abspath(__file__))
client = TestClient(app)


def mini(events, venues, vols=24, budget=10 ** 6, **kw):
    return {"budget": budget, "budget_is_remaining": False, "time": {"days": 3, "slots_per_day": 8},
            "venues": venues, "events": events,
            "volunteers": [{"id": f"W{i}", "available_slots": list(range(24)), "max_hours": 8} for i in range(vols)],
            "speakers": [{"id": "S1", "unavailable_slots": []}], "current_schedule": None, "update": None, **kw}


def ev(i, **kw):
    d = {"id": f"E{i}", "name": f"Event {i}", "attendance": 50, "priority": 2, "duration": 2, "min_staff": 3,
         "base_cost": 3000, "speaker": None}
    d.update(kw)
    return d


def ven(i, cap=100, cost=500, **kw):
    return {"id": f"V{i}", "capacity": cap, "cost_per_slot": cost, "closed_slots": [], **kw}


def post(body, **params):
    r = client.post("/api/v1/optimize", json=body, params=params)
    return r


class Basics(unittest.TestCase):
    def test_optimizer_profiles_follow_requirements_order(self):
        expected = ["weighted", "stability", "cost", "extra"]

        self.assertEqual(DEFAULT_ORDER, expected)
        self.assertEqual(
            PROFILES,
            {"requirements_compliant": expected}
        )
        self.assertEqual(
            client.get("/api/v1/profiles").json(),
            PROFILES
        )
    def test_health_and_demo(self):
        self.assertEqual(client.get("/health").json(), {"status": "ok"})
        d = client.get("/api/v1/demo").json()
        self.assertEqual(len(d["request"]["events"]), 30)
        self.assertEqual(len(d["updates"]), 3)

    def test_bad_input_is_rejected_with_422(self):
        bad = json.load(open(os.path.join(HERE, "bad_input.json"), encoding="utf-8"))
        self.assertEqual(post(bad).status_code, 422)

    def test_organisers_tiny_sample_gives_cancelled_event_not_a_crash(self):
        r = post(json.load(open(os.path.join(HERE, "sample_input.json"))))
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["events"][0]["status"], "CANCELLED")       # 200 people, only a 120-seat venue

    def test_headers_report_engine_and_validation(self):
        r = post(mini([ev(1)], [ven(1)]))
        self.assertEqual(r.status_code, 200)
        self.assertIn(r.headers["x-engine"], ("cp-sat", "greedy"))
        self.assertEqual(r.headers["x-validator-errors"], "0")

    def test_preferred_slot_is_kept_when_feasible(self):
        r = post(mini([ev(1, preferred_slot=9), ev(2, preferred_slot=13)], [ven(1)])).json()
        self.assertEqual({e["id"]: e["slot"] for e in r["events"]}, {"E1": 9, "E2": 13})

    def test_cost_formula_matches_validator_rate(self):
        r = post(mini([ev(1, duration=2, min_staff=3, base_cost=3000)], [ven(1, cost=500)])).json()
        self.assertEqual(r["events"][0]["cost"], 500 * 2 + 3000 + validate.VOL_RATE * 3 * 2)

    def test_extension_fields_roles_facilities_skills(self):
        vols = [{"id": "T1", "available_slots": list(range(24)), "skills": ["Technical"]},
                {"id": "S1", "available_slots": list(range(24)), "skills": ["Security"]},
                {"id": "S2", "available_slots": list(range(24)), "skills": ["Security"]}]
        body = mini([ev(1, roles={"Technical": 1, "Security": 2}, required_facilities=["stage"])],
                    [ven(1), ven(2, facilities=["stage"])])
        body["volunteers"] = vols
        r = post(body).json()
        self.assertEqual(r["events"][0]["venue"], "V2")                       # only V2 has a stage
        self.assertEqual(sorted(r["events"][0]["volunteers"]), ["S1", "S2", "T1"])


class DemoWorkshop(unittest.TestCase):
    """The 200-person workshop loses its room; replacements seat 120 and 220."""

    def base(self, budget=10 ** 6):
        venues = [ven(1, 250, 1000), ven(2, 120, 400), ven(3, 220, 3000)]
        venues[2]["closed_slots"] = list(range(0, 24))                       # V3 unusable at first -> plan lands in V1
        b = mini([ev(1, attendance=200, base_cost=5000, preferred_slot=9)], venues, budget=budget)
        first = post(b).json()
        self.assertEqual(first["events"][0]["venue"], "V1")
        b["venues"][2]["closed_slots"] = []
        return b, first

    def test_moves_to_220_seats_and_logs_why_120_was_rejected(self):
        b, first = self.base()
        b["current_schedule"], b["update"] = first, {"at_slot": 3, "type": "venue_close", "venues": ["V1"]}
        r = post(b).json()
        e = r["events"][0]
        self.assertEqual((e["status"], e["venue"]), ("SCHEDULED", "V3"))
        log = r["change_log"][0]
        self.assertEqual((log["action"], log["reason_code"]), ("RELOCATED", "VENUE_CLOSED"))
        self.assertIn("V2 rejected, capacity 120 < 200", log["reason"])

    def test_cancelled_not_put_in_120_seats_when_220_unaffordable(self):
        b, first = self.base()
        b["current_schedule"], b["update"] = first, {"at_slot": 3, "type": "venue_close", "venues": ["V1"]}
        b["budget"] = int(first["total_spend"]) + 500                      # V3 costs ~4000 more
        r = post(b).json()
        self.assertEqual(r["events"][0]["status"], "CANCELLED")
        self.assertEqual(r["change_log"][0]["action"], "CANCELLED")

    def test_budget_increase_reinstates_cancelled_event(self):
        b, first = self.base()
        b["current_schedule"], b["update"] = first, {"at_slot": 3, "type": "venue_close", "venues": ["V1"]}
        b["budget"] = int(first["total_spend"]) + 500
        cancelled = post(b).json()
        b2 = copy.deepcopy(b)
        b2["venues"][0]["closed_slots"] = list(range(4, 24))
        b2["current_schedule"] = cancelled
        b2["update"] = {"at_slot": 4, "type": "budget_change", "new_budget": 10 ** 6}
        r = post(b2).json()
        self.assertEqual(r["events"][0]["status"], "SCHEDULED")
        self.assertEqual(r["change_log"][0]["action"], "REINSTATED")


class BackupSpeaker(unittest.TestCase):
    def _flow(self, backups):
        sp = [{"id": "S1", "unavailable_slots": []}, {"id": "S2", "unavailable_slots": []}]
        body = mini([ev(1, speaker="S1", backup_speakers=backups, preferred_slot=2, duration=1)], [ven(1)], speakers=sp)
        v1 = post(body).json()
        body2 = copy.deepcopy(body)
        body2["current_schedule"] = v1
        body2["update"] = {"at_slot": 0, "type": "speaker_cancel", "speaker": "S1"}
        body2["speakers"][0]["unavailable_slots"] = list(range(24))
        return body2, post(body2)

    def test_backup_speaker_saves_event_and_is_logged(self):
        body, r = self._flow(["S2"])
        j = r.json()
        self.assertEqual(j["events"][0]["status"], "SCHEDULED")
        self.assertEqual(j["events"][0]["speaker"], "S2")
        self.assertEqual([(c["event"], c["reason_code"]) for c in j["change_log"]], [("E1", "SPEAKER_SUBSTITUTED")])
        self.assertEqual(r.headers["X-Validator-Errors"], "0")

    def test_no_backup_cancels_event(self):
        body, r = self._flow([])
        j = r.json()
        self.assertEqual(j["events"][0]["status"], "CANCELLED")
        self.assertNotIn("speaker", j["events"][0])

    def test_plain_output_has_no_speaker_key(self):
        v1 = post(mini([ev(1, speaker="S1")], [ven(1)])).json()
        self.assertNotIn("speaker", v1["events"][0])


class FullFlow(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.out = run_demo(time_budget=30)

    def test_every_version_passes_validate_py(self):
        for step, req, resp, meta, chk in self.out:
            self.assertEqual(n_errors(chk), 0, (resp.version, chk))

    def test_final_budget_cut_respected(self):
        resp = self.out[-1][2]
        self.assertLessEqual(resp.total_spend, 350000)
        self.assertGreater(sum(e.status == "CANCELLED" for e in resp.events), 0)

    def test_completed_events_never_change(self):
        for (s0, r0, p0, *_), (s1, r1, p1, *_) in zip(self.out, self.out[1:]):
            old = {e.id: e for e in p0.events}
            for e in p1.events:
                o = old[e.id]
                if o.status != "CANCELLED" and o.slot <= p1.now:
                    self.assertEqual((e.slot, e.venue, set(e.volunteers), e.cost), (o.slot, o.venue, set(o.volunteers), o.cost))

    def test_every_change_is_logged_with_a_reason(self):
        for _, _, resp, _, _ in self.out[1:]:
            for item in resp.change_log:
                self.assertTrue(item.reason_code and item.reason)

    def test_validate_endpoint_accepts_good_and_rejects_tampered(self):
        _, req, resp, _, _ = self.out[1]
        body = {"request": json.loads(req.model_dump_json()), "response": json.loads(resp.model_dump_json())}
        self.assertTrue(client.post("/api/v1/validate", json=body).json()["passed"])
        bad = copy.deepcopy(body)
        live = [e for e in bad["response"]["events"] if e["status"] == "SCHEDULED"]
        live[1]["slot"], live[1]["venue"] = live[0]["slot"], live[0]["venue"]    # force a double booking
        res = client.post("/api/v1/validate", json=bad).json()
        self.assertFalse(res["passed"])

    def test_greedy_fallback_alone_is_valid(self):
        d = build_demo()
        r = post(d["request"], force_fallback=True)
        self.assertEqual(r.headers["x-engine"], "greedy")
        self.assertEqual(r.headers["x-validator-errors"], "0")
        first = r.json()
        self.assertGreater(sum(e["status"] != "CANCELLED" for e in first["events"]), 15)
        body = copy.deepcopy(d["request"])
        body["current_schedule"], body["update"] = first, d["updates"][0]
        r2 = post(body, force_fallback=True)
        self.assertEqual(r2.headers["x-validator-errors"], "0")


if __name__ == "__main__":
    unittest.main(verbosity=2)
