"""Source 3: Lebanon administrative boundaries from HDX (a zipped shapefile)."""
import logging

import pyogrio
import pyogrio.errors

from src.config import HDX_COUNT_LAYER, HDX_DATASET_ID, HDX_PACKAGE_URL, HDX_SHP_NAME, RAW
from src.extract import manifest
from src.web import make_session, pause

log = logging.getLogger(__name__)


METADATA_FILE = "hdx_package.json"


def find_download_url(session, run_id=None):
    """Ask the HDX API for the dataset, keep its answer (the source metadata) and return the shapefile link."""
    r = session.get(HDX_PACKAGE_URL, params={"id": HDX_DATASET_ID}, timeout=60)
    r.raise_for_status()
    RAW.mkdir(parents=True, exist_ok=True)
    meta_path = RAW / METADATA_FILE
    meta_path.write_bytes(r.content)                    # dataset metadata, untouched
    resources = r.json()["result"]["resources"]
    manifest.record("hdx", getattr(r, "url", HDX_PACKAGE_URL), meta_path, len(resources), run_id,
                    params={"id": HDX_DATASET_ID}, status=getattr(r, "status_code", None))
    for resource in resources:
        if resource.get("name") == HDX_SHP_NAME:
            return resource.get("download_url") or resource["url"]
    raise RuntimeError(f"{HDX_SHP_NAME} not found in HDX dataset {HDX_DATASET_ID}")


def count_records(path):
    """Number of polygons in the cadastre layer of the zip (read without unpacking or changing the file)."""
    return int(pyogrio.read_info(f"zip://{path}!{HDX_COUNT_LAYER}.shp")["features"])


def count_layers(path):
    """Polygons per administrative layer of the zip: one downloaded archive holds several tables."""
    counts = {}
    for level in (1, 2, 3):
        try:
            counts[f"lbn_admin{level}"] = int(pyogrio.read_info(f"zip://{path}!lbn_admin{level}.shp")["features"])
        except pyogrio.errors.DataSourceError:          # layer not in this archive
            counts[f"lbn_admin{level}"] = None
    return counts


def download(run_id=None):
    """Save the zip untouched in data/raw/ (only once: the boundaries change rarely)."""
    path = RAW / HDX_SHP_NAME
    if path.exists():
        log.info("HDX boundaries already downloaded: %s", path.name)
        return path
    session = make_session()
    url = find_download_url(session, run_id)
    pause()
    r = session.get(url, timeout=300)
    r.raise_for_status()
    RAW.mkdir(parents=True, exist_ok=True)
    path.write_bytes(r.content)
    n_records = count_records(path)
    manifest.record("hdx", url, path, n_records=n_records, run_id=run_id, status=getattr(r, "status_code", None),
                    layers=count_layers(path))
    log.info("HDX boundaries saved: %s (%.1f MB, %d polygons in %s)", path.name, len(r.content) / 1e6,
             n_records, HDX_COUNT_LAYER)
    return path
