"""Data tests for the Sentinel-2 items, the weather, the two joins and the fact table.

Each test gives (name, severity, passed, detail), like the district tests.
    stop       -> the pipeline stops; nothing is loaded into the star schema
    quarantine -> the bad rows go to the quarantine table (with the reason), the rest continues
    warn       -> written to the log, the pipeline continues
    info       -> a count reported for row accounting; not a pass/fail test and not counted as one
Every result of a run is also kept (see RESULTS) and saved in the quality_results table.
"""
import logging
import math
from datetime import datetime, timedelta, timezone

import pandas as pd
from shapely import wkt

from src.config import MAX_CLOUD, MIN_COVERAGE, N_DISTRICTS, N_GOVERNORATES, PLATFORMS, WEATHER_POINT_MAX_KM

log = logging.getLogger(__name__)

# Items that are valid records but are not used by the answer are set aside by a rule (never silently dropped)
RULE_NODATA = "rule: almost-empty item (nodata >= 95 %)"
RULE_OUTSIDE = "rule: footprint touches no Lebanese district"

RESULTS = []          # (step, name, severity, passed, detail) of every test reported during the current run


def _record_ids(bad):
    """The id of an item, or where it sits in the raw files when it has no id."""
    ids = bad["id"].astype(object)
    if "raw_ref" in bad:
        ids = ids.where(bad["id"].notna(), "no id @ " + bad["raw_ref"].astype(str))
    return ids.astype(str)


def _quarantine_rows(bad, reason, check_name, run_id, source="earth_search"):
    reasons = reason if isinstance(reason, (list, pd.Series)) else [reason] * len(bad)
    return pd.DataFrame({"run_id": run_id, "source": source, "record_id": list(_record_ids(bad)),
                         "check_name": check_name, "reason": list(reasons)},
                        columns=["run_id", "source", "record_id", "check_name", "reason"])


def _valid_footprint(text):
    try:
        geom = wkt.loads(text)
        return geom.is_valid and not geom.is_empty
    except Exception:  # noqa: BLE001
        return False


def check_items(items, run_id):
    """Item tests. Returns (clean items, quarantine rows, results). Each bad item is set aside once,
    for its first problem, with that reason."""
    geometry_error = items["geometry_error"] if "geometry_error" in items else pd.Series(None, index=items.index)
    tests = [
        ("item has an id", items["id"].isna(), "the record has no id"),
        ("item has acquisition and creation times", items[["acquired", "created"]].isna().any(axis=1),
         "datetime or created missing or not a valid time"),
        ("item has a readable footprint", items["footprint_wkt"].isna(),
         geometry_error.fillna("no geometry")),
        ("cloud cover between 0 and 100",
         ~items["cloud_cover"].between(0, 100), "eo:cloud_cover missing or outside 0-100"),
        ("nodata percentage between 0 and 100",
         ~items["nodata_pct"].between(0, 100), "s2:nodata_pixel_percentage missing or outside 0-100"),
        ("platform is a Sentinel-2 satellite", ~items["platform"].isin(PLATFORMS),
         "platform missing or not one of " + ", ".join(PLATFORMS)),
        ("indexed after acquisition (no negative delay)",
         items["created"] < items["acquired"], "created is before the acquisition time"),
    ]
    bad_any = pd.Series(False, index=items.index)
    quarantine, results = [], []
    for name, bad, reason in tests:
        bad = bad.fillna(True) & ~bad_any
        reasons = reason[bad] if isinstance(reason, pd.Series) else reason
        quarantine.append(_quarantine_rows(items[bad], reasons, name, run_id))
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


# ------------------------------------------------------------------------------------------------ weather
def weather_record_ids(codes, hours):
    """The id of a weather row, as written in the quarantine table: governorate code and UTC hour."""
    return codes.astype(str) + " " + hours.dt.strftime("%Y-%m-%dT%H:%MZ")


def _km(lat1, lon1, lat2, lon2):
    """Great-circle distance in km (NaN when a coordinate is missing)."""
    if any(v is None or (isinstance(v, float) and math.isnan(v)) for v in (lat1, lon1, lat2, lon2)):
        return float("nan")
    p1, p2 = math.radians(lat1), math.radians(lat2)
    a = math.sin((p2 - p1) / 2) ** 2 + math.cos(p1) * math.cos(p2) * math.sin(math.radians(lon2 - lon1) / 2) ** 2
    return 6371.0 * 2 * math.asin(math.sqrt(a))


