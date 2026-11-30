"""Staging: turn raw files into clean, typed tables (one per source).

The raw files are only read. Every record keeps a reference to the file and position it came from (raw_ref),
so a record set aside later can be traced back to the exact response.
"""
import json

import pandas as pd
from shapely.geometry import shape

from src.config import RAW

ITEM_COLUMNS = ["id", "acquired", "created", "updated", "generation_time", "platform", "tile",
                "cloud_cover", "nodata_pct", "footprint_wkt", "geometry_error", "raw_file", "raw_ref"]


def _footprint(item):
    """(WKT, error): a malformed geometry becomes an error message instead of stopping the whole run."""
    geometry = item.get("geometry")
    if not geometry:
        return None, "no geometry"
    try:
        return shape(geometry).wkt, None
    except Exception as error:                     # noqa: BLE001 - any parsing problem is recorded, not raised
        return None, f"unreadable geometry: {type(error).__name__}"


def read_pages(pages):
    """One row per feature of the given Earth Search pages (before any de-duplication)."""
    rows = []
    for page in pages:
        for position, item in enumerate(json.loads(page.read_text()).get("features", [])):
            p = item.get("properties") or {}
            wkt_text, error = _footprint(item)
            rows.append({
                "id": item.get("id") or None,
                "acquired": p.get("datetime"),
                "created": p.get("created"),
                "updated": p.get("updated") or p.get("created"),
                "generation_time": p.get("s2:generation_time"),
                "platform": p.get("platform"),
                "tile": p.get("grid:code"),
                "cloud_cover": p.get("eo:cloud_cover"),
                "nodata_pct": p.get("s2:nodata_pixel_percentage"),
                "footprint_wkt": wkt_text,
                "geometry_error": error,
                "raw_file": str(page.relative_to(RAW)),
                "raw_ref": f"{page.relative_to(RAW)}#{position}",
            })
    items = pd.DataFrame(rows, columns=ITEM_COLUMNS)
    for col in ["acquired", "created", "updated", "generation_time"]:
        items[col] = pd.to_datetime(items[col], utc=True, format="ISO8601", errors="coerce")
    for col in ["cloud_cover", "nodata_pct"]:
        items[col] = pd.to_numeric(items[col], errors="coerce")
    return items


def latest_versions(items, run_id):
    """Keep the most recent version of each id (deterministic: newest `updated`, then newest raw file, the same
    choice as the database upsert, where a later read with the same `updated` replaces the stored row).

    Records without an id are NOT collapsed into one: each stays a separate row so the item tests can
    quarantine every one of them. Row accounting is kept in .attrs.
    """
    features_read = len(items)
    no_id = items[items["id"].isna()]
    with_id = items[items["id"].notna()]
    ordered = with_id.assign(_u=with_id["updated"].fillna(pd.Timestamp.min.tz_localize("UTC")))
    ordered = ordered.sort_values(["id", "_u", "raw_ref"])
    latest = ordered.drop_duplicates("id", keep="last").drop(columns="_u")
    out = pd.concat([latest, no_id], ignore_index=True)
    out["loaded_run"] = run_id
    out.attrs["features_read"] = features_read
    out.attrs["superseded_versions"] = len(with_id) - len(latest)   # older copies of the same id
    out.attrs["duplicates_collapsed"] = out.attrs["superseded_versions"]
    out.attrs["missing_id"] = len(no_id)
    return out


def parse_items(run_id, pages=None):
    """Read the Earth Search pages of one run (or the given pages) and return one row per item."""
    pages = sorted((RAW / "earth_search" / run_id).glob("page_*.json")) if pages is None else pages
    return latest_versions(read_pages(pages), run_id)


def all_item_pages():
    """Every Earth Search page saved by every run (for an offline rebuild from the raw layer)."""
    return sorted((RAW / "earth_search").glob("*/page_*.json"))


def all_weather_files():
    return sorted(p for p in (RAW / "open_meteo").glob("*/cloud_cover_*.json") if not p.name.endswith(".points.json"))


def parse_weather(files, run_id):
    """Read the Open-Meteo responses and return one row per location and UTC hour (not yet validated).

    The governorate of each location comes from the side file written with the request; the coordinates the
    API returned are kept so the weather tests can check the mapping. `cloud_raw` keeps the value as sent,
    so a non-numeric value can be told apart from a missing one.
    """
    frames = []
    for path in files:
        payload = json.loads(path.read_text())
        if isinstance(payload, dict) and "locations" in payload:          # format of older test fixtures
            side, locations = payload, payload["locations"]
        else:
            locations = payload if isinstance(payload, list) else [payload]
            side = json.loads(path.with_name(path.stem + ".points.json").read_text())
        codes = side["adm1_pcode"]
        req_lat, req_lon = side.get("lat", [None] * len(codes)), side.get("lon", [None] * len(codes))
        if len(codes) != len(locations):
            raise SystemExit(f"Stopped at weather staging: {path.name} has {len(locations)} locations "
                             f"for {len(codes)} requested governorates")
        for position, (code, loc) in enumerate(zip(codes, locations)):
            hourly = loc.get("hourly") or {}
            times, values = hourly.get("time", []), hourly.get("cloud_cover", [])
            df = pd.DataFrame({"time_raw": times, "cloud_raw": values + [None] * (len(times) - len(values))})
            df["adm1_pcode"] = code
            df["grid_lat"], df["grid_lon"] = loc.get("latitude"), loc.get("longitude")
            df["req_lat"], df["req_lon"] = req_lat[position], req_lon[position]
            df["raw_file"] = str(path.relative_to(RAW))
            frames.append(df)
    columns = ["adm1_pcode", "time_raw", "cloud_raw", "grid_lat", "grid_lon", "req_lat", "req_lon", "raw_file"]
    weather = pd.concat(frames, ignore_index=True)[columns] if frames else pd.DataFrame(columns=columns)
    weather["hour_utc"] = pd.to_datetime(weather["time_raw"], utc=True, format="ISO8601", errors="coerce")
    weather["cloud_cover"] = pd.to_numeric(weather["cloud_raw"], errors="coerce")
    weather["loaded_run"] = run_id
    return weather


STAGED_WEATHER = ["adm1_pcode", "hour_utc", "cloud_cover", "grid_lat", "grid_lon", "loaded_run"]
