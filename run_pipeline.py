"""The whole pipeline in one command, from extraction to the loaded warehouse.

    python run_pipeline.py --start 2026-05-19 --end 2026-11-20   # one fixed period (backfill of the window)
    python run_pipeline.py                                       # incremental (watermark - 2 days); first run = backfill
    python run_pipeline.py --offline                             # rebuild from the saved raw files only (no internet)
    CLEAR_SKY_DATA=data_pilot python run_pipeline.py --start 2026-10-01 --end 2026-10-31   # pilot in its own folder

Order: boundaries (staging + tests) -> Earth Search (raw pages saved untouched) -> raw profile -> staging +
item tests (quarantine) -> Join 1 (items x districts, approved rule) -> Open-Meteo (raw saved, rows tested,
quarantine) -> Join 2 (nearest UTC hour) -> fact tests -> star schema in one transaction (warehouse tests,
volume tests, commit) -> watermark saved -> staging profile. Every run is written to run_log (start, end, rows,
status), with its data-test results, join row counts and source profile (quality_results, join_metrics,
source_profile). A failed run rolls back the star schema and does not move the watermark.
"""
import argparse
import logging
from datetime import datetime, timezone

import duckdb
import pandas as pd

from src.config import LOGS, OBSERVATION_END, OBSERVATION_START, PROCESSED
from src.extract import earth_search, hdx, open_meteo
from src.load import database
from src.quality import checks, district_checks, warehouse_checks
from src.transform import districts as district_step
from src.transform import joins, profile, staging

log = logging.getLogger("pipeline")


def setup_logging():
    LOGS.mkdir(parents=True, exist_ok=True)
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                        handlers=[logging.FileHandler(LOGS / "pipeline.log"), logging.StreamHandler()])


def boundaries(con, run_id):
    """HDX zip -> staging table of the cadastres, 26 districts + governorate link + weather points, all tested."""
    hdx.download(run_id)
    districts, link, points, _ = district_step.load_or_build()
    official = district_step.read_layer("lbn_admin2")
    district_checks.report(district_checks.check_districts(districts, link, official))   # tested on every run

    # staging table of source 3: one row per HDX polygon, placeholders flagged and set aside (never deleted)
    cadastres = district_step.cadastre_table(district_step.read_attributes("lbn_admin3"))
    district_checks.report(district_checks.check_cadastres(cadastres, districts))
    database.replace_cadastres(con, cadastres, run_id)
    bad = cadastres[~cadastres["is_valid"]]
    database.replace_quarantine(con, "hdx", ["real cadastre"], pd.DataFrame({
        "run_id": run_id, "source": "hdx",
        "record_id": bad["adm3_pcode"].astype(str) + "-row" + bad.index.astype(str),   # every placeholder has code 0
        "check_name": "real cadastre", "reason": bad["reason"]}))
    log.info("row accounting, boundaries: %d HDX polygons = %d real cadastres + %d placeholders in quarantine",
             len(cadastres), int(cadastres["is_valid"].sum()), len(bad))
    return districts, link, points


def load_weather(con, run_id, items, link, points, offline=False):
    """Download only the weather hours that are still missing (or, offline, re-read every saved response),
    test every downloaded row (bad rows go to quarantine), then test the weather table."""
    governorates = list(points["adm1_pcode"])
    legacy_bad = database.remove_invalid_weather(con)
    if not legacy_bad.empty:
        _, quarantine, results = checks.check_weather_rows(legacy_bad, run_id, governorates)
        checks.report(results, "weather_rows")
        database.add_quarantine(con, quarantine)

    if offline:
        files = staging.all_weather_files()
    else:
        needed = joins.weather_hours_needed(items, link)
        have = con.execute("SELECT adm1_pcode, hour_utc FROM stg_weather WHERE cloud_cover IS NOT NULL").df()
        if not have.empty:
            have["hour_utc"] = pd.to_datetime(have["hour_utc"], utc=True)
            needed = needed.merge(have, how="left", indicator=True).query("_merge == 'left_only'")
        files = [] if needed.empty else open_meteo.extract(run_id, points, needed["hour_utc"].min().date(),
                                                           needed["hour_utc"].max().date())
    if files:
        downloaded = staging.parse_weather(files, run_id)
        clean, quarantine, results = checks.check_weather_rows(downloaded, run_id, governorates)
        checks.report(results, "weather_rows")
        database.add_quarantine(con, quarantine)           # bad rows are set aside before anything is saved
        database.upsert_weather(con, clean[staging.STAGED_WEATHER])
        log.info("row accounting, weather: %d rows read = %d saved to staging + %d quarantined + %d identical copies",
                 len(downloaded), len(clean), len(quarantine), len(downloaded) - len(clean) - len(quarantine))
    weather = con.execute("SELECT * FROM stg_weather").df()
    checks.report(checks.check_weather(weather), "weather")
    return weather


