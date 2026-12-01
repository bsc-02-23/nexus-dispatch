-- Run once:  psql -U postgres -d gesl -f database/road_condition.sql
-- Road condition classification + realistic speed model (replaces flood hazards).

CREATE TABLE IF NOT EXISTS road_attrs (
    osm_id       bigint PRIMARY KEY,
    highway      text,
    surface      text,
    smoothness   text,
    tracktype    text,
    maxspeed_kmh numeric
);

-- good / fair / poor / unknown, from OSM surface, smoothness, tracktype and road class
CREATE OR REPLACE FUNCTION road_condition(hw text, surf text, smooth text, track text)
RETURNS text LANGUAGE sql IMMUTABLE AS $$
  SELECT CASE
    WHEN smooth IN ('bad','very_bad','horrible','very_horrible','impassable') THEN 'poor'
    WHEN surf IN ('dirt','ground','earth','mud','sand','grass') THEN 'poor'
    WHEN track IN ('grade4','grade5') THEN 'poor'
    WHEN smooth = 'intermediate' THEN 'fair'
    WHEN surf IN ('gravel','fine_gravel','compacted','unpaved','pebblestone','cobblestone','paving_stones','sett') THEN 'fair'
    WHEN track = 'grade3' THEN 'fair'
    WHEN surf IN ('asphalt','concrete','paved','concrete:plates','concrete:lanes') THEN 'good'
    WHEN smooth IN ('excellent','good') THEN 'good'
    WHEN hw IN ('track','path','bridleway') THEN 'poor'
    WHEN hw IN ('motorway','trunk','primary','secondary') THEN 'good'
    ELSE 'unknown'
  END
$$;

-- Realistic average driving speed (km/h): road class, capped by maxspeed, slowed on rough roads
CREATE OR REPLACE FUNCTION car_speed_kmh(hw text, surf text, smooth text, track text, maxspeed numeric)
RETURNS numeric LANGUAGE sql IMMUTABLE AS $$
  SELECT GREATEST(5,
    LEAST(
      CASE WHEN hw IN ('motorway','trunk') THEN 60
           WHEN hw = 'primary' THEN 50
           WHEN hw = 'secondary' THEN 40
           WHEN hw = 'tertiary' THEN 35
           WHEN hw = 'unclassified' THEN 30
           WHEN hw = 'residential' THEN 25
           WHEN hw LIKE '%_link' THEN 30
           WHEN hw IN ('service','living_street','track') THEN 15
           ELSE 20 END,
      COALESCE(maxspeed * 0.85, 999))
    * CASE road_condition(hw, surf, smooth, track)
        WHEN 'poor' THEN 0.5 WHEN 'fair' THEN 0.8 ELSE 1 END)
$$;

-- Hazards table now holds road-condition reports (to clear them: TRUNCATE hazards RESTART IDENTITY;)
