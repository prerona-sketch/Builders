# validate.py
import json, sys
from pydantic import ValidationError
from schemas import OptimizationRequest, OptimizationResponse

VOL_RATE = 200   # per volunteer per slot. Agree this formula with Person 1
TOL = 0.01
WARNINGS = []


# ---------- TIME CHECKS ----------
def check_time(req, resp):
    errs = []
    spd = req.time.slots_per_day
    total = req.time.days * spd
    events = {e.id: e for e in req.events}

    if not 0 <= resp.now < total:
        errs.append(("now", f"now={resp.now} outside 0..{total - 1}"))

    for ev in resp.events:
        if ev.status == "CANCELLED" or ev.slot is None or ev.id not in events:
            continue
        end = ev.slot + events[ev.id].duration
        if end > total:
            errs.append((ev.id, f"ends at {end}, past festival end {total}"))
        if ev.slot // spd != (end - 1) // spd:
            errs.append((ev.id, "crosses a day boundary"))
    return errs


# ---------- EVENT CHECKS ----------
def check_events(req, resp):
    errs = []
    inputs = {e.id: e for e in req.events}
    venues = {v.id: v for v in req.venues}
    seen = set()

    for ev in resp.events:
        if ev.id not in inputs:
            errs.append((ev.id, "event not in input"))
            continue
        if ev.id in seen:
            errs.append((ev.id, "duplicate event in output"))
        seen.add(ev.id)

        if ev.status == "CANCELLED":
            if ev.slot is not None or ev.venue is not None or ev.cost != 0 or ev.volunteers:
                errs.append((ev.id, "cancelled event has slot, venue, cost or volunteers"))
            continue

        e = inputs[ev.id]
        if ev.slot is None or ev.venue is None:
            errs.append((ev.id, "scheduled event missing slot or venue"))
            continue

        if ev.status == "COMPLETED" and ev.slot > resp.now:
            errs.append((ev.id, "marked COMPLETED but starts after now"))
        if ev.status == "SCHEDULED" and ev.slot <= resp.now:
            errs.append((ev.id, "marked SCHEDULED but has already started"))

        if len(ev.volunteers) < e.min_staff:
            errs.append((ev.id, f"{len(ev.volunteers)} volunteers < min_staff {e.min_staff}"))

        if ev.venue in venues:
            expected = (venues[ev.venue].cost_per_slot * e.duration
                        + e.base_cost
                        + VOL_RATE * len(ev.volunteers) * e.duration)
            if abs(ev.cost - expected) > TOL:
                errs.append((ev.id, f"cost {ev.cost} != expected {expected}"))

    for eid in sorted(set(inputs) - seen):
        errs.append((eid, "missing from output"))
    return errs


# ---------- VENUE CHECKS ----------
def check_venues(req, resp):
    errs = []
    events = {e.id: e for e in req.events}
    venues = {v.id: v for v in req.venues}

    upd_closed, upd_from = set(), None
    if req.update and req.update.type == "venue_close":
        upd_closed = set(req.update.venues or [])
        upd_from = req.update.at_slot

    used = {}
    for ev in resp.events:
        if ev.status == "CANCELLED" or ev.id not in events or ev.slot is None:
            continue
        e = events[ev.id]

        if ev.venue not in venues:
            errs.append((ev.id, f"venue {ev.venue} not in input"))
            continue
        v = venues[ev.venue]

        if v.capacity < e.attendance:
            errs.append((ev.id, f"{v.id} seats {v.capacity} < attendance {e.attendance}"))

        occupied = range(ev.slot, ev.slot + e.duration)

        for t in occupied:
            if t in v.closed_slots:
                errs.append((ev.id, f"{v.id} closed at slot {t}"))
                break
        if ev.venue in upd_closed and ev.slot > upd_from:
            errs.append((ev.id, f"{v.id} closed by update from slot {upd_from}"))

        for t in occupied:
            other = used.get((ev.venue, t))
            if other and other != ev.id:
                errs.append((ev.id, f"{ev.venue} also used by {other} at slot {t}"))
                break
            used[(ev.venue, t)] = ev.id
    return errs


