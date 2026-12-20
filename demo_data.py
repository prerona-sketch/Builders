"""Demo festival in the official request format: 30 events, 10 venues, 50 volunteers, INR 5 lakh,
plus the three disruptions (speaker cancels, two venues close, budget drops 30%)."""
CAP = [500, 350, 300, 220, 200, 150, 120, 100, 80, 60]
RENT = [2500, 2200, 2000, 1800, 1600, 1300, 1100, 1000, 900, 800]
NAMES = ("Inauguration,Battle of Bands,Hackathon Kickoff,AI & Robotics Workshop,Dance Showdown,Startup Pitch,"
         "Quiz League,Photography Walk,Open Mic,Film Screening,Robotics Arena,Debate Finals,Art Exhibition,"
         "Gaming Tournament,Poetry Slam,Design Sprint,Fashion Show,Science Expo,Cultural Night,Coding Contest,"
         "Stand-up Comedy,Drama Night,Career Panel,Cyber Workshop,Food Fest Talk,Alumni Meet,Drone Show,"
         "Music Jam,Closing Gala,Sports Briefing").split(",")
ATT = [450, 320, 280, 200, 260, 200, 180, 160, 150, 140, 120, 110, 100, 100, 90, 80, 80, 70, 60, 60,
       50, 50, 45, 40, 200, 120, 90, 300, 150, 100]


def build_demo():
    events = []
    for i in range(30):
        d, p = 1 + i % 3, 1 + (i * 7) % 4
        s = (i * 5) % 24
        if s % 8 + d > 8:
            s -= s % 8 + d - 8                      # keep the published slot inside one day
        events.append({"id": f"E{i+1:02d}", "name": NAMES[i], "attendance": ATT[i], "priority": p, "duration": d,
                       "min_staff": 3 + i % 4, "base_cost": 6000 + ATT[i] * 16 + (5 - p) * 500,
                       "speaker": f"S{1 + i % 8}", "backup_speakers": [f"S{1 + (i + 4) % 8}"],
                       "preferred_slot": s})
    base = {"budget": 500000, "budget_is_remaining": False, "time": {"days": 3, "slots_per_day": 8},
            "venues": [{"id": f"V{i+1:02d}", "capacity": CAP[i], "cost_per_slot": RENT[i], "closed_slots": []}
                       for i in range(10)],
            "events": events,
            "volunteers": [{"id": f"W{i+1:02d}", "available_slots": list(range(24 if i < 40 else 16)),
                            "max_hours": 8} for i in range(50)],
            "speakers": [{"id": f"S{i+1}", "unavailable_slots": []} for i in range(8)],
            "current_schedule": None, "update": None}
    updates = [{"at_slot": 5, "type": "speaker_cancel", "speaker": "S3"},
               {"at_slot": 9, "type": "venue_close", "venues": ["V05", "V03"]},
               {"at_slot": 12, "type": "budget_change", "new_budget": 350000}]
    return {"request": base, "updates": updates}
