# Local classroom air-quality walkthrough

Use these synthetic PM2.5 readings to practice reading an air-quality time
series before connecting sensors. The sample shows a short spike followed by
a return toward the starting values. Run the exercise from `earthmind/`.

## Load the classroom samples

Initialize the local D1 database if this is your first time running EarthMind.

```sh
wrangler d1 execute earthmind --local --file schema.sql
```

Add the classroom readings and start the local Worker.

```sh
wrangler d1 execute earthmind --local --file examples/classroom-air-quality.sql
wrangler dev --local
```

The seed file adds seven readings under `classroom-pm25-demo`. Repeating the
seed command leaves the existing classroom readings intact.

## Explore the readings

Open the dashboard at [localhost:8787](http://localhost:8787) and select PM2.5
in the trend chart. To view only the classroom source, open
[the filtered readings endpoint](http://localhost:8787/api/data?parameter=pm2_5&source=classroom-pm25-demo&limit=10).

1. Order the seven values by timestamp and plot them on a shared axis in µg/m³.
2. Identify the peak and compare it with the previous and next readings.
3. Discuss what context a real deployment could record alongside readings to
   help the class investigate a spike, such as ventilation or sensor placement.

All seven readings represent a fictional classroom without a mapped location.
