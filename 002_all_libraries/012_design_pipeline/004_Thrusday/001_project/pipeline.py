
import json
import math
import re
import logging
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
    format="%(levelname)s: %(message)s"
)

# 2. DISCOVER FILES
def discover_files():
    return sorted(INPUT.glob("fire_events_*.json"))


# 3. READ FILES
def read_records(files):
    records = []

    for path in files:
        with path.open(encoding="utf-8") as file:
            data = json.load(file)

        if not isinstance(data, list):
            logging.warning("Invalid file structure: %s", path.name)
            continue

        records.extend(data)

    return records


# 4. VALIDATE EVENTS
def validate(record):
    required = [
        "event_id", "zone_id", "timestamp",
        "temperature_c", "smoke_level",
        "wind_speed", "humidity", "fire_status"
    ]

    if not all(key in record for key in required):
        return False

    if not re.fullmatch(r"FIRE\d{3,}", str(record["event_id"])):
        return False

    if not re.fullmatch(r"ZONE\d{2,}", str(record["zone_id"])):
        return False

    try:
        datetime.fromisoformat(record["timestamp"])
    except (ValueError, TypeError):
        return False

    for key in ["temperature_c", "smoke_level",
                "wind_speed", "humidity"]:

        value = record[key]

        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False

        if not math.isfinite(value):
            return False

    return (
        -50 <= record["temperature_c"] <= 150
        and 0 <= record["smoke_level"] <= 100
        and 0 <= record["wind_speed"] <= 150
        and 0 <= record["humidity"] <= 100
        and record["fire_status"] in {"active", "inactive"}
    )


# 5. SIMULATED RISK CLASSIFICATION
def classify(record):
    score = 0

    if record["temperature_c"] >= 60:
        score += 40

    if record["smoke_level"] >= 50:
        score += 30

    if record["humidity"] <= 30:
        score += 20

    if record["fire_status"] == "active":
        score += 10

    if score >= 70:
        return score, "HIGH"

    if score >= 40:
        return score, "MEDIUM"

    return score, "LOW"


# 6. TRANSFORM AND DEDUPLICATE
def process(records):
    results = []
    rejected = []
    seen = set()

    for record in records:

        if not validate(record):
            rejected.append({
                "record": record,
                "reason": "Invalid event"
            })
            continue

        event_id = record["event_id"]

        if event_id in seen:
            rejected.append({
                "record": record,
                "reason": "Duplicate event"
            })
            continue

        seen.add(event_id)

        score, risk = classify(record)

        results.append({
            **record,
            "zone_id": record["zone_id"].upper(),
            "risk_score": score,
            "risk_level": risk
        })

    return results, rejected


# 7. ZONE ANALYTICS
def aggregate(records):
    groups = defaultdict(list)

    for record in records:
        groups[record["zone_id"]].append(record)

    report = {}

    for zone, rows in groups.items():
        report[zone] = {
            "event_count": len(rows),
            "high_risk_events": sum(
                r["risk_level"] == "HIGH" for r in rows
            ),
            "average_temperature": round(
                sum(r["temperature_c"] for r in rows) / len(rows), 2
            ),
            "risk_distribution": dict(
                Counter(r["risk_level"] for r in rows)
            )
        }

    return report


# 8. SAVE JSON
def save_json(filename, data):
    path = OUTPUT / filename

    with path.open("w", encoding="utf-8") as file:
        json.dump(data, file, indent=4)


# 9. SAVE DATABASE
def save_database(records):
    with sqlite3.connect(OUTPUT / "fire.db") as connection:

        connection.execute("""
            CREATE TABLE IF NOT EXISTS fire_events (
                event_id TEXT PRIMARY KEY,
                zone_id TEXT,
                timestamp TEXT,
                temperature_c REAL,
                smoke_level REAL,
                risk_score INTEGER,
                risk_level TEXT
            )
        """)

        connection.executemany("""
            INSERT OR REPLACE INTO fire_events
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, [
            (
                r["event_id"],
                r["zone_id"],
                r["timestamp"],
                r["temperature_c"],
                r["smoke_level"],
                r["risk_score"],
                r["risk_level"]
            )
            for r in records
        ])


# 10. MAIN PIPELINE
def main():
    logging.info("Fire simulator pipeline started")

    files = discover_files()
    records = read_records(files)

    valid, rejected = process(records)

    report = aggregate(valid)

    save_json("fire_events.json", valid)
    save_json("zone_report.json", report)
    save_json("rejected_events.json", rejected)

    save_database(valid)

    logging.info("Files discovered: %s", len(files))
    logging.info("Valid events: %s", len(valid))
    logging.info("Rejected events: %s", len(rejected))
    logging.info("Pipeline completed")


if __name__ == "__main__":
    main()
