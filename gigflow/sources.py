"""Public job sources for `gigflow discover`: the job-board APIs of Greenhouse, Ashby and Lever, and careers
pages that carry schema.org `JobPosting` data.

Rules of every fetch:
- robots.txt of the host is read first and obeyed, with its Crawl-delay (RFC 9309: a disallowed path is not fetched;
  a server error or no answer on robots.txt means do not fetch from this host; a 4xx answer means there is no file).
- An HTTP 401, 403, 429 or 451 is a refusal. It is reported and nothing else is tried: no other headers, no retry.
- A short pause between two requests to the same host.
- No personal data in any request: the URLs carry only board names and job ids.
Everything read from the web is untrusted data.
"""

from __future__ import annotations

import html
import json
import re
import time
import urllib.error
import urllib.parse
import urllib.request
import urllib.robotparser
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Callable, Iterable

from .intake import USER_AGENT, html_to_text

REFUSAL_CODES = (401, 403, 429, 451)
GONE_CODES = (404, 410)


class FetchError(Exception):
    """The page could not be read (network, server error, not JSON)."""


class Refused(FetchError):
    """The site refused the fetch (robots.txt or an HTTP refusal). Respected, not worked around."""


class Gone(FetchError):
    """HTTP 404 or 410."""


@dataclass
class Fetcher:
    """GET with robots.txt, refusals respected and a pause per host. `opener` is urllib's urlopen (tests pass a fake)."""

    delay: float = 1.0
    timeout: float = 40
    opener: Callable[..., Any] | None = None
    sleep: Callable[[float], None] = time.sleep
    _robots: dict[str, urllib.robotparser.RobotFileParser | None] = field(default_factory=dict)
    _last: dict[str, float] = field(default_factory=dict)
    requests: int = 0

    def _open(self, url: str):
        opener = self.opener or urllib.request.urlopen
        request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT, "Accept": "*/*"})
        parts = urllib.parse.urlsplit(url)
        host = parts.netloc
        robots = self._robots.get(f"{parts.scheme}://{host}")
        crawl_delay = (robots.crawl_delay(USER_AGENT) or 0) if robots is not None else 0
        wait = self._last.get(host, 0) + max(self.delay, float(crawl_delay)) - time.monotonic()
        if wait > 0:
            self.sleep(wait)
        self._last[host] = time.monotonic()
        self.requests += 1
        return opener(request, timeout=self.timeout)

    def _read(self, url: str) -> tuple[int, str, str]:
        try:
            with self._open(url) as response:
                charset = response.headers.get_content_charset() or "utf-8"
                return 200, response.geturl() or url, response.read().decode(charset, errors="replace")
        except urllib.error.HTTPError as e:
            return e.code, url, ""
        except (urllib.error.URLError, OSError, ValueError, LookupError) as e:
            raise FetchError(f"could not read {url}: {e}") from None

    def robots(self, url: str) -> urllib.robotparser.RobotFileParser | None:
        """The parsed robots.txt of the host; None when the host must not be fetched at all."""
        parts = urllib.parse.urlsplit(url)
        origin = f"{parts.scheme}://{parts.netloc}"
        if origin not in self._robots:
            parser = urllib.robotparser.RobotFileParser(origin + "/robots.txt")
            try:
                status, _, text = self._read(origin + "/robots.txt")
            except FetchError:
                status, text = 503, ""
            if status == 200:
                parser.parse(text.splitlines())
            elif status >= 500:
                parser = None  # RFC 9309 2.3.1.4: unreachable robots.txt means no crawling
            else:
                parser.parse([])  # RFC 9309 2.3.1.3: a 4xx answer means no robots.txt (API hosts answer 401 to any path)
            self._robots[origin] = parser
        return self._robots[origin]

    def get(self, url: str) -> tuple[str, str]:
        """(final URL, text). Raises Refused, Gone or FetchError."""
        robots = self.robots(url)
        if robots is None:
            raise Refused(f"robots.txt of {urllib.parse.urlsplit(url).netloc} could not be read or refuses all fetches")
        if not robots.can_fetch(USER_AGENT, url):
            raise Refused(f"robots.txt disallows {url}")
        status, final, text = self._read(url)
        if status in REFUSAL_CODES:
            raise Refused(f"the site refused the fetch (HTTP {status}): {url}")
        if status in GONE_CODES:
            raise Gone(f"HTTP {status}: {url}")
        if status != 200:
            raise FetchError(f"HTTP {status}: {url}")
        return final, text

    def json(self, url: str) -> Any:
        _, text = self.get(url)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            raise FetchError(f"not JSON: {url}") from None


