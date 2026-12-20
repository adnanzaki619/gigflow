"""How the dashboard words things: stage names, next steps, sources, the build line, dropped changes.

Pure functions of the data the pages already have, so one map serves the queue, the job page and the titles.
The internal names (stages, Review 1 and 2, source ids) stay in the code and the files; the person sees these.
"""

from __future__ import annotations

import re
from datetime import date, datetime
from typing import Any

# --- stages -------------------------------------------------------------------------------------

STAGE_LABELS = {
    "intake": "Preparing",
    "analysis": "Preparing",
    "proposal sent": "Review changes",
    "proposal approved": "Building PDF",
    "pdf sent": "Check final PDF",
    "pdf approved": "Fill the form",
    "applied": "Applied",
    "interview": "Interview",
    "offer": "Offer",
    "rejected": "Rejected",
    "withdrawn": "Withdrawn",
    "closed": "Closed",
}
APPLIED_STAGES = ("applied", "interview", "offer", "rejected", "withdrawn")
OPEN_APPLIED = ("applied", "interview", "offer")  # still visible; rejected and withdrawn go to the archive
OUTCOME_TONES = {"applied": "neutral", "interview": "ok", "offer": "ok", "rejected": "neutral", "withdrawn": "neutral"}
OUTCOME_LABELS = {  # the outcome menu: what each choice says
    "applied": "No answer yet",
    "interview": "Interview",
    "offer": "Offer",
    "rejected": "Rejected",
    "withdrawn": "Withdrawn",
}
GROUPS = (  # key, heading; the queue shows them in this order
    ("needs", "Needs you"),
    ("progress", "In progress"),
    ("applied", "Applied"),
    ("archived", "Archived"),
)
TONES = ("ok", "attention", "blocked", "neutral")
FIT_TONES = {"high": "ok", "medium": "attention", "low": "blocked"}


def stage_label(stage: str, *, skipped: bool = False, review2: bool = False) -> str:
    """The name of a stage for the person ("Review changes", "Check final PDF", "Skipped")."""
    if stage == "closed" and skipped:
        return "Skipped"
    if stage == "pdf approved" and review2:
        return "Check filled form"
    return STAGE_LABELS.get(stage, stage.capitalize() if stage else "Unknown")


def status(stage: str, *, skipped: bool = False, has_package: bool = False, eligible: Any = None,
           needs_text: bool = False, review2: dict[str, Any] | None = None, changes: int = 0,
           open_answers: int = 0, result: str = "", follow_up: str = "", today: date | None = None) -> dict[str, str]:
    """Where a job stands: {"label", "step", "tone", "group"}.

    `label` names the stage, `step` says what happens next (the coloured line of the queue), `tone` is one of
    TONES and `group` one of the keys of GROUPS. A job needs the person when it waits for Review 1 (with a
    package), for the check of the final PDF, for the check of a filled form, for the text of its posting, or when the
    follow-up date of an application has come (`follow_up`, YYYY-MM-DD)."""
    has_r2 = bool(review2) and not (review2 or {}).get("dry_run")
    label = stage_label(stage, skipped=skipped, review2=has_r2)

    def out(step: str, tone: str, group: str) -> dict[str, str]:
        return {"label": label, "step": step, "tone": tone, "group": group}

    if stage == "closed":
        return out("Skipped" if skipped else (f"Closed: {result}" if result else "Closed"), "neutral", "archived")
    if stage in APPLIED_STAGES and stage not in OPEN_APPLIED:
        return out(label, "neutral", "archived")
    if stage in OPEN_APPLIED:
        if follow_up and follow_up <= f"{today or date.today():%Y-%m-%d}":
            return out(f"Follow up {short_date(follow_up, today)}", "attention", "needs")
        if stage == "applied" and follow_up:
            return out(f"Follow up {short_date(follow_up, today)}", "neutral", "applied")
        return out(label, OUTCOME_TONES[stage], "applied")
    if needs_text:
        return out("Paste the posting text", "attention", "needs")
    if stage in ("analysis", "proposal sent") and has_package and eligible is False:
        label = "Not eligible"
        return out("Not eligible: skip it", "blocked", "needs")
    if stage == "proposal sent" and has_package:
        step = "Review the package" if not changes else f"Review {changes} change{'' if changes == 1 else 's'}"
        if open_answers:
            step += f" · {open_answers} answer{' needs' if open_answers == 1 else 's need'} you"
        return out(step, "attention", "needs")
    if stage == "pdf sent":
        return out("Check final PDF", "attention", "needs")
    if stage == "pdf approved":
        if has_r2 and not review2.get("submitted"):
            return out("Check filled form", "attention", "needs")
        return out("Fill the form on your computer", "neutral", "progress")
    if stage == "proposal approved":
        return out("Building PDF", "neutral", "progress")
    return out("Preparing", "neutral", "progress")


