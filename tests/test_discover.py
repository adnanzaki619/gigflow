"""gigflow discover: sources, filters, dedupe, ranking, re-check. No network: a fake opener answers every URL."""

import io
import json
import urllib.error
from datetime import date
from pathlib import Path

import pytest

from gigflow import discover, filters, recheck, sources
from gigflow.sources import Found, Target

TODAY = date(2030, 5, 20)
TRACKER_HEADER = ('"ID","Company","Title","URL","Location","Variant","Fit","Found on","Closes","Stage",'
                  '"Proposal approved on","PDF approved on","Applied on","Result","Next action","Notes"')


class Response:
    def __init__(self, url, body):
        self.url, self.body = url, body.encode("utf-8")
        self.headers = self

    def get_content_charset(self):
        return "utf-8"

    def geturl(self):
        return self.url

    def read(self):
        return self.body

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def opener(pages: dict):
    """URL -> body (str, or a dict/list made JSON) or an int HTTP status. Unknown URLs are 404."""
    calls = []

    def open_(request, timeout=None):
        url = request.full_url
        calls.append(url)
        value = pages.get(url, 404)
        if isinstance(value, int):
            raise urllib.error.HTTPError(url, value, "status", {}, io.BytesIO(b""))
        return Response(url, value if isinstance(value, str) else json.dumps(value))

    open_.calls = calls
    return open_


def fetcher(pages):
    return sources.Fetcher(delay=0, opener=opener(pages), sleep=lambda s: None)


def found(title="Android Engineer", location="Toronto, ON", text="You have 3+ years of experience building Android apps.",
          company="Acme", remote=False, posted="2030-05-10", job_id="1", source="greenhouse", url=""):
    return Found(source, "acme", job_id, company, title, url or f"https://example.test/jobs/{job_id}", (location,),
                 remote, posted, text)


GH = "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true"
ASHBY = "https://api.ashbyhq.com/posting-api/job-board/sample?includeCompensation=true"
LEVER = "https://api.lever.co/v0/postings/demo?mode=json"


def gh_board(*jobs):
    return {"jobs": [
        {"id": jid, "title": title, "location": {"name": loc}, "absolute_url": f"https://job-boards.greenhouse.io/acme/jobs/{jid}",
         "first_published": "2030-05-01T10:00:00-04:00", "content": json.dumps(text)[1:-1].replace("<", "&lt;").replace(">", "&gt;")}
        for jid, title, loc, text in jobs]}


# --- filters ----------------------------------------------------------------------

@pytest.mark.parametrize("title,keep,reason", [
    ("Android Engineer", True, ""),
    ("Senior Android Engineer", True, ""),
    ("Staff Android Engineer", False, "staff"),
    ("Android Engineer Intern", False, "intern"),
    ("New Grad Software Engineer, Android", False, "intern"),
    ("Software Engineer I, Android", False, "intern"),
    ("Sr Software Engineer I/II, Operational AI", True, ""),
    ("Account Executive, AI", False, "role"),
    ("Security Engineer, AI", False, "role"),
    ("Machine Learning Engineer", False, "role"),
    ("iOS Engineer", False, "role"),
    ("Mobile Engineer (iOS and Android)", True, ""),
    ("Forward Deployed Engineer", True, ""),
])
def test_titles(title, keep, reason):
    v = filters.judge(found(title=title), filters.Rules())
    assert v.keep is keep
    assert reason in v.reason


def test_years_rules():
    rules = filters.Rules(max_years=4)
    assert not filters.judge(found(text="5+ years of professional experience required."), rules).keep
    senior = filters.judge(found(title="Senior Android Engineer", text="4+ years of experience building apps."), rules)
    assert senior.keep and "Senior title (stretch)" in senior.blockers
    assert not filters.judge(found(title="Senior Android Engineer", text="6+ years of industry experience."), rules).keep
    assert not filters.judge(found(title="Associate Android Developer", text="1+ years of experience."), rules).keep
    assert filters.judge(found(title="Associate Android Developer", text="2+ years of professional experience."), rules).keep
    assert filters.years_asked("Founded 20 years ago. You have 3 years of experience.") == 3


def test_ai_first_by_text():
    text = "We are AI-first: you ship with coding agents like Claude Code and Cursor every day, and build LLM features."
    v = filters.judge(found(title="Software Engineer, Product", text=text + " 3+ years of experience."), filters.Rules())
    assert v.keep and v.kind == "ai (post text)"
    assert not filters.judge(found(title="Software Engineer, Product", text="We build payments. 3+ years experience."),
                             filters.Rules()).keep


