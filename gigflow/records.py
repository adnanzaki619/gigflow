"""The records of a sent application (DESIGN section 8), written when he says on the job page that he clicked Submit
himself, and what happens after: the follow-up date and the outcome (interview, offer, rejected, withdrawn).

- tracker row and database: stage `applied`, the date, and a follow-up date 7 days later as the next action;
- `jobs\\<id>\\submitted\\`: the exact PDF of the form, the approved answers (answers.json and answers.txt), the
  Review 2 file and its screenshots (the saved posting is in `archive\\` already);
- an event, and a section in notes.md.

`mark_applied` works from the "Fill the form" stage (`pdf approved`) with or without a Review 2: a form he filled by
hand is recorded the same way, minus the copies of the Review 2. The follow-up date lives in the next action
("follow up on 2026-12-27") and the outcome in the stage and the result ("interview on 2026-12-22"), so the tracker CSV
carries them in its own columns.

Nothing is sent from here: it records what he did.
"""

from __future__ import annotations

import json
import re
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from pathlib import Path

from . import fill
from .db import add_event
from .review import _section_replace, _update_tracker
from .tracker import update_row

APPLIED = "applied"
FOLLOW_UP_DAYS = 7
SUBMITTED = "submitted"
APPLY_FROM = (fill.READY_STAGE,)                     # "Fill the form": the PDF is approved
AFTER_APPLIED = ("applied", "interview", "offer")    # still open: a follow-up date makes sense
OUTCOMES = ("interview", "offer", "rejected", "withdrawn")
CLOSING = ("rejected", "withdrawn")                  # these end the follow-up and go to the archive
FOLLOW = re.compile(r"follow up on (\d{4}-\d{2}-\d{2})")
MAX_NOTE = 2000


class RecordError(Exception):
    pass


@dataclass
class Recorded:
    folder: Path
    follow_up: str
    files: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def run_submitted(conn: sqlite3.Connection, jobs_dir: Path, data_dir: Path, app_id: str, *,
                  now: datetime | None = None) -> Recorded:
    now = now or datetime.now()
    folder = Path(jobs_dir) / app_id
    review = fill.load_review(data_dir, app_id)
    if review is None:
        raise RecordError("No Review 2 for this job: the form was not filled by the agent.")
    if review.get("dry_run"):
        raise RecordError("This Review 2 is a dry run: it is not an application.")
    if review.get("submitted"):
        raise RecordError("This application is recorded as sent already.")
    row = conn.execute("SELECT stage FROM applications WHERE id = ?", (app_id,)).fetchone()
    if row is None or row["stage"] != fill.READY_STAGE:
        raise RecordError(f"The job is at stage '{row['stage'] if row else 'none'}': only a job with the approved PDF "
                          f"('{fill.READY_STAGE}') and a Review 2 can be recorded as sent.")
    today = f"{now:%Y-%m-%d}"
    follow = f"{now + timedelta(days=FOLLOW_UP_DAYS):%Y-%m-%d}"
    out = folder / SUBMITTED
    out.mkdir(exist_ok=True)
    copied: list[str] = []
    sources = [Path(review["pdf"])] if review.get("pdf") else []
    sources += [folder / "answers.json", folder / "answers.txt", fill.review_dir(data_dir, app_id) / "review2.json"]
    sources += [Path(p) for p in review.get("screenshots", [])]
    for src in sources:
        if src.is_file():
            shutil.copy2(src, out / src.name)
            copied.append(src.name)
    next_action = f"follow up on {follow}"
    notes = _update_tracker(Path(jobs_dir).parent / "tracker.csv", app_id,
                            {"Stage": APPLIED, "Applied on": today, "Next action": next_action})
    with conn:
        conn.execute("UPDATE applications SET stage = ?, applied_on = ?, next_action = ?, "
                     "updated_at = strftime('%Y-%m-%dT%H:%M:%S', 'now') WHERE id = ?",
                     (APPLIED, today, next_action, app_id))
        add_event(conn, app_id, "applied", f"he clicked Submit; records in {SUBMITTED}\\; follow up {follow}")
    review.update({"submitted": True, "submitted_on": f"{now:%Y-%m-%d %H:%M}"})
    path = fill.review_dir(data_dir, app_id) / "review2.json"
    path.write_bytes((json.dumps(review, indent=2, ensure_ascii=True) + "\n").encode("utf-8"))
    shutil.copy2(path, out / "review2.json")
    if (folder / "notes.md").is_file():
        _section_replace(folder / "notes.md", "Stage 3: submitted", "\n".join([
            "## Stage 3: submitted", "",
            f"{now:%Y-%m-%d %H:%M}: he clicked Submit on the form ({review.get('url', '')}) after Review 2.",
            f"Records in `{SUBMITTED}\\`: {', '.join(copied) or 'none'}.", f"Follow-up: {follow}.", ""]))
    return Recorded(out, follow, copied, notes)


