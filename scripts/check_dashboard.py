"""Calls every dashboard callback with every filter value and checks the numbers against SQL on the warehouse.

    python scripts/check_dashboard.py      # after run_pipeline.py; exits with an error if anything fails

Filters: every month (and the whole period) x every district (and all districts) x the dashboard's own cloud
limits (CLOUD_CHOICES: 10, 20, 30, 50 %). The default limit must be 20 % (the approved rule).
These are direct callback calls; a real browser test is scripts/browser_check.py.
"""
import runpy
import sys
from pathlib import Path

import duckdb

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from src.config import MAX_CLOUD, WAREHOUSE  # noqa: E402

ns = runpy.run_path(str(ROOT / "dashboard" / "app.py"), run_name="dashboard")
ALL = ns["ALL"]
months, districts, limits = [ALL, *ns["MONTHS"]], [ALL, *ns["NAMES"].index], list(ns["CLOUD_CHOICES"])
calls, problems = 0, []


def expect(ok, text):
    if not ok:
        problems.append(text)


def num(text):
    return float(str(text).replace(",", "").replace(" h", "").replace("%", "").split()[0])


# the default state of the controls
layout = str(ns["app"].layout)
expect(ns["MAX_CLOUD"] == 20 and int(MAX_CLOUD) in limits, "the approved 20 % limit must be one of the buttons")
expect(limits == [10, 20, 30, 50], f"cloud buttons are {limits}")

con = duckdb.connect(str(WAREHOUSE), read_only=True)
con.execute("SET TimeZone = 'UTC'")


def sql_usable(month, limit):
    where = "" if month == ALL else f"AND dt.year_month = '{month}'"
    return con.execute(f"""SELECT count(*) FROM fact_image_district f JOIN dim_date dt USING (date_key)
                           WHERE f.is_day_representative AND f.is_covered_day AND f.day_cloud <= {limit} {where}""").fetchone()[0]


def sql_agree(month, limit):
    where = "" if month == ALL else f"AND dt.year_month = '{month}'"
    return con.execute(f"""SELECT count(*), count(*) FILTER (WHERE (day_cloud <= {limit}) = (weather_cloud <= {limit}))
                           FROM fact_image_district f JOIN dim_date dt USING (date_key)
                           WHERE f.is_day_representative AND f.is_covered_day AND f.weather_cloud IS NOT NULL {where}""").fetchone()


def sql_by_district(month, limit):
    """usable, covered and acquisition days per district, straight from the star schema."""
    where = "" if month == ALL else f"AND dt.year_month = '{month}'"
    rows = con.execute(f"""SELECT f.district_key,
                                  count(*) FILTER (WHERE f.is_covered_day AND f.day_cloud <= {limit}),
                                  count(*) FILTER (WHERE f.is_covered_day), count(*)
                           FROM fact_image_district f JOIN dim_date dt USING (date_key)
                           WHERE f.is_day_representative {where} GROUP BY 1""").fetchall()
    return {k: (u, c, a) for k, u, c, a in rows}


def sql_delay(month, key):
    where = ["1 = 1"]
    if month != ALL:
        where.append(f"strftime(acquired, '%Y-%m') = '{month}'")
    if key != ALL:
        where.append(f"image_key IN (SELECT image_key FROM fact_image_district WHERE district_key = '{key}')")
    return con.execute(f"SELECT count(*), median(delay_h) FROM dim_image WHERE {' AND '.join(where)}").fetchone()


for limit in limits:
    for month in months:
        per_district = sql_by_district(month, limit)
        for key in districts:
            out = ns["overview"](month, key, limit)
            calls += 1
            expect(len(out) == 9 and all(o is not None for o in out), f"overview {month} {key} {limit}: outputs")
            map_fig, rank_fig, answer = out[5], out[6], out[4]
            expect(len(map_fig.data[0].locations) + (len(map_fig.data[1].locations) if len(map_fig.data) > 1
                                                     and map_fig.data[1].hoverinfo != "skip" else 0) == 26,
                   f"map must show the 26 districts ({month})")
            expect(len(rank_fig.data[0].y) == 26, "ranking must list the 26 districts")
            # the answer sentence names the leading district(s) or the chosen district with SQL's numbers
            if key == ALL:
                top = max((v[0] for v in per_district.values()), default=0)
                leaders = [ns["NAMES"][k] for k, v in per_district.items() if v[0] == top]
                expect(top == 0 or (f"{top} usable day" in answer and (len(leaders) > 3 or all(n in answer for n in leaders))),
                       f"answer {month} {limit}: {answer!r} vs SQL leader(s) {leaders} with {top}")
            else:
                u = per_district.get(key, (0, 0, 0))[0]
                expect(f"{ns['NAMES'][key]} had {u} usable day" in answer, f"answer {key} {month} {limit}: {answer!r} vs {u}")
            n_img, med = sql_delay(month, key)
            expect((n_img == 0 and "No image" in answer) or f"{med:.1f} hours" in answer,
                   f"answer delay {month} {key}: {answer!r} vs SQL {med}")
            if key == ALL:            # every bar and every map value equals SQL
                bars = {k: int(x) for (k, *_), x in zip(rank_fig.data[0].customdata, rank_fig.data[0].x)}
                expect(all(bars[k] == per_district.get(k, (0, 0, 0))[0] for k in bars),
                       f"ranking values {month} {limit} differ from SQL")
                shown = dict(zip(map_fig.data[0].locations, map_fig.data[0].z))
                expect(all(int(v) == per_district[k][0] for k, v in shown.items()),
                       f"map values {month} {limit} differ from SQL")
                expect(map_fig.data[0].zmin == 0, "the map colour scale starts at 0")
            if key == ALL:
                expect(num(out[0]) == sql_usable(month, limit), f"usable days {month} {limit}: {out[0]} vs SQL")
            out = ns["explorer"](key, month, limit)
            calls += 1
            expect(len(out) == 14, "explorer outputs")
            if key != ALL:
                u, c, a = per_district.get(key, (0, 0, 0))
                expect((int(out[4]), int(out[6]), int(out[8])) == (u, c, a),
                       f"explorer {key} {month} {limit}: {(out[4], out[6], out[8])} vs SQL {(u, c, a)}")
            out = ns["weather"](month, key, limit)
            calls += 1
            expect(len(out) == 10, "weather outputs")
            if key == ALL:
                n, agree = sql_agree(month, limit)
                expect(num(out[0]) == n and (n == 0 or num(out[2]) == agree), f"weather counts {month} {limit}")
