"""Business rules: once per district and date, split items, two satellites, nodata, nearest hour."""
import pandas as pd
from shapely.geometry import box

from src.transform import joins, staging
from tests.conftest import EAST, WEST, fake_districts, item, write_pages


def items_frame(data_dir, features):
    write_pages(data_dir["RAW"], "r", features)
    return staging.parse_items("r")


def test_split_pass_counts_once_with_full_coverage(data_dir):
    districts, _, _ = fake_districts()
    items = items_frame(data_dir, [
        item("A_0", WEST, "2026-10-08T08:25:10Z", "2026-10-08T15:00:00Z", cloud=4, nodata=50),
        item("A_1", EAST, "2026-10-08T08:25:12Z", "2026-10-08T15:00:00Z", cloud=8, nodata=50)])
    fact = joins.district_days(items, districts)
    reps = fact[fact["is_day_representative"]]
    assert len(reps) == 26                                   # one row per district for that date
    assert reps["day_coverage"].round(3).eq(1.0).all() and reps["is_usable_day"].all()


def test_two_satellites_same_day_count_once(data_dir):
    districts, _, _ = fake_districts()
    whole = box(35.4, 33.1, 35.7, 34.0)
    items = items_frame(data_dir, [
        item("S2A_x", whole, "2026-10-08T08:21:00Z", "2026-10-08T15:00:00Z", cloud=30, platform="sentinel-2a"),
        item("S2B_x", whole, "2026-10-08T08:31:00Z", "2026-10-08T15:00:00Z", cloud=10, platform="sentinel-2b")])
    fact = joins.district_days(items, districts)
    assert fact.groupby(["district_key", "acq_date"])["is_day_representative"].sum().eq(1).all()
    # approved rule: each image on its own; the clearest covering image (S2B, 10 %) represents the day
    reps = fact[fact["is_day_representative"]]
    assert reps["image_key"].eq("S2B_x").all() and reps["day_cloud"].eq(10).all() and reps["is_usable_day"].all()
    # alternative (union of the day's footprints): area-weighted mean of 30 and 10, counting each km2 once
    assert fact["day_cloud_union"].round(6).eq(20).all()


def test_half_covered_district_is_not_usable(data_dir):
    districts, _, _ = fake_districts()
    d0 = districts.to_crs("EPSG:4326").geometry.iloc[0].bounds          # first district box
    strip = box(d0[0], d0[1], d0[0] + 0.02, d0[3])                       # 40 % of its width
    fact = joins.district_days(items_frame(data_dir, [item("P_0", strip, "2026-10-09T08:25:00Z", "2026-10-09T15:00:00Z")]),
                               districts)
    row = fact[fact["district_key"] == "D00"].iloc[0]
    assert 0.35 < row["day_coverage"] < 0.45 and not row["is_usable_day"]


def test_almost_empty_items_are_left_out(data_dir):
    items = items_frame(data_dir, [item("E_0", WEST, "2026-10-08T08:25:10Z", "2026-10-08T15:00:00Z", nodata=99),
                                   item("F_0", WEST, "2026-10-08T08:25:10Z", "2026-10-08T15:00:00Z", nodata=10)])
    kept, left_out = joins.split_nodata(items)
    assert list(kept["id"]) == ["F_0"] and list(left_out["id"]) == ["E_0"]


def test_nearest_utc_hour():
    times = pd.Series(pd.to_datetime(["2026-10-08T08:29:59Z", "2026-10-08T08:30:00Z", "2026-10-08T23:45:00Z"]))
    assert list(joins.nearest_hour(times).dt.strftime("%Y-%m-%d %H:%M")) == [
        "2026-10-08 08:00", "2026-10-08 09:00", "2026-10-09 00:00"]


def test_weather_join_keeps_rows_and_finds_every_hour(data_dir):
    districts, link, _ = fake_districts()
    items = items_frame(data_dir, [item("A_0", WEST, "2026-10-08T08:25:10Z", "2026-10-08T15:00:00Z")])
    fact = joins.district_days(items, districts)
    weather = pd.DataFrame({"adm1_pcode": [f"G{i}" for i in range(8)],
                            "hour_utc": pd.Timestamp("2026-10-08T08:00Z"), "cloud_cover": 40.0})
    joined = joins.attach_weather(fact, link, weather)
    assert len(joined) == len(fact) and joined["weather_cloud"].eq(40).all()


def test_overlapping_items_count_each_area_once():
    """Two neighbouring tiles overlap in a strip: the strip must not weigh twice in the day's cloud cover."""
    west, east = box(0, 0, 10, 10), box(6, 0, 16, 10)        # 40 m wide strip seen by both
    cloud, overlap = joins.day_cloud_cover([west, east], [0, 100])
    # regions: 0-6 -> 0 %, 6-10 -> mean 50 %, 10-16 -> 100 %  =>  (60*0 + 40*50 + 60*100) / 160 = 50
    assert round(cloud, 6) == 50 and round(overlap * 1e6) == 40
    small_inside = joins.day_cloud_cover([box(0, 0, 10, 10), box(2, 2, 4, 4)], [10, 50])[0]
    assert round(small_inside, 6) == 10.8                    # old item-area weighting gave 11.54


def test_partial_months_come_from_the_run_window():
    from src.results import month_status
    start, end = pd.Timestamp("2026-05-18 14:37"), pd.Timestamp("2026-11-20 14:37")
    status = month_status(["2026-05", "2026-06", "2026-11"], start, end)
    assert status == {"2026-05": "from 19 May", "2026-06": "", "2026-11": "until 20 Nov"}
