-- Demo facilities (placeholder coordinates). Replace with real OSM data via backend/import_facilities.py --replace
TRUNCATE facilities RESTART IDENTITY;

INSERT INTO facilities (name, type, geom) VALUES
 ('Zomba Central Hospital',  'hospital', ST_SetSRID(ST_MakePoint(35.3200, -15.3850), 4326)),
 ('Matawale Private Clinic', 'hospital', ST_SetSRID(ST_MakePoint(35.3300, -15.3750), 4326)),
 ('Zomba Police Station',    'police',   ST_SetSRID(ST_MakePoint(35.3180, -15.3880), 4326)),
 ('Zomba City Police',       'police',   ST_SetSRID(ST_MakePoint(35.3400, -15.3700), 4326));
