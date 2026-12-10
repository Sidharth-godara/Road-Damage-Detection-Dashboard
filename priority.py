"""
priority.py - maintenance priority score (0-100) for each road hazard.

The score is a simple, explainable weighted sum, so it can be justified in a
viva without any black box:

    severity        up to 50 points  (Low 17, Medium 33, High 50)
    confidence      up to 15 points  (confidence x 15)
    repeat reports  up to 20 points  (5 per extra report, max 4 extra)
    hazard cluster  up to 15 points  (3 per other open hazard within 300 m, max 5)

Repaired hazards always score 0.
"""
from database import haversine_m

SEVERITY_POINTS = {"Low": 50 / 3, "Medium": 100 / 3, "High": 50}
CLUSTER_RADIUS_M = 300


def priority_level(score):
    if score >= 70:
        return "Critical"
    if score >= 50:
        return "High"
    if score >= 30:
        return "Medium"
    return "Low"


def add_priority(events):
    """Add `priority`, `priority_level` and `nearby` to each event dict (in place)."""
    open_events = [e for e in events if e["status"] != "Repaired"]
    for e in events:
        if e["status"] == "Repaired":
            e.update(priority=0.0, priority_level="Done", nearby=0)
            continue
        nearby = sum(
            1 for o in open_events
            if o["id"] != e["id"]
            and abs(o["latitude"] - e["latitude"]) < 0.005
            and abs(o["longitude"] - e["longitude"]) < 0.005
            and haversine_m(e["latitude"], e["longitude"], o["latitude"], o["longitude"]) <= CLUSTER_RADIUS_M
        )
        score = (SEVERITY_POINTS.get(e["severity"], 0)
                 + 15 * float(e["confidence"])
                 + 5 * min(max(int(e["report_count"]) - 1, 0), 4)
                 + 3 * min(nearby, 5))
        e["priority"] = round(min(score, 100.0), 1)
        e["priority_level"] = priority_level(e["priority"])
        e["nearby"] = nearby
    return events
