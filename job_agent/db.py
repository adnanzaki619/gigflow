"""SQLite data model: postings, applications, answer bank, events."""

from __future__ import annotations

import sqlite3
from pathlib import Path

# Stages of an application (kit WORKFLOW step 6).
STAGES = (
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

SCHEMA_VERSION = 1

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

CREATE INDEX IF NOT EXISTS idx_applications_stage ON applications(stage);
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
    conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")
    return conn


def add_event(conn: sqlite3.Connection, application_id: str | None, kind: str, detail: str = "") -> None:
    conn.execute(
        "INSERT INTO events (application_id, kind, detail) VALUES (?, ?, ?)",
        (application_id, kind, detail),
    )
