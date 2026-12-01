"""GESL / Nexus Dispatch backend: Flask + PostGIS + pgRouting.

GET /api/route?lat=&lng=&type=&mode=car|walk
  1. KNN search        -> K nearest facilities (<-> operator)
  2. Network analysis  -> pgr_dijkstra on travel-time costs (car speed model or walking pace)
  3. Road condition    -> surface/smoothness of every road segment on the route + user
                          reports (ST_Intersects of route with report polygons)
"""
import json
import math
import os
from contextlib import contextmanager

from flask import Flask, jsonify, request
from psycopg2.extras import RealDictCursor
from psycopg2.pool import ThreadedConnectionPool

DATABASE_URL = os.getenv("DATABASE_URL", "postgresql://postgres:postgres@localhost:5432/gesl")
FRONTEND_DIR = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", "frontend"))
K_NEAREST = 5
FACILITY_TYPES = {"all", "hospital", "police", "fire"}
HAZARD_TYPES = {"Pothole", "Damaged road", "Flooded road", "Washed out", "Under repair"}
SEVERITIES = {"Low", "Medium", "High"}
ADMIN_KEY = os.getenv("ADMIN_KEY", "gesl-admin")  # the team's review key: set your own with ADMIN_KEY=...
MAX_GPS_ACCURACY_M = int(os.getenv("MAX_GPS_ACCURACY_M", "100"))  # reject reports from a poor GPS fix
MAX_SNAP_M = int(os.getenv("MAX_SNAP_M", "50"))  # the user must be within this many metres of a road
DEMO_REPORTS = os.getenv("DEMO_REPORT_AT_START") == "1"  # testing on a PC: reports use the start pin, not GPS
MAX_START_ROAD_M = int(os.getenv("MAX_START_ROAD_M", "1000"))  # start point must be this close to a loaded road
WALK_MS = 1.39  # ~5 km/h
CONNECTOR_MS = {"car": 15 / 3.6, "walk": WALK_MS}  # click -> road and road -> facility

app = Flask(__name__, static_folder=FRONTEND_DIR, static_url_path="")
pool = ThreadedConnectionPool(1, 10, DATABASE_URL)


@contextmanager
def db():
    conn = pool.getconn()
    try:
        with conn.cursor(cursor_factory=RealDictCursor) as cur:
            yield cur
        conn.commit()
    except Exception:
        conn.rollback()
        raise
    finally:
        pool.putconn(conn)


# The Zomba district outline (loaded by import_boundary.py). Holes are filled so enclaves stay inside.
with db() as _cur:
    _cur.execute("""CREATE TABLE IF NOT EXISTS district_boundary (
        id serial PRIMARY KEY, name text, geom geometry(MultiPolygon, 4326) NOT NULL)""")


@app.after_request
def allow_cors(resp):
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, DELETE, OPTIONS"
    return resp


# ---------- SQL ----------
KNN_SQL = """
SELECT f.id, f.name, f.type, ST_Y(f.geom) AS lat, ST_X(f.geom) AS lng,
       ST_Distance(f.geom::geography, p.geom::geography) AS straight_m,
       (SELECT v.id FROM ways_vertices_pgr v ORDER BY v.geom <-> f.geom LIMIT 1) AS vertex_id
FROM facilities f,
     (SELECT ST_SetSRID(ST_MakePoint(%(lng)s, %(lat)s), 4326) AS geom) p
WHERE %(ftype)s = 'all' OR f.type = %(ftype)s
ORDER BY f.geom <-> p.geom
LIMIT %(k)s
"""

