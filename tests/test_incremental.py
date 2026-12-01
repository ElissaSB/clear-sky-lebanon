"""Incremental extraction: overlap window, late items, empty answers, failed loads and recovery (no internet)."""
import json

import duckdb
import pytest
from shapely.geometry import box

import run_pipeline
from src.extract import earth_search, open_meteo
from src.quality import warehouse_checks
from src.transform import staging
from tests.conftest import fake_districts, fake_items, item, write_pages, write_weather
from tests.test_extract import FakeSession

WHOLE = box(35.4, 33.1, 35.7, 34.0)
REAL_EXTRACT = earth_search.extract


def page(features):
    return {"features": features, "links": [], "numberMatched": len(features)}


def test_empty_answer_keeps_the_watermark(data_dir, monkeypatch):
    earth_search.save_watermark("2026-10-18T12:00:00Z", "before")
    monkeypatch.setattr(earth_search, "pause", lambda: None)
    session = FakeSession([page([])])
    result = earth_search.extract("r1", session=session)
    assert session.calls[0][1]["query"] == {"created": {"gte": "2026-10-16T12:00:00Z"}}     # watermark - 2 days
    assert result["items"] == 0 and result["watermark"] == "2026-10-18T12:00:00Z" and result["complete"]


def test_late_item_inside_the_overlap_is_read_and_staged(data_dir, monkeypatch):
    """An item indexed late (created 1 day before the watermark) is inside the 2-day overlap: it is read."""
    earth_search.save_watermark("2026-10-18T12:00:00Z", "before")
    monkeypatch.setattr(earth_search, "pause", lambda: None)
    late = item("LATE", WHOLE, "2026-10-16T08:25:00Z", "2026-10-17T12:00:00Z")
    result = earth_search.extract("r2", session=FakeSession([page([late])]))
    items = staging.parse_items("r2")
    assert list(items["id"]) == ["LATE"] and result["watermark"] == "2026-10-18T12:00:00Z"   # never goes back


def test_same_id_in_two_pages_keeps_one_row_deterministically(data_dir):
    a = item("X", WHOLE, "2026-10-09T08:25:00Z", "2026-10-09T15:00:00Z", cloud=5)
    b = item("X", WHOLE, "2026-10-09T08:25:00Z", "2026-10-09T15:00:00Z", cloud=7)     # same `updated`
    write_pages(data_dir["RAW"], "r", [a, b], page_size=1)
    first = staging.parse_items("r")
    second = staging.parse_items("r")
    assert len(first) == 1 and first["cloud_cover"].iloc[0] == second["cloud_cover"].iloc[0] == 7   # later page wins
    assert first.attrs["superseded_versions"] == 1


def test_staging_after_two_runs_equals_one_offline_parse_of_all_raw_files(data_dir):
    # the same version read again in a later run (same `updated`): staging must not depend on the reading history
    from src.load import database
    first = item("X", WHOLE, "2026-10-09T08:25:00Z", "2026-10-09T15:00:00Z", cloud=5)
    again = item("X", WHOLE, "2026-10-09T08:25:00Z", "2026-10-09T15:00:00Z", cloud=5)
    write_pages(data_dir["RAW"], "20261001T000000Z", [first])
    write_pages(data_dir["RAW"], "20261002T000000Z", [again])
    con = database.connect()
    for run_id in ["20261001T000000Z", "20261002T000000Z"]:
        database.upsert_items(con, staging.parse_items(run_id))
    live = con.execute("SELECT id, raw_file FROM stg_s2_items").fetchall()
    offline = staging.latest_versions(staging.read_pages(staging.all_item_pages()), "replay")
    assert live == list(zip(offline["id"], offline["raw_file"]))


@pytest.fixture
def pipeline(data_dir, monkeypatch):
    districts, link, points = fake_districts()
    monkeypatch.setattr(run_pipeline, "boundaries", lambda con, run_id: (districts, link, points))
    monkeypatch.setattr(open_meteo, "extract", lambda run_id, pts, s, e: write_weather(data_dir["RAW"], run_id))

    def run(run_id, features, watermark):
        monkeypatch.setattr(earth_search, "extract", lambda run_id_, start=None, end=None: (
            write_pages(data_dir["RAW"], run_id_, features),
            {"items": len(features), "pages": 1, "watermark": watermark, "incremental": True})[1])
        return run_pipeline.run(run_id=run_id)
    return run


def sql(data_dir, query):
    with duckdb.connect(str(data_dir["WAREHOUSE"]), read_only=True) as con:
        return con.execute(query).fetchall()


