"""Deterministic portal fixture data: room bookings, directory, notices, last week's visits,
and current user preferences. The seed only affects the minute offset of notice updated_at timestamps.
"""

import hashlib
import random
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.engine import Engine

from portal.schema import bookings, metadata, notices, people, prefs, visits

BASE_TIME = datetime(2026, 6, 8, 9, 0)
CURRENT_USER = "Claire Lin"
ROOMS = ["Room A", "Room B", "Room C", "Room D"]
DAYS = ["2026-06-08", "2026-06-09", "2026-06-10", "2026-06-11", "2026-06-12"]
FIRST_HOUR, LAST_HOUR = 9, 18
DEPTS = ["Engineering", "Marketing", "Finance", "HR", "Administration", "Sales"]
CHANNELS = ["Direct", "Search Engine", "External Links"]

# room, day, start_hour, hours, title, owner
BOOKINGS = [
    ("Room A", "2026-06-08", 9, 1, "Morning Standup", "James Carter"),
    ("Room A", "2026-06-08", 14, 2, "Quarterly Review", "Sarah Wang"),
    ("Room B", "2026-06-08", 10, 1, "Interview", "Rachel Adams"),
    ("Room C", "2026-06-08", 15, 1, "Client Call", CURRENT_USER),
    ("Room D", "2026-06-08", 15, 1, "Proposal Review", "Daniel Chen"),
    ("Room A", "2026-06-09", 10, 2, "Product Review", "Daniel Chen"),
    ("Room A", "2026-06-09", 15, 1, "Budget Discussion", "Mark Turner"),
    ("Room B", "2026-06-09", 9, 1, "Dept Sync", CURRENT_USER),
    ("Room B", "2026-06-09", 15, 1, "Training", "Rachel Adams"),
    ("Room C", "2026-06-09", 15, 2, "Tech Talk", "Lucas Zhao"),
    ("Room D", "2026-06-09", 13, 1, "Vendor Visit", "Laura Reed"),
    ("Room A", "2026-06-10", 9, 2, "Spec Review", "Daniel Chen"),
    ("Room B", "2026-06-10", 10, 1, "Guest Reception", CURRENT_USER),
    ("Room C", "2026-06-10", 14, 1, "Hiring Sync", "Rachel Adams"),
    ("Room D", "2026-06-10", 10, 1, "Design Sync", "Hannah Brooks"),
    ("Room D", "2026-06-10", 16, 1, "Weekly Report", CURRENT_USER),
    ("Room A", "2026-06-11", 10, 1, "Spec Review", CURRENT_USER),
    ("Room B", "2026-06-11", 14, 2, "Contract Review", "Mark Turner"),
    ("Room C", "2026-06-11", 9, 1, "Morning Standup", "James Carter"),
    ("Room D", "2026-06-11", 10, 2, "Design Review", "Hannah Brooks"),
    ("Room A", "2026-06-12", 14, 1, "Weekly Sync", "James Carter"),
    ("Room B", "2026-06-12", 14, 1, "Interview", "Rachel Adams"),
    ("Room C", "2026-06-12", 10, 1, "Client Call", CURRENT_USER),
    ("Room D", "2026-06-12", 9, 1, "Morning Standup", "James Carter"),
    ("Room D", "2026-06-12", 14, 1, "Vendor Visit", "Laura Reed"),
]

# name, dept, title, ext; both Engineering and Marketing have a Hannah Brooks
PEOPLE = [
    ("Daniel Chen", "Engineering", "Engineering Lead", "8101"),
    ("Lucas Zhao", "Engineering", "Backend Engineer", "8102"),
    ("Hannah Brooks", "Engineering", "UI Designer", "8103"),
    ("Ethan Wu", "Engineering", "Frontend Dev", "8104"),
    ("Chloe Patel", "Engineering", "QA Engineer", "8105"),
    ("Noah Miller", "Engineering", "Backend Engineer", "8106"),
    ("Sarah Wang", "Marketing", "Marketing Lead", "8201"),
    ("Hannah Brooks", "Marketing", "Marketing Staff", "8202"),
    ("Grace Kim", "Marketing", "Brand Planner", "8203"),
    ("Mark Turner", "Finance", "Finance Manager", "8301"),
    ("Olivia Grant", "Finance", "Accountant", "8302"),
    ("Kevin Park", "Finance", "Cashier", "8303"),
    ("Rachel Adams", "HR", "HR Manager", "8401"),
    ("Megan Scott", "HR", "Recruiter", "8402"),
    ("Laura Reed", "Administration", "Admin Manager", "8501"),
    ("Claire Lin", "Administration", "Admin Officer", "8502"),
    ("James Carter", "Sales", "Sales Manager", "8601"),
    ("Ryan Foster", "Sales", "Sales Rep", "8602"),
    ("Tyler Ross", "Sales", "Sales Rep", "8603"),
    ("Sophia Hayes", "Sales", "Account Manager", "8604"),
    ("Owen Clark", "Engineering", "DevOps Engineer", "8107"),
    ("Nora Price", "Marketing", "Social Media", "8204"),
    ("Liam Ward", "Sales", "Sales Rep", "8605"),
    ("Zoe Morgan", "HR", "HR Trainer", "8403"),
]