# Edge costs are travel TIME in seconds.
# car : length / realistic speed (class, maxspeed, surface) + 3 s junction delay; one-ways respected
# walk: length / 1.39 m/s in both directions (pedestrians ignore one-way rules)
EDGES = {
    "car": """
SELECT w.id, w.source, w.target,
  CASE WHEN w.cost_s < 0 THEN -1 ELSE x.m / x.v + 3 END AS cost,
  CASE WHEN w.reverse_cost_s < 0 THEN -1 ELSE x.m / x.v + 3 END AS reverse_cost
FROM ways w
LEFT JOIN road_attrs a ON a.osm_id = w.osm_id
CROSS JOIN LATERAL (SELECT ST_Length(w.geom::geography) AS m,
    car_speed_kmh(a.highway, a.surface, a.smoothness, a.tracktype, a.maxspeed_kmh) / 3.6 AS v) x
""",
    "walk": """
SELECT w.id, w.source, w.target,
       ST_Length(w.geom::geography) / 1.39 AS cost,
       ST_Length(w.geom::geography) / 1.39 AS reverse_cost
FROM ways w
""",
}

# Dijkstra from the snapped click node to all candidates; fastest wins. Also totals the
# length of poor / fair / unknown road on the winning route.
ROUTE_SQL = """
WITH start_v AS (
    SELECT id FROM ways_vertices_pgr
    ORDER BY geom <-> ST_SetSRID(ST_MakePoint(%(lng)s, %(lat)s), 4326) LIMIT 1
),
paths AS (
    SELECT d.end_vid, d.path_seq, d.node, w.source, w.geom,
           CASE WHEN %(mode)s = 'car'
                THEN ST_Length(w.geom::geography)
                     / (car_speed_kmh(a.highway, a.surface, a.smoothness, a.tracktype, a.maxspeed_kmh) / 3.6) + 3
                ELSE ST_Length(w.geom::geography) / 1.39 END AS real_s,
           ST_Length(w.geom::geography) AS length_m,
           road_condition(a.highway, a.surface, a.smoothness, a.tracktype) AS cond
    FROM start_v,
         pgr_dijkstra(%(edges)s, start_v.id, %(ends)s::bigint[], true) d
    JOIN ways w ON w.id = d.edge
    LEFT JOIN road_attrs a ON a.osm_id = w.osm_id
)
SELECT end_vid, SUM(real_s) AS time_s, SUM(length_m) AS length_m,
       SUM(length_m) FILTER (WHERE cond = 'poor') AS poor_m,
       SUM(length_m) FILTER (WHERE cond = 'fair') AS fair_m,
       SUM(length_m) FILTER (WHERE cond = 'unknown') AS unknown_m,
       ST_AsGeoJSON(ST_MakeLine(
           CASE WHEN node = source THEN geom ELSE ST_Reverse(geom) END ORDER BY path_seq)) AS geojson
FROM paths
GROUP BY end_vid
ORDER BY time_s
LIMIT 1
"""

# Reported road problems (potholes, damage...) that the route passes through
REPORT_SQL = """
SELECT id, hazard_type, severity, description,
       ST_Y(ST_Centroid(geom)) AS lat, ST_X(ST_Centroid(geom)) AS lng
FROM hazards
WHERE status = 'approved' AND ST_Intersects(geom, ST_SetSRID(ST_GeomFromGeoJSON(%(line)s), 4326))
"""


# ---------- helpers ----------
def haversine_m(lat1, lng1, lat2, lng2):
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = (math.sin((p2 - p1) / 2) ** 2
         + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lng2 - lng1) / 2) ** 2)
    return 2 * 6371000 * math.asin(math.sqrt(a))


def feature_collection(rows, keys):
    return {"type": "FeatureCollection", "features": [
        {"type": "Feature", "geometry": r["geometry"], "properties": {k: r[k] for k in keys}} for r in rows]}


def error(msg, code):
    return jsonify(error=msg), code


def admin_ok():
    return request.headers.get("X-Admin-Key") == ADMIN_KEY


