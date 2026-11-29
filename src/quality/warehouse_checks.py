"""Data tests that run on the loaded warehouse itself (SQL), before the load is committed.

The star schema is built inside a transaction: if one of these 'stop' tests fails, the transaction is rolled
back and the warehouse keeps its previous, correct tables.
"""
from src.config import N_DISTRICTS

# name -> SQL that counts the violations (0 = the test passes)
VIOLATIONS = {
    "relationships: every fact row has a district": """
        SELECT count(*) FROM fact_image_district f LEFT JOIN dim_district d USING (district_key)
        WHERE d.district_key IS NULL""",
    "relationships: every fact row has an image": """
        SELECT count(*) FROM fact_image_district f LEFT JOIN dim_image i USING (image_key)
        WHERE i.image_key IS NULL""",
    "relationships: every fact row has a date": """
        SELECT count(*) FROM fact_image_district f LEFT JOIN dim_date d USING (date_key)
        WHERE d.date_key IS NULL""",
    "grain: one fact row per image and district": """
        SELECT count(*) - count(DISTINCT (image_key, district_key)) FROM fact_image_district""",
    "one representative row per district and date": """
        SELECT count(*) FROM (SELECT district_key, date_key, sum(is_day_representative::INT) AS n
                              FROM fact_image_district GROUP BY ALL) WHERE n <> 1""",
    "dimension keys are unique": """
        SELECT (SELECT count(*) - count(DISTINCT district_key) FROM dim_district)
             + (SELECT count(*) - count(DISTINCT image_key) FROM dim_image)
             + (SELECT count(*) - count(DISTINCT date_key) FROM dim_date)""",
    "no negative catalogue delay": "SELECT count(*) FROM dim_image WHERE delay_h < 0",
    "date dimension is a complete calendar": """
        SELECT (SELECT max(date) - min(date) + 1 FROM dim_date) - (SELECT count(*) FROM dim_date)""",
    "date dimension spans exactly the observation window": """
        SELECT (SELECT count(*) FROM analysis_window w WHERE (SELECT min(date) FROM dim_date) <> w.first_day
                                                        OR (SELECT max(date) FROM dim_date) <> w.last_day)""",
    "a usable district-day is a covered one": """
        SELECT count(*) FROM fact_image_district WHERE is_usable_day AND NOT is_covered_day""",
    "weather cloud cover in the fact table between 0 and 100": """
        SELECT count(*) FROM fact_image_district WHERE weather_cloud IS NOT NULL
                                                 AND NOT (weather_cloud BETWEEN 0 AND 100)""",
}


def check_warehouse(con):
    """Return (name, severity, passed, detail) for each test, like the other data tests."""
    results = []
    for name, sql in VIOLATIONS.items():
        n = int(con.execute(sql).fetchone()[0] or 0)
        results.append((name, "stop", n == 0, f"{n} violations"))
    n_fact = con.execute("SELECT count(*) FROM fact_image_district").fetchone()[0]
    n_districts = con.execute("SELECT count(*) FROM dim_district").fetchone()[0]
    results.append(("fact table is not empty", "stop", n_fact > 0, f"{n_fact} rows"))
    results.append(("dim_district has exactly 26 rows", "stop", n_districts == N_DISTRICTS, f"{n_districts} rows"))
    return results
