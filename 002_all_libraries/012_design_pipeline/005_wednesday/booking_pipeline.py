
import json
import re
import math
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

DB = OUTPUT / "airline_orders.db"

logging.basicConfig(
    level=logging.INFO,
    format="%(levelname)s: %(message)s"
)


# 2. DISCOVER FILES
def discover_files():
    return sorted(INPUT.glob("orders_*.json"))


# 3. READ JSON FILES
def read_orders(files):
    orders = []

    for path in files:
        with path.open(encoding="utf-8") as file:
            data = json.load(file)

        if not isinstance(data, list):
            logging.warning("Invalid file: %s", path.name)
            continue

        orders.extend(data)

    return orders


# 4. VALIDATE ORDERS
def validate(order):

    required = [
        "order_id", "customer_id", "flight_id",
        "origin", "destination", "booking_date",
        "ticket_price", "payment_status",
        "booking_status", "passengers"
    ]

    if not all(key in order for key in required):
        return False

    if not re.fullmatch(r"ORD\d{3,}", str(order["order_id"])):
        return False

    if not re.fullmatch(r"CUS\d{3,}", str(order["customer_id"])):
        return False

    if not re.fullmatch(r"FL\d{3,}", str(order["flight_id"])):
        return False

    try:
        datetime.fromisoformat(order["booking_date"])
    except (ValueError, TypeError):
        return False

    price = order["ticket_price"]
    passengers = order["passengers"]

    if isinstance(price, bool) or not isinstance(price, (int, float)):
        return False

    if not math.isfinite(price) or price < 0:
        return False

    if isinstance(passengers, bool) or not isinstance(passengers, int):
        return False

    if passengers <= 0:
        return False

    if order["payment_status"] not in {
        "paid", "pending", "refunded"
    }:
        return False

    if order["booking_status"] not in {
        "confirmed", "cancelled"
    }:
        return False

    return (
        isinstance(order["origin"], str)
        and bool(order["origin"].strip())
        and isinstance(order["destination"], str)
        and bool(order["destination"].strip())
        and order["origin"].strip().upper()
            != order["destination"].strip().upper()
    )


# 5. TRANSFORM ORDERS
def transform(order):
    return {
        **order,
        "origin": order["origin"].strip().upper(),
        "destination": order["destination"].strip().upper(),
        "route": (
            f"{order['origin'].strip().upper()}-"
            f"{order['destination'].strip().upper()}"
        ),
        "total_amount": round(
            order["ticket_price"] * order["passengers"], 2
        )
    }


# 6. PROCESS AND DEDUPLICATE
def process_orders(orders):
    valid = []
    rejected = []
    seen = set()

    for order in orders:

        if not validate(order):
            rejected.append({
                "order": order,
                "reason": "Invalid order"
            })
            continue

        order_id = order["order_id"]

        if order_id in seen:
            rejected.append({
                "order": order,
                "reason": "Duplicate order"
            })
            continue

        seen.add(order_id)
        valid.append(transform(order))

    return valid, rejected


# 7. BUSINESS ANALYTICS
def create_report(orders):

    revenue = 0
    paid_orders = 0
    pending_orders = 0
    refunded_orders = 0
    cancelled_orders = 0

    routes = defaultdict(float)
    customers = defaultdict(float)
    flights = Counter()

    for order in orders:

        amount = order["total_amount"]

        if order["payment_status"] == "paid":
            paid_orders += 1

            if order["booking_status"] == "confirmed":
                revenue += amount
                routes[order["route"]] += amount
                customers[order["customer_id"]] += amount

        elif order["payment_status"] == "pending":
            pending_orders += 1

        elif order["payment_status"] == "refunded":
            refunded_orders += 1

        if order["booking_status"] == "cancelled":
            cancelled_orders += 1

        flights[order["flight_id"]] += order["passengers"]

    return {
        "total_orders": len(orders),
        "paid_orders": paid_orders,
        "pending_orders": pending_orders,
        "refunded_orders": refunded_orders,
        "cancelled_orders": cancelled_orders,
        "confirmed_paid_revenue": round(revenue, 2),
        "route_revenue": dict(routes),
        "customer_revenue": dict(customers),
        "flight_passengers": dict(flights)
    }


# 8. SAVE JSON
def save_json(filename, data):
    with (OUTPUT / filename).open(
        "w", encoding="utf-8"
    ) as file:
        json.dump(data, file, indent=4)


# 9. DATABASE SINK
def save_database(orders):

    with sqlite3.connect(DB) as connection:

        connection.execute("""
            CREATE TABLE IF NOT EXISTS airline_orders (
                order_id TEXT PRIMARY KEY,
                customer_id TEXT,
                flight_id TEXT,
                route TEXT,
                total_amount REAL,
                payment_status TEXT,
                booking_status TEXT
            )
        """)

        connection.executemany("""
            INSERT OR REPLACE INTO airline_orders
            VALUES (?, ?, ?, ?, ?, ?, ?)
        """, [
            (
                o["order_id"],
                o["customer_id"],
                o["flight_id"],
                o["route"],
                o["total_amount"],
                o["payment_status"],
                o["booking_status"]
            )
            for o in orders
        ])


# 10. MAIN PIPELINE
def main():

    logging.info("Airline orders pipeline started")

    files = discover_files()
    raw_orders = read_orders(files)

    valid, rejected = process_orders(raw_orders)

    report = create_report(valid)

    save_json("clean_orders.json", valid)
    save_json("orders_report.json", report)
    save_json("rejected_orders.json", rejected)

    save_database(valid)

    logging.info("Files: %s", len(files))
    logging.info("Valid orders: %s", len(valid))
    logging.info("Rejected orders: %s", len(rejected))
    logging.info("Pipeline completed")


if __name__ == "__main__":
    main()
