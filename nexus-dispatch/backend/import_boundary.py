"""Download the Zomba district boundary from OpenStreetMap (Nominatim) into district_boundary.
Usage:  py backend\\import_boundary.py              (auto-picks the first 'District' match)
        py backend\\import_boundary.py --pick 0,2   (choose result numbers from the printed list)
"""
import json
import os
import sys

import psycopg2
import requests

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/gesl")

r = requests.get("https://nominatim.openstreetmap.org/search",
                 params={"q": "Zomba", "countrycodes": "mw", "format": "jsonv2", "polygon_geojson": 1, "limit": 15},
                 headers={"User-Agent": "gesl-student-project/1.0"}, timeout=60)
r.raise_for_status()
cands = [c for c in r.json()
         if c.get("category") == "boundary" and c.get("geojson", {}).get("type") in ("Polygon", "MultiPolygon")]
if not cands:
    sys.exit("No boundary polygons found for 'Zomba'. Try again in a minute.")

print("Boundary candidates:")
for i, c in enumerate(cands):
    print(f"  [{i}] {c['display_name']}  ({c.get('type')}, {c.get('addresstype')})")

if "--pick" in sys.argv:
    picks = [int(x) for x in sys.argv[sys.argv.index("--pick") + 1].split(",")]
else:
    picks = [next((i for i, c in enumerate(cands) if "district" in c["display_name"].lower()), 0)]

with psycopg2.connect(DATABASE_URL) as conn, conn.cursor() as cur:
    cur.execute("""CREATE TABLE IF NOT EXISTS district_boundary (
        id serial PRIMARY KEY, name text, geom geometry(MultiPolygon, 4326) NOT NULL)""")
    cur.execute("TRUNCATE district_boundary")
    for i in picks:
        c = cands[i]
        # exterior rings only, so an enclave such as a city inside the district is not cut out
        cur.execute("""INSERT INTO district_boundary (name, geom)
                       SELECT %(n)s, ST_Multi(ST_Union(ST_MakePolygon(ST_ExteriorRing((d).geom))))
                       FROM (SELECT ST_Dump(ST_SetSRID(ST_GeomFromGeoJSON(%(g)s), 4326)) AS d) q""",
                    {"n": c["display_name"], "g": json.dumps(c["geojson"])})
    cur.execute("SELECT name, round(ST_Area(geom::geography) / 1e6) FROM district_boundary")
    for name, km2 in cur.fetchall():
        print(f"Saved: {name} ({km2} km2)")
print("Reload the app to see the outline. If it is the wrong area, run again with --pick.")
