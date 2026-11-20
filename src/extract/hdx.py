"""Source 3: Lebanon administrative boundaries from HDX (a zipped shapefile)."""
import logging

from src.config import HDX_DATASET_ID, HDX_PACKAGE_URL, HDX_SHP_NAME, RAW
from src.extract import manifest
from src.web import make_session

log = logging.getLogger(__name__)


def find_download_url(session):
    """Ask the HDX API for the dataset and return the download link of the shapefile zip."""
    r = session.get(HDX_PACKAGE_URL, params={"id": HDX_DATASET_ID}, timeout=60)
    r.raise_for_status()
    for resource in r.json()["result"]["resources"]:
        if resource.get("name") == HDX_SHP_NAME:
            return resource.get("download_url") or resource["url"]
    raise RuntimeError(f"{HDX_SHP_NAME} not found in HDX dataset {HDX_DATASET_ID}")


def download(run_id=None):
    """Save the zip untouched in data/raw/ (only once: the boundaries change rarely)."""
    path = RAW / HDX_SHP_NAME
    if path.exists():
        log.info("HDX boundaries already downloaded: %s", path.name)
        return path
    session = make_session()
    url = find_download_url(session)
    r = session.get(url, timeout=300)
    r.raise_for_status()
    RAW.mkdir(parents=True, exist_ok=True)
    path.write_bytes(r.content)
    manifest.record("hdx", url, path, n_records=None, run_id=run_id)
    log.info("HDX boundaries saved: %s (%.1f MB)", path.name, len(r.content) / 1e6)
    return path
