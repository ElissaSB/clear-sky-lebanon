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


for limit in limits:
    for month in months:
        for key in districts:
            out = ns["overview"](month, key, limit)
            calls += 1
            expect(len(out) == 12 and all(o is not None for o in out), f"overview {month} {key} {limit}: outputs")
            expect(len(out[8].data[0].locations) + (len(out[8].data[1].locations) if len(out[8].data) > 1
                                                    and out[8].data[1].hoverinfo != "skip" else 0) == 26,
                   f"map must show the 26 districts ({month})")
            expect(len(out[9].data[0].y) == 26, "ranking must list the 26 districts")
            if key == ALL:
                expect(num(out[0]) == sql_usable(month, limit), f"usable days {month} {limit}: {out[0]} vs SQL")
                n, agree = sql_agree(month, limit)
                if n:
                    expect(out[6] == f"{agree / n:.0%}", f"weather agreement {month} {limit}: {out[6]} vs SQL")
            out = ns["explorer"](key, month, limit)
            calls += 1
            expect(len(out) == 14, "explorer outputs")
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
        if key == ALL and month == ALL:
            median = con.execute("SELECT median(delay_h) FROM dim_image").fetchone()[0]
            expect(out[0] == f"{median:.1f} h", f"median delay {out[0]} vs SQL {median:.1f}")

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
con.close()

if problems:
    print("FAILED:\n- " + "\n- ".join(problems[:30]))
    sys.exit(1)
print(f"OK: {calls} callback calls, cloud limits {limits} (default {int(MAX_CLOUD)} %), {len(months) - 1} months "
      f"({', '.join(ns['LABEL'][m] for m in ns['MONTHS'])}), {len(districts) - 1} districts; numbers equal SQL; "
      f"partial months: {', '.join(f'{ns['LABEL'][m]} {v}' for m, v in ns['PARTIAL'].items() if v) or 'none'}")
