"""The two joins and the business rules.

Join 1 (spatial): Sentinel-2 items x districts, in metres (UTM 36N).
    item_coverage = area(item footprint ∩ district) / area(district)
    For each district and acquisition date (all items of that day together, whatever the tile,
    the _0/_1 split or the satellite):
        day_coverage = area(union of the day's footprints ∩ district) / area(district)
        day_cloud    = the day's cloud cover over the covered part of the district, each km2 counted once:
                       the covered area is cut into regions by the footprint edges, each region takes the
                       mean eo:cloud_cover of the items that cover it, and regions are weighted by area.
                       (Weighting each item by its own covered area would count the overlap strips of
                       neighbouring tiles, and repeated versions of a tile, twice.)
                       eo:cloud_cover is a value for the whole tile, so this is an estimate for the district.
        usable day   = day_coverage >= 50 % and day_cloud <= 20 %
    One item per district and date is marked as the representative one, so every count is
    "once per district and acquisition date".
    Items with s2:nodata_pixel_percentage >= 95 are almost empty and are left out.

Join 2 (time): district -> governorate (spatial link table) -> Open-Meteo cloud cover of that
    governorate at the nearest UTC hour to the acquisition time.
"""
import logging

import geopandas as gpd
import pandas as pd
import shapely
from shapely import wkt
from shapely.ops import polygonize, unary_union

from src.config import CRS_LONLAT, CRS_METRIC, MAX_CLOUD, MAX_NODATA, MIN_COVERAGE, MIN_OVERLAP

log = logging.getLogger(__name__)


def items_to_geo(items):
    """Staging items (footprint as WKT, lon/lat) -> GeoDataFrame in metres."""
    geo = gpd.GeoDataFrame(items.copy(), geometry=items["footprint_wkt"].map(wkt.loads), crs=CRS_LONLAT)
    return geo.to_crs(CRS_METRIC)


def split_nodata(items):
    """Return (kept, left_out): items that are 95 % or more empty are not images of anything."""
    empty = items["nodata_pct"] >= MAX_NODATA
    return items[~empty].copy(), items[empty].copy()


def polygons_only(geom):
    """The polygon parts of a geometry (an intersection can also return lines or points)."""
    parts = [g for g in shapely.get_parts(shapely.make_valid(geom)) if g.geom_type in ("Polygon", "MultiPolygon")]
    return unary_union(parts) if parts else shapely.Polygon()


def day_cloud_cover(pieces, clouds):
    """Area-weighted cloud cover of one district-day, counting every part of the district once.

    pieces: the parts of the district covered by each item (metres); clouds: each item's eo:cloud_cover.
    Returns (cloud, overlap_km2): overlap_km2 is the area covered by more than one item.
    """
    pieces = [polygons_only(p) for p in pieces]
    if len(pieces) == 1:
        return float(clouds[0]), 0.0
    union = unary_union(pieces)
    overlap_km2 = max(sum(p.area for p in pieces) - union.area, 0.0) / 1e6
    weighted, total = 0.0, 0.0
    for region in polygonize(unary_union([p.boundary for p in pieces])):
        point = region.representative_point()
        covering = [c for p, c in zip(pieces, clouds) if p.covers(point)]
        if covering:                          # regions inside a hole of the union are not covered
            weighted += region.area * sum(covering) / len(covering)
            total += region.area
    if total == 0:                            # degenerate geometry: fall back to the plain mean
        return float(sum(clouds) / len(clouds)), overlap_km2
    return weighted / total, overlap_km2