@pytest.mark.parametrize("location,text,sponsors,keep,rule", [
    ("Toronto, ON", "", False, True, "Canada"),
    ("Remote - Canada", "", False, True, "Remote (Canada)"),
    ("Remote", "", False, True, "Remote (country not stated)"),
    ("Remote - North America", "", False, True, "Remote (North America)"),
    ("San Francisco, CA", "", False, False, ""),
    ("San Francisco, CA", "", True, True, "United States, sponsorship not stated"),
    ("San Francisco, CA", "Visa sponsorship is available for this role.", False, True, "United States, sponsorship stated"),
    ("San Francisco, CA", "We are unable to sponsor visas.", True, False, ""),
    ("London, UK", "Candidates must have the right to work in the UK.", True, False, ""),
    ("Dubai, UAE", "We offer a relocation package.", False, True, "Middle East, relocation stated"),
    ("New York; Toronto", "We do not sponsor visas.", False, True, "Canada"),
])
def test_places(location, text, sponsors, keep, rule):
    v = filters.judge(found(location=location, text="3+ years of experience. " + text), filters.Rules(), sponsors)
    assert v.keep is keep
    if keep:
        assert v.remote_rule == rule


def test_place_in_title_wins():
    v = filters.judge(found(title="AI Engineer - Munich, Germany", location="Remote", remote=True), filters.Rules())
    assert not v.keep and v.reason.startswith("abroad")


def test_clearance_and_blockers():
    assert not filters.judge(found(text="Must hold an active Secret clearance. 3+ years experience."), filters.Rules()).keep
    v = filters.judge(found(text="3+ years experience. Bilingual English and French is required. Canadian citizen."), filters.Rules())
    assert v.keep and "French asked" in v.blockers and "Canadian citizenship or PR asked" in v.blockers


# --- sources ------------------------------------------------------------------------

def test_greenhouse_ashby_lever_and_page():
    pages = {
        GH: gh_board((11, "Android Engineer", "Toronto, ON", "<p>Build <b>Android</b> apps.</p>")),
        ASHBY: {"jobs": [
            {"id": "aaaaaaaa-1111-2222-3333-444444444444", "title": "AI Engineer", "location": "Remote",
             "secondaryLocations": [{"location": "Toronto"}], "isRemote": True, "publishedAt": "2030-05-02T00:00:00Z",
             "jobUrl": "https://jobs.ashbyhq.com/sample/aaaaaaaa-1111-2222-3333-444444444444", "descriptionPlain": "Agents.",
             "compensation": {"compensationTierSummary": "CA$140K - CA$180K"}},
            {"id": "hidden", "title": "Hidden", "isListed": False}]},
        LEVER: [{"id": "bbbbbbbb-1111-2222-3333-444444444444", "text": "Mobile Developer",
                 "categories": {"location": "Vancouver", "commitment": "Full-time"}, "createdAt": 1904000000000,
                 "hostedUrl": "https://jobs.lever.co/demo/bbbbbbbb-1111-2222-3333-444444444444", "descriptionPlain": "Kotlin.",
                 "lists": [{"text": "Requirements", "content": "<li>2+ years</li>"}]}],
        "https://careers.placeholder.test/jobs": '<script type="application/ld+json">{"@context":"https://schema.org",'
            '"@graph":[{"@type":"JobPosting","title":"Android Developer","datePosted":"2030-05-03",'
            '"hiringOrganization":{"name":"Placeholder"},"jobLocation":{"address":{"addressLocality":"Ottawa",'
            '"addressCountry":"CA"}},"description":"&lt;p&gt;Compose&lt;/p&gt;","url":"https://careers.placeholder.test/jobs/7"}]}</script>',
    }
    f = fetcher(pages)
    gh = sources.greenhouse(f, "acme", "Acme")[0]
    assert (gh.title, gh.location, gh.posted, gh.job_id) == ("Android Engineer", "Toronto, ON", "2030-05-01", "11")
    assert "Build Android apps." in gh.text
    ash = sources.ashby(f, "sample", "Sample")
    assert len(ash) == 1 and ash[0].remote and ash[0].location == "Remote; Toronto" and ash[0].posted == "2030-05-02"
    assert ash[0].text.startswith("Compensation: CA$140K - CA$180K")
    lev = sources.lever(f, "demo", "Demo")[0]
    assert lev.employment == "Full-time" and "2+ years" in lev.text and lev.posted.startswith("2030")
    pg = sources.page(f, "https://careers.placeholder.test/jobs")[0]
    assert (pg.company, pg.title, pg.location, pg.text) == ("Placeholder", "Android Developer", "Ottawa, CA", "Compose")


def test_robots_and_refusals_are_respected():
    pages = {"https://a.test/robots.txt": "User-agent: *\nDisallow: /private/\n", "https://a.test/jobs": "ok",
             "https://b.test/robots.txt": 503, "https://c.test/robots.txt": 401, "https://c.test/x": "fine",
             "https://d.test/jobs": 403}
    f = fetcher(pages)
    assert f.get("https://a.test/jobs")[1] == "ok"
    with pytest.raises(sources.Refused):
        f.get("https://a.test/private/page")
    with pytest.raises(sources.Refused):
        f.get("https://b.test/jobs")  # robots.txt unreachable: no crawling
    assert f.get("https://c.test/x")[1] == "fine"  # a 4xx on robots.txt: no robots file
    with pytest.raises(sources.Refused):
        f.get("https://d.test/jobs")
    with pytest.raises(sources.Gone):
        f.get("https://a.test/missing")
    assert "https://a.test/private/page" not in f.opener.calls
    assert f.opener.calls.count("https://d.test/jobs") == 1  # a refusal is not retried


