"""Profile each source from the raw layer, before any cleaning.

    python -m src.transform.profile                    # after run_pipeline.py; writes docs/PROFILING.md
    python -m src.transform.profile --out other.md

Reads only data/raw/ and changes nothing there. For every column: type, missing values, distinct values,
minimum and maximum, exactly as the source sent them. Then the checks that shaped the staging steps and the
data tests: repeated records, values outside their range, placeholders, invalid geometries.
"""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import geopandas as gpd
import pandas as pd
from shapely.geometry import shape

from src.config import HDX_SHP_NAME, MAX_NODATA, RAW, ROOT
from src.extract import open_meteo
from src.results import markdown
from src.transform import districts as district_step

EARTH_SEARCH_FIELDS = ["datetime", "created", "updated", "s2:generation_time", "platform", "grid:code",
                       "eo:cloud_cover", "s2:nodata_pixel_percentage"]


def column_profile(frame):
    """One row per column: type, missing, distinct, min and max of the values that are present."""
    rows = []
    for name in frame.columns:
        values = frame[name].dropna()
        types = sorted({type(v).__name__ for v in values})
        try:
            low, high = (values.min(), values.max()) if len(values) else ("", "")
        except TypeError:                          # mixed types: compare them as text
            low, high = values.astype(str).min(), values.astype(str).max()
        rows.append({"column": name, "type": "/".join(types) or "all missing", "missing": int(frame[name].isna().sum()),
                     "distinct": int(values.astype(str).nunique()), "min": str(low), "max": str(high)})
    return pd.DataFrame(rows, columns=["column", "type", "missing", "distinct", "min", "max"])


def outside_percent(values):
    """How many present values are not a number between 0 and 100."""
    numbers = pd.to_numeric(values[values.notna()], errors="coerce")
    return int((~numbers.between(0, 100)).sum())


def _valid_geometry(geometry):
    try:
        geom = shape(geometry)
        return geom.is_valid and not geom.is_empty
    except Exception:
        return False


def profile_earth_search(raw):
    """Returns (facts, column table). One row per saved feature; columns profiled on the newest version of each id."""
    pages = sorted((raw / "earth_search").glob("*/page_*.json"))
    rows = []
    for page in pages:
        for item in json.loads(page.read_text(encoding="utf-8")).get("features", []):
            properties = item.get("properties", {})
            rows.append({"id": item.get("id"), **{f: properties.get(f) for f in EARTH_SEARCH_FIELDS},
                         "geometry": item.get("geometry")})
    features = pd.DataFrame(rows, columns=["id", *EARTH_SEARCH_FIELDS, "geometry"])
    version = pd.to_datetime(features["updated"].fillna(features["created"]), utc=True, format="ISO8601",
                             errors="coerce")
    latest = features.assign(version=version).sort_values("version").drop_duplicates("id", keep="last")
    acquired = pd.to_datetime(latest["datetime"], utc=True, format="ISO8601", errors="coerce")
    created = pd.to_datetime(latest["created"], utc=True, format="ISO8601", errors="coerce")
    nodata = pd.to_numeric(latest["s2:nodata_pixel_percentage"], errors="coerce")
    facts = {
        "pages": len(pages),
        "features saved (re-reads included)": len(features),
        "distinct item ids": len(latest),
        "repeated reads of an id": len(features) - len(latest),
        "items with cloud cover outside 0-100": outside_percent(latest["eo:cloud_cover"]),
        "items with no-data % outside 0-100": outside_percent(latest["s2:nodata_pixel_percentage"]),
        f"items {MAX_NODATA:.0f} % or more empty": int((nodata >= MAX_NODATA).sum()),
        "items indexed before they were acquired": int((created < acquired).sum()),
        "items with a missing or invalid footprint": int((~latest["geometry"].map(_valid_geometry)).sum()),
    }
    return facts, column_profile(latest[["id", *EARTH_SEARCH_FIELDS]])


