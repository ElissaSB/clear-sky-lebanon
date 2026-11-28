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

# Items that are valid records but are not used by the answer are set aside by a rule (never silently dropped)
RULE_NODATA = "rule: almost-empty item (nodata >= 95 %)"
RULE_OUTSIDE = "rule: footprint touches no Lebanese district"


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


def rule_quarantine(left_out, outside_ids, run_id):
    """Quarantine rows for the items that the business rules leave out of the star schema, with the reason."""
    rows = [_quarantine_rows(left_out, "s2:nodata_pixel_percentage is 95 % or more: the item is almost empty",
                             RULE_NODATA, run_id),
            _quarantine_rows(pd.DataFrame({"id": list(outside_ids)}),
                             "footprint is inside the search box but overlaps none of the 26 districts (outside Lebanon)",
                             RULE_OUTSIDE, run_id)]
    return pd.concat(rows, ignore_index=True)


def check_volume(staged_before, staged_after, fact_before, fact_after, n_extracted, incremental):
    """Guards against a quiet failure: the run succeeds, but the warehouse suddenly holds much less."""
    shrink_limit = 0.9
    return [
        ("staging did not shrink", "stop", staged_after >= (staged_before or 0), f"{staged_before or 0} -> {staged_after} items"),
        ("star schema kept at least 90 % of its previous rows", "stop",
         fact_before is None or fact_after >= shrink_limit * fact_before, f"{fact_before} -> {fact_after} rows"),
        ("incremental run read at least one item", "warn", (not incremental) or n_extracted > 0, f"{n_extracted} items"),
    ]


def weather_record_ids(codes, hours):
    """The id of a weather row, as written in the quarantine table: governorate code and UTC hour."""
    return codes.astype(str) + " " + hours.dt.strftime("%Y-%m-%dT%H:%MZ")


def check_weather_rows(weather, run_id):
    """Row tests on the downloaded weather, BEFORE it is saved. Returns (clean rows, quarantine rows, results).

    A value outside 0-100 never reaches staging, so a later run asks for that hour again.
    An empty value is not an error here: it means "not published" and stays missing.
    """
    name = "weather cloud cover between 0 and 100"
    bad = weather["cloud_cover"].notna() & ~weather["cloud_cover"].between(0, 100)
    wrong = weather[bad]
    quarantine = pd.DataFrame({
        "run_id": run_id, "source": "open_meteo",
        "record_id": weather_record_ids(wrong["adm1_pcode"], wrong["hour_utc"]),
        "check_name": name,
        "reason": [f"cloud_cover {value:g} is outside 0-100" for value in wrong["cloud_cover"]]})
    results = [(name, "quarantine", not bad.any(), f"{int(bad.sum())} quarantined")]
    return weather[~bad].copy(), quarantine, results


def check_weather(weather):
    """Weather tests on the whole weather staging table."""
    return [
        ("staging weather holds no value outside 0-100", "stop",
         bool(weather["cloud_cover"].dropna().between(0, 100).all()), ""),
        ("one weather row per governorate and hour", "stop",
         not weather.duplicated(["adm1_pcode", "hour_utc"]).any(), ""),
        ("weather for all 8 governorates", "stop",
         weather["adm1_pcode"].nunique() == N_GOVERNORATES, f"{weather['adm1_pcode'].nunique()} governorates"),
    ]


def check_fact(fact, rows_before_weather, districts, images, n_left_out, n_outside, now=None, n_staging=None,
               quarantined_weather=()):
    """Tests on the joined table, before the star schema is written."""
    now = now or datetime.now(timezone.utc)
    reps = fact[fact["is_day_representative"]]
    missing = fact["weather_cloud"].isna()
    recent = fact["acquired"] >= pd.Timestamp(now - timedelta(days=2))      # weather not published yet
    held = pd.Series(False, index=fact.index)                                # missing because it is in quarantine
    if quarantined_weather:
        ids = weather_record_ids(fact["adm1_pcode"], fact["weather_hour_utc"])
        held = missing & ids.isin(set(quarantined_weather))
    return [
        ("join 2 kept every row", "stop", len(fact) == rows_before_weather,
         f"{rows_before_weather} -> {len(fact)} rows"),
        ("every image finds its weather row (older than 2 days, unless quarantined)", "stop",
         not (missing & ~recent & ~held).any(), f"{int((missing & ~recent & ~held).sum())} missing"),
        ("recent images still without weather", "warn", not (missing & recent & ~held).any(),
         f"{int((missing & recent & ~held).sum())} rows, filled on the next run"),
        ("images whose weather value is in quarantine", "warn", not held.any(),
         f"{int(held.sum())} rows, weather left empty"),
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
        ("almost-empty items left out (nodata >= 95 %)", "warn", True, f"{n_left_out} items, in quarantine"),
        ("items in the bbox that touch no district", "warn", True, f"{n_outside} items (outside Lebanon), in quarantine"),
        ("row accounting: staging items = images in the star schema + items left out", "stop",
         n_staging is None or n_staging == len(images) + n_left_out + n_outside,
         f"{n_staging} = {len(images)} + {n_left_out} + {n_outside}"),
    ]


def report(results, step):
    """Log every result; stop the pipeline if a 'stop' test failed."""
    for name, severity, passed, detail in results:
        log.log(logging.INFO if passed else logging.WARNING, "[%s] %s (%s) %s %s",
                step, "PASS" if passed else "FAIL", severity, name, detail)
    failed = [name for name, severity, passed, _ in results if severity == "stop" and not passed]
    if failed:
        raise SystemExit(f"Stopped at {step}: failed tests {failed}")
