"""The dashboard loads a warehouse made by the pipeline and every callback answers for every filter value."""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import run_pipeline
from src.extract import earth_search, open_meteo
from tests.conftest import fake_districts, fake_items, write_pages, write_weather

ROOT = Path(__file__).resolve().parents[1]


def test_every_dashboard_callback_works(data_dir, monkeypatch, tmp_path):
    districts, link, points = fake_districts()
    monkeypatch.setattr(run_pipeline, "boundaries", lambda con, run_id: (districts, link, points))
    monkeypatch.setattr(earth_search, "extract", lambda run_id, start=None, end=None: (
        write_pages(data_dir["RAW"], run_id, fake_items()),
        {"items": 7, "pages": 3, "watermark": None, "incremental": False})[1])
    monkeypatch.setattr(open_meteo, "extract", lambda run_id, pts, s, e: write_weather(data_dir["RAW"], run_id))
    run_pipeline.run(start="2026-10-01", end="2026-10-31", run_id="dash")

    shutil.copy(data_dir["WAREHOUSE"], tmp_path / "clear_sky.duckdb")       # the name the dashboard reads
    districts.to_crs("EPSG:4326").to_file(data_dir["PROCESSED"] / "districts.geojson", driver="GeoJSON")
    result = subprocess.run([sys.executable, str(ROOT / "scripts" / "check_dashboard.py")], capture_output=True,
                            text=True, env={**os.environ, "CLEAR_SKY_DATA": str(tmp_path)}, cwd=ROOT)
    assert result.returncode == 0, result.stderr[-2000:]
    assert "OK:" in result.stdout and "cloud limits [10, 20, 30, 50] (default 20 %)" in result.stdout
    assert "numbers equal SQL" in result.stdout
