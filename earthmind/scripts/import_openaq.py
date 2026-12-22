"""Prepare local EarthMind D1 seed data from a stationary OpenAQ PM2.5 sensor."""

import argparse
import json
import math
import os
import sys
from datetime import UTC, date, datetime, time, timedelta
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

OPENAQ_API = "https://api.openaq.org/v3"
PAGE_LIMIT = 200  # A seven-day window contains at most 168 hourly readings.
PM25_UNITS = {"\u00b5g/m\u00b3", "\u03bcg/m\u00b3", "ug/m3"}


def positive_id(text):
    number = int(text)
    if number < 1:
        raise argparse.ArgumentTypeError("expected a positive OpenAQ ID")
    return number


def fetch_results(path, api_key, **params):
    query = f"?{urlencode(params)}" if params else ""
    request = Request(f"{OPENAQ_API}{path}{query}")
    request.add_unredirected_header("X-API-Key", api_key)
    with urlopen(request, timeout=30) as response:
        payload = json.load(response)
    rows = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not all(isinstance(row, dict) for row in rows):
        raise ValueError("OpenAQ returned an invalid results list")
    return rows


def is_pm25(parameter):
    return isinstance(parameter, dict) and parameter.get("name") == "pm25" and parameter.get("units") in PM25_UNITS


def finite_number(value):
    return type(value) in (int, float) and math.isfinite(value)


def prepare_import(location_id, sensor_id, start, end, api_key):
    locations = fetch_results(f"/locations/{location_id}", api_key)
    if not locations or locations[0].get("id") != location_id:
        raise ValueError(f"OpenAQ location {location_id} was not found")
    station = locations[0]
    if station.get("isMobile") is not False:
        raise ValueError("Select a stationary OpenAQ location")
    sensor = next((entry for entry in station.get("sensors", []) if entry.get("id") == sensor_id), None)
    if not sensor or not is_pm25(sensor.get("parameter") or {}):
        raise ValueError(f"Sensor {sensor_id} must belong to location {location_id} and report PM2.5 in \u00b5g/m\u00b3")

    coords = station.get("coordinates") or {}
    lat, lon = coords.get("latitude"), coords.get("longitude")
    if not (finite_number(lat) and -90 <= lat <= 90 and finite_number(lon) and -180 <= lon <= 180):
        raise ValueError("OpenAQ did not provide valid coordinates for this location")

    start_at = datetime.combine(start, time.min, UTC)
    end_at = datetime.combine(end, time.min, UTC)
    rows = fetch_results(
        f"/sensors/{sensor_id}/hours",
        api_key,
        datetime_from=start_at.isoformat(),
        datetime_to=end_at.isoformat(),
        limit=PAGE_LIMIT,
    )
    if len(rows) >= PAGE_LIMIT:
        raise ValueError("OpenAQ returned a full page. Request a shorter date range.")

    readings = {}
    for row in rows:
        value = row.get("value")
        if not finite_number(value) or value < 0:
            continue
        if not is_pm25(row.get("parameter") or {}):
            raise ValueError("OpenAQ returned a measurement with an unexpected parameter or unit")
        raw_time = ((row.get("period") or {}).get("datetimeFrom") or {}).get("utc")
        if not isinstance(raw_time, str):
            raise ValueError("OpenAQ returned an hourly measurement without a UTC timestamp")
        measured_at = datetime.fromisoformat(raw_time)
        if measured_at.utcoffset() != timedelta(0):
            raise ValueError("OpenAQ returned a timestamp without a UTC offset")
        if start_at <= measured_at < end_at:
            timestamp = measured_at.astimezone(UTC).isoformat().replace("+00:00", "Z")
            readings[timestamp] = value
    if not readings:
        raise ValueError("No usable hourly PM2.5 readings were found in this UTC date range")

    source = f"openaq-sensor-{sensor_id}"
    statements = [
        f"-- OpenAQ location {location_id}, sensor {sensor_id}.",
        f"-- Source: https://explore.openaq.org/locations/{location_id}",
        f"-- License and attribution metadata: {OPENAQ_API}/locations/{location_id}",
    ]
    # Identifiers are validated integers. Coordinates and values are finite numbers.
    # Only fixed labels and normalized ISO timestamps are written as SQL strings.
    for timestamp, value in sorted(readings.items()):
        statements.append(
            "INSERT INTO readings (source, source_type, location, latitude, longitude, "
            "parameter, value, unit, timestamp)\n"
            f"SELECT '{source}', 'iot_sensor', 'OpenAQ location {location_id}', {lat}, {lon}, "
            f"'pm2_5', {value}, '\u00b5g/m\u00b3', '{timestamp}'\n"
            f"WHERE NOT EXISTS (SELECT 1 FROM readings WHERE source = '{source}' "
            f"AND parameter = 'pm2_5' AND timestamp = '{timestamp}');"
        )
    return "\n".join(statements) + "\n", len(readings)


def write_import(path, sql):
    output = path.open("x", encoding="utf-8")
    try:
        with output:
            output.write(sql)
    except OSError:
        try:
            path.unlink()
        except OSError:
            pass
        raise


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--location", required=True, type=positive_id, help="OpenAQ location ID")
    parser.add_argument("--sensor", required=True, type=positive_id, help="OpenAQ PM2.5 sensor ID at that location")
    parser.add_argument("--from", dest="start", required=True, type=date.fromisoformat, help="first UTC date, inclusive")
    parser.add_argument("--to", dest="end", required=True, type=date.fromisoformat, help="last UTC date, exclusive")
    parser.add_argument("--output", required=True, type=Path, help="new SQL file to create")
    args = parser.parse_args(argv)
    if not 1 <= (args.end - args.start).days <= 7:
        parser.error("choose a UTC date range of one to seven days")
    api_key = os.environ.get("OPENAQ_API_KEY", "").strip()
    if not api_key:
        parser.error("set the OPENAQ_API_KEY environment variable")

    try:
        sql, count = prepare_import(args.location, args.sensor, args.start, args.end, api_key)
        write_import(args.output, sql)
    except HTTPError as error:
        detail = " Check the API key." if error.code in {401, 403} else ""
        if error.code == 429:
            detail = " Wait for the rate limit to reset before retrying."
        print(f"OpenAQ returned HTTP {error.code}.{detail}", file=sys.stderr)
        return 1
    except (OSError, AttributeError, TypeError, ValueError) as error:
        print(f"Could not prepare import: {error}", file=sys.stderr)
        return 1

    print(f"Prepared {count} hourly PM2.5 readings in {args.output}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
