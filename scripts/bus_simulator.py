"""
bus_simulator.py - simulates a public-transport bus sending live road-hazard
events to the dashboard (the "future real-time workflow" of the report).

The bus drives along a sample Bengaluru route. At every step it reads a
simulated vertical accelerometer value; a sudden jolt above the threshold is
treated as a road hazard (like Nericell / bus-trajectory papers in the report).
Severity comes from the size of the jolt. The event is POSTed to
/api/detections with data_source = "live_sensor".

Usage (with the dashboard running in another terminal):
    python scripts/bus_simulator.py
    python scripts/bus_simulator.py --bus KA-57-F-0420 --interval 1 --steps 80
Online, or when the server has RDD_SENSOR_KEY set, pass the same key:
    python scripts/bus_simulator.py --url https://your-app --api-key YOUR_KEY   (or set RDD_SENSOR_KEY)
Tick "Auto-refresh" on the dashboard to watch new purple-ringed markers appear.
"""
import argparse
import json
import math
import os
import random
import time
import urllib.error
import urllib.request

# Sample route along the Outer Ring Road (approximate, for demonstration)
ROUTE = [
    ("Hebbal", 13.0358, 77.5970), ("Nagawara", 13.0450, 77.6200), ("HBR Layout", 13.0300, 77.6420),
    ("KR Puram", 13.0076, 77.6956), ("Marathahalli", 12.9591, 77.6974), ("Bellandur", 12.9260, 77.6762),
    ("HSR Layout", 12.9116, 77.6474), ("Silk Board", 12.9177, 77.6238),
]
GRAVITY = 9.81
JOLT_THRESHOLD = 3.0  # m/s^2 deviation from gravity


def interpolate(route, step_m=120):
    pts = []
    for (n1, la1, lo1), (n2, la2, lo2) in zip(route, route[1:]):
        dist = math.hypot((la2 - la1) * 111000, (lo2 - lo1) * 111000 * math.cos(math.radians(la1)))
        k = max(1, int(dist / step_m))
        for i in range(k):
            t = i / k
            pts.append((la1 + (la2 - la1) * t, lo1 + (lo2 - lo1) * t))
    pts.append(route[-1][1:])
    return pts


def read_accelerometer(rng):
    """Simulated vertical acceleration; occasionally a pothole jolt."""
    az = GRAVITY + rng.gauss(0, 0.6)
    if rng.random() < 0.18:
        az += rng.choice([-1, 1]) * rng.uniform(2.5, 12)
    return az


def classify_jolt(jolt, rng):
    if jolt >= 8:
        sev = "High"
    elif jolt >= 5:
        sev = "Medium"
    else:
        sev = "Low"
    dtype = rng.choices(["Pothole", "Rough Road", "Broken Speed Bump", "Damaged Manhole"], [60, 25, 8, 7])[0]
    conf = min(0.95, 0.45 + jolt / 20)
    return dtype, sev, round(conf, 2)


def post(url, payload, api_key=""):
    headers = {"Content-Type": "application/json"}
    if api_key:
        headers["X-API-Key"] = api_key
    req = urllib.request.Request(url, data=json.dumps(payload).encode(), headers=headers)
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.status, json.loads(r.read())


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--url", default="http://127.0.0.1:5000")
    ap.add_argument("--bus", default="KA-01-F-5001 (Route 500D sample)")
    ap.add_argument("--interval", type=float, default=1.0, help="seconds between sensor readings")
    ap.add_argument("--steps", type=int, default=0, help="stop after N readings (0 = whole route)")
    ap.add_argument("--seed", type=int, default=None)
    ap.add_argument("--api-key", default=os.environ.get("RDD_SENSOR_KEY", ""),
                    help="sensor key the server expects (default: RDD_SENSOR_KEY)")
    args = ap.parse_args()

    rng = random.Random(args.seed)
    pts = interpolate(ROUTE)
    if args.steps:
        pts = pts[:args.steps]
    print(f"Bus {args.bus} starting route with {len(pts)} GPS points -> {args.url}")
    sent = 0
    for i, (lat, lon) in enumerate(pts):
        az = read_accelerometer(rng)
        jolt = abs(az - GRAVITY)
        if jolt > JOLT_THRESHOLD:
            dtype, sev, conf = classify_jolt(jolt, rng)
            payload = {
                "latitude": round(lat + rng.gauss(0, 0.0002), 6), "longitude": round(lon + rng.gauss(0, 0.0002), 6),
                "damage_type": dtype, "severity": sev, "confidence": conf, "data_source": "live_sensor",
                "bus_id": args.bus, "notes": f"IMU jolt {jolt:.1f} m/s^2 (simulated accelerometer)",
            }
            try:
                code, body = post(args.url + "/api/detections", payload, args.api_key)
                tag = "merged" if body.get("merged_with_existing") else "new"
                sent += 1
                print(f"[{i:3d}] jolt {jolt:4.1f} m/s^2 -> {dtype:18s} {sev:6s} ({tag}, id {body['detection']['id']})")
            except urllib.error.HTTPError as exc:
                if exc.code == 401:
                    print("The server needs the sensor key: run again with --api-key YOUR_KEY (or set RDD_SENSOR_KEY).")
                    return
                print(f"[{i:3d}] server answered {exc.code}: {exc.reason}")
            except urllib.error.URLError as exc:
                print(f"[{i:3d}] could not reach dashboard: {exc}. Is `python app.py` running?")
                return
        time.sleep(args.interval)
    print(f"Route finished. {sent} hazard events sent.")


if __name__ == "__main__":
    main()