def assess_condition(best, reports):
    total = best["length_m"] or 1
    poor, fair, unk = (best[k] or 0 for k in ("poor_m", "fair_m", "unknown_m"))
    severe = any(r["severity"] == "High" for r in reports)
    if poor / total >= 0.15 or severe:
        rating = "poor"
    elif poor > 0 or fair / total >= 0.25 or reports:
        rating = "fair"
    elif unk / total >= 0.7:
        rating = "unknown"
    else:
        rating = "good"
    notes = []
    if poor:
        notes.append(f"{poor / 1000:.1f} km of rough or unpaved road")
    if fair:
        notes.append(f"{fair / 1000:.1f} km of gravel or uneven surface")
    notes += [f"{r['hazard_type'].lower()} reported ({r['severity'].lower()} severity)" for r in reports]
    if rating == "unknown":
        notes.append("road surface data is limited for this route")
    return {"rating": rating, "poor_km": round(poor / 1000, 2), "fair_km": round(fair / 1000, 2),
            "unknown_pct": round(100 * unk / total), "reports": reports,
            "message": ("; ".join(notes) + ".") if notes else "No problems recorded on this route."}


# ---------- routes ----------
@app.get("/")
def index():
    return app.send_static_file("index.html")


@app.get("/api/health")
def health():
    with db() as cur:
        cur.execute("SELECT postgis_version() AS postgis, pgr_version() AS pgrouting")
        return jsonify(status="ok", **cur.fetchone())


@app.get("/api/facilities")
def facilities():
    ftype = request.args.get("type", "all").lower()
    if ftype not in FACILITY_TYPES:
        return error("type must be one of: all, hospital, police, fire", 400)
    with db() as cur:
        cur.execute("""SELECT id, name, type, ST_AsGeoJSON(geom)::json AS geometry
                       FROM facilities WHERE %(t)s = 'all' OR type = %(t)s ORDER BY id""", {"t": ftype})
        return jsonify(feature_collection(cur.fetchall(), ["id", "name", "type"]))


@app.get("/api/hazards")
def hazards():
    with db() as cur:
        cur.execute("""SELECT id, hazard_type, severity, description,
                              ST_AsGeoJSON(geom)::json AS geometry FROM hazards WHERE status = 'approved' ORDER BY id""")
        return jsonify(feature_collection(cur.fetchall(), ["id", "hazard_type", "severity", "description"]))


@app.post("/api/hazards")
def add_hazard():
    if not admin_ok():
        return error("admin key required", 401)
    """Report a road problem: {lat, lng, radius_m, hazard_type, severity, description}"""
    b = request.get_json(silent=True) or {}
    try:
        lat, lng = float(b["lat"]), float(b["lng"])
        radius = float(b.get("radius_m", 75))
    except (KeyError, TypeError, ValueError):
        return error("lat, lng (and optional radius_m) must be numbers", 400)
    htype, severity = b.get("hazard_type", "Pothole"), b.get("severity", "Medium")
    if htype not in HAZARD_TYPES or severity not in SEVERITIES or not 10 <= radius <= 2000:
        return error(f"hazard_type must be one of {sorted(HAZARD_TYPES)}, severity Low/Medium/High, "
                     "radius_m 10-2000", 400)
    with db() as cur:
        cur.execute("""INSERT INTO hazards (hazard_type, severity, description, geom)
                       VALUES (%(t)s, %(s)s, %(d)s,
                         ST_Buffer(ST_SetSRID(ST_MakePoint(%(lng)s, %(lat)s), 4326)::geography, %(r)s)::geometry)
                       RETURNING id""",
                    {"t": htype, "s": severity, "d": b.get("description"), "lng": lng, "lat": lat, "r": radius})
        return jsonify(id=cur.fetchone()["id"]), 201


@app.delete("/api/hazards/<int:hazard_id>")
def delete_hazard(hazard_id):
    if not admin_ok():
        return error("admin key required", 401)
    with db() as cur:
        cur.execute("DELETE FROM hazards WHERE id = %s", (hazard_id,))
        return ("", 204) if cur.rowcount else error("report not found", 404)


SEV_W = {"High": 1500, "Medium": 600, "Low": 200}