# --- applied by hand, follow-up, outcome ------------------------------------------------------------

def follow_up_of(next_action: str) -> str:
    """The follow-up date in a next action ("follow up on 2026-12-27"), "" when there is none."""
    m = FOLLOW.search(next_action or "")
    return m.group(1) if m else ""


def follow_up_due(next_action: str, today: date | None = None) -> bool:
    day = follow_up_of(next_action)
    return bool(day) and day <= f"{today or date.today():%Y-%m-%d}"


def default_follow_up(applied_on: date) -> date:
    return applied_on + timedelta(days=FOLLOW_UP_DAYS)


def _day(value: date | str, what: str) -> date:
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value).strip())
    except ValueError:
        raise RecordError(f"Not a date: {what}. Use the date picker, or write it as 2026-12-20.") from None


def _tracker(jobs_dir: Path) -> Path:
    return Path(jobs_dir).parent / "tracker.csv"


def _row(conn: sqlite3.Connection, app_id: str):
    row = conn.execute("SELECT stage, applied_on, next_action, result, notes FROM applications WHERE id = ?",
                       (app_id,)).fetchone()
    if row is None:
        raise RecordError("The job is not in the database.")
    return row


def mark_applied(conn: sqlite3.Connection, jobs_dir: Path, data_dir: Path, app_id: str, *,
                 applied_on: date | str | None = None, note: str = "", now: datetime | None = None) -> Recorded:
    """He applied (clicked Submit himself) on `applied_on` (default today). From the "Fill the form" stage only.

    With a Review 2 of the agent that is not a dry run, the records of `run_submitted` are kept too."""
    now = now or datetime.now()
    day = _day(applied_on, "the applied date") if applied_on not in (None, "") else now.date()
    if day > now.date():
        raise RecordError("The applied date is in the future.")
    note = " ".join((note or "").replace("\x00", "").split())
    if len(note) > MAX_NOTE:
        raise RecordError(f"The note is longer than {MAX_NOTE} characters.")
    row = _row(conn, app_id)
    if row["stage"] not in APPLY_FROM:
        raise RecordError(f"The job is at stage '{row['stage']}': a job can be marked applied from the "
                          f"'{fill.READY_STAGE}' stage (Fill the form) on.")
    review = fill.load_review(data_dir, app_id)
    when = datetime.combine(day, now.time())
    if review is not None and not review.get("dry_run") and not review.get("submitted"):
        rec = run_submitted(conn, jobs_dir, data_dir, app_id, now=when)
    else:
        follow = f"{default_follow_up(day):%Y-%m-%d}"
        next_action = f"follow up on {follow}"
        notes = update_row(_tracker(jobs_dir), app_id,
                           {"Stage": APPLIED, "Applied on": f"{day:%Y-%m-%d}", "Next action": next_action})
        with conn:
            conn.execute("UPDATE applications SET stage = ?, applied_on = ?, next_action = ?, "
                         "updated_at = strftime('%Y-%m-%dT%H:%M:%S', 'now') WHERE id = ?",
                         (APPLIED, f"{day:%Y-%m-%d}", next_action, app_id))
            add_event(conn, app_id, "applied", f"on {day:%Y-%m-%d}, form filled by hand; follow up {follow}")
        folder = Path(jobs_dir) / app_id
        if (folder / "notes.md").is_file():
            _section_replace(folder / "notes.md", "Stage 3: submitted", "\n".join([
                "## Stage 3: submitted", "", f"{day:%Y-%m-%d}: he clicked Submit on the form himself (recorded on the "
                f"dashboard).", f"Follow-up: {follow}.", ""]))
        rec = Recorded(folder, follow, [], notes)
    if note:
        text = (row["notes"] + "; " if row["notes"] else "") + f"Applied {day:%Y-%m-%d}: {note}"
        with conn:
            conn.execute("UPDATE applications SET notes = ? WHERE id = ?", (text, app_id))
        rec.notes += update_row(_tracker(jobs_dir), app_id, {"Notes": text})
    return rec


