"""FastAPI app:  POST /api/v1/optimize  (official contract)  +  helper endpoints and the frontend.
Run:  uvicorn main:app --port 8000      then open http://localhost:8000
"""
import os
import threading
from typing import Optional

from fastapi import FastAPI, Response
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from adapter import PROFILES, optimize, run_checks
from demo_data import build_demo
from schemas import OptimizationRequest, OptimizationResponse

app = FastAPI(title="ResilientFest Crisis Manager", version="1.0")
app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"], allow_headers=["*"],
                   expose_headers=["X-Engine", "X-Solve-Seconds", "X-Validator-Errors", "X-Solver-Warnings"])
LOCK = threading.Lock()                       # CP-SAT already uses all cores; run one solve at a time


@app.post("/api/v1/optimize", response_model=OptimizationResponse)
def optimize_endpoint(req: OptimizationRequest, response: Response, profile: Optional[str] = None,
                      time_budget: float = 25.0, force_fallback: bool = False):
    """Takes the current state (+ one update) and returns the revised schedule. `profile` is one of PROFILES."""
    with LOCK:
        resp, meta = optimize(req, profile=profile, time_budget=min(max(time_budget, 1.0), 120.0),
                              force_fallback=force_fallback)
    response.headers["X-Engine"] = meta["engine"]
    response.headers["X-Solve-Seconds"] = str(meta["seconds"])
    response.headers["X-Validator-Errors"] = str(meta["validation_errors"])
    response.headers["X-Solver-Warnings"] = " | ".join(meta["warnings"])[:900].encode("ascii", "replace").decode()
    return resp


class ValidateBody(BaseModel):
    request: OptimizationRequest
    response: OptimizationResponse


@app.post("/api/v1/validate")
def validate_endpoint(body: ValidateBody):
    """Zero-trust audit: re-checks a response against the request with validate.py."""
    with LOCK:
        checks, warnings = run_checks(body.request, body.response)
    failed = {eid for errs in checks.values() for eid, _ in errs}
    return {"passed": not any(checks.values()),
            "checks": [{"name": n, "passed": not e, "errors": [{"id": i, "message": m} for i, m in e]}
                       for n, e in checks.items()],
            "warnings": warnings,
            "counted_events": sum(1 for ev in body.response.events if ev.status != "CANCELLED" and ev.id not in failed)}


@app.get("/api/v1/demo")
def demo():
    """The demo festival (30 events / 10 venues / 50 volunteers) and its three disruptions."""
    return build_demo()


@app.get("/api/v1/profiles")
def profiles():
    return PROFILES


@app.get("/health")
def health():
    return {"status": "ok"}


STATIC = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")
if os.path.isdir(STATIC):
    app.mount("/", StaticFiles(directory=STATIC, html=True), name="ui")