def avoid_edges_sql(mode):
    """Same edges, but rough roads and reported problem spots cost more, so Dijkstra detours around them."""
    poor, fair = (3, 1.3) if mode == "car" else (1.5, 1.1)
    pen = f"""CASE road_condition(a.highway, a.surface, a.smoothness, a.tracktype)
                WHEN 'poor' THEN {poor} WHEN 'fair' THEN {fair} ELSE 1 END
              * COALESCE((SELECT max(CASE h.severity WHEN 'High' THEN 20 WHEN 'Medium' THEN 5 ELSE 2 END)
                          FROM hazards h WHERE h.status = 'approved' AND ST_Intersects(h.geom, w.geom)), 1)"""
    if mode == "car":
        return f"""
SELECT w.id, w.source, w.target,
  CASE WHEN w.cost_s < 0 THEN -1 ELSE (x.m / x.v + 3) * x.pen END AS cost,
  CASE WHEN w.reverse_cost_s < 0 THEN -1 ELSE (x.m / x.v + 3) * x.pen END AS reverse_cost
FROM ways w
LEFT JOIN road_attrs a ON a.osm_id = w.osm_id
CROSS JOIN LATERAL (SELECT ST_Length(w.geom::geography) AS m,
    car_speed_kmh(a.highway, a.surface, a.smoothness, a.tracktype, a.maxspeed_kmh) / 3.6 AS v,
    {pen} AS pen) x
"""
    return f"""
SELECT w.id, w.source, w.target,
  ST_Length(w.geom::geography) / 1.39 * x.pen AS cost,
  ST_Length(w.geom::geography) / 1.39 * x.pen AS reverse_cost
FROM ways w
LEFT JOIN road_attrs a ON a.osm_id = w.osm_id
CROSS JOIN LATERAL (SELECT {pen} AS pen) x
"""


def badness(route):
    c = route["condition"]
    return c["poor_km"] * 3000 + c["fair_km"] * 1000 + sum(SEV_W[r["severity"]] for r in c["reports"])


def alt_summary(orig, alt):
    oc, ac = orig["condition"], alt["condition"]
    parts = []
    less = round(oc["poor_km"] - ac["poor_km"], 1)
    if less > 0:
        parts.append(f"{less} km less rough road")
    fewer = len(oc["reports"]) - len(ac["reports"])
    if fewer > 0:
        parts.append(f"avoids {fewer} reported issue{'s' if fewer > 1 else ''}")
    return ("Avoids trouble: " + ", ".join(parts) + ".") if parts else "Better overall road condition."


def build_route(cur, lat, lng, mode, fac, knn_name, best):
    road = json.loads(best["geojson"])["coordinates"]  # [[lng, lat], ...]
    full = [[lng, lat]] + road + [[fac["lng"], fac["lat"]]]
    cur.execute(REPORT_SQL, {"line": json.dumps({"type": "LineString", "coordinates": full})})
    reports = cur.fetchall()
    connectors_m = (haversine_m(lat, lng, road[0][1], road[0][0])
                    + haversine_m(road[-1][1], road[-1][0], fac["lat"], fac["lng"]))
    eta_s = best["time_s"] + connectors_m / CONNECTOR_MS[mode]
    return {
        "facility": {k: fac[k] for k in ("id", "name", "type", "lat", "lng")},
        "distance_km": round((best["length_m"] + connectors_m) / 1000, 2),
        "eta_min": max(1, round(eta_s / 60)),
        "straight_line_km": round(fac["straight_m"] / 1000, 2),
        "knn_nearest": knn_name,
        "path": [[y, x] for x, y in full],  # Leaflet wants [lat, lng]
        "condition": assess_condition(best, reports),
    }


