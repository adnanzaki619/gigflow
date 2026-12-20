"""Public job sources for `gigflow discover`: the job-board APIs of Greenhouse, Ashby and Lever, JazzHR boards
(`<name>.applytojob.com`), the SmartRecruiters posting API, Workday career sites (the JSON their own pages read;
unofficial, so few requests and a longer pause), the public job lists of Workable, Recruitee, BambooHR and Rippling
boards, and careers pages that carry schema.org `JobPosting` data.

Rules of every fetch:
- robots.txt of the host is read first and obeyed, with its Crawl-delay (RFC 9309: a disallowed path is not fetched;
  a server error or no answer on robots.txt means do not fetch from this host; a 4xx answer means there is no file).
- An HTTP 401, 403, 429 or 451 is a refusal. It is reported and nothing else is tried: no other headers, no retry.
- A short pause between two requests to the same host (longer on Workday hosts).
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
from datetime import date, datetime, timedelta, timezone
from typing import Any, Callable, Iterable

from .intake import USER_AGENT, IntakeError, html_to_text

REFUSAL_CODES = (401, 403, 429, 451)
GONE_CODES = (404, 410)
SLOW_HOSTS = {"myworkdayjobs.com": 3.0}  # host suffix -> least seconds between two requests (unofficial endpoints)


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

    def _open(self, url: str, data: bytes | None = None, headers: dict[str, str] | None = None):
        opener = self.opener or urllib.request.urlopen
        request = urllib.request.Request(url, data=data, headers={"User-Agent": USER_AGENT, "Accept": "*/*", **(headers or {})},
                                         method="POST" if data is not None else "GET")
        parts = urllib.parse.urlsplit(url)
        host = parts.netloc
        robots = self._robots.get(f"{parts.scheme}://{host}")
        crawl_delay = (robots.crawl_delay(USER_AGENT) or 0) if robots is not None else 0
        slow = max((d for suffix, d in SLOW_HOSTS.items() if host == suffix or host.endswith("." + suffix)), default=0.0)
        wait = self._last.get(host, 0) + max(self.delay, float(crawl_delay), slow if self.delay else 0.0) - time.monotonic()
        if wait > 0:
            self.sleep(wait)
        self._last[host] = time.monotonic()
        self.requests += 1
        return opener(request, timeout=self.timeout)

    def _read(self, url: str, data: bytes | None = None, headers: dict[str, str] | None = None) -> tuple[int, str, str]:
        try:
            with self._open(url, data, headers) as response:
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

    def get(self, url: str, data: bytes | None = None, headers: dict[str, str] | None = None) -> tuple[str, str]:
        """(final URL, text). Raises Refused, Gone or FetchError. With `data`, a POST (robots.txt is read the same)."""
        robots = self.robots(url)
        if robots is None:
            raise Refused(f"robots.txt of {urllib.parse.urlsplit(url).netloc} could not be read or refuses all fetches")
        if not robots.can_fetch(USER_AGENT, url):
            raise Refused(f"robots.txt disallows {url}")
        status, final, text = self._read(url, data, headers)
        if status in REFUSAL_CODES:
            raise Refused(f"the site refused the fetch (HTTP {status}): {url}")
        if status in GONE_CODES:
            raise Gone(f"HTTP {status}: {url}")
        if status != 200:
            raise FetchError(f"HTTP {status}: {url}")
        return final, text

    def json(self, url: str, body: Any = None) -> Any:
        """The JSON answer of a GET, or of a POST of `body` as JSON when it is given."""
        headers = {"Accept": "application/json"}
        data = None
        if body is not None:
            data = json.dumps(body).encode("utf-8")
            headers["Content-Type"] = "application/json"
        _, text = self.get(url, data, headers)
        try:
            return json.loads(text)
        except json.JSONDecodeError:
            raise FetchError(f"not JSON: {url}") from None


@dataclass
class Found:
    """One posting as a source reports it."""

    source: str  # greenhouse, ashby, lever, jazzhr, smartrecruiters, workday, workable, recruitee, bamboohr, rippling, page, hn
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
    expires: str = ""  # YYYY-MM-DD after which the source says the post is closed (schema.org validThrough)
    closed: str = ""  # why the source itself says the post is no longer open ("" when it does not)
    text_missing: str = ""  # why the page of the post was not read when it was wanted ("" when read or not wanted)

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
    return _job_postings(text, final, "page", urllib.parse.urlsplit(url).netloc, company)


def _job_postings(text: str, final: str, source: str, board: str, company: str) -> list[Found]:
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
            source, board, str(job_id), company or (org.get("name") if isinstance(org, dict) else "") or "",
            " ".join(html.unescape(str(obj.get("title") or "")).split()), link, tuple(x.strip() for x in locations if x.strip()),
            remote, iso_day(obj.get("datePosted")), html_to_text(html.unescape(str(obj.get("description") or ""))),
            str(obj.get("employmentType") or ""), iso_day(obj.get("validThrough")),
        ))
    return out


# --- JazzHR ---------------------------------------------------------------------

def jazzhr(fetcher: Fetcher, board: str, company: str = "", want: Callable[[str], bool] | None = None) -> list[Found]:
    """The openings of `https://<board>.applytojob.com/apply` (a plain page that lists every open post). The page of a
    post is read only when `want(title)` is true; it carries schema.org `JobPosting` data (text, date, validThrough).
    A post page that answers 404 or 410 is reported as closed."""
    host = f"{urllib.parse.quote(board)}.applytojob.com"
    _, listing = fetcher.get(f"https://{host}/apply")
    out = []
    links = re.finditer(r'<a href="(https://' + re.escape(host) + r'/apply/([A-Za-z0-9]{6,})/[^"]*)"[^>]*>(.*?)</a>(.*?)(?=<a href="https://'
                        + re.escape(host) + r'/apply/[A-Za-z0-9]{6,}/|$)', listing, re.S)
    seen = set()
    for m in links:
        link, job_id, title = m.group(1), m.group(2), " ".join(html.unescape(re.sub(r"<[^>]+>", " ", m.group(3))).split())
        if job_id in seen or not title:
            continue
        seen.add(job_id)
        place = re.search(r"fa-map-marker[^>]*></i>\s*([^<]*)", m.group(4)[:600])
        found = Found("jazzhr", board, job_id, company or board, title, link,
                      (html.unescape(place.group(1)).strip(),) if place and place.group(1).strip() else ())
        found.remote = _says_remote(found.locations)
        if want is None or want(title):
            try:
                final, text = fetcher.get(link)
                post = next(iter(_job_postings(text, final, "jazzhr", board, company)), None)
                if post:
                    found.text, found.posted, found.employment, found.expires = post.text, post.posted, post.employment, post.expires
                    found.locations = post.locations or found.locations
                    found.remote = found.remote or post.remote or _says_remote(found.locations)
            except Gone as e:
                found.closed = f"post page gone ({str(e).split(':')[0]})"
        out.append(found)
    return out


# --- SmartRecruiters ---------------------------------------------------------------

SMARTRECRUITERS_API = "https://api.smartrecruiters.com/v1/companies/{company}/postings"


def smartrecruiters(fetcher: Fetcher, board: str, company: str = "", want: Callable[[str], bool] | None = None,
                    max_pages: int = 10) -> tuple[list[Found], bool]:
    """The public posting API of SmartRecruiters (`board` is the company identifier of its career site). The list gives
    title, place and date; the text of a post is read only when `want(title)` is true. (found, read completely)."""
    base = SMARTRECRUITERS_API.format(company=urllib.parse.quote(board))
    items: list[dict] = []
    total = 0
    for n in range(max_pages):
        data = fetcher.json(f"{base}?limit=100&offset={n * 100}") or {}
        page_items = [x for x in data.get("content") or [] if isinstance(x, dict)]
        total = int(data.get("totalFound") or 0) if n == 0 else total
        items += page_items
        if len(page_items) < 100 or len(items) >= total:
            break
    out = []
    for job in items:
        loc = job.get("location") or {}
        place = loc.get("fullLocation") or ", ".join(str(x) for x in (loc.get("city"), loc.get("region"), loc.get("country")) if x)
        remote = bool(loc.get("remote")) or _says_remote([place])
        job_id = str(job.get("id") or "")
        found = Found(
            "smartrecruiters", board, job_id, company or (job.get("company") or {}).get("name") or board,
            " ".join(str(job.get("name") or "").split()), f"https://jobs.smartrecruiters.com/{board}/{job_id}",
            (place,) if place else (), remote, iso_day(job.get("releasedDate")), "",
            str((job.get("typeOfEmployment") or {}).get("label") or ""),
        )
        if job_id and (want is None or want(found.title)):
            try:
                detail = fetcher.json(f"{base}/{urllib.parse.quote(job_id)}") or {}
                sections = ((detail.get("jobAd") or {}).get("sections") or {})
                found.text = "\n\n".join(
                    f"{(sections.get(k) or {}).get('title') or ''}\n{html_to_text(html.unescape((sections.get(k) or {}).get('text') or ''))}".strip()
                    for k in ("companyDescription", "jobDescription", "qualifications", "additionalInformation")
                    if isinstance(sections.get(k), dict)).strip()
                found.url = detail.get("postingUrl") or found.url
                if detail.get("active") is False:
                    found.closed = "SmartRecruiters marks the post inactive"
            except Gone:
                found.closed = "SmartRecruiters posting API: 404"
        out.append(found)
    return out, len(items) >= total


# --- Workday --------------------------------------------------------------------------

WORKDAY_PAGE = 20  # the most the career-site JSON gives per request
WORKDAY_MAX_PAGES = 5  # per search: at most 100 posts, to keep the request count low (an unofficial endpoint)
WORKDAY_MAX_DETAILS = 40


def workday_site(url: str) -> tuple[str, str, str]:
    """(host, tenant, site) of a Workday career-site link such as https://acme.wd5.myworkdayjobs.com/en-US/AcmeCareers."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme != "https" or not host.endswith(".myworkdayjobs.com"):
        raise ValueError(f"not a Workday career-site link (https://<tenant>.wdN.myworkdayjobs.com/<site>): {url}")
    segments = [s for s in parts.path.split("/") if s and not re.fullmatch(r"[a-z]{2}-[A-Z]{2}", s)]
    if not segments:
        raise ValueError(f"the Workday link names no career site: {url}")
    return host, host.split(".")[0], segments[0]