def test_crawl_delay_is_honoured():
    waits = []
    f = sources.Fetcher(delay=0, opener=opener({"https://e.test/robots.txt": "User-agent: *\nCrawl-delay: 5\n",
                                                "https://e.test/1": "a", "https://e.test/2": "b"}), sleep=waits.append)
    f.get("https://e.test/1")
    f.get("https://e.test/2")
    assert waits and max(waits) > 4


def test_read_target_reports_a_refused_board():
    results = sources.read_target(fetcher({GH: 403}), Target("Acme", greenhouse="acme"))
    assert results[0].refused and "403" in results[0].error


# --- config -----------------------------------------------------------------------

def test_sample_config_loads():
    config = discover.load_config(Path(__file__).resolve().parent.parent / "examples" / "discover-sample.toml")
    assert [t.name for t in config.targets] == ["Example Robotics", "Sample Labs", "Demo Apps", "Sample Solar",
                                               "Example Retail Group", "Demo Bank", "Sample Studio", "Example Mobility",
                                               "Demo Health", "Sample Payroll Tools", "Placeholder Inc"]
    assert config.targets[1].max_applications == 5 and config.rules.max_years == 5


def test_config_errors(tmp_path):
    bad = tmp_path / "d.toml"
    bad.write_text('[[company]]\nname = "X"\n', encoding="utf-8")
    with pytest.raises(discover.DiscoverError, match="no board"):
        discover.load_config(bad)
    bad.write_text('[[company]]\nname = "X"\npages = ["http://x.test"]\n', encoding="utf-8")
    with pytest.raises(discover.DiscoverError, match="https"):
        discover.load_config(bad)


# --- the run ------------------------------------------------------------------------

def tracker(tmp_path, *rows):
    path = tmp_path / "tracker.csv"
    lines = [TRACKER_HEADER] + ['"' + '","'.join(r) + '"' for r in rows]
    path.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
    return path


def row(app_id, company, title, url, stage, applied=""):
    return [app_id, company, title, url, "", "", "", "", "", stage, "", "", applied, "", "", ""]


def test_run_filters_dedupes_ranks_and_stores(conn, tmp_path):
    exp = "3+ years of professional experience."
    pages = {GH: gh_board(
        (11, "Android Engineer", "Toronto, ON", exp),
        (12, "AI Engineer", "Remote - Canada", exp),
        (13, "Android Engineer, Payments", "Vancouver, BC", exp),  # rejected before: skipped
        (14, "Recruiter", "Toronto, ON", ""),
        (15, "AI Engineer, Agents - London", "Remote", exp),  # place in title, no sponsor: dropped
        (16, "Mobile Engineer - Toronto", "Toronto", exp),
        (17, "Mobile Engineer - Montreal", "Montreal", exp),  # same post, another place
    )}
    trk = tracker(tmp_path, row("2030-01-01-acme-android-payments", "Acme", "Android Engineer, Payments",
                                "https://job-boards.greenhouse.io/acme/jobs/13", "rejected"),
                  row("2030-04-01-acme-other", "Acme", "Other", "https://x.test/1", "applied", "2030-04-01"))
    config = discover.Config([Target("Acme", greenhouse="acme", max_applications=2, window_days=90)])
    fits = {"11": ("high", "android", "Kotlin and Compose match."), "12": ("medium", "ai", "Agents match; Python gap."),
            "16": ("low", "android", "React Native.")}
    calls = []

    def fit_fn(f):
        calls.append(f.job_id)
        fit, variant, reason = fits[f.job_id]
        return fit, variant, reason, True, ""

    result = discover.run(conn, config, fetcher(pages), tracker_csv=trk, fit_fn=fit_fn, today=TODAY)
    assert result.found == 7
    assert [l.found.job_id for l in result.kept] == ["11", "12", "16"]
    assert [l.fit for l in result.kept] == ["high", "medium", "low"]
    assert any("also posted for 1 other place" in b for b in result.kept[2].blockers)
    assert "Acme limit: 1 of 2 applications left in 90 days" in result.notes["Acme"]
    assert "13" not in calls and len(calls) == 3
    stages = dict(conn.execute("SELECT board || ':' || substr(key, -2), stage FROM leads").fetchall())
    assert stages["acme:13"] == "handled" and stages["acme:14"] == "dropped" and stages["acme:11"] == "kept"

    # Second run: the fit results are reused (no new call); a post gone from the board is closed.
    pages[GH] = gh_board((11, "Android Engineer", "Toronto, ON", exp), (12, "AI Engineer", "Remote - Canada", exp))
    calls.clear()
    again = discover.run(conn, config, fetcher(pages), tracker_csv=trk, fit_fn=fit_fn, today=TODAY)
    assert calls == [] and again.fit_reused == 2 and again.closed >= 1
    assert conn.execute("SELECT stage FROM leads WHERE key = 'greenhouse:acme:16'").fetchone()[0] == "closed"