def compute_route(cur, lat, lng, ftype, mode):
    """Nearest facility of ONE type by road (KNN -> Dijkstra -> condition check).
    If the route is poor/fair, also try a detour to the SAME facility that avoids bad roads."""
    cur.execute(KNN_SQL, {"lat": lat, "lng": lng, "ftype": ftype, "k": K_NEAREST})
    candidates = cur.fetchall()
    if not candidates:
        return None
    cur.execute(ROUTE_SQL, {"lat": lat, "lng": lng, "edges": EDGES[mode], "mode": mode,
                            "ends": [c["vertex_id"] for c in candidates]})
    best = cur.fetchone()
    if not best:
        return None
    fac = next(c for c in candidates if c["vertex_id"] == best["end_vid"])
    result = build_route(cur, lat, lng, mode, fac, candidates[0]["name"], best)

    if result["condition"]["rating"] in ("poor", "fair"):
        cur.execute(ROUTE_SQL, {"lat": lat, "lng": lng, "edges": avoid_edges_sql(mode), "mode": mode,
                                "ends": [fac["vertex_id"]]})
        alt_best = cur.fetchone()
        if alt_best:
            alt = build_route(cur, lat, lng, mode, fac, candidates[0]["name"], alt_best)
            if (alt["path"] != result["path"] and badness(alt) < 0.7 * badness(result)
                    and alt["eta_min"] <= 2 * result["eta_min"] + 15):
                alt["extra_min"] = alt["eta_min"] - result["eta_min"]
                alt["extra_km"] = round(alt["distance_km"] - result["distance_km"], 2)
                alt["summary"] = alt_summary(result, alt)
                result["alternative"] = alt
    return result


@app.get("/api/route")
def route():
    try:
        lat, lng = float(request.args["lat"]), float(request.args["lng"])
    except (KeyError, ValueError):
        return error("lat and lng query parameters are required numbers", 400)
    ftype = request.args.get("type", "all").lower()
    mode = request.args.get("mode", "car").lower()
    if ftype not in FACILITY_TYPES or mode not in EDGES or not (-90 <= lat <= 90 and -180 <= lng <= 180):
        return error("invalid type, mode (car|walk) or coordinates", 400)

    # "all" = the nearest unit of EACH kind (hospital, police, fire), not just the single closest
    types = ["hospital", "police", "fire"] if ftype == "all" else [ftype]
    with db() as cur:
        cur.execute(INSIDE_SQL, {"lat": lat, "lng": lng})
        chk = cur.fetchone()
        if chk["has_b"] and not chk["inside"]:
            return error("This location is outside the Zomba district service area.", 400)
        cur.execute(NEAR_ROAD_SQL, {"lat": lat, "lng": lng})
        near = cur.fetchone()
        if not near or near["d"] > MAX_START_ROAD_M:
            return error("No road data near this location. Tap closer to a road in the Zomba area.", 400)
        routes = [r for r in (compute_route(cur, lat, lng, t, mode) for t in types) if r]
    if not routes:
        return error("No route found: no facilities of that type, or no road connection near this point.", 404)
    return jsonify(mode=mode, routes=routes)


INSIDE_SQL = """
SELECT EXISTS (SELECT 1 FROM district_boundary) AS has_b,
       COALESCE(ST_Intersects(ST_SetSRID(ST_MakePoint(%(lng)s, %(lat)s), 4326),
                (SELECT ST_Union(geom) FROM district_boundary)), false) AS inside
"""

NEAR_ROAD_SQL = """
SELECT ST_Distance(w.geom::geography, p.g::geography) AS d
FROM ways w, (SELECT ST_SetSRID(ST_MakePoint(%(lng)s, %(lat)s), 4326) AS g) p
ORDER BY w.geom <-> p.g LIMIT 1
"""

# Nearest road to the user, plus the nearest NAMED road to that spot (used when the road has no name)
SNAP_SQL = """
WITH p AS (SELECT ST_SetSRID(ST_MakePoint(%(lng)s, %(lat)s), 4326) AS g),
r AS (
    SELECT w.name, ST_Distance(w.geom::geography, p.g::geography) AS dist_m,
           ST_ClosestPoint(w.geom, p.g) AS cp
    FROM ways w, p ORDER BY w.geom <-> p.g LIMIT 1
)
SELECT r.name, r.dist_m, ST_Y(r.cp) AS lat, ST_X(r.cp) AS lng, nn.name AS near_name, nn.d AS near_m
FROM r
LEFT JOIN LATERAL (
    SELECT n.name, ST_Distance(n.geom::geography, r.cp::geography) AS d
    FROM ways n WHERE n.name IS NOT NULL AND n.name <> ''
    ORDER BY n.geom <-> r.cp LIMIT 1) nn ON true
"""


