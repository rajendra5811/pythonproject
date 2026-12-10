
import os
import sys
import json
import math
import logging

from pathlib import Path
from datetime import datetime
from collections import defaultdict, Counter
from functools import lru_cache
from itertools import groupby
from typing import Any

from sqlalchemy import (
    create_engine,
    String,
    Float,
    Integer,
    UniqueConstraint,
    select,
    delete
)
from sqlalchemy.orm import (
    DeclarativeBase,
    Mapped,
    mapped_column,
    sessionmaker
)

# ==========================================================
# 1. CONFIGURATION
# ==========================================================

BASE_DIR = Path(__file__).resolve().parent
INPUT_DIR = BASE_DIR / "input"
OUTPUT_DIR = BASE_DIR / "output"

OUTPUT_DIR.mkdir(parents=True, exist_ok=True)

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    f"sqlite:///{BASE_DIR / 'waste_management.db'}"
)

EXPECTED_YEARS = 7

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s | %(levelname)s | %(message)s"
)

logger = logging.getLogger("waste_pipeline")

# ==========================================================
# 2. DATABASE MODEL
# ==========================================================

class Base(DeclarativeBase):
    pass

class WasteAggregate(Base):

    __tablename__ = "waste_aggregates"

    __table_args__ = (
        UniqueConstraint(
            "year",
            "month",
            "municipality",
            "waste_type",
            name="uq_waste_aggregate"
        ),
    )

    id: Mapped[int] = mapped_column(
        Integer,
        primary_key=True
    )

    year: Mapped[int] = mapped_column(Integer)
    month: Mapped[int] = mapped_column(Integer)

    municipality: Mapped[str] = mapped_column(String(100))
    waste_type: Mapped[str] = mapped_column(String(50))

    collected: Mapped[float] = mapped_column(Float)
    recycled: Mapped[float] = mapped_column(Float)
    composted: Mapped[float] = mapped_column(Float)
    landfilled: Mapped[float] = mapped_column(Float)

    diversion_rate: Mapped[float] = mapped_column(Float)
    landfill_rate: Mapped[float] = mapped_column(Float)

engine = create_engine(DATABASE_URL)

Base.metadata.create_all(engine)

Session = sessionmaker(bind=engine)

# ==========================================================
# 3. FILE DISCOVERY
# pathlib
# ==========================================================

def discover_files():

    files = sorted(
        INPUT_DIR.glob("waste_*.json")
    )

    logger.info("Discovered %d files", len(files))

    return files

# ==========================================================
# 4. JSON READING
# json
# ==========================================================

def read_file(path: Path):

    with path.open(
        "r",
        encoding="utf-8"
    ) as file:

        records = json.load(file)

    if not isinstance(records, list):
        raise ValueError(
            f"{path.name} must contain a JSON array"
        )

    return records

# ==========================================================
# 5. NUMERIC VALIDATION
# math
# ==========================================================

NUMERIC_FIELDS = (
    "collected_tonnes",
    "recycled_tonnes",
    "composted_tonnes",
    "landfilled_tonnes"
)

def valid_number(value):

    return (
        isinstance(value, (int, float))
        and not isinstance(value, bool)
        and math.isfinite(value)
    )

# ==========================================================
# 6. RECORD VALIDATION
# ==========================================================

REQUIRED_FIELDS = {
    "record_id",
    "collection_date",
    "municipality",
    "ward",
    "waste_type",
    "collected_tonnes",
    "recycled_tonnes",
    "composted_tonnes",
    "landfilled_tonnes"
}

def validate_record(record):

    if not isinstance(record, dict):
        return False, "Record must be an object"

    missing = REQUIRED_FIELDS - record.keys()

    if missing:
        return False, f"Missing fields: {sorted(missing)}"

    if not isinstance(record["record_id"], str):
        return False, "Invalid record ID"

    if not record["record_id"].strip():
        return False, "Empty record ID"

    try:
        datetime.strptime(
            record["collection_date"],
            "%Y-%m-%d"
        )
    except (ValueError, TypeError):
        return False, "Invalid collection date"

    for field in (
        "municipality",
        "ward",
        "waste_type"
    ):
        if not isinstance(record[field], str):
            return False, f"Invalid {field}"

        if not record[field].strip():
            return False, f"Empty {field}"

    for field in NUMERIC_FIELDS:

        value = record[field]

        if not valid_number(value):
            return False, f"Invalid numeric field: {field}"

        if value < 0:
            return False, f"Negative value: {field}"

    collected = record["collected_tonnes"]

    processed = sum(
        record[field]
        for field in NUMERIC_FIELDS[1:]
    )

    if processed > collected + 1e-9:
        return False, "Processed waste exceeds collected waste"

    return True, "Valid"