def test_fit_limit_prefers_likely_best_and_errors_do_not_stop(conn):
    exp = "3+ years of professional experience."
    pages = {GH: gh_board((1, "Senior Android Engineer", "Toronto", exp), (2, "Android Engineer", "Toronto", exp),
                          (3, "Android Developer", "Remote", exp))}
    seen = []

    def fit_fn(f):
        seen.append(f.job_id)
        raise RuntimeError("model down")

    result = discover.run(conn, discover.Config([Target("Acme", greenhouse="acme")]), fetcher(pages), fit_fn=fit_fn,
                          fit_limit=2, today=TODAY)
    assert seen == ["2", "1"]  # Canada before remote-unknown; within Canada, not senior first
    assert len(result.fit_errors) == 2 and result.fit_checked == 0


def test_not_eligible_goes_last(conn):
    exp = "3+ years of professional experience."
    pages = {GH: gh_board((1, "Android Engineer", "Toronto", exp), (2, "Android Developer", "Toronto", exp))}
    answers = {"1": ("high", "android", "Fits.", False, "Needs a US work permit."), "2": ("low", "android", "Gaps.", True, "")}
    result = discover.run(conn, discover.Config([Target("Acme", greenhouse="acme")]), fetcher(pages),
                          fit_fn=lambda f: answers[f.job_id], today=TODAY)
    assert [l.found.job_id for l in result.kept] == ["2", "1"]
    assert result.kept[1].fit_reason.startswith("NOT ELIGIBLE")


def test_render_markdown(conn):
    pages = {GH: gh_board((1, "Android Engineer", "Toronto", "3+ years of experience."),
                          (2, "Android Developer | Kotlin", "Toronto", "3+ years of experience."))}
    result = discover.run(conn, discover.Config([Target("Acme", greenhouse="acme")]), fetcher(pages),
                          fit_fn=lambda f: ("high", "android", "Match | strong.", True, ""), fit_limit=1, today=TODAY)
    text = discover.render(result, TODAY)
    assert text.startswith("# Job list, 2030-05-20")
    assert "| 1 | high | Android | Acme | Android Developer / Kotlin |" in text  # a pipe in a title cannot break the table
    assert "Match / strong." in text
    assert "not fit-checked yet (1" in text and "| Android Engineer |" in text


def test_known_matches_ids_in_any_link(conn, tmp_path):
    trk = tracker(tmp_path, row("x", "Sample Labs", "Android Developer", "https://www.example.test/careers/job/android-developer_5550001234", "applied"))
    known = discover.load_known(conn, trk)
    assert known.match(found(job_id="5550001234", company="Other", title="Other"))
    assert not known.match(found(job_id="999999999", company="Other", title="Other"))
    assert known.match(found(job_id="5", company="sample labs", title="Android  Developer"))


def test_limit_reached(tmp_path, conn):
    trk = tracker(tmp_path, *[row(f"c{n}", "Demo Apps", f"T{n}", f"https://x.test/{n}", "applied", "2030-05-0" + str(n))
                              for n in range(1, 6)])
    note = discover.limit_note(Target("Demo Apps", ashby="demoapps", max_applications=5, window_days=90),
                               discover.load_known(conn, trk), TODAY)
    assert note == "Demo Apps limit reached (5 per 90 days) until 2030-07-30"


# --- re-check -------------------------------------------------------------------------

def test_read_lists(tmp_path):
    csv_file = tmp_path / "list.csv"
    csv_file.write_text('"ID","Company","Title","URL"\r\n"A1","Acme","Android Engineer","https://jobs.ashbyhq.com/acme/'
                        'aaaaaaaa-1111-2222-3333-444444444444"\r\n"A2","Acme","None",""\r\n', encoding="utf-8")
    md = tmp_path / "list.md"
    md.write_text("# List\n\n| # | Company | Title | Link |\n|---|---|---|---|\n| 1 | Demo | Mobile Dev | [link](https://d.test/j/123456) |\n"
                  "| 2 | Demo | No link | - |\n", encoding="utf-8")
    assert [(x.company, x.url) for x in recheck.read_list(csv_file)] == [
        ("Acme", "https://jobs.ashbyhq.com/acme/aaaaaaaa-1111-2222-3333-444444444444")]
    assert [(x.company, x.title, x.url) for x in recheck.read_list(md)] == [("Demo", "Mobile Dev", "https://d.test/j/123456")]


