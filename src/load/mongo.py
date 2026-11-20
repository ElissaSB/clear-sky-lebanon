"""Extension (bonus): the raw Earth Search JSON in MongoDB, and one aggregation pipeline.

    python -m src.load.mongo            # MONGO_URI from .env, default mongodb://localhost:27017

Every Sentinel-2 item saved in data/raw/earth_search/ is stored as it came from the API (one document
per item, _id = item id, so loading twice changes nothing). The aggregation pipeline then counts
usable images per MGRS tile and month: cloud <= 20 %, nodata < 95 %, once per tile and date.
This runs outside the main pipeline and outside CI (it needs a MongoDB server).
"""
import json
import os

from dotenv import load_dotenv
from pymongo import MongoClient, ReplaceOne

from src.config import MAX_CLOUD, MAX_NODATA, RAW

DATABASE, COLLECTION = "clear_sky", "s2_items_raw"

USABLE_PER_TILE_MONTH = [
    {"$match": {"properties.eo:cloud_cover": {"$lte": MAX_CLOUD},
                "properties.s2:nodata_pixel_percentage": {"$lt": MAX_NODATA}}},
    {"$project": {"tile": "$properties.grid:code",
                  "month": {"$substr": ["$properties.datetime", 0, 7]},
                  "date": {"$substr": ["$properties.datetime", 0, 10]}}},
    {"$group": {"_id": {"tile": "$tile", "month": "$month", "date": "$date"}}},        # once per tile and date
    {"$group": {"_id": {"tile": "$_id.tile", "month": "$_id.month"}, "usable_dates": {"$sum": 1}}},
    {"$project": {"_id": 0, "tile": "$_id.tile", "month": "$_id.month", "usable_dates": 1}},
    {"$sort": {"tile": 1, "month": 1}},
]


def raw_documents(raw=RAW):
    """Every item of every saved Earth Search page, untouched, with where it came from."""
    for page in sorted((raw / "earth_search").glob("*/page_*.json")):
        for item in json.loads(page.read_text()).get("features", []):
            yield {**item, "_id": item["id"], "_source_file": str(page.relative_to(raw))}


def load_raw(collection, raw=RAW):
    """Upsert the raw items (replace by _id): idempotent."""
    ops = [ReplaceOne({"_id": doc["_id"]}, doc, upsert=True) for doc in raw_documents(raw)]
    if ops:
        collection.bulk_write(ops, ordered=False)
    return len(ops)


def usable_per_tile_month(collection):
    return list(collection.aggregate(USABLE_PER_TILE_MONTH))


def main():
    load_dotenv()
    client = MongoClient(os.environ.get("MONGO_URI", "mongodb://localhost:27017"), serverSelectionTimeoutMS=10_000)
    collection = client[DATABASE][COLLECTION]
    n = load_raw(collection)
    print(f"{n} raw items upserted; {collection.count_documents({})} documents in {DATABASE}.{COLLECTION}")
    print("\n| tile | month | usable dates |\n|---|---|---|")
    for row in usable_per_tile_month(collection):
        print(f"| {row['tile']} | {row['month']} | {row['usable_dates']} |")


if __name__ == "__main__":
    main()
