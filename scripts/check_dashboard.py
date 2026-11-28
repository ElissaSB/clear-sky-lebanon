"""Calls every dashboard callback with every month, every district and several cloud limits.

    python scripts/check_dashboard.py      # after run_pipeline.py; exits with an error if anything fails
"""
import runpy
import sys
from pathlib import Path

ns = runpy.run_path(str(Path(__file__).resolve().parents[1] / "dashboard" / "app.py"), run_name="dashboard")
months, districts = ns["MONTHS"], list(ns["NAMES"].index)
calls = 0
for cloud in (0, 20, 50, 100):
    out = ns["overview"](cloud)
    assert len(out) == 18 and all(o is not None for o in out)
    out = ns["weather"](cloud)
    assert len(out) == 9 and all(o is not None for o in out)
    for month in months:
        for key in districts:
            fig_map, fig_rank = ns["by_month"](month, cloud, key)
            assert len(fig_map.data[0].locations) == 26, "map must show all 26 districts"
            calls += 1
    for key in districts:
        out = ns["by_district"](key, cloud)
        assert len(out) == 11 and len(out[9].data[0].x) == len(months)
        calls += 1
assert ns["pick_district"]({"points": [{"location": districts[-1]}]}, districts[0]) == districts[-1]
assert len(ns["fixed_numbers"]("overview")) == 16
print(f"OK: {calls} callback calls, {len(months)} months ({', '.join(ns['LABEL'][m] for m in months)}), "
      f"{len(districts)} districts; partial months: {ns['PARTIAL_TEXT'] or 'none'}; "
      f"district-days without weather: {len(ns['NO_WEATHER'])}")
sys.exit(0)
