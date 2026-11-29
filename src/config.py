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
OVERLAP_DAYS = 2                      # re-read the last two days of the catalogue on every run
MAX_PAGES = 1000                      # safety stop: a paging loop that never ends must not run forever (Week 3)

# Observation window of the analysis (UTC acquisition dates, both ends included).
# Fixed, so the answer does not move when the date changes: 19 May to 20 November 2026 = 186 calendar days,
# the six months before the project date (not exactly six calendar months). Extraction can read later items
# (the daily run keeps them in staging), but the star schema and every result use only this window.
OBSERVATION_START = os.environ.get("CLEAR_SKY_START", "2026-05-19")
OBSERVATION_END = os.environ.get("CLEAR_SKY_END", "2026-11-20")

# Source 2: Open-Meteo Historical Forecast API
OPEN_METEO_URL = "https://historical-forecast-api.open-meteo.com/v1/forecast"

# Source 3: HDX administrative boundaries of Lebanon (COD-AB)
HDX_PACKAGE_URL = "https://data.humdata.org/api/3/action/package_show"
HDX_DATASET_ID = "cod-ab-lbn"
HDX_SHP_NAME = "lbn_admin_boundaries.shp.zip"
HDX_COUNT_LAYER = "lbn_admin3"        # the manifest counts the polygons of this layer (the grain of stg_cadastres)

# Business rules (approved proposal)
# Approved rule: an IMAGE covers a district if its footprint overlaps at least 50 % of the district's area;
# it is usable if it covers the district and its cloud cover is at most 20 %. A district-day counts once
# (usable if at least one of that day's images is usable). Both limits are inclusive.
MIN_COVERAGE = 0.50
MAX_CLOUD = 20.0
CLOUD_CHOICES = (10, 20, 30, 50)      # cloud limits on the dashboard; 20 % is the approved rule, the others exploratory
MIN_OVERLAP = 0.001                   # smaller overlaps (border slivers, < 0.1 % of the district) are ignored
MAX_NODATA = 95.0                     # an item that is 95 % or more empty is not an image of anything
PLATFORMS = ("sentinel-2a", "sentinel-2b", "sentinel-2c")    # accepted values of `platform`
WEATHER_POINT_MAX_KM = 25.0           # Open-Meteo answers with the nearest grid cell; farther means a wrong location

# Expected values used by the data tests
N_DISTRICTS = 26
N_GOVERNORATES = 8
LEBANON_AREA_KM2 = 10_452             # official area of Lebanon
AREA_TOLERANCE = 0.05                 # the 26 districts must be within 5 % of it

# Honest User-Agent sent with every request
USER_AGENT = "ClearSkyLebanon/0.1 (LAU DSC course project; elissa.sbeity@lau.edu.lb, sara.elhabhab@lau.edu.lb)"
