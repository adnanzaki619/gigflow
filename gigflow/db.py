"""SQLite data model: postings, applications, answer bank, events."""

from __future__ import annotations

import sqlite3
from pathlib import Path

# Stages of an application (kit WORKFLOW step 6).
STAGES = (
    "intake",
    "analysis",
    "proposal sent",
    "proposal approved",
    "pdf sent",
    "pdf approved",
    "applied",
    "interview",
    "offer",
    "rejected",
    "withdrawn",
    "closed",
)

SCHEMA_VERSION = 4

_stage_list = ", ".join(f"'{s}'" for s in STAGES)

SCHEMA = f"""
CREATE TABLE IF NOT EXISTS postings (
    id          TEXT PRIMARY KEY,
    company     TEXT NOT NULL,
    title       TEXT NOT NULL,
    url         TEXT NOT NULL DEFAULT '',
    location    TEXT NOT NULL DEFAULT '',
    found_on    TEXT NOT NULL DEFAULT '',
    closes      TEXT NOT NULL DEFAULT '',
    created_at  TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
);

CREATE TABLE IF NOT EXISTS applications (
    id                    TEXT PRIMARY KEY,
    posting_id            TEXT NOT NULL REFERENCES postings(id),
    variant               TEXT NOT NULL DEFAULT '',
    fit                   TEXT NOT NULL DEFAULT '',
    stage                 TEXT NOT NULL CHECK (stage IN ({_stage_list})),
    proposal_approved_on  TEXT NOT NULL DEFAULT '',
    pdf_approved_on       TEXT NOT NULL DEFAULT '',
    applied_on            TEXT NOT NULL DEFAULT '',
    result                TEXT NOT NULL DEFAULT '',
    next_action           TEXT NOT NULL DEFAULT '',
    notes                 TEXT NOT NULL DEFAULT '',
    updated_at            TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now'))
);

CREATE TABLE IF NOT EXISTS answers (
    id                     INTEGER PRIMARY KEY,
    question               TEXT NOT NULL,
    answer                 TEXT NOT NULL,
    note                   TEXT NOT NULL DEFAULT '',
    source_application_id  TEXT REFERENCES applications(id),
    approved_on            TEXT NOT NULL,
    created_at             TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),
    UNIQUE (question, source_application_id)
);

CREATE TABLE IF NOT EXISTS events (
    id              INTEGER PRIMARY KEY,
    application_id  TEXT REFERENCES applications(id),
    at              TEXT NOT NULL DEFAULT (strftime('%Y-%m-%dT%H:%M:%S', 'now')),
    kind            TEXT NOT NULL,
    detail          TEXT NOT NULL DEFAULT ''
);

-- Postings found by `gigflow discover` (and the re-check of old job lists). Not applications:
-- a lead becomes an application only through intake, on his pick.
CREATE TABLE IF NOT EXISTS leads (
    key          TEXT PRIMARY KEY,          -- source:board:job id, or list:<url>
    source       TEXT NOT NULL,             -- greenhouse, ashby, lever, page, list
    board        TEXT NOT NULL DEFAULT '',
    company      TEXT NOT NULL DEFAULT '',
    title        TEXT NOT NULL DEFAULT '',
    url          TEXT NOT NULL DEFAULT '',
    location     TEXT NOT NULL DEFAULT '',
    remote_rule  TEXT NOT NULL DEFAULT '',
    level        TEXT NOT NULL DEFAULT '',
    posted       TEXT NOT NULL DEFAULT '',
    kind         TEXT NOT NULL DEFAULT '',
    fit          TEXT NOT NULL DEFAULT '',
    variant      TEXT NOT NULL DEFAULT '',
    fit_reason   TEXT NOT NULL DEFAULT '',
    blockers     TEXT NOT NULL DEFAULT '',
    stage        TEXT NOT NULL DEFAULT 'new' CHECK (stage IN ('new', 'kept', 'dropped', 'handled', 'closed')),
    reason       TEXT NOT NULL DEFAULT '',  -- why dropped, handled or closed
    first_seen   TEXT NOT NULL DEFAULT '',
    last_seen    TEXT NOT NULL DEFAULT '',
    closed_on    TEXT NOT NULL DEFAULT '',
    pay          TEXT NOT NULL DEFAULT '',  -- the stated range as read (pay.py), "" when none
    pay_top      REAL NOT NULL DEFAULT 0,   -- its top per year, for sorting (0 when none)
    dismissed_on TEXT NOT NULL DEFAULT '',  -- "Not interested" on the dashboard: discover keeps it out
    app_id       TEXT NOT NULL DEFAULT ''   -- the job made from it on the dashboard
);

-- Marks of a company from a public source (a16z portfolio board), checked again after 30 days.
CREATE TABLE IF NOT EXISTS company_marks (
    company     TEXT PRIMARY KEY,
    mark        TEXT NOT NULL DEFAULT '',
    checked_on  TEXT NOT NULL DEFAULT ''
);

CREATE INDEX IF NOT EXISTS idx_applications_stage ON applications(stage);
CREATE INDEX IF NOT EXISTS idx_leads_board ON leads(source, board);
CREATE INDEX IF NOT EXISTS idx_events_application ON events(application_id);
"""


def connect(path: Path | str) -> sqlite3.Connection:
    """Open (and create if needed) the database."""
    if str(path) != ":memory:":
        Path(path).parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.executescript(SCHEMA)
    _add_columns(conn)
    _update_stage_check(conn)
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    return conn


def _add_columns(conn: sqlite3.Connection) -> None:
    """Add the columns of a newer schema to the tables of an older database (always at the end, as in SCHEMA)."""
    for table in ("postings", "applications", "answers", "events", "leads", "company_marks"):
        have = {r[1] for r in conn.execute(f"PRAGMA table_info({table})")}
        start = SCHEMA.index(f"CREATE TABLE IF NOT EXISTS {table} ")
        body = SCHEMA[SCHEMA.index("(", start) + 1 : SCHEMA.index("\n);", start)]
        for line in body.splitlines():
            line = line.split("--", 1)[0].strip().rstrip(",")
            name = line.split(" ", 1)[0] if line else ""
            if name and name.isidentifier() and name.upper() not in ("UNIQUE", "PRIMARY") and name not in have:
                conn.execute(f"ALTER TABLE {table} ADD COLUMN {line}")


def _update_stage_check(conn: sqlite3.Connection) -> None:
    """Rebuild `applications` if its CHECK constraint is older than STAGES."""
    old = conn.execute("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = 'applications'").fetchone()[0]
    if all(f"'{s}'" in old for s in STAGES):
        return
    start = SCHEMA.index("CREATE TABLE IF NOT EXISTS applications")
    create = SCHEMA[start : SCHEMA.index(";", start)].replace(
        "IF NOT EXISTS applications", "applications_new"
    )
    conn.execute("PRAGMA foreign_keys = OFF")  # other tables point at applications
    try:
        conn.executescript(f"""
            BEGIN;
            {create};
            INSERT INTO applications_new SELECT * FROM applications;
            DROP TABLE applications;
            ALTER TABLE applications_new RENAME TO applications;
            CREATE INDEX idx_applications_stage ON applications(stage);
            COMMIT;
        """)
    finally:
        conn.execute("PRAGMA foreign_keys = ON")


def add_event(conn: sqlite3.Connection, application_id: str | None, kind: str, detail: str = "") -> None:
    conn.execute(
        "INSERT INTO events (application_id, kind, detail) VALUES (?, ?, ?)",
        (application_id, kind, detail),
    )
