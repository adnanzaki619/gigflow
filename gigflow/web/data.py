"""What the dashboard reads and changes: the queue (database), the Review 1 package of a job, small actions.

Reading never touches a file. The actions that change data are `edit_answer` (a form answer draft, before
approval), `skip_job` and its undo `restore_job`; approving is done by `review.run_approve`, the code of
`gigflow approve`, and going back from the final PDF by `review.run_back_to_review`.
"""

from __future__ import annotations

import json
import os
import re
import sqlite3
from datetime import date
from pathlib import Path
from typing import Any

from .. import keywords, records, review
from . import view
from ..db import add_event
from ..fit import JOB_ID
from ..intake import NEXT_TEXT
from ..tracker import HEADER, update_row

REVIEW_STAGE = review.REVIEW_STAGE
SKIP_STAGE = "closed"  # the stage list has no "skipped": `closed` plus the result below is the closest
SKIP_RESULT = "skipped by you"
SKIPPABLE = ("intake", "analysis", "proposal sent", "proposal approved", "pdf sent", "pdf approved")
MAX_ANSWER = 20000


class DataError(Exception):
    """A refused action, with a message for the person."""


def valid_id(app_id: str) -> bool:
    return bool(JOB_ID.fullmatch(app_id))


def job_folder(jobs_dir: Path, app_id: str) -> Path:
    if not valid_id(app_id):
        raise DataError("Not a job id.")
    folder = Path(jobs_dir) / app_id
    if not folder.is_dir():
        raise DataError("No such job folder.")
    return folder


# --- the queue ------------------------------------------------------------------------------

def list_jobs(conn: sqlite3.Connection, jobs_dir: Path, data_dir: Path | None = None,
              today: date | None = None) -> list[dict[str, Any]]:
    """Every job with where it stands (`view.status`), its age, and the facts of its row.

    Sorted by group (needs you, in progress, applied, archived), newest first inside each group."""
    rows = conn.execute(
        "SELECT a.id, a.stage, a.fit, a.variant, a.result, a.next_action, a.applied_on, a.updated_at, "
        "COALESCE(p.company, '') AS company, COALESCE(p.title, '') AS title, COALESCE(p.location, '') AS location "
        "FROM applications a LEFT JOIN postings p ON p.id = a.posting_id ORDER BY a.updated_at DESC, a.id"
    ).fetchall()
    jobs = []
    for r in rows:
        folder = Path(jobs_dir) / r["id"]
        has_package = (folder / "review1.json").is_file()
        job = dict(r)
        job["has_package"] = has_package
        job["needs_review"] = has_package and r["stage"] == REVIEW_STAGE
        job["skipped"] = r["stage"] == SKIP_STAGE and r["result"] == SKIP_RESULT
        # Intake ran but posting.md has no text: he pastes it in, then `gigflow retry <id>` carries on.
        job["needs_text"] = r["stage"] == "intake" and r["next_action"] == NEXT_TEXT
        job["retry_command"] = f"gigflow retry {r['id']}" if job["needs_text"] else ""
        package = _load(folder / "review1.json") if has_package and r["stage"] in ("analysis", REVIEW_STAGE) else {}
        review2 = load_review2(data_dir, r["id"]) if r["stage"] == "pdf approved" else None
        job.update(view.status(r["stage"], skipped=job["skipped"], has_package=has_package,
                               eligible=package.get("eligible"), needs_text=job["needs_text"], review2=review2,
                               changes=len(package.get("changes", []) or []),
                               open_answers=len(open_answers(package)) if package else 0, result=r["result"] or "",
                               follow_up=records.follow_up_of(r["next_action"]), today=today))
        job["age"] = view.age(r["updated_at"], today)
        job["fit_tone"] = view.FIT_TONES.get(r["fit"] or "", "neutral")
        jobs.append(job)
    order = [key for key, _ in view.GROUPS]
    jobs.sort(key=lambda j: order.index(j["group"]))  # stable: newest first inside each group
    return jobs