def test_recheck_marks_closed_and_skips_applied(conn, tmp_path):
    uuid_open, uuid_gone = "aaaaaaaa-1111-2222-3333-444444444444", "cccccccc-1111-2222-3333-444444444444"
    lst = tmp_path / "old.csv"
    lines = ['"Company","Title","URL"',
             f'"Sample","AI Engineer","https://jobs.ashbyhq.com/sample/{uuid_open}"',
             f'"Sample","Android Engineer","https://jobs.ashbyhq.com/sample/{uuid_gone}"',
             '"Acme","Android Engineer","https://acme.test/careers?gh_jid=4455667"',
             '"Acme","Mobile Developer","https://job-boards.greenhouse.io/acme/jobs/7788990"',
             '"Other","Developer","https://other.test/jobs/1234567"',
             '"Other","Applied One","https://other.test/jobs/7654321"',
             '"Blocked","Developer","https://blocked.test/jobs/2222222"']
    lst.write_text("\r\n".join(lines) + "\r\n", encoding="utf-8")
    trk = tracker(tmp_path, row("2030-01-01-acme-mobile", "Acme", "Mobile Developer",
                                "https://job-boards.greenhouse.io/acme/jobs/7788990", "withdrawn"),
                  row("2030-01-02-other-applied", "Other", "Applied One", "https://other.test/jobs/7654321", "applied"))
    from gigflow import tracker as trk_mod

    trk_mod.import_csv(conn, trk)
    conn.execute("UPDATE applications SET stage = 'proposal sent' WHERE id = '2030-01-01-acme-mobile'")
    pages = {"https://api.ashbyhq.com/posting-api/job-board/sample": {"jobs": [{"id": uuid_open}]},
             "https://boards-api.greenhouse.io/v1/boards/acme/jobs/4455667": {"id": 4455667},
             "https://other.test/jobs/1234567": "<html><h1>Sorry, this job is no longer available</h1></html>",
             "https://blocked.test/jobs/2222222": 403}
    known = discover.load_known(conn, trk)
    results = recheck.run(conn, fetcher(pages), [lst], known, {"acme": "acme"}, TODAY)
    status = {r.item.title + "@" + r.item.company: r.status for r in results}
    assert status == {"AI Engineer@Sample": "open", "Android Engineer@Sample": "closed", "Android Engineer@Acme": "open",
                      "Mobile Developer@Acme": "closed", "Developer@Other": "closed", "Developer@Blocked": "not checked"}
    assert conn.execute("SELECT stage FROM applications WHERE id = '2030-01-01-acme-mobile'").fetchone()[0] == "closed"
    assert conn.execute("SELECT stage FROM applications WHERE id = '2030-01-02-other-applied'").fetchone()[0] == "applied"
    lines = recheck.render_section(results)
    assert "- `2030-01-01-acme-mobile`" in lines
    assert conn.execute("SELECT count(*) FROM leads WHERE source = 'list' AND stage = 'closed'").fetchone()[0] == 3


# --- priority, pay, growth --------------------------------------------------------------

@pytest.mark.parametrize("text,region,label,below", [
    ("The base salary range is CA$131,800 - CA$150,000 plus equity.", "Canada", "CAD 131,800-150,000 + equity", False),
    ("Compensation: $120K - $140K", "United States", "USD 120,000-140,000", True),
    ("US: $160,000 to $200,000 USD; Canada: $100,000 - $130,000 CAD", "Canada", "CAD 100,000-130,000", False),
    ("Salary: $95,000 - $105,000", "Canada", "CAD 95,000-105,000", True),
    ("$45 - $60 per hour", "Canada", "CAD 45-60/hour", False),  # hourly: read, never compared with the yearly floor
    ("$45 - $60", "Canada", "", False),  # hourly or in thousands? no guess
    ("No pay stated.", "Canada", "", False),
])
def test_pay_is_read(text, region, label, below):
    assert filters.pay(text, region, filters.Rules()) == (label, below)


def test_pay_below_range_is_kept_and_marked():
    v = filters.judge(found(text="3+ years of experience. Salary: $80,000 - $95,000."), filters.Rules())
    assert v.keep and v.pay == "CAD 80,000-95,000" and "pay below range" in v.blockers


def test_priority_orders_kinds_within_a_fit(conn):
    exp = "3+ years of professional experience."
    pages = {GH: gh_board((1, "Android Engineer", "Toronto", exp), (2, "AI Engineer", "Toronto", exp),
                          (3, "Forward Deployed Engineer", "Toronto", exp))}
    order = []
    result = discover.run(conn, discover.Config([Target("Acme", greenhouse="acme")]), fetcher(pages),
                          fit_fn=lambda f: (order.append(f.job_id), ("high", "ai", "x", True, ""))[1], today=TODAY)
    assert [l.found.job_id for l in result.kept][-1] == "1"  # Android after the AI and FDE posts of the same fit
    assert order[-1] == "1"  # and fit-checked after them
    rules = filters.Rules(priority=("android", "ai"))
    assert rules.kind_rank("android") < rules.kind_rank("ai") < rules.kind_rank("ai (post text)")


