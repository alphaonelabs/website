import io
import json
import sqlite3
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import parse_qs, urlparse

import pytest

from scripts import import_openaq

PM25 = {"name": "pm25", "units": "\u00b5g/m\u00b3"}
STATION = {
    "id": 2178,
    "isMobile": False,
    "coordinates": {"latitude": 0, "longitude": -106.584702},
    "sensors": [{"id": 3920, "parameter": PM25}],
}


def hourly(time, value, parameter=PM25):
    return {"value": value, "parameter": parameter, "period": {"datetimeFrom": {"utc": time}}}


def fake_api(monkeypatch, station, observations):
    calls = []

    def fetch(request, *, timeout):
        assert request.get_header("X-api-key") == "fixture-key"
        assert timeout == 30
        target = urlparse(request.full_url)
        assert target.scheme == "https"
        assert target.netloc == "api.openaq.org"
        calls.append(target)
        if target.path == "/v3/locations/2178":
            return io.StringIO(json.dumps({"results": [station]}))
        assert target.path == "/v3/sensors/3920/hours"
        return io.StringIO(json.dumps({"results": observations}))

    monkeypatch.setattr(import_openaq, "urlopen", fetch)
    return calls


@pytest.fixture
def cli(monkeypatch, tmp_path):
    monkeypatch.setenv("OPENAQ_API_KEY", "fixture-key")
    output = tmp_path / "classroom.sql"
    args = [
        "--location", "2178", "--sensor", "3920",
        "--from", "2024-09-18", "--to", "2024-09-19",
        "--output", str(output),
    ]
    return args, output


def test_import_sql_loads_real_schema_and_is_idempotent(monkeypatch, cli, capsys):
    args, output = cli
    calls = fake_api(monkeypatch, STATION, [
        hourly("2024-09-18T03:00:00Z", -999),
        hourly("2024-09-18T02:00:00Z", 8.2),
        hourly("2024-09-18T02:00:00+00:00", 8.2),
        hourly("2024-09-18T00:00:00Z", 0),
        hourly("2024-09-19T00:00:00Z", 16.5),
    ])

    assert import_openaq.main(args) == 0
    assert "Prepared 2 hourly PM2.5 readings" in capsys.readouterr().out
    assert len(calls) == 2
    assert parse_qs(calls[1].query) == {
        "datetime_from": ["2024-09-18T00:00:00+00:00"],
        "datetime_to": ["2024-09-19T00:00:00+00:00"],
        "limit": ["200"],
    }

    sql = output.read_text(encoding="utf-8")
    assert "https://explore.openaq.org/locations/2178" in sql
    assert "fixture-key" not in sql
    with sqlite3.connect(":memory:") as db:
        schema = Path(__file__).resolve().parents[1] / "schema.sql"
        db.executescript(schema.read_text(encoding="utf-8"))
        db.executescript(sql)
        db.executescript(sql)
        rows = db.execute(
            "SELECT parameter, value, unit, latitude, timestamp FROM readings "
            "WHERE source = ? ORDER BY timestamp",
            ("openaq-sensor-3920",),
        ).fetchall()
    assert rows == [
        ("pm2_5", 0, "\u00b5g/m\u00b3", 0, "2024-09-18T00:00:00Z"),
        ("pm2_5", 8.2, "\u00b5g/m\u00b3", 0, "2024-09-18T02:00:00Z"),
    ]


@pytest.mark.parametrize(
    ("station", "observations", "message"),
    [
        ({**STATION, "isMobile": True}, [], "stationary"),
        ({**STATION, "sensors": []}, [], "must belong to location"),
        ({**STATION, "coordinates": {"latitude": None}}, [], "valid coordinates"),
        (STATION, [], "No usable hourly PM2.5 readings"),
        (STATION, [hourly(None, 3.5)], "without a UTC timestamp"),
        (STATION, [hourly("2024-09-18T02:00:00Z", 4, {"name": "o3", "units": "ppm"})], "unexpected parameter"),
    ],
)
def test_rejected_data_leaves_no_import_file(monkeypatch, cli, capsys, station, observations, message):
    args, output = cli
    fake_api(monkeypatch, station, observations)
    assert import_openaq.main(args) == 1
    assert message in capsys.readouterr().err
    assert not output.exists()


def test_reports_rate_limit_without_writing_sql(monkeypatch, cli, capsys):
    args, output = cli

    def rate_limited(request, **kwargs):
        raise HTTPError(request.full_url, 429, "Too Many Requests", {}, None)

    monkeypatch.setattr(import_openaq, "urlopen", rate_limited)
    assert import_openaq.main(args) == 1
    assert "Wait for the rate limit to reset" in capsys.readouterr().err
    assert not output.exists()


def test_rejects_large_date_range_before_fetch(cli, capsys):
    args, output = cli
    args[7] = "2024-09-26"
    with pytest.raises(SystemExit) as error:
        import_openaq.main(args)
    assert error.value.code == 2
    assert "one to seven days" in capsys.readouterr().err
    assert not output.exists()


def test_keeps_existing_output_file(monkeypatch, cli):
    args, output = cli
    output.write_text("existing data", encoding="utf-8")
    fake_api(monkeypatch, STATION, [hourly("2024-09-18T02:00:00Z", 8.2)])
    assert import_openaq.main(args) == 1
    assert output.read_text(encoding="utf-8") == "existing data"



@pytest.mark.parametrize("stage", ["write", "close"])
def test_failed_output_can_be_retried(monkeypatch, cli, capsys, stage):
    args, output = cli
    fake_api(monkeypatch, STATION, [hourly("2024-09-18T02:00:00Z", 8.2)])
    real_open = Path.open

    class FailingOutput:
        def __enter__(self):
            self.stream = real_open(output, "x", encoding="utf-8")
            return self

        def write(self, sql):
            if stage == "write":
                self.stream.write(sql[:20])
                raise OSError("simulated write failure")
            return self.stream.write(sql)

        def __exit__(self, *_):
            self.stream.close()
            if stage == "close":
                raise OSError("simulated close failure")

    def failing_open(path, *args, **kwargs):
        if path == output:
            return FailingOutput()
        return real_open(path, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "open", failing_open)
        assert import_openaq.main(args) == 1
    assert f"simulated {stage} failure" in capsys.readouterr().err
    assert not output.exists()
    assert import_openaq.main(args) == 0
    assert "INSERT INTO readings" in output.read_text(encoding="utf-8")
