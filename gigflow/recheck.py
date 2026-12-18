"""Re-check of older job lists: is each posting that was never applied to still open?

Lists are CSV files (a `URL` column) or Markdown tables (a `[link](url)` cell). For each link:
- Ashby: the posting must be in the public list of its board.
- Greenhouse (a greenhouse.io link, or a `gh_jid` link on a company site whose board is in the discovery file):
  the job API answers 404 for a closed posting.
- Lever: the posting API answers 404 for a closed posting.
- Workday: the job JSON of the career site answers 404, or says the post no longer takes applications.
- Any other site: the page is read normally (robots.txt obeyed). HTTP 404 or 410, or a page that says the post is
  no longer available, is closed. A refusal is reported as not checked.

Closed postings get the stage `closed`: a lead row (`list:<url>`), and an application row of the database whose
stage is before `applied`. The tracker CSV is not changed: the rows to change are listed for him.
"""

from __future__ import annotations

import csv
import io
import re
import sqlite3
import urllib.parse
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from . import sources
from .discover import Known, norm, url_ids
from .filters import EXCLUDED
from .sources import Fetcher

OPEN, CLOSED, UNKNOWN = "open", "closed", "not checked"
CLOSED_WORDS = re.compile(
    r"no longer (available|accepting|open|active|posted)|(position|job|posting|role|requisition)\s+(has been|is)\s+"
    r"(filled|closed|removed|expired)|job (not found|does not exist|is closed|has expired)|page (not found|cannot be found)|"
    r"this job (is|has been) (closed|filled|removed)|not accepting applications|job you are looking for|"
    r"the page you are looking for",
    re.I,
)
APPLIED_STAGES = ("applied", "interview", "offer", "rejected")
BEFORE_APPLIED = ("intake", "analysis", "proposal sent", "proposal approved", "pdf sent", "pdf approved", "withdrawn")


@dataclass
class Listed:
    source_file: str
    company: str
    title: str
    url: str


@dataclass
class Checked:
    item: Listed
    status: str  # open, closed, not checked
    how: str
    tracker_row: str = ""  # application id of the tracker / database row, if any


def read_list(path: Path) -> list[Listed]:
    path = Path(path)
    text = path.read_bytes().decode("utf-8-sig", errors="replace")
    out: list[Listed] = []
    if path.suffix.lower() == ".csv":
        for row in csv.DictReader(io.StringIO(text, newline="")):
            url = (row.get("URL") or "").strip()
            if url.startswith("http"):
                out.append(Listed(path.name, row.get("Company", ""), row.get("Title", ""), url))
        return out
    header: list[str] = []
    for line in text.splitlines():
        if not line.startswith("|"):
            header = []
            continue
        cells = [c.strip() for c in line.strip().strip("|").split("|")]
        if not header:
            header = [c.lower() for c in cells]
            continue
        if set("".join(cells)) <= set("-: "):
            continue
        m = re.search(r"\[[^\]]*\]\((https?://[^)\s]+)\)", line)
        if not m:
            continue
        cell = lambda name: cells[header.index(name)] if name in header and header.index(name) < len(cells) else ""
        out.append(Listed(path.name, cell("company"), cell("title"), m.group(1)))
    return out


def _greenhouse_board(url: str, boards: dict[str, str], company: str) -> tuple[str, str]:
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if host.endswith("greenhouse.io"):
        m = re.search(r"/([^/]+)/jobs/(\d+)", parts.path)
        if m:
            return m.group(1), m.group(2)
    jid = urllib.parse.parse_qs(parts.query).get("gh_jid", [""])[0]
    board = boards.get(norm(company)) or boards.get(host.removeprefix("www.").split(".")[0], "")
    return (board, jid) if jid.isdigit() and board else ("", "")


def check(fetcher: Fetcher, item: Listed, greenhouse_boards: dict[str, str], cache: dict) -> tuple[str, str]:
    """(status, how)."""
    url = item.url
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    try:
        if host == "jobs.ashbyhq.com":
            m = re.match(r"/([^/]+)/([0-9a-fA-F-]{36})", parts.path)
            if m:
                org, job = m.group(1), m.group(2).lower()
                if org not in cache:
                    cache[org] = {str(j.get("id", "")).lower() for j in
                                  (fetcher.json(f"https://api.ashbyhq.com/posting-api/job-board/{org}") or {}).get("jobs") or []}
                return (OPEN, "on the Ashby board") if job in cache[org] else (CLOSED, "not on the Ashby board")
        board, jid = _greenhouse_board(url, greenhouse_boards, item.company)
        if board:
            try:
                fetcher.json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{jid}")
                return OPEN, "Greenhouse job API answers"
            except sources.Gone:
                return CLOSED, "Greenhouse job API: 404"
        if host in ("jobs.lever.co", "jobs.eu.lever.co"):
            m = re.match(r"/([^/]+)/([0-9a-fA-F-]{36})", parts.path)
            if m:
                api = "api.eu.lever.co" if ".eu." in host else "api.lever.co"
                try:
                    fetcher.json(f"https://{api}/v0/postings/{m.group(1)}/{m.group(2)}")
                    return OPEN, "Lever posting API answers"
                except sources.Gone:
                    return CLOSED, "Lever posting API: 404"
        if host.endswith(".myworkdayjobs.com") and "/job/" in parts.path:
            try:
                _, tenant, site = sources.workday_site(url)
                job = parts.path[parts.path.index("/job/"):]
                info = (fetcher.json(f"https://{host}/wday/cxs/{tenant}/{site}{job}") or {}).get("jobPostingInfo") or {}
                if info.get("canApply") is False or info.get("posted") is False:
                    return CLOSED, "Workday: the post no longer takes applications"
                return OPEN, "Workday job page answers"
            except sources.Gone:
                return CLOSED, "Workday job page: 404"
            except ValueError:
                pass
        try:
            final, page = fetcher.get(url)
        except sources.Gone as e:
            return CLOSED, f"page gone ({str(e).split(':')[0]})"
        text = page[:200_000]
        if CLOSED_WORDS.search(re.sub(r"<[^>]+>", " ", text)):
            return CLOSED, "page says the post is closed"
        ids = url_ids(url)
        if ids and not (ids & url_ids(final)) and not any(i in text for i in ids):
            return CLOSED, "redirected away from the post"
        if len(re.sub(r"<[^>]+>|\s+", "", text)) < 200:
            return UNKNOWN, "page drawn by scripts: check by hand"
        return OPEN, "page loads (check by hand that it is the post)"
    except sources.Refused as e:
        return UNKNOWN, f"refused, respected: {e}"
    except sources.FetchError as e:
        return UNKNOWN, f"error: {e}"


