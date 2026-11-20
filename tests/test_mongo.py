"""MongoDB extension: raw items load idempotently; the aggregation counts once per tile and date."""
import pytest
from shapely.geometry import box

from src.load import mongo
from tests.conftest import item, write_pages

mongomock = pytest.importorskip("mongomock")
A = box(35.4, 33.1, 35.7, 34.0)


def test_raw_load_is_idempotent_and_aggregation_counts_once_per_tile_and_date(data_dir):
    write_pages(data_dir["RAW"], "r1", [
        item("A_0", A, "2026-10-08T08:25:10Z", "2026-10-08T15:00:00Z", cloud=5, tile="36SYC"),
        item("A_1", A, "2026-10-08T08:25:12Z", "2026-10-08T15:00:00Z", cloud=8, tile="36SYC"),   # same pass, split
        item("B_0", A, "2026-10-11T08:25:10Z", "2026-10-11T15:00:00Z", cloud=60, tile="36SYC"),  # too cloudy
        item("C_0", A, "2026-10-11T08:25:10Z", "2026-10-11T15:00:00Z", cloud=3, nodata=99, tile="36SYC"),  # empty
        item("D_0", A, "2026-11-02T08:25:10Z", "2026-11-02T15:00:00Z", cloud=1, tile="36SYD"),
    ])
    collection = mongomock.MongoClient()["clear_sky"]["s2_items_raw"]
    mongo.load_raw(collection, data_dir["RAW"])
    mongo.load_raw(collection, data_dir["RAW"])
    assert collection.count_documents({}) == 5
    assert collection.find_one({"_id": "A_0"})["properties"]["eo:cloud_cover"] == 5     # stored untouched

    assert mongo.usable_per_tile_month(collection) == [
        {"tile": "MGRS-36SYC", "month": "2026-10", "usable_dates": 1},
        {"tile": "MGRS-36SYD", "month": "2026-11", "usable_dates": 1},
    ]
