"""Liveness: a posting is listed (and fit-checked) only while it is still open at its source.

Stale posts are the common failure of job lists built from public data, so every post the filters keep is checked
once more before it reaches the list:
- The source itself says the post is closed: a Workday post that no longer takes applications, a SmartRecruiters
  post marked inactive, a JazzHR post page that answers 404 or 410.
- Its schema.org `validThrough` day has passed (careers pages, JazzHR, Workday).
- A post from a source whose answer in this run is the board's own current state (the Greenhouse, Ashby and Lever
  lists, a JazzHR, SmartRecruiters or Workday post page read in this run, the HN thread read in this run) needs no
  second request.
- Anything else (a post of a careers listing page whose own page was not read in this run) is fetched again from its
  own link with the rules of `recheck.check` (HTTP 404 or 410, a page that says it is closed, a redirect away).
A check that cannot be made (refused, network error) keeps the post, with a blocker that says so.
"""

from __future__ import annotations

from datetime import date
from typing import Iterable

from . import sources
from .sources import Found

EXPIRED = "expired: closed at its source"
FRESH = ("greenhouse", "ashby", "lever", "jazzhr", "smartrecruiters", "workday", "hn")


def check(fetcher: sources.Fetcher, found: Found, today: date, read_urls: Iterable[str] = (),
          cache: dict | None = None) -> tuple[bool | None, str]:
    """(open?, how). open is None when the check could not be made."""
    if found.closed:
        return False, found.closed
    if found.expires and found.expires < today.isoformat():
        return False, f"its closing date ({found.expires}) has passed"
    if found.source in FRESH:
        return True, "on its board in this run"
    if found.source == "page" and found.url in set(read_urls):
        return True, "its page was read in this run"
    if not found.url.startswith("https://"):
        return None, "no link to check"
    from .recheck import CLOSED, UNKNOWN, Listed
    from .recheck import check as recheck_link

    status, how = recheck_link(fetcher, Listed("", found.company, found.title, found.url), {}, cache if cache is not None else {})
    if status == UNKNOWN:
        return None, how
    return status != CLOSED, how