def _posted_ago(text: str, today: date) -> str:
    """"Posted Today", "Posted Yesterday", "Posted 3 Days Ago" -> YYYY-MM-DD; "30+ Days Ago" or unreadable -> ""."""
    t = (text or "").lower()
    if "today" in t:
        return today.isoformat()
    if "yesterday" in t:
        return (today - timedelta(days=1)).isoformat()
    m = re.search(r"(\d+)\s+days?\s+ago", t)
    return (today - timedelta(days=int(m.group(1)))).isoformat() if m and "+" not in t else ""


def workday(fetcher: Fetcher, url: str, company: str = "", search: Iterable[str] = (), want: Callable[[str], bool] | None = None,
            today: date | None = None) -> tuple[list[Found], bool, str]:
    """The posts of one Workday career site, from the JSON its own pages read (`/wday/cxs/<tenant>/<site>/jobs`).
    With `search` terms, one search per term (not a complete list); without, the whole site up to the page limit.
    The text of a post is read only when `want(title)` is true (at most WORKDAY_MAX_DETAILS per site); a post that
    can no longer be applied to is reported as closed.

    A refused or failed request after the first list page does not lose what was already read: the posts listed so far
    are kept, a post whose page was not read says so in `text_missing`, and the read counts as partial (never complete,
    so no lead is closed from it). After a refusal (HTTP 429 and the like) no further page of the site is asked for.
    (found, read completely, partial: why the read is partial or "")."""
    host, tenant, site = workday_site(url)
    today = today or date.today()
    api = f"https://{host}/wday/cxs/{urllib.parse.quote(tenant)}/{urllib.parse.quote(site)}"
    complete = not search
    partial = ""
    refused = ""
    listed: dict[str, dict] = {}
    for term in list(search) or [""]:
        total = 0
        paths: set[str] = set()
        for n in range(WORKDAY_MAX_PAGES):
            try:
                data = fetcher.json(f"{api}/jobs", {"appliedFacets": {}, "limit": WORKDAY_PAGE, "offset": n * WORKDAY_PAGE,
                                                     "searchText": term}) or {}
            except FetchError as e:
                if not listed:
                    raise  # nothing read yet: the board was not read at all
                complete = False
                partial = f"the list stopped early: {e}"
                if isinstance(e, Refused):
                    refused = str(e)
                break
            rows = data.get("jobPostings") if isinstance(data, dict) else None
            if not isinstance(rows, list):
                complete = False
                partial = "the list has no readable jobPostings array"
                break
            if n == 0:  # later pages can report zero even when they contain posts
                value = str(data.get("total"))
                total = int(value) if value.isdecimal() else -1
            posts = [p for p in rows if isinstance(p, dict) and isinstance(p.get("externalPath"), str)
                     and p["externalPath"].strip()]
            for p in posts:
                paths.add(p["externalPath"])
                listed.setdefault(p["externalPath"], p)
            if len(posts) != len(rows) or total < 0:
                complete = False
                partial = "the list has missing paths or no valid total"
                break
            if len(posts) < WORKDAY_PAGE or (n + 1) * WORKDAY_PAGE >= total:
                if len(paths) != total:
                    complete = False
                    partial = f"the list returned {len(paths)} distinct post(s), expected {total}"
                break
        else:
            complete = False
            partial = "the list reached the page limit"
        if refused:
            break
    out = []
    details = 0
    missing = 0
    for path, p in listed.items():
        bullets = [str(b) for b in p.get("bulletFields") or []]
        job_id = (bullets[0] if bullets else "") or path.rsplit("_", 1)[-1]
        place = str(p.get("locationsText") or "")
        found = Found("workday", f"{host}/{site}", job_id, company or tenant, " ".join(str(p.get("title") or "").split()),
                      f"https://{host}/{site}{path}", (place,) if place and not re.fullmatch(r"\d+ Locations", place) else (),
                      _says_remote([place]), _posted_ago(str(p.get("postedOn") or ""), today))
        if want is None or want(found.title):
            details += 1
            if refused:
                found.text_missing = f"not asked for: the site refused an earlier request ({refused})"
            elif details > WORKDAY_MAX_DETAILS:
                found.text_missing = "not asked for: the post page limit was reached"
            else:
                try:
                    detail = fetcher.json(f"{api}{path}")
                    info = detail.get("jobPostingInfo") if isinstance(detail, dict) else None
                    if not isinstance(info, dict):
                        raise FetchError("unreadable Workday jobPostingInfo")
                    places = [str(info.get("location") or "")] + [str(x) for x in info.get("additionalLocations") or []]
                    found.locations = tuple(x for x in places if x) or found.locations
                    found.remote = _says_remote(found.locations) or "remote" in str(info.get("remoteType") or "").lower()
                    found.text = html_to_text(html.unescape(str(info.get("jobDescription") or "")))
                    found.posted = iso_day(info.get("startDate")) or found.posted
                    found.employment = str(info.get("timeType") or "")
                    found.url = info.get("externalUrl") or found.url
                    found.expires = iso_day(info.get("endDate"))
                    if info.get("canApply") is False or info.get("posted") is False:
                        found.closed = "Workday: the post no longer takes applications"
                    elif not found.text:
                        found.text_missing = "no job description on the post page"
                except Gone:
                    found.closed = "Workday job page: 404"
                except Refused as e:
                    refused = str(e)
                    found.text_missing = f"refused: {e}"
                except FetchError as e:
                    found.text_missing = f"could not be read: {e}"
            if found.text_missing:
                missing += 1
        out.append(found)
    if missing:
        complete = False
        partial = "; ".join(x for x in (partial, f"{missing} post page(s) not read"
                                         + (f" (the site refused: {refused})" if refused else "")) if x)
    return out, complete, partial


