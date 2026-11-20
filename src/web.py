"""One HTTP session for every source: honest User-Agent, retries with backoff, and a pause between calls."""
import time

import requests
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from src.config import USER_AGENT

PAUSE_SECONDS = 1.0     # politeness: at most about one request per second per source


def make_session():
    session = requests.Session()
    session.headers["User-Agent"] = USER_AGENT
    # 429 = too many requests (rate limit), 5xx = temporary server errors; wait 2, 4, 8 ... seconds
    retry = Retry(total=5, backoff_factor=2, status_forcelist=[429, 500, 502, 503, 504],
                  allowed_methods=["GET", "POST"], respect_retry_after_header=True)
    session.mount("https://", HTTPAdapter(max_retries=retry))
    return session


def pause():
    time.sleep(PAUSE_SECONDS)
