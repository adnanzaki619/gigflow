"""The records of a sent application (DESIGN section 8), written when he says on the Review 2 card that he
clicked Submit himself.

- tracker row and database: stage `applied`, the date, and a follow-up date 7 days later as the next action;
- `jobs\\<id>\\submitted\\`: the exact PDF of the form, the approved answers (answers.json and answers.txt), the
  Review 2 file and its screenshots (the saved posting is in `archive\\` already);
- an event, and a section in notes.md.

Nothing is sent from here: it records what he did.
"""

from __future__ import annotations

import json
import shutil
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime, timedelta
from pathlib import Path

from . import fill
from .db import add_event
from .review import _section_replace, _update_tracker

APPLIED = "applied"
FOLLOW_UP_DAYS = 7
SUBMITTED = "submitted"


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