@dataclass
class Found:
    """One posting as a source reports it."""

    source: str  # greenhouse, ashby, lever, page
    board: str
    job_id: str
    company: str
    title: str
    url: str
    locations: tuple[str, ...] = ()
    remote: bool = False
    posted: str = ""  # YYYY-MM-DD, "" when the source gives none
    text: str = ""
    employment: str = ""  # full time, intern, contract ... when the source says

    @property
    def key(self) -> str:
        return f"{self.source}:{self.board}:{self.job_id}"

    @property
    def location(self) -> str:
        return "; ".join(dict.fromkeys(x for x in self.locations if x))


# --- dates -------------------------------------------------------------------

def iso_day(value: Any) -> str:
    """YYYY-MM-DD of an ISO text or a millisecond timestamp; "" if unreadable."""
    if isinstance(value, (int, float)) and value > 0:
        return datetime.fromtimestamp(value / 1000, tz=timezone.utc).date().isoformat()
    if isinstance(value, str):
        m = re.match(r"\d{4}-\d{2}-\d{2}", value.strip())
        if m:
            return m.group(0)
    return ""


# --- Greenhouse ---------------------------------------------------------------

def greenhouse(fetcher: Fetcher, board: str, company: str = "") -> list[Found]:
    data = fetcher.json(f"https://boards-api.greenhouse.io/v1/boards/{urllib.parse.quote(board)}/jobs?content=true")
    out = []
    for job in (data or {}).get("jobs") or []:
        if not isinstance(job, dict):
            continue
        locations = [(job.get("location") or {}).get("name") or ""]
        for office in job.get("offices") or []:
            if isinstance(office, dict):
                locations.append(office.get("location") or office.get("name") or "")
        text = html_to_text(html.unescape(job.get("content") or ""))
        out.append(Found(
            "greenhouse", board, str(job.get("id") or ""), company or job.get("company_name") or board,
            " ".join(str(job.get("title") or "").split()), job.get("absolute_url") or "",
            tuple(x for x in locations if x), _says_remote(locations),
            iso_day(job.get("first_published") or job.get("updated_at")), text,
        ))
    return out


# --- Ashby --------------------------------------------------------------------

def ashby(fetcher: Fetcher, board: str, company: str = "") -> list[Found]:
    data = fetcher.json(f"https://api.ashbyhq.com/posting-api/job-board/{urllib.parse.quote(board)}?includeCompensation=true")
    out = []
    for job in (data or {}).get("jobs") or []:
        if not isinstance(job, dict) or job.get("isListed") is False:
            continue
        locations = [job.get("location") or ""]
        for extra in job.get("secondaryLocations") or []:
            if isinstance(extra, dict):
                locations.append(extra.get("location") or "")
        country = (((job.get("address") or {}).get("postalAddress") or {}).get("addressCountry") or "")
        if country and not any(country.lower() in x.lower() for x in locations):
            locations.append(country)
        workplace = str(job.get("workplaceType") or "")
        text = job.get("descriptionPlain") or html_to_text(job.get("descriptionHtml") or "")
        summary = (job.get("compensation") or {}).get("compensationTierSummary") if isinstance(job.get("compensation"), dict) else ""
        if summary:
            text = f"Compensation: {summary}\n\n{text}"
        out.append(Found(
            "ashby", board, str(job.get("id") or ""), company or board, " ".join(str(job.get("title") or "").split()),
            job.get("jobUrl") or f"https://jobs.ashbyhq.com/{board}/{job.get('id')}",
            tuple(x for x in locations if x),
            bool(job.get("isRemote")) or workplace.lower() == "remote" or _says_remote(locations),
            iso_day(job.get("publishedAt")), text.strip(), str(job.get("employmentType") or ""),
        ))
    return out


# --- Lever --------------------------------------------------------------------