def short_date(day: str, today: date | None = None) -> str:
    """"Dec 27" for 2026-12-27 (the year only when it is not this year: "Jan 3, 2025")."""
    try:
        d = date.fromisoformat(str(day)[:10])
    except ValueError:
        return str(day)
    return f"{d:%b} {d.day}" + ("" if d.year == (today or date.today()).year else f", {d.year}")


def age(updated_at: str, today: date | None = None) -> str:
    """How long ago a job last changed: "today", "3 d", "5 w"."""
    try:
        when = datetime.fromisoformat(str(updated_at)[:19]).date()
    except ValueError:
        return ""
    days = ((today or date.today()) - when).days
    if days <= 0:
        return "today"
    return f"{days} d" if days < 14 else f"{days // 7} w"


# --- sources -------------------------------------------------------------------------------------

ANSWER_SOURCES = {
    "standing": "From your profile",
    "rules": "From the rule table",
    "bank": "Answer bank",
    "draft": "Written by GigFlow",
    "none": "No source",
}
_SOURCE_PATTERNS = (
    (r"R\d+", "Approved resume line"),
    (r"PL\d+", "Point library"),
    (r"A\d+-\d+", "Fact bank"),
    (r"FB-[A-Z]", "Fact bank"),
    (r"BANK\d+", "Answer bank"),
    (r"WR\d+", "Writing rules"),
    (r"BASE", "Your base resume"),
)


def source_label(code: str) -> str:
    """A plain name for a source id: R1 "Approved resume line", profile:salary.x "Your profile: salary"."""
    code = str(code or "").strip()
    if code in ANSWER_SOURCES:
        return ANSWER_SOURCES[code]
    if code.startswith("profile:"):
        part = code[len("profile:"):].split(".", 1)[0].replace("_", " ").strip()
        return f"Your profile: {part}" if part else "From your profile"
    if code.startswith("C:"):
        return f"Skill list: {code[2:].strip()}"
    for pattern, label in _SOURCE_PATTERNS:
        if re.fullmatch(pattern, code):
            return label
    return code


def source_pills(codes: list[str] | tuple[str, ...]) -> list[dict[str, str]]:
    """One pill per plain name, in order; the ids behind it go into its title: [{"label", "codes"}]."""
    pills: dict[str, list[str]] = {}
    for code in codes or []:
        pills.setdefault(source_label(code), []).append(str(code))
    return [{"label": label, "codes": ", ".join(ids)} for label, ids in pills.items()]


def flag_text(flag: str) -> str:
    """A flag with its shouting label in plain case: "CONFIRM: check the number" becomes "Confirm: check the number"."""
    text = str(flag or "")
    m = re.match(r"([A-Z][A-Z ]+):", text)
    return text[:m.end(1)].capitalize() + text[m.end(1):] if m else text


# --- the build and the checks ----------------------------------------------------------------------

def _first_int(value: Any) -> int | None:
    m = re.match(r"\s*(\d+)", str(value or ""))
    return int(m.group(1)) if m else None


def build_summary(build: dict[str, Any] | None) -> dict[str, Any] | None:
    """{"ready", "headline", "fits", "checks", "details"} for a build: "Fits on 1 page · all 27 checks pass"."""
    if not build:
        return None
    ready = bool(build.get("ready"))
    pages = _first_int(build.get("pages"))
    passed, failed = build.get("checks_pass"), build.get("checks_fail") or 0
    if ready:
        fits = f"Fits on {pages} page{'' if pages == 1 else 's'}" if pages else "Fits the page limit"
        checks = (f"all {passed} checks pass" if not failed else f"{passed} checks pass, {failed} fail") \
            if passed is not None else ""
        headline = " · ".join(x for x in (fits, checks) if x)
    else:
        fits, checks = "Does not fit yet", ""
        headline = fits
    details = []
    if build.get("pages"):
        details.append(f"Pages: {build['pages']}")
    if build.get("free_pt") not in (None, ""):
        details.append(f"Free space at the bottom: {build['free_pt']} pt")
    if passed is not None:
        details.append(f"Checks: {passed} pass, {failed} fail")
    if build.get("first_job_points") not in (None, ""):
        details.append(f"Points in the first job: {build['first_job_points']}")
    return {"ready": ready, "headline": headline, "fits": fits, "checks": checks, "details": details}


_REJECT_REASONS = (
    (r"source id (not in the kit|was not among the retrieved entries)|not retrieved|no source id|not in the kit",
     "its source could not be found"),
    (r"needs confirmation before adding (.+)", r"\1 needs your confirmation first"),
    (r'"now" text occurs \d+ times', "the line it changes is not on the resume exactly once"),
    (r'"now" is empty', "it did not say which line it changes"),
    (r"a second change for the same", "another change edits the same line"),
    (r"no keyword that it serves", "it serves no keyword of the post"),
    (r"the fact bank says 'do not use'", "your fact bank says not to use that fact"),
    (r'"new" is empty', "the new text was empty"),
    (r'"new" is the same as "now"', "it changed nothing"),
    (r"needs a source of the kit", "it had no source besides the base resume"),
    (r"brings in no word of the post", "it rewords without bringing in a word of the post"),
    (r"refactor point must not move up", "the refactor point stays where it is (your decision)"),
)


