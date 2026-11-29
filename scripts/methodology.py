"""Methodology checks on the real warehouse: approved rule vs the daily-union alternative, and the no-data threshold.

    python scripts/methodology.py --json methodology.json      # after run_pipeline.py

1. Approved rule (each image on its own: >= 50 % coverage and <= 20 % cloud) vs the alternative that joins all of
   a day's footprints (union coverage, area-weighted cloud). Same district-days, same inputs: how many qualify under
   each, where they disagree, monthly and ranking changes, examples. The approved rule gives every result.
2. No-data threshold: items with s2:nodata_pixel_percentage >= T are left out. T = 90, 95 (used), 99: items left out
   and usable district-days under the approved rule. Only acquisition dates with an item between 90 and 100 % empty
   can change, so only those dates are recomputed (the others are read from the warehouse).
Read only.
"""
import argparse
import json
import sys
from pathlib import Path

import duckdb
import geopandas as gpd
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.config import MAX_CLOUD, MAX_NODATA, OBSERVATION_END, OBSERVATION_START, PROCESSED, WAREHOUSE  # noqa: E402
from src.transform import joins  # noqa: E402
from run_pipeline import in_window  # noqa: E402

THRESHOLDS = [90.0, 95.0, 99.0]


def rule_comparison(con):
    days = con.execute("""
        SELECT f.district_key, d.district, dt.date, dt.year_month, f.day_coverage, f.day_cloud, f.is_covered_day,
               f.is_usable_day, f.day_coverage_union, f.day_cloud_union, f.is_usable_day_union, f.n_items_day
        FROM fact_image_district f JOIN dim_district d USING (district_key) JOIN dim_date dt USING (date_key)
        WHERE f.is_day_representative""").df()
    a, u = days["is_usable_day"], days["is_usable_day_union"]
    monthly = days.groupby("year_month").agg(approved=("is_usable_day", "sum"), union=("is_usable_day_union", "sum"))
    by_district = days.groupby("district").agg(approved=("is_usable_day", "sum"), union=("is_usable_day_union", "sum"))
    by_district["rank_approved"] = by_district["approved"].rank(method="min", ascending=False).astype(int)
    by_district["rank_union"] = by_district["union"].rank(method="min", ascending=False).astype(int)
    moved = by_district[by_district["rank_approved"] != by_district["rank_union"]]

    def examples(mask, n=5):
        cols = ["district", "date", "n_items_day", "day_coverage", "day_cloud", "day_coverage_union", "day_cloud_union"]
        ex = days.loc[mask, cols].sort_values(["date", "district"]).head(n).copy()
        ex["date"] = ex["date"].astype(str).str[:10]
        return ex.round(3).to_dict("records")

    only_approved, only_union = a & ~u, ~a & u
    why = {
        "approved only: one clear image covers it, but the day's area-weighted cloud (mixing a cloudier image) "
        "is above 20 %": int((only_approved & (days["day_cloud_union"] > MAX_CLOUD)).sum()),
        "union only: several images together cover >= 50 %, none alone": int(
            (only_union & ~days["is_covered_day"]).sum()),
        "union only: a single covering image is too cloudy, the area-weighted cloud is lower": int(
            (only_union & days["is_covered_day"]).sum()),
    }
    return {
        "district_days": len(days),
        "usable_approved": int(a.sum()), "usable_union": int(u.sum()),
        "agree": int((a == u).sum()), "disagree": int((a != u).sum()),
        "usable_only_approved": int(only_approved.sum()), "usable_only_union": int(only_union.sum()),
        "why": why,
        "monthly": {m: {"approved": int(r.approved), "union": int(r.union)} for m, r in monthly.iterrows()},
        "spearman_rank_correlation": round(float(by_district["approved"].rank().corr(by_district["union"].rank())), 3),
        "districts_whose_rank_changes": int(len(moved)),
        "rank_changes": moved.reset_index()[["district", "approved", "union", "rank_approved", "rank_union"]]
                             .to_dict("records"),
        "examples_only_approved": examples(only_approved), "examples_only_union": examples(only_union),
    }


