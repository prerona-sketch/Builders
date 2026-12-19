"""Random stress test: generates varied cases, solves V0..Vn, audits every version with the independent auditor.
Usage: python stress_test.py --n 20 --events 12 --seed 1"""
import argparse, random, time, traceback
import solver
from test_solver import audit

SK = ["Technical", "Registration", "Security", "Logistics"]
FACS = ["mic", "projector", "computers", "stage"]


def gen(rng, n_ev, n_ven, n_vol, T=24, L=8):
    caps = sorted(rng.sample(range(40, 520, 20), n_ven), reverse=True)
    venues = [{"id": f"V{i+1:02d}", "capacity": c, "rent_per_hour": 500 + c * 4 + rng.randint(0, 300),
               "facilities": ["mic"] + rng.sample(FACS[1:], rng.randint(0, 3))} for i, c in enumerate(caps)]
    events = []
    for i in range(n_ev):
        roles = {"Technical": rng.randint(1, 2), "Security": 1, "Registration": rng.randint(1, 3)}
        if rng.random() < .3:
            roles["Logistics"] = 1
        spk = f"S{rng.randint(1, 6)}"
        e = {"id": f"E{i+1:02d}", "name": f"Event {i+1}", "attendees": rng.randint(30, caps[0]),
             "duration": rng.randint(1, 3), "priority": rng.randint(1, 4), "roles": roles,
             "required_facilities": rng.sample(["mic"] + FACS[1:], 1) if rng.random() < .5 else ["mic"],
             "speaker": spk, "base_cost": rng.randint(4000, 12000), "per_attendee_cost": rng.randint(5, 20)}
        if rng.random() < .3:
            e["speaker_options"] = [spk, "S7"]
        events.append(e)
    vols = [{"id": f"W{i+1:02d}", "skills": rng.sample(SK, rng.choice([1, 1, 2])), "max_hours": rng.choice([6, 8, 8, 10]),
             "available_windows": rng.choice([[[0, T]], [[0, T]], [[0, 16]], [[4, T]], [[0, 8], [12, T]]])}
            for i in range(n_vol)]
    case = {"time_units": T, "day_length": L, "budget_mode": "total",
            "cost_params": {"volunteer_meal_cost_per_hour": rng.choice([0, 60, 120]), "contingency_rate": rng.choice([0, 0, .05])},
            "events": events, "venues": venues, "volunteers": vols,
            "speakers": [{"id": f"S{i}", "unavailable_units": sorted(rng.sample(range(T), rng.randint(0, 3)))}
                         for i in range(1, 8)]}
    full = sum(solver.event_cost(case, e, venues[-1]) for e in events)
    case["budget"] = int(full * rng.uniform(.9, 1.6))
    ups, t = [], rng.randint(2, 6)
    kinds = ["speaker_cancellation", "venue_closure", "sponsor_withdrawal"]
    rng.shuffle(kinds)
    for k in kinds:
        u = {"id": f"U{len(ups)+1}", "type": k, "effective_time": t}
        if k == "speaker_cancellation":
            u["speaker"] = f"S{rng.randint(1, 6)}"
        elif k == "venue_closure":
            u["venues"] = [v["id"] for v in rng.sample(venues, 2)]
        else:
            u["budget_reduction_pct"] = rng.choice([20, 30, 40])
        ups.append(u)
        t += rng.randint(2, 5)
    case["updates"] = ups
    return case


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=10)
    ap.add_argument("--events", type=int, default=12)
    ap.add_argument("--venues", type=int, default=6)
    ap.add_argument("--vols", type=int, default=24)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--time-limit", type=float, default=10)
    a = ap.parse_args()
    bad_cases, errors, times, nonopt = 0, 0, [], 0
    for i in range(a.n):
        rng = random.Random(a.seed * 1000 + i)
        case = gen(rng, a.events, a.venues, a.vols)
        t0 = time.time()
        try:
            vs = solver.run_all(case, {"stage_time_limit": a.time_limit, "num_workers": 8})
        except Exception as ex:
            errors += 1
            print(f"case {i}: SOLVER ERROR {type(ex).__name__}: {ex}")
            continue
        dt = time.time() - t0
        times.append(dt)
        prev, viol = None, []
        for v in vs:
            viol += [f"{v['version']}: {m}" for m in audit(case, v, prev)]
            prev = v
            nonopt += v["solver"]["status"] == "FEASIBLE_TIME_LIMIT"
        run = [v["summary"]["events_running"] for v in vs]
        print(f"case {i:2d}: {dt:5.1f}s running {run} spend {vs[-1]['summary']['total_spend']}/{vs[-1]['budget']} "
              f"{'OK' if not viol else 'VIOLATIONS ' + str(viol[:3])}")
        bad_cases += bool(viol)
    print(f"\nSUMMARY cases={a.n} violations_in={bad_cases} solver_errors={errors} "
          f"time_limit_hits={nonopt} avg={sum(times)/max(1,len(times)):.1f}s max={max(times or [0]):.1f}s")
