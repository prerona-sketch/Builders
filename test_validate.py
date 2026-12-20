"""Tests for validate.py and the schema's rejections.

Fixtures: output/V{n}_request.json + output/V{n}.json (made by gen_outputs.py).
Every broken case copies a valid version, breaks ONE rule, and checks that the right check fails.
"""
import copy
import json
import os
import subprocess
import sys

import pytest
from pydantic import ValidationError

import validate
from schemas import OptimizationRequest, OptimizationResponse

HERE = os.path.dirname(os.path.abspath(__file__))
OUT = os.path.join(HERE, "output")


def load(n):
    return (json.load(open(os.path.join(OUT, f"V{n}_request.json"))),
            json.load(open(os.path.join(OUT, f"V{n}.json"))))


def run(req, resp):
    """Runs every check; returns {check name: [(id, message), ...]}."""
    validate.WARNINGS.clear()
    r, s = OptimizationRequest(**req), OptimizationResponse(**resp)
    return {name: fn(r, s) for name, fn in validate.CHECKS.items()}


def failing(res):
    return {name for name, errs in res.items() if errs}


def messages(res, name):
    return " | ".join(m for _, m in res[name])


def refit(resp):
    """Recompute the ledger after a mutation so only the rule under test is broken."""
    resp["total_spend"] = round(sum(e["cost"] for e in resp["events"]), 2)
    resp["remaining_funds"] = round(resp["usable_budget"] - resp["total_spend"], 2)


def by_id(items):
    return {i["id"]: i for i in items}


def scheduled(resp):
    return [e for e in resp["events"] if e["status"] == "SCHEDULED"]


# ---------------------------------------------------------------- valid versions
@pytest.mark.parametrize("n", [1, 2, 3, 4])
def test_every_demo_version_passes_all_checks(n):
    assert failing(run(*load(n))) == set()


def test_nine_checks_are_registered():
    assert set(validate.CHECKS) == {"time", "events", "venues", "speakers", "volunteers", "money",
                                    "updates", "history", "change_log"}


# ---------------------------------------------------------------- broken rules (validator level)
def test_capacity_too_small():
    req, resp = load(2)
    small = min(req["venues"], key=lambda v: v["capacity"])
    ev = next(e for e in scheduled(resp) if by_id(req["events"])[e["id"]]["attendance"] > small["capacity"])
    ev["venue"] = small["id"]
    assert "venues" in failing(run(req, resp))
    assert "seats" in messages(run(req, resp), "venues")


def test_two_events_in_one_room_at_once():
    req, resp = load(2)
    a, b = scheduled(resp)[0], next(e for e in scheduled(resp)[1:] if e["venue"] != scheduled(resp)[0]["venue"])
    b["slot"], b["venue"] = a["slot"], a["venue"]
    assert "also used by" in messages(run(req, resp), "venues")


def test_volunteer_in_two_events_at_once():
    req, resp = load(2)
    a = scheduled(resp)[0]
    b = next(e for e in scheduled(resp)[1:] if e["venue"] != a["venue"] and a["volunteers"][0] not in e["volunteers"])
    b["slot"] = a["slot"]
    b["volunteers"][0] = a["volunteers"][0]
    assert "also in" in messages(run(req, resp), "volunteers")


def test_volunteer_not_available():
    req, resp = load(2)
    ev = scheduled(resp)[0]
    vid = ev["volunteers"][0]
    vol = by_id(req["volunteers"])[vid]
    vol["available_slots"] = [s for s in vol["available_slots"] if s != ev["slot"]]
    assert "not available" in messages(run(req, resp), "volunteers")


def test_understaffed_event():
    req, resp = load(2)
    ev = next(e for e in scheduled(resp) if by_id(req["events"])[e["id"]]["min_staff"] >= 2)
    ev["volunteers"] = ev["volunteers"][: by_id(req["events"])[ev["id"]]["min_staff"] - 1]
    assert "min_staff" in messages(run(req, resp), "events")


def test_wrong_event_cost_but_consistent_ledger():
    req, resp = load(2)
    scheduled(resp)[0]["cost"] += 1000
    refit(resp)
    assert failing(run(req, resp)) == {"events"}


def test_event_dropped_from_output():
    req, resp = load(2)
    resp["events"] = resp["events"][1:]
    refit(resp)
    assert "missing from output" in messages(run(req, resp), "events")


def test_status_does_not_match_time():
    req, resp = load(2)
    ev = scheduled(resp)[0]
    ev["status"] = "COMPLETED"                      # starts after now, so it cannot be completed yet
    assert "COMPLETED" in messages(run(req, resp), "events")


def test_now_outside_festival():
    req, resp = load(2)
    resp["now"] = 24
    assert "time" in failing(run(req, resp))


def test_unassigned_list_is_missing_a_volunteer():
    req, resp = load(2)
    resp["unassigned_volunteers"].pop()
    assert "missing from unassigned_volunteers" in messages(run(req, resp), "volunteers")


def test_closed_venue_used_after_update():
    req, resp = load(3)                             # V3 = venues V05 and V03 close at slot 9
    upd = req["update"]
    ev = next(e for e in scheduled(resp) if e["slot"] > upd["at_slot"] and e["venue"] not in upd["venues"])
    ev["venue"] = upd["venues"][0]
    assert "closed" in messages(run(req, resp), "venues")