# ---------- SPEAKER CHECKS ----------
def check_speakers(req, resp):
    errs = []
    events = {e.id: e for e in req.events}
    speakers = {s.id: s for s in req.speakers}   # may be empty: info is optional

    cancelled, cancel_from = None, None
    if req.update and req.update.type == "speaker_cancel":
        cancelled = req.update.speaker
        cancel_from = req.update.at_slot

    used = {}
    for ev in resp.events:
        if ev.status == "CANCELLED" or ev.id not in events or ev.slot is None:
            continue
        e = events[ev.id]
        if not e.speaker:
            continue
        spk = getattr(ev, "speaker", None) or e.speaker          # substitute, if the plan names one
        if spk != e.speaker and spk not in e.backup_speakers:
            errs.append((ev.id, f"speaker {spk} is neither the booked speaker nor a listed backup"))
        occupied = range(ev.slot, ev.slot + e.duration)

        s = speakers.get(spk)
        if s:
            for t in occupied:
                if t in s.unavailable_slots:
                    errs.append((ev.id, f"speaker {spk} unavailable at slot {t}"))
                    break

        if spk == cancelled and ev.slot > cancel_from:
            errs.append((ev.id, f"speaker {spk} cancelled from slot {cancel_from}"))

        for t in occupied:
            other = used.get((spk, t))
            if other and other != ev.id:
                errs.append((ev.id, f"speaker {spk} also in {other} at slot {t}"))
                break
            used[(spk, t)] = ev.id
    return errs


# ---------- VOLUNTEER CHECKS ----------
def check_volunteers(req, resp):
    errs = []
    events = {e.id: e for e in req.events}
    vols = {w.id: w for w in req.volunteers}

    used = {}
    hours = {}

    for ev in resp.events:
        if ev.status == "CANCELLED" or ev.id not in events or ev.slot is None:
            continue
        e = events[ev.id]
        occupied = range(ev.slot, ev.slot + e.duration)

        for vid in ev.volunteers:
            if vid not in vols:
                errs.append((ev.id, f"volunteer {vid} not in input"))
                continue
            w = vols[vid]

            missing = [t for t in occupied if t not in w.available_slots]
            if missing:
                errs.append((ev.id, f"{vid} not available at slot {missing[0]}"))

            for t in occupied:
                other = used.get((vid, t))
                if other and other != ev.id:
                    errs.append((ev.id, f"{vid} also in {other} at slot {t}"))
                    break
                used[(vid, t)] = ev.id

            hours[vid] = hours.get(vid, 0) + e.duration

    for vid, h in hours.items():
        if vid in vols and h > vols[vid].max_hours:
            errs.append((vid, f"works {h}h > max_hours {vols[vid].max_hours}"))

    # Unassigned = no SCHEDULED (upcoming) duty. Completed work does not count as current duty.
    busy = {vid for ev in resp.events
            if ev.status == "SCHEDULED" for vid in ev.volunteers}
    expected = set(vols) - busy
    listed = set(resp.unassigned_volunteers)

    for vid in sorted(listed - expected):
        errs.append(("unassigned_volunteers", f"{vid} listed as unassigned but has upcoming duty (or is unknown)"))
    for vid in sorted(expected - listed):
        errs.append(("unassigned_volunteers", f"{vid} has no upcoming duty but is missing from unassigned_volunteers"))
    return errs


# ---------- MONEY CHECKS ----------
def check_money(req, resp):
    errs = []
    base = req.budget
    if req.update and req.update.type == "budget_change":
        base = req.update.new_budget

    if resp.usable_budget is None:
        usable = base
        WARNINGS.append("usable_budget missing, using the request budget")
    else:
        usable = resp.usable_budget
        if abs(usable - base) > TOL:
            WARNINGS.append(f"usable_budget {usable} differs from request budget {base}")

    event_total = sum(ev.cost for ev in resp.events)
    if abs(resp.total_spend - event_total) > TOL:
        errs.append(("total_spend", f"{resp.total_spend} != sum of event costs {event_total}"))
    if abs(resp.total_spend + resp.remaining_funds - usable) > TOL:
        errs.append(("ledger", f"spend {resp.total_spend} + remaining {resp.remaining_funds} != {usable}"))
    if resp.total_spend > usable + TOL:
        errs.append(("budget", f"spend {resp.total_spend} exceeds budget {usable}"))
    return errs


# ---------- UPDATE CHECKS ----------
def check_updates(req, resp):
    errs = []
    if req.update and resp.now != req.update.at_slot:
        errs.append(("now", f"now={resp.now} but update happens at slot {req.update.at_slot}"))
    return errs