def check_weather_rows(weather, run_id, governorates=None):
    """Row tests on downloaded weather, BEFORE it is saved. Returns (clean rows, quarantine rows, results).

    governorates: the expected governorate codes (the weather points). A missing cloud value is not an error:
    it means "not published" and stays missing (never 0). Identical repeated rows are kept once; repeated
    governorate-hours with DIFFERENT values are all quarantined (we cannot know which one is right).
    """
    weather = weather.copy()
    if "hour_utc" not in weather or "cloud_raw" not in weather:      # already typed rows (older callers)
        weather["cloud_raw"] = weather.get("cloud_raw", weather["cloud_cover"])
        weather["time_raw"] = weather.get("time_raw", weather["hour_utc"])
    ids = weather["adm1_pcode"].fillna("?").astype(str) + " " + weather["hour_utc"].dt.strftime("%Y-%m-%dT%H:%MZ").fillna(
        weather["time_raw"].astype(str))
    known = set(governorates) if governorates is not None else set(weather["adm1_pcode"].dropna())
    for col in ["grid_lat", "grid_lon", "req_lat", "req_lon"]:
        if col not in weather:
            weather[col] = None
    distance = [_km(a, b, c, d) for a, b, c, d in zip(weather["grid_lat"], weather["grid_lon"],
                                                       weather["req_lat"], weather["req_lon"])]
    distance = pd.Series(distance, index=weather.index, dtype=float)
    non_numeric = weather["cloud_raw"].notna() & weather["cloud_cover"].isna()
    out_of_range = weather["cloud_cover"].notna() & ~weather["cloud_cover"].between(0, 100)
    tests = [
        ("weather row has a governorate", weather["adm1_pcode"].isna(), "governorate code missing"),
        ("weather governorate is one of the 8", ~weather["adm1_pcode"].isin(known), "unknown governorate code"),
        ("weather time is a valid UTC hour", weather["hour_utc"].isna(),
         "time missing or not a valid timestamp"),
        ("weather location matches its governorate point", distance > WEATHER_POINT_MAX_KM,
         [f"returned grid cell {v:.0f} km from the requested point" for v in distance]),
        ("weather cloud cover is a number", non_numeric,
         [f"cloud_cover {v!r} is not a number" for v in weather["cloud_raw"]]),
        ("weather cloud cover between 0 and 100", out_of_range,
         [f"cloud_cover {v:g} is outside 0-100" if pd.notna(v) else "" for v in weather["cloud_cover"]]),
    ]
    bad_any = pd.Series(False, index=weather.index)
    quarantine, results = [], []
    for name, bad, reason in tests:
        bad = bad.fillna(False) & ~bad_any
        reasons = pd.Series(reason, index=weather.index)[bad] if isinstance(reason, list) else [reason] * int(bad.sum())
        quarantine.append(pd.DataFrame({"run_id": run_id, "source": "open_meteo", "record_id": list(ids[bad]),
                                        "check_name": name, "reason": list(reasons)}))
        results.append((name, "quarantine", not bad.any(), f"{int(bad.sum())} quarantined"))
        bad_any |= bad

    # repeated governorate-hours: identical copies are harmless, different values are a conflict
    ok = weather[~bad_any]
    key = ["adm1_pcode", "hour_utc"]
    values = ok.groupby(key)["cloud_cover"].agg(lambda v: v.astype(str).nunique()).rename("n_values")
    conflict_keys = values[values > 1].index
    conflict = ok.set_index(key).index.isin(conflict_keys)
    conflict = pd.Series(conflict, index=ok.index)
    quarantine.append(pd.DataFrame({"run_id": run_id, "source": "open_meteo", "record_id": list(ids[ok.index[conflict]]),
                                    "check_name": "one value per governorate and hour",
                                    "reason": "the same governorate-hour came with different cloud values"}))
    results.append(("one value per governorate and hour", "quarantine", not conflict.any(),
                    f"{int(conflict.sum())} quarantined"))
    clean = ok[~conflict]
    n_identical = int(clean.duplicated(key).sum())
    clean = clean.drop_duplicates(key, keep="last")
    results.append(("identical repeated weather rows kept once", "info", True, f"{n_identical} rows"))
    q = pd.concat(quarantine, ignore_index=True).drop_duplicates(["record_id", "check_name"])
    return clean.copy(), q, results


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


