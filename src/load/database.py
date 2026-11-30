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
    items_extracted INTEGER, fact_rows INTEGER, quarantined INTEGER, status VARCHAR, message VARCHAR,
    items_loaded INTEGER, items_left_out INTEGER);
"""
EVIDENCE_DDL = """
CREATE TABLE IF NOT EXISTS quality_results (
    run_id VARCHAR, step VARCHAR, test VARCHAR, severity VARCHAR, passed BOOLEAN, detail VARCHAR);
CREATE TABLE IF NOT EXISTS join_metrics (
    run_id VARCHAR, join_name VARCHAR, metric VARCHAR, value VARCHAR);
CREATE TABLE IF NOT EXISTS source_profile (
    run_id VARCHAR, source VARCHAR, stage VARCHAR, metric VARCHAR, value VARCHAR);
"""
# columns added after the first version: a warehouse built earlier (e.g. kept by the daily workflow) is upgraded
RUN_LOG_NEW_COLUMNS = ["items_loaded", "items_left_out"]


def _plain(frame):
    """Text columns as plain Python objects (DuckDB 1.1 does not read the new pandas 3 'str' type)."""
    text = frame.select_dtypes(include=["string", "object"]).columns
    return frame.astype({c: object for c in text})


def connect(path=WAREHOUSE):
    path.parent.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(path))
    con.execute("SET TimeZone = 'UTC'")
    con.execute(STAGING_DDL)
    con.execute(EVIDENCE_DDL)
    for column in RUN_LOG_NEW_COLUMNS:
        con.execute(f"ALTER TABLE run_log ADD COLUMN IF NOT EXISTS {column} INTEGER")
    return con


def count_rows(con, table):
    """Number of rows of a table, or None if the table does not exist yet."""
    try:
        return con.execute(f"SELECT count(*) FROM {table}").fetchone()[0]
    except duckdb.CatalogException:
        return None


def upsert_items(con, items):
    """Insert new items; replace an existing id when the new record is not older (`updated`): a later read of the
    same version replaces it too, so staging after several runs equals one offline parse of all raw files."""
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
        WHERE excluded.updated >= stg_s2_items.updated""")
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


def remove_invalid_weather(con):
    """Remove and return out-of-range values left by an earlier pipeline version."""
    invalid = con.execute("""
        SELECT adm1_pcode, hour_utc, cloud_cover
        FROM stg_weather
        WHERE cloud_cover IS NOT NULL AND NOT (cloud_cover BETWEEN 0 AND 100)""").df()
    if not invalid.empty:
        con.execute("""
            DELETE FROM stg_weather
            WHERE cloud_cover IS NOT NULL AND NOT (cloud_cover BETWEEN 0 AND 100)""")
    return invalid


def add_quarantine(con, rows):
    """rows: DataFrame with run_id, source, record_id, check_name, reason.

    A record already quarantined for the same test is not added again (the overlap window re-reads items),
    so running the pipeline twice leaves the same quarantine table. Returns the rows set aside by this run.
    """
    if rows is None or rows.empty:
        return 0
    con.register("q", _plain(rows))
    con.execute("""INSERT INTO quarantine (run_id, source, record_id, check_name, reason)
                   SELECT DISTINCT q.run_id, q.source, q.record_id, q.check_name, q.reason FROM q
                   WHERE NOT EXISTS (SELECT 1 FROM quarantine x WHERE x.source = q.source
                                     AND x.record_id = q.record_id AND x.check_name = q.check_name)""")
    con.unregister("q")
    return len(rows)


def replace_quarantine(con, source, check_names, rows):
    """Rows set aside by a rule that is re-evaluated on everything in staging at every run.

    The previous rows of these tests are replaced by the current ones, so a re-run never duplicates them and
    an item that no longer breaks the rule leaves the quarantine table.
    """
    marks = ", ".join("?" for _ in check_names)
    con.execute(f"DELETE FROM quarantine WHERE source = ? AND check_name IN ({marks})", [source, *check_names])
    return add_quarantine(con, rows)


def replace_cadastres(con, cadastres, run_id):
    """Staging table of the HDX cadastres (rebuilt from the raw zip at every run: idempotent)."""
    table = _plain(cadastres.assign(loaded_run=run_id))
    con.register("cadastres_df", table)
    con.execute("CREATE OR REPLACE TABLE stg_cadastres AS SELECT * FROM cadastres_df")
    con.unregister("cadastres_df")
    return len(cadastres)