# --- Workable, Recruitee, BambooHR, Rippling ------------------------------------------------

def _subdomain(board: str) -> str:
    """A board name used as a host label (`<board>.recruitee.com`): letters, digits and hyphens only."""
    if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*", board or ""):
        raise ValueError(f"not a board name: {board!r}")
    return board.lower()


def _joined(*parts: Any) -> str:
    return ", ".join(dict.fromkeys(str(p).strip() for p in parts if p and str(p).strip()))


def workable(fetcher: Fetcher, board: str, company: str = "") -> list[Found]:
    """Every published post of a Workable account, with its text, from the account's public jobs widget
    (`apply.workable.com/api/v1/widget/accounts/<board>?details=true`, the data its embeddable job list reads)."""
    data = fetcher.json(f"https://apply.workable.com/api/v1/widget/accounts/{urllib.parse.quote(board)}?details=true") or {}
    out = []
    for job in data.get("jobs") or []:
        if not isinstance(job, dict) or not job.get("shortcode"):
            continue
        places = [_joined(x.get("city"), x.get("region"), x.get("country")) for x in job.get("locations") or []
                  if isinstance(x, dict) and not x.get("hidden")]
        places = places or [_joined(job.get("city"), job.get("state"), job.get("country"))]
        remote = bool(job.get("telecommuting")) or _says_remote(places)
        if remote and not _says_remote(places):
            places.append("Remote")
        out.append(Found(
            "workable", board, str(job["shortcode"]), company or str(data.get("name") or "") or board,
            " ".join(str(job.get("title") or "").split()),
            job.get("url") or job.get("shortlink") or f"https://apply.workable.com/{board}/j/{job['shortcode']}/",
            tuple(x for x in places if x), remote, iso_day(job.get("published_on") or job.get("created_at")),
            html_to_text(html.unescape(str(job.get("description") or ""))), str(job.get("employment_type") or ""),
        ))
    return out


