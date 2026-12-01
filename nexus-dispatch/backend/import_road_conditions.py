"""Read surface/smoothness/maxspeed tags from zomba.osm into road_attrs.
Usage (from the repo root): py backend\\import_road_conditions.py [path\\to\\zomba.osm]
"""
import os
import re
import sys
import xml.etree.ElementTree as ET

import psycopg2

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/gesl")
path = sys.argv[1] if len(sys.argv) > 1 else os.path.join(os.path.dirname(__file__), "..", "zomba.osm")


def speed(v):
    m = re.match(r"\s*(\d+)\s*(mph)?", v or "")
    return round(int(m.group(1)) * (1.609 if m.group(2) else 1)) if m else None


rows = []
for _, el in ET.iterparse(path, events=("end",)):
    if el.tag == "way":
        t = {c.get("k"): c.get("v") for c in el if c.tag == "tag"}
        if "highway" in t:
            rows.append((int(el.get("id")), t["highway"], t.get("surface"), t.get("smoothness"),
                         t.get("tracktype"), speed(t.get("maxspeed"))))
        el.clear()

with psycopg2.connect(DATABASE_URL) as conn, conn.cursor() as cur:
    cur.execute("TRUNCATE road_attrs")
    cur.executemany("INSERT INTO road_attrs VALUES (%s,%s,%s,%s,%s,%s) ON CONFLICT (osm_id) DO NOTHING", rows)
    cur.execute("SELECT count(*) FROM ways w JOIN road_attrs a USING (osm_id)")
    print(f"Read {len(rows)} OSM roads; {cur.fetchone()[0]} road segments matched in 'ways'")
    cur.execute("""SELECT road_condition(a.highway, a.surface, a.smoothness, a.tracktype) AS c,
                          count(*), round(sum(ST_Length(w.geom::geography)) / 1000) AS km
                   FROM ways w LEFT JOIN road_attrs a ON a.osm_id = w.osm_id GROUP BY 1 ORDER BY 1""")
    for c, n, km in cur.fetchall():
        print(f"  {c:8} {n:5} segments  {km} km")
