"""`gigflow jobs`, `gigflow next <job>` and the job ids the commands accept (exact, or a unique prefix).

The stage names and next steps come from the dashboard's own wording map, so the terminal and the queue say the
same thing. No model call, no network.
"""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

from . import db, ui
from .config import ConfigError, Settings
from .fit import JOB_ID


class JobNotFound(Exception):
    pass


def jobs_dir_of(s: Settings, jobs_dir: Path | None = None) -> Path:
    if jobs_dir:
        return Path(jobs_dir).resolve()
    if s.job_search_root is None:
        from .config import NO_WORKSPACE

        raise ConfigError(NO_WORKSPACE)
    return s.job_search_root / "applications" / "jobs"


def known_ids(conn: sqlite3.Connection, jobs: Path) -> list[str]:
    """Every job id: the database rows (newest first), then job folders the database does not know."""
    ids = [r["id"] for r in conn.execute("SELECT id FROM applications ORDER BY updated_at DESC, id")]
    if jobs.is_dir():
        ids += sorted(p.name for p in jobs.iterdir() if p.is_dir() and JOB_ID.fullmatch(p.name) and p.name not in ids)
    return ids


def resolve(given: str, ids: list[str]) -> str:
    """The id itself, or the one id that starts with it. Otherwise JobNotFound with a message that helps."""
    if given in ids:
        return given
    matches = [i for i in ids if i.startswith(given)]
    if len(matches) == 1:
        return matches[0]
    if matches:
        raise JobNotFound(f"Job '{given}' matches {len(matches)} jobs: {', '.join(matches[:6])}"
                          f"{', ...' if len(matches) > 6 else ''}. Give more of the id.")
    if not ids:
        raise JobNotFound(f"No job '{given}': there are no jobs yet. Create one with: gigflow intake <url>")
    shown = ", ".join(ids[:5]) + (f", ... ({len(ids)} in all)" if len(ids) > 5 else "")
    raise JobNotFound(f"No job '{given}'. Known jobs: {shown} (gigflow jobs). Create one with: gigflow intake <url>")


def _rows(s: Settings, jobs: Path) -> list[dict[str, Any]]:
    from .web import data  # the dashboard's data layer: no web server is imported

    if not s.db_path.is_file():
        return []
    return data.list_jobs(db.connect(s.db_path), jobs, s.data_dir)


def print_jobs(s: Settings, jobs_dir: Path | None = None, show_all: bool = False) -> int:
    jobs = jobs_dir_of(s, jobs_dir)
    rows = _rows(s, jobs)
    if not show_all:
        hidden = sum(1 for r in rows if r["group"] == "archived")
        rows = [r for r in rows if r["group"] != "archived"]
    else:
        hidden = 0
    if not rows:
        print("No jobs yet. Create one with: gigflow intake <url>" if not hidden
              else f"No open jobs ({hidden} archived: gigflow jobs --all).")
        return 0
    width = min(max(len(r["id"]) for r in rows), 48)
    print(f"{'JOB':<{width}}  {'COMPANY':<18} {'TITLE':<28} {'STAGE':<17} {'NEXT STEP':<30} AGE")
    for r in rows:
        needs = r["group"] == "needs"
        cell = f"{('NEEDS YOU: ' if needs else '') + r['step']:<30}"
        if needs:
            cell = cell.replace("NEEDS YOU", ui.word("NEEDS YOU"), 1)
        print(f"{r['id'][:width]:<{width}}  {(r['company'] or '-')[:18]:<18} {(r['title'] or '-')[:28]:<28} "
              f"{r['label'][:17]:<17} {cell} {r['age']}")
    if hidden:
        print(f"({hidden} archived not shown: gigflow jobs --all)")
    print("Next steps for one job: gigflow next <job>")
    return 0


def approval_steps(job_id: str) -> list[str]:
    return ["gigflow serve   (Review changes on the job's page), or",
            f"gigflow job approve {job_id} --changes <numbers>   (choose reviewed changes, separated by commas)"]


def next_step(s: Settings, job_id: str, jobs_dir: Path | None = None) -> tuple[str, list[str]]:
    """(where the job stands, the commands to run next)."""
    jobs = jobs_dir_of(s, jobs_dir)
    row = next((r for r in _rows(s, jobs) if r["id"] == job_id), None)
    folder = jobs / job_id
    if row is None:
        if (folder / "posting.md").is_file():
            return "a job folder the database does not know", [f"gigflow job retry {job_id}"]
        return "unknown", ["gigflow intake <url>"]
    stage, label = row["stage"], row["label"]
    where = f"{label} ({stage})" if label.lower() != stage else label
    if row.get("needs_text"):
        return where, [f"paste the text of the posting into {ui.rel(folder / 'posting.md', s.job_search_root)}",
                       f"gigflow job retry {job_id}"]
    if stage in ("intake", "analysis"):
        cmds = [f"gigflow job prepare {job_id}   (fit, changes, answers, preview: model calls)"]
        if stage == "intake":
            cmds.append(f"or only the fit check: gigflow job fit {job_id}   (one model call)")
        return where, cmds
    if stage == "proposal sent":
        if row.get("has_package"):
            return where, approval_steps(job_id)
        return where, [f"gigflow job prepare {job_id}"]
    if stage == "proposal approved":
        return where, ["gigflow serve   (Check the PDF build status on the job's page)"]
    if stage == "pdf sent":
        return where, ["gigflow serve   (Check final PDF on the job's page)"]
    if stage == "pdf approved":
        if row["group"] == "needs":
            return where, ["gigflow serve   (Check filled form), submit the form yourself, then:",
                           f"gigflow job applied {job_id}"]
        return where, [f"gigflow job fill {job_id}   (fills the form in Chrome, never submits)",
                       f"after you submit it yourself: gigflow job applied {job_id}"]
    if stage in ("applied", "interview", "offer"):
        step = row["step"]
        return where + (f"; {step}" if step != label else ""), [
            f"gigflow job outcome {job_id} interview|offer|rejected|withdrawn   (when you hear back)"]
    return where, ["nothing left to do"]


def print_next(s: Settings, job_id: str, jobs_dir: Path | None = None) -> int:
    where, cmds = next_step(s, job_id, jobs_dir)
    print(f"{job_id}: {where}")
    print("Next: " + cmds[0])
    for c in cmds[1:]:
        print("      " + c)
    return 0
