"""Intake of one job posting link. No model call happens here.

Makes the job folder with the PowerShell tools of the job-search workspace, saves the raw
pages into its archive folder, writes the posting text into posting.md and adds the
database row with stage `intake`. Everything read from the web is untrusted data.
"""

from __future__ import annotations

import html
import json
import re
import sqlite3
import subprocess
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from datetime import date, datetime
from html.parser import HTMLParser
from pathlib import Path

from . import tracker
from .db import add_event

VARIANTS = ("android", "software", "ai")
DEFAULT_VARIANT = "android"  # base resume copied into a new job folder when no variant is asked for
VARIANT_CHOICE = "variant-choice.txt"  # written when he gives --variant: the fit step must not override it
NEXT_TEXT = "posting text needed"  # next action of a job whose posting.md has no text yet
NEXT_PROPOSAL = "send the proposal to Adnan"  # the next action new-application.ps1 writes
MIN_PASTED_TEXT = 200  # characters of a post that he put into posting.md by hand
PLACEHOLDER = "(put the complete text of the post here)"
TODO_TEXT = "TODO: take the text of the post from the saved page in archive\\ and put it here."
ID_LIMIT = 81  # the limit of new-application.ps1
USER_AGENT = "gigflow/0.1"
MIN_PAGE_TEXT = 400  # characters; less than this is not the text of a post


class IntakeError(Exception):
    pass


class PageRefused(IntakeError):
    """The site answered the page fetch with an HTTP error (403, 405, ...). That is respected, not worked around."""

    def __init__(self, url: str, status: int, reason: str = ""):
        self.status = status
        super().__init__(f"the site refused the page fetch (HTTP {status}{' ' + reason if reason else ''}): {url}")


@dataclass(frozen=True)
class Posting:
    url: str
    company: str = ""
    title: str = ""
    location: str = ""
    text: str = ""  # empty when the site has no public API; then the saved page is read
    refused: str = ""  # why the page could not be fetched, if the site refused it
    page: str = ""  # the raw page that the text came from, saved into archive\ when the archive tool saved none


@dataclass
class IntakeResult:
    application_id: str
    folder: Path
    has_text: bool
    messages: list[str] = field(default_factory=list)
    refused: bool = False  # the site refused the page fetch


# --- reading the posting --------------------------------------------------

def fetch_page(url: str) -> tuple[str, str]:
    """(final URL after redirects, text). An HTTP error from the site is PageRefused."""
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=40) as response:
            charset = response.headers.get_content_charset() or "utf-8"
            return response.geturl() or url, response.read().decode(charset, errors="replace")
    except urllib.error.HTTPError as e:
        raise PageRefused(url, e.code, str(e.reason or "")) from None
    except (urllib.error.URLError, OSError, ValueError, LookupError) as e:
        raise IntakeError(f"Could not read {url}: {e}") from None


def fetch_text(url: str) -> str:
    return fetch_page(url)[1]