# ==========================================================
# 7. TRANSFORMATION
# ==========================================================

def transform(record):

    record = record.copy()

    record["municipality"] = (
        " ".join(
            record["municipality"].strip().upper().split()
        )
    )

    record["ward"] = (
        record["ward"].strip().upper()
    )

    record["waste_type"] = (
        record["waste_type"].strip().title()
    )

    record["collection_date"] = datetime.strptime(
        record["collection_date"],
        "%Y-%m-%d"
    )

    return record

# ==========================================================
# 8. CACHED WASTE CLASSIFICATION
# functools
# ==========================================================

@lru_cache(maxsize=100)
def waste_category(waste_type):

    if waste_type in {"Organic", "Food"}:
        return "Biodegradable"

    if waste_type in {"Plastic", "Glass", "Metal", "Paper"}:
        return "Recyclable"

    if waste_type in {"E-Waste", "Electronic"}:
        return "Special Handling"

    return "Other"

# ==========================================================
# 9. INGESTION + VALIDATION + DEDUPLICATION
# collections
# ==========================================================

def ingest(files):

    valid_records = []
    rejected_records = []

    seen_ids = set()

    quality = Counter()

    for path in files:

        logger.info("Reading %s", path.name)

        records = read_file(path)

        for record in records:

            quality["total_records"] += 1

            is_valid, reason = validate_record(record)

            if not is_valid:

                quality["invalid_records"] += 1

                rejected_records.append({
                    "source_file": path.name,
                    "record": record,
                    "reason": reason
                })

                continue

            record_id = record["record_id"].strip()

            if record_id in seen_ids:

                quality["duplicate_records"] += 1

                rejected_records.append({
                    "source_file": path.name,
                    "record": record,
                    "reason": "Duplicate record ID"
                })

                continue

            seen_ids.add(record_id)

            record["record_id"] = record_id

            valid_records.append(
                transform(record)
            )

            quality["valid_records"] += 1

    return valid_records, rejected_records, quality

# ==========================================================
# 10. GENERIC AGGREGATION
# collections + itertools
# ==========================================================

def aggregate(records, dimensions):

    sorted_records = sorted(
        records,
        key=lambda record: tuple(
            record[dimension]
            for dimension in dimensions
        )
    )

    result = []

    for key, group in groupby(
        sorted_records,
        key=lambda record: tuple(
            record[dimension]
            for dimension in dimensions
        )
    ):

        rows = list(group)

        collected = sum(
            r["collected_tonnes"] for r in rows
        )

        recycled = sum(
            r["recycled_tonnes"] for r in rows
        )

        composted = sum(
            r["composted_tonnes"] for r in rows
        )

        landfilled = sum(
            r["landfilled_tonnes"] for r in rows
        )

        diversion = (
            (recycled + composted) / collected * 100
            if collected else 0
        )

        landfill_rate = (
            landfilled / collected * 100
            if collected else 0
        )

        item = dict(zip(dimensions, key))

        item.update({
            "collected_tonnes": round(collected, 3),
            "recycled_tonnes": round(recycled, 3),
            "composted_tonnes": round(composted, 3),
            "landfilled_tonnes": round(landfilled, 3),
            "unaccounted_tonnes": round(
                collected - recycled - composted - landfilled,
                3
            ),
            "diversion_rate": round(diversion, 2),
            "landfill_rate": round(landfill_rate, 2),
            "record_count": len(rows)
        })

        result.append(item)

    return result

# ==========================================================
# 11. CREATE ANALYTICS
# ==========================================================

