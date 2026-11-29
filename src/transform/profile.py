"""Profile each source: the raw layer before any cleaning, then the staging tables after it.

Runs inside every pipeline run (run_pipeline.py): the raw profile right after extraction, before staging;
the staging profile after loading. Both are saved as JSON (data/processed/profile/<run_id>.json and
profile_latest.json) and in the source_profile table of the warehouse.

    python -m src.transform.profile                     # Markdown report of the current data/ folder
    python -m src.transform.profile --out profile.md

Reads data/raw/ and the warehouse; changes nothing there.
"""
import argparse
import json
from datetime import datetime, timezone
from pathlib import Path

import duckdb
import geopandas as gpd
import pandas as pd
from shapely.geometry import shape

from src.config import HDX_SHP_NAME, MAX_NODATA, PROCESSED, RAW, WAREHOUSE
from src.extract import open_meteo
from src.results import markdown
from src.transform import districts as district_step

EARTH_SEARCH_FIELDS = ["datetime", "created", "updated", "s2:generation_time", "platform", "grid:code",
                       "eo:cloud_cover", "s2:nodata_pixel_percentage"]
REQUIRED_ITEM_FIELDS = ["id", "datetime", "created", "eo:cloud_cover", "s2:nodata_pixel_percentage", "geometry"]
TIME_FIELDS = ["datetime", "created", "updated", "s2:generation_time"]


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


def distribution(values, cuts=(0, 10, 20, 30, 50, 80, 95, 100.0001)):
    """Counts of a 0-100 percentage in bands, plus quartiles (as text, for the JSON / table)."""
    v = pd.to_numeric(values, errors="coerce").dropna()
    if v.empty:
        return {}
    bands = pd.cut(v, list(cuts), right=False).value_counts(sort=False)
    out = {f"[{b.left:g}, {min(b.right, 100):g}{']' if b.right > 100 else ')'}": int(n) for b, n in bands.items()}
    out.update({"min": round(float(v.min()), 3), "p25": round(float(v.quantile(.25)), 3),
                "median": round(float(v.median()), 3), "p75": round(float(v.quantile(.75)), 3),
                "max": round(float(v.max()), 3)})
    return out


def _valid_geometry(geometry):
    try:
        geom = shape(geometry)
        return geom.is_valid and not geom.is_empty
    except Exception:  # noqa: BLE001
        return False


def read_raw_items(raw):
    pages = sorted((raw / "earth_search").glob("*/page_*.json"))
    rows = []
    for page in pages:
        for item in json.loads(page.read_text(encoding="utf-8")).get("features", []):
            properties = item.get("properties") or {}
            rows.append({"id": item.get("id"), **{f: properties.get(f) for f in EARTH_SEARCH_FIELDS},
                         "geometry": item.get("geometry")})
    return pages, pd.DataFrame(rows, columns=["id", *EARTH_SEARCH_FIELDS, "geometry"])


def profile_earth_search(raw):
    """Returns (facts, column table). Facts count every saved feature; columns use the newest version of each id."""
    pages, features = read_raw_items(raw)
    version = pd.to_datetime(features["updated"].fillna(features["created"]), utc=True, format="ISO8601",
                             errors="coerce")
    latest = features.assign(version=version).sort_values("version").drop_duplicates("id", keep="last")
    acquired = pd.to_datetime(latest["datetime"], utc=True, format="ISO8601", errors="coerce")
    created = pd.to_datetime(latest["created"], utc=True, format="ISO8601", errors="coerce")
    nodata = pd.to_numeric(latest["s2:nodata_pixel_percentage"], errors="coerce")
    missing_required = latest[REQUIRED_ITEM_FIELDS].isna().any(axis=1) if len(latest) else pd.Series(dtype=bool)
    facts = {
        "pages": len(pages),
        "features saved (re-reads included)": len(features),
        "distinct item ids": len(latest),
        "repeated reads of an id": len(features) - len(latest),
        "features without an id": int(features["id"].isna().sum()),
        "items missing a required field": int(missing_required.sum()),
        "items with cloud cover outside 0-100": outside_percent(latest["eo:cloud_cover"]),
        "items with no-data % outside 0-100": outside_percent(latest["s2:nodata_pixel_percentage"]),
        f"items {MAX_NODATA:.0f} % or more empty": int((nodata >= MAX_NODATA).sum()),
        "items indexed before they were acquired": int((created < acquired).sum()),
        "items with a missing or invalid footprint": int((~latest["geometry"].map(_valid_geometry)).sum()),
        "first acquisition": str(acquired.min()), "last acquisition": str(acquired.max()),
        "first created": str(created.min()), "last created": str(created.max()),
    }
    facts.update({f"platform {k}": int(v) for k, v in latest["platform"].value_counts().sort_index().items()})
    facts.update({f"tile {k}": int(v) for k, v in latest["grid:code"].value_counts().sort_index().items()})
    facts.update({f"cloud cover {k}": v for k, v in distribution(latest["eo:cloud_cover"]).items()})
    facts.update({f"no-data % {k}": v for k, v in distribution(latest["s2:nodata_pixel_percentage"]).items()})
    return facts, column_profile(latest[["id", *EARTH_SEARCH_FIELDS]])