def test_growth_marks_from_the_file_and_the_a16z_board(conn):
    pages = {GH: gh_board((1, "AI Engineer", "Toronto", "3+ years of experience.")),
             "https://jobs.a16z.com/company/acme": "<html><title>Acme | Andreessen Horowitz</title></html>",
             "https://jobs.a16z.com/company/other-co": "<html><title>Jobs at Andreessen Horowitz Companies | Andreessen Horowitz</title></html>"}
    f = fetcher(pages)
    config = discover.Config([Target("Acme", greenhouse="acme", growth="Series B 2030"), Target("Other Co", lever="other")],
                             a16z=True)
    marks = discover.company_marks(conn, f, config.targets, TODAY, True)
    assert marks == {"Acme": "Series B 2030; a16z portfolio"}
    calls = len(f.opener.calls)
    assert discover.company_marks(conn, f, config.targets, TODAY, True) == marks
    assert len(f.opener.calls) == calls  # cached for 30 days
    result = discover.run(conn, config, f, today=TODAY)
    assert result.kept[0].growth == "Series B 2030; a16z portfolio"
    assert "Series B 2030; a16z portfolio |" in discover.render(result, TODAY)


def test_hn_who_is_hiring(conn):
    pages = {sources.HN_SEARCH: {"hits": [{"title": "Ask HN: Who wants to be hired? (May 2030)", "objectID": "1"},
                                          {"title": "Ask HN: Who is hiring? (May 2030)", "objectID": "500"}]},
             sources.HN_ITEM.format(id="500"): {"children": [
                 {"id": 501, "created_at": "2030-05-02T12:00:00Z",
                  "text": "Acme AI | Senior Android Engineer, AI Engineer | Toronto, ON or REMOTE (Canada) | $150k-$180k CAD"
                          "<p>We build agents. 3+ years of professional experience.</p>"},
                 {"id": 502, "text": "Beta Co | Head of Sales | NYC<p>Sell.</p>"},
                 {"id": 503, "text": "No header here, just a paragraph about our company."}]}}
    found = sources.hn_whoishiring(fetcher(pages))
    assert len(found) == 1
    f = found[0]
    assert (f.company, f.title, f.posted, f.remote) == ("Acme AI", "Senior Android Engineer, AI Engineer", "2030-05-02", True)
    assert f.url == "https://news.ycombinator.com/item?id=501"
    result = discover.run(conn, discover.Config([], hn=True), fetcher(pages), today=TODAY)
    assert [l.found.company for l in result.kept] == ["Acme AI"]
    assert result.kept[0].growth.startswith("HN Who is hiring")


def test_prepass_skips_clear_mismatches_and_age_does_not_lower_rank(conn):
    exp = "3+ years of professional experience."
    pages = {GH: gh_board(
        (1, "AI Engineer", "Toronto", exp + " This role is open to US citizens or permanent residents only."),
        (2, "AI Engineer, Agents (Spanish speaking)", "Toronto", exp),
        (3, "Software Engineer (Ruby)", "Toronto", exp + " AI-first team, coding agents, Claude Code, LLM features."),
        (4, "Android Engineer", "Toronto", exp + " We do not sponsor visas."),
        (5, "Android Developer", "Toronto", exp))}
    pages[GH]["jobs"][4]["first_published"] = "2029-01-01T00:00:00Z"  # an old post that is still up
    checked = []
    result = discover.run(conn, discover.Config([Target("Acme", greenhouse="acme")]), fetcher(pages),
                          fit_fn=lambda f: (checked.append(f.job_id), ("high", "android", "x", True, ""))[1], today=TODAY)
    assert sorted(checked) == ["4", "5"]
    skipped = {l.found.job_id: l.prepass for l in result.kept if l.prepass}
    assert skipped["1"].startswith("US citizenship") and "spanish" in skipped["2"].lower() and "ruby" in skipped["3"].lower()
    by_id = {l.found.job_id: l for l in result.kept}
    assert "the post says no visa sponsorship (fine for a Canada role)" in by_id["4"].blockers
    assert sorted(l.found.job_id for l in result.kept[:2]) == ["4", "5"]  # same fit and kind: the old post is not ranked down
    text = discover.render(result, TODAY)
    assert "Skipped before the fit check by the rule pre-pass (3)" in text


def test_repost_is_marked(conn):
    exp = "3+ years of professional experience."
    config = discover.Config([Target("Acme", greenhouse="acme")])
    discover.run(conn, config, fetcher({GH: gh_board((1, "Android Engineer", "Toronto", exp))}), today=TODAY)
    discover.run(conn, config, fetcher({GH: gh_board((2, "Android Engineer", "Toronto", exp))}), today=TODAY)
    result = discover.run(conn, config, fetcher({GH: gh_board((2, "Android Engineer", "Toronto", exp))}), today=TODAY)
    assert any(b.startswith("reposted") for b in result.kept[0].blockers)


# --- excluded industries / employers ------------------------------------------------------

EXCLUDE = filters.Exclusions(companies=("Sample Widget Group", "Bigco"), industries=("widget making", "space tourism"),
                             name_words=("widgets", "gizmos"))


