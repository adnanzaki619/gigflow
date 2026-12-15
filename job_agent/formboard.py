"""Find the Greenhouse or Ashby board behind a posting link whose address does not show it.

Many company sites (a careers page of the company itself) are only a face on a Greenhouse or
Ashby board. The form tool of the workspace reads those boards, but only when the link names the
board. This module looks for the board

1. in the link itself (the tool can read it: nothing to do),
2. in the page that intake saved (an embedded form, a board link, `gh_jid`, the structured data), and
3. in the link that a live fetch ends at after the redirects.

Nothing here works around a refusal: if the site answers the fetch with an error, the answer is
"not found" and the form stays unread. Everything read from the web is untrusted data; only a
board name and a job id (letters, digits, `-`, `_`) are taken out of it.
"""

from __future__ import annotations

import html
import re
import urllib.parse
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from . import intake

_NAME = r"[A-Za-z0-9_-]+"
_ASHBY = re.compile(rf"jobs\.ashbyhq\.com/({_NAME})/([0-9a-fA-F]{{8}}-[0-9a-fA-F]{{4}}-[0-9a-fA-F]{{4}}-[0-9a-fA-F]{{4}}-[0-9a-fA-F]{{12}})")
_ASHBY_ORG = re.compile(rf"jobs\.ashbyhq\.com/({_NAME})(?![A-Za-z0-9_-])")
_ASHBY_JID = re.compile(r"ashby_jid=([0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12})")
_GH_PATH = re.compile(rf"greenhouse\.io/(?:embed/job_app\?for=)?({_NAME})/jobs/(\d+)")
_GH_API = re.compile(rf"boards-api\.greenhouse\.io/v1/boards/({_NAME})/jobs/(\d+)")
_GH_EMBED = re.compile(r"greenhouse\.io/embed/job_app\?([^\"'\s<>\\]+)")
_GH_BOARD = re.compile(rf"(?:job-boards|boards)(?:\.eu)?\.greenhouse\.io/({_NAME})")
_GH_JID = re.compile(r"gh_jid=(\d+)")
_LD_ID = re.compile(r'"identifier"\s*:\s*\{[^{}]*?"value"\s*:\s*"(\d{6,12})"')
_NOT_BOARDS = {"embed", "v1", "api", "jobs", "job_app"}


@dataclass(frozen=True)
class FormTarget:
    url: str  # a link that the form tool understands
    board: str  # Greenhouse board name, if known
    how: str  # where the board was found


def _greenhouse(board: str, job_id: str, how: str) -> FormTarget:
    return FormTarget(f"https://boards.greenhouse.io/{board}/jobs/{job_id}", board, how)


def find_board(text: str, base_url: str, how: str) -> FormTarget | None:
    """The board named in a link or a page, or None. `base_url` is the link of the posting."""
    text = html.unescape(text)
    if m := _ASHBY.search(text):
        return FormTarget(f"https://jobs.ashbyhq.com/{m.group(1)}/{m.group(2)}", "", how)
    if j := _ASHBY_JID.search(text):
        for o in _ASHBY_ORG.finditer(text):
            if o.group(1) not in _NOT_BOARDS:
                return FormTarget(f"https://jobs.ashbyhq.com/{o.group(1)}/{j.group(1)}", "", how)
    for pattern in (_GH_API, _GH_PATH):
        for m in pattern.finditer(text):
            if m.group(1) not in _NOT_BOARDS:
                return _greenhouse(m.group(1), m.group(2), how)
    for m in _GH_EMBED.finditer(text):
        query = urllib.parse.parse_qs(m.group(1))
        board, token = (query.get("for") or [""])[0], (query.get("token") or [""])[0]
        if re.fullmatch(_NAME, board) and token.isdigit():
            return _greenhouse(board, token, how)
    if m := _GH_JID.search(text):
        job_id = m.group(1)
        boards = [b for b in _GH_BOARD.findall(text) if b not in _NOT_BOARDS]
        if boards:
            return _greenhouse(boards[0], job_id, how)
        return FormTarget(_with_param(base_url, "gh_jid", job_id), "", how + " (board name guessed from the site)")
    if m := _LD_ID.search(text):
        # The structured data of a Greenhouse board page has the job id here. Other sites may use the
        # field too: the form tool checks the guess against the board API and says so if it is wrong.
        return FormTarget(_with_param(base_url, "gh_jid", m.group(1)), "",
                          how + " (job id of the structured data, board name guessed from the site)")
    return None


def _with_param(url: str, name: str, value: str) -> str:
    parts = urllib.parse.urlsplit(url)
    query = urllib.parse.parse_qsl(parts.query, keep_blank_values=True)
    if any(k == name for k, _ in query):
        return url
    query.append((name, value))
    return urllib.parse.urlunsplit(parts._replace(query=urllib.parse.urlencode(query)))


def resolve(
    folder: Path | None,
    url: str,
    fetch: Callable[[str], tuple[str, str]] = intake.fetch_page,
) -> FormTarget | None:
    """The board behind `url`, or None when the link already names it or nothing is found."""
    if find_board(url, url, "link"):
        return None  # the form tool reads this link as it is
    if folder is not None:
        pages = sorted((folder / "archive").glob("post-page-*.html"))
        if pages:
            page = pages[-1].read_text(encoding="utf-8-sig", errors="replace")
            if target := find_board(page, url, "saved page"):
                return target
    try:
        final_url, page = fetch(url)
    except intake.IntakeError:
        return None  # includes a refusal of the site: respected, not worked around
    if final_url != url and (target := find_board(final_url, final_url, "redirect")):
        return target
    return find_board(page, final_url or url, "page")