def read_raw_weather(raw):
    files = sorted(p for p in (raw / "open_meteo").glob("*/cloud_cover_*.json") if not p.name.endswith(".points.json"))
    frames = []
    for path in files:
        payload = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(payload, dict) and "locations" in payload:
            codes, locations = payload["adm1_pcode"], payload["locations"]
        else:
            locations = payload if isinstance(payload, list) else [payload]
            codes = json.loads(open_meteo.points_file(path).read_text(encoding="utf-8"))["adm1_pcode"]
        for code, location in zip(codes, locations):
            frames.append(pd.DataFrame({"adm1_pcode": code, "time": location["hourly"]["time"],
                                        "cloud_cover": location["hourly"]["cloud_cover"],
                                        "grid_lat": location.get("latitude"), "grid_lon": location.get("longitude")}))
    columns = ["adm1_pcode", "time", "cloud_cover", "grid_lat", "grid_lon"]
    return files, (pd.concat(frames, ignore_index=True) if frames else pd.DataFrame(columns=columns))


def profile_open_meteo(raw):
    """Returns (facts, column table). One row per governorate and hour in every saved response."""
    files, weather = read_raw_weather(raw)
    times = pd.to_datetime(weather["time"], utc=True, errors="coerce")
    facts = {
        "responses": len(files),
        "hourly rows saved (re-reads included)": len(weather),
        "distinct governorate-hours": len(weather.drop_duplicates(["adm1_pcode", "time"])),
        "repeated reads of a governorate-hour": int(weather.duplicated(["adm1_pcode", "time"]).sum()),
        "governorates": int(weather["adm1_pcode"].nunique()),
        "rows with no cloud cover value": int(weather["cloud_cover"].isna().sum()),
        "rows with cloud cover outside 0-100": outside_percent(weather["cloud_cover"]),
        "rows with cloud cover exactly 0": int((pd.to_numeric(weather["cloud_cover"], errors="coerce") == 0).sum()),
        "rows with an invalid time": int(times.isna().sum()),
        "first hour": str(times.min()), "last hour": str(times.max()),
    }
    facts.update({f"cloud cover {k}": v for k, v in distribution(weather["cloud_cover"]).items()})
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
            "empty geometries": int(layer.geometry.is_empty.sum()),
        }
        if code in attributes:
            facts[f"rows whose {code} repeats an earlier row"] = int(attributes[code].duplicated().sum())
            facts[f"distinct {code}"] = int(attributes[code].nunique())
        if level == 3:
            facts["placeholder polygons (code 0 or name 'Conflict')"] = int(
                district_step.placeholder_mask(attributes).sum())
            facts["distinct adm2_pcode (districts)"] = int(attributes["adm2_pcode"].nunique())
        out[f"lbn_admin{level}"] = (facts, column_profile(attributes))
    return out


def raw_profile(raw=None):
    """{(source, 'raw'): facts} for every source present in the raw folder."""
    raw = raw or RAW
    out = {}
    if (raw / "earth_search").exists():
        out[("earth_search", "raw")] = profile_earth_search(raw)[0]
    if (raw / "open_meteo").exists():
        out[("open_meteo", "raw")] = profile_open_meteo(raw)[0]
    if (raw / HDX_SHP_NAME).exists():
        for layer, (facts, _) in profile_hdx(raw).items():
            out[(f"hdx {layer}", "raw")] = facts
    return out


