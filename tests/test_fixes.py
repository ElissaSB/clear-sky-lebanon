"""Weather quarantine, source profiling, HDX record count, join row counts and the six-month window (no internet)."""
import json
import logging
import zipfile

import duckdb
import pandas as pd

import run_pipeline
from src.extract import earth_search, hdx, open_meteo
from src.load import database
from src.results import observation_window, read_tables
from src.transform import districts as district_step
from src.transform import joins, profile, staging
from tests.conftest import WEST, fake_districts, fake_items, item, write_pages, write_weather
from tests.test_accounting import sql, zip_layer
from tests.test_districts import make_cadastres


def fake_sources(monkeypatch, data_dir, weather_writer, features=None):
    districts, link, points = fake_districts()
    features = features or fake_items()
    monkeypatch.setattr(run_pipeline, "boundaries", lambda con, run_id: (districts, link, points))
    monkeypatch.setattr(earth_search, "extract", lambda run_id, start=None, end=None: (
        write_pages(data_dir["RAW"], run_id, features),
        {"items": len(features), "pages": 3, "watermark": None, "incremental": False})[1])
    monkeypatch.setattr(open_meteo, "extract", weather_writer)


def weather_with_one_bad_hour(data_dir, value):
    """Every hour is 30 %, except governorate G0 on 5 October at 08:00 (the hour of an image)."""
    def extract(run_id, points, start, end):
        files = write_weather(data_dir["RAW"], run_id)
        payload = json.loads(files[0].read_text())
        hourly = payload["locations"][0]["hourly"]
        hourly["cloud_cover"][hourly["time"].index("2026-10-05T08:00")] = value
        files[0].write_text(json.dumps(payload))
        return files
    return extract


def test_bad_weather_value_is_quarantined_and_does_not_block_later_runs(data_dir, monkeypatch):
    con = database.connect()
    con.execute("""
        INSERT INTO stg_weather
        VALUES ('G0', TIMESTAMPTZ '2026-10-05 08:00:00+00', 150, 33.5, 35.55, 'legacy')""")
    con.close()

    fake_sources(monkeypatch, data_dir, weather_with_one_bad_hour(data_dir, 150))
    run_pipeline.run(run_id="first")
    run_pipeline.run(run_id="second")          # the source still sends the bad value: same tables, no duplicate
    assert sql(data_dir, "SELECT source, record_id, reason FROM quarantine WHERE source = 'open_meteo'") == [
        ("open_meteo", "G0 2026-10-05T08:00Z", "cloud_cover 150 is outside 0-100")]
    assert sql(data_dir, "SELECT count(*) FROM stg_weather WHERE cloud_cover > 100") == [(0,)]
    n_empty = sql(data_dir, "SELECT count(*) FROM fact_image_district WHERE weather_cloud IS NULL")[0][0]
    assert n_empty > 0                          # the fact rows are kept, their weather stays empty

    fake_sources(monkeypatch, data_dir, weather_with_one_bad_hour(data_dir, 40))     # the source is corrected
    run_pipeline.run(run_id="third")
    assert sql(data_dir, "SELECT count(*) FROM fact_image_district WHERE weather_cloud IS NULL") == [(0,)]
    assert sql(data_dir, "SELECT count(*) FROM run_log WHERE status = 'success'") == [(3,)]


def test_profile_reports_every_source(data_dir):
    features = fake_items()
    write_pages(data_dir["RAW"], "a", features)
    write_pages(data_dir["RAW"], "b", features[:2])                       # read again by a later run
    files = write_weather(data_dir["RAW"], "a", "2026-10-01", "2026-10-02")
    # the saved form of a real response: a list of locations, with the governorate codes in a side file
    payload = json.loads(files[0].read_text())
    payload["locations"][0]["hourly"]["cloud_cover"][:2] = [None, 150]
    files[0].write_text(json.dumps(payload["locations"]))
    open_meteo.points_file(files[0]).write_text(json.dumps({"adm1_pcode": payload["adm1_pcode"]}))
    for level in (1, 2, 3):
        layer = make_cadastres()
        zip_path = data_dir["RAW"] / f"layer{level}.zip"
        zip_layer(layer, zip_path, f"lbn_admin{level}")
    with zipfile.ZipFile(data_dir["RAW"] / district_step.HDX_SHP_NAME, "w") as target:
        for level in (1, 2, 3):
            with zipfile.ZipFile(data_dir["RAW"] / f"layer{level}.zip") as source:
                for name in source.namelist():
                    if name.startswith(f"lbn_admin{level}."):
                        target.writestr(name, source.read(name))

    facts, columns = profile.profile_earth_search(data_dir["RAW"])
    assert facts["features saved (re-reads included)"] == 9 and facts["distinct item ids"] == 7
    assert facts["repeated reads of an id"] == 2 and facts["items with cloud cover outside 0-100"] == 1
    assert set(columns["column"]) == {"id", *profile.EARTH_SEARCH_FIELDS}
    facts, _ = profile.profile_open_meteo(data_dir["RAW"])
    assert facts["hourly rows saved (re-reads included)"] == 8 * 48
    assert facts["rows with no cloud cover value"] == 1 and facts["rows with cloud cover outside 0-100"] == 1
    layers = profile.profile_hdx(data_dir["RAW"])
    assert layers["lbn_admin3"][0]["placeholder polygons (code 0 or name 'Conflict')"] == 1
    text = profile.report(data_dir["RAW"])
    assert "## Source 1" in text and "## Source 2" in text and "### Layer lbn_admin3" in text