def set_follow_up(conn: sqlite3.Connection, jobs_dir: Path, app_id: str, day: date | str | None) -> list[str]:
    """Change the follow-up date of an applied job (None or "" removes it). Returns notes."""
    row = _row(conn, app_id)
    if row["stage"] not in AFTER_APPLIED:
        raise RecordError("A follow-up date is set after applying, while the job is open (applied, interview, offer).")
    follow = f"{_day(day, 'the follow-up date'):%Y-%m-%d}" if day not in (None, "") else ""
    next_action = f"follow up on {follow}" if follow else ""
    with conn:
        conn.execute("UPDATE applications SET next_action = ?, updated_at = strftime('%Y-%m-%dT%H:%M:%S', 'now') "
                     "WHERE id = ?", (next_action, app_id))
        add_event(conn, app_id, "follow-up", f"set to {follow}" if follow else "removed")
    return update_row(_tracker(jobs_dir), app_id, {"Next action": next_action})


def set_outcome(conn: sqlite3.Connection, jobs_dir: Path, app_id: str, outcome: str,
                on: date | str | None = None) -> list[str]:
    """Record what came of an application: interview, offer, rejected or withdrawn, on a date (default today);
    "applied" goes back to no answer yet. Rejected and withdrawn end the follow-up, and so does an interview or offer
    when the follow-up date has come; going back to "applied" restores it."""
    if outcome not in (*OUTCOMES, APPLIED):
        raise RecordError(f"Unknown outcome: {outcome}.")
    day = _day(on, "the date") if on not in (None, "") else date.today()
    if day > date.today():
        raise RecordError("The date is in the future.")
    row = _row(conn, app_id)
    if row["stage"] not in (APPLIED, *OUTCOMES):
        raise RecordError("An outcome is recorded only after the job is marked applied.")
    if row["applied_on"] and day < _day(row["applied_on"], "the applied date"):
        raise RecordError("The outcome date cannot be before the application date.")
    if row["stage"] == outcome:
        raise RecordError(f"The job is at {outcome} already.")
    next_action = row["next_action"]
    if outcome in CLOSING or (outcome != APPLIED and follow_up_due(next_action, day)):
        next_action = ""  # the answer came: a follow-up that was due is done (a later one stays)
    elif outcome == APPLIED and not next_action:
        for event in conn.execute("SELECT kind, detail FROM events WHERE application_id = ? "
                                  "AND kind IN ('outcome', 'follow-up') "
                                  "ORDER BY id DESC", (app_id,)):
            if event["kind"] == "follow-up":
                break  # an explicit edit supersedes all reminders saved before it
            m = re.search(r"; next action was: (.*)$", event["detail"])
            if m:
                next_action = m.group(1)
                break
    result = "" if outcome == APPLIED else f"{outcome} on {day:%Y-%m-%d}"
    detail = f"{row['stage']} -> {outcome} on {day:%Y-%m-%d}" + \
        (f"; next action was: {row['next_action']}" if row["next_action"] and next_action != row["next_action"] else "")
    with conn:
        conn.execute("UPDATE applications SET stage = ?, result = ?, next_action = ?, "
                     "updated_at = strftime('%Y-%m-%dT%H:%M:%S', 'now') WHERE id = ?",
                     (outcome, result, next_action, app_id))
        add_event(conn, app_id, "outcome", detail)
    return update_row(_tracker(jobs_dir), app_id, {"Stage": outcome, "Result": result, "Next action": next_action})


def history(conn: sqlite3.Connection, app_id: str) -> list[dict[str, str]]:
    """What happened after applying, oldest first: [{"at", "kind", "detail"}] (applied, follow-up, outcome)."""
    return [dict(r) for r in conn.execute(
        "SELECT at, kind, detail FROM events WHERE application_id = ? AND kind IN ('applied', 'follow-up', 'outcome') "
        "ORDER BY id", (app_id,))]