# title, body, status, pinned
NOTICES = [
    (
        "Dragon Boat Holiday Schedule",
        "The office is closed from June 19 to June 21 (3 days total) and reopens on June 22.",
        "published",
        0,
    ),
    (
        "Office Fire Drill Notice",
        "A fire drill will be held on June 10 at 3:00 PM. Please save your work in advance.",
        "published",
        1,
    ),
    (
        "New Expense Process Launch",
        "Starting in June, all expense claims must be submitted online; paper forms are no longer accepted.",
        "published",
        0,
    ),
    ("Cafeteria Menu Update", "Starting next week, the cafeteria will add two new lunch combos.", "draft", 0),
    (
        "Parking Garage Work Notice",
        "Starting June 15, underground parking level B2 will be under construction for two weeks.",
        "draft",
        0,
    ),
    (
        "Mid-Year Team Building Signup",
        "Registration closes on June 13. Please sign up with Administration.",
        "published",
        0,
    ),
    (
        "Network Upgrade Maintenance",
        "Network maintenance will take place on June 13 from 22:00 to 24:00; the intranet will be unavailable.",
        "published",
        1,
    ),
]

# Daily visits per channel last week: Direct, Search Engine, External Links
VISITS = {
    "2026-06-01": (1200, 860, 340),
    "2026-06-02": (1350, 920, 310),
    "2026-06-03": (1280, 1010, 420),
    "2026-06-04": (1500, 980, 390),
    "2026-06-05": (1420, 1130, 450),
    "2026-06-06": (900, 640, 260),
    "2026-06-07": (820, 590, 230),
}

PREFS = {
    "email_notify": "on",
    "sms_notify": "off",
    "app_notify": "on",
    "weekly_digest": "on",
    "language": "Simplified Chinese",
    "mobile": "13900000000",
    "desk": "2F-015",
    "signature": "",
}


def generate(seed: int) -> dict[str, list[dict[str, Any]]]:
    rng = random.Random(seed)
    return {
        "bookings": [
            {"id": i, "room": r, "day": d, "start_hour": h, "hours": n, "title": t, "owner": o}
            for i, (r, d, h, n, t, o) in enumerate(BOOKINGS, start=1)
        ],
        "people": [
            {"id": i, "name": n, "dept": d, "title": t, "ext": e, "email": f"user{i:02d}@example.com"}
            for i, (n, d, t, e) in enumerate(PEOPLE, start=1)
        ],
        "notices": [
            {
                "id": i,
                "title": t,
                "body": b,
                "status": s,
                "pinned": p,
                "updated_at": BASE_TIME - timedelta(days=len(NOTICES) - i, minutes=rng.randint(0, 300)),
            }
            for i, (t, b, s, p) in enumerate(NOTICES, start=1)
        ],
        "visits": [
            {"day": day, "channel": c, "pv": pv}
            for day, nums in VISITS.items()
            for c, pv in zip(CHANNELS, nums, strict=True)
        ],
        "prefs": [{"name": k, "value": v} for k, v in PREFS.items()],
    }


def build_template(engine: Engine, seed: int) -> None:
    metadata.drop_all(engine)
    metadata.create_all(engine)
    data = generate(seed)
    with engine.begin() as conn:
        for table in (bookings, people, notices, visits, prefs):
            conn.execute(insert(table), data[table.name])


def table_hashes(engine: Engine) -> dict[str, str]:
    hashes = {}
    with engine.connect() as conn:
        for table in metadata.sorted_tables:
            h = hashlib.sha256()
            for row in conn.execute(select(table).order_by(*table.primary_key.columns)):
                h.update(repr(tuple(v.isoformat() if isinstance(v, datetime) else v for v in row)).encode())
            hashes[table.name] = h.hexdigest()
    return hashes
