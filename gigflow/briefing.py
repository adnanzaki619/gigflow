"""The daily briefing: what the dashboard's queue and leads ask of him, in a few plain sentences.

It counts what `web.data.list_jobs` and `web.leads` already decided, so its numbers are the numbers on the page. A fixed
template, no model call. Two texts come out of the same facts:

- `written`: for the screen. It names companies, and never leaves this computer.
- `spoken`: for the text-to-speech service. Counts and general words only, unless company names are switched on
  (GIGFLOW_BRIEFING_NAMES); it never holds a role, person, link, note or resume text. At most MAX_CHARS characters.

The database knows that an application is in the interview stage, not when the interview is, so no text gives a time.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path
from typing import Any

from . import records
from .web import data, leads

MAX_CHARS = 700     # of the spoken text: under a minute
SHOWN = 3           # names in one sentence, then "and two more"
MAX_NAME = 60
OPENING = "Here is your job search briefing."
NOTHING = "Nothing needs you right now."
_NUMBERS = ("no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine", "ten", "eleven", "twelve")
_NOT_SPOKEN = re.compile(r"[\x00-\x1f\x7f<>\[\]{}]+")  # line breaks, and the brackets that speech models read as commands


@dataclass
class Facts:
    """What there is to say, as lists of company names. Every job of the "Needs you" group is in exactly one of the
    first eight lists."""
    overdue: list[str] = field(default_factory=list)     # follow-up date before today
    due: list[str] = field(default_factory=list)         # follow-up date today
    forms: list[str] = field(default_factory=list)       # a filled form to check
    pdfs: list[str] = field(default_factory=list)        # a final PDF to check
    packages: list[str] = field(default_factory=list)    # changes and answers to review
    ineligible: list[str] = field(default_factory=list)
    texts: list[str] = field(default_factory=list)       # the posting text is missing
    other: list[str] = field(default_factory=list)       # anything else the queue puts under "Needs you"
    interviews: list[str] = field(default_factory=list)  # in the interview stage (one can have a follow-up due too)
    high: list[str] = field(default_factory=list)        # new matches of the latest discovery
    medium: list[str] = field(default_factory=list)

    @property
    def needs(self) -> int:
        return sum(map(len, (self.overdue, self.due, self.forms, self.pdfs, self.packages, self.ineligible, self.texts,
                             self.other)))


def from_jobs(jobs: list[dict[str, Any]], matches: list[dict[str, Any]], today: date | None = None) -> Facts:
    """The facts of the rows of `data.list_jobs` and of `leads.new_matches`."""
    day = f"{today or date.today():%Y-%m-%d}"
    facts = Facts()
    for job in jobs:
        item = job["company"]
        if job["stage"] == "interview":
            facts.interviews.append(item)
        if job["group"] != "needs":
            continue
        follow_up = records.follow_up_of(job["next_action"])
        if job["stage"] in records.AFTER_APPLIED and follow_up:
            (facts.overdue if follow_up < day else facts.due).append(item)
        elif job["needs_text"]:
            facts.texts.append(item)
        elif job["label"] == "Not eligible":
            facts.ineligible.append(item)
        elif job["stage"] == "pdf approved":
            facts.forms.append(item)
        elif job["stage"] == "pdf sent":
            facts.pdfs.append(item)
        elif job["needs_review"]:
            facts.packages.append(item)
        else:
            facts.other.append(item)
    for lead in matches:
        (facts.high if lead["fit"] == "high" else facts.medium).append(lead["company"])
    return facts


def collect(conn: sqlite3.Connection, jobs_dir: Path, data_dir: Path | None = None, today: date | None = None) -> Facts:
    return from_jobs(data.list_jobs(conn, jobs_dir, data_dir, today), leads.new_matches(conn, today), today)


# --- the sentences ---------------------------------------------------------------------------------

def number(n: int) -> str:
    return _NUMBERS[n] if n < len(_NUMBERS) else str(n)


def clean(text: str) -> str:
    """A company name as it can be read: one line, no markup, not endless (it comes from a posting)."""
    return " ".join(_NOT_SPOKEN.sub(" ", str(text or "")).split())[:MAX_NAME].strip()


def _names(items: list[str], limit: int) -> str:
    """": Alpha, Bravo and two more", or "" when there is nothing to name."""
    names = [clean(x) for x in items]
    shown = list(dict.fromkeys(x for x in names if x))[:limit]
    if not shown:
        return ""
    rest = sum(1 for x in names if x not in shown)
    if rest:
        shown.append(f"{number(rest)} more")
    return ": " + (" and ".join([", ".join(shown[:-1]), shown[-1]]) if len(shown) > 1 else shown[0])


def _sentences(facts: Facts, limit: int) -> list[str]:
    """How many jobs need him, then one sentence per kind of thing, the most urgent first, with up to `limit` names.
    A kind with nothing in it is left out."""
    out: list[str] = []

    def say(items: list[str], one: str, many: str) -> None:
        if items:
            text = (one if len(items) == 1 else many).format(n=number(len(items)).capitalize())
            out.append(f"{text}{_names(items, limit)}.")

    needs = facts.needs
    out.append(NOTHING if not needs else f"{number(needs).capitalize()} job{' needs' if needs == 1 else 's need'} you.")
    say(facts.overdue, "{n} follow-up is overdue", "{n} follow-ups are overdue")
    say(facts.due, "{n} follow-up is due today", "{n} follow-ups are due today")
    say(facts.forms, "{n} filled form is waiting for your check", "{n} filled forms are waiting for your check")
    say(facts.pdfs, "{n} final PDF is waiting for your check", "{n} final PDFs are waiting for your check")
    say(facts.packages, "{n} application package is waiting for your review",
        "{n} application packages are waiting for your review")
    say(facts.ineligible, "{n} job looks not eligible, so you can skip it",
        "{n} jobs look not eligible, so you can skip them")
    say(facts.texts, "{n} job still needs its posting text", "{n} jobs still need their posting text")
    say(facts.other, "{n} other job needs a look", "{n} other jobs need a look")
    say(facts.interviews, "{n} application is in the interview stage", "{n} applications are in the interview stage")
    matches = facts.high + facts.medium
    if matches:
        n, total = len(facts.high), number(len(matches))
        plural = "" if len(matches) == 1 else "es"
        if n and facts.medium:
            text = f"{total} new match{plural}, {number(n)} high fit and {number(len(facts.medium))} medium fit"
        else:
            text = f"{total} new {'high' if n else 'medium'}-fit match{plural}"
        out.append(f"The latest job search found {text}{_names(matches, limit)}.")
    return out


def _first_step(facts: Facts) -> str:
    """Where to start, when more than one kind of thing waits."""
    kinds = [(items, one, many) for items, one, many in (
        (facts.overdue, "the overdue follow-up", "the overdue follow-ups"),
        (facts.due, "today's follow-up", "today's follow-ups"),
        (facts.forms, "the filled form", "the filled forms"),
        (facts.pdfs, "the final PDF", "the final PDFs"),
        (facts.packages, "the application package", "the application packages"),
        (facts.ineligible, "", ""), (facts.texts, "", ""), (facts.other, "", "")) if items]
    if len(kinds) < 2 or not kinds[0][1]:
        return ""
    items, one, many = kinds[0]
    return f"A good place to start is {one if len(items) == 1 else many}."


def written(facts: Facts) -> list[str]:
    """The briefing for the screen, one sentence per line, with company names. Local only. The number of jobs that need
    him is left out when there is more to say: the queue page shows it right above."""
    lines = _sentences(facts, SHOWN)
    return lines[1:] or lines


def spoken(facts: Facts, *, companies: bool = False) -> str:
    """The exact text for the speech service: no names by default, company names when asked for.

    No date or time of day in it: the same situation gives the same text, so its audio can be used again."""
    for limit in (range(SHOWN, -1, -1) if companies else (0,)):
        lines = [OPENING, *_sentences(facts, limit)]
        last = _first_step(facts)
        if not facts.needs:
            last = "Enjoy the rest of your day."
        text = " ".join([*lines, last] if last else lines)
        if len(text) <= MAX_CHARS:
            return text
    return text[:MAX_CHARS]  # not reachable with real counts: the sentences without names stay well below