def lever(fetcher: Fetcher, board: str, company: str = "", region: str = "") -> list[Found]:
    host = "api.eu.lever.co" if region == "eu" else "api.lever.co"
    data = fetcher.json(f"https://{host}/v0/postings/{urllib.parse.quote(board)}?mode=json")
    out = []
    for job in data if isinstance(data, list) else []:
        if not isinstance(job, dict):
            continue
        cats = job.get("categories") or {}
        locations = list(cats.get("allLocations") or []) or [cats.get("location") or ""]
        if job.get("country"):
            locations.append(str(job["country"]))
        parts = [job.get("descriptionPlain") or ""]
        for block in job.get("lists") or []:
            if isinstance(block, dict):
                parts.append(f"{block.get('text') or ''}\n{html_to_text(block.get('content') or '')}")
        parts.append(job.get("additionalPlain") or "")
        out.append(Found(
            "lever", board, str(job.get("id") or ""), company or board, " ".join(str(job.get("text") or "").split()),
            job.get("hostedUrl") or "", tuple(str(x) for x in locations if x),
            str(job.get("workplaceType") or "").lower() == "remote" or _says_remote(locations),
            iso_day(job.get("createdAt")), "\n".join(p for p in parts if p).strip(), str(cats.get("commitment") or ""),
        ))
    return out


# --- careers pages with schema.org JobPosting data ---------------------------------