# ---------- HISTORY CHECKS (frozen events) ----------
def check_history(req, resp):
    errs = []
    prev = req.current_schedule
    if prev is None:                        # V0: nothing to compare
        return errs
    if resp.now < prev.now:
        errs.append(("now", f"now went backwards: {prev.now} -> {resp.now}"))
    if resp.version <= prev.version:
        errs.append(("version", f"version {resp.version} is not after {prev.version}"))

    new = {ev.id: ev for ev in resp.events}
    for old in prev.events:
        if old.status == "CANCELLED" or old.slot is None or old.slot > resp.now:
            continue                        # not frozen
        cur = new.get(old.id)
        if cur is None:
            errs.append((old.id, "frozen event missing from output"))
        elif cur.status == "CANCELLED":
            errs.append((old.id, "frozen event was cancelled"))
        elif (cur.slot, cur.venue, set(cur.volunteers), cur.cost) != \
             (old.slot, old.venue, set(old.volunteers), old.cost):
            errs.append((old.id, "frozen event was changed"))
    return errs


# ---------- CHANGE LOG CHECKS ----------
def check_change_log(req, resp):
    errs = []
    prev = req.current_schedule
    if prev is None:                        # V0: no previous version to diff
        return errs

    old = {ev.id: ev for ev in prev.events}
    new = {ev.id: ev for ev in resp.events}
    req_events = {e.id: e for e in req.events}

    actual = {}                             # event id -> acceptable log actions
    for eid, n in new.items():
        o = old.get(eid)
        if o is None:
            continue
        if o.status != "CANCELLED" and n.status == "CANCELLED":
            actual[eid] = {"CANCELLED"}
        elif o.status == "CANCELLED" and n.status != "CANCELLED":
            actual[eid] = {"REINSTATED"}
        elif o.status != "CANCELLED" and (o.slot, o.venue) != (n.slot, n.venue):
            actual[eid] = {"MOVED", "RELOCATED"}
        elif o.status != "CANCELLED" and set(o.volunteers) != set(n.volunteers):
            actual[eid] = {"RESTAFFED"}
        elif o.status != "CANCELLED" and ((getattr(o, "speaker", None) or req_events[eid].speaker)
                                          != (getattr(n, "speaker", None) or req_events[eid].speaker)):
            actual[eid] = {"RESTAFFED"}

    logged = {}                             # event id -> actions in the log
    for item in resp.change_log:
        if item.action != "UNCHANGED":
            logged.setdefault(item.event, set()).add(item.action)

    for eid, actions in actual.items():     # every change has a log row
        if not (logged.get(eid, set()) & actions):
            errs.append((eid, f"changed but log has no {'/'.join(sorted(actions))} row"))
    for eid, actions in logged.items():     # every log row is a real change
        if eid not in actual:
            errs.append((eid, f"log says {'/'.join(sorted(actions))} but nothing changed"))

    # cost_delta: warning only until agreed with Person 1
    for item in resp.change_log:
        if item.action in ("MOVED", "RELOCATED") and item.event in old and item.event in new:
            real = new[item.event].cost - old[item.event].cost
            if abs(item.cost_delta - real) > TOL:
                WARNINGS.append(f"{item.event}: cost_delta {item.cost_delta} but real change is {real}")
    return errs


# ---------- REGISTER CHECKS ----------
CHECKS = {
    "time": check_time,
    "events": check_events,
    "venues": check_venues,
    "speakers": check_speakers,
    "volunteers": check_volunteers,
    "money": check_money,
    "updates": check_updates,
    "history": check_history,
    "change_log": check_change_log,
}


# ---------- RUNNER ----------
def main(input_path, output_path):
    try:
        req = OptimizationRequest(**json.load(open(input_path)))
        resp = OptimizationResponse(**json.load(open(output_path)))
    except ValidationError as e:
        print("FAIL schema:", e)
        sys.exit(1)

    failed_ids, any_fail = set(), False
    for name, fn in CHECKS.items():
        errs = fn(req, resp)
        print("PASS" if not errs else "FAIL", name)
        for eid, msg in errs:
            print(f"   {eid}: {msg}")
        failed_ids |= {eid for eid, _ in errs}
        any_fail |= bool(errs)

    for w in WARNINGS:
        print("WARN", w)

    counted = [ev.id for ev in resp.events
               if ev.status != "CANCELLED" and ev.id not in failed_ids]
    print(f"Events that count as completed: {len(counted)}")
    sys.exit(1 if any_fail else 0)


if __name__ == "__main__":
    if len(sys.argv) != 3:
        print("usage: python validate.py <input.json> <output.json>")
        sys.exit(2)
    main(sys.argv[1], sys.argv[2])