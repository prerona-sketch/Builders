"""Generates sample_input.json: the synthetic festival used to develop and test solver.py.
30 events, 10 venues, 50 volunteers, 9 speakers, INR 5,00,000 budget and the 3 disruptions."""
import json, math

T, DAY = 24, 8                       # 3 days x 8 one-hour units (10:00-18:00)
SKILLS = ["Technical", "Registration", "Security", "Logistics"]
CAP = [500, 350, 300, 220, 200, 150, 120, 100, 80, 60]
RENT = [2500, 2200, 2000, 1800, 1600, 1300, 1100, 1000, 900, 800]
FAC = [["stage", "mic", "projector"], ["stage", "mic", "projector"], ["stage", "mic", "projector"],
       ["projector", "computers", "mic"], ["stage", "projector", "mic"], ["projector", "computers", "mic"],
       ["projector", "computers", "mic"], ["projector", "mic"], ["mic"], ["mic"]]
NAMES = ("Inauguration,Battle of Bands,Hackathon Kickoff,AI & Robotics Workshop,Dance Showdown,Startup Pitch,"
         "Quiz League,Photography Walk,Open Mic,Film Screening,Robotics Arena,Debate Finals,Art Exhibition,"
         "Gaming Tournament,Poetry Slam,Design Sprint,Fashion Show,Science Expo,Cultural Night,Coding Contest,"
         "Stand-up Comedy,Drama Night,Career Panel,Cyber Workshop,Food Fest Talk,Alumni Meet,Drone Show,"
         "Music Jam,Closing Gala,Sports Briefing").split(",")
ATT = [450, 320, 280, 200, 260, 200, 180, 160, 150, 140, 120, 110, 100, 100, 90, 80, 80, 70, 60, 60,
       50, 50, 45, 40, 200, 120, 90, 300, 150, 100]
STAGE_EVENTS = {1, 16, 18, 21, 28}        # need a stage
WORKSHOPS = {3, 23}                       # need projector + computers


def build():
    venues = [{"id": f"V{i+1:02d}", "capacity": CAP[i], "rent_per_hour": RENT[i], "facilities": FAC[i]}
              for i in range(10)]
    events = []
    for i in range(30):
        m = 3 + i % 4
        t = 1 if m <= 4 else 2
        roles = {"Technical": t, "Security": 1, "Registration": max(1, m - t - 1)}
        if ATT[i] >= 200:
            roles["Logistics"] = 1
        req = ["projector", "computers"] if i in WORKSHOPS else ["stage"] if i in STAGE_EVENTS else ["mic"]
        spk = f"S{1 + i % 8}"
        e = {"id": f"E{i+1:02d}", "name": NAMES[i], "attendees": ATT[i], "duration": 1 + i % 3,
             "priority": 1 + (i * 7) % 4, "roles": roles, "required_facilities": req,
             "speaker": spk, "base_cost": 7000 + (5 - (1 + (i * 7) % 4)) * 500, "per_attendee_cost": 16}
        if i % 3 == 0:
            e["speaker_options"] = [spk, "S9"]          # S9 is a floating substitute speaker
        events.append(e)
    vols = []
    for i in range(50):
        sk = [SKILLS[i % 4]] + ([SKILLS[(i + 1) % 4]] if i % 5 in (0, 1) else [])
        win = [[0, 24]] if i < 40 else [[0, 16]]       # 10 volunteers only work days 1-2
        vols.append({"id": f"W{i+1:02d}", "skills": sk, "max_hours": 8, "available_windows": win})
    return {
        "name": "ResilientFest demo", "time_units": T, "day_length": DAY, "budget": 500000,
        "budget_mode": "total",
        "cost_params": {"volunteer_meal_cost_per_hour": 120, "contingency_rate": 0.0},
        "events": events, "venues": venues, "volunteers": vols,
        "speakers": [{"id": f"S{i+1}", "unavailable_units": []} for i in range(9)],
        "updates": [
            {"id": "U1", "type": "speaker_cancellation", "speaker": "S3", "effective_time": 5},
            {"id": "U2", "type": "venue_closure", "venues": ["V05", "V03"], "effective_time": 9},
            {"id": "U3", "type": "sponsor_withdrawal", "budget_reduction_pct": 30, "effective_time": 12}]}


if __name__ == "__main__":
    json.dump(build(), open("sample_input.json", "w"), indent=1)
    print("wrote sample_input.json")
