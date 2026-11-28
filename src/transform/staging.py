"""Staging: turn the raw files of one run into clean, typed tables (one per source)."""
import json

import pandas as pd
from shapely.geometry import shape

from src.config import RAW


def parse_items(run_id):
    """Read the Earth Search pages saved by this run and return one row per item."""
    rows = []
    for page in sorted((RAW / "earth_search" / run_id).glob("page_*.json")):
        for item in json.loads(page.read_text()).get("features", []):
            p = item.get("properties", {})
            rows.append({
                "id": item.get("id"),
                "acquired": p.get("datetime"),
                "created": p.get("created"),
                "updated": p.get("updated") or p.get("created"),
                "generation_time": p.get("s2:generation_time"),
                "platform": p.get("platform"),
                "tile": p.get("grid:code"),
                "cloud_cover": p.get("eo:cloud_cover"),
                "nodata_pct": p.get("s2:nodata_pixel_percentage"),
                "footprint_wkt": shape(item["geometry"]).wkt if item.get("geometry") else None,
                "raw_file": str(page.relative_to(RAW)),
            })
    columns = ["id", "acquired", "created", "updated", "generation_time", "platform", "tile",
               "cloud_cover", "nodata_pct", "footprint_wkt", "raw_file"]
    items = pd.DataFrame(rows, columns=columns)
    for col in ["acquired", "created", "updated", "generation_time"]:
        items[col] = pd.to_datetime(items[col], utc=True, format="ISO8601", errors="coerce")
    for col in ["cloud_cover", "nodata_pct"]:
        items[col] = pd.to_numeric(items[col], errors="coerce")
    # the overlap window can return the same item on two pages: keep its most recent version
    features_read = len(items)
    items = items.sort_values("updated").drop_duplicates("id", keep="last").reset_index(drop=True)
    items["loaded_run"] = run_id
    # row accounting: the older copies are not lost silently, the pipeline reports how many were collapsed
    items.attrs["features_read"] = features_read
    items.attrs["duplicates_collapsed"] = features_read - len(items)
    return items


def parse_weather(files, run_id):
    """Read the Open-Meteo responses and return one row per governorate and UTC hour."""
    frames = []
    for path in files:
        payload = json.loads(path.read_text())
        if isinstance(payload, dict) and "locations" in payload:
            codes, locations = payload["adm1_pcode"], payload["locations"]
        else:
            locations = payload if isinstance(payload, list) else [payload]
            points_path = path.with_name(path.stem + ".points.json")
            codes = json.loads(points_path.read_text())["adm1_pcode"]
        for code, loc in zip(codes, locations):
            df = pd.DataFrame({"hour_utc": loc["hourly"]["time"], "cloud_cover": loc["hourly"]["cloud_cover"]})
            df["adm1_pcode"] = code
            df["grid_lat"], df["grid_lon"] = loc.get("latitude"), loc.get("longitude")
            frames.append(df)
    columns = ["adm1_pcode", "hour_utc", "cloud_cover", "grid_lat", "grid_lon"]
    weather = pd.concat(frames, ignore_index=True)[columns] if frames else pd.DataFrame(columns=columns)
    weather["hour_utc"] = pd.to_datetime(weather["hour_utc"], utc=True)
    weather["cloud_cover"] = pd.to_numeric(weather["cloud_cover"], errors="coerce")
    weather["loaded_run"] = run_id
    return weather
