"""`gigflow discover`: find open postings on public job boards, keep those that match the targets, skip what is
already handled, rank them with the fit check, and write a Markdown job list.

Steps:
1. Read the boards of the companies in the discovery file (`discover.toml` in the private data folder; a made-up
   sample is `examples/discover-sample.toml`). See `sources.py` for the fetch rules (robots.txt, refusals).
2. The rules of `filters.py`: excluded industries / employers (their boards are not read and their posts never
   reach the list), role, level, place and visa, clearance.
3. Skip postings that the tracker or the database already hold (applied, withdrawn, rejected, any stage).
4. Liveness (`liveness.py`): a kept post that its source says is closed, or whose closing date has passed, or
   whose own page answers that it is gone, is dropped as expired before the fit check and the list.
5. The fit check (one model call per posting, at most `fit_limit` new ones per run; earlier results are reused),
   then rank: fit (high, medium, low, not checked), then posting date (newer first).
6. Store every lead in the `leads` table; a lead that is gone from a board that was read completely is `closed`.

No Review 1 package is prepared here: a lead becomes an application only through intake, on his pick.
"""

from __future__ import annotations

import csv
import io
import re
import sqlite3
import tomllib
import urllib.parse
from dataclasses import dataclass, field
from datetime import date, timedelta
from pathlib import Path
from typing import Callable, Iterable

from . import filters, liveness, sources
from .sources import Found, Target

FILE_NAME = "discover.toml"
FIT_ORDER = {"high": 0, "medium": 1, "low": 2, "": 3}
# These boards list every open post: a post missing from a board read completely is closed.
FULL_BOARDS = ("greenhouse", "ashby", "lever", "jazzhr", "smartrecruiters", "workday", "workable", "recruitee", "bamboohr",
               "rippling")
OPEN_LEAD = ("new", "kept")
DISMISSED = "not interested (dashboard), since"
DONE_STAGES = ("applied", "interview", "offer", "rejected", "withdrawn", "closed")


class DiscoverError(Exception):
    pass


# --- the discovery file ------------------------------------------------------------

@dataclass
class Config:
    targets: list[Target]
    rules: filters.Rules = field(default_factory=filters.Rules)
    fit_limit: int = 15
    a16z: bool = False  # mark companies of the a16z portfolio board ("startup / growth")
    hn: bool = False  # experimental: the newest Hacker News "Who is hiring" thread
    exclude: filters.Exclusions = field(default_factory=filters.Exclusions)
    liveness: bool = True  # check that each kept post is still open at its source before it is listed

    def industries_of(self, company: str) -> tuple[str, ...]:
        """The industries of a company entry with this name (for posts from shared sources)."""
        for t in self.targets:
            if norm(t.name) == norm(company):
                return t.industries
        return ()

    def excluded(self, company: str, industries: Iterable[str] = ()) -> str:
        return self.exclude.match(company, tuple(industries) or self.industries_of(company))


def _strings(value, where: str) -> tuple[str, ...]:
    """A string or a list of strings from the discovery file."""
    if isinstance(value, str):
        value = [value]
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise DiscoverError(f"{where} must be a string or a list of strings")
    return tuple(v.strip() for v in value if v.strip())


