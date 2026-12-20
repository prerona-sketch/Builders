"""Drives the demo festival through baseline + 3 updates exactly like a harness/the frontend would."""
import copy
from adapter import optimize, run_checks, n_errors
from demo_data import build_demo
from schemas import OptimizationRequest


def run_demo(profile=None, time_budget=25.0, verbose=False):
    d = build_demo()
    base = d["request"]
    closed, spk_un, cs, out = {}, {}, None, []
    for step in [None] + d["updates"]:
        req = copy.deepcopy(base)
        req["current_schedule"] = cs.model_dump() if cs else None
        req["update"] = step
        for v in req["venues"]:
            v["closed_slots"] = closed.get(v["id"], [])
        for s in req["speakers"]:
            s["unavailable_slots"] = spk_un.get(s["id"], [])
        if step and step["type"] == "budget_change":
            req["budget"] = base["budget"]                    # new_budget is carried by the update itself
        r = OptimizationRequest(**req)
        resp, meta = optimize(r, profile=profile, time_budget=time_budget)
        chk, warn = run_checks(r, resp)
        out.append((step, r, resp, meta, chk))
        if verbose:
            print(resp.version, step and step["type"], meta["engine"], meta["seconds"], "val_errors", n_errors(chk))
        # remember closures for later requests (a stateful harness would do the same)
        if step and step["type"] == "venue_close":
            for vid in step["venues"]:
                end = max([e.slot + next(x for x in r.events if x.id == e.id).duration for e in resp.events
                           if e.venue == vid and e.slot is not None and e.slot <= step["at_slot"]] + [step["at_slot"]])
                closed[vid] = list(range(end, 24))
        if step and step["type"] == "speaker_cancel":
            sp = step["speaker"]
            ends = [e.slot + x.duration for e in resp.events for x in r.events
                    if e.id == x.id and x.speaker == sp and e.slot is not None and e.slot <= step["at_slot"]]
            spk_un[sp] = list(range(max(ends + [step["at_slot"]]), 24))
        if step and step["type"] == "budget_change":
            base["budget"] = step["new_budget"]
        cs = resp
    return out


if __name__ == "__main__":
    for step, r, resp, meta, chk in run_demo(verbose=False):
        running = sum(e.status != "CANCELLED" for e in resp.events)
        print(f"v{resp.version} {meta['engine']:7s} {meta['seconds']:5.1f}s now={resp.now:2d} running={running:2d} "
              f"spend={resp.total_spend:>9.2f} remaining={resp.remaining_funds:>9.2f} log={len(resp.change_log):2d} "
              f"validator_errors={n_errors(chk)} warnings={meta['warnings'][:1]}")
