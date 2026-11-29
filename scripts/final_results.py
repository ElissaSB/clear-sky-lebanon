"""Consolidated final results, computed from the warehouse and the saved evidence (nothing typed by hand).

    python scripts/final_results.py --evidence evidence/      # writes evidence/final_results.json and .md

The evidence folder may hold the outputs of the other checks (any that is missing is reported as missing):
    pytest.txt, check_dashboard.txt, browser.json, idempotence.txt, recovery.txt, methodology.json,
    mongo.txt, audit.json, live_runs.txt
"""
import argparse
import json
import sys
from pathlib import Path

import duckdb
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.config import MAX_CLOUD, MAX_NODATA, MIN_COVERAGE, PROCESSED, RAW, WAREHOUSE  # noqa: E402
from src.results import month_status, observation_window  # noqa: E402


def q(con, sql, params=None):
    return con.execute(sql, params or []).df()


def one(con, sql):
    return con.execute(sql).fetchone()[0]


def read(folder, name):
    path = folder / name
    if not path.exists():
        return None
    return json.loads(path.read_text()) if name.endswith(".json") else path.read_text().strip()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence", default="evidence")
    args = parser.parse_args()
    ev = Path(args.evidence)
    ev.mkdir(parents=True, exist_ok=True)
    con = duckdb.connect(str(WAREHOUSE), read_only=True)
    con.execute("SET TimeZone = 'UTC'")
    first, last = observation_window(con)
    dates = q(con, "SELECT date, year_month FROM dim_date ORDER BY date")
    months = sorted(dates["year_month"].unique())
    partial = month_status(months, first, last)
    runs = q(con, "SELECT * FROM run_log ORDER BY started_utc")
    last_ok = runs[runs["status"] == "success"].iloc[-1]["run_id"]

    manifest = [json.loads(line) for line in (RAW / "manifest.jsonl").read_text().splitlines() if line.strip()]
    man = pd.DataFrame(manifest)
    profile = json.loads((PROCESSED / "profile" / "profile_latest.json").read_text())["sources"]

    reps = q(con, """SELECT f.*, d.district, dt.year_month FROM fact_image_district f JOIN dim_district d USING (district_key)
                     JOIN dim_date dt USING (date_key) WHERE f.is_day_representative""")
    by_district = reps.groupby("district").agg(usable=("is_usable_day", "sum"), covered=("is_covered_day", "sum"),
                                               acquisition_days=("date_key", "count"))
    by_district["usable_share_of_covered"] = (by_district["usable"] / by_district["covered"]).round(3)
    by_district["rank"] = by_district["usable"].rank(method="min", ascending=False).astype(int)
    by_district = by_district.sort_values(["usable", "covered"], ascending=False)
    by_month = reps.groupby("year_month").agg(usable=("is_usable_day", "sum"), covered=("is_covered_day", "sum"))
    by_month["mean_per_district"] = (by_month["usable"] / 26).round(2)
    by_month["partial"] = [partial[m] for m in by_month.index]
    full = [m for m in months if not partial[m]]
    full_total = reps[reps["year_month"].isin(full)].groupby("district")["is_usable_day"].sum()

    delay = q(con, "SELECT delay_h FROM dim_image")["delay_h"]
    cov = reps[reps["is_covered_day"]]
    comp = cov[cov["weather_cloud"].notna()]
    img_clear, mod_clear = comp["day_cloud"] <= MAX_CLOUD, comp["weather_cloud"] <= MAX_CLOUD
    agree = int((img_clear == mod_clear).sum())
    joins = q(con, "SELECT join_name, metric, value FROM join_metrics WHERE run_id = ?", [last_ok])
    tests = q(con, "SELECT step, test, severity, passed, detail FROM quality_results WHERE run_id = ?", [last_ok])
    real = tests[tests["severity"] != "info"]

    out = {
        "observation_scope": {
            "first_day": str(first.date()), "last_day": str(last.date()), "calendar_days": len(dates),
            "acquisition_dates": int(reps["date_key"].nunique()), "months": months,
            "partial_months": {m: v for m, v in partial.items() if v},
            "districts": one(con, "SELECT count(*) FROM dim_district"),
            "governorates": one(con, "SELECT count(DISTINCT governorate_code) FROM dim_district"),
            "district_area_km2": round(one(con, "SELECT sum(area_km2) FROM dim_district"), 1)},
        "rules": {"coverage": f">= {MIN_COVERAGE:.0%} of the district by one image", "cloud": f"<= {MAX_CLOUD:.0f} %",
                  "nodata_left_out": f">= {MAX_NODATA:.0f} %", "count": "once per district and UTC acquisition date"},
        "extraction_and_staging": {
            "manifest_files_by_source": man.groupby("source").size().to_dict(),
            "manifest_records_by_source": {k: (None if pd.isna(v) else int(v)) for k, v in
                                           man.groupby("source")["records"].sum(min_count=1).items()},
            "manifest_lines_with_record_count": f"{int(man['records'].notna().sum())} of {len(man)}",
            "earth_search_raw": {k: profile["earth_search | raw"].get(k) for k in
                                 ["features saved (re-reads included)", "distinct item ids", "repeated reads of an id",
                                  "features without an id", f"items {MAX_NODATA:.0f} % or more empty"]},
            "staged_items": one(con, "SELECT count(*) FROM stg_s2_items"),
            "weather_raw_rows": profile.get("open_meteo | raw", {}).get("hourly rows saved (re-reads included)"),
            "staged_weather_rows": one(con, "SELECT count(*) FROM stg_weather"),
            "hdx_polygons": one(con, "SELECT count(*) FROM stg_cadastres"),
            "hdx_real_cadastres": one(con, "SELECT sum(is_valid::INT) FROM stg_cadastres"),
            "quarantine_by_source_and_reason": q(con, "SELECT source, check_name, count(*) AS records FROM quarantine "
                                                      "GROUP BY ALL ORDER BY ALL").to_dict("records")},
        "joins": {name: dict(zip(g["metric"], g["value"])) for name, g in joins.groupby("join_name")},
        "warehouse": {t: one(con, f"SELECT count(*) FROM {t}") for t in
                      ["dim_date", "dim_district", "dim_image", "fact_image_district"]},
        "answer": {
            "district_days": len(reps), "covered_district_days": int(reps["is_covered_day"].sum()),
            "usable_district_days": int(reps["is_usable_day"].sum()),
            "usable_in_complete_months": int(full_total.sum()), "complete_months": full,
            "by_month": by_month.reset_index().to_dict("records"),
            "by_district": by_district.reset_index().to_dict("records"),
            "highest": by_district[by_district["usable"] == by_district["usable"].max()].index.tolist(),
            "lowest": by_district[by_district["usable"] == by_district["usable"].min()].index.tolist()},
        "catalogue_delay": {"images": int(len(delay)), "median_h": round(float(delay.median()), 1),
                            "p90_h": round(float(delay.quantile(.9)), 1),
                            "within_24h": round(float((delay <= 24).mean()), 3), "over_72h": int((delay > 72).sum()),
                            "max_h": round(float(delay.max()), 1)},
        "weather": {"covered_district_days": len(cov), "compared": len(comp), "agree": agree,
                    "disagree": len(comp) - agree, "agree_share": round(agree / len(comp), 3) if len(comp) else None,
                    "both_clear": int((img_clear & mod_clear).sum()), "image_clear_model_cloudy": int((img_clear & ~mod_clear).sum()),
                    "image_cloudy_model_clear": int((~img_clear & mod_clear).sum()), "both_cloudy": int((~img_clear & ~mod_clear).sum()),
                    "missing_weather": int(cov["weather_cloud"].isna().sum()), "clear_threshold": f"<= {MAX_CLOUD:.0f} %",
                    "pearson_r": round(float(comp["day_cloud"].corr(comp["weather_cloud"])), 3) if len(comp) > 2 else None},
        "data_tests_last_run": {"run_id": last_ok, "pass_fail_tests": len(real), "passed": int(real["passed"].sum()),
                                "by_severity": real.groupby("severity").size().to_dict(),
                                "info_counts": int(len(tests) - len(real))},
        "runs": runs[["run_id", "mode", "status", "items_extracted", "fact_rows"]].astype(str).to_dict("records"),
        "evidence": {name: read(ev, name) for name in
                     ["pytest.txt", "check_dashboard.txt", "browser.json", "idempotence.txt", "recovery.txt",
                      "methodology.json", "mongo.txt", "live_runs.txt"]},
    }
    con.close()
    (ev / "final_results.json").write_text(json.dumps(out, indent=1, default=str))

    a, w, d, s = out["answer"], out["weather"], out["catalogue_delay"], out["observation_scope"]
    lines = [
        "# Clear Sky Lebanon: final results",
        f"Computed by `scripts/final_results.py` from the warehouse (run {last_ok}). Window {s['first_day']} to "
        f"{s['last_day']} ({s['calendar_days']} calendar days, both included); partial months: "
        + ", ".join(f"{m} ({v})" for m, v in s["partial_months"].items()) + ".",
        "", "## Answer (approved rule)",
        f"- usable district-days: **{a['usable_district_days']:,}** of {a['covered_district_days']:,} covered "
        f"({a['district_days']:,} district-days with an image); complete months only: {a['usable_in_complete_months']:,}",
        f"- most usable days: {', '.join(a['highest'])}; fewest: {', '.join(a['lowest'])}",
        "", "| month | usable | covered | mean per district | partial |", "|---|---|---|---|---|",
        *[f"| {r['year_month']} | {r['usable']} | {r['covered']} | {r['mean_per_district']} | {r['partial']} |" for r in a["by_month"]],
        "", "| district | usable | covered | acquisition days | usable / covered | rank |", "|---|---|---|---|---|---|",
        *[f"| {r['district']} | {r['usable']} | {r['covered']} | {r['acquisition_days']} | {r['usable_share_of_covered']} | {r['rank']} |"
          for r in a["by_district"]],
        "", "## Catalogue delay (one value per image)",
        f"- {d['images']} images; median {d['median_h']} h; 90th percentile {d['p90_h']} h; within 24 h {d['within_24h']:.1%}; "
        f"over 72 h: {d['over_72h']} (longest {d['max_h']} h)",
        "", "## Satellite vs weather (covered district-days, clear = cloud <= 20 %)",
        f"- compared {w['compared']:,}; agree {w['agree']:,} ({w['agree_share']:.1%}); disagree {w['disagree']:,}; "
        f"missing weather {w['missing_weather']}; Pearson r {w['pearson_r']}",
        f"- both clear {w['both_clear']}, image clear / model cloudy {w['image_clear_model_cloudy']}, "
        f"image cloudy / model clear {w['image_cloudy_model_clear']}, both cloudy {w['both_cloudy']}",
        "", "## Engineering",
        f"- warehouse: {out['warehouse']}",
        f"- data tests of the last run: {out['data_tests_last_run']['passed']} of {out['data_tests_last_run']['pass_fail_tests']} "
        f"passed ({out['data_tests_last_run']['by_severity']}), plus {out['data_tests_last_run']['info_counts']} info counts",
        f"- joins: {json.dumps(out['joins'])}",
        f"- quarantine: {out['extraction_and_staging']['quarantine_by_source_and_reason']}",
        f"- manifest: {out['extraction_and_staging']['manifest_files_by_source']} files; "
        f"{out['extraction_and_staging']['manifest_lines_with_record_count']} lines with a record count",
        "", "## Evidence files", *[f"- {k}: {'present' if v is not None else 'MISSING'}" for k, v in out["evidence"].items()],
    ]
    (ev / "final_results.md").write_text("\n".join(lines) + "\n")
    print("\n".join(lines))


if __name__ == "__main__":
    main()
