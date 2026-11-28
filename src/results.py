"""The answers to the project question, read from the DuckDB star schema.

    python -m src.results                      # prints the result tables (Markdown)
    python -m src.results --json results.json  # also saves every table as JSON (for the report)

Used by the daily GitHub Actions run to write its summary page.
"""
import argparse
import json
from datetime import timedelta

import duckdb
import pandas as pd
import geopandas as gpd
import shapely

from src.config import BACKFILL_MONTHS, CRS_LONLAT, CRS_METRIC, MAX_CLOUD, PROCESSED, WAREHOUSE


def observation_window(runs):
    """(first, last) moment the answer covers: the last six months of what the successful runs have read.

    The warehouse keeps older images; the dashboard and the result tables do not count them.

    An incremental run reads acquisitions from (start - 31 days x BACKFILL_MONTHS) to its start;
    a period run reads its own dates, whole days. Times are UTC, without time zone.
    """
    starts, ends = [], []
    for r in runs[runs["status"] == "success"].itertuples():
        started = pd.Timestamp(r.started_utc)
        started = started.tz_convert("UTC").tz_localize(None) if started.tzinfo else started
        if str(r.mode).startswith("period"):
            a, b = str(r.mode).split()[-1].split("..")
            starts.append(pd.Timestamp(a)), ends.append(pd.Timestamp(b) + pd.Timedelta(hours=23, minutes=59, seconds=59))
        else:
            starts.append(started - timedelta(days=31 * BACKFILL_MONTHS)), ends.append(started)
    if not starts:
        return None, None
    end = max(ends)
    return max(min(starts), end - timedelta(days=31 * BACKFILL_MONTHS)), end


def since_text(start):
    """The window start as a UTC timestamp for SQL (a very old date when no run is logged)."""
    return "1900-01-01 00:00:00+00" if start is None else f"{start:%Y-%m-%d %H:%M:%S.%f}+00"


def limit_to_window(con):
    """Make the result queries see only the images of the observation window.

    Two temporary views with the same names as the tables hide the older rows for this connection only;
    nothing in the warehouse changes.
    """
    runs = con.execute("SELECT mode, status, started_utc FROM run_log").df()
    since = since_text(observation_window(runs)[0])
    db = con.execute("SELECT current_database()").fetchone()[0]
    con.execute(f"""CREATE TEMP VIEW dim_image AS
        SELECT * FROM "{db}".main.dim_image WHERE acquired >= TIMESTAMPTZ '{since}'""")
    con.execute(f"""CREATE TEMP VIEW fact_image_district AS
        SELECT f.* FROM "{db}".main.fact_image_district f SEMI JOIN dim_image i ON f.image_key = i.image_key""")


def month_status(months, start, end):
    """{month: '' if the window covers the whole month, else a short note like 'from 19 May'}."""
    out = {}
    for m in months:
        first = pd.Timestamp(f"{m}-01")
        last = first + pd.offsets.MonthEnd(0) + pd.Timedelta(hours=23, minutes=59, seconds=59)
        if start is not None and start > first:
            out[m] = f"from {first_full_day(start):%d %b}"
        elif end is not None and end < last:
            out[m] = f"until {end:%d %b}"
        else:
            out[m] = ""
    return out


def first_full_day(start):
    """The first calendar day the window covers completely."""
    return start.normalize() if start == start.normalize() else start.normalize() + pd.Timedelta(days=1)

