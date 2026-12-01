"""Find a demo spot in Zomba where a bad road gets a safer alternative route.
Run while the app is running:  py backend\\find_demo_point.py
"""
import os
import random

import requests

API = "http://localhost:5000/api"
HEADERS = {"X-Admin-Key": os.getenv("ADMIN_KEY", "gesl-admin")}
S, W, N, E = -15.41, 35.29, -15.36, 35.35  # central Zomba


def get_route(lat, lng):
    r = requests.get(f"{API}/route", params={"lat": lat, "lng": lng, "type": "hospital", "mode": "car"}, timeout=60)
    return r.json()["routes"][0] if r.ok else None


def found(lat, lng, how, hazard_id=None):
    print("\nFound a spot!", how)
    print(f"  Open this link:  http://localhost:5000/#{lat:.5f},{lng:.5f}")
    print("  Then click 'Show safer route' in the card.")
    if hazard_id:
        print(f"  A test report (id {hazard_id}) was added on the route. Remove it later with:")
        print(f"  psql -U postgres -d gesl -c \"DELETE FROM hazards WHERE id = {hazard_id};\"")


for attempt in range(1, 61):
    lat, lng = random.uniform(S, N), random.uniform(W, E)
    r = get_route(lat, lng)
    if not r or r["distance_km"] < 1.0:
        continue
    print(f"try {attempt}: {r['facility']['name']}, {r['distance_km']} km, road condition {r['condition']['rating']}")
    if "alternative" in r:
        found(lat, lng, "Existing bad road with a safer alternative.")
        break
    mid = r["path"][len(r["path"]) // 2]  # put a High-severity report in the middle of the route
    hid = requests.post(f"{API}/hazards", json={"lat": mid[0], "lng": mid[1], "radius_m": 60,
                        "hazard_type": "Flooded road", "severity": "High"}, headers=HEADERS, timeout=30).json()["id"]
    r2 = get_route(lat, lng)
    if r2 and "alternative" in r2:
        found(lat, lng, "Reported flooded road on the route, with a detour around it.", hid)
        break
    requests.delete(f"{API}/hazards/{hid}", headers=HEADERS, timeout=30)  # no detour here, undo and try another spot
else:
    print("No spot found this time. Run the script again (it picks random start points).")
