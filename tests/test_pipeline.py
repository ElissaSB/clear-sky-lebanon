"""End to end with fake sources: the whole pipeline runs, and running it twice gives the same tables."""
import duckdb

import run_pipeline
from src.extract import earth_search, open_meteo
from tests.conftest import fake_districts, fake_items, write_pages, write_weather


def test_pipeline_end_to_end_and_idempotent(data_dir, monkeypatch):
    districts, link, points = fake_districts()
    monkeypatch.setattr(run_pipeline, "boundaries", lambda con, run_id: (districts, link, points))

    def fake_earth_search(run_id, start=None, end=None):
        write_pages(data_dir["RAW"], run_id, fake_items())
        return {"items": len(fake_items()), "pages": 3, "watermark": "2026-10-18T12:00:00Z", "incremental": True}

    monkeypatch.setattr(earth_search, "extract", fake_earth_search)
    monkeypatch.setattr(open_meteo, "extract", lambda run_id, pts, start, end: write_weather(data_dir["RAW"], run_id))

    def tables():
        with duckdb.connect(str(data_dir["WAREHOUSE"])) as con:
            return {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0]
                    for t in ["fact_image_district", "dim_image", "dim_district", "dim_date", "stg_s2_items"]}, \
                con.execute("SELECT count(*) FROM fact_image_district WHERE is_day_representative AND is_usable_day").fetchone()[0]

    run_pipeline.run(run_id="first")
    first, usable_first = tables()
    run_pipeline.run(run_id="second")
    second, usable_second = tables()

    assert first == second and usable_first == usable_second
    assert first["dim_district"] == 26
    assert first["fact_image_district"] == 26 * 3     # Oct 5, Oct 8 (two halves, 13 districts each), Oct 15
    assert first["stg_s2_items"] == 6                 # 7 fake items, 1 quarantined
    assert first["dim_image"] == 4                    # nodata 99 and outside-Lebanon items are not in the fact
    assert usable_first == 26 * 2                     # Oct 5 and Oct 8 usable; Oct 15 too cloudy
    with duckdb.connect(str(data_dir["WAREHOUSE"])) as con:
        assert con.execute("SELECT count(*) FROM run_log WHERE status = 'success'").fetchone()[0] == 2
        assert con.execute("SELECT count(*) FROM fact_image_district WHERE weather_cloud IS NULL").fetchone()[0] == 0
    assert earth_search.read_watermark() == "2026-10-18T12:00:00Z"
