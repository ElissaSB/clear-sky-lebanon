"""Checks a real run of the pipeline and audits the analysis. Prints a Markdown report.

    python scripts/verify_project.py                         # report on data/ (after run_pipeline.py)
    python scripts/verify_project.py --json audit.json       # also save the numbers
    python scripts/verify_project.py --fingerprint fp.json   # save a fingerprint of every warehouse table
    python scripts/verify_project.py --compare a.json b.json # are two fingerprints identical? (idempotence)

Nothing here changes the warehouse: it is opened read only.
"""
import argparse
import hashlib
import json
import re
import sys
from datetime import timedelta
from pathlib import Path

import duckdb
import geopandas as gpd
import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from src.config import (CRS_METRIC, LOGS, MAX_CLOUD, MAX_NODATA, MIN_COVERAGE, OVERLAP_DAYS,  # noqa: E402
                        PROCESSED, RAW, WAREHOUSE)
from src.extract.earth_search import WATERMARK_FILE  # noqa: E402
from src.results import month_status, observation_window  # noqa: E402
from run_pipeline import in_window  # noqa: E402
from src.transform import joins  # noqa: E402

TABLES = ["stg_s2_items", "stg_weather", "stg_cadastres", "quarantine", "dim_date", "dim_district", "dim_image",
          "fact_image_district", "analysis_window"]
OUT, NUMBERS = [], {}


def say(text=""):
    OUT.append(text)


def table(frame, max_rows=40):
    frame = frame.head(max_rows)
    say("| " + " | ".join(map(str, frame.columns)) + " |")
    say("|" + "---|" * len(frame.columns))
    for row in frame.itertuples(index=False):
        say("| " + " | ".join("" if pd.isna(v) else (f"{v:.2f}" if isinstance(v, float) else str(v)) for v in row) + " |")
    say()


def check(name, ok, detail=""):
    say(f"- {'PASS' if ok else 'FAIL'}: {name}{' (' + detail + ')' if detail else ''}")
    NUMBERS.setdefault("checks", []).append({"check": name, "pass": bool(ok), "detail": detail})
    return ok


def fingerprint(con):
    """Row count and a hash of the sorted content of every data table, plus the answers (monthly usable days,
    ranking, delay statistics, weather agreement).

    Left out on purpose: run_log, quality_results, join_metrics and source_profile (one more row set per run),
    and bookkeeping columns (loaded_run, quarantine run_id and time). So the comparison is about the data and
    the results, not claims that the database files are byte-identical."""
    out = {}
    for t in TABLES:
        df = con.execute(f"SELECT * FROM {t}").df()
        if "loaded_run" in df.columns:          # which run last touched a row is bookkeeping, not data
            df = df.drop(columns="loaded_run")
        if t == "quarantine":
            df = df.drop(columns=["run_id", "quarantined_utc"]).drop_duplicates()
        text = df.astype(str).sort_values(list(df.columns)).to_csv(index=False)
        out[t] = {"rows": len(df), "sha256": hashlib.sha256(text.encode()).hexdigest()[:16]}
    answers = {
        "usable_by_month": con.execute("""SELECT dt.year_month, count(*) FILTER (WHERE f.is_usable_day) AS usable
            FROM fact_image_district f JOIN dim_date dt USING (date_key) WHERE f.is_day_representative
            GROUP BY 1 ORDER BY 1""").fetchall(),
        "usable_by_district": con.execute("""SELECT district_key, count(*) FILTER (WHERE is_usable_day) AS usable
            FROM fact_image_district WHERE is_day_representative GROUP BY 1 ORDER BY 2 DESC, 1""").fetchall(),
        "delay": con.execute("SELECT count(*), round(median(delay_h), 3), round(quantile_cont(delay_h, 0.9), 3) "
                             "FROM dim_image").fetchall(),
        "weather_agreement": con.execute(f"""SELECT count(*), count(*) FILTER (WHERE (day_cloud <= {MAX_CLOUD})
            = (weather_cloud <= {MAX_CLOUD})) FROM fact_image_district WHERE is_day_representative AND
            is_covered_day AND weather_cloud IS NOT NULL""").fetchall(),
    }
    out["answers"] = {"sha256": hashlib.sha256(json.dumps(answers, default=str).encode()).hexdigest()[:16],
                      "usable_total": sum(v for _, v in answers["usable_by_month"])}
    return out