def in_window(acquired, start, end):
    """True for acquisitions on a UTC date between start and end (both included)."""
    day = acquired.dt.tz_convert("UTC").dt.normalize().dt.tz_localize(None)
    return (day >= pd.Timestamp(start)) & (day <= pd.Timestamp(end))


def run(start=None, end=None, run_id=None, offline=False):
    run_id = run_id or datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    mode = ("offline rebuild" if offline else f"period {start}..{end}" if start and end else "incremental")
    window = (start, end) if start and end else (OBSERVATION_START, OBSERVATION_END)
    con = database.connect()
    database.start_run(con, run_id, mode, datetime.now(timezone.utc))
    log.info("run %s (%s), observation window %s..%s", run_id, mode, *window)
    checks.RESULTS.clear()
    counts, join_metrics, source_profile = {}, {}, {}
    try:
        districts, link, points = boundaries(con, run_id)
        staged_before = database.count_rows(con, "stg_s2_items") or 0       # for the volume tests
        fact_before = database.count_rows(con, "fact_image_district")

        # Earth Search: raw pages -> staging (tested; bad rows to quarantine; upsert by id)
        if offline:
            items = staging.parse_items(run_id, pages=staging.all_item_pages())
            result = {"items": items.attrs["features_read"], "pages": None, "watermark": None, "incremental": False}
        else:
            result = earth_search.extract(run_id, start, end)
            items = staging.parse_items(run_id)
        counts["items"] = result["items"]
        source_profile.update(profile.raw_profile())                        # before any cleaning
        clean, quarantine, results = checks.check_items(items, run_id)
        checks.report(results, "items")
        counts["quarantined"] = database.add_quarantine(con, quarantine)
        database.upsert_items(con, clean)
        counts["items_loaded"] = len(clean)
        staged_after = database.count_rows(con, "stg_s2_items")

        # Everything in staging is re-joined, so late or updated items fix earlier months too;
        # only acquisitions inside the observation window enter the star schema
        all_items = con.execute("SELECT * FROM stg_s2_items").df()
        for col in ["acquired", "created", "updated", "generation_time"]:
            all_items[col] = pd.to_datetime(all_items[col], utc=True)
        inside = in_window(all_items["acquired"], *window)
        n_outside_window = int((~inside).sum())
        kept, left_out = joins.split_nodata(all_items[inside])
        join_metrics["join1_items_x_districts"] = {}
        fact = (joins.district_days(kept, districts, join_metrics["join1_items_x_districts"]) if len(kept)
                else pd.DataFrame(columns=joins.FACT_COLUMNS))
        if fact.empty:                       # stop rule: nothing to load, keep the previous star schema
            raise SystemExit("Stopped: no Sentinel-2 image over a Lebanese district in this period")
        checks.report(checks.check_join1(join_metrics["join1_items_x_districts"]), "join1")
        weather = load_weather(con, run_id, kept[kept["id"].isin(fact["image_key"])], link, points, offline)
        source_profile.update(profile.raw_profile())                        # now with the weather responses too

        rows_before = len(fact)
        join_metrics["join2_weather"] = {}
        fact = joins.attach_weather(fact, link, weather, join_metrics["join2_weather"])
        checks.report(checks.check_join2(join_metrics["join2_weather"]), "join2")
        images = joins.image_table(kept[kept["id"].isin(fact["image_key"])])
        outside_ids = kept.loc[~kept["id"].isin(fact["image_key"]), "id"]
        n_outside = len(outside_ids)
        # items that the rules leave out are set aside with their reason, so every row can be accounted for
        database.replace_quarantine(con, "earth_search", [checks.RULE_NODATA, checks.RULE_OUTSIDE],
                                    checks.rule_quarantine(left_out, outside_ids, run_id))
        counts["items_left_out"] = len(left_out) + n_outside
        checks.report(checks.check_fact(fact, rows_before, districts, images, len(left_out), n_outside,
                                        n_staging=len(all_items), n_outside_window=n_outside_window,
                                        quarantined_weather=database.quarantined_ids(con, "open_meteo")), "fact")

        district_table = districts.drop(columns="geometry").merge(
            link[["adm2_pcode", "adm1_pcode", "adm1_name"]], on="adm2_pcode", validate="one_to_one")
        # The star schema is rebuilt inside a transaction: if a test on the loaded tables fails, everything is
        # rolled back and the warehouse keeps its previous (correct) tables.
        con.execute("BEGIN TRANSACTION")
        try:
            counts["fact_rows"] = database.build_star_schema(con, pd.DataFrame(district_table), images, fact, *window)
            checks.report(warehouse_checks.check_warehouse(con), "warehouse")
            checks.report(checks.check_volume(staged_before, staged_after, fact_before, counts["fact_rows"],
                                              result["items"], result["incremental"]), "volume")
            con.execute("COMMIT")
        except BaseException:
            try:
                con.execute("ROLLBACK")
            except duckdb.Error:
                pass
            raise
        # the watermark moves only now, after the warehouse is committed: a failed run is read again next time
        if result["incremental"] and result["watermark"]:
            earth_search.save_watermark(result["watermark"], run_id)
        source_profile.update(profile.staging_profile(con))
        profile.save(source_profile, run_id)
        usable = con.execute("SELECT count(*) FROM fact_image_district WHERE is_day_representative "
                             "AND is_usable_day").fetchone()[0]
        log.info("row accounting, items: %d features read = %d distinct ids + %d older versions collapsed "
                 "(+ %d records without an id)", items.attrs.get("features_read", result["items"]),
                 items["id"].nunique(), items.attrs.get("superseded_versions", 0), items.attrs.get("missing_id", 0))
        log.info("row accounting, items: %d records = %d loaded into staging + %d quarantined by the item tests",
                 len(items), len(clean), len(items) - len(clean))
        log.info("row accounting, staging: %d items = %d in the star schema + %d left out by rules "
                 "(%d almost empty, %d outside Lebanon, in quarantine) + %d acquired outside the window",
                 len(all_items), len(images), counts["items_left_out"], len(left_out), n_outside, n_outside_window)
        log.info("star schema: %d fact rows, %d usable district-days", counts["fact_rows"], usable)
        database.end_run(con, run_id, datetime.now(timezone.utc), "success", "", counts.get("items"),
                         counts.get("fact_rows"), counts.get("quarantined"), counts.get("items_loaded"),
                         counts.get("items_left_out"))
    except BaseException as error:          # also SystemExit from a failed 'stop' test
        log.error("run %s failed: %s", run_id, error)
        database.end_run(con, run_id, datetime.now(timezone.utc), "failed", str(error)[:500],
                         counts.get("items"), counts.get("fact_rows"), counts.get("quarantined"),
                         counts.get("items_loaded"), counts.get("items_left_out"))
        raise
    finally:
        database.save_evidence(con, run_id, checks.RESULTS, join_metrics, source_profile)
        con.close()
    return counts


def main():
    parser = argparse.ArgumentParser(description="Clear Sky Lebanon pipeline")
    parser.add_argument("--start", help="first acquisition date, YYYY-MM-DD (with --end: one period only)")
    parser.add_argument("--end", help="last acquisition date, YYYY-MM-DD")
    parser.add_argument("--offline", action="store_true",
                        help="no internet: rebuild staging and the star schema from the saved raw files")
    args = parser.parse_args()
    if bool(args.start) != bool(args.end):
        parser.error("--start and --end go together")
    setup_logging()
    PROCESSED.mkdir(parents=True, exist_ok=True)
    run(args.start, args.end, offline=args.offline)


if __name__ == "__main__":
    main()
