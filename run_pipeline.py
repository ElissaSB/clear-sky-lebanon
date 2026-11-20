"""The whole pipeline in one command.

    python run_pipeline.py                                   # backfill (first run) or incremental (next runs)
    python run_pipeline.py --start 2026-10-01 --end 2026-10-31   # one period only (pilot month)

Order: boundaries -> Earth Search -> staging + item tests -> Open-Meteo -> joins + rules ->
fact tests -> star schema. Every run is written to the run_log table (start, end, rows, status).
"""
import argparse
import logging
from datetime import datetime, timezone

import pandas as pd

from src.config import LOGS, PROCESSED
from src.extract import earth_search, hdx, open_meteo
from src.load import database
from src.quality import checks, district_checks
from src.transform import districts as district_step
from src.transform import joins, staging

log = logging.getLogger("pipeline")


def setup_logging():
    LOGS.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.FileHandler(LOGS / "pipeline.log"), logging.StreamHandler()])


def boundaries(con, run_id):
    """HDX zip -> 26 districts + governorate link + weather points, tested."""
    hdx.download(run_id)
    districts, link, points, placeholders = district_step.load_or_build()
    official = district_step.read_layer("lbn_admin2")
    district_checks.report(district_checks.check_districts(districts, link, official))   # tested on every run
    if placeholders is not None:                                                         # only when (re)built
        database.add_quarantine(con, pd.DataFrame({
            "run_id": run_id, "source": "hdx", "record_id": placeholders["adm3_pcode"].astype(str),
            "check_name": "real cadastre", "reason": placeholders["reason"]}))
    return districts, link, points


def load_weather(con, run_id, items, link, points):
    """Download only the weather hours that are still missing, then test the weather table."""
    needed = joins.weather_hours_needed(items, link)
    have = con.execute("SELECT adm1_pcode, hour_utc FROM stg_weather").df()
    if not have.empty:
        have["hour_utc"] = pd.to_datetime(have["hour_utc"], utc=True)
        needed = needed.merge(have, how="left", indicator=True).query("_merge == 'left_only'")
    if not needed.empty:
        files = open_meteo.extract(run_id, points, needed["hour_utc"].min().date(), needed["hour_utc"].max().date())
        database.upsert_weather(con, staging.parse_weather(files, run_id))
    weather = con.execute("SELECT * FROM stg_weather").df()
    checks.report(checks.check_weather(weather), "weather")
    return weather


def run(start=None, end=None, run_id=None):
    run_id = run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    mode = f"period {start}..{end}" if start and end else "incremental"
    con = database.connect()
    database.start_run(con, run_id, mode, datetime.now(timezone.utc))
    log.info("run %s (%s)", run_id, mode)
    counts = {}
    try:
        districts, link, points = boundaries(con, run_id)

        # Earth Search: raw pages -> staging (tested; bad rows to quarantine; upsert by id)
        result = earth_search.extract(run_id, start, end)
        items = staging.parse_items(run_id)
        clean, quarantine, results = checks.check_items(items, run_id)
        checks.report(results, "items")
        counts["quarantined"] = database.add_quarantine(con, quarantine)
        database.upsert_items(con, clean)
        if result["incremental"] and result["watermark"]:
            earth_search.save_watermark(result["watermark"], run_id)   # only once the items are loaded
        counts["items"] = result["items"]

        # Everything in staging is re-joined, so late or updated items fix earlier months too
        all_items = con.execute("SELECT * FROM stg_s2_items").df()
        for col in ["acquired", "created", "updated", "generation_time"]:
            all_items[col] = pd.to_datetime(all_items[col], utc=True)
        kept, left_out = joins.split_nodata(all_items)
        fact = joins.district_days(kept, districts) if len(kept) else kept.iloc[0:0]
        if fact.empty:                       # stop rule: nothing to load, keep the previous star schema
            raise SystemExit("Stopped: no Sentinel-2 image over a Lebanese district in this period")
        weather = load_weather(con, run_id, kept[kept["id"].isin(fact["image_key"])], link, points)

        rows_before = len(fact)
        fact = joins.attach_weather(fact, link, weather)
        images = joins.image_table(kept[kept["id"].isin(fact["image_key"])])
        n_outside = int((~kept["id"].isin(fact["image_key"])).sum())
        checks.report(checks.check_fact(fact, rows_before, districts, images, len(left_out), n_outside), "fact")

        district_table = districts.drop(columns="geometry").merge(
            link[["adm2_pcode", "adm1_pcode", "adm1_name"]], on="adm2_pcode")
        counts["fact_rows"] = database.build_star_schema(con, pd.DataFrame(district_table), images, fact)
        usable = con.execute("SELECT count(*) FROM fact_image_district WHERE is_day_representative "
                             "AND is_usable_day").fetchone()[0]
        log.info("star schema: %d fact rows, %d usable district-days", counts["fact_rows"], usable)
        database.end_run(con, run_id, datetime.now(timezone.utc), "success", "", counts.get("items"),
                         counts.get("fact_rows"), counts.get("quarantined"))
    except BaseException as error:          # also SystemExit from a failed 'stop' test
        log.error("run %s failed: %s", run_id, error)
        database.end_run(con, run_id, datetime.now(timezone.utc), "failed", str(error)[:500],
                         counts.get("items"), counts.get("fact_rows"), counts.get("quarantined"))
        raise
    finally:
        con.close()
    return counts


def main():
    parser = argparse.ArgumentParser(description="Clear Sky Lebanon pipeline")
    parser.add_argument("--start", help="first acquisition date, YYYY-MM-DD (with --end: one period only)")
    parser.add_argument("--end", help="last acquisition date, YYYY-MM-DD")
    args = parser.parse_args()
    if bool(args.start) != bool(args.end):
        parser.error("--start and --end go together")
    setup_logging()
    PROCESSED.mkdir(parents=True, exist_ok=True)
    run(args.start, args.end)


if __name__ == "__main__":
    main()
