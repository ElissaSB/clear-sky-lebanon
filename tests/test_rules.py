"""Approved business rule: exact limits, split and complementary footprints, repeated versions, missing cloud."""
import pandas as pd
from shapely.geometry import box

from src.config import MAX_CLOUD, MIN_COVERAGE
from src.quality import checks
from src.transform import joins, staging
from tests.conftest import fake_districts, item, write_pages


def items_frame(data_dir, features, run_id="r"):
    write_pages(data_dir["RAW"], run_id, features)
    return staging.parse_items(run_id)


def test_limits_are_inclusive_exactly_at_50_percent_and_20_percent():
    assert MIN_COVERAGE == 0.5 and MAX_CLOUD == 20
    assert joins.covers(0.5) and not joins.covers(0.4999999)
    assert joins.usable(0.5, 20.0)                    # exactly on both limits: usable
    assert not joins.usable(0.5, 20.0000001)          # just above the cloud limit
    assert not joins.usable(0.4999999, 0.0)           # clear but not covering
    assert joins.usable(1.0, 10.0, cloud_limit=10) and not joins.usable(1.0, 10.1, cloud_limit=10)


def strips(x0, x1):
    """A strip of district D00 (x 35.50-35.55, y 33.20-33.25) between two longitudes."""
    return box(x0, 33.19, x1, 33.26)


def test_two_complementary_strips_never_count_as_one_covering_image(data_dir):
    """40 % + 40 % of a district on the same day: each image alone covers < 50 %, so the approved rule says
    'not covered'; only the alternative union method (not used for the results) would say 80 %."""
    districts, _, _ = fake_districts()
    fact = joins.district_days(items_frame(data_dir, [
        item("P_0", strips(35.50, 35.52), "2026-10-09T08:25:00Z", "2026-10-09T15:00:00Z", cloud=1),
        item("P_1", strips(35.52, 35.54), "2026-10-09T08:25:02Z", "2026-10-09T15:00:00Z", cloud=1)]), districts)
    rep = fact[(fact["district_key"] == "D00") & fact["is_day_representative"]].iloc[0]
    assert 0.35 < rep["day_coverage"] < 0.45 and not rep["is_covered_day"] and not rep["is_usable_day"]
    assert 0.75 < rep["day_coverage_union"] < 0.85 and rep["is_usable_day_union"]


def test_usable_if_one_covering_image_is_clear_even_when_another_is_cloudy(data_dir):
    districts, _, _ = fake_districts()
    whole = box(35.4, 33.1, 35.7, 34.0)
    fact = joins.district_days(items_frame(data_dir, [
        item("CLOUDY", whole, "2026-10-09T08:21:00Z", "2026-10-09T15:00:00Z", cloud=90, platform="sentinel-2a"),
        item("CLEAR", whole, "2026-10-09T08:31:00Z", "2026-10-09T15:00:00Z", cloud=15, platform="sentinel-2c")]), districts)
    reps = fact[fact["is_day_representative"]]
    assert len(reps) == 26 and reps["image_key"].eq("CLEAR").all() and reps["is_usable_day"].all()
    assert not reps["is_usable_day_union"].any()        # the union method averages 90 and 15: 52.5 % -> not usable


def test_repeated_processing_version_counts_once(data_dir):
    """Same tile, same date, same footprint, two ids (a re-processed version): one district-day, not two."""
    districts, _, _ = fake_districts()
    whole = box(35.4, 33.1, 35.7, 34.0)
    fact = joins.district_days(items_frame(data_dir, [
        item("S2A_36SYC_20261009_0_L2A", whole, "2026-10-09T08:25:00Z", "2026-10-09T15:00:00Z", cloud=5),
        item("S2A_36SYC_20261009_1_L2A", whole, "2026-10-09T08:25:00Z", "2026-10-12T15:00:00Z", cloud=5)]), districts)
    assert len(fact.drop_duplicates(["district_key", "acq_date"])) == 26
    assert int(fact["is_day_representative"].sum()) == 26 and int(fact[fact["is_day_representative"]]["is_usable_day"].sum()) == 26


def test_separate_dates_stay_separate(data_dir):
    districts, _, _ = fake_districts()
    whole = box(35.4, 33.1, 35.7, 34.0)
    fact = joins.district_days(items_frame(data_dir, [
        item("A", whole, "2026-10-09T08:25:00Z", "2026-10-09T15:00:00Z"),
        item("B", whole, "2026-10-14T08:25:00Z", "2026-10-14T15:00:00Z")]), districts)
    assert int(fact["is_day_representative"].sum()) == 52


def test_missing_or_invalid_cloud_value_is_quarantined_not_counted(data_dir):
    whole = box(35.4, 33.1, 35.7, 34.0)
    missing = item("NO_CLOUD", whole, "2026-10-09T08:25:00Z", "2026-10-09T15:00:00Z")
    missing["properties"]["eo:cloud_cover"] = None
    text = item("TEXT_CLOUD", whole, "2026-10-09T08:25:00Z", "2026-10-09T15:00:00Z")
    text["properties"]["eo:cloud_cover"] = "cloudy"
    clean, quarantine, _ = checks.check_items(items_frame(data_dir, [missing, text]), "r")
    assert clean.empty
    assert set(quarantine["record_id"]) == {"NO_CLOUD", "TEXT_CLOUD"}
    assert set(quarantine["check_name"]) == {"cloud cover between 0 and 100"}


def test_nearest_hour_around_midnight_and_on_the_half_hour():
    times = pd.Series(pd.to_datetime(["2026-10-31T23:30:00Z", "2026-10-31T23:29:59Z", "2026-11-01T00:10:00Z"]))
    assert list(joins.nearest_hour(times).dt.strftime("%Y-%m-%d %H:%M")) == [
        "2026-11-01 00:00", "2026-10-31 23:00", "2026-11-01 00:00"]