def test_failed_warehouse_load_keeps_tables_and_watermark_and_the_next_run_recovers(data_dir, pipeline, monkeypatch):
    pipeline("first", fake_items(), "2026-10-18T12:00:00Z")
    assert earth_search.read_watermark() == "2026-10-18T12:00:00Z"
    before = sql(data_dir, "SELECT count(*), sum(is_usable_day::INT) FROM fact_image_district")

    new = item("NEW", WHOLE, "2026-10-20T08:25:00Z", "2026-10-20T15:00:00Z")
    real_check = warehouse_checks.check_warehouse
    monkeypatch.setattr(warehouse_checks, "check_warehouse", lambda con: [("forced failure", "stop", False, "")])
    with pytest.raises(SystemExit):
        pipeline("second", [new], "2026-10-20T15:00:00Z")
    assert earth_search.read_watermark() == "2026-10-18T12:00:00Z"            # not moved by the failed run
    assert sql(data_dir, "SELECT count(*), sum(is_usable_day::INT) FROM fact_image_district") == before
    assert sql(data_dir, "SELECT status FROM run_log WHERE run_id = 'second'") == [("failed",)]
    assert sql(data_dir, "SELECT count(*) FROM quality_results WHERE run_id = 'second' AND NOT passed") == [(1,)]

    monkeypatch.setattr(warehouse_checks, "check_warehouse", real_check)
    pipeline("third", [new], "2026-10-20T15:00:00Z")                            # the same items are read again
    assert earth_search.read_watermark() == "2026-10-20T15:00:00Z"
    assert sql(data_dir, "SELECT count(*) FROM dim_image WHERE image_key = 'NEW'") == [(1,)]
    assert sql(data_dir, "SELECT status FROM run_log WHERE run_id = 'third'") == [("success",)]


def test_failure_before_loading_does_not_move_the_watermark(data_dir, pipeline, monkeypatch):
    pipeline("first", fake_items(), "2026-10-18T12:00:00Z")
    def broken(*args, **kwargs):
        raise ConnectionError("weather step failed")
    monkeypatch.setattr(run_pipeline.joins, "attach_weather", broken)
    late = item("LATE", WHOLE, "2026-10-21T08:25:00Z", "2026-10-21T15:00:00Z")
    with pytest.raises(ConnectionError):
        pipeline("second", [late], "2026-10-21T15:00:00Z")
    assert earth_search.read_watermark() == "2026-10-18T12:00:00Z"


def test_incomplete_answer_fails_the_run_and_changes_nothing(data_dir, pipeline, monkeypatch):
    pipeline("first", fake_items(), "2026-10-18T12:00:00Z")
    before = sql(data_dir, "SELECT count(*), sum(is_usable_day::INT) FROM fact_image_district")
    monkeypatch.setattr(earth_search, "pause", lambda: None)
    short = {"features": [item("NEW", WHOLE, "2026-10-20T08:25:00Z", "2026-10-20T15:00:00Z")], "links": [],
             "numberMatched": 5}                                                   # 1 item sent, 5 announced
    monkeypatch.setattr(earth_search, "extract",
                        lambda run_id, start=None, end=None: REAL_EXTRACT(run_id, start, end, session=FakeSession([short])))
    with pytest.raises(RuntimeError, match="incomplete"):
        run_pipeline.run(run_id="second")
    assert earth_search.read_watermark() == "2026-10-18T12:00:00Z"
    assert sql(data_dir, "SELECT count(*), sum(is_usable_day::INT) FROM fact_image_district") == before
    assert sql(data_dir, "SELECT count(*) FROM stg_s2_items WHERE id = 'NEW'") == [(0,)]
    assert sql(data_dir, "SELECT status FROM run_log WHERE run_id = 'second'") == [("failed",)]


def test_watermark_file_is_written_atomically(data_dir):
    earth_search.save_watermark("2026-10-18T12:00:00Z", "r")
    files = sorted(p.name for p in earth_search.WATERMARK_FILE.parent.iterdir())
    assert files == ["earth_search_watermark.json"]                             # no temporary file left
    assert json.loads(earth_search.WATERMARK_FILE.read_text())["created"] == "2026-10-18T12:00:00Z"


def test_watermark_of_another_window_is_not_used(data_dir):
    # a state saved before the window was fixed (old file without window_start, or another start date) must not
    # skip the items acquired since the start of the current window: the run reads the whole window again
    earth_search.STATE.mkdir(parents=True, exist_ok=True)
    earth_search.WATERMARK_FILE.write_text(json.dumps({"created": "2026-11-30T13:44:24Z", "run_id": "old"}))
    assert earth_search.read_watermark() is None
    earth_search.WATERMARK_FILE.write_text(json.dumps({"created": "2026-11-30T13:44:24Z", "run_id": "old",
                                                       "window_start": "2026-05-21"}))
    assert earth_search.read_watermark() is None
    earth_search.save_watermark("2026-11-30T13:44:24Z", "new")
    assert earth_search.read_watermark() == "2026-11-30T13:44:24Z"
    body = earth_search.build_request(watermark=None)
    assert body["datetime"].startswith(f"{earth_search.OBSERVATION_START}T00:00:00Z/")
    assert "query" not in body