def recruitee(fetcher: Fetcher, board: str, company: str = "") -> list[Found]:
    """Every published offer of a Recruitee careers site, with its text (`<board>.recruitee.com/api/offers/`)."""
    data = fetcher.json(f"https://{_subdomain(board)}.recruitee.com/api/offers/") or {}
    out = []
    for job in data.get("offers") or []:
        if not isinstance(job, dict) or not job.get("id") or job.get("status") not in (None, "published"):
            continue
        places = [_joined(x.get("city") or x.get("name"), x.get("state"), x.get("country"))
                  for x in job.get("locations") or [] if isinstance(x, dict)]
        places = places or [str(job.get("location") or "") or _joined(job.get("city"), job.get("state_name"), job.get("country"))]
        remote = bool(job.get("remote")) or _says_remote(places)
        if remote and not _says_remote(places):
            places.append("Remote")
        text = "\n\n".join(html_to_text(html.unescape(str(job.get(k) or ""))) for k in ("description", "requirements")).strip()
        pay = job.get("salary") if isinstance(job.get("salary"), dict) else {}
        if pay.get("min") or pay.get("max"):
            band = "-".join(str(pay[k]) for k in ("min", "max") if pay.get(k))
            text = f"Compensation: {band} {pay.get('currency') or ''} {pay.get('period') or ''}".rstrip() + f"\n\n{text}"
        out.append(Found(
            "recruitee", board, str(job["id"]), company or str(job.get("company_name") or "") or board,
            " ".join(str(job.get("title") or "").split()),
            job.get("careers_url") or f"https://{_subdomain(board)}.recruitee.com/o/{job.get('slug') or job['id']}",
            tuple(x for x in places if x), remote, iso_day(job.get("published_at") or job.get("created_at")), text,
            str(job.get("employment_type_code") or "").replace("_", " "), iso_day(job.get("close_at")),
        ))
    return out