def load_config(path: Path) -> Config:
    """Companies (`[[company]]` with greenhouse / ashby / lever / jazzhr / smartrecruiters / workable / recruitee /
    bamboohr / rippling board names, a `workday`
    career-site link with optional `workday_search` terms, and `pages`), `[rules]`, `[sources]` and `[exclude]`
    (excluded industries / employers: `companies`, `industries`, `name_words`)."""
    try:
        with Path(path).open("rb") as f:
            data = tomllib.load(f)
    except (OSError, tomllib.TOMLDecodeError) as e:
        raise DiscoverError(f"Could not read {path}: {e}") from None
    targets = []
    for n, item in enumerate(data.get("company") or [], start=1):
        if not isinstance(item, dict) or not str(item.get("name", "")).strip():
            raise DiscoverError(f"{path}: company {n} has no name")
        pages = item.get("pages") or []
        if isinstance(pages, str):
            pages = [pages]
        target = Target(
            name=str(item["name"]).strip(), greenhouse=str(item.get("greenhouse", "")).strip(),
            ashby=str(item.get("ashby", "")).strip(), lever=str(item.get("lever", "")).strip(),
            lever_region=str(item.get("lever_region", "")).strip(), pages=tuple(str(p) for p in pages),
            jazzhr=str(item.get("jazzhr", "")).strip(), smartrecruiters=str(item.get("smartrecruiters", "")).strip(),
            workday=str(item.get("workday", "")).strip(),
            workable=str(item.get("workable", "")).strip(), recruitee=str(item.get("recruitee", "")).strip(),
            bamboohr=str(item.get("bamboohr", "")).strip(), rippling=str(item.get("rippling", "")).strip(),
            workday_search=_strings(item.get("workday_search", []), f"{path}: workday_search of company {n}"),
            sponsors=bool(item.get("sponsors", False)), growth=str(item.get("growth", "")).strip(), max_applications=int(item.get("max_applications", 0)),
            window_days=int(item.get("window_days", 0)),
            industries=_strings(item.get("industry", []), f"{path}: industry of company {n}"),
        )
        if not (target.greenhouse or target.ashby or target.lever or target.jazzhr or target.smartrecruiters
                or target.workday or target.workable or target.recruitee or target.bamboohr or target.rippling
                or target.pages):
            raise DiscoverError(f"{path}: company {target.name} has no board and no page")
        if target.workday:
            try:
                sources.workday_site(target.workday)
            except ValueError as e:
                raise DiscoverError(f"{path}: workday of {target.name}: {e}") from None
        for name, value in (("jazzhr", target.jazzhr), ("smartrecruiters", target.smartrecruiters),
                            ("workable", target.workable), ("rippling", target.rippling)):
            if value and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", value):
                raise DiscoverError(f"{path}: {name} of {target.name} must be a board name, not a link: {value}")
        for name, value in (("recruitee", target.recruitee), ("bamboohr", target.bamboohr)):
            if value and not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]*", value):
                raise DiscoverError(f"{path}: {name} of {target.name} must be a board name (the part before "
                                    f".{name}.com), not a link: {value}")
        for url in target.pages:
            if urllib.parse.urlsplit(url).scheme != "https":
                raise DiscoverError(f"{path}: page of {target.name} is not an https link: {url}")
        targets.append(target)
    raw = data.get("rules") or {}
    rules = filters.Rules(
        roles=tuple(raw.get("roles", filters.Rules.roles)),
        max_years=int(raw.get("max_years", filters.Rules.max_years)),
        senior_max_years=int(raw.get("senior_max_years", filters.Rules.senior_max_years)),
        associate_min_years=int(raw.get("associate_min_years", filters.Rules.associate_min_years)),
        exclude_titles=str(raw.get("exclude_titles", "")),
        priority=tuple(raw.get("priority", filters.Rules.priority)),
        pay_min_cad=int(raw.get("pay_min_cad", filters.Rules.pay_min_cad)),
        pay_min_usd=int(raw.get("pay_min_usd", filters.Rules.pay_min_usd)),
    )
    extra = data.get("sources") or {}
    ex = data.get("exclude") or {}
    if not isinstance(ex, dict):
        raise DiscoverError(f"{path}: [exclude] must be a table")
    exclude = filters.Exclusions(
        companies=_strings(ex.get("companies", []), f"{path}: exclude.companies"),
        industries=_strings(ex.get("industries", []), f"{path}: exclude.industries"),
        name_words=_strings(ex.get("name_words", []), f"{path}: exclude.name_words"),
    )
    return Config(targets, rules, int(raw.get("fit_limit", 15)), bool(extra.get("a16z", False)), bool(extra.get("hn", False)),
                  exclude, bool(extra.get("liveness", True)))


# --- what is already handled --------------------------------------------------------