def test_cancelled_speaker_scheduled_again():
    req, resp = load(2)                             # V2 = speaker S3 cancels at slot 5; backups take over
    events = by_id(req["events"])
    ev = next(e for e in resp["events"] if e["status"] == "SCHEDULED" and e["slot"] > 5
              and events[e["id"]]["speaker"] == "S3")
    ev["speaker"] = "S3"                            # put the cancelled speaker back on an upcoming event
    assert "cancelled from slot" in messages(run(req, resp), "speakers")


def test_substitute_must_be_a_listed_backup():
    req, resp = load(2)
    events = by_id(req["events"])
    ev = next(e for e in resp["events"] if e["status"] == "SCHEDULED" and e["slot"] > 5
              and events[e["id"]]["speaker"] == "S3")
    ev["speaker"] = "S8" if "S8" not in events[ev["id"]]["backup_speakers"] else "S6"
    assert "neither the booked speaker nor a listed backup" in messages(run(req, resp), "speakers")


def test_frozen_event_was_changed():
    req, resp = load(3)
    old = next(e for e in req["current_schedule"]["events"]
               if e["status"] != "CANCELLED" and e["slot"] <= resp["now"])
    cur = by_id(resp["events"])[old["id"]]
    cur["venue"] = next(v["id"] for v in req["venues"] if v["id"] != old["venue"])
    assert "frozen event was changed" in messages(run(req, resp), "history")


def test_change_log_missing_rows():
    req, resp = load(3)
    resp["change_log"] = []
    assert "change_log" in failing(run(req, resp))


def test_change_log_row_for_event_that_did_not_change():
    req, resp = load(3)
    unchanged = next(e["id"] for e in resp["events"] if e["id"] not in {c["event"] for c in resp["change_log"]})
    resp["change_log"].append({"event": unchanged, "action": "MOVED", "reason_code": "X", "reason": "x", "cost_delta": 0})
    assert "nothing changed" in messages(run(req, resp), "change_log")


def test_update_time_must_match_now():
    req, resp = load(3)
    resp["now"] = resp["now"] + 1
    assert "updates" in failing(run(req, resp))


# ---------------------------------------------------------------- edge cases that must still pass
def test_budget_exactly_equal_to_spend_is_allowed():
    req, resp = load(2)
    resp["usable_budget"] = resp["total_spend"]
    resp["remaining_funds"] = 0
    assert "money" not in failing(run(req, resp))


# ---------------------------------------------------------------- schema rejections
def test_schema_rejects_duplicate_event_ids():
    _, resp = load(2)
    resp["events"].append(copy.deepcopy(resp["events"][0]))
    with pytest.raises(ValidationError):
        OptimizationResponse(**resp)


def test_schema_rejects_cancelled_event_with_volunteers():
    _, resp = load(4)
    ev = next(e for e in resp["events"] if e["status"] == "CANCELLED")
    ev["volunteers"] = ["A01"]
    with pytest.raises(ValidationError):
        OptimizationResponse(**resp)


def test_schema_rejects_wrong_total_spend():
    _, resp = load(2)
    resp["total_spend"] += 500
    with pytest.raises(ValidationError):
        OptimizationResponse(**resp)


def test_schema_rejects_overspend():
    _, resp = load(2)
    resp["usable_budget"] = resp["total_spend"] - 1
    resp["remaining_funds"] = -1
    with pytest.raises(ValidationError):
        OptimizationResponse(**resp)


def test_schema_rejects_nan_money():
    _, resp = load(2)
    resp["total_spend"] = float("nan")
    with pytest.raises(ValidationError):
        OptimizationResponse(**resp)


def test_schema_rejects_log_row_for_unknown_event():
    _, resp = load(3)
    resp["change_log"].append({"event": "E999", "action": "MOVED", "reason_code": "X", "reason": "x"})
    with pytest.raises(ValidationError):
        OptimizationResponse(**resp)


def test_schema_rejects_volunteer_both_assigned_and_unassigned():
    _, resp = load(2)
    resp["unassigned_volunteers"].append(scheduled(resp)[0]["volunteers"][0])
    with pytest.raises(ValidationError):
        OptimizationResponse(**resp)


def test_schema_accepts_closed_room_together_with_previous_plan():
    """A request may list a room as closed while the previous plan still used it: the solver repairs it."""
    req, _ = load(3)
    ev = next(e for e in req["current_schedule"]["events"] if e["status"] == "SCHEDULED")
    for v in req["venues"]:
        if v["id"] == ev["venue"]:
            v["closed_slots"] = [ev["slot"]]
    OptimizationRequest(**req)


# ---------------------------------------------------------------- command line
def test_cli_exit_codes(tmp_path):
    ok = subprocess.run([sys.executable, "validate.py", "sample_input.json", "sample_output.json"],
                        cwd=HERE, capture_output=True, text=True)
    assert ok.returncode == 0 and "PASS" in ok.stdout and "FAIL" not in ok.stdout

    req, resp = load(2)
    resp["events"] = resp["events"][1:]
    refit(resp)
    (tmp_path / "in.json").write_text(json.dumps(req))
    (tmp_path / "out.json").write_text(json.dumps(resp))
    bad = subprocess.run([sys.executable, os.path.join(HERE, "validate.py"), str(tmp_path / "in.json"),
                          str(tmp_path / "out.json")], cwd=HERE, capture_output=True, text=True)
    assert bad.returncode == 1 and "FAIL events" in bad.stdout
