"""Weather rows are tested before they are saved: bad rows go to quarantine with a reason (no internet)."""
import json

import pandas as pd

from src.quality import checks
from src.transform import staging

GOVS = [f"G{i}" for i in range(8)]


def raw_weather(data_dir, locations, codes, lat=None, lon=None, name="cloud_cover_2026-10.json"):
    """A response saved as the API sends it (a list of locations) with its side file of requested points."""
    out = data_dir["RAW"] / "open_meteo" / "r"
    out.mkdir(parents=True, exist_ok=True)
    path = out / name
    path.write_text(json.dumps(locations))
    side = {"adm1_pcode": codes}
    if lat is not None:
        side.update({"lat": lat, "lon": lon})
    path.with_name(path.stem + ".points.json").write_text(json.dumps(side))
    return path


def location(times, values, lat=33.5, lon=35.55):
    return {"latitude": lat, "longitude": lon, "hourly": {"time": times, "cloud_cover": values}}


def test_each_kind_of_bad_weather_row_is_quarantined_with_its_reason(data_dir):
    t = ["2026-10-05T07:00", "2026-10-05T08:00", "2026-10-05T09:00", "2026-10-05T10:00"]
    path = raw_weather(data_dir, [
        location(t, [10, "n/a", 150, None]),                   # ok, not a number, out of range, not published
        location(["2026-10-05T08:00", "not a time"], [20, 30]),
        location(["2026-10-05T08:00"], [40], lat=36.9, lon=38.0),   # far from its requested point
    ], ["G0", "G1", "G2"], lat=[33.5, 33.5, 33.5], lon=[35.55, 35.55, 35.55])
    weather = staging.parse_weather([path], "r")
    clean, quarantine, results = checks.check_weather_rows(weather, "r", GOVS)
    reasons = dict(zip(quarantine["record_id"], quarantine["reason"]))
    assert reasons["G0 2026-10-05T08:00Z"] == "cloud_cover 'n/a' is not a number"
    assert reasons["G0 2026-10-05T09:00Z"] == "cloud_cover 150 is outside 0-100"
    assert reasons["G1 not a time"] == "time missing or not a valid timestamp"
    assert reasons["G2 2026-10-05T08:00Z"].startswith("returned grid cell") and "km from the requested point" in reasons["G2 2026-10-05T08:00Z"]
    assert set(quarantine["source"]) == {"open_meteo"}
    # kept: the valid hours, and the unpublished hour stays empty (never 0 %)
    kept = clean.set_index(["adm1_pcode", "time_raw"])["cloud_cover"]
    assert kept[("G0", "2026-10-05T07:00")] == 10 and pd.isna(kept[("G0", "2026-10-05T10:00")])
    assert kept[("G1", "2026-10-05T08:00")] == 20
    assert {r[0] for r in results} >= {"weather governorate is one of the 8", "weather cloud cover is a number"}


def test_unknown_or_missing_governorate_is_quarantined(data_dir):
    path = raw_weather(data_dir, [location(["2026-10-05T08:00"], [10]), location(["2026-10-05T08:00"], [10])],
                       ["G9", None])
    weather = staging.parse_weather([path], "r")
    clean, quarantine, _ = checks.check_weather_rows(weather, "r", GOVS)
    assert clean.empty
    assert sorted(quarantine["reason"]) == ["governorate code missing", "unknown governorate code"]


def test_identical_repeats_are_kept_once_and_conflicting_repeats_are_quarantined(data_dir):
    a = raw_weather(data_dir, [location(["2026-10-05T08:00", "2026-10-05T09:00"], [10, 30])], ["G0"], name="cloud_cover_a.json")
    b = raw_weather(data_dir, [location(["2026-10-05T08:00", "2026-10-05T09:00"], [10, 35])], ["G0"], name="cloud_cover_b.json")
    weather = staging.parse_weather([a, b], "r")
    clean, quarantine, results = checks.check_weather_rows(weather, "r", GOVS)
    assert list(clean["cloud_cover"]) == [10]                                     # 08:00 identical: once
    assert list(quarantine["record_id"]) == ["G0 2026-10-05T09:00Z"]               # 09:00: 30 vs 35
    assert quarantine["reason"].iloc[0] == "the same governorate-hour came with different cloud values"
    assert ("identical repeated weather rows kept once", "info", True, "1 rows") in results


def test_response_with_a_wrong_number_of_locations_stops(data_dir):
    import pytest
    path = raw_weather(data_dir, [location(["2026-10-05T08:00"], [10])], ["G0", "G1"])
    with pytest.raises(SystemExit, match="1 locations for 2 requested governorates"):
        staging.parse_weather([path], "r")
