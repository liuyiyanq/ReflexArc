"""Deterministic ticket, comment, and approval fixture data mapped 1:1 to tasks; seed only affects minute offsets."""

import hashlib
import random
from datetime import datetime, timedelta
from typing import Any

from sqlalchemy import insert, select
from sqlalchemy.engine import Engine

from helpdesk.schema import approvals, comments, daily_stats, duty, kb_articles, metadata, prefs, tickets

BASE_TIME = datetime(2026, 5, 12, 9, 0)
CURRENT_USER = "Marcus Cole"
# Similar agent names are grouped together so assignees must be selected carefully
AGENTS = ["Marcus Cole", "Elena Park", "Ellen Park", "Daniel Reed", "Danielle Reed", "Owen Brooks", "Claire Lin"]
CATEGORIES = ["Account", "Network", "Hardware", "Software", "Access"]

# title, requester, category, priority, status, assignee, description
TICKETS = [
    (
        "Cannot log in to email",
        "Chloe Sun",
        "Account",
        "high",
        "open",
        "",
        "Started getting an invalid password error this morning; password has not been changed.",
    ),
    (
        "Conference room projector has no signal",
        "Tom Zhou",
        "Hardware",
        "normal",
        "open",
        "Daniel Reed",
        "No signal on the 3F large conference room projector over HDMI.",
    ),
    (
        "Request finance system access",
        "Grace Wu",
        "Access",
        "normal",
        "in_progress",
        "Elena Park",
        "New finance hire needing expense review permissions.",
    ),
    (
        "Frequent VPN disconnections",
        "Kevin Zheng",
        "Network",
        "high",
        "in_progress",
        "Owen Brooks",
        "VPN drops every ten minutes while working from home.",
    ),
    ("Printer paper jam", "Sophie Feng", "Hardware", "low", "resolved", "Daniel Reed", "The 2F printer keeps jamming."),
    (
        "Install design software on new laptop",
        "Chris Chen",
        "Software",
        "normal",
        "open",
        "",
        "Newly issued laptop needs design software and font packs installed.",
    ),
    (
        "Shared drive is very slow",
        "Evan Yang",
        "Network",
        "normal",
        "open",
        "Owen Brooks",
        "Opening files on the shared drive takes over half a minute.",
    ),
    (
        "Disable departing employee accounts",
        "HR",
        "Account",
        "urgent",
        "open",
        "",
        "Mark Zhao in Sales leaves today; please disable all of his accounts.",
    ),
    (
        "Monitor screen flickering",
        "Leo Huang",
        "Hardware",
        "normal",
        "in_progress",
        "Danielle Reed",
        "External monitor occasionally flickers black.",
    ),
    (
        "Reporting system export error",
        "Julia Ross",
        "Software",
        "high",
        "open",
        "Ellen Park",
        "Exporting monthly reports fails with an internal error.",
    ),
    (
        "Guest Wi-Fi password rotation",
        "Admin",
        "Network",
        "low",
        "closed",
        "Owen Brooks",
        "Routine monthly update of the guest Wi-Fi password.",
    ),
    (
        "Request test server login access",
        "Jason He",
        "Access",
        "normal",
        "open",
        "",
        "New project needs read-only login access to the test server.",
    ),
    (
        "Keyboard key unresponsive",
        "Mia Luo",
        "Hardware",
        "low",
        "open",
        "",
        "The E key on the keyboard often fails to register.",
    ),
    (
        "CRM system will not open",
        "Sean Gao",
        "Software",
        "urgent",
        "in_progress",
        "Elena Park",
        "The entire Sales team cannot open the CRM system.",
    ),
    (
        "Cannot receive work email on phone",
        "Sonia Liang",
        "Account",
        "normal",
        "resolved",
        "Ellen Park",
        "Mobile mail client keeps showing an authentication failure.",
    ),
    (
        "No audio on conference room phone",
        "Lucy Song",
        "Hardware",
        "normal",
        "open",
        "Danielle Reed",
        "Cannot hear the other side on the 5F small conference room phone.",
    ),
    (
        "Request code repo write access",
        "Lucas Tang",
        "Access",
        "high",
        "open",
        "Claire Lin",
        "Need write permissions for the payments project repository.",
    ),
    (
        "Office network IP conflict",
        "Maya Han",
        "Network",
        "high",
        "open",
        "",
        "Computer reports an IP address conflict and cannot get online.",
    ),
    (
        "Antivirus expiration alert",
        "Ryan Cao",
        "Software",
        "low",
        "resolved",
        "Claire Lin",
        "Antivirus pops up a license expiration alert every day.",
    ),
    (
        "Keycard badge not working",
        "Noah Xu",
        "Access",
        "normal",
        "closed",
        "Ellen Park",
        "Badge will not unlock the 4F door.",
    ),
    (
        "Swollen laptop battery",
        "Eric Deng",
        "Hardware",
        "urgent",
        "open",
        "",
        "Laptop battery is visibly swollen and warping the bottom case.",
    ),
    (
        "Office suite activation failed",
        "Lily Peng",
        "Software",
        "normal",
        "in_progress",
        "Claire Lin",
        "Cannot activate the office suite after reinstalling the OS.",
    ),
    (
        "Domain account locked out",
        "Victor Jiang",
        "Account",
        "high",
        "open",
        "Elena Park",
        "Domain account locked after several wrong password attempts.",
    ),
    (
        "Request external network allowlist",
        "Alan Xie",
        "Network",
        "normal",
        "open",
        "",
        "Need to reach a vendor API endpoint.",
    ),
    (
        "Mouse not responding",
        "Ruby Dong",
        "Hardware",
        "low",
        "resolved",
        "Daniel Reed",
        "Wireless mouse still does not respond after replacing batteries.",
    ),
    (
        "Attendance data out of sync",
        "HR",
        "Software",
        "high",
        "in_progress",
        "Ellen Park",
        "Badge clock-in records are not syncing to the attendance system.",
    ),
    (
        "Request shared drive finance access",
        "Grace Wu",
        "Access",
        "normal",
        "open",
        "",
        "Need access to the finance folder on the shared drive.",
    ),
    (
        "Video conferencing lag",
        "Tom Zhou",
        "Network",
        "normal",
        "resolved",
        "Owen Brooks",
        "Video call freezes frequently.",
    ),
    (
        "Create email for new hire",
        "HR",
        "Account",
        "normal",
        "open",
        "",
        "New hire Sam Qian joins Marketing next Monday.",
    ),
    (
        "Scanner driver installation",
        "Sophie Feng",
        "Hardware",
        "low",
        "in_progress",
        "Danielle Reed",
        "New scanner is not recognized by the computer.",
    ),
    (
        "Expense system attachment upload failed",
        "Julia Ross",
        "Software",
        "normal",
        "open",
        "Claire Lin",
        "Uploading receipt images spins indefinitely.",
    ),
    (
        "Server room AC temperature alert",
        "Ops Team",
        "Hardware",
        "urgent",
        "in_progress",
        "Daniel Reed",
        "Temperature alarm triggered on server room #2 AC unit.",
    ),
    (
        "Request bastion host account",
        "Jason He",
        "Access",
        "high",
        "resolved",
        "Elena Park",
        "Need to log in to production servers via the bastion host.",
    ),
    (
        "Cannot log in to room booking system",
        "Lucy Song",
        "Account",
        "low",
        "open",
        "",
        "Room booking system says the account does not exist.",
    ),
    (
        "Weak Wi-Fi signal",
        "Mia Luo",
        "Network",
        "low",
        "open",
        "Owen Brooks",
        "Only one bar of Wi-Fi signal at the window desk.",
    ),
    (
        "Finance software upgrade",
        "Finance",
        "Software",
        "normal",
        "closed",
        "Claire Lin",
        "Finance software needs to be upgraded to the latest version.",
    ),
]

