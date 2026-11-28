"""Staging: parsing the raw pages and loading them idempotently (upserts)."""
import json

from shapely.geometry import box

from src.load import database
from src.transform import staging
from tests.conftest import item, write_pages, write_weather

A = box(35.4, 33.1, 35.7, 34.0)


def test_same_item_twice_keeps_the_newest_version(data_dir):
    old = item("X_0", A, "2026-10-05T08:25:10Z", "2026-10-05T14:00:00Z", cloud=10)
    new = item("X_0", A, "2026-10-05T08:25:10Z", "2026-10-05T14:00:00Z", cloud=12)
    new["properties"]["updated"] = "2026-10-06T00:00:00Z"
    write_pages(data_dir["RAW"], "r1", [new, old], page_size=1)
    items = staging.parse_items("r1")
    assert len(items) == 1 and items.loc[0, "cloud_cover"] == 12


def test_loading_twice_gives_the_same_table(data_dir):
    write_pages(data_dir["RAW"], "r1", [item("X_0", A, "2026-10-05T08:25:10Z", "2026-10-05T14:00:00Z"),
                                        item("Y_0", A, "2026-10-06T08:25:10Z", "2026-10-06T14:00:00Z")])
    items = staging.parse_items("r1")
    con = database.connect()
    database.upsert_items(con, items)
    database.upsert_items(con, items)
    assert con.execute("SELECT count(*) FROM stg_s2_items").fetchone()[0] == 2

    weather = staging.parse_weather(write_weather(data_dir["RAW"], "r1", "2026-10-01", "2026-10-02"), "r1")
    database.upsert_weather(con, weather)
    database.upsert_weather(con, weather)
    assert con.execute("SELECT count(*) FROM stg_weather").fetchone()[0] == 8 * 48


def test_raw_weather_response_uses_governorate_sidecar(data_dir):
    out = data_dir["RAW"] / "open_meteo" / "r1"
    out.mkdir(parents=True, exist_ok=True)
    path = out / "cloud_cover_2026-10.json"
    locations = [{"latitude": 33.9, "longitude": 35.5,
                  "hourly": {"time": ["2026-10-01T00:00"], "cloud_cover": [10]}}]
    path.write_text(json.dumps(locations))
    path.with_name(path.stem + ".points.json").write_text(json.dumps({"adm1_pcode": ["G1"]}))

    weather = staging.parse_weather([path], "r1")

    assert weather["adm1_pcode"].tolist() == ["G1"]
    assert weather["cloud_cover"].tolist() == [10]
    assert str(weather["hour_utc"].iloc[0]) == "2026-10-01 00:00:00+00:00"


def test_older_version_does_not_overwrite_newer(data_dir):
    newer = item("X_0", A, "2026-10-05T08:25:10Z", "2026-10-05T14:00:00Z", cloud=12)
    newer["properties"]["updated"] = "2026-10-07T00:00:00Z"
    write_pages(data_dir["RAW"], "new", [newer])
    write_pages(data_dir["RAW"], "old", [item("X_0", A, "2026-10-05T08:25:10Z", "2026-10-05T14:00:00Z", cloud=10)])
    con = database.connect()
    database.upsert_items(con, staging.parse_items("new"))
    database.upsert_items(con, staging.parse_items("old"))
    assert con.execute("SELECT cloud_cover FROM stg_s2_items").fetchone()[0] == 12
