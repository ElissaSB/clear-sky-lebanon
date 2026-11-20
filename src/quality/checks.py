"""Data tests for the Sentinel-2 items, the weather and the fact table.

Each test gives (name, severity, passed, detail), like the district tests.
    stop       -> the pipeline stops; nothing is loaded into the star schema
    quarantine -> the bad rows go to the quarantine table, the rest continues
    warn       -> written to the log, the pipeline continues
"""
import logging
from datetime import datetime, timedelta, timezone

import pandas as pd
from shapely import wkt

from src.config import N_DISTRICTS, N_GOVERNORATES

log = logging.getLogger(__name__)


def _quarantine_rows(bad, reason, check_name, run_id):
    return pd.DataFrame({"run_id": run_id, "source": "earth_search", "record_id": bad["id"].astype(str),
                         "check_name": check_name, "reason": reason})


def _valid_footprint(text):
    try:
        geom = wkt.loads(text)
        return geom.is_valid and not geom.is_empty
    except Exception:
        return False


def check_items(items, run_id):
    """Item tests. Returns (clean items, quarantine rows, results)."""
    tests = [
        ("item has id, times and footprint",
         items[["id", "acquired", "created", "footprint_wkt"]].isna().any(axis=1), "missing required field"),
        ("cloud cover between 0 and 100",
         ~items["cloud_cover"].between(0, 100), "eo:cloud_cover missing or outside 0-100"),
        ("nodata percentage between 0 and 100",
         ~items["nodata_pct"].between(0, 100), "s2:nodata_pixel_percentage missing or outside 0-100"),
        ("indexed after acquisition (no negative delay)",
         items["created"] < items["acquired"], "created is before the acquisition time"),
    ]
    bad_any = pd.Series(False, index=items.index)
    quarantine, results = [], []
    for name, bad, reason in tests:
        bad = bad.fillna(True) & ~bad_any            # each bad row is quarantined once, for its first problem
        quarantine.append(_quarantine_rows(items[bad], reason, name, run_id))
        results.append((name, "quarantine", not bad.any(), f"{int(bad.sum())} quarantined"))
        bad_any |= bad
    footprint_bad = ~items["footprint_wkt"].map(_valid_footprint) & ~bad_any
    quarantine.append(_quarantine_rows(items[footprint_bad], "invalid or empty footprint", "valid footprint", run_id))
    results.append(("valid footprint", "quarantine", not footprint_bad.any(), f"{int(footprint_bad.sum())} quarantined"))
    bad_any |= footprint_bad
    return items[~bad_any].copy(), pd.concat(quarantine, ignore_index=True), results


def check_weather(weather):
    """Weather tests on the whole weather staging table."""
    return [
        ("weather cloud cover between 0 and 100", "stop",
         bool(weather["cloud_cover"].dropna().between(0, 100).all()), ""),
        ("one weather row per governorate and hour", "stop",
         not weather.duplicated(["adm1_pcode", "hour_utc"]).any(), ""),
        ("weather for all 8 governorates", "stop",
         weather["adm1_pcode"].nunique() == N_GOVERNORATES, f"{weather['adm1_pcode'].nunique()} governorates"),
    ]


def check_fact(fact, rows_before_weather, districts, images, n_left_out, n_outside, now=None):
    """Tests on the joined table, before the star schema is written."""
    now = now or datetime.now(timezone.utc)
    reps = fact[fact["is_day_representative"]]
    missing = fact["weather_cloud"].isna()
    recent = fact["acquired"] >= pd.Timestamp(now - timedelta(days=2))      # weather not published yet
    return [
        ("join 2 kept every row", "stop", len(fact) == rows_before_weather,
         f"{rows_before_weather} -> {len(fact)} rows"),
        ("every image finds its weather row (older than 2 days)", "stop", not (missing & ~recent).any(),
         f"{int((missing & ~recent).sum())} missing"),
        ("recent images still without weather", "warn", not (missing & recent).any(),
         f"{int((missing & recent).sum())} rows, filled on the next run"),
        ("one representative image per district and date", "stop",
         bool((fact.groupby(["district_key", "acq_date"])["is_day_representative"].sum() == 1).all()), ""),
        ("no duplicate image-district rows", "stop", not fact.duplicated(["image_key", "district_key"]).any(), ""),
        ("every fact district is one of the 26", "stop",
         set(fact["district_key"]) <= set(districts["adm2_pcode"]) and len(districts) == N_DISTRICTS, ""),
        ("every fact image is in the image table", "stop", set(fact["image_key"]) <= set(images["id"]), ""),
        ("coverage between 0 and 1", "stop",
         bool(fact["item_coverage"].between(0, 1.0001).all() and fact["day_coverage"].between(0, 1.0001).all()), ""),
        ("districts with at least one image", "warn", reps["district_key"].nunique() == N_DISTRICTS,
         f"{reps['district_key'].nunique()} of {N_DISTRICTS}"),
        ("almost-empty items left out (nodata >= 95 %)", "warn", True, f"{n_left_out} items"),
        ("items in the bbox that touch no district", "warn", True, f"{n_outside} items (outside Lebanon)"),
    ]


def report(results, step):
    """Log every result; stop the pipeline if a 'stop' test failed."""
    for name, severity, passed, detail in results:
        log.log(logging.INFO if passed else logging.WARNING, "[%s] %s (%s) %s %s",
                step, "PASS" if passed else "FAIL", severity, name, detail)
    failed = [name for name, severity, passed, _ in results if severity == "stop" and not passed]
    if failed:
        raise SystemExit(f"Stopped at {step}: failed tests {failed}")
