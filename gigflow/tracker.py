"""Import and export of the tracker CSV (all fields quoted, CRLF line ends).

What happens after applying travels in the tracker's own columns: "Applied on", the follow-up date in "Next action"
("follow up on 2026-12-27"), the outcome in "Stage" and "Result" ("interview on 2026-12-22"). The leads marked
"Not interested" on the dashboard are not applications: they go to a file next to the tracker,
`<tracker>.dismissed-leads.csv`, written by the export when there are any and read by the import when it is there.
"""

from __future__ import annotations

import csv
import io
import re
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
DISMISSED_HEADER = ["Key", "Company", "Title", "URL", "Dismissed on"]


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


def dismissed_path(path: Path) -> Path:
    """The file of the leads marked Not interested, next to a tracker CSV."""
    return Path(path).with_name(Path(path).stem + ".dismissed-leads.csv")


def import_csv(conn: sqlite3.Connection, path: Path) -> int:
    """Insert or update every tracker row (the application id is also the posting id), and the leads marked
    Not interested from the file next to it, if there is one."""
    rows = read_rows(path)
    dismissed = _read_dismissed(dismissed_path(path))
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
        for d in dismissed:
            conn.execute(
                """INSERT INTO leads (key, source, company, title, url, stage, dismissed_on, first_seen, last_seen)
                   VALUES (:key, :source, :company, :title, :url, 'kept', :on, :on, :on)
                   ON CONFLICT(key) DO UPDATE SET dismissed_on = excluded.dismissed_on""",
                {"key": d["Key"], "source": d["Key"].split(":", 1)[0], "company": d["Company"], "title": d["Title"],
                 "url": d["URL"], "on": d["Dismissed on"]})
    return len(rows)


def _read_dismissed(path: Path) -> list[dict[str, str]]:
    if not path.is_file():
        return []
    with path.open("r", encoding="utf-8-sig", newline="") as f:
        reader = csv.DictReader(f)
        if reader.fieldnames != DISMISSED_HEADER:
            raise TrackerError(f"Unexpected columns in {path.name}: {reader.fieldnames}")
        rows = [dict(r) for r in reader]
    for r in rows:
        if not r["Key"].strip() or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", r["Dismissed on"].strip()):
            raise TrackerError(f"{path.name}: a row needs a key and a date (YYYY-MM-DD): {r['Key']!r}")
    return rows


def dismissed_rows(conn: sqlite3.Connection) -> list[list[str]]:
    return [list(r) for r in conn.execute(
        "SELECT key, company, title, url, dismissed_on FROM leads WHERE dismissed_on != '' ORDER BY dismissed_on, key")]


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
    """Write the tracker CSV, and the leads marked Not interested next to it (only when there are any; an old
    file of them is brought up to date, emptied if none is left). Returns the number of tracker rows."""
    text = export_text(conn)
    with Path(path).open("w", encoding="utf-8", newline="") as f:
        f.write(text)
    dismissed, side = dismissed_rows(conn), dismissed_path(path)
    if dismissed or side.is_file():
        buf = io.StringIO()
        writer = csv.writer(buf, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
        writer.writerow(DISMISSED_HEADER)
        writer.writerows(dismissed)
        side.write_bytes(buf.getvalue().encode("utf-8"))
    return text.count("\r\n") - 1