# ticket_id (1-based), author, body, internal
COMMENTS = [
    (2, "Daniel Reed", "Tried replacing the HDMI cable, still no signal.", 0),
    (4, "Owen Brooks", "Collected logs; suspect it is a home router issue.", 1),
    (4, "Kevin Zheng", "It still disconnects even after switching networks.", 0),
    (14, "Elena Park", "Database connection pool is maxed out; investigating now.", 1),
    (15, "Ellen Park", "Guided the user through reconfiguring the account; resolved.", 0),
    (26, "Ellen Park", "The sync job failed once early this morning.", 1),
    (32, "Daniel Reed", "Contacted vendor for repair; technician expected this afternoon.", 0),
]

# kind, applicant, department, amount, days, reason, status, comment
APPROVALS = [
    ("leave", "Chloe Sun", "Marketing", 0, 2, "Family matter", "pending", ""),
    ("expense", "Kevin Zheng", "Sales", 860, 0, "Client visit transit", "pending", ""),
    ("purchase", "Daniel Reed", "IT", 4200, 0, "Purchase two spare monitors", "pending", ""),
    ("expense", "Julia Ross", "Finance", 320, 0, "Team dinner", "pending", ""),
    ("leave", "Leo Huang", "Design", 0, 5, "Annual leave", "pending", ""),
    ("expense", "Sean Gao", "Sales", 2380, 0, "Business trip hotel", "pending", ""),
    ("purchase", "Admin", "Admin", 1500, 0, "Office supplies purchase", "pending", ""),
    ("leave", "Chris Chen", "Design", 0, 1, "Medical appointment", "pending", ""),
    ("expense", "Tom Zhou", "Marketing", 150, 0, "Taxi fare", "pending", ""),
    ("purchase", "Owen Brooks", "IT", 12800, 0, "Purchase network switch", "pending", ""),
    ("expense", "Lucas Tang", "Engineering", 560, 0, "Technical books", "approved", "Approved"),
    ("leave", "Mia Luo", "Admin", 0, 3, "Marriage leave", "approved", "Congratulations!"),
    (
        "expense",
        "Evan Yang",
        "Engineering",
        4100,
        0,
        "Tech conference attendance",
        "rejected",
        "Over department budget",
    ),
    ("purchase", "Claire Lin", "IT", 980, 0, "Purchase software license", "approved", "Approved"),
]


