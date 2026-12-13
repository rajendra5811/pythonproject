
import json
import logging
import math
import re
import sqlite3

from pathlib import Path
from datetime import datetime
from collections import defaultdict, Counter

# 1. CONFIGURATION
BASE = Path(__file__).parent
INPUT = BASE / "input"
OUTPUT = BASE / "output"

OUTPUT.mkdir(exist_ok=True)

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

DB = OUTPUT / "ocean.db"


# 2. READ JSON
def read_json(path):
    with path.open(encoding="utf-8") as file:
        return json.load(file)


# 3. VALIDATE CURRENT OBSERVATIONS
def validate(record):
    required = [
        "record_id", "current_id", "date",
        "water_temp_c", "baseline_temp_c", "speed_mps"
    ]

    if not all(key in record for key in required):
        return False

    if not re.fullmatch(r"OC\d{3,}", record["record_id"]):
        return False

    try:
        datetime.fromisoformat(record["date"])
    except (ValueError, TypeError):
        return False

    for key in ["water_temp_c", "baseline_temp_c", "speed_mps"]:
        value = record[key]

        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False

        if not math.isfinite(value):
            return False

    return record["speed_mps"] >= 0


# 4. CLASSIFY WATER TEMPERATURE
def classify(anomaly):
    if anomaly >= 1:
        return "WARM"
    elif anomaly <= -1:
        return "COLD"
    return "NEUTRAL"


# 5. TRANSFORM AND ENRICH
def process(currents, places):
    lookup = {p["current_id"]: p for p in places}

    results = []
    rejected = []

    seen = set()

    for record in currents:

        if not validate(record):
            rejected.append({
                "record": record,
                "reason": "Invalid observation"
            })
            continue

        if record["record_id"] in seen:
            rejected.append({
                "record": record,
                "reason": "Duplicate record"
            })
            continue

        seen.add(record["record_id"])

        place = lookup.get(record["current_id"])

        if place is None:
            rejected.append({
                "record": record,
                "reason": "Unknown current ID"
            })
            continue

        water_anomaly = (
            record["water_temp_c"] - record["baseline_temp_c"]
        )

        air_anomaly = (
            place["coastal_air_temp_c"] -
            place["baseline_air_temp_c"]
        )

        results.append({
            "record_id": record["record_id"],
            "date": record["date"],
            "current": place["current_name"],
            "current_type": place["current_type"],
            "coastal_place": place["coastal_place"],
            "country": place["country"],
            "water_temp_c": record["water_temp_c"],
            "water_anomaly_c": round(water_anomaly, 2),
            "air_anomaly_c": round(air_anomaly, 2),
            "signal": classify(water_anomaly),
            "speed_mps": record["speed_mps"]
        })

    return results, rejected


# 6. AGGREGATE BY COASTAL PLACE
def aggregate(records):
    groups = defaultdict(list)

    for record in records:
        groups[record["coastal_place"]].append(record)

    report = {}

    for place, rows in groups.items():
        report[place] = {
            "country": rows[0]["country"],
            "observations": len(rows),
            "average_water_anomaly_c": round(
                sum(r["water_anomaly_c"] for r in rows) / len(rows), 2
            ),
            "average_air_anomaly_c": round(
                sum(r["air_anomaly_c"] for r in rows) / len(rows), 2
            ),
            "signals": dict(Counter(
                r["signal"] for r in rows
            ))
        }

    return report


# 7. SAVE JSON OUTPUTS
def save_json(name, data):
    path = OUTPUT / name

    with path.open("w", encoding="utf-8") as file:
        json.dump(data, file, indent=4)


# 8. SAVE SQLITE DATABASE
def save_database(records):
    with sqlite3.connect(DB) as connection:
        connection.execute("""
            CREATE TABLE IF NOT EXISTS ocean_observations (
                record_id TEXT PRIMARY KEY,
                date TEXT,
                current TEXT,
                coastal_place TEXT,
                water_anomaly_c REAL,
                air_anomaly_c REAL,
                signal TEXT
            )
        """)

        connection.executemany("""
            INSERT OR REPLACE INTO ocean_observations
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, [
            (
                r["record_id"],
                r["date"],
                r["current"],
                r["coastal_place"],
                r["water_anomaly_c"],
                r["air_anomaly_c"],
                r["signal"]
            )
            for r in records
        ])


# 9. MAIN PIPELINE
def main():
    logging.info("Ocean pipeline started")

    currents = read_json(INPUT / "currents.json")
    places = read_json(INPUT / "coastal_places.json")

    records, rejected = process(currents, places)

    report = aggregate(records)

    save_json("ocean_observations.json", records)
    save_json("coastal_report.json", report)
    save_json("rejected_records.json", rejected)

    save_database(records)

    logging.info("Valid records: %s", len(records))
    logging.info("Rejected records: %s", len(rejected))
    logging.info("Ocean pipeline completed")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        logging.exception("Ocean pipeline failed")
        raise
