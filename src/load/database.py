"""Everything that touches the DuckDB file: staging upserts, quarantine, run log, star schema."""
import duckdb

from src.config import WAREHOUSE

STAGING_DDL = """
CREATE TABLE IF NOT EXISTS stg_s2_items (
    id VARCHAR PRIMARY KEY, acquired TIMESTAMPTZ, created TIMESTAMPTZ, updated TIMESTAMPTZ,
    generation_time TIMESTAMPTZ, platform VARCHAR, tile VARCHAR, cloud_cover DOUBLE,
    nodata_pct DOUBLE, footprint_wkt VARCHAR, raw_file VARCHAR, loaded_run VARCHAR);
CREATE TABLE IF NOT EXISTS stg_weather (
    adm1_pcode VARCHAR, hour_utc TIMESTAMPTZ, cloud_cover DOUBLE, grid_lat DOUBLE, grid_lon DOUBLE,
    loaded_run VARCHAR, PRIMARY KEY (adm1_pcode, hour_utc));
CREATE TABLE IF NOT EXISTS quarantine (
    run_id VARCHAR, source VARCHAR, record_id VARCHAR, check_name VARCHAR, reason VARCHAR,
    quarantined_utc TIMESTAMPTZ DEFAULT now());
CREATE TABLE IF NOT EXISTS run_log (
    run_id VARCHAR PRIMARY KEY, mode VARCHAR, started_utc TIMESTAMPTZ, ended_utc TIMESTAMPTZ,
    items_extracted INTEGER, fact_rows INTEGER, quarantined INTEGER, status VARCHAR, message VARCHAR);
"""


def _plain(frame):
    """Text columns as plain Python objects (DuckDB 1.1 does not read the new pandas 3 'str' type)."""
    text = frame.select_dtypes(include=["string", "object"]).columns
    return frame.astype({c: object for c in text})


def connect(path=WAREHOUSE):
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    con.execute(STAGING_DDL)
    return con


def upsert_items(con, items):
    """Insert new items; replace an existing id only when the new record is more recent (`updated`)."""
    if items.empty:
        return 0
    con.register("new_items", _plain(items))
    con.execute("""
        INSERT INTO stg_s2_items
        SELECT id, acquired, created, updated, generation_time, platform, tile, cloud_cover,
               nodata_pct, footprint_wkt, raw_file, loaded_run FROM new_items
        ON CONFLICT (id) DO UPDATE SET
            acquired = excluded.acquired, created = excluded.created, updated = excluded.updated,
            generation_time = excluded.generation_time, platform = excluded.platform, tile = excluded.tile,
            cloud_cover = excluded.cloud_cover, nodata_pct = excluded.nodata_pct,
            footprint_wkt = excluded.footprint_wkt, raw_file = excluded.raw_file, loaded_run = excluded.loaded_run
        WHERE excluded.updated > stg_s2_items.updated""")
    con.unregister("new_items")
    return len(items)


def upsert_weather(con, weather):
    if weather.empty:
        return 0
    con.register("new_weather", _plain(weather))
    con.execute("""
        INSERT INTO stg_weather
        SELECT adm1_pcode, hour_utc, cloud_cover, grid_lat, grid_lon, loaded_run FROM new_weather
        ON CONFLICT (adm1_pcode, hour_utc) DO UPDATE SET
            cloud_cover = excluded.cloud_cover, grid_lat = excluded.grid_lat,
            grid_lon = excluded.grid_lon, loaded_run = excluded.loaded_run""")
    con.unregister("new_weather")
    return len(weather)


def add_quarantine(con, rows):
    """rows: DataFrame with run_id, source, record_id, check_name, reason."""
    if rows is None or rows.empty:
        return 0
    con.register("q", _plain(rows))
    con.execute("INSERT INTO quarantine (run_id, source, record_id, check_name, reason) "
                "SELECT run_id, source, record_id, check_name, reason FROM q")
    con.unregister("q")
    return len(rows)


def quarantined_ids(con, source):
    return {r[0] for r in con.execute("SELECT DISTINCT record_id FROM quarantine WHERE source = ?", [source]).fetchall()}


def start_run(con, run_id, mode, started):
    con.execute("INSERT INTO run_log (run_id, mode, started_utc, status) VALUES (?, ?, ?, 'running')",
                [run_id, mode, started])


def end_run(con, run_id, ended, status, message="", items=None, fact_rows=None, quarantined=None):
    con.execute("""UPDATE run_log SET ended_utc = ?, status = ?, message = ?, items_extracted = ?,
                   fact_rows = ?, quarantined = ? WHERE run_id = ?""",
                [ended, status, message, items, fact_rows, quarantined, run_id])


def build_star_schema(con, districts, images, fact):
    """Rebuild the dimensions and the fact table from the current staging data.

    CREATE OR REPLACE makes loading idempotent: running the pipeline twice gives the same tables.
    """
    con.register("districts_df", _plain(districts))
    con.register("images_df", _plain(images))
    con.register("fact_df", _plain(fact))
    con.execute("""
        CREATE OR REPLACE TABLE dim_district AS
        SELECT adm2_pcode AS district_key, adm2_name AS district, adm1_pcode AS governorate_code,
               adm1_name AS governorate, area_km2 FROM districts_df""")
    con.execute("""
        CREATE OR REPLACE TABLE dim_image AS
        SELECT id AS image_key, platform, tile, acquired, created, generation_time, cloud_cover,
               nodata_pct, delay_h, processing_h FROM images_df""")
    con.execute("""
        CREATE OR REPLACE TABLE dim_date AS
        SELECT DISTINCT CAST(strftime(acq_date, '%Y%m%d') AS INTEGER) AS date_key, acq_date AS date,
               year(acq_date) AS year, month(acq_date) AS month, strftime(acq_date, '%Y-%m') AS year_month,
               dayofmonth(acq_date) AS day, dayname(acq_date) AS weekday
        FROM fact_df""")
    con.execute("""
        CREATE OR REPLACE TABLE fact_image_district AS
        SELECT image_key, district_key, CAST(strftime(acq_date, '%Y%m%d') AS INTEGER) AS date_key,
               item_coverage, day_coverage, day_cloud, n_items_day, is_day_representative,
               is_usable_day, weather_cloud, weather_hour_utc FROM fact_df""")
    con.unregister("districts_df")
    con.unregister("images_df")
    con.unregister("fact_df")
    return con.execute("SELECT count(*) FROM fact_image_district").fetchone()[0]
