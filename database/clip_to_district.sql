-- PERMANENT clip: keeps only what lies inside the Zomba district boundary.
-- Run after import_boundary.py:  psql -U postgres -d gesl -f database/clip_to_district.sql
-- To undo: re-run osm2pgrouting, post_import.sql, import_road_conditions.py and import_facilities.py.
DO $$
BEGIN
  IF NOT EXISTS (SELECT 1 FROM district_boundary) THEN
    RAISE EXCEPTION 'district_boundary is empty - run backend/import_boundary.py first';
  END IF;
END $$;

SELECT 'before' AS step, (SELECT count(*) FROM ways) AS roads, (SELECT count(*) FROM facilities) AS facilities;

CREATE TEMP TABLE zb AS SELECT ST_Union(geom) AS geom FROM district_boundary;

DELETE FROM facilities f USING zb WHERE NOT ST_Intersects(f.geom, zb.geom);
DELETE FROM hazards h USING zb WHERE NOT ST_Intersects(h.geom, zb.geom);
-- a road segment is kept when its midpoint is inside the district
DELETE FROM ways w USING zb WHERE NOT ST_Intersects(ST_LineInterpolatePoint(w.geom, 0.5), zb.geom);
DELETE FROM ways_vertices_pgr v
 WHERE NOT EXISTS (SELECT 1 FROM ways w WHERE w.source = v.id OR w.target = v.id);
ANALYZE;

SELECT 'after' AS step, (SELECT count(*) FROM ways) AS roads, (SELECT count(*) FROM facilities) AS facilities;