def staging_profile(con):
    """{(source, 'staging'): facts}: the typed tables after cleaning, with the row reconciliation."""
    out = {}
    items = con.execute("SELECT * FROM stg_s2_items").df()
    q_items = con.execute("SELECT count(DISTINCT record_id) FROM quarantine WHERE source = 'earth_search' "
                          "AND check_name NOT LIKE 'rule:%'").fetchone()[0]
    facts = {"rows": len(items), "distinct id": int(items["id"].nunique()),
             "items quarantined by an item test": int(q_items)}
    facts.update({f"missing {c}": int(items[c].isna().sum()) for c in items.columns if c != "loaded_run"})
    if len(items):
        facts.update({"first acquisition": str(items["acquired"].min()), "last acquisition": str(items["acquired"].max())})
        facts.update({f"cloud cover {k}": v for k, v in distribution(items["cloud_cover"]).items()})
    out[("earth_search", "staging")] = facts

    weather = con.execute("SELECT * FROM stg_weather").df()
    q_weather = con.execute("SELECT count(*) FROM quarantine WHERE source = 'open_meteo'").fetchone()[0]
    out[("open_meteo", "staging")] = {
        "rows": len(weather), "distinct governorate-hours": len(weather.drop_duplicates(["adm1_pcode", "hour_utc"])),
        "missing cloud_cover (not published)": int(weather["cloud_cover"].isna().sum()),
        "rows quarantined": int(q_weather), "governorates": int(weather["adm1_pcode"].nunique()),
        "first hour": str(weather["hour_utc"].min()), "last hour": str(weather["hour_utc"].max())}
    try:
        cad = con.execute("SELECT count(*), sum(is_valid::INT), count(DISTINCT adm2_pcode) FROM stg_cadastres").fetchone()
        out[("hdx lbn_admin3", "staging")] = {"rows": cad[0], "real cadastres": int(cad[1] or 0),
                                             "placeholders (quarantined)": int(cad[0] - (cad[1] or 0)),
                                             "districts referenced": cad[2]}
    except duckdb.CatalogException:
        pass
    return out


def save(profile, run_id, folder=None):
    """Write the profile as JSON for this run and as profile_latest.json. Returns the path."""
    folder = folder or PROCESSED / "profile"
    folder.mkdir(parents=True, exist_ok=True)
    payload = {"run_id": run_id, "written_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
               "sources": {f"{source} | {stage}": facts for (source, stage), facts in profile.items()}}
    text = json.dumps(payload, indent=1, default=str)
    (folder / f"{run_id}.json").write_text(text)
    (folder / "profile_latest.json").write_text(text)
    return folder / f"{run_id}.json"


def report(raw=None):
    """The whole raw profile as Markdown (with the column tables)."""
    raw = raw or RAW
    def section(title, facts, columns):
        counts = pd.DataFrame({"check": list(facts), "result": [str(v) for v in facts.values()]})
        return [title, markdown(counts, max_rows=len(counts)), markdown(columns, max_rows=len(columns))]

    parts = ["# Source profiling",
             f"Written by `python -m src.transform.profile` on "
             f"{datetime.now(timezone.utc):%Y-%m-%d %H:%M} UTC, from the raw files in `data/raw/`, before cleaning."]
    parts += section("## Source 1: Earth Search (Sentinel-2 L2A items)", *profile_earth_search(raw))
    parts += section("## Source 2: Open-Meteo (hourly cloud cover)", *profile_open_meteo(raw))
    parts.append("## Source 3: HDX administrative boundaries")
    for layer, (facts, columns) in profile_hdx(raw).items():
        parts += section(f"### Layer {layer}", facts, columns)
    if WAREHOUSE.exists():
        with duckdb.connect(str(WAREHOUSE), read_only=True) as con:
            parts.append("## After staging")
            for (source, _), facts in staging_profile(con).items():
                counts = pd.DataFrame({"check": list(facts), "result": [str(v) for v in facts.values()]})
                parts += [f"### {source}", markdown(counts, max_rows=len(counts))]
    return "\n\n".join(parts) + "\n"


def main():
    parser = argparse.ArgumentParser(description="Profile the raw sources and the staging tables")
    parser.add_argument("--out", default="profile.md", help="Markdown file to write")
    args = parser.parse_args()
    if not (RAW / HDX_SHP_NAME).exists() or not (RAW / "earth_search").exists():
        raise SystemExit("No raw files yet: run `python run_pipeline.py` first")
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report(), encoding="utf-8")
    print(f"profile written to {out}")


if __name__ == "__main__":
    main()