def profile_open_meteo(raw):
    """Returns (facts, column table). One row per governorate and hour in every saved response."""
    files = sorted(p for p in (raw / "open_meteo").glob("*/cloud_cover_*.json") if not p.name.endswith(".points.json"))
    frames = []
    for path in files:
        payload = json.loads(path.read_text(encoding="utf-8"))
        locations = payload if isinstance(payload, list) else [payload]
        codes = json.loads(open_meteo.points_file(path).read_text(encoding="utf-8"))["adm1_pcode"]
        for code, location in zip(codes, locations):
            frames.append(pd.DataFrame({"adm1_pcode": code, "time": location["hourly"]["time"],
                                        "cloud_cover": location["hourly"]["cloud_cover"],
                                        "grid_lat": location.get("latitude"), "grid_lon": location.get("longitude")}))
    columns = ["adm1_pcode", "time", "cloud_cover", "grid_lat", "grid_lon"]
    weather = pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=columns)
    facts = {
        "responses": len(files),
        "hourly rows saved (re-reads included)": len(weather),
        "distinct governorate-hours": len(weather.drop_duplicates(["adm1_pcode", "time"])),
        "repeated reads of a governorate-hour": int(weather.duplicated(["adm1_pcode", "time"]).sum()),
        "rows with no cloud cover value": int(weather["cloud_cover"].isna().sum()),
        "rows with cloud cover outside 0-100": outside_percent(weather["cloud_cover"]),
        "rows with cloud cover exactly 0": int((pd.to_numeric(weather["cloud_cover"], errors="coerce") == 0).sum()),
    }
    return facts, column_profile(weather)


def profile_hdx(raw):
    """Returns {layer: (facts, column table)} for the three administrative layers of the zip."""
    out = {}
    for level in (1, 2, 3):
        layer = gpd.read_file(f"zip://{raw / HDX_SHP_NAME}!lbn_admin{level}.shp")
        attributes = pd.DataFrame(layer.drop(columns="geometry"))
        code = f"adm{level}_pcode"
        facts = {
            "polygons": len(layer),
            "coordinate system": str(layer.crs),
            "invalid geometries": int((~layer.geometry.is_valid).sum()),
        }
        if code in attributes:
            facts[f"rows whose {code} repeats an earlier row"] = int(attributes[code].duplicated().sum())
        if level == 3:
            facts["placeholder polygons (code 0 or name 'Conflict')"] = int(
                district_step.placeholder_mask(attributes).sum())
        out[f"lbn_admin{level}"] = (facts, column_profile(attributes))
    return out


def report(raw=RAW):
    """The whole profile as Markdown."""
    def section(title, facts, columns):
        counts = pd.DataFrame({"check": list(facts), "result": [str(v) for v in facts.values()]})
        return [title, markdown(counts), markdown(columns, max_rows=len(columns))]

    parts = ["# Source profiling",
             f"Written by `python -m src.transform.profile` on "
             f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC, from the raw files in `data/raw/`, before cleaning."]
    parts += section("## Source 1: Earth Search (Sentinel-2 L2A items)", *profile_earth_search(raw))
    parts += section("## Source 2: Open-Meteo (hourly cloud cover)", *profile_open_meteo(raw))
    parts.append("## Source 3: HDX administrative boundaries")
    for layer, (facts, columns) in profile_hdx(raw).items():
        parts += section(f"### Layer {layer}", facts, columns)
    return "\n\n".join(parts) + "\n"


def main():
    parser = argparse.ArgumentParser(description="Profile the raw sources")
    parser.add_argument("--out", default=str(ROOT / "docs" / "PROFILING.md"), help="Markdown file to write")
    args = parser.parse_args()
    if not (RAW / HDX_SHP_NAME).exists() or not (RAW / "earth_search").exists():
        raise SystemExit("No raw files yet: run `python run_pipeline.py` first")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report(), encoding="utf-8")
    print(f"profile written to {out}")


if __name__ == "__main__":
    main()