QUERIES = {
    "runs": """SELECT run_id, mode, status, started_utc, ended_utc, items_extracted, fact_rows, quarantined, message
               FROM run_log ORDER BY started_utc DESC LIMIT 10""",
    "overview": """SELECT min(d.date) AS first_date, max(d.date) AS last_date, count(DISTINCT d.date) AS acquisition_dates,
                          (SELECT count(*) FROM dim_image) AS images,
                          (SELECT count(*) FROM fact_image_district) AS fact_rows,
                          count(*) FILTER (WHERE f.is_day_representative AND f.is_usable_day) AS usable_district_days
                   FROM fact_image_district f JOIN dim_date d USING (date_key)""",
    "usable_by_month": """
        SELECT d.district_key, d.district, d.governorate, dt.year_month,
               count(*) FILTER (WHERE f.is_usable_day) AS usable_days,
               count(*) FILTER (WHERE f.day_coverage >= 0.5) AS covered_days,
               count(*) AS days_with_an_image
        FROM fact_image_district f JOIN dim_district d USING (district_key) JOIN dim_date dt USING (date_key)
        WHERE f.is_day_representative GROUP BY ALL ORDER BY d.district, dt.year_month""",
    "delay_by_month": """
        SELECT strftime(acquired, '%Y-%m') AS year_month, count(*) AS images,
               round(median(delay_h), 1) AS median_h, round(quantile_cont(delay_h, 0.9), 1) AS p90_h,
               round(max(delay_h), 1) AS max_h, round(avg((delay_h <= 24)::INT) * 100, 1) AS pct_within_24h
        FROM dim_image GROUP BY 1 ORDER BY 1""",
    "delay_histogram": """
        SELECT CASE WHEN delay_h < 6 THEN '0-6 h' WHEN delay_h < 12 THEN '6-12 h' WHEN delay_h < 24 THEN '12-24 h'
                    WHEN delay_h < 72 THEN '1-3 days' WHEN delay_h < 168 THEN '3-7 days' ELSE '> 7 days' END AS delay,
               count(*) AS images, min(delay_h) AS sort_key
        FROM dim_image GROUP BY 1 ORDER BY sort_key""",
    "cloud_agreement": f"""
        SELECT (day_cloud <= {MAX_CLOUD}) AS image_clear, (weather_cloud <= {MAX_CLOUD}) AS model_clear, count(*) AS district_days
        FROM fact_image_district WHERE is_day_representative AND day_coverage >= 0.5 AND weather_cloud IS NOT NULL
        GROUP BY ALL ORDER BY ALL""",
    "cloud_correlation": """
        SELECT round(corr(day_cloud, weather_cloud), 3) AS pearson_r, count(*) AS district_days,
               round(avg(day_cloud), 1) AS mean_image_cloud, round(avg(weather_cloud), 1) AS mean_model_cloud
        FROM fact_image_district WHERE is_day_representative AND day_coverage >= 0.5 AND weather_cloud IS NOT NULL""",
    "cloud_points": """
        SELECT district_key, round(day_cloud)::INT AS image_cloud, round(weather_cloud)::INT AS model_cloud
        FROM fact_image_district WHERE is_day_representative AND day_coverage >= 0.5 AND weather_cloud IS NOT NULL
        ORDER BY ALL""",
    "platforms": """SELECT platform, count(*) AS images FROM dim_image GROUP BY 1 ORDER BY 1""",
    "quarantine": """SELECT source, check_name, count(*) AS rows FROM quarantine GROUP BY ALL ORDER BY ALL""",
}


def read_tables(path=WAREHOUSE):
    with duckdb.connect(str(path), read_only=True) as con:
        con.execute("SET TimeZone = 'UTC'")
        limit_to_window(con)
        return {name: con.execute(sql).df() for name, sql in QUERIES.items()}


def district_shapes(tolerance_m=1000):
    """Light district outlines (lon/lat, 3 decimals) so the report can draw the map."""
    gdf = gpd.read_file(PROCESSED / "districts.geojson").to_crs(CRS_METRIC)
    gdf["geometry"] = gdf.geometry.simplify(tolerance_m)
    gdf = gdf.to_crs(CRS_LONLAT)
    gdf["geometry"] = shapely.set_precision(gdf.geometry.values, 0.001)
    return json.loads(gdf[["adm2_pcode", "adm2_name", "geometry"]].to_json())


def markdown(frame, max_rows=60):
    """A DataFrame as a Markdown table (no extra library needed)."""
    frame = frame.head(max_rows)
    head = "| " + " | ".join(map(str, frame.columns)) + " |"
    rule = "|" + "---|" * len(frame.columns)
    rows = ["| " + " | ".join("" if v is None else str(v) for v in row) + " |" for row in frame.itertuples(index=False)]
    return "\n".join([head, rule, *rows])


def report(tables):
    usable = tables["usable_by_month"]
    pivot = usable.pivot_table(index="district", columns="year_month", values="usable_days", fill_value=0, aggfunc="sum")
    pivot["total"] = pivot.sum(axis=1)
    pivot = pivot.sort_values("total", ascending=False).reset_index()
    parts = [
        "## Clear Sky Lebanon: results", "### Runs", markdown(tables["runs"]),
        "### Overview", markdown(tables["overview"]),
        f"### Usable days per district and month (coverage >= 50 %, cloud <= {MAX_CLOUD:.0f} %)", markdown(pivot),
        "### Hours until an image appears in Earth Search", markdown(tables["delay_by_month"]),
        markdown(tables["delay_histogram"].drop(columns="sort_key")),
        "### Image cloud cover vs Open-Meteo cloud cover", markdown(tables["cloud_correlation"]),
        markdown(tables["cloud_agreement"]),
        "### Images per satellite", markdown(tables["platforms"]),
        "### Quarantine", markdown(tables["quarantine"]),
    ]
    return "\n\n".join(parts)


def to_json(tables, path):
    out = {name: json.loads(frame.to_json(orient="split", index=False, date_format="iso")) for name, frame in tables.items()}
    out["districts_geojson"] = district_shapes()
    with open(path, "w") as f:
        json.dump(out, f, separators=(",", ":"))


def main():
    parser = argparse.ArgumentParser(description="Print the project results")
    parser.add_argument("--json", help="also save every table as JSON to this file")
    args = parser.parse_args()
    tables = read_tables()
    print(report(tables))
    if args.json:
        to_json(tables, args.json)


if __name__ == "__main__":
    main()