def quarantined_ids(con, source):
    return {r[0] for r in con.execute("SELECT DISTINCT record_id FROM quarantine WHERE source = ?", [source]).fetchall()}


def start_run(con, run_id, mode, started):
    con.execute("INSERT INTO run_log (run_id, mode, started_utc, status) VALUES (?, ?, ?, 'running')",
                [run_id, mode, started])


def end_run(con, run_id, ended, status, message="", items=None, fact_rows=None, quarantined=None,
            items_loaded=None, items_left_out=None):
    con.execute("""UPDATE run_log SET ended_utc = ?, status = ?, message = ?, items_extracted = ?,
                   fact_rows = ?, quarantined = ?, items_loaded = ?, items_left_out = ? WHERE run_id = ?""",
                [ended, status, message, items, fact_rows, quarantined, items_loaded, items_left_out, run_id])


def save_evidence(con, run_id, quality=(), joins=None, profile=None):
    """Keep what a run checked: every data-test result, the join row counts and the source profile.

    Rows of the same run are replaced, so saving twice changes nothing. Kept for failed runs too.
    """
    for table in ["quality_results", "join_metrics", "source_profile"]:
        con.execute(f"DELETE FROM {table} WHERE run_id = ?", [run_id])
    if quality:
        con.executemany("INSERT INTO quality_results VALUES (?, ?, ?, ?, ?, ?)",
                        [[run_id, step, test, severity, passed, detail] for step, test, severity, passed, detail in quality])
    for join_name, values in (joins or {}).items():
        if not values:
            continue
        con.executemany("INSERT INTO join_metrics VALUES (?, ?, ?, ?)",
                        [[run_id, join_name, k, str(v)] for k, v in values.items()])
    rows = [[run_id, source, stage, metric, str(value)]
            for (source, stage), metrics in (profile or {}).items() for metric, value in metrics.items()]
    if rows:
        con.executemany("INSERT INTO source_profile VALUES (?, ?, ?, ?, ?)", rows)


def build_star_schema(con, districts, images, fact, window_start, window_end):
    """Rebuild the dimensions and the fact table from the current staging data.

    CREATE OR REPLACE makes loading idempotent: running the pipeline twice gives the same tables.
    Grains: dim_district one row per district; dim_image one row per Sentinel-2 item in the star schema;
    dim_date one row per calendar day of the observation window (days without any image included);
    fact_image_district one row per (item, district) that overlap.
    Keys are checked by the warehouse tests inside the same transaction (DuckDB foreign keys would block
    CREATE OR REPLACE of a referenced table, so the relationships are tested instead of declared).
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
    # a complete calendar of the observation window, so that days and months without any usable image still
    # exist in the date dimension (they count as 0, they do not disappear)
    con.execute("""
        CREATE OR REPLACE TABLE dim_date AS
        SELECT CAST(strftime(d, '%Y%m%d') AS INTEGER) AS date_key, CAST(d AS DATE) AS date,
               year(d) AS year, month(d) AS month, strftime(d, '%Y-%m') AS year_month,
               dayofmonth(d) AS day, dayname(d) AS weekday, isodow(d) IN (6, 7) AS is_weekend
        FROM range(CAST(? AS DATE), CAST(? AS DATE) + INTERVAL 1 DAY, INTERVAL 1 DAY) AS t(d)""",
                [window_start, window_end])
    con.execute("""
        CREATE OR REPLACE TABLE fact_image_district AS
        SELECT image_key, district_key, CAST(strftime(acq_date, '%Y%m%d') AS INTEGER) AS date_key,
               item_coverage, day_coverage, day_cloud, n_items_day, is_day_representative, is_covered_day,
               is_usable_day, day_coverage_union, day_cloud_union, is_usable_day_union,
               weather_cloud, weather_hour_utc FROM fact_df""")
    con.execute("CREATE OR REPLACE TABLE analysis_window AS SELECT CAST(? AS DATE) AS first_day, "
                "CAST(? AS DATE) AS last_day", [window_start, window_end])
    con.unregister("districts_df")
    con.unregister("images_df")
    con.unregister("fact_df")
    return con.execute("SELECT count(*) FROM fact_image_district").fetchone()[0]
