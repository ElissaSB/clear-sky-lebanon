"""Unit tests for the district step, on small made-up shapes (no internet needed, so CI can run them)."""
import geopandas as gpd
from shapely.geometry import box

from src.transform.districts import build_districts, link_to_governorates, split_placeholders


def make_cadastres():
    # Two districts: D1 made of two cadastres, D2 of one; plus one placeholder polygon.
    rows = [
        {"adm3_pcode": "1", "adm3_name": "a", "adm2_pcode": "D1", "adm2_name": "One", "geometry": box(35.0, 33.0, 35.1, 33.1)},
        {"adm3_pcode": "2", "adm3_name": "b", "adm2_pcode": "D1", "adm2_name": "One", "geometry": box(35.1, 33.0, 35.2, 33.1)},
        {"adm3_pcode": "3", "adm3_name": "c", "adm2_pcode": "D2", "adm2_name": "Two", "geometry": box(35.2, 33.0, 35.3, 33.1)},
        {"adm3_pcode": "0", "adm3_name": "Conflict", "adm2_pcode": "D2", "adm2_name": "Two", "geometry": box(35.3, 33.0, 35.31, 33.01)},
    ]
    return gpd.GeoDataFrame(rows, crs="EPSG:4326")


def test_placeholders_are_quarantined():
    real, quarantine = split_placeholders(make_cadastres())
    assert len(real) == 3 and len(quarantine) == 1
    assert quarantine["reason"].iloc[0].startswith("placeholder")


def test_dissolve_gives_one_row_per_district_with_area_in_km2():
    real, _ = split_placeholders(make_cadastres())
    districts = build_districts(real)
    assert sorted(districts["adm2_pcode"]) == ["D1", "D2"]
    assert districts.crs.to_epsg() == 32636                      # metres, not degrees
    d1 = districts.set_index("adm2_pcode").loc["D1", "area_km2"]
    d2 = districts.set_index("adm2_pcode").loc["D2", "area_km2"]
    assert 150 < d1 < 220 and abs(d1 / d2 - 2) < 0.02            # 0.2 x 0.1 degree box is about 186 km2


def test_link_uses_largest_overlap_not_codes():
    real, _ = split_placeholders(make_cadastres())
    districts = build_districts(real)
    # Governorate G1 covers D1 entirely; G2 covers D2. Codes are unrelated on purpose.
    governorates = gpd.GeoDataFrame([
        {"adm1_pcode": "G1", "adm1_name": "North", "geometry": box(34.9, 32.9, 35.21, 33.2)},
        {"adm1_pcode": "G2", "adm1_name": "South", "geometry": box(35.21, 32.9, 35.5, 33.2)},
    ], crs="EPSG:4326")
    link = link_to_governorates(districts, governorates).set_index("adm2_pcode")
    assert link.loc["D1", "adm1_pcode"] == "G1"
    assert link.loc["D2", "adm1_pcode"] == "G2"          # D2 touches G1 a little, but most of it is in G2
    assert link.index.is_unique


def test_metre_crs_check_passes_after_parquet_round_trip(tmp_path):
    # The second run reads districts.parquet; its CRS must still pass the metres test.
    from src.quality.district_checks import check_districts
    real, _ = split_placeholders(make_cadastres())
    districts = build_districts(real)
    districts.to_parquet(tmp_path / "districts.parquet")
    back = gpd.read_parquet(tmp_path / "districts.parquet")
    governorates = gpd.GeoDataFrame([
        {"adm1_pcode": "G1", "adm1_name": "North", "geometry": box(34.9, 32.9, 35.5, 33.2)},
    ], crs="EPSG:4326")
    link = link_to_governorates(back, governorates)
    results = {name: passed for name, _, passed, _ in check_districts(back, link, back)}
    assert results["district areas computed in metres (EPSG:32636)"]
