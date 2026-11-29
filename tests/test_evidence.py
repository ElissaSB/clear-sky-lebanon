"""Offline rebuild from the raw files, idempotence, profile, join counts, malformed records, MongoDB versions."""
import hashlib
import json
import shutil

import duckdb
import pytest
from shapely.geometry import box

import run_pipeline
from src.extract import earth_search, open_meteo
from src.quality import checks
from src.transform import staging
from tests.conftest import fake_districts, fake_items, item, write_pages, write_weather

ANALYTIC = ["dim_date", "dim_district", "dim_image", "fact_image_district", "stg_s2_items", "stg_weather"]


def content(path):
    """Row counts and hashes of the analytical tables (bookkeeping columns such as loaded_run left out)."""
    out = {}
    with duckdb.connect(str(path), read_only=True) as con:
        for t in ANALYTIC:
            df = con.execute(f"SELECT * FROM {t}").df().drop(columns=["loaded_run"], errors="ignore")
            text = df.astype(str).sort_values(list(df.columns)).to_csv(index=False)
            out[t] = (len(df), hashlib.sha256(text.encode()).hexdigest())
    return out


@pytest.fixture
def online_run(data_dir, monkeypatch):
    districts, link, points = fake_districts()
    monkeypatch.setattr(run_pipeline, "boundaries", lambda con, run_id: (districts, link, points))
    monkeypatch.setattr(earth_search, "extract", lambda run_id, start=None, end=None: (
        write_pages(data_dir["RAW"], run_id, fake_items()),
        {"items": 7, "pages": 3, "watermark": "2026-10-18T12:00:00Z", "incremental": True})[1])
    monkeypatch.setattr(open_meteo, "extract", lambda run_id, pts, s, e: write_weather(data_dir["RAW"], run_id))
    run_pipeline.run(run_id="online")
    return data_dir


def test_offline_rebuild_from_raw_gives_the_same_tables_twice(online_run, monkeypatch):
    data_dir = online_run
    original = content(data_dir["WAREHOUSE"])
    monkeypatch.setattr(open_meteo, "extract", lambda *a: pytest.fail("offline must not download"))
    monkeypatch.setattr(earth_search, "extract", lambda *a, **k: pytest.fail("offline must not download"))
    shutil.move(data_dir["WAREHOUSE"], data_dir["WAREHOUSE"].with_suffix(".old"))     # start from nothing
    run_pipeline.run(run_id="replay1", offline=True)
    first = content(data_dir["WAREHOUSE"])
    run_pipeline.run(run_id="replay2", offline=True)
    assert first == content(data_dir["WAREHOUSE"])            # repeat on identical inputs: identical tables
    assert first == original                                   # and identical to the warehouse built online


def test_every_run_keeps_its_profile_join_counts_and_test_results(online_run):
    data_dir = online_run
    profile = json.loads((data_dir["PROCESSED"] / "profile" / "profile_latest.json").read_text())
    assert {"earth_search | raw", "earth_search | staging", "open_meteo | raw", "open_meteo | staging"} <= set(profile["sources"])
    assert profile["sources"]["earth_search | raw"]["distinct item ids"] == 7
    with duckdb.connect(str(data_dir["WAREHOUSE"]), read_only=True) as con:
        joins = dict(con.execute("SELECT metric, value FROM join_metrics WHERE join_name = 'join1_items_x_districts'").fetchall())
        j2 = dict(con.execute("SELECT metric, value FROM join_metrics WHERE join_name = 'join2_weather'").fetchall())
        tests = con.execute("SELECT count(*), count(DISTINCT severity) FROM quality_results WHERE run_id = 'online'").fetchone()
    assert int(joins["items_in"]) == int(joins["items_matched"]) + int(joins["items_no_district"])
    assert int(joins["rows_out"]) == int(joins["pairs_kept"]) and joins["duplicate_keys"] == "0"
    assert j2["rows_in"] == j2["rows_out"] and j2["unmatched"] == "0"
    assert tests[0] > 40 and tests[1] == 4                    # stop, quarantine, warn, info


def test_malformed_geometry_and_missing_ids_are_quarantined_one_by_one(data_dir):
    good = item("GOOD", box(35.4, 33.1, 35.7, 34.0), "2026-10-09T08:25:00Z", "2026-10-09T15:00:00Z")
    broken = item("BROKEN", box(35.4, 33.1, 35.7, 34.0), "2026-10-09T08:25:00Z", "2026-10-09T15:00:00Z")
    broken["geometry"] = {"type": "Polygon", "coordinates": [[[35.4, 33.1]]]}          # one point: unreadable
    no_id_1 = item(None, box(35.4, 33.1, 35.7, 34.0), "2026-10-09T08:25:00Z", "2026-10-09T15:00:00Z")
    no_id_2 = item(None, box(35.4, 33.1, 35.7, 34.0), "2026-10-10T08:25:00Z", "2026-10-10T15:00:00Z")
    write_pages(data_dir["RAW"], "r", [good, broken, no_id_1, no_id_2], page_size=10)
    items = staging.parse_items("r")
    assert len(items) == 4 and items.attrs["missing_id"] == 2          # the two id-less records are NOT merged
    clean, quarantine, _ = checks.check_items(items, "r")
    assert list(clean["id"]) == ["GOOD"]
    q = dict(zip(quarantine["record_id"], quarantine["reason"]))
    assert q["BROKEN"].startswith("unreadable geometry")
    assert sorted(k for k in q if k.startswith("no id @ ")) == ["no id @ earth_search/r/page_001.json#2",
                                                                 "no id @ earth_search/r/page_001.json#3"]


def test_mongo_keeps_the_newest_version_whatever_the_file_order(data_dir):
    mongomock = pytest.importorskip("mongomock")
    from src.load import mongo
    whole = box(35.4, 33.1, 35.7, 34.0)
    new = item("X", whole, "2026-10-09T08:25:00Z", "2026-10-09T15:00:00Z", cloud=5)
    new["properties"]["updated"] = "2026-10-12T00:00:00Z"
    old = item("X", whole, "2026-10-09T08:25:00Z", "2026-10-09T15:00:00Z", cloud=60)
    write_pages(data_dir["RAW"], "a_run", [new])                # the newer version sorts first
    write_pages(data_dir["RAW"], "b_run", [old])
    collection = mongomock.MongoClient()["clear_sky"]["s2_items_raw"]
    mongo.load_raw(collection, data_dir["RAW"])
    assert collection.find_one({"_id": "X"})["properties"]["eo:cloud_cover"] == 5
    collection.replace_one({"_id": "X"}, {**new, "_id": "X", "_source_file": "x", "properties": {**new["properties"], "updated": "2026-12-01T00:00:00Z", "eo:cloud_cover": 1}})
    mongo.load_raw(collection, data_dir["RAW"])                 # an even newer stored document is not replaced
    assert collection.find_one({"_id": "X"})["properties"]["eo:cloud_cover"] == 1