def bamboohr(fetcher: Fetcher, board: str, company: str = "", want: Callable[[str], bool] | None = None) -> list[Found]:
    """The openings of a BambooHR careers site (`<board>.bamboohr.com/careers/list`, the list its own careers page
    reads: title and place only). The text of a post is read only when `want(title)` is true, from the post's detail
    JSON (`/careers/<id>/detail`, read as `formsites.read_bamboohr` reads it); a post whose detail answers 404 or 410,
    or says it is no longer open, is reported as closed."""
    from .formsites import read_bamboohr

    host = f"{_subdomain(board)}.bamboohr.com"
    data = fetcher.json(f"https://{host}/careers/list") or {}
    out = []
    for job in data.get("result") or []:
        if not isinstance(job, dict) or not job.get("id"):
            continue
        loc = job.get("location") if isinstance(job.get("location"), dict) else {}
        ats = job.get("atsLocation") if isinstance(job.get("atsLocation"), dict) else {}
        place = _joined(loc.get("city") or ats.get("city"), loc.get("state") or ats.get("state") or ats.get("province"),
                        loc.get("addressCountry") or ats.get("country"))
        remote = bool(job.get("isRemote")) or str(job.get("locationType")) == "1"
        places = [place] + (["Remote"] if remote else [])
        link = f"https://{host}/careers/{job['id']}"
        found = Found("bamboohr", board, str(job["id"]), company or board, " ".join(str(job.get("jobOpeningName") or "").split()),
                      link, tuple(x for x in places if x), remote or _says_remote(places), "", "",
                      str(job.get("employmentStatusLabel") or ""))
        if want is None or want(found.title):
            try:
                detail = fetcher.json(f"https://{host}/careers/{job['id']}/detail") or {}
                opening = (detail.get("result") or {}).get("jobOpening") or {}
                posting = read_bamboohr(link, lambda url: (url, json.dumps(detail)))
                found.text = posting.text
                found.locations = tuple(x for x in [posting.location] if x) or found.locations
                found.remote = found.remote or _says_remote(found.locations)
                found.posted = iso_day(opening.get("datePosted"))
                status = str(opening.get("jobOpeningStatus") or "")
                if status and status.lower() != "open":
                    found.closed = f"BambooHR: the opening is {status.lower()}"
            except Gone:
                found.closed = "BambooHR job page: 404"
            except IntakeError:  # an unreadable detail answer keeps the post with the list's data
                pass
        out.append(found)
    return out