def district_days(items, districts):
    """Join 1. One row per (item, district) that overlap, with the day-level rule columns."""
    geo = items_to_geo(items)
    dist = districts[["adm2_pcode", "geometry"]].to_crs(CRS_METRIC).copy()
    dist["district_area"] = dist.geometry.area
    pairs = gpd.sjoin(geo, dist, how="inner", predicate="intersects")
    if pairs.empty:
        log.info("Join 1 row counts: %d items x %d districts -> 0 rows (no item touches a district)",
                 len(geo), len(dist))
        return pd.DataFrame(columns=FACT_COLUMNS)

    district_geom = dist.set_index("adm2_pcode").geometry
    pairs["piece"] = [g.intersection(district_geom[code]) for g, code in zip(pairs.geometry, pairs["adm2_pcode"])]
    pairs["piece_area"] = gpd.GeoSeries(pairs["piece"], crs=CRS_METRIC).area
    pairs["item_coverage"] = pairs["piece_area"] / pairs["district_area"]
    # a footprint that only grazes the border (< 0.1 % of the district, e.g. reprojection slivers) is not an overlap
    n_pairs = len(pairs)
    pairs = pairs[pairs["item_coverage"] >= MIN_OVERLAP].copy()
    # row counts before and after the join, every time: nothing disappears without being counted
    n_matched = pairs["id"].nunique()
    log.info("Join 1 row counts: %d items x %d districts -> %d intersecting pairs - %d border slivers "
             "(< %.1f %% of the district) = %d rows; %d items matched, %d touch no district",
             len(geo), len(dist), n_pairs, n_pairs - len(pairs), MIN_OVERLAP * 100, len(pairs),
             n_matched, len(geo) - n_matched)
    pairs["acq_date"] = pairs["acquired"].dt.tz_convert("UTC").dt.date

    rows = []
    for (code, day), g in pairs.groupby(["adm2_pcode", "acq_date"], sort=False):
        union_area = unary_union(list(g["piece"])).area
        day_coverage = min(union_area / g["district_area"].iloc[0], 1.0)
        day_cloud, _ = day_cloud_cover(list(g["piece"]), list(g["cloud_cover"]))
        best = g.sort_values(["item_coverage", "id"], ascending=[False, True]).index[0]
        for idx, r in g.iterrows():
            rows.append({
                "image_key": r["id"], "district_key": code, "acq_date": day, "acquired": r["acquired"],
                "item_coverage": r["item_coverage"], "day_coverage": day_coverage, "day_cloud": day_cloud,
                "n_items_day": len(g), "is_day_representative": idx == best,
                "is_usable_day": bool(day_coverage >= MIN_COVERAGE and day_cloud <= MAX_CLOUD),
            })
    fact = pd.DataFrame(rows)
    fact["acq_date"] = pd.to_datetime(fact["acq_date"])
    return fact


FACT_COLUMNS = ["image_key", "district_key", "acq_date", "acquired", "item_coverage", "day_coverage",
                "day_cloud", "n_items_day", "is_day_representative", "is_usable_day"]


def nearest_hour(times):
    """Round UTC times to the nearest hour: 08:29:59 -> 08:00, 08:30:00 -> 09:00."""
    return (times.dt.tz_convert("UTC") + pd.Timedelta(minutes=30)).dt.floor("h")


def attach_weather(fact, link, weather):
    """Join 2. Add the governorate's model cloud cover at the nearest UTC hour (left join, same rows)."""
    # validate: stop if a key repeats on the right side (a repeated key would multiply the fact rows)
    out = fact.merge(link[["adm2_pcode", "adm1_pcode"]], left_on="district_key", right_on="adm2_pcode", how="left",
                     validate="many_to_one")
    out["weather_hour_utc"] = nearest_hour(out["acquired"])
    w = weather[["adm1_pcode", "hour_utc", "cloud_cover"]].rename(
        columns={"hour_utc": "weather_hour_utc", "cloud_cover": "weather_cloud"})
    w["weather_hour_utc"] = pd.to_datetime(w["weather_hour_utc"], utc=True)
    out = out.merge(w, on=["adm1_pcode", "weather_hour_utc"], how="left", validate="many_to_one")
    log.info("Join 2 row counts: %d rows before -> %d rows after; %d with a weather value", len(fact), len(out),
             int(out["weather_cloud"].notna().sum()))
    return out.drop(columns=["adm2_pcode"])


def image_table(items):
    """Rows of dim_image: one per item, with the two delays in hours."""
    images = items.copy()
    images["delay_h"] = (images["created"] - images["acquired"]).dt.total_seconds() / 3600
    images["processing_h"] = (images["generation_time"] - images["acquired"]).dt.total_seconds() / 3600
    return images


def weather_hours_needed(items, link):
    """The (governorate, UTC hour) pairs the weather table must contain for these items."""
    return pd.DataFrame({"hour_utc": nearest_hour(items["acquired"])}).drop_duplicates().merge(
        pd.DataFrame({"adm1_pcode": sorted(link["adm1_pcode"].unique())}), how="cross")