def plain_reason(reason: str) -> str:
    text = str(reason or "").strip()
    for pattern, plain in _REJECT_REASONS:
        m = re.search(pattern, text, flags=re.IGNORECASE)
        if m:
            return m.expand(plain) if "\\" in plain else plain
    return text


def rejected_text(item: dict[str, Any]) -> str:
    """"Dropped a summary edit: its source could not be found"."""
    where = str(item.get("where") or "").strip()
    kind = str(item.get("kind") or "")
    if kind == "move":
        what = f"a move in {where}" if where else "a move"
    elif where.lower() == "summary":
        what = "a summary edit"
    else:
        what = f"an edit to {where}" if where else "an edit"
    reasons = [plain_reason(r) for r in item.get("rejected", []) if r]
    seen: list[str] = []
    for r in reasons:
        if r not in seen:
            seen.append(r)
    return f"Dropped {what}" + (f": {'; '.join(seen)}" if seen else "")


# --- keywords and the "needs you" list --------------------------------------------------------------

def keyword_summary(rows: list[dict[str, Any]]) -> str:
    """"4 of 7 on your resume · 2 backed by your kit · 1 to confirm" (classes A and B, C, D)."""
    if not rows:
        return ""
    count = {k: sum(1 for r in rows if r.get("class") == k) for k in "ABCD"}
    parts = [f"{count['A'] + count['B']} of {len(rows)} on your resume"]
    if count["C"]:
        parts.append(f"{count['C']} backed by your kit")
    if count["D"]:
        parts.append(f"{count['D']} to confirm")
    return " · ".join(parts)


def _same(a: str, b: str) -> bool:
    a, b = a.lower().strip(), b.lower().strip()
    return bool(a and b) and (a in b or b in a)


def needs_list(card: dict[str, Any]) -> list[dict[str, Any]]:
    """What the job page asks of him before approval, each item once.

    Answers that need input, then keywords to confirm (with the question of the package when it is about
    the same thing), then gaps that are not a keyword already, then a question that matched nothing.
    Each item: {"kind": "answer"|"keyword"|"gap"|"question", "title", "text", "n"}."""
    items: list[dict[str, Any]] = []
    for a in card.get("open_answers", []):
        items.append({"kind": "answer", "title": a.get("field", ""), "text": a.get("reason", ""), "n": a.get("n")})
    question = str(card.get("question") or "").strip()
    gaps = [str(g) for g in card.get("gaps", []) or [] if str(g).strip()]
    asked = False
    confirm = [r for r in card.get("keywords", []) or [] if r.get("class") == "D"]
    for row in confirm:
        item = str(row.get("item", ""))
        related = question and (any(_same(g, item) for g in gaps) or _same(item, question)
                                or any(_same(w, question) for w in re.findall(r"\(([^)]+)\)", item)))
        text = question if related and not asked else ""
        asked = asked or bool(text)
        items.append({"kind": "keyword", "title": item, "text": text, "n": None})
    for g in gaps:
        if any(_same(g, str(r.get("item", ""))) for r in confirm):
            continue
        items.append({"kind": "gap", "title": g, "text": "", "n": None})
    if question and not asked:
        items.append({"kind": "question", "title": question, "text": "", "n": None})
    return items


# --- after applying: the outcome and its history ------------------------------------------------------

def outcome_line(result: str) -> str:
    """"interview on 2026-12-22" -> "Interview, Dec 22"; any other result as it is, capitalised."""
    m = re.fullmatch(r"(\w+) on (\d{4}-\d{2}-\d{2})", str(result or "").strip())
    if m and m.group(1) in OUTCOME_LABELS:
        return f"{STAGE_LABELS.get(m.group(1), m.group(1).capitalize())}, {short_date(m.group(2))}"
    text = str(result or "")
    return text[:1].upper() + text[1:]


def history_date(event: dict[str, Any]) -> str:
    """The date an event is about: the outcome date he gave, else the day it was recorded."""
    m = re.search(r" on (\d{4}-\d{2}-\d{2})", str(event.get("detail", "")))
    return short_date(m.group(1) if m else str(event.get("at", ""))[:10])


def history_line(event: dict[str, Any]) -> str:
    """An event of the applied, follow-up and outcome kinds in plain words."""
    kind, detail = event.get("kind", ""), str(event.get("detail", ""))
    if kind == "applied":
        m = re.search(r"follow up (\d{4}-\d{2}-\d{2})", detail)
        return "Applied" + (f"; follow-up set to {short_date(m.group(1))}" if m else "")
    if kind == "follow-up":
        m = re.search(r"set to (\d{4}-\d{2}-\d{2})", detail)
        return f"Follow-up set to {short_date(m.group(1))}" if m else "Follow-up removed"
    if kind == "outcome":
        m = re.match(r"(\w+) -> (\w+)", detail)
        if m:
            return "Back to no answer yet" if m.group(2) == "applied" else STAGE_LABELS.get(m.group(2), m.group(2))
    return detail