@pytest.mark.parametrize("company,industries,why", [
    ("Sample Widget Group", (), "employer: Sample Widget Group"),
    ("Bigco Government Products", (), "employer: Bigco"),  # the employer's name as whole words
    ("Bigcorp Apps", (), ""),  # not a whole word
    ("Acme", ("Space  Tourism",), "industry: Space  Tourism"),  # case and spacing do not matter
    ("Acme", ("robotics", "widget making"), "industry: widget making"),
    ("Acme", ("robotics",), ""),
    ("Lucky Gizmos Inc.", (), "industry: company name has 'gizmos'"),
    ("Widgetware", (), ""),
])
def test_exclusions_match(company, industries, why):
    assert EXCLUDE.match(company, industries) == why
    assert not filters.Exclusions() and filters.Exclusions().match("Sample Widget Group") == ""


def test_exclusions_load_from_the_file(tmp_path):
    path = tmp_path / "d.toml"
    path.write_text('[exclude]\ncompanies = ["Bigco"]\nindustries = ["widget making"]\nname_words = "widgets"\n\n'
                    '[[company]]\nname = "Acme"\ngreenhouse = "acme"\nindustry = ["robotics", "widget making"]\n\n'
                    '[[company]]\nname = "Beta"\nlever = "beta"\nindustry = "robotics"\n', encoding="utf-8")
    config = discover.load_config(path)
    assert config.exclude == filters.Exclusions(("Bigco",), ("widget making",), ("widgets",))
    assert config.targets[0].industries == ("robotics", "widget making") and config.targets[1].industries == ("robotics",)
    assert config.excluded("Acme") == "industry: widget making" and config.excluded("Beta") == ""
    path.write_text('[exclude]\ncompanies = [1]\n', encoding="utf-8")
    with pytest.raises(discover.DiscoverError, match="exclude.companies"):
        discover.load_config(path)
    sample = discover.load_config(Path(__file__).resolve().parent.parent / "examples" / "discover-sample.toml")
    assert sample.exclude.industries == ("widget making",) and sample.targets[0].industries == ("robotics",)


def test_excluded_employers_are_not_read_and_never_listed(conn):
    exp = "3+ years of professional experience."
    pages = {GH: gh_board((1, "Android Engineer", "Toronto", exp)),
             "https://boards-api.greenhouse.io/v1/boards/bigco/jobs?content=true": gh_board((2, "Android Engineer", "Toronto", exp)),
             LEVER: [{"id": "3", "text": "Android Engineer", "hostedUrl": "https://jobs.lever.co/demo/3",
                      "categories": {"location": "Toronto"}, "descriptionPlain": exp, "createdAt": 1904025600000}]}
    config = discover.Config([Target("Acme", greenhouse="acme"), Target("Bigco", greenhouse="bigco"),
                              Target("Demo", lever="demo", industries=("widget making",))], exclude=EXCLUDE)
    # An open lead of an excluded employer from an earlier run is dropped.
    conn.execute("INSERT INTO leads (key, source, board, company, title, url, stage, first_seen, last_seen) "
                 "VALUES ('greenhouse:bigco:9', 'greenhouse', 'bigco', 'Bigco', 'Android Engineer', 'https://x.test/9', "
                 "'kept', '2030-05-01', '2030-05-01')")
    f = fetcher(pages)
    calls = []
    result = discover.run(conn, config, f, fit_fn=lambda x: calls.append(x.company) or ("high", "android", "ok", True, ""),
                          today=TODAY)
    assert [l.found.company for l in result.kept] == ["Acme"] and calls == ["Acme"]
    assert result.excluded_companies == ["Bigco", "Demo"] and result.excluded == 0
    assert not any("bigco" in u or "lever" in u for u in f.opener.calls)  # their boards are not read
    assert conn.execute("SELECT stage, reason FROM leads WHERE key = 'greenhouse:bigco:9'").fetchone()[:] == ("dropped", filters.EXCLUDED)
    text = discover.render(result, TODAY)
    assert "- Excluded employers or industries: 0 postings dropped, 2 companies not read." in text
    assert "Bigco" not in text and "Demo" not in text


def test_excluded_posts_from_shared_sources_are_dropped_and_counted(conn, tmp_path):
    exp = "<p>We build agents. 3+ years of professional experience.</p>"
    pages = {sources.HN_SEARCH: {"hits": [{"title": "Ask HN: Who is hiring? (May 2030)", "objectID": "500"}]},
             sources.HN_ITEM.format(id="500"): {"children": [
                 {"id": 501, "text": f"Acme AI | AI Engineer | Toronto, ON{exp}"},
                 {"id": 502, "text": f"Lucky Gizmos | AI Engineer | Toronto, ON{exp}"},
                 {"id": 503, "text": f"Bigco | Android Engineer | Toronto, ON{exp}"},
                 {"id": 504, "text": f"Spacely | AI Engineer | Toronto, ON{exp}"}]}}
    # Spacely has a company entry tagged with an excluded industry: its board is not read, its HN post is dropped.
    config = discover.Config([Target("Spacely", lever="spacely", industries=("space tourism",))], hn=True, exclude=EXCLUDE)
    result = discover.run(conn, config, fetcher(pages), today=TODAY)
    assert [l.found.company for l in result.kept] == ["Acme AI"]
    assert result.excluded == 3 and result.excluded_companies == ["Spacely"]
    stages = {r["company"]: (r["stage"], r["reason"]) for r in conn.execute("SELECT company, stage, reason FROM leads")}
    assert stages["Bigco"] == ("dropped", filters.EXCLUDED)
    result.excluded_listed = 2
    text = discover.render(result, TODAY)
    assert ("- Excluded employers or industries: 3 postings dropped, 1 companies not read, "
            "2 postings of older lists not re-checked.") in text
    assert f"- {filters.EXCLUDED}: 3" in text and "Gizmos" not in text


