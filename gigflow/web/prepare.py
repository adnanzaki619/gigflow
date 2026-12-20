"""Prepare a lead from the dashboard: intake, then the Review 1 package, in a background thread, one run at a time.

The same code as `gigflow prepare --url`: `intake.intake` makes the job folder (no model call), `review.run_prepare`
makes the package (model calls: the fit check, the proposed changes, the form answers). The page shows the step
it is at and links to the new job when it is ready. Nothing here fills or submits a form.
"""

from __future__ import annotations

import logging
import threading
from contextlib import closing
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

log = logging.getLogger("gigflow.web")

RUNNING, DONE, FAILED = "running", "done", "failed"
STEP_INTAKE = "Saving the posting"
STEP_PACKAGE = "Making the package: fit check, proposed changes and form answers (model calls), then the preview"


@dataclass
class PrepRun:
    """One background prepare, as the pages show it."""
    lead_id: int
    company: str
    title: str
    state: str = RUNNING
    step: str = STEP_INTAKE
    app_id: str = ""            # set as soon as intake made the job
    error: str = ""
    note: str = ""              # e.g. the posting text could not be read: paste it in
    started: datetime = field(default_factory=datetime.now)
    finished: datetime | None = None
    seen: bool = False          # the result was shown once on the Leads page

    def elapsed(self, now: datetime | None = None) -> str:
        seconds = int(((self.finished or now or datetime.now()) - self.started).total_seconds())
        return f"{seconds // 60} min {seconds % 60:02d} s" if seconds >= 60 else f"{seconds} s"


# preparer(conn, root, lead, run): does the work, sets run.step and run.app_id as it goes, may set run.note.
Preparer = Callable[[Any, Path, dict[str, Any], PrepRun], None]


def person_error(e: BaseException) -> str:
    """The message of a GigFlow error is written for the person; anything else is named by its class only."""
    if type(e).__module__.startswith("gigflow") and str(e):
        return str(e)[:400]
    return f"it stopped with {type(e).__name__}."


def make_preparer(settings) -> Preparer:
    """The real preparer of `gigflow serve` (the settings give the profile and the data folder)."""

    def run(conn, root: Path, lead: dict[str, Any], prep: PrepRun) -> None:
        import argparse

        from .. import intake, review
        from ..brain import BrainError, ClaudeCodeBrain
        from ..cli import _retriever
        from ..profile import load_profile

        brain = ClaudeCodeBrain()
        if not brain.available():
            raise BrainError("The Claude Code CLI is not on PATH, so the package cannot be made. Install it, or run "
                             "`gigflow prepare --url <link>` where it is.")
        profile = load_profile(settings.profile_path)
        prep.step = STEP_INTAKE
        made = intake.intake(conn, root, lead["url"], company=lead["company"], title=lead["title"],
                             location=lead["location"], board=lead["board"] if lead["source"] == "greenhouse" else "")
        prep.app_id = made.application_id
        if not made.has_text:
            prep.note = (f"The text of the posting could not be read. Paste it into the job's posting.md, then run "
                         f"gigflow retry {made.application_id} on your computer.")
            return
        prep.step = STEP_PACKAGE
        review.run_prepare(conn, root, made.application_id, brain, profile,
                           retriever=_retriever(settings, conn, argparse.Namespace(no_rag=False, embeddings=False)))

    return run


def start(dash, lead: dict[str, Any]) -> PrepRun:
    """Start a run in a thread; the caller holds `dash.prep_lock` and checked that no run is going."""
    from . import leads as leads_mod

    prep = PrepRun(lead["id"], lead["company"], lead["title"])
    dash.prep = prep

    def work() -> None:
        try:
            with closing(dash.conn()) as conn:
                try:
                    dash.preparer(conn, dash.root, lead, prep)
                finally:
                    if prep.app_id:
                        leads_mod.link_job(conn, lead["id"], prep.app_id)
            prep.state = DONE
        except Exception as e:  # noqa: BLE001 - shown as a Callout; logged by class only (a message could name a job)
            log.error("prepare failed: %s", type(e).__name__)
            prep.error = person_error(e)
            prep.state = FAILED
        finally:
            prep.finished = datetime.now()

    threading.Thread(target=work, name="gigflow-prepare", daemon=True).start()
    return prep