def queue_groups(jobs: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """The groups of the queue that have jobs, in order: [{"key", "heading", "jobs"}]."""
    return [{"key": key, "heading": heading, "jobs": [j for j in jobs if j["group"] == key]}
            for key, heading in view.GROUPS if any(j["group"] == key for j in jobs)]


# --- the card ---------------------------------------------------------------------------------

def _load(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def safe_link(url: str) -> str:
    """Only web links become links: the text of a posting is not trusted."""
    return url if re.match(r"(?i)https?://[^\s<>\"']+$", url or "") else ""


def load_review2(data_dir: Path | None, app_id: str) -> dict[str, Any] | None:
    """The Review 2 package of the form filler, shaped for the card (counts, groups), or None."""
    if data_dir is None:
        return None
    from .. import fill  # reads files only: the browser library is imported only when a browser opens

    r = fill.load_review(data_dir, app_id)
    if r is None:
        return None
    fields = [f for f in r.get("fields", []) if isinstance(f, dict)]
    r["fields"] = fields
    r["counts"] = {k: sum(1 for f in fields if f.get("status") == k) for k in ("filled", "mismatch", "stopped", "left")}
    r["shots"] = [n for n in range(1, len(r.get("screenshots", [])) + 1)]
    r["needs"] = [s for s in r.get("stops", []) if s.get("kind") not in ("consent", "file")]
    r["files"] = [s for s in r.get("stops", []) if s.get("kind") == "file"]
    return r


def load_card(conn: sqlite3.Connection, jobs_dir: Path, app_id: str, data_dir: Path | None = None) -> dict[str, Any]:
    """Everything the job page shows: the facts of the job (database), its Review 1 package if there is one
    (`has_package`), where it stands (`status`) and what it asks of him (`needs`)."""
    if not valid_id(app_id):
        raise DataError("Not a job id.")
    row = conn.execute(
        "SELECT a.stage, a.result, a.next_action, a.pdf_approved_on, a.applied_on, a.notes, a.fit, a.variant, "
        "COALESCE(p.company, '') AS company, COALESCE(p.title, '') AS title, COALESCE(p.location, '') AS location, "
        "COALESCE(p.url, '') AS url FROM applications a LEFT JOIN postings p ON p.id = a.posting_id "
        "WHERE a.id = ?", (app_id,)).fetchone()
    if row is None:
        raise DataError("The job is not in the database.")
    folder = Path(jobs_dir) / app_id
    if not folder.is_dir() and row["stage"] not in (records.APPLIED, *records.OUTCOMES):
        raise DataError("No such job folder.")
    card = _load(folder / "review1.json")
    card["has_package"] = bool(card.get("job"))
    if card["has_package"]:
        card["keywords"] = keywords.for_package(card, folder)
    card["live_stage"] = row["stage"]
    card["pdf_approved_on"] = row["pdf_approved_on"]
    card["skipped"] = row["stage"] == SKIP_STAGE and row["result"] == SKIP_RESULT
    card["result"] = row["result"] or ""
    card["needs_text"] = row["stage"] == "intake" and row["next_action"] == NEXT_TEXT
    card["retry_command"] = f"gigflow retry {app_id}" if card["needs_text"] else ""
    # The header comes from the database when the package does not say it (no package yet, or an old one).
    for key, column in (("company", "company"), ("title", "title"), ("location", "location"), ("fit", "fit"),
                        ("variant", "variant"), ("link", "url")):
        card[key] = card.get(key) or row[column] or ""
    card["link"] = safe_link(str(card["link"]))
    card["fit_tone"] = view.FIT_TONES.get(card["fit"], "neutral")
    card["open"] = card["has_package"] and row["stage"] == REVIEW_STAGE and card.get("eligible") is not False
    card["skippable"] = row["stage"] in SKIPPABLE
    build = card.get("build") if isinstance(card.get("build"), dict) else None
    card["build"] = build
    adds = set(build.get("changes_that_add_lines", [])) if build else set()
    card.setdefault("changes", [])
    card.setdefault("answers", [])
    for c in card["changes"]:
        c["adds_line"] = c.get("n") in adds
    proposal = _load(folder / "proposal.json")
    card["approved_changes"] = proposal.get("approved_changes") if proposal.get("approved") else None
    card["skipped_changes"] = proposal.get("skipped_changes", []) if proposal.get("approved") else []
    card["approved_on"] = proposal.get("approved_on", "")
    card["open_answers"] = open_answers(card) if card["has_package"] else []
    open_numbers = {a["n"] for a in card["open_answers"]}
    for a in card["answers"]:
        a["is_file"] = a.get("kind") == "file" or str(a.get("answer", "")).startswith(review.FILE_ANSWER)
        a["editable"] = card["open"] and not a["is_file"]
        text = str(a.get("answer", ""))
        a["long"] = a.get("kind") in ("long", "textarea") or int(a.get("limit") or 0) > 200 or "\n" in text \
            or len(text) > 80
        a["start_open"] = a["editable"] and a.get("n") in open_numbers and not text.strip()
    card["review2"] = load_review2(data_dir, app_id)
    card["status"] = view.status(row["stage"], skipped=card["skipped"], has_package=card["has_package"],
                                 eligible=card.get("eligible"), needs_text=card["needs_text"], review2=card["review2"],
                                 changes=len(card["changes"]), open_answers=len(card["open_answers"]),
                                 result=card["result"], follow_up=records.follow_up_of(row["next_action"]))
    card["applied_on"] = row["applied_on"]
    card["follow_up"] = records.follow_up_of(row["next_action"])
    card["follow_up_due"] = records.follow_up_due(row["next_action"])
    card["follow_up_default"] = f"{records.default_follow_up(date.fromisoformat(row['applied_on'])):%Y-%m-%d}" \
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", row["applied_on"] or "") else ""
    card["can_apply"] = row["stage"] in records.APPLY_FROM
    card["after_applied"] = row["stage"] in (records.APPLIED, *records.OUTCOMES)
    card["history"] = records.history(conn, app_id) if card["after_applied"] else []
    card["notes"] = row["notes"] if card["after_applied"] else ""
    card["today"] = f"{date.today():%Y-%m-%d}"
    card["needs"] = view.needs_list(card) if card["open"] else []
    card["files"] = {
        "preview_page": newest(folder / review.PREVIEW, "page-*.png") is not None,
        "preview_pdf": newest(folder / review.PREVIEW, "*.pdf") is not None,
        "final_page": newest(folder, "page-*.png") is not None,
        "final_pdf": newest(folder, "*.pdf") is not None,
    }
    return card


def open_answers(card: dict[str, Any]) -> list[dict[str, Any]]:
    """The form answers that still need him: a "needs you" entry, or a required text answer that is empty.

    One entry per field, in the order of the form: {"n", "field", "reason"}."""
    by_n: dict[int, dict[str, Any]] = {}
    answers = {a.get("n"): a for a in card.get("answers", []) if isinstance(a, dict)}
    for x in card.get("needs_person", []) or []:
        if not isinstance(x, dict):
            continue
        n = x.get("n")
        a = answers.get(n)
        if a is not None and str(a.get("answer", "")).strip() and not a.get("needs_person"):
            continue  # answered since the package was made
        by_n.setdefault(n, {"n": n, "field": x.get("field", ""), "reason": x.get("reason", "")})
    for n, a in answers.items():
        if a.get("kind") == "file" or str(a.get("answer", "")).startswith(review.FILE_ANSWER):
            continue
        if a.get("needs_person") or (a.get("required") and not str(a.get("answer", "")).strip()):
            by_n.setdefault(n, {"n": n, "field": a.get("field", ""),
                                "reason": a.get("needs_person") or "required, and still empty"})
    return sorted(by_n.values(), key=lambda x: (x["n"] is None, x["n"] or 0))


def newest(folder: Path, pattern: str) -> Path | None:
    """The newest file of a pattern in a folder (a picture or a PDF of a build); None if there is none."""
    try:
        found = [p for p in Path(folder).glob(pattern) if p.is_file()]
    except OSError:
        return None
    return max(found, key=lambda p: p.stat().st_mtime) if found else None


FILE_KINDS = {
    "preview-page": (review.PREVIEW, "page-*.png", "image/png"),
    "preview-pdf": (review.PREVIEW, "*.pdf", "application/pdf"),
    "final-page": ("", "page-*.png", "image/png"),
    "final-pdf": ("", "*.pdf", "application/pdf"),
}


def job_file(jobs_dir: Path, app_id: str, kind: str) -> tuple[Path, str] | None:
    """A build picture or PDF of a job. Only these four kinds are served, found by pattern in the job folder."""
    if kind not in FILE_KINDS:
        return None
    sub, pattern, media = FILE_KINDS[kind]
    folder = job_folder(jobs_dir, app_id)
    found = newest(folder / sub if sub else folder, pattern)
    return (found, media) if found else None


# --- actions that change a file --------------------------------------------------------------

def _write_json_atomic(path: Path, data: dict[str, Any]) -> None:
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes((json.dumps(data, indent=2, ensure_ascii=True) + "\n").encode("utf-8"))
    os.replace(tmp, path)


def _clean_text(text: str) -> str:
    text = text.replace("\r\n", "\n").replace("\r", "\n").replace("\x00", "").strip()
    if len(text) > MAX_ANSWER:
        raise DataError(f"The answer is longer than {MAX_ANSWER} characters.")
    return text


def edit_answer(conn: sqlite3.Connection, jobs_dir: Path, app_id: str, n: int, text: str) -> None:
    """Replace the draft of form field `n` in answers.json and review1.json (before approval only).

    A text he writes ends the "needs you" entry of the field. The flags stay: they were raised on the draft.
    """
    folder = job_folder(jobs_dir, app_id)
    row = conn.execute("SELECT stage FROM applications WHERE id = ?", (app_id,)).fetchone()
    if row is None or row["stage"] != REVIEW_STAGE:
        raise DataError("Answers can be edited only while the changes wait for your review.")
    answers_path, review_path = folder / "answers.json", folder / "review1.json"
    answers, package = _load(answers_path), _load(review_path)
    if not answers.get("fields") or not package.get("answers"):
        raise DataError("The job has no form answers.")
    if answers.get("approved") is True:
        raise DataError("The answers are approved already.")
    text = _clean_text(text)

    def change(rows: list[dict[str, Any]]) -> bool:
        for f in rows:
            if f.get("n") == n:
                limit = int(f.get("limit") or 0)
                if limit and len(text) > limit:
                    raise DataError(f"The form takes at most {limit} characters for this field; your text has {len(text)}.")
                if f.get("kind") == "file" or str(f.get("answer", "")).startswith(review.FILE_ANSWER):
                    raise DataError("The resume file is not a text: it cannot be edited here.")
                f["answer"] = text
                f["edited_by_you"] = True
                f["flags"] = [x for x in f.get("flags", []) if "the form takes at most" not in x]
                if text:
                    f["needs_person"] = ""
                return True
        return False

    if not change(answers["fields"]) or not change(package["answers"]):
        raise DataError(f"There is no form field {n}.")
    if text:
        for doc in (answers, package):
            doc["needs_person"] = [x for x in doc.get("needs_person", []) if x.get("n") != n]
    _write_json_atomic(answers_path, answers)
    _write_json_atomic(review_path, package)
    with conn:
        add_event(conn, app_id, "answer edited", f"field {n}")  # the text itself stays out of the event log


def skip_job(conn: sqlite3.Connection, root: Path, jobs_dir: Path, app_id: str) -> list[str]:
    """Close a job that he does not want: stage `closed`, result "skipped by you". Returns notes."""
    job_folder(jobs_dir, app_id)
    row = conn.execute("SELECT stage, next_action FROM applications WHERE id = ?", (app_id,)).fetchone()
    if row is None:
        raise DataError("The job is not in the database.")
    if row["stage"] not in SKIPPABLE:
        raise DataError(f"A job at stage '{row['stage']}' cannot be skipped.")
    detail = f"from stage {row['stage']}" + (f"; next action: {row['next_action']}" if row["next_action"] else "")
    with conn:
        conn.execute(
            "UPDATE applications SET stage = ?, result = ?, next_action = '', "
            "updated_at = strftime('%Y-%m-%dT%H:%M:%S', 'now') WHERE id = ?", (SKIP_STAGE, SKIP_RESULT, app_id))
        add_event(conn, app_id, "skipped", detail)
    tracker_csv = Path(jobs_dir).parent / "tracker.csv"
    notes: list[str] = []
    if tracker_csv.is_file():
        notes = update_row(tracker_csv, app_id, {"Stage": SKIP_STAGE, "Result": SKIP_RESULT, "Next action": ""})
    return notes


def restore_job(conn: sqlite3.Connection, jobs_dir: Path, app_id: str) -> tuple[str, list[str]]:
    """Undo `skip_job`: the job goes back to the stage it was skipped from. Returns (stage, notes)."""
    job_folder(jobs_dir, app_id)
    row = conn.execute("SELECT stage, result FROM applications WHERE id = ?", (app_id,)).fetchone()
    if row is None:
        raise DataError("The job is not in the database.")
    if row["stage"] != SKIP_STAGE or row["result"] != SKIP_RESULT:
        raise DataError("Only a job that you skipped can be restored.")
    event = conn.execute("SELECT detail FROM events WHERE application_id = ? AND kind = 'skipped' "
                         "ORDER BY id DESC LIMIT 1", (app_id,)).fetchone()
    m = re.match(r"from stage (.+?)(?:; next action: (.*))?$", event["detail"] if event else "")
    if not m or m.group(1) not in SKIPPABLE:
        raise DataError("The stage before the skip is not on record, so the job cannot be restored here.")
    stage, next_action = m.group(1), m.group(2) or ""
    with conn:
        conn.execute(
            "UPDATE applications SET stage = ?, result = '', next_action = ?, "
            "updated_at = strftime('%Y-%m-%dT%H:%M:%S', 'now') WHERE id = ?", (stage, next_action, app_id))
        add_event(conn, app_id, "restored", f"to stage {stage}")
    tracker_csv = Path(jobs_dir).parent / "tracker.csv"
    notes: list[str] = []
    if tracker_csv.is_file():
        notes = update_row(tracker_csv, app_id, {"Stage": stage, "Result": "", "Next action": next_action})
    return stage, notes


assert {"Stage", "Result", "Next action"} <= set(HEADER)
