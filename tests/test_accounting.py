"""Row accounting, quarantine, transaction, volume tests and the new boundary staging table (no internet)."""
import zipfile

import duckdb
import geopandas as gpd
import pandas as pd
import pytest
from pandas.errors import MergeError

import run_pipeline
from src.extract import earth_search, hdx, open_meteo
from src.load import database
from src.quality import checks, district_checks, warehouse_checks
from src.transform import districts as district_step
from src.transform import joins
from tests.conftest import fake_districts, fake_items, write_pages, write_weather
from tests.test_districts import make_cadastres
from tests.test_extract import FakeSession


@pytest.fixture
def fake_pipeline(data_dir, monkeypatch):
    """The whole pipeline on fake sources; call the returned function with a run id."""
    districts, link, points = fake_districts()
    monkeypatch.setattr(run_pipeline, "boundaries", lambda con, run_id: (districts, link, points))
    monkeypatch.setattr(earth_search, "extract", lambda run_id, start=None, end=None: (
        write_pages(data_dir["RAW"], run_id, fake_items()) or
        {"items": len(fake_items()), "pages": 3, "watermark": "2026-10-18T12:00:00Z", "incremental": True}))
    monkeypatch.setattr(open_meteo, "extract", lambda run_id, pts, start, end: write_weather(data_dir["RAW"], run_id))
    return lambda run_id: run_pipeline.run(run_id=run_id)


def sql(data_dir, query):
    with duckdb.connect(str(data_dir["WAREHOUSE"]), read_only=True) as con:
        return con.execute(query).fetchall()


def test_rule_exclusions_are_quarantined_with_a_reason_and_never_duplicated(data_dir, fake_pipeline):
    fake_pipeline("first")
    first = sql(data_dir, "SELECT source, check_name, record_id FROM quarantine ORDER BY ALL")
    fake_pipeline("second")
    assert sql(data_dir, "SELECT source, check_name, record_id FROM quarantine ORDER BY ALL") == first
    by_check = dict(sql(data_dir, "SELECT check_name, count(*) FROM quarantine GROUP BY ALL"))
    assert by_check == {checks.RULE_NODATA: 1, checks.RULE_OUTSIDE: 1, "cloud cover between 0 and 100": 1}
    assert all(reason for (reason,) in sql(data_dir, "SELECT reason FROM quarantine"))


def test_rows_add_up_in_the_run_log(data_dir, fake_pipeline):
    fake_pipeline("first")
    extracted, loaded, quarantined, left_out, images = sql(data_dir, """
        SELECT items_extracted, items_loaded, quarantined, items_left_out, (SELECT count(*) FROM dim_image)
        FROM run_log""")[0]
    assert (extracted, loaded, quarantined, left_out) == (7, 6, 1, 2)
    assert loaded == images + left_out                 # staging = star schema images + items left out by rules
    assert extracted == loaded + quarantined


def test_item_that_no_longer_breaks_a_rule_leaves_the_quarantine(data_dir):
    con = database.connect()
    rows = pd.DataFrame({"run_id": "r1", "source": "earth_search", "record_id": ["A"],
                         "check_name": checks.RULE_NODATA, "reason": "x"})
    database.replace_quarantine(con, "earth_search", [checks.RULE_NODATA, checks.RULE_OUTSIDE], rows)
    database.replace_quarantine(con, "earth_search", [checks.RULE_NODATA, checks.RULE_OUTSIDE], rows.iloc[0:0])
    assert con.execute("SELECT count(*) FROM quarantine").fetchone()[0] == 0


def test_date_dimension_is_a_complete_calendar(data_dir, fake_pipeline):
    fake_pipeline("first")
    n_days, first_day, last_day, n_images_days = sql(data_dir, """
        SELECT count(*), min(date), max(date), (SELECT count(DISTINCT date_key) FROM fact_image_district) FROM dim_date""")[0]
    # the whole observation window, days without any image included (19 May - 20 Nov 2026, no gaps)
    assert (str(first_day), str(last_day), n_days) == ("2026-05-19", "2026-11-20", 186)
    assert n_images_days == 3                                                              # only 3 days have images


def test_failed_warehouse_test_rolls_the_star_schema_back(data_dir, fake_pipeline, monkeypatch):
    fake_pipeline("first")
    with duckdb.connect(str(data_dir["WAREHOUSE"])) as con:
        con.execute("UPDATE dim_district SET district = 'MARKER' WHERE district_key = 'D00'")
    monkeypatch.setattr(warehouse_checks, "check_warehouse", lambda con: [("forced failure", "stop", False, "")])
    with pytest.raises(SystemExit):
        fake_pipeline("second")
    assert sql(data_dir, "SELECT district FROM dim_district WHERE district_key = 'D00'") == [("MARKER",)]   # old tables kept
    assert sql(data_dir, "SELECT status FROM run_log WHERE run_id = 'second'") == [("failed",)]


def test_warehouse_tests_find_a_fact_row_without_image(data_dir, fake_pipeline):
    fake_pipeline("first")
    with duckdb.connect(str(data_dir["WAREHOUSE"])) as con:
        assert all(passed for _, _, passed, _ in warehouse_checks.check_warehouse(con))
        con.execute("INSERT INTO fact_image_district BY NAME SELECT 'NO_SUCH_IMAGE' AS image_key, "
                    "* EXCLUDE (image_key) FROM fact_image_district LIMIT 1")
        results = warehouse_checks.check_warehouse(con)
    failed = {name for name, _, passed, _ in results if not passed}
    assert "relationships: every fact row has an image" in failed
    with pytest.raises(SystemExit):
        checks.report(results, "warehouse")


