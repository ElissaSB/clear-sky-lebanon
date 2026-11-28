"""Settings shared by every part of the pipeline: folders, coordinate systems, sources and rules."""
import os
from pathlib import Path

# Folders (created when needed; data/ and logs/ are not committed)
ROOT = Path(__file__).resolve().parents[1]
DATA = Path(os.environ.get("CLEAR_SKY_DATA", ROOT / "data"))   # can be moved (e.g. for the CI test run)
RAW = DATA / "raw"                    # downloads, never modified
PROCESSED = DATA / "processed"        # tables built from the raw files
STATE = DATA / "state"                # the saved watermark
WAREHOUSE = DATA / "clear_sky.duckdb"
LOGS = ROOT / "logs"

# Coordinate systems
CRS_LONLAT = "EPSG:4326"              # longitude / latitude (degrees): what the sources use
CRS_METRIC = "EPSG:32636"             # UTM zone 36N (metres): used for every area and overlap

# Source 1: Earth Search (Sentinel-2 L2A)
EARTH_SEARCH_URL = "https://earth-search.aws.element84.com/v1/search"
COLLECTION = "sentinel-2-l2a"
LEBANON_BBOX = [35.0, 33.0, 36.7, 34.7]
PAGE_SIZE = 100
BACKFILL_MONTHS = 6                   # first run: the last six months
OVERLAP_DAYS = 2                      # re-read the last two days of the catalogue on every run
MAX_PAGES = 1000                      # safety stop: a paging loop that never ends must not run forever (Week 3)

# Source 2: Open-Meteo Historical Forecast API
OPEN_METEO_URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"

# Source 3: HDX administrative boundaries of Lebanon (COD-AB)
HDX_PACKAGE_URL = "https://data.humdata.org/api/3/action/package_show"
HDX_DATASET_ID = "cod-ab-lbn"
HDX_SHP_NAME = "lbn_admin_boundaries.shp.zip"
HDX_COUNT_LAYER = "lbn_admin3"        # the manifest counts the polygons of this layer (the grain of stg_cadastres)

# Business rules (approved proposal)
MIN_COVERAGE = 0.50                   # the images of a day cover at least 50 % of the district's area
MAX_CLOUD = 20.0                      # cloud cover at most 20 %
MIN_OVERLAP = 0.001                   # smaller overlaps (border slivers) are ignored
MAX_NODATA = 95.0                     # an item that is 95 % or more empty is not an image of anything

# Expected values used by the data tests
N_DISTRICTS = 26
N_GOVERNORATES = 8
LEBANON_AREA_KM2 = 10_452             # official area of Lebanon
AREA_TOLERANCE = 0.05                 # the 26 districts must be within 5 % of it

# Honest User-Agent sent with every request
USER_AGENT = "ClearSkyLebanon/0.1 (LAU DSC course project; elissa.sbeity@lau.edu.lb, sara.elhabhab@lau.edu.lb)"
