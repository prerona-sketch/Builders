import json
from schema import OptimizationRequest, OptimizationResponse

req = OptimizationRequest(**json.load(open("sample_input.json")))
print("input ok:", len(req.events), "events,", len(req.venues), "venues,", len(req.volunteers), "volunteers")

resp = OptimizationResponse(**json.load(open("sample_output.json")))
print("output ok:", len(resp.events), "events, version", resp.version)