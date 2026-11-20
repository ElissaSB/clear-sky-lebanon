"""The manifest: one line per raw file we save (which source, which URL, when, how many records)."""
import hashlib
import json
from datetime import datetime, timezone

from src.config import RAW


def record(source, url, path, n_records, run_id=None):
    """Append one line to data/raw/manifest.jsonl describing a raw file we just saved."""
    content = path.read_bytes()
    line = {
        "run_id": run_id,
        "source": source,
        "url": url,
        "file": str(path.relative_to(RAW)),
        "records": n_records,
        "bytes": len(content),
        "sha256": hashlib.sha256(content).hexdigest(),   # proves the raw file was not changed later
        "saved_utc": datetime.now(timezone.utc).isoformat(timespec="seconds"),
    }
    RAW.mkdir(parents=True, exist_ok=True)
    with open(RAW / "manifest.jsonl", "a") as f:
        f.write(json.dumps(line) + "\n")
    return line
