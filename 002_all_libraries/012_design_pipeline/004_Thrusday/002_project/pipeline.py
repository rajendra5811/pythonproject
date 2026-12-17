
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
    format="%(asctime)s %(levelname)s: %(message)s"
)

DB = OUTPUT / "flights.db"


# 2. DISCOVER FILES
def discover_files():
    return sorted(INPUT.glob("flights_*.json"))


# 3. READ JSON FILES
def read_records(files):
    records = []

    for path in files:
        with path.open(encoding="utf-8") as file:
            data = json.load(file)

        if not isinstance(data, list):
            logging.warning("Invalid file: %s", path.name)
            continue

        records.extend(data)

    return records


# 4. VALIDATE RECORDS
def validate(record):
    required = [
        "flight_id", "aircraft_id", "timestamp",
        "altitude_ft", "airspeed_knots",
        "vertical_speed_fpm", "fuel_percent",
        "engine_temp_c", "latitude", "longitude",
        "flight_status"
    ]

    if not all(key in record for key in required):
        return False

    if not re.fullmatch(r"FL\d{3,}", str(record["flight_id"])):
        return False

    if not re.fullmatch(r"AIR\d{3,}", str(record["aircraft_id"])):
        return False

    try:
        datetime.fromisoformat(record["timestamp"])
    except (ValueError, TypeError):
        return False

    numeric_fields = [
        "altitude_ft", "airspeed_knots",
        "vertical_speed_fpm", "fuel_percent",
        "engine_temp_c", "latitude", "longitude"
    ]

    for key in numeric_fields:
        value = record[key]

        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False

        if not math.isfinite(value):
            return False

    return (
        0 <= record["altitude_ft"] <= 60000
        and 0 <= record["airspeed_knots"] <= 1000
        and -15000 <= record["vertical_speed_fpm"] <= 15000
        and 0 <= record["fuel_percent"] <= 100
        and -100 <= record["engine_temp_c"] <= 1500
        and -90 <= record["latitude"] <= 90
        and -180 <= record["longitude"] <= 180
        and record["flight_status"] in {
            "taxi", "takeoff", "climb",
            "cruise", "descent", "landing"
        }
    )


# 5. FLIGHT PHASE CLASSIFICATION
def classify_phase(altitude):
    if altitude < 1000:
        return "LOW_ALTITUDE"

    if altitude < 10000:
        return "CLIMB_OR_DESCENT"

    return "HIGH_ALTITUDE"


# 6. SIMULATED ANOMALY DETECTION
def detect_anomalies(record):
    flags = []

    # Educational thresholds only
    if record["airspeed_knots"] > 700:
        flags.append("UNUSUAL_AIRSPEED")

    if record["fuel_percent"] < 10:
        flags.append("LOW_FUEL_INDICATOR")

    if record["engine_temp_c"] > 850:
        flags.append("HIGH_ENGINE_TEMP_INDICATOR")

    return flags


# 7. TRANSFORM RECORDS
def process(records):
    results = []
    rejected = []
    seen = set()

    for record in records:

        if not validate(record):
            rejected.append({
                "record": record,
                "reason": "Invalid telemetry"
            })
            continue

        # Timestamp makes each observation distinct
        event_key = (
            record["flight_id"],
            record["timestamp"]
        )

        if event_key in seen:
            rejected.append({
                "record": record,
                "reason": "Duplicate observation"
            })
            continue

        seen.add(event_key)

        results.append({
            **record,
            "flight_phase": classify_phase(
                record["altitude_ft"]
            ),
            "anomalies": detect_anomalies(record)
        })

    return results, rejected


# 8. FLIGHT ANALYTICS
def aggregate(records):
    flights = defaultdict(list)

    for record in records:
        flights[record["flight_id"]].append(record)

    report = {}

    for flight_id, rows in flights.items():
        rows.sort(key=lambda r: r["timestamp"])

        report[flight_id] = {
            "aircraft_id": rows[0]["aircraft_id"],
            "observation_count": len(rows),
            "average_altitude_ft": round(
                sum(r["altitude_ft"] for r in rows) / len(rows), 2
            ),
            "average_airspeed_knots": round(
                sum(r["airspeed_knots"] for r in rows) / len(rows), 2
            ),
            "fuel_start_percent": rows[0]["fuel_percent"],
            "fuel_latest_percent": rows[-1]["fuel_percent"],
            "observed_fuel_change_percent": round(
                rows[0]["fuel_percent"] - rows[-1]["fuel_percent"], 2
            ),
            "anomaly_count": sum(
                len(r["anomalies"]) for r in rows
            )
        }

    return report


# 9. AIRCRAFT ANALYTICS
def aircraft_summary(records):
    groups = defaultdict(list)

    for record in records:
        groups[record["aircraft_id"]].append(record)

    report = {}

    for aircraft, rows in groups.items():
        report[aircraft] = {
            "flight_count": len(set(
                r["flight_id"] for r in rows
            )),
            "total_observations": len(rows),
            "flight_phases": dict(Counter(
                r["flight_phase"] for r in rows
            ))
        }

    return report


# 10. SAVE JSON
def save_json(filename, data):
    path = OUTPUT / filename

    with path.open("w", encoding="utf-8") as file:
        json.dump(data, file, indent=4)


# 11. SAVE SQLITE DATABASE
def save_database(records):
    with sqlite3.connect(DB) as connection:

        connection.execute("""
            CREATE TABLE IF NOT EXISTS flight_observations (
                flight_id TEXT,
                aircraft_id TEXT,
                timestamp TEXT,
                altitude_ft REAL,
                airspeed_knots REAL,
                fuel_percent REAL,
                flight_phase TEXT,
                anomalies TEXT,
                PRIMARY KEY (flight_id, timestamp)
            )
        """)

        connection.executemany("""
            INSERT OR REPLACE INTO flight_observations
            VALUES (?, ?, ?, ?, ?, ?, ?, ?)
        """, [
            (
                r["flight_id"],
                r["aircraft_id"],
                r["timestamp"],
                r["altitude_ft"],
                r["airspeed_knots"],
                r["fuel_percent"],
                r["flight_phase"],
                json.dumps(r["anomalies"])
            )
            for r in records
        ])


# 12. MAIN PIPELINE
def main():
    logging.info("Airplane simulator pipeline started")

    files = discover_files()
    logging.info("Files discovered: %s", len(files))

    raw_records = read_records(files)

    valid, rejected = process(raw_records)

    flight_report = aggregate(valid)
    aircraft_report = aircraft_summary(valid)

    save_json("flight_report.json", flight_report)
    save_json("aircraft_report.json", aircraft_report)
    save_json("flight_observations.json", valid)
    save_json("rejected_records.json", rejected)

    save_database(valid)

    logging.info("Total observations: %s", len(raw_records))
    logging.info("Valid observations: %s", len(valid))
    logging.info("Rejected observations: %s", len(rejected))
    logging.info("Pipeline completed")


if __name__ == "__main__":
    main()
