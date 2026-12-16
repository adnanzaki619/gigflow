"""Import and export of the tracker CSV (all fields quoted, CRLF line ends)."""

from __future__ import annotations

import csv
import io
import sqlite3
from pathlib import Path

from .db import STAGES, add_event

# CSV column -> (table, column)
COLUMNS: list[tuple[str, str, str]] = [
    ("ID", "applications", "id"),
    ("Company", "postings", "company"),
    ("Title", "postings", "title"),
    ("URL", "postings", "url"),
    ("Location", "postings", "location"),
    ("Variant", "applications", "variant"),
    ("Fit", "applications", "fit"),
    ("Found on", "postings", "found_on"),
    ("Closes", "postings", "closes"),
    ("Stage", "applications", "stage"),
    ("Proposal approved on", "applications", "proposal_approved_on"),
    ("PDF approved on", "applications", "pdf_approved_on"),
    ("Applied on", "applications", "applied_on"),
    ("Result", "applications", "result"),
    ("Next action", "applications", "next_action"),
    ("Notes", "applications", "notes"),
]
HEADER = [c[0] for c in COLUMNS]


class TrackerError(Exception):
    pass


def read_rows(path: Path) -> list[dict[str, str]]:
    with Path(path).open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != HEADER:
            raise TrackerError(f"Unexpected tracker columns: {reader.fieldnames}")
        return [dict(row) for row in reader]


def update_row(path: Path, app_id: str, values: dict[str, str]) -> list[str]:
    """Set columns of the row(s) of one job in a tracker CSV. Returns notes (empty when it worked)."""
    path = Path(path)
    if not path.is_file():
        return [f"{path.name} not found: not updated."]
    try:
        rows = read_rows(path)
    except (OSError, TrackerError) as e:
        return [f"{path.name} not updated: {e}"]
    found = [r for r in rows if r["ID"] == app_id]
    if not found:
        return [f"No row for this job in {path.name}."]
    for row in found:
        row.update(values)
    buf = io.StringIO()
    writer = csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    writer.writerow(HEADER)
    writer.writerows([[r[h] for h in HEADER] for r in rows])
    try:
        path.write_bytes(buf.getvalue().encode("utf-8"))
    except OSError as e:
        return [f"{path.name} not updated (open in another program?): {e}"]
    return []


def import_csv(conn: sqlite3.Connection, path: Path) -> int:
    """Insert or update every tracker row. The application id is also the posting id."""
    rows = read_rows(path)
    with conn:
        for row in rows:
            app_id = row["ID"].strip()
            if not app_id:
                raise TrackerError("A tracker row has no ID")
            if row["Stage"] not in STAGES:
                raise TrackerError(f"{app_id}: unknown stage {row['Stage']!r}")
            posting = {col: row[name] for name, table, col in COLUMNS if table == "postings"}
            conn.execute(
                """INSERT INTO postings (id, company, title, url, location, found_on, closes)
                   VALUES (:id, :company, :title, :url, :location, :found_on, :closes)
                   ON CONFLICT(id) DO UPDATE SET company=excluded.company, title=excluded.title,
                     url=excluded.url, location=excluded.location, found_on=excluded.found_on,
                     closes=excluded.closes""",
                {"id": app_id, **posting},
            )
            app = {col: row[name] for name, table, col in COLUMNS if table == "applications"}
            app["id"] = app_id
            existed = conn.execute("SELECT 1 FROM applications WHERE id = ?", (app_id,)).fetchone()
            conn.execute(
                """INSERT INTO applications (id, posting_id, variant, fit, stage, proposal_approved_on,
                     pdf_approved_on, applied_on, result, next_action, notes)
                   VALUES (:id, :id, :variant, :fit, :stage, :proposal_approved_on, :pdf_approved_on,
                     :applied_on, :result, :next_action, :notes)
                   ON CONFLICT(id) DO UPDATE SET variant=excluded.variant, fit=excluded.fit,
                     stage=excluded.stage, proposal_approved_on=excluded.proposal_approved_on,
                     pdf_approved_on=excluded.pdf_approved_on, applied_on=excluded.applied_on,
                     result=excluded.result, next_action=excluded.next_action, notes=excluded.notes,
                     updated_at=strftime('%Y-%m-%dT%H:%M:%S', 'now')""",
                app,
            )
            add_event(conn, app_id, "imported" if not existed else "reimported", f"from {Path(path).name}")
    return len(rows)


def export_rows(conn: sqlite3.Connection) -> list[list[str]]:
    select = ", ".join(f"{'p' if t == 'postings' else 'a'}.{c}" for _, t, c in COLUMNS)
    cur = conn.execute(
        f"SELECT {select} FROM applications a JOIN postings p ON p.id = a.posting_id ORDER BY a.rowid"
    )
    return [list(r) for r in cur.fetchall()]


def export_text(conn: sqlite3.Connection) -> str:
    buf = io.StringIO()
    writer = csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
    writer.writerow(HEADER)
    writer.writerows(export_rows(conn))
    return buf.getvalue()


def export_csv(conn: sqlite3.Connection, path: Path) -> int:
    text = export_text(conn)
    with Path(path).open("w", encoding="utf-8", newline="") as f:
        f.write(text)
    return text.count("\r\n") - 1
