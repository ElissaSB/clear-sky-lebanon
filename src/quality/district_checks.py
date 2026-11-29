"""Data tests for the district table. Each test returns (name, severity, passed, detail).

Severities: 'stop' = the pipeline must not continue; 'warn' = report and continue.
"""
from src.config import AREA_TOLERANCE, LEBANON_AREA_KM2, N_DISTRICTS, N_GOVERNORATES


def check_districts(districts, link, official_admin2):
    """Run the district tests. official_admin2 is the official 26-district layer, used as a reference."""
    results = []
    total = districts["area_km2"].sum()

    results.append(("exactly 26 districts", "stop", len(districts) == N_DISTRICTS, f"{len(districts)} districts"))
    results.append(("district codes unique", "stop", districts["adm2_pcode"].is_unique, ""))
    invalid = int((~districts.geometry.is_valid | districts.geometry.is_empty).sum())
    results.append(("every district polygon is valid and not empty", "stop", invalid == 0, f"{invalid} invalid"))
    # compare the EPSG code, not the text: a CRS read back from parquet prints as PROJ JSON
    epsg = districts.crs.to_epsg() if districts.crs is not None else None
    results.append(("district areas computed in metres (EPSG:32636)", "stop",
                    epsg == 32636, f"EPSG:{epsg}"))
    results.append(("total area close to Lebanon", "stop",
                    abs(total - LEBANON_AREA_KM2) / LEBANON_AREA_KM2 <= AREA_TOLERANCE,
                    f"{total:,.0f} km2 vs {LEBANON_AREA_KM2:,} km2"))
    same_codes = set(districts["adm2_pcode"]) == set(official_admin2["adm2_pcode"])
    results.append(("same districts as official admin2 layer", "stop", same_codes, ""))
    results.append(("every district linked to one governorate", "stop",
                    link["adm2_pcode"].is_unique and set(link["adm2_pcode"]) == set(districts["adm2_pcode"]),
                    f"{len(link)} links"))
    results.append(("8 governorates used", "warn", link["adm1_pcode"].nunique() == N_GOVERNORATES,
                    f"{link['adm1_pcode'].nunique()} governorates"))
    results.append(("each district mostly inside its governorate", "warn",
                    bool((link["share_in_governorate"] >= 0.9).all()),
                    f"lowest share {link['share_in_governorate'].min():.2f}"))
    return results


def check_cadastres(cadastres, districts):
    """Tests on the staging table of the cadastres (source 3)."""
    valid = cadastres[cadastres["is_valid"]]
    n_placeholders = int((~cadastres["is_valid"]).sum())
    return [
        ("every real cadastre has a district code", "stop", bool(valid["adm2_pcode"].notna().all()),
         f"{int(valid['adm2_pcode'].isna().sum())} without"),
        ("relationships: every real cadastre belongs to one of the 26 districts", "stop",
         set(valid["adm2_pcode"]) <= set(districts["adm2_pcode"]) and len(districts) == N_DISTRICTS, ""),
        ("real cadastre codes unique", "warn", bool(valid["adm3_pcode"].is_unique), ""),
        ("placeholder polygons (code 0 / 'Conflict') set aside in quarantine", "info", True,
         f"{n_placeholders} of {len(cadastres)} rows"),
    ]


def report(results):
    """Log the results and stop the pipeline if a 'stop' test failed."""
    from src.quality.checks import report as log_report
    log_report(results, "districts")