def _ld_objects(page: str) -> Iterable[dict]:
    for m in re.finditer(r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', page, re.I | re.S):
        try:
            data = json.loads(html.unescape(m.group(1)).strip())
        except json.JSONDecodeError:
            continue
        stack = [data]
        while stack:
            item = stack.pop()
            if isinstance(item, list):
                stack.extend(item)
            elif isinstance(item, dict):
                yield item
                stack.extend(v for k, v in item.items() if k in ("@graph", "itemListElement", "item"))


def _place(loc: Any) -> str:
    if isinstance(loc, list):
        return "; ".join(filter(None, (_place(x) for x in loc)))
    if not isinstance(loc, dict):
        return str(loc or "")
    address = loc.get("address") or loc
    if isinstance(address, str):
        return address
    parts = [address.get("addressLocality"), address.get("addressRegion"), address.get("addressCountry")]
    parts = [p.get("name") if isinstance(p, dict) else p for p in parts]
    return ", ".join(str(p) for p in parts if p) or str(loc.get("name") or "")


def page(fetcher: Fetcher, url: str, company: str = "") -> list[Found]:
    """The `JobPosting` objects of one careers page (a listing or a single post)."""
    final, text = fetcher.get(url)
    out = []
    for obj in _ld_objects(text):
        kind = obj.get("@type")
        if kind != "JobPosting" and not (isinstance(kind, list) and "JobPosting" in kind):
            continue
        org = obj.get("hiringOrganization") or {}
        locations = [_place(obj.get("jobLocation"))]
        remote = str(obj.get("jobLocationType") or "").upper() == "TELECOMMUTE"
        if remote:
            locations.append("Remote " + _place(obj.get("applicantLocationRequirements")))
        link = obj.get("url") or final
        ident = obj.get("identifier")
        job_id = (ident.get("value") if isinstance(ident, dict) else ident) or link
        out.append(Found(
            "page", urllib.parse.urlsplit(url).netloc, str(job_id), company or (org.get("name") if isinstance(org, dict) else "") or "",
            " ".join(html.unescape(str(obj.get("title") or "")).split()), link, tuple(x.strip() for x in locations if x.strip()),
            remote, iso_day(obj.get("datePosted")), html_to_text(html.unescape(str(obj.get("description") or ""))),
            str(obj.get("employmentType") or ""),
        ))
    return out


def _says_remote(locations: Iterable[str]) -> bool:
    return any(re.search(r"\bremote\b|\banywhere\b", x or "", re.I) for x in locations)


# --- one company --------------------------------------------------------------

@dataclass
class Target:
    name: str
    greenhouse: str = ""
    ashby: str = ""
    lever: str = ""
    lever_region: str = ""
    pages: tuple[str, ...] = ()
    growth: str = ""  # a startup / growth mark from a public source (e.g. "YC W24", "Series B 2026"), shown in the list
    sponsors: bool = False  # abroad: a post that says nothing about a visa is kept (the employer is known to sponsor)
    max_applications: int = 0
    window_days: int = 0
    industries: tuple[str, ...] = ()  # the company's industries, matched against the excluded industries


@dataclass
class BoardResult:
    target: Target
    source: str
    board: str
    found: list[Found] = field(default_factory=list)
    error: str = ""
    refused: bool = False


def read_target(fetcher: Fetcher, target: Target) -> list[BoardResult]:
    """Every board of one company. An error on one board does not stop the others."""
    jobs: list[tuple[str, str, Callable[[], list[Found]]]] = []
    if target.greenhouse:
        jobs.append(("greenhouse", target.greenhouse, lambda: greenhouse(fetcher, target.greenhouse, target.name)))
    if target.ashby:
        jobs.append(("ashby", target.ashby, lambda: ashby(fetcher, target.ashby, target.name)))
    if target.lever:
        jobs.append(("lever", target.lever, lambda: lever(fetcher, target.lever, target.name, target.lever_region)))
    for url in target.pages:
        jobs.append(("page", urllib.parse.urlsplit(url).netloc, lambda url=url: page(fetcher, url, target.name)))
    results = []
    for source, board, run in jobs:
        result = BoardResult(target, source, board)
        try:
            result.found = run()
        except Refused as e:
            result.error, result.refused = str(e), True
        except FetchError as e:
            result.error = str(e)
        results.append(result)
    return results


def a16z_member(fetcher: Fetcher, name: str) -> bool:
    """Is the company in the a16z portfolio job board? Its page there has the company's name in the title; an unknown
    name gets the generic title of the board."""
    slug = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")
    _, page = fetcher.get(f"https://jobs.a16z.com/company/{slug}")
    m = re.search(r"<title>([^<|]*)\|", page)
    return bool(m and re.sub(r"[^a-z0-9]", "", m.group(1).lower()) == re.sub(r"[^a-z0-9]", "", name.lower()))


# --- Hacker News "Who is hiring" (experimental) --------------------------------------

HN_SEARCH = "https://hn.algolia.com/api/v1/search_by_date?tags=story,author_whoishiring&hitsPerPage=10"
HN_ITEM = "https://hn.algolia.com/api/v1/items/{id}"
_ROLE = re.compile(r"engineer|developer|programmer|\bSWE\b|\bSDE\b|member of technical staff", re.I)
_PLACEISH = re.compile(r"remote|onsite|on-site|hybrid|\b[A-Z]{2}\b|,|canada|usa|\bUS\b|\bUK\b|europe|anywhere", re.I)


def hn_whoishiring(fetcher: Fetcher) -> list[Found]:
    """Top-level comments of the newest "Ask HN: Who is hiring?" thread, through the official HN Algolia API.
    Experimental: a comment is free text; its first line ("Company | Role | Place | ...") gives company, title and
    place, the rest is the text of the post."""
    hits = (fetcher.json(HN_SEARCH) or {}).get("hits") or []
    story = next((h for h in hits if str(h.get("title", "")).lower().startswith("ask hn: who is hiring")), None)
    if not story:
        return []
    thread = fetcher.json(HN_ITEM.format(id=story["objectID"])) or {}
    out = []
    for comment in thread.get("children") or []:
        if not isinstance(comment, dict) or not comment.get("text"):
            continue
        text = html_to_text(html.unescape(comment["text"]))
        header = next((line for line in text.splitlines() if line.strip()), "")
        parts = [p.strip() for p in re.split(r"\s+\|\s+|\s+•\s+", header) if p.strip()]
        if len(parts) < 2:
            continue
        roles = [p for p in parts[1:] if _ROLE.search(p)]
        places = [p for p in parts[1:] if p not in roles and _PLACEISH.search(p) and len(p) < 80]
        if not roles:
            continue
        out.append(Found(
            "hn", str(story["objectID"]), str(comment.get("id") or ""), parts[0][:80], "; ".join(roles)[:200],
            f"https://news.ycombinator.com/item?id={comment.get('id')}", tuple(places),
            any(re.search(r"\bremote\b", p, re.I) for p in places), iso_day(comment.get("created_at")), text,
        ))
    return out