for month in months:
    for key in districts:
        out = ns["delay"](month, key)
        calls += 1
        expect(len(out) == 11, "delay outputs")
        n, median = sql_delay(month, key)
        if n:
            expect(out[0] == f"{median:.1f} h" and num(out[6]) == n,
                   f"delay {month} {key}: {out[0]} / {out[6]} images vs SQL {median:.1f} h / {n}")

# pipeline health: the record flow of each source equals SQL
flows = dict(ns["accounting"]())
es = {label: n for label, n, _ in flows["Earth Search items"]}
staged = con.execute("SELECT count(*) FROM stg_s2_items").fetchone()[0]
q_items = con.execute("SELECT count(DISTINCT record_id) FROM quarantine WHERE source = 'earth_search' "
                      "AND check_name NOT LIKE 'rule:%'").fetchone()[0]
expect(sum(es.values()) == staged + q_items, f"Earth Search flow {sum(es.values())} vs staging {staged} + quarantined {q_items}")
expect(es["in the star schema"] == con.execute("SELECT count(*) FROM dim_image").fetchone()[0], "images in the star schema")
expect(sum(n for _, n, _ in flows["Open-Meteo hourly rows"]) ==
       con.execute("SELECT count(*) FROM stg_weather").fetchone()[0]
       + con.execute("SELECT count(*) FROM quarantine WHERE source = 'open_meteo'").fetchone()[0], "Open-Meteo flow")
if con.execute("SELECT count(*) FROM information_schema.tables WHERE table_name = 'stg_cadastres'").fetchone()[0]:
    expect(sum(n for _, n, _ in flows["HDX polygons"]) == con.execute("SELECT count(*) FROM stg_cadastres").fetchone()[0],
           "HDX flow")
calls += 1

# map click, ranking click and reset
resolve, no_update = ns["resolve_filters"], ns["no_update"]
for key in districts[1:]:
    expect(resolve("map", {"points": [{"location": key}]}, None)[0] == key, f"map click on {key}")
    expect(resolve("ranking", None, {"points": [{"customdata": [key, 0, "1"]}]})[0] == key, f"ranking click on {key}")
    calls += 2
expect(resolve("reset", None, None) == (ALL, ALL, int(MAX_CLOUD)), "reset restores whole period, all districts, 20 %")
expect(resolve("map", {"points": [{}]}, None)[0] is no_update, "click outside a district changes nothing")
for tab in ["overview", "explorer", "delay", "weather", "health"]:
    ns["scope"](tab, 20)
    calls += 1
tag = ns["scope"]("overview", 10)[1]
expect(tag == "exploratory" and ns["scope"]("overview", 20)[1] == "approved rule", "cloud tag")
expect(ns["scope"]("health", 20)[3] == {"display": "none"}, "the filter bar must be hidden on Pipeline health")
expect(all(ns["scope"](t, 20)[3] == {} for t in ["overview", "explorer", "delay", "weather"]),
       "the filter bar must show on the analysis pages")
con.close()

if problems:
    print("FAILED:\n- " + "\n- ".join(problems[:30]))
    sys.exit(1)
print(f"OK: {calls} callback calls, cloud limits {limits} (default {int(MAX_CLOUD)} %), {len(months) - 1} months "
      f"({', '.join(ns['LABEL'][m] for m in ns['MONTHS'])}), {len(districts) - 1} districts; numbers equal SQL; "
      f"partial months: {', '.join(f'{ns['LABEL'][m]} {v}' for m, v in ns['PARTIAL'].items() if v) or 'none'}")
