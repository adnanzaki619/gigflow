"""The Workday form filler: a myworkdayjobs.com application, step by step, up to the review page. Never submits.

Workday splits an application into steps (My Information, My Experience, Application Questions, Voluntary
Disclosures, Self Identify, Review). The filler opens the job's "apply manually" page directly (no Apply button is
clicked), and on each step:

1. stops at once on a sign-in or account wall (a password field, a "Sign In" or "Create Account" page): it never
   creates an account and never types a password; he signs in himself in the same browser profile and runs it again;
2. stops on the review page: the final Submit is his click (the click guard refuses any submit button anyway);
3. otherwise fills the step with the same rules as the other boards (`fill.fill_form`: approved answers, then the
   standing answers and the rule table of the profile; file pickers, consent boxes and questions only he answers are
   left to him);
4. stops on that step when a required field is left (he fills it in the open browser);
5. else clicks the step's own next button, and only when it says "Save and Continue", "Next" or "Continue".

Approval rules are those of `gigflow fill`: a real fill needs stage 'pdf approved' and the approved answers;
`--dry-run` fills only standing and rule-table answers.

Tested on recorded, made-up pages (tests/fixtures/forms/workday/). A live Workday application needs an account,
so the flow against a real tenant is not tested end to end; see the README.
"""

from __future__ import annotations

import re
import urllib.parse
from dataclasses import dataclass
from datetime import datetime
from typing import Any, Callable

from . import fill

NEXT_TEXT = re.compile(r"(?i)^\s*(save and continue|next|continue)\s*$")
NEXT_AUTOMATION = ("pageFooterNextButton", "bottom-navigation-next-button")
SIGN_IN_HEADING = re.compile(r"(?i)^\s*(sign in|create account|create an account|log in|verify your (account|email))\s*$")
MAX_STEPS = 10
# A required field left on these grounds keeps the filler on the step: he acts there.
BLOCKING = ("unknown", "needs", "file", "limit", "widget", "consent")


class WorkdayError(fill.FillError):
    pass


def is_workday(url: str) -> bool:
    host = (urllib.parse.urlsplit(url).hostname or "").lower()
    return host.endswith(".myworkdayjobs.com")


def apply_url(url: str) -> str:
    """The "apply manually" page of a Workday job link:
    https://acme.wd5.myworkdayjobs.com/en-US/Careers/job/Ottawa/Engineer_R123 -> .../Engineer_R123/apply/applyManually."""
    parts = urllib.parse.urlsplit(url)
    if parts.scheme != "https" or not is_workday(url) or "/job/" not in parts.path:
        raise WorkdayError(f"not a Workday job link (https://<tenant>.wdN.myworkdayjobs.com/<site>/job/...): {url}")
    path = re.sub(r"/apply(?:/.*)?$", "", parts.path.rstrip("/"))
    return urllib.parse.urlunsplit(("https", parts.netloc, path + "/apply/applyManually", "", ""))


def check_next(text: str, type_: str = "") -> None:
    """The guard of the one click the Workday filler makes besides the fields: the step's next button."""
    fill.refuse_submit(type_, text)
    if not NEXT_TEXT.match(text or ""):
        raise WorkdayError(f"refused to click '{text}': only 'Save and Continue', 'Next' or 'Continue' moves a step")


def step_name(scan: dict[str, Any]) -> str:
    return scan.get("step") or next(iter(scan.get("headings") or []), "") or "(unnamed step)"


def wall(scan: dict[str, Any]) -> str:
    """Why the page is a sign-in or account wall, or ""."""
    kinds = {k for k, _ in scan.get("blockers", [])}
    if "password" in kinds:
        return "the page asks for a password (sign in or create an account)"
    if "code" in kinds:
        return "the page asks for a verification code"
    if any(SIGN_IN_HEADING.match(h) for h in scan.get("headings") or []):
        return "the page asks him to sign in or create an account"
    return ""


