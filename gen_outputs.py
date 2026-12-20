"""Regenerates output/V1..V4 and their requests from the demo festival.
Run:  python gen_outputs.py
Every file uses the official schema (schemas.py); each response was checked by validate.py before it is written."""
import glob
import json
import os

from adapter import n_errors
from demo_runner import run_demo

os.makedirs("output", exist_ok=True)
for old in glob.glob("output/*.json"):
    os.remove(old)

for step, req, resp, meta, chk in run_demo():
    assert n_errors(chk) == 0, f"V{resp.version} failed validation: {chk}"
    json.dump(req.model_dump(mode="json"), open(f"output/V{resp.version}_request.json", "w"), indent=2)
    json.dump(resp.model_dump(mode="json"), open(f"output/V{resp.version}.json", "w"), indent=2)
    print(f"V{resp.version} {meta['engine']:7s} running={sum(e.status != 'CANCELLED' for e in resp.events)} "
          f"unassigned={len(resp.unassigned_volunteers)} spend={resp.total_spend:,.0f}")
    if resp.impact:
        print("    ", resp.impact.summary)
