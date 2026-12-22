-- Synthetic PM2.5 samples for the local classroom walkthrough.
WITH samples(minutes_ago, concentration) AS (
    VALUES (30, 11.0), (25, 12.5), (20, 14.0), (15, 42.0),
           (10, 19.0), (5, 15.5), (0, 13.0)
)
INSERT INTO readings (source, source_type, location, parameter, value, unit, timestamp)
SELECT 'classroom-pm25-demo', 'iot_sensor', 'Classroom demo', 'pm2_5',
       concentration, 'µg/m³',
       strftime('%Y-%m-%dT%H:%M:%SZ', 'now', printf('-%d minutes', minutes_ago))
FROM samples
WHERE NOT EXISTS (
    SELECT 1 FROM readings
    WHERE source = 'classroom-pm25-demo' AND parameter = 'pm2_5'
);
