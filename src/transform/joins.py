"""The two joins and the business rules.

Join 1 (spatial): Sentinel-2 items x districts, in metres (UTM 36N).
    item_coverage = area(item footprint ∩ district) / area(district)

    Approved rule (used for every result): an image covers a district if item_coverage >= 50 %; it is usable
    if it covers the district and its eo:cloud_cover <= 20 %. A district-day (district, UTC acquisition date)
    counts once: it is usable if at least one of that day's images is usable, whatever the tile, the _0/_1
    split or the satellite. The representative row of the day is the covering image with the lowest cloud
    cover (or, if none covers, the image with the largest coverage).

    Alternative kept for comparison only (columns *_union, not the approved rule): all items of the day together.
        day_coverage_union = area(union of the day's footprints ∩ district) / area(district)
        day_cloud_union    = the day's cloud cover over the covered part of the district, each km2 counted once:
                       the covered area is cut into regions by the footprint edges, each region takes the
                       mean eo:cloud_cover of the items that cover it, and regions are weighted by area.
                       (Weighting each item by its own covered area would count the overlap strips of
                       neighbouring tiles, and repeated versions of a tile, twice.)
                       eo:cloud_cover is a value for the whole tile, so this is an estimate for the district.
        is_usable_day_union = day_coverage_union >= 50 % and day_cloud_union <= 20 %
    In both, eo:cloud_cover is a scene (tile) value, not a measurement over the district, and a footprint is the
    outline of the item, not an exact map of valid pixels.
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


def covers(item_coverage):
    """Approved rule: an image covers a district if it overlaps at least 50 % of its area (50 % counts)."""
    return item_coverage >= MIN_COVERAGE


def usable(item_coverage, cloud_cover, cloud_limit=MAX_CLOUD):
    """Approved rule: usable = covers the district and cloud cover at most the limit (20 % counts)."""
    return covers(item_coverage) and cloud_cover <= cloud_limit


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


def district_days(items, districts, metrics=None):
    """Join 1. One row per (item, district) that overlap, with the day-level rule columns.

    metrics: a dict that receives the row reconciliation of the join (see check_join1).
    """
    metrics = {} if metrics is None else metrics
    geo = items_to_geo(items)
    dist = districts[["adm2_pcode", "geometry"]].to_crs(CRS_METRIC).copy()
    dist["district_area"] = dist.geometry.area
    pairs = gpd.sjoin(geo, dist, how="inner", predicate="intersects")
    metrics.update({"items_in": len(geo), "districts_in": len(dist), "candidate_pairs": len(pairs)})
    if pairs.empty:
        metrics.update({"pairs_slivers": 0, "pairs_kept": 0, "items_matched": 0, "items_no_district": len(geo),
                        "rows_out": 0, "duplicate_keys": 0, "images_out": 0, "districts_out": 0,
                        "district_days": 0, "representative_rows": 0})
        log.info("Join 1 row counts: %d items x %d districts -> 0 rows (no item touches a district)",
                 len(geo), len(dist))
        return pd.DataFrame(columns=FACT_COLUMNS)

    district_geom = dist.set_index("adm2_pcode").geometry
    pairs["piece"] = [g.intersection(district_geom[code]) for g, code in zip(pairs.geometry, pairs["adm2_pcode"])]
    pairs["piece_area"] = gpd.GeoSeries(pairs["piece"], crs=CRS_METRIC).area
    pairs["item_coverage"] = (pairs["piece_area"] / pairs["district_area"]).clip(upper=1.0)
    # a footprint that only grazes the border (< 0.1 % of the district, e.g. reprojection slivers) is not an overlap
    n_pairs = len(pairs)
    pairs = pairs[pairs["item_coverage"] >= MIN_OVERLAP].copy()
    pairs["acq_date"] = pairs["acquired"].dt.tz_convert("UTC").dt.date
    n_matched = pairs["id"].nunique()

    rows = []
    for (code, day), g in pairs.groupby(["adm2_pcode", "acq_date"], sort=False):
        # approved rule: each image on its own. It covers the district if it overlaps >= 50 % of its area;
        # the district-day is usable if at least one covering image has cloud cover <= 20 %.
        covering = g[g["item_coverage"].map(covers)]
        if len(covering):
            # representative = the covering image with the lowest cloud cover (then the largest coverage, then id):
            # usable at a cloud limit L exactly when its cloud cover is <= L
            rep = covering.sort_values(["cloud_cover", "item_coverage", "id"], ascending=[True, False, True]).index[0]
        else:
            rep = g.sort_values(["item_coverage", "cloud_cover", "id"], ascending=[False, True, True]).index[0]
        day_coverage = float(g["item_coverage"].max())          # largest single-image coverage that day
        day_cloud = float(g.loc[rep, "cloud_cover"])
        is_covered = bool(len(covering))
        # alternative (not the approved rule, kept for comparison): all of the day's footprints together
        union_coverage = min(unary_union(list(g["piece"])).area / g["district_area"].iloc[0], 1.0)
        union_cloud, _ = day_cloud_cover(list(g["piece"]), list(g["cloud_cover"]))
        for idx, r in g.iterrows():
            rows.append({
                "image_key": r["id"], "district_key": code, "acq_date": day, "acquired": r["acquired"],
                "item_coverage": r["item_coverage"], "day_coverage": day_coverage, "day_cloud": day_cloud,
                "n_items_day": len(g), "is_day_representative": idx == rep,
                "is_covered_day": is_covered,
                "is_usable_day": bool(is_covered and usable(g.loc[rep, "item_coverage"], day_cloud)),
                "day_coverage_union": union_coverage, "day_cloud_union": union_cloud,
                "is_usable_day_union": bool(union_coverage >= MIN_COVERAGE and union_cloud <= MAX_CLOUD),
            })
    fact = pd.DataFrame(rows, columns=FACT_COLUMNS)
    fact["acq_date"] = pd.to_datetime(fact["acq_date"])
    metrics.update({
        "pairs_slivers": n_pairs - len(pairs), "pairs_kept": len(pairs), "items_matched": n_matched,
        "items_no_district": len(geo) - n_matched, "rows_out": len(fact),
        "duplicate_keys": int(fact.duplicated(["image_key", "district_key"]).sum()),
        "images_out": fact["image_key"].nunique(), "districts_out": fact["district_key"].nunique(),
        "district_days": len(fact.drop_duplicates(["district_key", "acq_date"])),
        "representative_rows": int(fact["is_day_representative"].sum()),
    })
    log.info("Join 1 row counts: %d items x %d districts -> %d intersecting pairs - %d border slivers "
             "(< %.1f %% of the district) = %d rows; %d items matched, %d touch no district; %d district-days",
             len(geo), len(dist), n_pairs, n_pairs - len(pairs), MIN_OVERLAP * 100, len(fact),
             n_matched, len(geo) - n_matched, metrics["district_days"])
    return fact


FACT_COLUMNS = ["image_key", "district_key", "acq_date", "acquired", "item_coverage", "day_coverage",
                "day_cloud", "n_items_day", "is_day_representative", "is_covered_day", "is_usable_day",
                "day_coverage_union", "day_cloud_union", "is_usable_day_union"]


def nearest_hour(times):
    """Round UTC times to the nearest hour: 08:29:59 -> 08:00; an exact half hour goes up (08:30:00 -> 09:00);
    23:45 -> 00:00 of the next day (the weather row of the next date)."""
    return (times.dt.tz_convert("UTC") + pd.Timedelta(minutes=30)).dt.floor("h")


def attach_weather(fact, link, weather, metrics=None):
    """Join 2. Add the governorate's model cloud cover at the nearest UTC hour (left join, same rows).

    metrics: a dict that receives the row reconciliation of the join (see check_join2).
    """
    metrics = {} if metrics is None else metrics
    # validate: stop if a key repeats on the right side (a repeated key would multiply the fact rows)
    out = fact.merge(link[["adm2_pcode", "adm1_pcode"]], left_on="district_key", right_on="adm2_pcode", how="left",
                     validate="many_to_one")
    out["weather_hour_utc"] = nearest_hour(out["acquired"])
    w = weather[["adm1_pcode", "hour_utc", "cloud_cover"]].rename(
        columns={"hour_utc": "weather_hour_utc", "cloud_cover": "weather_cloud"})
    w["weather_hour_utc"] = pd.to_datetime(w["weather_hour_utc"], utc=True)
    duplicate_keys = int(w.duplicated(["adm1_pcode", "weather_hour_utc"]).sum())
    out = out.merge(w, on=["adm1_pcode", "weather_hour_utc"], how="left", validate="many_to_one")
    matched = int(out["weather_cloud"].notna().sum())
    metrics.update({"rows_in": len(fact), "weather_rows": len(w), "duplicate_weather_keys": duplicate_keys,
                    "expected": "many_to_one (each fact row finds at most one governorate-hour)",
                    "matched": matched, "unmatched": len(out) - matched, "rows_out": len(out),
                    "rows_lost": max(len(fact) - len(out), 0), "rows_added": max(len(out) - len(fact), 0),
                    "governorate_link_missing": int(out["adm1_pcode"].isna().sum())})
    log.info("Join 2 row counts: %d rows before -> %d rows after; %d with a weather value, %d without",
             len(fact), len(out), matched, len(out) - matched)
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