def create_analytics(records):

    for record in records:

        date = record["collection_date"]

        record["year"] = date.year
        record["month"] = date.month

    return {
        "annual": aggregate(
            records,
            ["year"]
        ),

        "monthly": aggregate(
            records,
            ["year", "month"]
        ),

        "municipality": aggregate(
            records,
            ["municipality"]
        ),

        "waste_type": aggregate(
            records,
            ["waste_type"]
        ),

        "monthly_municipality_type": aggregate(
            records,
            ["year", "month", "municipality", "waste_type"]
        )
    }

# ==========================================================
# 12. DATABASE SINK
# SQLAlchemy
# ==========================================================

def save_database(monthly_report):

    session = Session()

    try:

        # Full-refresh strategy makes repeated runs deterministic.
        session.execute(
            delete(WasteAggregate)
        )

        for item in monthly_report:

            row = WasteAggregate(
                year=item["year"],
                month=item["month"],
                municipality=item["municipality"],
                waste_type=item["waste_type"],
                collected=item["collected_tonnes"],
                recycled=item["recycled_tonnes"],
                composted=item["composted_tonnes"],
                landfilled=item["landfilled_tonnes"],
                diversion_rate=item["diversion_rate"],
                landfill_rate=item["landfill_rate"]
            )

            session.add(row)

        session.commit()

        logger.info(
            "Saved %d aggregate rows",
            len(monthly_report)
        )

    except Exception:

        session.rollback()
        raise

    finally:

        session.close()

# ==========================================================
# 13. JSON OUTPUT
# ==========================================================

def write_json(filename, data):

    output_file = OUTPUT_DIR / filename

    temporary_file = output_file.with_suffix(
        output_file.suffix + ".tmp"
    )

    with temporary_file.open(
        "w",
        encoding="utf-8"
    ) as file:

        json.dump(
            data,
            file,
            indent=4,
            allow_nan=False
        )

    os.replace(
        temporary_file,
        output_file
    )

    logger.info("Created %s", output_file.name)

# ==========================================================
# 14. DATA QUALITY REPORT
# ==========================================================

def create_quality_report(
    quality,
    rejected,
    records
):

    total = quality["total_records"]

    rejected_count = (
        quality["invalid_records"]
        + quality["duplicate_records"]
    )

    rejection_rate = (
        rejected_count / total * 100
        if total else 0
    )

    years = sorted({
        record["collection_date"].year
        for record in records
    })

    return {
        "total_records": total,
        "valid_records": quality["valid_records"],
        "invalid_records": quality["invalid_records"],
        "duplicate_records": quality["duplicate_records"],
        "rejection_rate_percent": round(
            rejection_rate,
            2
        ),
        "years_found": years,
        "distinct_year_count": len(years),
        "expected_year_count": EXPECTED_YEARS,
        "seven_year_coverage": len(years) == EXPECTED_YEARS,
        "rejected_record_count": len(rejected)
    }

# ==========================================================
# 15. MAIN PIPELINE
# ==========================================================

def run_pipeline():

    logger.info("WASTE MANAGEMENT PIPELINE STARTED")

    files = discover_files()

    if not files:
        raise FileNotFoundError(
            "No waste_*.json files found in input directory"
        )

    # SOURCE + VALIDATION
    records, rejected, quality = ingest(files)

    if not records:
        raise ValueError(
            "No valid records available for processing"
        )

    # ANALYTICS
    analytics = create_analytics(records)

    # DATABASE
    save_database(
        analytics["monthly_municipality_type"]
    )

    # REPORTS
    write_json(
        "waste_analytics.json",
        analytics
    )

    write_json(
        "rejected_records.json",
        rejected
    )

    quality_report = create_quality_report(
        quality,
        rejected,
        records
    )

    write_json(
        "data_quality_report.json",
        quality_report
    )

    logger.info(
        "Valid records: %d",
        quality["valid_records"]
    )

    logger.info(
        "Invalid records: %d",
        quality["invalid_records"]
    )

    logger.info(
        "Duplicate records: %d",
        quality["duplicate_records"]
    )

    logger.info("PIPELINE COMPLETED SUCCESSFULLY")

# ==========================================================
# 16. ENTRY POINT
# ==========================================================

if __name__ == "__main__":

    try:

        run_pipeline()

    except Exception:

        logger.exception(
            "WASTE MANAGEMENT PIPELINE FAILED"
        )

        sys.exit(1)