def nodata_sensitivity(con):
    items = con.execute("SELECT * FROM stg_s2_items").df()
    for c in ["acquired", "created", "updated", "generation_time"]:
        items[c] = pd.to_datetime(items[c], utc=True)
    window = con.execute("SELECT first_day, last_day FROM analysis_window").fetchone()
    items = items[in_window(items["acquired"], str(window[0]), str(window[1]))]
    districts = gpd.read_parquet(PROCESSED / "districts.parquet")
    items["acq_date"] = items["acquired"].dt.tz_convert("UTC").dt.date
    touchy_dates = set(items.loc[items["nodata_pct"] >= min(THRESHOLDS), "acq_date"])
    fixed = con.execute("""SELECT dt.date, count(*) FILTER (WHERE f.is_usable_day) AS usable
                           FROM fact_image_district f JOIN dim_date dt USING (date_key)
                           WHERE f.is_day_representative GROUP BY 1""").df()
    fixed["date"] = pd.to_datetime(fixed["date"]).dt.date
    base = int(fixed.loc[~fixed["date"].isin(touchy_dates), "usable"].sum())
    out = []
    for t in THRESHOLDS:
        kept = items[items["nodata_pct"] < t]
        part = kept[kept["acq_date"].isin(touchy_dates)]
        fact = joins.district_days(part, districts) if len(part) else pd.DataFrame(columns=joins.FACT_COLUMNS)
        reps = fact[fact["is_day_representative"]] if len(fact) else fact
        geo_out = items[items["nodata_pct"] >= t]
        touching = 0
        if len(geo_out):
            touching = joins.district_days(geo_out, districts)["image_key"].nunique()
        out.append({"threshold": t, "used": t == MAX_NODATA, "items_left_out": int((items["nodata_pct"] >= t).sum()),
                    "left_out_touching_a_district": int(touching),
                    "usable_district_days": base + int(reps["is_usable_day"].sum() if len(reps) else 0)})
    return {"dates_recomputed": len(touchy_dates), "results": out}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--json")
    args = parser.parse_args()
    with duckdb.connect(str(WAREHOUSE), read_only=True) as con:
        con.execute("SET TimeZone = 'UTC'")
        result = {"window": [OBSERVATION_START, OBSERVATION_END], "rule": rule_comparison(con),
                  "nodata": nodata_sensitivity(con)}
    r, n = result["rule"], result["nodata"]
    lines = ["## Approved rule vs daily union (same district-days, same inputs)",
             f"- district-days: {r['district_days']:,}; usable under the approved rule: {r['usable_approved']:,}; "
             f"under the union method: {r['usable_union']:,}",
             f"- same verdict: {r['agree']:,}; different: {r['disagree']:,} "
             f"({r['usable_only_approved']} usable only under the approved rule, {r['usable_only_union']} only under the union)",
             *[f"  - {k}: {v}" for k, v in r["why"].items()],
             "- monthly usable days (approved / union): " + ", ".join(
                 f"{m} {v['approved']}/{v['union']}" for m, v in r["monthly"].items()),
             f"- district ranking: Spearman {r['spearman_rank_correlation']}; districts whose rank changes: "
             f"{r['districts_whose_rank_changes']}",
             "", f"## No-data threshold (used: {MAX_NODATA:.0f} %)",
             *[f"- {x['threshold']:.0f} %: {x['items_left_out']} items left out ({x['left_out_touching_a_district']} touch a "
               f"district); usable district-days {x['usable_district_days']:,}" for x in n["results"]]]
    print("\n".join(lines))
    if args.json:
        Path(args.json).write_text(json.dumps(result, indent=1, default=str))


if __name__ == "__main__":
    main()