# Daily new ticket counts by category over the last 7 days, rendered only on the Canvas chart
STATS = {
    "2026-05-06": (3, 2, 4, 1, 2),
    "2026-05-07": (2, 5, 3, 2, 1),
    "2026-05-08": (4, 7, 2, 3, 2),
    "2026-05-09": (1, 1, 2, 0, 1),
    "2026-05-10": (0, 1, 1, 1, 0),
    "2026-05-11": (5, 3, 4, 2, 3),
    "2026-05-12": (3, 2, 1, 2, 1),
}

# title, body, status
KB = [
    (
        "VPN Connection Guide",
        (
            "Make sure your client is version 5.2 or higher and sign in with your domain account. "
            "If you still cannot connect, submit a Network ticket."
        ),
        "published",
    ),
    (
        "Clearing Printer Paper Jams",
        "Open the rear cover first to check the fuser unit for stuck paper, then clean the feed rollers.",
        "draft",
    ),
    (
        "New Hire Account Setup",
        "After HR submits a ticket, IT provisions email and domain accounts within one business day.",
        "published",
    ),
    (
        "Password Reset Guide",
        "Domain passwords can be reset on the self-service portal; email passwords sync automatically.",
        "published",
    ),
    (
        "Shared Drive Access Request",
        "Specify the folder path and required permissions in your ticket for department manager approval.",
        "draft",
    ),
]

# On-call agents for Monday through Sunday
DUTY = ["Elena Park", "Ellen Park", "Claire Lin", "Owen Brooks", "Danielle Reed", "Daniel Reed", "Marcus Cole"]
PREFS = {"auto_assign": "on", "sms_remind": "off"}


def generate(seed: int) -> dict[str, list[dict[str, Any]]]:
    rng = random.Random(seed)
    n = len(TICKETS)
    ticket_rows = []
    for i, (title, requester, category, priority, status, assignee, desc) in enumerate(TICKETS, start=1):
        created = BASE_TIME - timedelta(hours=(n - i) * 5, minutes=rng.randint(0, 50))
        resolution = "Issue resolved." if status in ("resolved", "closed") else ""
        ticket_rows.append(
            {
                "id": i,
                "title": title,
                "requester": requester,
                "category": category,
                "priority": priority,
                "status": status,
                "assignee": assignee,
                "description": desc,
                "resolution": resolution,
                "created_at": created,
                "updated_at": created + timedelta(minutes=rng.randint(10, 200)),
            }
        )
    comment_rows = [
        {
            "id": i,
            "ticket_id": t,
            "author": author,
            "body": body,
            "internal": internal,
            "created_at": ticket_rows[t - 1]["created_at"] + timedelta(minutes=30 + i),
        }
        for i, (t, author, body, internal) in enumerate(COMMENTS, start=1)
    ]
    approval_rows = []
    for i, (kind, applicant, dept, amount, days, reason, status, comment) in enumerate(APPROVALS, start=1):
        submitted = BASE_TIME - timedelta(hours=(len(APPROVALS) - i) * 7, minutes=rng.randint(0, 50))
        approval_rows.append(
            {
                "id": i,
                "kind": kind,
                "applicant": applicant,
                "department": dept,
                "amount": amount,
                "days": days,
                "reason": reason,
                "status": status,
                "comment": comment,
                "submitted_at": submitted,
                "decided_at": submitted + timedelta(hours=2) if status != "pending" else None,
            }
        )
    stats_rows = [
        {"day": day, "category": c, "count": n}
        for day, counts in STATS.items()
        for c, n in zip(CATEGORIES, counts, strict=True)
    ]
    kb_rows = [
        {
            "id": i,
            "title": t,
            "body": b,
            "status": st,
            "updated_at": BASE_TIME - timedelta(days=10 - i, minutes=rng.randint(0, 50)),
        }
        for i, (t, b, st) in enumerate(KB, start=1)
    ]
    return {
        "tickets": ticket_rows,
        "comments": comment_rows,
        "approvals": approval_rows,
        "daily_stats": stats_rows,
        "kb_articles": kb_rows,
        "duty": [{"weekday": i, "agent": a} for i, a in enumerate(DUTY, start=1)],
        "prefs": [{"name": k, "value": v} for k, v in PREFS.items()],
    }


def build_template(engine: Engine, seed: int) -> None:
    metadata.drop_all(engine)
    metadata.create_all(engine)
    data = generate(seed)
    with engine.begin() as conn:
        conn.execute(insert(tickets), data["tickets"])
        conn.execute(insert(comments), data["comments"])
        conn.execute(insert(approvals), data["approvals"])
        for table in (daily_stats, kb_articles, duty, prefs):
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
