"""Shared test helpers: a temporary data folder and small fake inputs (no internet needed)."""
import json

import geopandas as gpd
import pandas as pd
import pytest
import shapely
from shapely.geometry import box, mapping

import run_pipeline
from src.extract import earth_search, hdx, manifest, open_meteo
from src.load import database
from src.transform import districts as district_step
from src.transform import profile, staging

MODULES = [run_pipeline, earth_search, hdx, manifest, open_meteo, database, district_step, staging, profile]


@pytest.fixture
def data_dir(tmp_path, monkeypatch):
    """Point every module at an empty temporary data folder."""
    paths = {"RAW": tmp_path / "raw", "PROCESSED": tmp_path / "processed", "STATE": tmp_path / "state",
             "WAREHOUSE": tmp_path / "test.duckdb", "LOGS": tmp_path / "logs"}
    for module in MODULES:
        for name, value in paths.items():
            if hasattr(module, name):
                monkeypatch.setattr(module, name, value)
    monkeypatch.setattr(earth_search, "WATERMARK_FILE", paths["STATE"] / "earth_search_watermark.json")
    monkeypatch.setattr(database.connect, "__defaults__", (paths["WAREHOUSE"],))
    for p in ["RAW", "PROCESSED", "STATE"]:
        paths[p].mkdir(parents=True)
    return paths


def fake_districts():
    """26 boxes of 0.05 x 0.05 degrees (2 columns x 13 rows) in 8 'governorates'."""
    rows = []
    for i in range(26):
        col, row = i % 2, i // 2
        x0, y0 = 35.5 + col * 0.05, 33.2 + row * 0.05
        rows.append({"adm2_pcode": f"D{i:02d}", "adm2_name": f"District {i}", "geometry": box(x0, y0, x0 + 0.05, y0 + 0.05)})
    districts = gpd.GeoDataFrame(rows, crs="EPSG:4326").to_crs("EPSG:32636")
    districts["area_km2"] = districts.geometry.area / 1e6
    link = pd.DataFrame({"adm2_pcode": districts["adm2_pcode"], "adm2_name": districts["adm2_name"],
                         "adm1_pcode": [f"G{i % 8}" for i in range(26)], "adm1_name": [f"Gov {i % 8}" for i in range(26)],
                         "area_km2": districts["area_km2"], "share_in_governorate": 1.0})
    points = pd.DataFrame({"adm1_pcode": [f"G{i}" for i in range(8)], "adm1_name": [f"Gov {i}" for i in range(8)],
                           "lat": 33.5, "lon": 35.55})
    return districts, link, points


def item(item_id, geom, acquired, created, cloud=5.0, nodata=0.0, platform="sentinel-2a", tile="36SYC"):
    return {"type": "Feature", "id": item_id, "geometry": mapping(geom),
            "properties": {"datetime": acquired, "created": created, "updated": created,
                           "s2:generation_time": created, "platform": platform, "grid:code": f"MGRS-{tile}",
                           "eo:cloud_cover": cloud, "s2:nodata_pixel_percentage": nodata}}


# extra vertices every 0.05 degree, so that the split line follows the district edges exactly
ALL = shapely.segmentize(box(35.4, 33.1, 35.7, 34.0), 0.05)      # covers all 26 fake districts
WEST = shapely.segmentize(box(35.4, 33.1, 35.55, 34.0), 0.05)    # left column only
EAST = shapely.segmentize(box(35.55, 33.1, 35.7, 34.0), 0.05)    # right column only


def fake_items():
    return [
        item("S2A_36SYC_20261005_0_L2A", ALL, "2026-10-05T08:25:10Z", "2026-10-05T14:00:00Z", cloud=10),
        # one pass split in two halves (_0 / _1): together they cover every district once
        item("S2B_36SYC_20261008_0_L2A", WEST, "2026-10-08T08:25:10Z", "2026-10-08T15:00:00Z", cloud=4, nodata=50),
        item("S2B_36SYC_20261008_1_L2A", EAST, "2026-10-08T08:25:12Z", "2026-10-08T15:00:00Z", cloud=8, nodata=50),
        # cloudy day: covered but not usable
        item("S2A_36SYC_20261015_0_L2A", ALL, "2026-10-15T08:25:10Z", "2026-10-16T02:00:00Z", cloud=80),
        # almost empty item: left out
        item("S2A_36SYD_20261015_0_L2A", ALL, "2026-10-15T08:25:15Z", "2026-10-16T02:00:00Z", cloud=0, nodata=99),
        # broken record: cloud cover outside 0-100 -> quarantine
        item("S2A_36SYC_20261018_0_L2A", ALL, "2026-10-18T08:25:10Z", "2026-10-18T12:00:00Z", cloud=150),
        # outside Lebanon (in the bbox): touches no district
        item("S2A_37SBA_20261005_0_L2A", box(36.5, 34.5, 36.7, 34.7), "2026-10-05T08:25:20Z", "2026-10-05T14:00:00Z"),
    ]


def write_pages(raw, run_id, features, page_size=3):
    out = raw / "earth_search" / run_id
    out.mkdir(parents=True, exist_ok=True)
    for n, i in enumerate(range(0, len(features), page_size), start=1):
        (out / f"page_{n:03d}.json").write_text(json.dumps({"features": features[i:i + page_size], "links": []}))


def write_weather(raw, run_id, start="2026-10-01", end="2026-10-31", cloud=30.0):
    out = raw / "open_meteo" / run_id
    out.mkdir(parents=True, exist_ok=True)
    hours = pd.date_range(f"{start} 00:00", f"{end} 23:00", freq="h").strftime("%Y-%m-%dT%H:%M").tolist()
    payload = {"adm1_pcode": [f"G{i}" for i in range(8)],
               "locations": [{"latitude": 33.5, "longitude": 35.55,
                              "hourly": {"time": hours, "cloud_cover": [cloud] * len(hours)}} for _ in range(8)]}
    path = out / f"cloud_cover_{start[:7]}.json"
    path.write_text(json.dumps(payload))
    return [path]