RIPPLING_API = "https://api.rippling.com/platform/api/ats/v1/board/{board}/jobs"


def rippling(fetcher: Fetcher, board: str, company: str = "", want: Callable[[str], bool] | None = None) -> list[Found]:
    """The openings of a Rippling job board (`ats.rippling.com/<board>/jobs`), from the public board API its page
    reads (no key or token). The list gives title and place; the text, date and company name of a post are read
    only when `want(title)` is true. A post whose detail answers 404 or 410 is reported as closed."""
    base = RIPPLING_API.format(board=urllib.parse.quote(board))
    data = fetcher.json(base)
    items = data if isinstance(data, list) else (data or {}).get("items") or (data or {}).get("jobs") or []
    out = []
    refused = ""
    for job in items:
        if not isinstance(job, dict) or not job.get("uuid"):
            continue
        where = job.get("workLocation") if isinstance(job.get("workLocation"), dict) else {}
        place = str(where.get("label") or where.get("id") or "")
        found = Found("rippling", board, str(job["uuid"]), company or board, " ".join(str(job.get("name") or "").split()),
                      job.get("url") or f"https://ats.rippling.com/{board}/jobs/{job['uuid']}",
                      (place,) if place else (), _says_remote([place]))
        wanted = want is None or want(found.title)
        if refused and wanted:
            found.text_missing = f"not asked for: the site refused an earlier request ({refused})"
        elif wanted:
            try:
                detail = fetcher.json(f"{base}/{urllib.parse.quote(str(job['uuid']))}")
                if not isinstance(detail, dict):
                    raise FetchError("unreadable Rippling detail")
                text = detail.get("description") if isinstance(detail.get("description"), dict) else {}
                found.text = "\n\n".join(html_to_text(html.unescape(str(text.get(k) or ""))) for k in ("role", "company")).strip()
                if not found.text:
                    found.text_missing = "no job description on the post page"
                pay = [p for p in detail.get("payRangeDetails") or [] if isinstance(p, dict)]
                if pay:
                    band = "; ".join(_joined(p.get("rangeStart"), p.get("rangeEnd"), p.get("currency"), p.get("frequency")) for p in pay)
                    found.text = f"Compensation: {band}\n\n{found.text}"
                found.locations = tuple(str(x) for x in detail.get("workLocations") or [] if x) or found.locations
                found.remote = _says_remote(found.locations)
                found.posted = iso_day(detail.get("createdOn"))
                found.employment = str((detail.get("employmentType") or {}).get("id") or "") \
                    if isinstance(detail.get("employmentType"), dict) else ""
                found.company = company or str(detail.get("companyName") or "") or found.company
            except Gone:
                found.closed = "Rippling job API: 404"
            except Refused as e:
                refused = str(e)
                found.text_missing = f"refused: {e}"
            except FetchError as e:
                found.text_missing = f"could not be read: {e}"
        out.append(found)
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
    jazzhr: str = ""  # <name> of <name>.applytojob.com
    smartrecruiters: str = ""  # company identifier of the SmartRecruiters career site
    workday: str = ""  # career-site link, https://<tenant>.wdN.myworkdayjobs.com/<site>
    workday_search: tuple[str, ...] = ()  # search terms for a large Workday site ("" = the whole site, up to the limit)
    workable: str = ""  # account name of apply.workable.com/<name>
    recruitee: str = ""  # <name> of <name>.recruitee.com
    bamboohr: str = ""  # <name> of <name>.bamboohr.com
    rippling: str = ""  # board name of ats.rippling.com/<name>/jobs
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
    complete: bool = True  # every open post of the board was read (a search or a page limit reads only part)
    partial: str = ""  # why only part of the board was read although it answered (a refused post page, for example)