class DownloadSession:
    """Answers the HDX API call, then the file download."""
    def __init__(self, zip_bytes):
        self.zip_bytes = zip_bytes

    def get(self, url, params=None, timeout=None):
        class Response:
            content = self.zip_bytes

            def raise_for_status(self):
                pass

            def json(self):
                return {"result": {"resources": [{"name": district_step.HDX_SHP_NAME, "url": "https://fake/z.zip"}]}}
        return Response()


def test_hdx_manifest_line_counts_the_polygons(data_dir, monkeypatch, tmp_path):
    source = tmp_path / "source.zip"
    zip_layer(make_cadastres(), source, "lbn_admin3")
    monkeypatch.setattr(hdx, "make_session", lambda: DownloadSession(source.read_bytes()))
    monkeypatch.setattr(hdx, "pause", lambda: None)
    hdx.download("r1")
    line = json.loads((data_dir["RAW"] / "manifest.jsonl").read_text().splitlines()[-1])
    assert line["source"] == "hdx" and line["records"] == 4


def test_join_row_counts_are_logged_even_without_slivers(data_dir, caplog):
    districts, _, _ = fake_districts()
    write_pages(data_dir["RAW"], "r", [item("A_0", WEST, "2026-10-08T08:25:10Z", "2026-10-08T15:00:00Z")])
    with caplog.at_level(logging.INFO, logger="src.transform.joins"):
        fact = joins.district_days(staging.parse_items("r"), districts)
    assert "1 items x 26 districts" in caplog.text and f"= {len(fact)} rows" in caplog.text


def test_observation_window_is_the_fixed_window_of_the_star_schema(data_dir, monkeypatch):
    fake_sources(monkeypatch, data_dir, lambda run_id, pts, s, e: write_weather(data_dir["RAW"], run_id))
    run_pipeline.run(run_id="incremental")                    # no dates: the configured window
    with duckdb.connect(str(data_dir["WAREHOUSE"]), read_only=True) as con:
        start, end = observation_window(con)
    assert (start, end) == (pd.Timestamp("2026-05-19"), pd.Timestamp("2026-11-20"))
    assert sql(data_dir, "SELECT count(*), min(date), max(date) FROM dim_date") == [
        (186, pd.Timestamp("2026-05-19").date(), pd.Timestamp("2026-11-20").date())]


def test_images_outside_the_window_stay_in_staging_but_not_in_the_answer(data_dir, monkeypatch):
    old = item("OLD", WEST, "2026-01-10T08:25:10Z", "2026-01-10T15:00:00Z")
    fake_sources(monkeypatch, data_dir,
                 lambda run_id, pts, s, e: write_weather(data_dir["RAW"], run_id, "2026-01-01", "2026-10-31"),
                 features=[old, *fake_items()])
    run_pipeline.run(run_id="incremental")                    # window 2026-05-19..2026-11-20
    tables = read_tables(data_dir["WAREHOUSE"])
    assert sql(data_dir, "SELECT count(*) FROM stg_s2_items WHERE id = 'OLD'") == [(1,)]   # kept in staging
    assert sql(data_dir, "SELECT count(*) FROM dim_image WHERE image_key = 'OLD'") == [(0,)]
    assert tables["overview"]["images"].iloc[0] == 4
    assert "2026-01" not in set(tables["usable_by_month"]["year_month"])
    accounting = sql(data_dir, "SELECT detail FROM quality_results WHERE test LIKE 'row accounting%'")
    assert accounting == [("7 = 4 + 1 + 1 + 1",)]           # staging = images + nodata + outside + outside window
