"""The Leads tab: postings that `gigflow discover` stored in the `leads` table, and what he does with one.

A lead is not a job yet. From here he opens the posting, says "Not interested" (stored, so the next discover run keeps
it out; Undo takes it back), or asks to prepare it: intake, then the Review 1 package, in the background (see app.py).
Only open leads are listed: not dropped by the filters, not closed at their source, not dismissed, not already a job.
"""

from __future__ import annotations

import sqlite3
from datetime import date
from typing import Any

from ..discover import DISMISSED, OPEN_LEAD
from . import view

FITS = ("high", "medium", "low", "none")  # "none": not checked yet
FIT_ORDER = {"high": 0, "medium": 1, "low": 2, "": 3}
FIT_LABELS = {"high": "High fit", "medium": "Medium fit", "low": "Low fit", "none": "Not checked"}
SORTS = {"fit": "Best fit", "pay": "Highest pay"}  # best fit: high to low, then newest
KIND_LABELS = {"ai": "AI", "android": "Android", "software": "Software", "mobile": "Mobile", "web": "Web"}

_OPEN = ", ".join(f"'{s}'" for s in OPEN_LEAD)
_VISIBLE = (f"l.stage IN ({_OPEN}) AND l.dismissed_on = '' AND l.app_id = '' "
            "AND NOT EXISTS (SELECT 1 FROM postings p WHERE p.url != '' AND p.url = l.url)")


class LeadError(Exception):
    """A refused action on a lead, with a message for the person."""


def base_kind(kind: str) -> str:
    """"ai (post text)" is an AI lead found by the text of the post: kind "ai"."""
    return (kind or "").split(" ")[0]


def kind_label(kind: str) -> str:
    kind = base_kind(kind)
    return KIND_LABELS.get(kind, kind.capitalize() if kind else "")


def _shape(row: sqlite3.Row, today: date | None) -> dict[str, Any]:
    lead = dict(row)
    lead["eligible"] = not lead["fit_reason"].startswith("NOT ELIGIBLE")
    lead["fit_label"] = FIT_LABELS.get(lead["fit"] or "none", "Not checked")
    lead["fit_tone"] = view.FIT_TONES.get(lead["fit"], "neutral") if lead["eligible"] else "blocked"
    if not lead["eligible"]:
        lead["fit_label"] = "Not eligible"
    where = [x for x in (lead["location"], lead["remote_rule"]) if x]
    lead["where"] = " · ".join(dict.fromkeys(where))
    lead["posted_label"] = view.short_date(lead["posted"]) if lead["posted"] else ""
    seen = lead["posted"] or lead["first_seen"]
    lead["age"] = view.age(seen, today) if seen else ""
    lead["age_from"] = "posted" if lead["posted"] else "first seen"
    lead["kind_base"] = base_kind(lead["kind"])
    lead["kind_label"] = kind_label(lead["kind"])
    lead["link"] = lead["url"] if str(lead["url"]).startswith(("https://", "http://")) else ""
    return lead


def list_leads(conn: sqlite3.Connection, *, fit: str = "", kind: str = "", sort: str = "fit",
               today: date | None = None) -> list[dict[str, Any]]:
    """The open leads, filtered by fit ("high", "medium", "low", "none") and kind, sorted by fit then date (newest
    first) or by pay (highest top of the range first, no stated pay last)."""
    rows = conn.execute(f"SELECT l.rowid AS id, l.* FROM leads l WHERE {_VISIBLE}").fetchall()
    leads = [_shape(r, today) for r in rows]
    if fit in FITS:
        leads = [l for l in leads if (l["fit"] or "none") == fit]
    if kind:
        leads = [l for l in leads if l["kind_base"] == kind]

    def newest(l: dict[str, Any]) -> int:
        day = l["posted"] or l["first_seen"]
        try:
            return -date.fromisoformat(day[:10]).toordinal()
        except ValueError:
            return 0

    def by_fit(l: dict[str, Any]) -> tuple:
        return (not l["eligible"], FIT_ORDER.get(l["fit"], 3), newest(l), l["company"].lower(), l["title"].lower())

    leads.sort(key=by_fit)
    if sort == "pay":
        leads.sort(key=lambda l: (l["pay_top"] <= 0, -l["pay_top"]))  # stable: fit order among equal pay
    return leads