def test_volume_tests_catch_a_quiet_failure():
    ok = checks.check_volume(100, 120, 1000, 1100, 20, True)
    assert all(passed for _, _, passed, _ in ok)
    with pytest.raises(SystemExit):      # the star schema lost more than 10 % of its rows, although the run succeeded
        checks.report(checks.check_volume(100, 120, 1000, 500, 20, True), "volume")
    with pytest.raises(SystemExit):      # staging can only grow
        checks.report(checks.check_volume(100, 90, 1000, 1000, 20, True), "volume")
    quiet = checks.check_volume(100, 100, 1000, 1000, 0, True)           # nothing new: a warning, not a stop
    assert [(s, p) for _, s, p, _ in quiet if s == "warn"] == [("warn", False)]
    checks.report(quiet, "volume")


def test_paging_stops_after_the_maximum_number_of_pages(data_dir, monkeypatch):
    monkeypatch.setattr(earth_search, "pause", lambda: None)
    monkeypatch.setattr(earth_search, "MAX_PAGES", 3)
    page = {"features": [{"properties": {"created": "2026-11-01T10:00:00Z"}}],
            "links": [{"rel": "next", "href": "https://next", "body": {"next": "x"}, "merge": True}]}
    with pytest.raises(RuntimeError, match="more than 3 pages"):
        earth_search.extract("loop", session=FakeSession([page] * 10))


def test_a_repeated_weather_key_stops_the_join_instead_of_multiplying_rows():
    districts, link, _ = fake_districts()
    fact = pd.DataFrame({"image_key": ["I"], "district_key": ["D00"], "acquired": [pd.Timestamp("2026-10-05 08:25", tz="UTC")]})
    hour = pd.Timestamp("2026-10-05 08:00", tz="UTC")
    weather = pd.DataFrame({"adm1_pcode": ["G0", "G0"], "hour_utc": [hour, hour], "cloud_cover": [10.0, 20.0]})
    with pytest.raises(MergeError):
        joins.attach_weather(fact, link, weather)


def test_run_log_of_an_older_warehouse_is_upgraded(tmp_path):
    path = tmp_path / "old.duckdb"
    with duckdb.connect(str(path)) as con:
        con.execute("""CREATE TABLE run_log (run_id VARCHAR PRIMARY KEY, mode VARCHAR, started_utc TIMESTAMPTZ,
                       ended_utc TIMESTAMPTZ, items_extracted INTEGER, fact_rows INTEGER, quarantined INTEGER,
                       status VARCHAR, message VARCHAR)""")
        con.execute("INSERT INTO run_log (run_id, status) VALUES ('old', 'success')")
    con = database.connect(path)
    assert {"items_loaded", "items_left_out"} <= {r[0] for r in con.execute("DESCRIBE run_log").fetchall()}
    assert con.execute("SELECT run_id FROM run_log").fetchall() == [("old",)]      # history kept


def zip_layer(gdf, zip_path, name):
    folder = zip_path.parent / "shp"
    folder.mkdir(exist_ok=True)
    gdf.to_file(folder / f"{name}.shp")
    with zipfile.ZipFile(zip_path, "w") as z:
        for part in folder.glob(f"{name}.*"):
            z.write(part, part.name)


def test_cadastre_staging_flags_placeholders_and_reloads_identically(data_dir):
    zip_layer(make_cadastres(), data_dir["RAW"] / district_step.HDX_SHP_NAME, "lbn_admin3")
    table = district_step.cadastre_table(district_step.read_attributes("lbn_admin3"))
    assert len(table) == 4 and table["is_valid"].sum() == 3        # same grain as the layer: nothing deleted
    assert table.loc[~table["is_valid"], "reason"].iloc[0].startswith("placeholder")
    con = database.connect()
    database.replace_cadastres(con, table, "r1")
    database.replace_cadastres(con, table, "r2")
    assert con.execute("SELECT count(*), sum(is_valid::INT) FROM stg_cadastres").fetchone() == (4, 3)


def test_cadastre_relationship_test_finds_a_cadastre_without_district():
    districts, _, _ = fake_districts()
    table = pd.DataFrame({"adm3_pcode": ["1", "2", "0"], "adm2_pcode": ["D00", "D01", None],
                          "is_valid": [True, True, False]})
    results = district_checks.check_cadastres(table, districts)
    assert all(passed for _, _, passed, _ in results)
    table.loc[1, "adm2_pcode"] = "NOT_A_DISTRICT"
    with pytest.raises(SystemExit):
        district_checks.report(district_checks.check_cadastres(table, districts))


def test_boundaries_step_stages_cadastres_and_quarantines_placeholders_once(data_dir, monkeypatch):
    districts, link, points = fake_districts()
    cadastres = make_cadastres().drop(columns="geometry")
    monkeypatch.setattr(hdx, "download", lambda run_id=None: None)
    monkeypatch.setattr(district_step, "load_or_build", lambda: (districts, link, points, None))
    monkeypatch.setattr(district_step, "read_layer", lambda name: None)
    monkeypatch.setattr(district_step, "read_attributes", lambda name: cadastres)
    monkeypatch.setattr(district_checks, "check_districts", lambda *a: [])
    monkeypatch.setattr(district_checks, "check_cadastres", lambda *a: [])
    con = database.connect()
    run_pipeline.boundaries(con, "r1")
    run_pipeline.boundaries(con, "r2")                              # a second run changes nothing
    assert con.execute("SELECT count(*) FROM stg_cadastres").fetchone()[0] == 4
    assert con.execute("SELECT count(*) FROM quarantine WHERE source = 'hdx'").fetchone()[0] == 1