def run(conn: sqlite3.Connection, fetcher: Fetcher, lists: list[Path], known: Known, greenhouse_boards: dict[str, str],
        today: date | None = None, progress=lambda _: None, excluded=lambda company: "") -> list[Checked]:
    """`excluded(company)` gives a reason for an excluded employer or industry: such a posting is not checked, not
    listed, and its lead is dropped."""
    day = (today or date.today()).isoformat()
    cache: dict = {}
    seen: set[str] = set()
    results: list[Checked] = []
    for path in lists:
        for item in read_list(path):
            if item.url in seen:
                continue
            seen.add(item.url)
            label = known.match(sources.Found("list", "", "", item.company, item.title, item.url))
            row_id, _, stage = label.partition(" (")
            stage = stage.rstrip(")")
            if stage in APPLIED_STAGES:
                continue  # applied: the tracker follows it
            if excluded(item.company):
                with conn:
                    conn.execute("UPDATE leads SET stage = 'dropped', reason = ?, last_seen = ? WHERE key = ? "
                                 "AND stage IN ('new', 'kept')", (EXCLUDED, day, f"list:{item.url}"))
                continue
            progress(f"re-check: {item.company}, {item.title}")
            status, how = check(fetcher, item, greenhouse_boards, cache)
            results.append(Checked(item, status, how, row_id if label else ""))
            with conn:
                # A posting that could not be checked keeps the stage of its last check.
                conn.execute(
                    """INSERT INTO leads (key, source, company, title, url, stage, reason, first_seen, last_seen, closed_on)
                       VALUES (?, 'list', ?, ?, ?, ?, ?, ?, ?, ?)
                       ON CONFLICT(key) DO UPDATE SET reason = excluded.reason, last_seen = excluded.last_seen,
                         stage = CASE WHEN ? THEN leads.stage ELSE excluded.stage END,
                         closed_on = CASE WHEN ? THEN leads.closed_on ELSE excluded.closed_on END""",
                    (f"list:{item.url}", item.company, item.title, item.url, "closed" if status == CLOSED else "new",
                     f"{item.source_file}: {how}", day, day, day if status == CLOSED else "",
                     status == UNKNOWN, status == UNKNOWN),
                )
                if status == CLOSED and label:
                    updated = conn.execute(
                        f"UPDATE applications SET stage = 'closed', updated_at = strftime('%Y-%m-%dT%H:%M:%S', 'now') "
                        f"WHERE id = ? AND stage IN ({', '.join('?' * len(BEFORE_APPLIED))})",
                        (row_id, *BEFORE_APPLIED),
                    ).rowcount
                    if updated:
                        conn.execute("INSERT INTO events (application_id, kind, detail) VALUES (?, 'closed', ?)",
                                     (row_id, f"re-check {day}: {how}"))
    return results


def render_section(results: list[Checked]) -> list[str]:
    closed = [r for r in results if r.status == CLOSED]
    opened = [r for r in results if r.status == OPEN]
    unknown = [r for r in results if r.status == UNKNOWN]
    cell = lambda s: " ".join(str(s or "").replace("|", "/").split()) or "-"
    lines = [
        "## Re-check of the older lists",
        "",
        f"Postings never applied to: {len(results)}. Closed: {len(closed)}. Open: {len(opened)}. Not checked: {len(unknown)}.",
        "",
        "| Status | Company | Title | List | How | Link |",
        "|---|---|---|---|---|---|",
    ]
    for r in closed + opened + unknown:
        lines.append(f"| {r.status} | {cell(r.item.company)} | {cell(r.item.title)} | {r.item.source_file} | {cell(r.how)} | [link]({r.item.url}) |")
    rows = [r for r in closed if r.tracker_row]
    if rows:
        lines += ["", "Tracker rows to change to stage `closed` (not changed here):", ""]
        lines += [f"- `{r.tracker_row}`" for r in rows]
    return lines