def test_recheck_skips_excluded_employers(conn, tmp_path):
    lst = tmp_path / "old.csv"
    lst.write_text('"Company","Title","URL"\r\n"Bigco","Android Engineer","https://bigco.test/jobs/1234567"\r\n'
                   '"Other","Developer","https://other.test/jobs/7654321"\r\n', encoding="utf-8")
    conn.execute("INSERT INTO leads (key, source, company, title, url, stage, first_seen, last_seen) VALUES "
                 "('list:https://bigco.test/jobs/1234567', 'list', 'Bigco', 'Android Engineer', "
                 "'https://bigco.test/jobs/1234567', 'new', '2030-05-01', '2030-05-01')")
    f = fetcher({"https://other.test/jobs/7654321": "<html><h1>Developer</h1><p>Apply now</p></html>"})
    results = recheck.run(conn, f, [lst], discover.Known(), {}, TODAY, excluded=lambda c: EXCLUDE.match(c))
    assert [r.item.company for r in results] == ["Other"]
    assert not any("bigco" in u for u in f.opener.calls)
    assert conn.execute("SELECT stage FROM leads WHERE company = 'Bigco'").fetchone()[0] == "dropped"


# --- pay from the text: fill the column, sort and a minimum ------------------------------------

def _pay_run(conn, fit=True):
    # French text as HTML entities: the fake board answers ASCII JSON.
    exp = "3+ years of experience. "
    pages = {GH: gh_board(
        (1, "Android Engineer", "Toronto", exp + "The base salary range is $120,000 - $140,000."),
        (2, "Android Developer", "Toronto", exp + "Salaire : 150 000 $ &agrave; 170 000 $ par ann&eacute;e."),
        (3, "Mobile Engineer, Android", "Toronto", exp + "No pay stated."),
        (4, "Android Engineer II", "Toronto", exp + "Pay: $45 - $50 per hour."),
    )}
    fit_fn = (lambda f: ("high", "android", "Fits.", True, "")) if fit else None
    return discover.run(conn, discover.Config([Target("Acme", greenhouse="acme")]), fetcher(pages), fit_fn=fit_fn,
                        today=TODAY)


def test_pay_column_is_filled_from_the_text(conn):
    result = _pay_run(conn)
    pays = {l.found.job_id: l.verdict.pay for l in result.kept}
    assert pays == {"1": "CAD 120,000-140,000", "2": "CAD 150,000-170,000", "3": "", "4": "CAD 45-50/hour"}
    assert "| CAD 150,000-170,000 |" in discover.render(result, TODAY)


def test_list_sorted_by_pay(conn):
    text = discover.render(_pay_run(conn), TODAY, sort_pay=True)
    rows = [line for line in text.splitlines() if line.startswith("| ") and "| high |" in line]
    assert [r.split("|")[5].strip() for r in rows] == [
        "Android Developer", "Android Engineer", "Android Engineer II", "Mobile Engineer, Android"]  # 170k, 140k, 104k, none
    assert "Sorted by stated pay" in text


def test_list_sorted_by_pay_before_the_fit_check(conn):
    text = discover.render(_pay_run(conn, fit=False), TODAY, sort_pay=True)
    section = text.split("## Kept by the filters, not fit-checked yet")[1]
    rows = [line for line in section.splitlines() if line.startswith("| ") and "Acme" in line]
    assert rows[0].split("|")[4].strip() == "Android Developer" and rows[-1].split("|")[4].strip() == "Mobile Engineer, Android"


def test_min_pay_hides_low_stated_pay_only(conn):
    result = _pay_run(conn)
    text = discover.render(result, TODAY, min_pay=discover.parse_min_pay(["CAD:130k"]))
    assert "Android Developer |" in text and "Mobile Engineer, Android" in text  # no stated pay stays
    assert "Android Engineer II" not in text  # 50/hour x 2080 = 104,000 < 130,000
    assert "| Android Engineer |" in text  # top 140,000 >= 130,000
    assert "Hidden by the pay minimum (CAD 130,000 per year" in text


def test_parse_min_pay():
    assert discover.parse_min_pay(["120000", "usd:150k"]) == {"": 120000, "USD": 150000}
    with pytest.raises(discover.DiscoverError):
        discover.parse_min_pay(["lots"])
