"""Data tests: bad items go to quarantine, a failed 'stop' test stops the pipeline."""
import pandas as pd
import pytest

from src.quality import checks
from src.transform import staging
from tests.conftest import fake_items, write_pages


def test_bad_items_are_quarantined_and_the_rest_continue(data_dir):
    write_pages(data_dir["RAW"], "r", fake_items())
    items = staging.parse_items("r")
    items.loc[items["id"] == "S2A_36SYC_20261005_0_L2A", "created"] = pd.Timestamp("2026-10-01", tz="UTC")
    clean, quarantine, results = checks.check_items(items, "r")
    assert set(quarantine["record_id"]) == {"S2A_36SYC_20261018_0_L2A", "S2A_36SYC_20261005_0_L2A"}
    assert len(clean) == len(items) - 2
    assert {r[0] for r in results if not r[2]} == {"cloud cover between 0 and 100",
                                                   "indexed after acquisition (no negative delay)"}


def test_missing_weather_stops_the_pipeline():
    results = checks.check_weather(pd.DataFrame({"adm1_pcode": ["G0", "G0"], "hour_utc": [1, 1],
                                                 "cloud_cover": [10, 10]}))
    with pytest.raises(SystemExit):
        checks.report(results, "weather")