def load_items(con):
    items = con.execute("SELECT * FROM stg_s2_items").df()
    for c in ["acquired", "created", "updated", "generation_time"]:
        items[c] = pd.to_datetime(items[c], utc=True)
    return items


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--json")
    parser.add_argument("--fingerprint")
    parser.add_argument("--compare", nargs=2)
    args = parser.parse_args()

    if args.compare:
        a, b = (json.loads(Path(p).read_text()) for p in args.compare)
        same = a == b
        print("## Idempotence\n")
        for t in [*TABLES, "answers"]:
            print(f"- {'same' if a.get(t) == b.get(t) else 'DIFFERENT'}: {t} {a.get(t)} -> {b.get(t)}")
        print(f"\n**{'PASS' if same else 'FAIL'}: second run produced {'exactly the same' if same else 'different'} tables**")
        sys.exit(0 if same else 1)

    con = duckdb.connect(str(WAREHOUSE), read_only=True)
    con.execute("SET TimeZone = 'UTC'")
    if args.fingerprint:
        Path(args.fingerprint).write_text(json.dumps(fingerprint(con), indent=1))
        print(f"fingerprint saved to {args.fingerprint}")
        return

    say("# Clear Sky Lebanon: verification and audit")
    runs = con.execute("SELECT * FROM run_log ORDER BY started_utc").df()
    say("## Runs (run_log)")
    table(runs[["run_id", "mode", "status", "items_extracted", "fact_rows", "quarantined"]])
    NUMBERS["runs"] = runs[["run_id", "mode", "status", "items_extracted", "fact_rows"]].astype(str).to_dict("records")

    # ---------------------------------------------------------------- C2 raw layer
    say("## C2. Raw layer and manifest")
    manifest = [json.loads(line) for line in (RAW / "manifest.jsonl").read_text().splitlines() if line.strip()]
    bad = [m for m in manifest if not (RAW / m["file"]).exists()
           or hashlib.sha256((RAW / m["file"]).read_bytes()).hexdigest() != m["sha256"]]
    by_source = pd.DataFrame(manifest).groupby("source").agg(files=("file", "count"), records=("records", "sum"))
    table(by_source.reset_index())
    check("every file in the manifest exists and still has its recorded SHA-256", not bad, f"{len(manifest)} files")
    NUMBERS["manifest"] = by_source.reset_index().to_dict("records")

    # ---------------------------------------------------------------- C3 row counts through staging and joins
    say("## C3. Row counts through staging and the joins")
    raw_ids = set()
    raw_features = 0
    max_raw_created = pd.Timestamp("1900-01-01", tz="UTC")
    for page in (RAW / "earth_search").glob("*/page_*.json"):
        feats = json.loads(page.read_text()).get("features", [])
        raw_features += len(feats)
        raw_ids.update(f["id"] for f in feats)
        created = [pd.Timestamp(f["properties"]["created"]) for f in feats if f.get("properties", {}).get("created")]
        max_raw_created = max([max_raw_created, *created]) if created else max_raw_created
    items = load_items(con)
    q_items = con.execute("SELECT count(DISTINCT record_id) FROM quarantine WHERE source = 'earth_search' "
                          "AND check_name NOT LIKE 'rule:%'").fetchone()[0]        # items that failed an item test
    q_rules = con.execute("SELECT count(DISTINCT record_id) FROM quarantine WHERE source = 'earth_search' "
                          "AND check_name LIKE 'rule:%'").fetchone()[0]            # valid items left out by a rule
    say(f"- Earth Search features saved (all runs, re-reads included): {raw_features:,}; distinct item ids: {len(raw_ids):,}")
    say(f"- staging items: {len(items):,}; quarantined items: {q_items}")
    check("distinct raw ids = staging items + quarantined items", len(raw_ids) == len(items) + q_items,
          f"{len(raw_ids)} = {len(items)} + {q_items}")

    # the star schema holds only acquisitions inside the observation window; later items stay in staging
    w_start, w_end = observation_window(con)
    inside = in_window(items["acquired"], w_start, w_end)            # the pipeline's own window filter
    n_outside_window = int((~inside).sum())
    items_all, items = items, items[inside].reset_index(drop=True)
    q_rules_in = con.execute("SELECT count(DISTINCT record_id) FROM quarantine WHERE source = 'earth_search' "
                             "AND check_name LIKE 'rule:%' AND record_id IN (SELECT unnest(?))",
                             [items["id"].tolist()]).fetchone()[0]
    n_images = con.execute("SELECT count(*) FROM dim_image").fetchone()[0]
    say(f"- staging items acquired inside the window ({w_start:%Y-%m-%d} to {w_end:%Y-%m-%d}): {len(items):,}; "
        f"outside it (kept in staging only): {n_outside_window}")
    check("staging items = images in the star schema + items left out by rules (in quarantine) + acquired outside the window",
          len(items_all) == n_images + q_rules_in + n_outside_window,
          f"{len(items_all)} = {n_images} + {q_rules_in} + {n_outside_window}")
    n_cad, n_cad_valid = con.execute("SELECT count(*), sum(is_valid::INT) FROM stg_cadastres").fetchone()
    q_cad = con.execute("SELECT count(*) FROM quarantine WHERE source = 'hdx'").fetchone()[0]
    check("HDX polygons = real cadastres + placeholders in quarantine", n_cad == n_cad_valid + q_cad,
          f"{n_cad} = {n_cad_valid} + {q_cad}")

    kept, left_out = joins.split_nodata(items)
    districts = gpd.read_parquet(PROCESSED / "districts.parquet")
    link = pd.read_csv(PROCESSED / "district_governorate.csv")
    fact_rebuilt = joins.district_days(kept, districts)
    weather = con.execute("SELECT * FROM stg_weather").df()
    joined = joins.attach_weather(fact_rebuilt, link, weather)
    fact = con.execute("SELECT * FROM fact_image_district").df()
    outside = int((~kept["id"].isin(fact_rebuilt["image_key"])).sum())
    say(f"- items kept after the no-data rule: {len(kept):,} (left out: {len(left_out)}); "
        f"items that touch no district: {outside}")
    say(f"- Join 1 (items x districts): {len(fact_rebuilt):,} image-district rows; "
        f"Join 2 (+ weather): {len(joined):,} rows; warehouse fact table: {len(fact):,} rows")
    check("Join 2 keeps every row of Join 1", len(joined) == len(fact_rebuilt))
    # same keys AND same values: the rebuilt rows (pipeline functions, same filters) against the warehouse rows
    rebuilt = joined.assign(date_key=pd.to_datetime(joined["acq_date"]).dt.strftime("%Y%m%d").astype(int))
    both = fact.merge(rebuilt, on=["image_key", "district_key"], how="outer", suffixes=("", "_new"), indicator=True)
    key_diff = int((both["_merge"] != "both").sum())
    both = both[both["_merge"] == "both"]
    value_cols = ["date_key", "item_coverage", "day_coverage", "day_cloud", "n_items_day", "is_day_representative",
                  "is_covered_day", "is_usable_day", "day_coverage_union", "day_cloud_union", "is_usable_day_union",
                  "weather_cloud"]
    value_diff = {}
    for c in value_cols:
        a, b = both[c], both[c + "_new"]
        if pd.api.types.is_float_dtype(a) or pd.api.types.is_float_dtype(b):
            a, b = pd.to_numeric(a), pd.to_numeric(b)
            same = ((a - b).abs() < 1e-9) | (a.isna() & b.isna())
        else:
            same = a.astype(str) == b.astype(str)
        if (~same).any():
            value_diff[c] = int((~same).sum())
    check("the warehouse fact table equals a fresh recomputation from staging: same image-district keys",
          key_diff == 0, f"{len(fact)} warehouse rows, {len(rebuilt)} rebuilt rows, {key_diff} keys in only one of them")
    check("... and the same values in every analytical column (coverage, cloud, flags, union columns, weather, date)",
          not value_diff, f"{len(value_cols)} columns compared on {len(both):,} rows"
          + (f"; different: {value_diff}" if value_diff else ""))
    NUMBERS["counts"] = {"raw_features": raw_features, "raw_ids": len(raw_ids), "staging_items": len(items),
                         "quarantined_items": int(q_items), "left_out_by_rules": int(q_rules_in),
                         "outside_window": n_outside_window, "kept": len(kept), "nodata_left_out": len(left_out),
                         "outside_lebanon": outside, "fact_rows": len(fact)}

    # ---------------------------------------------------------------- C4 data tests
    say("## C4. Data tests of the last run (quality_results)")
    log_text = (LOGS / "pipeline.log").read_text() if (LOGS / "pipeline.log").exists() else ""
    last_run = runs.iloc[-1]["run_id"]
    tests = con.execute("SELECT step, test, severity, passed, detail FROM quality_results WHERE run_id = ?",
                        [last_run]).df()
    real = tests[tests["severity"] != "info"]
    table(tests.assign(result=tests["passed"].map({True: "PASS", False: "FAIL"}))[["step", "result", "severity", "test", "detail"]],
          max_rows=120)
    check("at least 8 data tests ran, with stop / quarantine / warn severities",
          len(real) >= 8 and {"stop", "quarantine", "warn"} <= set(real["severity"]),
          f"{len(real)} pass/fail tests + {len(tests) - len(real)} info counts")
    check("no 'stop' test failed", not ((real["severity"] == "stop") & ~real["passed"]).any())
    NUMBERS["data_tests"] = {"tests": len(real), "passed": int(real["passed"].sum()),
                             "by_severity": real.groupby("severity").size().to_dict(), "info": len(tests) - len(real)}
    q = con.execute("SELECT source, check_name, count(*) AS n FROM quarantine GROUP BY ALL").df()
    table(q)

    # ---------------------------------------------------------------- C5 star schema
    say("## C5. Star schema")
    rel = {
        "fact.district_key in dim_district": "SELECT count(*) FROM fact_image_district f LEFT JOIN dim_district d USING (district_key) WHERE d.district_key IS NULL",
        "fact.image_key in dim_image": "SELECT count(*) FROM fact_image_district f LEFT JOIN dim_image i USING (image_key) WHERE i.image_key IS NULL",
        "fact.date_key in dim_date": "SELECT count(*) FROM fact_image_district f LEFT JOIN dim_date d USING (date_key) WHERE d.date_key IS NULL",
        "grain: one row per (image, district)": "SELECT count(*) - count(DISTINCT (image_key, district_key)) FROM fact_image_district",
        "one representative row per (district, date)": "SELECT count(*) FROM (SELECT district_key, date_key, sum(is_day_representative::INT) r FROM fact_image_district GROUP BY ALL) WHERE r <> 1",
        "dimension keys unique": "SELECT (SELECT count(*) - count(DISTINCT district_key) FROM dim_district) + (SELECT count(*) - count(DISTINCT image_key) FROM dim_image) + (SELECT count(*) - count(DISTINCT date_key) FROM dim_date)",
    }
    for name, sql in rel.items():
        n = con.execute(sql).fetchone()[0]
        check(name, n == 0, f"{n} violations")
    dims = {t: con.execute(f"SELECT count(*) FROM {t}").fetchone()[0] for t in ["dim_date", "dim_district", "dim_image", "fact_image_district"]}
    say(f"- sizes: {dims}")
    NUMBERS["star"] = dims

    # ---------------------------------------------------------------- C7 incremental
    say("## C7. Incremental extraction")
    if WATERMARK_FILE.exists():
        wm = json.loads(WATERMARK_FILE.read_text())
        say(f"- saved watermark: {wm}")
        check("watermark = latest `created` among the items read so far (staging + quarantine)",
              pd.Timestamp(wm["created"]) == max_raw_created, f"{wm['created']} vs {max_raw_created}")
        queries = re.findall(r'query=(\{"created": \{"gte": "([^"]+)"\}\}).*', log_text)
        prev = re.findall(r"watermark=(\S+) query=\{", log_text)
        if queries and prev:
            gte, used = pd.Timestamp(queries[-1][1]), pd.Timestamp(prev[-1])
            check(f"last incremental request asked for created >= watermark - {OVERLAP_DAYS} days",
                  abs((used - gte) - timedelta(days=OVERLAP_DAYS)) < timedelta(seconds=1), f"gte {gte}, watermark {used}")
        else:
            say("- no incremental request with a watermark in this log yet (first run)")
    else:
        say("- no watermark yet (only period runs so far)")

    # ---------------------------------------------------------------- A1-A3 coverage, overlap, duplicates
    say("## A1-A3. Coverage, overlapping items and duplicates")
    geo = joins.items_to_geo(kept)
    dist = districts[["adm2_pcode", "geometry"]].to_crs(CRS_METRIC)
    dist_area = dist.set_index("adm2_pcode").geometry.area
    pairs = gpd.sjoin(geo, dist, how="inner", predicate="intersects")
    dgeom = dist.set_index("adm2_pcode").geometry
    pairs["piece"] = [joins.polygons_only(g.intersection(dgeom[c])) for g, c in zip(pairs.geometry, pairs["adm2_pcode"])]
    pairs["piece_area"] = [p.area for p in pairs["piece"]]
    pairs = pairs[pairs["piece_area"] / pairs["adm2_pcode"].map(dist_area) >= 0.001]
    pairs["acq_date"] = pairs["acquired"].dt.date
    rows = []
    for (code, day), g in pairs.groupby(["adm2_pcode", "acq_date"]):
        naive = (g["cloud_cover"] * g["piece_area"]).sum() / g["piece_area"].sum()
        corrected, overlap_km2 = joins.day_cloud_cover(list(g["piece"]), list(g["cloud_cover"]))
        union = joins.unary_union(list(g["piece"])).area
        cov = union / dist_area[code]
        rows.append({"district": code, "date": day, "items": len(g), "tiles": g["tile"].nunique(),
                     "platforms": g["platform"].nunique(), "coverage": cov,
                     "max_item_coverage": (g["piece_area"] / dist_area[code]).max(),
                     "overlap_share": overlap_km2 * 1e6 / union if union else 0,
                     "cloud_naive": naive, "cloud_corrected": corrected})
    dd = pd.DataFrame(rows)
    covered = dd["coverage"] >= MIN_COVERAGE
    usable_naive = covered & (dd["cloud_naive"] <= MAX_CLOUD)
    usable_new = covered & (dd["cloud_corrected"] <= MAX_CLOUD)
    multi = dd["items"] > 1
    with_overlap = dd["overlap_share"] > 0.01
    changed = usable_naive != usable_new
    say(f"- district-days: {len(dd):,}; with more than one item: {int(multi.sum()):,}; "
        f"with more than 1 % of the covered area seen by two or more items: {int(with_overlap.sum()):,}")
    say(f"- cloud difference (corrected - old area weighting) on those days: mean {(dd.loc[with_overlap, 'cloud_corrected'] - dd.loc[with_overlap, 'cloud_naive']).mean():.2f} points, "
        f"largest {(dd['cloud_corrected'] - dd['cloud_naive']).abs().max():.2f} points")
    say(f"- usable days with the old weighting: {int(usable_naive.sum()):,}; with the corrected weighting: {int(usable_new.sum()):,}; "
        f"district-days whose usable flag changed: {int(changed.sum())}")
    check("union coverage >= largest single item coverage everywhere",
          bool((dd["coverage"] >= dd["max_item_coverage"] - 1e-9).all()))
    merged = (fact[fact["is_day_representative"]].merge(
        dd.assign(date_key=pd.to_datetime(dd["date"]).dt.strftime("%Y%m%d").astype(int)),
        left_on=["district_key", "date_key"], right_on=["district", "date_key"]) if len(fact) else pd.DataFrame())
    check("approved rule: day_coverage = largest single-image coverage of the day",
          merged.empty or bool((merged["day_coverage"] - merged["max_item_coverage"]).abs().max() < 1e-9))
    check("alternative (union) columns: day_cloud_union = the overlap-corrected value",
          merged.empty or bool((merged["day_cloud_union"] - merged["cloud_corrected"]).abs().max() < 1e-6))
    NUMBERS["overlap"] = {"district_days": len(dd), "multi_item_days": int(multi.sum()),
                          "overlap_days": int(with_overlap.sum()), "usable_old": int(usable_naive.sum()),
                          "usable_corrected": int(usable_new.sum()), "flag_changed": int(changed.sum())}

    # same tile and date: split (complementary) or repeated version (same footprint)?
    groups = []
    for (tile, day), g in pairs.drop_duplicates("id").groupby(["tile", "acq_date"]):
        if len(g) < 2:
            continue
        geoms = list(g.geometry)
        inter = joins.unary_union([geoms[i].intersection(geoms[j]) for i in range(len(geoms)) for j in range(i + 1, len(geoms))]).area
        smaller = min(x.area for x in geoms)
        groups.append({"tile": tile, "date": day, "items": len(g), "overlap_of_smaller": inter / smaller if smaller else 0,
                       "nodata": "/".join(f"{v:.0f}" for v in g["nodata_pct"]), "ids": ", ".join(g["id"])})
    tg = pd.DataFrame(groups)
    if len(tg):
        tg["kind"] = tg["overlap_of_smaller"].map(lambda r: "split (_0/_1, complementary)" if r < 0.05
                                                  else ("repeated version" if r > 0.9 else "partial overlap"))
        say("Tile-dates with more than one item:")
        table(tg.groupby("kind").agg(groups=("tile", "count"), example_nodata=("nodata", "first")).reset_index())
        NUMBERS["tile_groups"] = tg.groupby("kind").size().to_dict()
    plat = dd.groupby("date")["platforms"].max()
    say(f"- acquisition dates with two satellites over Lebanon: {int((plat > 1).sum())}; "
        f"district-days covered by several tiles: {int((dd['tiles'] > 1).sum()):,}")

    # no-data rule
    say(f"### No-data rule (items with s2:nodata_pixel_percentage >= {MAX_NODATA:.0f} % left out)")
    tile_km2 = 109.8 * 109.8
    kept_geo = joins.items_to_geo(kept)
    ratio = (kept_geo.geometry.area / 1e6) / (tile_km2 * (1 - kept_geo["nodata_pct"] / 100))
    say(f"- footprint area / data area implied by the no-data %: median {ratio.median():.2f} "
        f"(IQR {ratio.quantile(.25):.2f}-{ratio.quantile(.75):.2f}): the footprint already outlines the valid pixels")
    if len(left_out):
        lo_geo = joins.items_to_geo(left_out)
        hits = gpd.sjoin(lo_geo, dist, how="inner", predicate="intersects")
        hits["share"] = [g.intersection(dgeom[c]).area / dist_area[c] for g, c in zip(hits.geometry, hits["adm2_pcode"])]
        say(f"- left out: {len(left_out)} items; largest footprint {lo_geo.geometry.area.max() / 1e6:.0f} km2; "
            f"largest share of a district they touch: {hits['share'].max() if len(hits) else 0:.3f}")
        NUMBERS["nodata"] = {"left_out": len(left_out), "max_share": float(hits["share"].max() if len(hits) else 0)}

    # ---------------------------------------------------------------- A4 delays
    say("## A4. Catalogue delay (one row per image)")
    # A4 to A7 answer the question, so they count the same last six months as the dashboard
    img = con.execute("SELECT image_key, platform, tile, acquired, created, generation_time, delay_h, processing_h "
                      "FROM dim_image").df()
    d = img["delay_h"]
    say(f"- images: {len(img)}; median {d.median():.1f} h; 90th percentile {d.quantile(.9):.1f} h; "
        f"within 24 h: {(d <= 24).mean():.1%}; over 72 h: {int((d > 72).sum())}")
    ext = img[img["delay_h"] > 72].sort_values("delay_h", ascending=False)
    if len(ext):
        say("Images indexed more than 72 h after acquisition (processing = ESA generation time - acquisition):")
        table(ext.assign(acquired=ext["acquired"].astype(str).str[:16], created=ext["created"].astype(str).str[:16],
                         generation_time=ext["generation_time"].astype(str).str[:16]))
    # grain: one value per Sentinel-2 item. A pass split into _0 / _1 items (seconds apart) gives two items; the
    # sensitivity below keeps only the first item to appear for each platform, tile and date
    img["pass"] = img["image_key"].str.replace(r"_\d+_L2A$", "", regex=True)
    first = img.sort_values("created").drop_duplicates("pass")
    check("catalogue delay counted once per image (no repeated image key in dim_image)", img["image_key"].is_unique,
          f"{len(img)} images")
    say(f"- items that share a platform, tile and date with another item (_0 / _1): "
        f"{int(img['pass'].duplicated(keep=False).sum())} in {int(img['pass'].duplicated().sum())} passes; "
        f"first item of each pass only: {len(first)} images, median {first['delay_h'].median():.1f} h, "
        f"90th percentile {first['delay_h'].quantile(.9):.1f} h")
    NUMBERS["delay"] = {"images": len(img), "median": round(d.median(), 1), "p90": round(d.quantile(.9), 1),
                        "first_item_per_pass": {"images": len(first), "median": round(first["delay_h"].median(), 1)},
                        "within_24h": round((d <= 24).mean(), 3), "over_72h": int((d > 72).sum()),
                        "max": round(d.max(), 1),
                        "extreme": ext[["image_key", "delay_h", "processing_h"]].round(1).to_dict("records")}

    # ---------------------------------------------------------------- A5-A6 weather comparison and missing values
    say("## A5-A6. Satellite vs weather, and missing weather values")
    rep = con.execute("""SELECT f.district_key, f.date_key, f.day_coverage, f.day_cloud, f.weather_cloud,
                                f.weather_hour_utc, i.acquired
                         FROM fact_image_district f JOIN dim_image i USING (image_key)
                         WHERE f.is_day_representative""").df()
    missing = rep["weather_cloud"].isna()
    say(f"- representative district-days: {len(rep):,}; weather missing (NULL): {int(missing.sum())}; "
        f"weather exactly 0 %: {int((rep['weather_cloud'] == 0).sum())} (0 is a value, not a missing one)")
    if missing.any():
        last_hour = pd.to_datetime(weather["hour_utc"], utc=True).max()
        miss_dates = sorted(set(pd.to_datetime(rep.loc[missing, "acquired"], utc=True).dt.date.astype(str)))
        say(f"- missing weather is on acquisition dates {miss_dates}; the weather table ends at {last_hour}. "
            f"Possible reasons (from the code): only complete past UTC days are requested, so today's images get "
            f"their weather on the next run; or the value is outside 0-100 and sits in quarantine")
    cov = rep[(rep["day_coverage"] >= MIN_COVERAGE) & ~missing]
    img_clear, mod_clear = cov["day_cloud"] <= MAX_CLOUD, cov["weather_cloud"] <= MAX_CLOUD
    agree = pd.DataFrame({"image": ["clear", "clear", "cloudy", "cloudy"], "Open-Meteo": ["clear", "cloudy", "clear", "cloudy"],
                          "district_days": [int((img_clear & mod_clear).sum()), int((img_clear & ~mod_clear).sum()),
                                            int((~img_clear & mod_clear).sum()), int((~img_clear & ~mod_clear).sum())]})
    say(f"Covered district-days (coverage >= 50 %) with a weather value: {len(cov):,}; clear = cloud <= {MAX_CLOUD:.0f} %")
    table(agree)
    say(f"- Pearson r {cov['day_cloud'].corr(cov['weather_cloud']):.2f}; mean image cloud {cov['day_cloud'].mean():.1f} %; "
        f"mean Open-Meteo cloud {cov['weather_cloud'].mean():.1f} %; median Open-Meteo cloud on image-clear days "
        f"{cov.loc[img_clear, 'weather_cloud'].median():.0f} %")
    NUMBERS["weather"] = {"rep_days": len(rep), "missing": int(missing.sum()), "zero": int((rep["weather_cloud"] == 0).sum()),
                          "covered_with_weather": len(cov), "agreement": agree.to_dict("records"),
                          "r": round(cov["day_cloud"].corr(cov["weather_cloud"]), 3),
                          "mean_image": round(cov["day_cloud"].mean(), 1), "mean_model": round(cov["weather_cloud"].mean(), 1),
                          "median_model_on_clear": float(cov.loc[img_clear, "weather_cloud"].median())}

    # ---------------------------------------------------------------- A7 window and answer
    say("## A7. Observation window and the answer")
    dates = pd.to_datetime(con.execute("SELECT date FROM dim_date").df()["date"])
    months = sorted(dates.dt.strftime("%Y-%m").unique())
    first, last = dates.min(), dates.max()
    w_start, w_end = observation_window(con)
    status = month_status(months, w_start, w_end)
    full = [m for m in months if not status[m]]
    say(f"- observation window (fixed, both days included): {w_start:%d %b %Y} to {w_end:%d %b %Y} = {len(dates)} calendar days")
    say(f"- acquisitions from {first:%d %b %Y} to {last:%d %b %Y}: parts of {len(months)} calendar months; "
        f"partial: {', '.join(f'{m} ({status[m]})' for m in months if status[m]) or 'none'}; complete: {', '.join(full)}")
    usable = con.execute("""SELECT d.district, dt.year_month, count(*) FILTER (WHERE f.is_usable_day) AS usable
                            FROM fact_image_district f JOIN dim_district d USING (district_key) JOIN dim_date dt USING (date_key)
                            WHERE f.is_day_representative
                            GROUP BY ALL""").df()
    pivot = usable.pivot(index="district", columns="year_month", values="usable").fillna(0).astype(int)
    full_total = pivot[full].sum(axis=1).sort_values(ascending=False)
    say(f"- usable district-days, all months: {int(pivot.values.sum()):,}; complete months only: {int(full_total.sum()):,}")
    say(f"- complete months, per district: highest {full_total.max()} ({', '.join(full_total[full_total == full_total.max()].index)}), "
        f"lowest {full_total.min()} ({', '.join(full_total[full_total == full_total.min()].index)})")
    month_mean = pivot[full].mean()
    say("- complete months, average usable days per district: " + ", ".join(f"{m}: {v:.1f}" for m, v in month_mean.items()))
    pivot["total"] = pivot.sum(axis=1)
    table(pivot.sort_values("total", ascending=False).reset_index(), max_rows=26)
    NUMBERS["answer"] = {"first": str(first.date()), "last": str(last.date()), "months": months, "full_months": full,
                         "window": [str(w_start), str(w_end)], "partial": {m: v for m, v in status.items() if v},
                         "usable_all": int(pivot[months].values.sum()), "usable_full": int(full_total.sum()),
                         "full_total_by_district": full_total.to_dict(),
                         "full_month_mean": {m: round(v, 2) for m, v in month_mean.items()},
                         "pivot": pivot.reset_index().to_dict("records")}

    fails = [c for c in NUMBERS["checks"] if not c["pass"]]
    say(f"\n**{len(NUMBERS['checks']) - len(fails)} of {len(NUMBERS['checks'])} checks passed.**")
    print("\n".join(OUT))
    if args.json:
        Path(args.json).write_text(json.dumps(NUMBERS, indent=1, default=str))
    sys.exit(1 if fails else 0)


if __name__ == "__main__":
    main()