class _TextExtractor(HTMLParser):
    BLOCKS = {"p", "div", "ul", "ol", "br", "tr", "table", "section", "article", "main", "header", "footer",
              "aside", "form", "dl", "dt", "dd", "blockquote"}
    HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
    SKIP = {"script", "style", "nav", "noscript", "svg", "template", "title"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self._skip = 0

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        elif self._skip:
            return
        elif tag == "li":
            self.parts.append("\n- ")
        elif tag in self.HEADINGS:
            self.parts.append("\n\n### ")
        elif tag in self.BLOCKS:
            self.parts.append("\n")
        elif tag in ("td", "th"):
            self.parts.append(" ")

    def handle_endtag(self, tag):
        if tag in self.SKIP:
            self._skip = max(0, self._skip - 1)
        elif not self._skip and (tag in self.BLOCKS or tag in self.HEADINGS):
            self.parts.append("\n")

    def handle_data(self, data):
        if not self._skip:
            # Line breaks in the source are only spaces; the tags make the lines.
            self.parts.append(re.sub(r"\s+", " ", data))


def html_to_text(markup: str) -> str:
    """Plain text of a page: scripts, styles and navigation dropped, headings and lists kept."""
    parser = _TextExtractor()
    parser.feed(_list_items_on_one_line(markup))
    parser.close()
    lines = [" ".join(line.split()) for line in "".join(parser.parts).split("\n")]
    text = "\n".join(line for line in lines if line not in ("-", "###"))
    return re.sub(r"\n{3,}", "\n\n", text).strip()


def _list_items_on_one_line(markup: str) -> str:
    """`<li><p>text` would give a lone dash; drop the paragraph tag that opens a list item."""
    return re.sub(r"(<li\b[^>]*>)\s*<(?:p|div)\b[^>]*>", r"\1", markup, flags=re.I)


def saved_page_text(folder: Path) -> str:
    """Text of the newest saved page of a job folder, or "" if it holds no real text."""
    pages = sorted((folder / "archive").glob("post-page-*.html"))
    if not pages:
        return ""
    text = html_to_text(pages[-1].read_text(encoding="utf-8-sig", errors="replace"))
    # A page that is drawn by scripts leaves only a few words.
    return text if len(text) >= MIN_PAGE_TEXT else ""


def _org_name(slug: str) -> str:
    return " ".join(w.capitalize() for w in re.split(r"[-_.\s]+", urllib.parse.unquote(slug)) if w)


def _json(url: str) -> dict:
    try:
        data = json.loads(fetch_text(url))
    except json.JSONDecodeError:
        raise IntakeError(f"Not JSON: {url}") from None
    if not isinstance(data, dict):
        raise IntakeError(f"Unexpected JSON: {url}")
    return data


def _read_ashby(url: str, org: str, job_id: str) -> Posting:
    data = _json(f"https://api.ashbyhq.com/posting-api/job-board/{org}")
    for job in data.get("jobs") or []:
        if str(job.get("id", "")).lower() == job_id.lower():
            text = job.get("descriptionPlain") or html_to_text(job.get("descriptionHtml") or "")
            return Posting(url, _org_name(org), job.get("title") or "", job.get("location") or "", text.strip())
    raise IntakeError("The posting is not in the public list of this board (closed?)")


def _read_greenhouse(url: str, board: str, job_id: str) -> Posting:
    data = _json(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}")
    location = (data.get("location") or {}).get("name") or ""
    text = html_to_text(html.unescape(data.get("content") or ""))
    return Posting(url, data.get("company_name") or _org_name(board), data.get("title") or "", location, text)


def _page_title(url: str) -> Posting:
    """For other sites: only a title (and a site name), if the page gives them."""
    page = fetch_text(url)

    def meta(name: str) -> str:
        m = re.search(rf'<meta[^>]+property=["\']og:{name}["\'][^>]+content=(["\'])(.*?)\1', page, re.I | re.S)
        return m.group(2) if m else ""

    title = meta("title")
    if not title:
        m = re.search(r"<title[^>]*>(.*?)</title>", page, re.I | re.S)
        title = m.group(1) if m else ""
    clean = lambda s: " ".join(html.unescape(s).split())
    return Posting(url, clean(meta("site_name")), clean(title))


def read_posting(url: str, board: str = "") -> tuple[Posting, list[str]]:
    """What the public APIs (Ashby, Greenhouse) or the page itself say about a posting."""
    parts = urllib.parse.urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("http", "https") or not host:
        raise IntakeError(f"Not a web link: {url}")
    notes: list[str] = []
    from . import formsites  # it imports this module

    site = formsites.board_of(url)
    if site:
        try:
            found = formsites.read_icims(url) if site == "icims" else formsites.read_bamboohr(url)
            if found.text:
                return found, notes
        except PageRefused as e:
            notes.append(str(e))
            return Posting(url, refused=str(e)), notes  # a refusal is respected: nothing else is tried
        except IntakeError as e:
            notes.append(f"{'iCIMS' if site == 'icims' else 'BambooHR'}: {e}")
    try:
        if host == "jobs.ashbyhq.com":
            m = re.match(r"/([^/]+)/([0-9a-fA-F-]{36})", parts.path)
            if m:
                return _read_ashby(url, m.group(1), m.group(2)), notes
        m = re.search(r"/([^/]+)/jobs/(\d+)", parts.path) if host.endswith("greenhouse.io") else None
        if m:
            return _read_greenhouse(url, board or m.group(1), m.group(2)), notes
        embedded = urllib.parse.parse_qs(parts.query).get("gh_jid", [""])[0]
        if board and embedded.isdigit():
            return _read_greenhouse(url, board, embedded), notes
    except IntakeError as e:
        notes.append(f"job board API: {e}")
    try:
        return _page_title(url), notes
    except PageRefused as e:
        notes.append(str(e))
        return Posting(url, refused=str(e)), notes
    except IntakeError as e:
        notes.append(str(e))
        return Posting(url), notes


# --- making the folder ----------------------------------------------------

def slugify(text: str) -> str:
    ascii_text = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode()
    return re.sub(r"[^a-z0-9]+", "-", ascii_text.lower()).strip("-")


def make_id(day: date, company: str, title: str, suffix: str = "") -> str:
    base = "-".join(p for p in (day.isoformat(), slugify(company), slugify(title)) if p)
    return base[: ID_LIMIT - len(suffix)].rstrip("-") + suffix


def _free_id(conn: sqlite3.Connection, jobs: Path, posting: Posting, day: date) -> str:
    """The first id that is unused, or already belongs to this same link."""
    for n in range(1, 100):
        app_id = make_id(day, posting.company, posting.title, "" if n == 1 else f"-{n}")
        row = conn.execute("SELECT url FROM postings WHERE id = ?", (app_id,)).fetchone()
        if row is not None and row["url"] != posting.url:
            continue
        note = jobs / app_id / "posting.md"
        if row is None and note.is_file():
            if f"- URL: {posting.url}" not in note.read_text(encoding="utf-8-sig", errors="replace").splitlines():
                continue
        return app_id
    raise IntakeError("No free id for this posting")


def run_tool(script: Path, **params: str) -> str:
    """Run one PowerShell tool and return its output. Empty parameters are left out."""
    cmd = ["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script)]
    for name, value in params.items():
        # A value that starts with "-" would be read as a parameter name.
        value = " ".join(value.split()).lstrip("-").strip()
        if value:
            cmd += [f"-{name}", value]
    try:
        done = subprocess.run(cmd, capture_output=True, encoding="utf-8", errors="replace", timeout=300)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise IntakeError(f"{script.name} did not run: {e}") from None
    if done.returncode != 0:
        detail = (done.stderr or "").strip() or (done.stdout or "").strip()
        raise IntakeError(f"{script.name} failed: {detail[-500:]}")
    return done.stdout or ""


def _write_text(posting_md: Path, text: str) -> None:
    """Put the text into the placeholder or over the TODO line; a real text stays."""
    content = posting_md.read_bytes().decode("utf-8-sig", errors="replace")
    for marker in (PLACEHOLDER, TODO_TEXT):
        if marker in content:
            text = text.replace("\r\n", "\n").replace("\n", "\r\n")
            posting_md.write_bytes(content.replace(marker, text).encode("utf-8"))
            return


def post_text_missing(posting_md: Path, minimum: int = 1) -> bool:
    """True when posting.md still has the placeholder or the TODO line, or no text under `## Text of the post`."""
    content = posting_md.read_bytes().decode("utf-8-sig", errors="replace")
    if PLACEHOLDER in content or TODO_TEXT in content:
        return True
    content = content.replace("\r\n", "\n")
    m = re.search(r"(?ms)^## Text of the post[ \t]*\n(.*)\Z", content)
    return len((m.group(1) if m else content).strip()) < minimum


def _add_row(conn: sqlite3.Connection, app_id: str, posting: Posting, variant: str, day: date, has_text: bool) -> bool:
    """Add the database rows. The variant stays empty until he asks for one or the fit step chooses it.
    Returns True if the application row is new."""
    with conn:
        conn.execute(
            "INSERT OR IGNORE INTO postings (id, company, title, url, location, found_on) VALUES (?, ?, ?, ?, ?, ?)",
            (app_id, posting.company, posting.title, posting.url, posting.location, day.isoformat()),
        )
        new = conn.execute(
            "INSERT OR IGNORE INTO applications (id, posting_id, variant, stage, next_action) "
            "VALUES (?, ?, ?, 'intake', ?)",
            (app_id, app_id, variant, "" if has_text else NEXT_TEXT),
        ).rowcount > 0
        add_event(conn, app_id, "intake", "text saved" if has_text else "text step open")
    return new


BUILD_TOOLS = ("new-application.ps1", "archive-posting.ps1", "build-application.ps1")


def missing_tools(root: Path) -> list[str]:
    """The resume build tools that the workspace lacks (they live in <workspace>/tools)."""
    return [name for name in BUILD_TOOLS if not (Path(root) / "tools" / name).is_file()]


def missing_tools_message(root: Path, tool: Path | None = None) -> str:
    where = tool or Path(root) / "tools"
    return (f"The resume build tools are not in this workspace ({where} is missing). intake, prepare and approve "
            "call PowerShell tools of the author's own setup that are not part of this repository (see README, "
            "Limitations). Without them, try gigflow dev eval and gigflow dev rag <words> on the sample kit.")


def intake(
    conn: sqlite3.Connection,
    root: Path,
    url: str,
    *,
    variant: str | None = None,
    company: str = "",
    title: str = "",
    location: str = "",
    board: str = "",
    day: date | None = None,
) -> IntakeResult:
    day = day or date.today()
    url = url.strip()
    if variant is not None and variant not in VARIANTS:
        raise IntakeError(f"Unknown variant: {variant}")
    new_tool = root / "tools" / "new-application.ps1"
    archive_tool = root / "tools" / "archive-posting.ps1"
    for tool in (new_tool, archive_tool):
        if not tool.is_file():
            raise IntakeError(missing_tools_message(root, tool))

    found, messages = read_posting(url, board)

    def one_line(value: str) -> str:
        return " ".join(value.split()).lstrip("-").strip()

    posting = Posting(
        url,
        one_line(company or found.company),
        one_line(title or found.title),
        one_line(location or found.location),
        found.text,
    )
    if not slugify(posting.company) or not slugify(posting.title):
        raise IntakeError("Company or title not found on the page. Give them with --company and --title.")

    jobs = root / "applications" / "jobs"
    app_id = _free_id(conn, jobs, posting, day)
    run_tool(new_tool, Id=app_id, Variant=variant or DEFAULT_VARIANT, Company=posting.company, Title=posting.title,
             Url=url, Location=posting.location)
    folder = jobs / app_id
    posting_md = folder / "posting.md"
    if not posting_md.is_file():
        raise IntakeError(f"new-application.ps1 did not make {posting_md}")

    if variant:
        set_variant_choice(folder, variant)

    text = posting.text
    if found.refused and not text:
        # The site said no. Nothing else is tried: no other tool, no other headers.
        pass
    else:
        try:
            output = run_tool(archive_tool, Id=app_id, Url=url, Board=board)
            messages += [line for line in output.splitlines() if line.startswith("NOT SAVED")]
        except IntakeError as e:
            messages.append(str(e))
        if not any((folder / "archive").glob("post-page-*.html")) and found.page:
            stamp = datetime.now().strftime("%Y%m%d-%H%M")
            (folder / "archive").mkdir(exist_ok=True)
            (folder / "archive" / f"post-page-{stamp}.html").write_bytes(found.page.encode("utf-8"))
            messages.append("The page of the post was saved into archive\\ by intake (the archive tool saved none).")
        if not any((folder / "archive").glob("post-page-*.html")):
            messages.append("The raw page is not in archive\\: save it by hand.")
        if not text:
            text = saved_page_text(folder)
            if text:
                messages.append("Posting text taken from the saved page: check that it is complete.")
    _write_text(posting_md, text or TODO_TEXT)
    has_text = not post_text_missing(posting_md)
    if not has_text:
        messages.append(f"{NEXT_TEXT}: paste the text of the post into {posting_md}")
    new = _add_row(conn, app_id, posting, variant or "", day, has_text)
    tracker_csv = root / "applications" / "tracker.csv"
    if new and tracker_csv.is_file():
        # new-application.ps1 wrote the base variant and the next action of a job that has its text.
        row = {"Variant": variant or ""}
        if not has_text:
            row.update({"Stage": "intake", "Next action": NEXT_TEXT})
        messages += tracker.update_row(tracker_csv, app_id, row)
    return IntakeResult(app_id, folder, has_text, messages, refused=bool(found.refused and not found.text))


def set_variant_choice(folder: Path, variant: str) -> None:
    """Remember the variant that he asked for: the fit step keeps it."""
    if variant not in VARIANTS:
        raise IntakeError(f"Unknown variant: {variant}")
    (folder / VARIANT_CHOICE).write_bytes(variant.encode("utf-8"))


def variant_choice(folder: Path) -> str:
    path = folder / VARIANT_CHOICE
    try:
        value = path.read_text(encoding="utf-8-sig").strip().lower() if path.is_file() else ""
    except OSError:
        return ""
    return value if value in VARIANTS else ""