def is_review(scan: dict[str, Any]) -> bool:
    if re.fullmatch(r"(?i)\s*review\s*", scan.get("step") or ""):
        return True
    if any(re.fullmatch(r"(?i)\s*review(?: and submit)?\s*", h) for h in scan.get("headings") or []):
        return True
    return any(b.get("automation") in NEXT_AUTOMATION and re.match(r"(?i)\s*submit", b.get("text") or "")
               for b in scan.get("buttons") or [])


def next_button(scan: dict[str, Any]) -> dict[str, Any] | None:
    buttons = scan.get("buttons") or []
    own = [b for b in buttons if b.get("automation") in NEXT_AUTOMATION]
    for b in own + [b for b in buttons if b not in own]:
        if NEXT_TEXT.match(b.get("text") or ""):
            return b
    return None


@dataclass
class Step:
    name: str
    filled: int = 0
    stops: int = 0
    outcome: str = ""  # next, stopped, review, sign-in, no next button


def fill_workday(page: fill.Page, plan: dict[str, fill.Planned], profile: dict[str, Any], now: datetime,
                 review: fill.Review2, *, shot: Callable[[int], None] = lambda n: None,
                 max_steps: int = MAX_STEPS) -> fill.Review2:
    """Fill the steps of a Workday application until the review page, a wall, a field he must fill, or no next button.
    `page` needs `next_step(key)` (one click on the next button, guarded by `check_next`) besides `fill.Page`."""
    if review.dry_run:
        raise fill.FillError("Workday dry runs are disabled because Save and Continue can persist a draft.")
    steps: list[Step] = []
    review.submit = "Submit (on the review page)"
    for n in range(1, max_steps + 1):
        scan = page.scan()
        step = Step(step_name(scan))
        steps.append(step)
        why = wall(scan)
        if why:
            step.outcome = "sign-in"
            review.stops.append({"kind": "account", "label": step.name,
                                 "why": f"{why}: the filler never creates an account or types a password. Sign in "
                                        "yourself in this browser, then run the fill again (or fill the form by hand)."})
            shot(n)
            break
        if is_review(scan):
            step.outcome = "review"
            review.stops.append({"kind": "review", "label": step.name,
                                 "why": "the review page: check every step, then Submit is your click "
                                        "(the filler never clicks it)"})
            shot(n)
            break
        before_fields, before_stops = len(review.fields), len(review.stops)
        fill.fill_form(page, plan, profile, now, review)
        review.submit = "Submit (on the review page)"
        mine = review.fields[before_fields:]
        step.filled = sum(1 for f in mine if f.status == "filled")
        step.stops = len(review.stops) - before_stops
        shot(n)
        left = [f for f in mine if f.required and f.status in ("stopped", "mismatch")]
        if left:
            step.outcome = "stopped"
            review.stops.append({"kind": "step", "label": step.name,
                                 "why": f"{len(left)} required field(s) left on this step for you "
                                        f"({'; '.join(f.label for f in left[:4])}); the filler stays here"})
            break
        button = next_button(scan) or next_button(page.scan())
        if button is None:
            step.outcome = "no next button"
            review.stops.append({"kind": "step", "label": step.name, "why": "no 'Save and Continue' button found"})
            break
        check_next(button.get("text", ""), button.get("type", ""))
        try:
            page.next_step(button["key"])
        except fill.FillError as e:
            step.outcome = "stopped"
            review.stops.append({"kind": "step", "label": step.name, "why": str(e)})
            break
        step.outcome = "next"
        after = page.scan()
        if step_name(after) == step.name and not is_review(after) and not wall(after):
            step.outcome = "stopped"
            review.stops.append({"kind": "step", "label": step.name,
                                 "why": "the step did not move on (Workday shows an error on the page): check it"})
            break
    else:
        review.stops.append({"kind": "step", "label": steps[-1].name if steps else "", "why": f"stopped after {max_steps} steps"})
    review.steps = [{"step": s.name, "filled": s.filled, "stops": s.stops, "outcome": s.outcome} for s in steps]
    review.count_paths()
    return review