@app.post("/api/reports")
def submit_report():
    """Feedback about the road the user is ON (from their GPS). Saved as 'pending' until the team reviews it."""
    b = request.get_json(silent=True) or {}
    try:
        lat, lng = float(b["lat"]), float(b["lng"])
        accuracy = float(b.get("accuracy_m") or 0)
    except (KeyError, TypeError, ValueError):
        return error("Your location is needed to report the road you are on.", 400)
    htype, severity = b.get("hazard_type"), b.get("severity")
    if htype not in HAZARD_TYPES or severity not in SEVERITIES:
        return error("Choose a problem type and a severity.", 400)
    if accuracy > MAX_GPS_ACCURACY_M:
        return error(f"Your location is only accurate to about {round(accuracy)} m. "
                     "Move to an open area and try again.", 400)
    with db() as cur:
        cur.execute(SNAP_SQL, {"lat": lat, "lng": lng})
        road = cur.fetchone()
        if not road or road["dist_m"] > MAX_SNAP_M:
            far = f" The nearest road is about {round(road['dist_m'])} m away." if road else ""
            return error("We couldn't match your location to a road. Make sure you are on the road and try again." + far, 400)
        near = road["near_name"] if road["near_name"] and (road["near_m"] or 1e9) <= 300 else None
        name = road["name"] or (f"an unnamed road near {near}" if near else "an unnamed road")
        cur.execute("""INSERT INTO hazards (hazard_type, severity, description, road_name, status, geom)
                       VALUES (%(t)s, %(s)s, %(d)s, %(n)s, 'pending',
                         ST_Buffer(ST_SetSRID(ST_MakePoint(%(lng)s, %(lat)s), 4326)::geography, 40)::geometry)
                       RETURNING id""",
                    {"t": htype, "s": severity, "d": (b.get("description") or "").strip()[:200],
                     "n": name, "lng": road["lng"], "lat": road["lat"]})
        return jsonify(id=cur.fetchone()["id"], road=name, status="pending"), 201


@app.get("/api/admin/reports")
def admin_reports():
    if not admin_ok():
        return error("admin key required", 401)
    status = request.args.get("status", "pending")
    if status not in {"pending", "approved", "rejected"}:
        return error("status must be pending, approved or rejected", 400)
    with db() as cur:
        cur.execute("""SELECT id, hazard_type, severity, description, road_name, status, created_at,
                              ST_Y(ST_Centroid(geom)) AS lat, ST_X(ST_Centroid(geom)) AS lng
                       FROM hazards WHERE status = %s ORDER BY created_at DESC""", (status,))
        return jsonify(cur.fetchall())


@app.post("/api/admin/reports/<int:report_id>/<action>")
def admin_review(report_id, action):
    if not admin_ok():
        return error("admin key required", 401)
    status = {"approve": "approved", "reject": "rejected"}.get(action)
    if not status:
        return error("action must be approve or reject", 400)
    with db() as cur:
        cur.execute("UPDATE hazards SET status = %s WHERE id = %s", (status, report_id))
        return jsonify(id=report_id, status=status) if cur.rowcount else error("report not found", 404)


@app.get("/api/boundary")
def boundary():
    with db() as cur:
        cur.execute("""SELECT ST_AsGeoJSON(ST_SimplifyPreserveTopology(ST_Union(geom), 0.0003))::json AS geometry
                       FROM district_boundary""")
        row = cur.fetchone()
    geom = row["geometry"] if row else None
    return jsonify(type="FeatureCollection",
                   features=[{"type": "Feature", "geometry": geom, "properties": {}}] if geom else [])


@app.get("/api/config")
def config():
    return jsonify(demo_reports=DEMO_REPORTS)


if __name__ == "__main__":
    print(f"Limits: GPS accuracy {MAX_GPS_ACCURACY_M} m, road match {MAX_SNAP_M} m, demo reports: {DEMO_REPORTS}, start-road limit {MAX_START_ROAD_M} m", flush=True)
    app.run(host="0.0.0.0", port=5000, debug=True)
