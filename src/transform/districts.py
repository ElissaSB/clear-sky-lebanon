"""Build the 26 districts once, link each one to its governorate, and compute the weather points.

Why this file exists (instructor's feedback):
- areas must be computed in metres, so everything is reprojected to UTM 36N (EPSG:32636);
- districts (admin 2) and governorates (admin 1) do not nest by code, so the link is built spatially.
"""
import logging

import geopandas as gpd
import pandas as pd
import pyogrio

from src.config import CRS_LONLAT, CRS_METRIC, HDX_SHP_NAME, PROCESSED, RAW

log = logging.getLogger(__name__)


def read_layer(name):
    """Read one layer (e.g. 'lbn_admin3') from the raw HDX zip."""
    return gpd.read_file(f"zip://{RAW / HDX_SHP_NAME}!{name}.shp")


PLACEHOLDER_REASON = "placeholder polygon (code 0, name 'Conflict'), not a cadastre"
CADASTRE_COLUMNS = ["adm3_pcode", "adm3_name", "adm2_pcode", "adm2_name", "adm1_pcode", "adm1_name", "area_sqkm"]


def placeholder_mask(cadastres):
    """True for the placeholder polygons (code '0' or name 'Conflict')."""
    return (cadastres["adm3_pcode"].astype(str) == "0") | (cadastres["adm3_name"] == "Conflict")


def split_placeholders(cadastres):
    """Separate the real cadastres from the placeholder polygons (code '0', name 'Conflict')."""
    is_placeholder = placeholder_mask(cadastres)
    quarantine = cadastres[is_placeholder].copy()
    quarantine["reason"] = PLACEHOLDER_REASON
    return cadastres[~is_placeholder].copy(), quarantine


def read_attributes(name):
    """The attribute table of one layer of the raw HDX zip, without the geometry (fast)."""
    return pyogrio.read_dataframe(f"zip://{RAW / HDX_SHP_NAME}!{name}.shp", read_geometry=False)


def cadastre_table(cadastres):
    """Staging table of source 3: one row per HDX cadastre polygon (same grain as the layer), no geometry.

    Placeholder polygons are flagged (is_valid = False, with the reason), not deleted: they go to the
    quarantine table and the row counts add up (1,627 rows = real cadastres + placeholders).
    """
    flagged = placeholder_mask(cadastres).to_numpy()
    table = pd.DataFrame({col: (cadastres[col].to_numpy() if col in cadastres else None) for col in CADASTRE_COLUMNS})
    table["adm3_pcode"] = table["adm3_pcode"].astype(str)
    table["area_sqkm"] = pd.to_numeric(table["area_sqkm"], errors="coerce")
    table["is_valid"] = ~flagged
    table["reason"] = [PLACEHOLDER_REASON if f else None for f in flagged]
    return table


def build_districts(cadastres):
    """Dissolve the real cadastres into one polygon per district, with its area in km2."""
    districts = (cadastres.to_crs(CRS_METRIC)
                 .dissolve(by=["adm2_pcode", "adm2_name"], as_index=False)[["adm2_pcode", "adm2_name", "geometry"]])
    districts["area_km2"] = districts.geometry.area / 1e6
    return districts


def link_to_governorates(districts, governorates):
    """Give each district the governorate that contains most of its area (spatial, not by code)."""
    gov = governorates.to_crs(CRS_METRIC)[["adm1_pcode", "adm1_name", "geometry"]]
    pieces = gpd.overlay(districts[["adm2_pcode", "adm2_name", "geometry"]], gov, how="intersection")
    pieces["overlap_km2"] = pieces.geometry.area / 1e6
    best = pieces.sort_values("overlap_km2").groupby("adm2_pcode").tail(1)     # largest overlap wins
    link = best[["adm2_pcode", "adm2_name", "adm1_pcode", "adm1_name", "overlap_km2"]].merge(
        districts[["adm2_pcode", "area_km2"]], on="adm2_pcode")
    link["share_in_governorate"] = link["overlap_km2"] / link["area_km2"]
    return link.drop(columns="overlap_km2").sort_values("adm2_pcode").reset_index(drop=True)


def governorate_points(governorates):
    """One weather point per governorate: a point inside it (centroid if it falls inside), in lon/lat."""
    gov = governorates.to_crs(CRS_METRIC)
    points = gov.geometry.representative_point().to_crs(CRS_LONLAT)
    return gov.assign(lat=points.y.round(4), lon=points.x.round(4))[["adm1_pcode", "adm1_name", "lat", "lon"]]


def run():
    """Build and save the three boundary tables used by the rest of the pipeline."""
    cadastres, quarantine = split_placeholders(read_layer("lbn_admin3"))
    districts = build_districts(cadastres)
    governorates = read_layer("lbn_admin1")
    link = link_to_governorates(districts, governorates)
    points = governorate_points(governorates)

    PROCESSED.mkdir(parents=True, exist_ok=True)
    districts.to_parquet(PROCESSED / "districts.parquet")
    # light copy for the dashboard map (simplified to 100 m, in lon/lat as maps expect)
    districts.assign(geometry=districts.geometry.simplify(100)).to_crs(CRS_LONLAT).to_file(
        PROCESSED / "districts.geojson", driver="GeoJSON")
    link.to_csv(PROCESSED / "district_governorate.csv", index=False)
    points.to_csv(PROCESSED / "governorate_points.csv", index=False)
    quarantine.drop(columns="geometry").to_csv(PROCESSED / "quarantine_cadastres.csv", index=False)
    log.info("%d cadastres -> %d districts; %d placeholders quarantined; %d governorate points",
             len(cadastres), len(districts), len(quarantine), len(points))
    return districts, link, points, quarantine


def load_or_build():
    """Build the district tables once; later runs read the saved tables (rebuilt if the HDX zip is newer).

    Returns (districts, link, points, placeholders); placeholders is None when the tables were only read.
    """
    saved = PROCESSED / "districts.parquet"
    zip_path = RAW / HDX_SHP_NAME
    if saved.exists() and saved.stat().st_mtime >= zip_path.stat().st_mtime:
        log.info("district tables already built: reading %s", saved.name)
        return (gpd.read_parquet(saved), pd.read_csv(PROCESSED / "district_governorate.csv"),
                pd.read_csv(PROCESSED / "governorate_points.csv"), None)
    return run()