def counts(conn: sqlite3.Connection) -> dict[str, Any]:
    """How many open leads there are, per fit and per kind: {"total", "fit": {...}, "kinds": [(kind, label, n)]}."""
    rows = conn.execute(f"SELECT l.fit, l.kind FROM leads l WHERE {_VISIBLE}").fetchall()
    fit = {f: sum(1 for r in rows if (r["fit"] or "none") == f) for f in FITS}
    kinds: dict[str, int] = {}
    for r in rows:
        if r["kind"]:
            kinds[base_kind(r["kind"])] = kinds.get(base_kind(r["kind"]), 0) + 1
    return {"total": len(rows), "fit": fit,
            "kinds": [(k, kind_label(k), n) for k, n in sorted(kinds.items(), key=lambda x: (-x[1], x[0]))]}


def new_matches(conn: sqlite3.Connection, today: date | None = None) -> list[dict[str, Any]]:
    """The open high and medium fit leads that the latest discover run saw for the first time, best first.

    The latest run is the newest `last_seen` day. A re-check of old job lists (source "list") is not a discover run."""
    day = conn.execute("SELECT MAX(last_seen) FROM leads WHERE source != 'list'").fetchone()[0]
    if not day:
        return []
    return [l for l in list_leads(conn, today=today)
            if l["first_seen"] == day and l["fit"] in ("high", "medium") and l["eligible"] and l["source"] != "list"]


def get(conn: sqlite3.Connection, lead_id: int, today: date | None = None) -> dict[str, Any]:
    row = conn.execute("SELECT l.rowid AS id, l.* FROM leads l WHERE l.rowid = ?", (lead_id,)).fetchone()
    if row is None:
        raise LeadError("This lead is not in the list any more. Run discover again for fresh leads.")
    lead = _shape(row, today)
    lead["open"] = conn.execute(f"SELECT 1 FROM leads l WHERE l.rowid = ? AND {_VISIBLE}", (lead_id,)).fetchone() is not None
    return lead


def dismiss(conn: sqlite3.Connection, lead_id: int, today: date | None = None) -> dict[str, Any]:
    """"Not interested": the lead leaves the list, and the next discover run keeps it out (see discover.dismissed)."""
    lead = get(conn, lead_id)
    if lead["dismissed_on"]:
        raise LeadError("This lead is marked Not interested already.")
    if not lead["open"]:
        raise LeadError("This lead is not open any more (a job, closed at its source, or left out by the filters).")
    with conn:
        conn.execute("UPDATE leads SET dismissed_on = ? WHERE rowid = ?", (f"{today or date.today():%Y-%m-%d}", lead_id))
    return lead


def undismiss(conn: sqlite3.Connection, lead_id: int) -> dict[str, Any]:
    """Undo "Not interested". A discover run in between marked it handled for that reason: it is open again."""
    lead = get(conn, lead_id)
    if not lead["dismissed_on"]:
        raise LeadError("This lead is not marked Not interested.")
    with conn:
        conn.execute("UPDATE leads SET dismissed_on = '', "
                     "stage = CASE WHEN stage = 'handled' AND reason LIKE ? THEN 'kept' ELSE stage END, "
                     "reason = CASE WHEN stage = 'handled' AND reason LIKE ? THEN '' ELSE reason END "
                     "WHERE rowid = ?", (DISMISSED + "%", DISMISSED + "%", lead_id))
    return lead


def link_job(conn: sqlite3.Connection, lead_id: int, app_id: str) -> None:
    """The lead became a job (prepared from the dashboard): it leaves the list."""
    with conn:
        conn.execute("UPDATE leads SET app_id = ?, stage = 'handled', reason = ? WHERE rowid = ?",
                     (app_id, f"prepared on the dashboard as {app_id}", lead_id))