# ------------------------------------------------------------------------------------------------ joins
def check_join1(m):
    """Row reconciliation of Join 1 (items x districts). A spatial join may give MORE rows than items
    (one item over several districts): the test is that every row is accounted for, not equal counts."""
    return [
        ("join 1: every input item is matched or counted as touching no district", "stop",
         m["items_in"] == m["items_matched"] + m["items_no_district"],
         f"{m['items_in']} = {m['items_matched']} + {m['items_no_district']}"),
        ("join 1: candidate pairs = kept pairs + border slivers", "stop",
         m["candidate_pairs"] == m["pairs_kept"] + m["pairs_slivers"],
         f"{m['candidate_pairs']} = {m['pairs_kept']} + {m['pairs_slivers']}"),
        ("join 1: one output row per kept pair (no duplicate image-district key)", "stop",
         m["rows_out"] == m["pairs_kept"] and m["duplicate_keys"] == 0,
         f"{m['rows_out']} rows, {m['duplicate_keys']} duplicate keys"),
        ("join 1: no more rows than items x districts", "stop", m["rows_out"] <= m["items_in"] * m["districts_in"],
         f"{m['rows_out']} <= {m['items_in']} x {m['districts_in']}"),
        ("join 1: one representative row per district-day", "stop", m["representative_rows"] == m["district_days"],
         f"{m['representative_rows']} rows, {m['district_days']} district-days"),
    ]


def check_join2(m):
    """Row reconciliation of Join 2 (fact x weather, left join on governorate and nearest UTC hour)."""
    return [
        ("join 2: same number of rows before and after (left join, no loss)", "stop", m["rows_out"] == m["rows_in"],
         f"{m['rows_in']} -> {m['rows_out']} rows"),
        ("join 2: weather key unique (no row multiplication)", "stop", m["duplicate_weather_keys"] == 0,
         f"{m['duplicate_weather_keys']} repeated governorate-hours"),
        ("join 2: matched + unmatched = rows", "stop", m["matched"] + m["unmatched"] == m["rows_out"],
         f"{m['matched']} + {m['unmatched']} = {m['rows_out']}"),
    ]


def check_fact(fact, rows_before_weather, districts, images, n_left_out, n_outside, now=None, n_staging=None,
               quarantined_weather=(), n_outside_window=0):
    """Tests on the joined table, before the star schema is written."""
    now = now or datetime.now(timezone.utc)
    reps = fact[fact["is_day_representative"]]
    missing = fact["weather_cloud"].isna()
    recent = fact["acquired"] >= pd.Timestamp(now - timedelta(days=2))      # weather not published yet
    held = pd.Series(False, index=fact.index)                                # missing because it is in quarantine
    if len(quarantined_weather):
        ids = weather_record_ids(fact["adm1_pcode"], fact["weather_hour_utc"])
        held = missing & ids.isin(set(quarantined_weather))
    rule_ok = (reps["is_usable_day"] == (reps["is_covered_day"] & (reps["day_cloud"] <= MAX_CLOUD))).all() and \
        (reps["is_covered_day"] == (reps["day_coverage"] >= MIN_COVERAGE)).all()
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
         bool(fact["item_coverage"].between(0, 1.0001).all() and fact["day_coverage"].between(0, 1.0001).all()
              and fact["day_coverage_union"].between(0, 1.0001).all()), ""),
        ("usable flag follows the approved rule (an image >= 50 % and <= 20 % cloud)", "stop", bool(rule_ok), ""),
        ("districts with at least one image", "warn", reps["district_key"].nunique() == N_DISTRICTS,
         f"{reps['district_key'].nunique()} of {N_DISTRICTS}"),
        ("almost-empty items left out (nodata >= 95 %), in quarantine", "info", True, f"{n_left_out} items"),
        ("items in the bbox that touch no district, in quarantine", "info", True, f"{n_outside} items"),
        ("items acquired outside the observation window, kept in staging only", "info", True,
         f"{n_outside_window} items"),
        ("row accounting: staging items = star-schema images + left out by rules + outside the window", "stop",
         n_staging is None or n_staging == len(images) + n_left_out + n_outside + n_outside_window,
         f"{n_staging} = {len(images)} + {n_left_out} + {n_outside} + {n_outside_window}"),
    ]


def report(results, step):
    """Log every result, keep it for the quality_results table, and stop if a 'stop' test failed."""
    for name, severity, passed, detail in results:
        RESULTS.append((step, name, severity, bool(passed), str(detail)))
        if severity == "info":
            log.info("[%s] INFO %s %s", step, name, detail)
            continue
        log.log(logging.INFO if passed else logging.WARNING, "[%s] %s (%s) %s %s",
                step, "PASS" if passed else "FAIL", severity, name, detail)
    failed = [name for name, severity, passed, _ in results if severity == "stop" and not passed]
    if failed:
        raise SystemExit(f"Stopped at {step}: failed tests {failed}")