def norm(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def url_ids(url: str) -> set[str]:
    """Job ids in a link: UUIDs and digit runs of 6 or more (Greenhouse, Lever, iCIMS, Workday req numbers)."""
    text = urllib.parse.unquote(url or "").lower()
    ids = set(re.findall(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", text))
    ids |= set(re.findall(r"(?<![0-9a-f-])\d{6,}(?![0-9])", text))
    return ids


@dataclass
class Known:
    """Postings already in the tracker or the database."""

    by_id: dict[str, str] = field(default_factory=dict)  # job id -> "<application id> (<stage>)"
    by_title: dict[tuple[str, str], str] = field(default_factory=dict)
    applied: list[tuple[str, str]] = field(default_factory=list)  # (company, applied on)

    def add(self, app_id: str, company: str, title: str, url: str, stage: str, applied_on: str = "") -> None:
        label = f"{app_id} ({stage or 'no stage'})"
        for i in url_ids(url):
            self.by_id.setdefault(i, label)
        self.by_title.setdefault((norm(company), norm(title)), label)
        if applied_on:
            self.applied.append((company, applied_on))

    def match(self, found: Found) -> str:
        for i in url_ids(found.url) | ({found.job_id.lower()} if found.job_id else set()):
            if i in self.by_id:
                return self.by_id[i]
        return self.by_title.get((norm(found.company), norm(found.title)), "")


def load_known(conn: sqlite3.Connection, tracker_csv: Path | None) -> Known:
    known = Known()
    if tracker_csv and Path(tracker_csv).is_file():
        text = Path(tracker_csv).read_bytes().decode("utf-8-sig", errors="replace")
        for row in csv.DictReader(io.StringIO(text, newline="")):
            known.add(row.get("ID", ""), row.get("Company", ""), row.get("Title", ""), row.get("URL", ""),
                      row.get("Stage", ""), row.get("Applied on", ""))
    for row in conn.execute("SELECT a.id, a.stage, a.applied_on, p.company, p.title, p.url "
                            "FROM applications a JOIN postings p ON p.id = a.posting_id"):
        known.add(row["id"], row["company"], row["title"], row["url"], row["stage"], row["applied_on"])
    return known


def limit_note(target: Target, known: Known, today: date) -> str:
    """For a company with an application limit: how many are left in the window."""
    if not target.max_applications or not target.window_days:
        return ""
    since = today - timedelta(days=target.window_days)
    dates = sorted(d for c, d in known.applied if norm(c) == norm(target.name) and d >= since.isoformat())
    left = target.max_applications - len(dates)
    if left <= 0:
        free = (date.fromisoformat(dates[0]) + timedelta(days=target.window_days)).isoformat()
        return f"{target.name} limit reached ({target.max_applications} per {target.window_days} days) until {free}"
    return f"{target.name} limit: {left} of {target.max_applications} applications left in {target.window_days} days"


# --- Hacker News "Who is hiring" (experimental) -----------------------------------------

HN_TARGET = Target("Hacker News: Who is hiring (experimental)", pages=("https://hn.algolia.com",))
HN_MARK = "HN Who is hiring (startup post, experimental)"


def read_hn(fetcher: sources.Fetcher) -> list[sources.BoardResult]:
    result = sources.BoardResult(HN_TARGET, "hn", "whoishiring")
    try:
        result.found = sources.hn_whoishiring(fetcher)
    except sources.Refused as e:
        result.error, result.refused = str(e), True
    except sources.FetchError as e:
        result.error = str(e)
    return [result]


# --- startup / growth marks ------------------------------------------------------------

MARK_DAYS = 30


def company_marks(conn: sqlite3.Connection, fetcher: sources.Fetcher, targets: list[Target], today: date,
                  check_a16z: bool) -> dict[str, str]:
    """The growth mark of each company: its `growth` text, plus "a16z portfolio" when its page is on the a16z board
    (checked again after 30 days; a refused or failed check keeps the last answer)."""
    marks = {}
    for t in targets:
        found = [t.growth] if t.growth else []
        if check_a16z:
            row = conn.execute("SELECT mark, checked_on FROM company_marks WHERE company = ?", (t.name,)).fetchone()
            fresh = row and row["checked_on"] and date.fromisoformat(row["checked_on"]) > today - timedelta(days=MARK_DAYS)
            mark = row["mark"] if row else ""
            if not fresh:
                try:
                    mark = "a16z portfolio" if sources.a16z_member(fetcher, t.name) else ""
                    with conn:
                        conn.execute("INSERT INTO company_marks (company, mark, checked_on) VALUES (?, ?, ?) "
                                     "ON CONFLICT(company) DO UPDATE SET mark = excluded.mark, checked_on = excluded.checked_on",
                                     (t.name, mark, today.isoformat()))
                except sources.FetchError:
                    pass
            if mark:
                found.append(mark)
        if found:
            marks[t.name] = "; ".join(found)
    return marks


# --- leads -----------------------------------------------------------------------

@dataclass
class Lead:
    found: Found
    verdict: filters.Verdict
    handled: str = ""  # tracker or database row that already holds it
    fit: str = ""
    variant: str = ""
    fit_reason: str = ""
    eligible: bool = True
    first_seen: str = ""
    blockers: list[str] = field(default_factory=list)
    rank: int = 0  # the place of the kind in the priority (AI first, then Android, by default)
    growth: str = ""
    prepass: str = ""  # why the rule pre-pass skips the fit check (a clear mismatch), "" when it does not

    @property
    def kept(self) -> bool:
        return self.verdict.keep and not self.handled

    def sort_key(self) -> tuple:
        # No age penalty (his decision): a post that is still on its board is as good as a new one.
        return (0 if self.eligible else 1, FIT_ORDER.get(self.fit, 3), bool(self.prepass), self.rank, self.verdict.tier,
                self.found.company.lower(), self.found.title.lower())

    def prescore(self) -> tuple:
        """Order for the fit checks when the limit is below the number of leads: the likely best first."""
        senior = any(b.startswith("Senior") for b in self.verdict.blockers)
        abroad_unstated = self.verdict.tier >= 3
        return (min(self.verdict.tier, 2), self.rank, senior, abroad_unstated, self.found.company.lower(), self.found.title.lower())


def _neg_day(day: str) -> int:
    try:
        return -date.fromisoformat(day).toordinal()
    except ValueError:
        return 0


MISSING_TEXT = "text of the post not read"


def save_lead(conn: sqlite3.Connection, lead: Lead, today: str) -> None:
    f, v = lead.found, lead.verdict
    stage = "handled" if lead.handled else ("kept" if v.keep else "dropped")
    reason = (lead.handled if lead.handled.startswith(DISMISSED) else f"in the tracker or database: {lead.handled}") \
        if lead.handled else v.reason
    r = v.pay_range
    # Older runs could score a title alone. Invalidate those scores before replacing their warning.
    if f.source in ("workday", "rippling"):
        conn.execute("""UPDATE leads SET fit='', variant='', fit_reason=''
                        WHERE key=? AND fit!='' AND (? OR instr(blockers, ?) > 0)""",
                     (f.key, bool(f.text_missing), MISSING_TEXT))
    conn.execute(
        """INSERT INTO leads (key, source, board, company, title, url, location, remote_rule, level, posted, kind,
             fit, variant, fit_reason, blockers, stage, reason, first_seen, last_seen, pay, pay_top)
           VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
           ON CONFLICT(key) DO UPDATE SET company=excluded.company, title=excluded.title, url=excluded.url,
             location=excluded.location, remote_rule=excluded.remote_rule, level=excluded.level, posted=excluded.posted,
             kind=excluded.kind, fit=CASE WHEN excluded.fit != '' THEN excluded.fit ELSE leads.fit END,
             variant=CASE WHEN excluded.fit != '' THEN excluded.variant ELSE leads.variant END,
             fit_reason=CASE WHEN excluded.fit != '' THEN excluded.fit_reason ELSE leads.fit_reason END,
             blockers=excluded.blockers, stage=excluded.stage, reason=excluded.reason,
             last_seen=excluded.last_seen, closed_on='', pay=excluded.pay, pay_top=excluded.pay_top""",
        (f.key, f.source, f.board, f.company, f.title, f.url, f.location, v.remote_rule, v.level, f.posted, v.kind,
         lead.fit, lead.variant, lead.fit_reason, "; ".join(lead.blockers), stage, reason, today, today,
         r.label if r else (v.pay or ""), r.yearly_high if r else 0),
    )


def dismissed(conn: sqlite3.Connection) -> dict[str, str]:
    """Leads he marked "Not interested" on the dashboard: key -> the reason a run gives them (they stay out)."""
    return {r["key"]: f"{DISMISSED} {r['dismissed_on']}"
            for r in conn.execute("SELECT key, dismissed_on FROM leads WHERE dismissed_on != ''")}


def close_missing(conn: sqlite3.Connection, source: str, board: str, seen: set[str], today: str) -> int:
    """Leads of a board that was read completely and that are not on it any more: stage `closed`."""
    rows = conn.execute("SELECT key FROM leads WHERE source = ? AND board = ? AND stage IN ('new', 'kept', 'dropped')",
                        (source, board)).fetchall()
    gone = [r["key"] for r in rows if r["key"] not in seen]
    conn.executemany("UPDATE leads SET stage = 'closed', reason = 'no longer on the board', closed_on = ? WHERE key = ?",
                     [(today, k) for k in gone])
    return len(gone)


# --- the fit check ------------------------------------------------------------------

FitFn = Callable[[Found], tuple[str, str, str, bool, str]]  # -> fit, variant, reason, eligible, eligibility reason


def posting_text(found: Found) -> str:
    return "\n".join([
        f"- Company: {found.company}", f"- Title: {found.title}", f"- URL: {found.url}",
        f"- Location and remote rule: {found.location or 'not stated'}{' (remote)' if found.remote else ''}",
        f"- Posted: {found.posted or 'not stated'}", "", "## Text of the post", "", found.text.strip(),
    ])


def make_fit_fn(root: Path, brain, retriever=None) -> FitFn:
    """The fit check of `fit.py` on the text of a found posting (no job folder, no tracker row)."""
    from . import fit

    def run(found: Found) -> tuple[str, str, str, bool, str]:
        text = posting_text(found)
        retrieved = retriever.retrieve([(text, fit.FIT_K)], k_total=fit.FIT_K) if retriever else None
        report = fit.ask_report(brain, fit.build_prompt(root, text, retrieved))
        return report.fit, report.variant, report.fit_reason, report.eligible, report.eligibility_reason

    return run


# --- the run ------------------------------------------------------------------------

REPEAT = "repeat of the same post for another place"


def base_title(title: str) -> str:
    place = filters.title_place(title)
    if place:
        title = re.sub(r"\s*\([^)]*\)|\s[-\u2013\u2014|]\s+.*$", "", title)
    return norm(title)


def collapse_repeats(leads: list[Lead]) -> None:
    """One post published once per city (same company, same title but the place): keep the best place, newest first."""
    groups: dict[tuple[str, str], list[Lead]] = {}
    for lead in leads:
        if lead.kept:
            groups.setdefault((norm(lead.found.company), base_title(lead.found.title)), []).append(lead)
    for group in groups.values():
        if len(group) < 2:
            continue
        group.sort(key=lambda l: (l.verdict.tier, _neg_day(l.found.posted or "0000-00-00")))
        group[0].blockers.append(f"also posted for {len(group) - 1} other place(s)")
        for lead in group[1:]:
            lead.verdict = filters.Verdict(False, REPEAT, lead.verdict.kind)

@dataclass
class RunResult:
    leads: list[Lead]
    boards: list[sources.BoardResult]
    closed: int = 0
    fit_checked: int = 0
    fit_reused: int = 0
    fit_errors: list[str] = field(default_factory=list)
    notes: dict[str, str] = field(default_factory=dict)  # company -> limit note
    excluded_companies: list[str] = field(default_factory=list)  # company entries of excluded employers: boards not read
    excluded_listed: int = 0  # postings of older lists skipped by the re-check as excluded employers or industries
    expired: int = 0  # kept postings dropped by the liveness check (closed at their source)
    live_unchecked: int = 0  # kept postings whose liveness could not be checked (kept, with a blocker)

    @property
    def excluded(self) -> int:
        """Postings dropped as excluded employers or industries (from boards that were read)."""
        return sum(1 for l in self.leads if l.verdict.reason == filters.EXCLUDED)

    @property
    def found(self) -> int:
        return len(self.leads)

    @property
    def kept(self) -> list[Lead]:
        return sorted((l for l in self.leads if l.kept), key=Lead.sort_key)


def run(
    conn: sqlite3.Connection,
    config: Config,
    fetcher: sources.Fetcher,
    *,
    tracker_csv: Path | None = None,
    fit_fn: FitFn | None = None,
    fit_limit: int | None = None,
    today: date | None = None,
    only: Iterable[str] = (),
    progress: Callable[[str], None] = lambda _: None,
) -> RunResult:
    today = today or date.today()
    day = today.isoformat()
    wanted = {norm(x) for x in only}
    targets = [t for t in config.targets if not wanted or norm(t.name) in wanted]
    known = load_known(conn, tracker_csv)
    not_wanted = dismissed(conn)
    marks = company_marks(conn, fetcher, targets, today, config.a16z)
    leads: list[Lead] = []
    boards: list[sources.BoardResult] = []
    closed = 0
    notes: dict[str, str] = {}
    seen_keys: set[str] = set()
    excluded_companies: list[str] = []
    for target in targets + ([HN_TARGET] if config.hn and not wanted else []):
        if target is not HN_TARGET and config.excluded(target.name, target.industries):
            # An excluded employer: its board is not read, and its open leads of earlier runs are dropped.
            progress(f"excluded: {target.name}")
            excluded_companies.append(target.name)
            with conn:
                drop_company(conn, target.name, day)
            continue
        progress(f"reading {target.name}")
        note = limit_note(target, known, today)
        if note:
            notes[target.name] = note
        boards_of_target = (read_hn(fetcher) if target is HN_TARGET
                            else sources.read_target(fetcher, target, filters.worth_reading))
        for board in boards_of_target:
            boards.append(board)
            keys = set()
            for found in board.found:
                if found.key in seen_keys:
                    continue
                seen_keys.add(found.key)
                keys.add(found.key)
                own = target.industries if norm(found.company) == norm(target.name) else ()
                if config.excluded(found.company, own):
                    verdict = filters.Verdict(False, filters.EXCLUDED)
                else:
                    verdict = filters.judge(found, config.rules, target.sponsors)
                lead = Lead(found, verdict, known.match(found) or not_wanted.get(found.key, ""), blockers=list(verdict.blockers),
                            rank=config.rules.kind_rank(verdict.kind),
                            growth=marks.get(target.name, "") or (HN_MARK if target is HN_TARGET else ""))
                if note and lead.kept:
                    lead.blockers.append(note)
                if found.text_missing and lead.kept:
                    lead.blockers.append(f"{MISSING_TEXT}: judged on the title and place only, check the post")
                leads.append(lead)
            with conn:
                for lead in leads[-len(keys):] if keys else []:
                    save_lead(conn, lead, day)
                # Only a board read completely closes leads: never a refused, failed, searched or partial read.
                if not board.error and not board.refused and not board.partial and board.complete \
                        and board.source in FULL_BOARDS:
                    closed += close_missing(conn, board.source, board.board, keys, day)

    expired, live_unchecked = check_liveness(conn, fetcher, config, leads, today) if config.liveness else (0, 0)
    collapse_repeats(leads)
    with conn:
        for lead in leads:
            if lead.verdict.reason == REPEAT:
                conn.execute("UPDATE leads SET stage = 'dropped', reason = ? WHERE key = ?", (REPEAT, lead.found.key))
    # Earlier fit results are reused; new ones up to the limit, the likely best first.
    result = RunResult(leads, boards, closed, notes=notes, excluded_companies=excluded_companies, expired=expired,
                       live_unchecked=live_unchecked)
    kept = [l for l in leads if l.kept]
    mark_reposts(conn, kept)
    for lead in kept:
        lead.prepass = filters.prepass(lead.found, lead.verdict)
        row = conn.execute("SELECT fit, variant, fit_reason, first_seen FROM leads WHERE key = ?", (lead.found.key,)).fetchone()
        if row:
            lead.first_seen = row["first_seen"]
            if row["fit"]:
                lead.fit, lead.variant, lead.fit_reason = row["fit"], row["variant"], row["fit_reason"]
                lead.eligible = not lead.fit_reason.startswith("NOT ELIGIBLE")
                result.fit_reused += 1
    limit = config.fit_limit if fit_limit is None else fit_limit
    if fit_fn is not None:
        pending = (l for l in kept if not l.fit and not l.prepass and not l.found.text_missing)
        for lead in sorted(pending, key=Lead.prescore)[: max(0, limit)]:
            progress(f"fit check: {lead.found.company}, {lead.found.title}")
            try:
                fit, variant, reason, eligible, why = fit_fn(lead.found)
            except Exception as e:  # one failed call must not lose the run
                result.fit_errors.append(f"{lead.found.company}, {lead.found.title}: {e}")
                continue
            lead.fit, lead.variant, lead.eligible = fit, variant, eligible
            lead.fit_reason = reason if eligible else f"NOT ELIGIBLE: {why} {reason}"
            result.fit_checked += 1
            with conn:
                conn.execute("UPDATE leads SET fit = ?, variant = ?, fit_reason = ? WHERE key = ?",
                             (lead.fit, lead.variant, lead.fit_reason, lead.found.key))
    return result


def check_liveness(conn: sqlite3.Connection, fetcher: sources.Fetcher, config: Config, leads: list[Lead],
                   today: date) -> tuple[int, int]:
    """Every kept lead is checked once more at its source (`liveness.py`); a closed one becomes `closed` and leaves the
    list. (expired, not checkable)."""
    read_urls = {u for t in config.targets for u in t.pages}
    cache: dict = {}
    expired = unchecked = 0
    for lead in leads:
        if not lead.kept:
            continue
        alive, how = liveness.check(fetcher, lead.found, today, read_urls, cache)
        if alive is None:
            unchecked += 1
            lead.blockers.append(f"still open? not checked ({how})")
            with conn:
                conn.execute("UPDATE leads SET blockers = ? WHERE key = ?", ("; ".join(lead.blockers), lead.found.key))
        elif not alive:
            expired += 1
            lead.verdict = filters.Verdict(False, liveness.EXPIRED, lead.verdict.kind)
            with conn:
                conn.execute("UPDATE leads SET stage = 'closed', reason = ?, closed_on = ? WHERE key = ?",
                             (f"{liveness.EXPIRED}: {how}", today.isoformat(), lead.found.key))
    return expired, unchecked


def drop_company(conn: sqlite3.Connection, company: str, today: str) -> int:
    """Open leads of an excluded employer (from earlier runs or lists): stage `dropped`."""
    return conn.execute("UPDATE leads SET stage = 'dropped', reason = ?, last_seen = ? "
                        "WHERE company = ? COLLATE NOCASE AND stage IN ('new', 'kept')",
                        (filters.EXCLUDED, today, company)).rowcount


def mark_reposts(conn: sqlite3.Connection, kept: list[Lead]) -> None:
    """A kept post whose company and title match an earlier lead under another key (closed or seen before): reposted."""
    for lead in kept:
        rows = conn.execute("SELECT key, title, first_seen, stage FROM leads WHERE company = ? AND key != ? AND source != 'list'",
                            (lead.found.company, lead.found.key)).fetchall()
        earlier = [r for r in rows if norm(r["title"]) == norm(lead.found.title) and r["stage"] == "closed"]
        if earlier:
            first = min(r["first_seen"] for r in earlier)
            lead.blockers.append(f"reposted (an earlier post with this title, first seen {first}, closed)")


# --- the Markdown list ----------------------------------------------------------------

def _cell(text: str) -> str:
    return " ".join(str(text or "").replace("|", "/").split()) or "-"


def _kind(kind: str) -> str:
    return {"ai": "AI", "ai (post text)": "AI (post text)", "android": "Android"}.get(kind, kind or "-")


def _why(lead: Lead) -> str:
    if lead.fit_reason:
        return lead.fit_reason
    return f"not fit-checked ({lead.verdict.kind} post)"


def parse_min_pay(values: Iterable[str]) -> dict[str, float]:
    """`--min-pay` values: "120000" (any currency) or "CAD:120000", "USD:150k" (one currency) -> {currency or "": amount}."""
    out: dict[str, float] = {}
    for value in values:
        m = re.fullmatch(r"\s*(?:([A-Za-z]{3})\s*:\s*)?(\d+(?:\.\d+)?)\s*([kK]?)\s*", value or "")
        if not m:
            raise DiscoverError(f"--min-pay {value!r}: give an amount per year such as 120000, 120k or CAD:120000")
        out[(m.group(1) or "").upper()] = float(m.group(2)) * (1000 if m.group(3) else 1)
    return out


def below_min_pay(lead: Lead, min_pay: dict[str, float]) -> bool:
    """Is the stated pay of the lead under the minimum for its currency? A lead with no stated pay never is."""
    r = lead.verdict.pay_range
    if r is None or not min_pay:
        return False
    floor = min_pay.get(r.currency, min_pay.get(""))
    return floor is not None and r.yearly_high < floor


def by_pay(leads: list[Lead]) -> list[Lead]:
    """Highest stated yearly top first (an hourly top x 2080, each in its own currency); no stated pay last. Stable."""
    return sorted(leads, key=lambda l: (l.verdict.pay_range is None,
                                        -(l.verdict.pay_range.yearly_high if l.verdict.pay_range else 0)))


def render(result: RunResult, today: date, recheck: list | None = None, title: str = "Job list",
           max_unchecked: int = 40, sort_pay: bool = False, min_pay: dict[str, float] | None = None) -> str:
    kept = result.kept
    min_pay = min_pay or {}
    hidden_by_pay = [l for l in kept if below_min_pay(l, min_pay)]
    fits = {k: sum(1 for l in kept if l.fit == k) for k in ("high", "medium", "low")}
    unchecked = sum(1 for l in kept if not l.fit)
    skipped = [l for l in kept if not l.fit and l.prepass]
    reached = [b for b in result.boards if not b.error]
    refused = [b for b in result.boards if b.refused]
    failed = [b for b in result.boards if b.error and not b.refused]
    partial = [b for b in result.boards if b.partial and not b.error]
    handled = [l for l in result.leads if l.verdict.keep and l.handled]
    lines = [
        f"# {title}, {today.isoformat()}",
        "",
        "Made by `gigflow discover`. Research only: no application, no account, no form, no message. Every row was "
        "open on the employer's public job board on this day (still live: posts closed at their source or past their "
        "closing date are dropped); the age of a post does not lower its rank. Ranked by fit (high, medium, low, not checked), then "
        "kind (AI-first and FDE before Android), then place. Pay is a flag, never a filter: "
        "\"pay below range\" means a stated base range whose top is under CAD 110,000 or USD 150,000. "
        "The fit and the reason come from the fit check (the model); the place, level "
        "and blockers come from rules over the text of the post: check them on the post.",
        "",
        "## Summary",
        "",
        f"- Boards read: {len(reached)} of {len(result.boards)} ({len({b.target.name for b in result.boards})} companies)"
        + (f", {len(partial)} of them in part (listed at the end)" if partial else "") + ".",
        f"- Postings found: {result.found}. Kept by the filters: {len(kept)}. Already in the tracker or database: {len(handled)}.",
        f"- Fit: high {fits['high']}, medium {fits['medium']}, low {fits['low']}, not checked {unchecked - len(skipped)}, "
        f"skipped by the rule pre-pass {len(skipped)} "
        f"({result.fit_checked} checked now, {result.fit_reused} from earlier runs).",
    ]
    if result.excluded or result.excluded_companies or result.excluded_listed:
        older = f", {result.excluded_listed} postings of older lists not re-checked" if result.excluded_listed else ""
        lines.append(f"- Excluded employers or industries: {result.excluded} postings dropped, "
                     f"{len(result.excluded_companies)} companies not read{older}.")
    if result.closed:
        lines.append(f"- Leads of earlier runs that left their board (stage `closed`): {result.closed}.")
    if result.expired or result.live_unchecked:
        lines.append(f"- Liveness: {result.expired} kept postings dropped as closed at their source"
                     + (f", {result.live_unchecked} could not be checked (marked in Blockers)" if result.live_unchecked else "") + ".")
    if result.fit_errors:
        lines.append(f"- Fit checks that failed: {len(result.fit_errors)} (listed at the end).")
    if min_pay:
        floors = ", ".join(f"{c or 'any currency'} {a:,.0f}" for c, a in min_pay.items())
        lines.append(f"- Hidden by the pay minimum ({floors} per year; posts with no stated pay stay listed): "
                     f"{len(hidden_by_pay)}.")
    if sort_pay:
        lines.append("- Sorted by stated pay: the top of the yearly range, highest first, each in its own currency "
                     "(no exchange rate; hourly x 2080); posts with no stated pay last.")
    shown_leads = [l for l in kept if l not in hidden_by_pay]
    checked = [l for l in shown_leads if l.fit]
    waiting = [l for l in shown_leads if not l.fit and not l.prepass]
    if sort_pay:
        checked = by_pay(checked)
    lines += ["", "## Fit-checked", "",
              "| # | Fit | Kind | Company | Title | Location / remote rule | Level | Pay | Posted | Link | Why | Blockers | Startup / growth |",
              "|---|---|---|---|---|---|---|---|---|---|---|---|---|"]
    for n, lead in enumerate(checked, start=1):
        f, v = lead.found, lead.verdict
        fit = lead.fit + ("" if lead.eligible else " (not eligible)")
        lines.append(
            f"| {n} | {fit} | {_kind(v.kind)} | {_cell(f.company)} | {_cell(f.title)} | {_cell(f.location)} / {_cell(v.remote_rule)} | "
            f"{_cell(v.level)} | {_cell(v.pay)} | {f.posted or '-'} | [link]({f.url}) | {_cell(_why(lead))} | "
            f"{_cell('; '.join(lead.blockers)) if lead.blockers else '-'} | {_cell(lead.growth)} |"
        )
    if not checked:
        lines.append("| - | - | - | - | none checked in this run | - | - | - | - | - | - | - | - |")
    if waiting:
        waiting.sort(key=Lead.prescore)
        shown = waiting[:max_unchecked]
        if sort_pay:
            shown = by_pay(shown)  # the same most likely posts, in pay order
        lines += ["", f"## Kept by the filters, not fit-checked yet ({len(waiting)}; the {len(shown)} most likely shown)", "",
                  "Next runs check these first (the fit limit per run keeps the model calls small).", "",
                  "| # | Kind | Company | Title | Location / remote rule | Level | Pay | Posted | Link | Blockers | Startup / growth |",
                  "|---|---|---|---|---|---|---|---|---|---|---|"]
        for n, lead in enumerate(shown, start=1):
            f, v = lead.found, lead.verdict
            lines.append(
                f"| {n} | {_kind(v.kind)} | {_cell(f.company)} | {_cell(f.title)} | {_cell(f.location)} / {_cell(v.remote_rule)} | "
                f"{_cell(v.level)} | {_cell(v.pay)} | {f.posted or '-'} | [link]({f.url}) | "
                f"{_cell('; '.join(lead.blockers)) if lead.blockers else '-'} | {_cell(lead.growth)} |"
            )
    if skipped:
        lines += ["", f"## Skipped before the fit check by the rule pre-pass ({len(skipped)})", ""]
        lines += [f"- {_cell(l.found.company)}, {_cell(l.found.title)} ([link]({l.found.url})): {l.prepass}" for l in skipped]
    if result.notes:
        lines += ["", "## Application limits", ""] + [f"- {n}" for n in result.notes.values()]
    if handled:
        lines += ["", "## Matched but already handled (skipped)", ""]
        lines += [f"- {_cell(l.found.company)}, {_cell(l.found.title)}: {l.handled}" for l in handled]
    drops: dict[str, int] = {}
    for lead in result.leads:
        if not lead.verdict.keep:
            reason = lead.verdict.reason
            if reason.startswith(("role", "level: Senior post asking", "level: asks")):
                reason = reason.split(" asking")[0].split(" asks")[0].split(":")[0] + (": too many years" if "years" in reason else "")
            drops[reason] = drops.get(reason, 0) + 1
    if drops:
        lines += ["", "## Dropped by the rules (counts)", ""]
        lines += [f"- {reason}: {count}" for reason, count in sorted(drops.items(), key=lambda x: -x[1])]
    if recheck:
        from .recheck import render_section

        lines += ["", *render_section(recheck)]
    if refused or failed:
        lines += ["", "## Boards not read", ""]
        lines += [f"- {b.target.name} ({b.source} `{b.board}`): {'refused, respected' if b.refused else 'error'}: {b.error}"
                  for b in refused + failed]
    if partial:
        lines += ["", "## Boards read in part (their posts are listed; no lead was closed from them)", ""]
        lines += [f"- {b.target.name} ({b.source} `{b.board}`): {b.partial}" for b in partial]
    if result.fit_errors:
        lines += ["", "## Fit checks that failed", ""] + [f"- {_cell(e)}" for e in result.fit_errors]
    return "\n".join(lines) + "\n"