def read_target(fetcher: Fetcher, target: Target, want: Callable[[str], bool] | None = None) -> list[BoardResult]:
    """Every board of one company. An error on one board does not stop the others. `want(title)` says whether the
    page of a post is worth a request, for boards whose list carries no text (JazzHR, SmartRecruiters, Workday,
    BambooHR, Rippling)."""
    jobs: list[tuple[str, str, Callable[[], Any]]] = []
    if target.greenhouse:
        jobs.append(("greenhouse", target.greenhouse, lambda: greenhouse(fetcher, target.greenhouse, target.name)))
    if target.ashby:
        jobs.append(("ashby", target.ashby, lambda: ashby(fetcher, target.ashby, target.name)))
    if target.lever:
        jobs.append(("lever", target.lever, lambda: lever(fetcher, target.lever, target.name, target.lever_region)))
    if target.jazzhr:
        jobs.append(("jazzhr", target.jazzhr, lambda: jazzhr(fetcher, target.jazzhr, target.name, want)))
    if target.smartrecruiters:
        jobs.append(("smartrecruiters", target.smartrecruiters,
                     lambda: smartrecruiters(fetcher, target.smartrecruiters, target.name, want)))
    if target.workday:
        board = target.workday
        try:
            host, _, site = workday_site(target.workday)
            board = f"{host}/{site}"
        except ValueError:
            pass
        jobs.append(("workday", board, lambda: workday(fetcher, target.workday, target.name, target.workday_search, want)))
    if target.workable:
        jobs.append(("workable", target.workable, lambda: workable(fetcher, target.workable, target.name)))
    if target.recruitee:
        jobs.append(("recruitee", target.recruitee, lambda: recruitee(fetcher, target.recruitee, target.name)))
    if target.bamboohr:
        jobs.append(("bamboohr", target.bamboohr, lambda: bamboohr(fetcher, target.bamboohr, target.name, want)))
    if target.rippling:
        jobs.append(("rippling", target.rippling, lambda: rippling(fetcher, target.rippling, target.name, want)))
    for url in target.pages:
        jobs.append(("page", urllib.parse.urlsplit(url).netloc, lambda url=url: page(fetcher, url, target.name)))
    results = []
    for source, board, run in jobs:
        result = BoardResult(target, source, board)
        try:
            found = run()
            if isinstance(found, tuple):
                found, result.complete, *rest = found
                result.partial = rest[0] if rest else ""
                if result.partial:
                    result.complete = False  # a partial read never closes a lead
            result.found = found
            if not result.partial:
                missing = [post.text_missing for post in found if post.text_missing]
                if missing:
                    result.complete = False
                    why = next((m for m in missing if m.startswith("refused:")), missing[0])
                    result.partial = f"{len(missing)} post page(s) not read: {why}"
        except Refused as e:
            result.error, result.refused = str(e), True
        except (FetchError, ValueError) as e:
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
