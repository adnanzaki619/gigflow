"""JazzHR, SmartRecruiters and Workday sources, the liveness check, and their discovery-file keys. No network: a fake
opener answers every URL (made-up companies and ids)."""

import io
import json
import urllib.error
from datetime import date
from pathlib import Path

import pytest

from gigflow import discover, liveness, recheck, sources
from gigflow.sources import Found, Target

TODAY = date(2030, 5, 20)
ANDROID_TEXT = "You have 3 years of experience building Android apps in Kotlin. Remote in Canada."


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
    """URL (or (URL, JSON body) for a POST) -> body (str, or a dict/list made JSON) or an int HTTP status.
    Unknown URLs are 404."""
    calls = []

    def open_(request, timeout=None):
        url = request.full_url
        key = (url, json.dumps(json.loads(request.data), sort_keys=True)) if request.data else url
        calls.append((request.get_method(), url, request.data, dict(request.header_items())))
        value = pages.get(key, 404)
        if isinstance(value, int):
            raise urllib.error.HTTPError(url, value, "status", {}, io.BytesIO(b""))
        return Response(url, value if isinstance(value, str) else json.dumps(value))

    open_.calls = calls
    return open_


def fetcher(pages, **kw):
    return sources.Fetcher(delay=0, opener=opener(pages), sleep=lambda s: None, **kw)


# --- JazzHR -------------------------------------------------------------------------

JAZZ = "https://acmeco.applytojob.com/apply"


def jazz_listing(*jobs):
    items = "".join(f'''
        <li class="list-group-item">
            <h3 class='list-group-item-heading'>
                <a href="https://acmeco.applytojob.com/apply/{jid}/{title.replace(' ', '-')}">
                    {title}                    </a>
            </h3>
            <ul class='list-inline list-group-item-text'>
                <li><i class='fa fa-map-marker'></i>{place}</li>
            </ul>
        </li>''' for jid, title, place in jobs)
    return f"<html><title>Acme Co - Career Page</title><h2>Current Openings</h2><ul class='list-group'>{items}</ul></html>"


def jazz_post(title, valid="2030-08-01", text=ANDROID_TEXT):
    ld = {"@context": "http://schema.org/", "@type": "JobPosting", "title": title, "description": f"<p>{text}</p>",
          "datePosted": "2030-05-02", "validThrough": valid, "employmentType": "FULL_TIME",
          "hiringOrganization": {"@type": "Organization", "name": "Acme Co"},
          "jobLocation": {"@type": "Place", "address": {"addressLocality": "Toronto", "addressRegion": "ON", "addressCountry": "CA"}}}
    return f'<html><script type="application/ld+json">{json.dumps(ld)}</script></html>'


def test_jazzhr_lists_and_reads_only_wanted_posts():
    pages = {
        JAZZ: jazz_listing(("AbCd123456", "Android Developer", "Toronto, ON"), ("ZyXw987654", "Office Manager", "Austin, TX"),
                           ("GoneGone12", "Android Engineer", "Remote")),
        "https://acmeco.applytojob.com/apply/AbCd123456/Android-Developer": jazz_post("Android Developer"),
        "https://acmeco.applytojob.com/apply/GoneGone12/Android-Engineer": 410,
    }
    f = fetcher(pages)
    found = sources.jazzhr(f, "acmeco", "Acme Co", want=lambda t: "Android" in t)
    assert [x.job_id for x in found] == ["AbCd123456", "ZyXw987654", "GoneGone12"]
    dev, office, gone = found
    assert dev.source == "jazzhr" and dev.key == "jazzhr:acmeco:AbCd123456"
    assert dev.title == "Android Developer" and "Kotlin" in dev.text
    assert dev.posted == "2030-05-02" and dev.expires == "2030-08-01" and dev.location == "Toronto, ON, CA"
    assert office.location == "Austin, TX" and office.text == ""  # not wanted: its page was not read
    assert gone.remote and gone.closed.startswith("post page gone (HTTP 410")
    urls = [c[1] for c in f.opener.calls]
    assert "https://acmeco.applytojob.com/apply/ZyXw987654/Office-Manager" not in urls


def test_jazzhr_inactive_page_has_no_posts():
    f = fetcher({JAZZ: "<html><title>JazzHR - Inactive Career Page</title></html>"})
    assert sources.jazzhr(f, "acmeco") == []


# --- SmartRecruiters ------------------------------------------------------------------

SR = "https://api.smartrecruiters.com/v1/companies/AcmeCo/postings"


def sr_item(jid, title, city="Toronto", remote=False):
    return {"id": jid, "name": title, "releasedDate": "2030-05-03T10:00:00.000Z", "company": {"name": "Acme Co"},
            "location": {"city": city, "region": "ON", "country": "ca", "remote": remote},
            "typeOfEmployment": {"label": "Full-time"}}


def test_smartrecruiters_list_detail_and_closed():
    pages = {
        f"{SR}?limit=100&offset=0": {"totalFound": 3, "content": [
            sr_item("7440001", "Android Engineer"), sr_item("7440002", "Sales Lead"), sr_item("7440003", "AI Engineer", remote=True)]},
        f"{SR}/7440001": {"postingUrl": "https://jobs.smartrecruiters.com/AcmeCo/7440001-android-engineer", "active": True,
                          "jobAd": {"sections": {"jobDescription": {"title": "Job Description", "text": f"<p>{ANDROID_TEXT}</p>"},
                                                 "qualifications": {"title": "Qualifications", "text": "<ul><li>Kotlin</li></ul>"}}}},
        f"{SR}/7440003": {"active": False, "jobAd": {"sections": {}}},
    }
    found, complete = sources.smartrecruiters(fetcher(pages), "AcmeCo", want=lambda t: "Engineer" in t)
    assert complete and [x.job_id for x in found] == ["7440001", "7440002", "7440003"]
    android, sales, ai = found
    assert android.company == "Acme Co" and android.posted == "2030-05-03" and android.employment == "Full-time"
    assert android.url.endswith("7440001-android-engineer") and "Qualifications" in android.text and "Kotlin" in android.text
    assert android.location == "Toronto, ON, ca" and not android.closed
    assert sales.text == "" and sales.url == "https://jobs.smartrecruiters.com/AcmeCo/7440002"
    assert ai.remote and ai.closed == "SmartRecruiters marks the post inactive"


def test_smartrecruiters_pages_through_the_list():
    first = [sr_item(str(7450000 + n), f"Clerk {n}") for n in range(100)]
    pages = {f"{SR}?limit=100&offset=0": {"totalFound": 101, "content": first},
             f"{SR}?limit=100&offset=100": {"totalFound": 101, "content": [sr_item("7459999", "Clerk last")]}}
    found, complete = sources.smartrecruiters(fetcher(pages), "AcmeCo", want=lambda t: False)
    assert len(found) == 101 and complete
    found, complete = sources.smartrecruiters(fetcher(pages), "AcmeCo", want=lambda t: False, max_pages=1)
    assert len(found) == 100 and not complete


def test_smartrecruiters_robots_refusal_is_respected():
    robots = "User-agent: LinkedInBot\nAllow: /v1/companies/\nUser-agent: *\nDisallow: /\n"
    f = fetcher({"https://api.smartrecruiters.com/robots.txt": robots, f"{SR}?limit=100&offset=0": {"content": []}})
    [result] = sources.read_target(f, Target("Acme Co", smartrecruiters="AcmeCo"))
    assert result.refused and "robots.txt disallows" in result.error
    assert [c[1] for c in f.opener.calls] == ["https://api.smartrecruiters.com/robots.txt"]


# --- Workday ---------------------------------------------------------------------------

WD_SITE = "https://acmeco.wd5.myworkdayjobs.com/en-US/AcmeCareers"
WD_API = "https://acmeco.wd5.myworkdayjobs.com/wday/cxs/acmeco/AcmeCareers"


def wd_search(term="", offset=0):
    return (f"{WD_API}/jobs", json.dumps({"appliedFacets": {}, "limit": 20, "offset": offset, "searchText": term}, sort_keys=True))


def wd_post(path, title, req, posted="Posted 3 Days Ago", where="Toronto, Canada"):
    return {"title": title, "externalPath": path, "locationsText": where, "postedOn": posted, "bulletFields": [req]}


def test_workday_site_link():
    assert sources.workday_site(WD_SITE) == ("acmeco.wd5.myworkdayjobs.com", "acmeco", "AcmeCareers")
    assert sources.workday_site("https://acmeco.wd1.myworkdayjobs.com/AcmeCareers/job/x")[2] == "AcmeCareers"
    for bad in ("http://acmeco.wd5.myworkdayjobs.com/AcmeCareers", "https://acmeco.example/AcmeCareers",
                "https://acmeco.wd5.myworkdayjobs.com/en-US/"):
        with pytest.raises(ValueError):
            sources.workday_site(bad)


def test_workday_search_detail_and_closed():
    pages = {
        wd_search("android"): {"total": 3, "jobPostings": [
            wd_post("/job/Toronto/Android-Engineer_R100201", "Android Engineer", "R100201"),
            wd_post("/job/Toronto/Payroll-Analyst_R100202", "Payroll Analyst", "R100202", "Posted Yesterday"),
            wd_post("/job/Remote/Android-Developer_R100203", "Android Developer", "R100203", "Posted 30+ Days Ago", "2 Locations")]},
        f"{WD_API}/job/Toronto/Android-Engineer_R100201": {"jobPostingInfo": {
            "title": "Android Engineer", "jobDescription": f"<p>{ANDROID_TEXT}</p>", "location": "Toronto, Canada",
            "additionalLocations": ["Remote, Canada"], "startDate": "2030-05-17", "timeType": "Full time",
            "externalUrl": f"https://acmeco.wd5.myworkdayjobs.com/AcmeCareers/job/Toronto/Android-Engineer_R100201",
            "canApply": True, "posted": True}},
        f"{WD_API}/job/Remote/Android-Developer_R100203": {"jobPostingInfo": {"title": "Android Developer", "canApply": False}},
    }
    f = fetcher(pages)
    found, complete, partial = sources.workday(f, WD_SITE, "Acme Co", search=["android"], want=lambda t: "Android" in t, today=TODAY)
    assert not complete and not partial  # a search is not the whole site, but nothing failed
    eng, payroll, dev = found
    assert eng.key == "workday:acmeco.wd5.myworkdayjobs.com/AcmeCareers:R100201"
    assert eng.posted == "2030-05-17" and eng.remote and "Kotlin" in eng.text and eng.employment == "Full time"
    assert eng.location == "Toronto, Canada; Remote, Canada" and not eng.closed
    assert payroll.posted == "2030-05-19" and payroll.text == "" and payroll.url.endswith("/AcmeCareers/job/Toronto/Payroll-Analyst_R100202")
    assert dev.posted == "" and dev.locations == () and dev.closed == "Workday: the post no longer takes applications"
    method, _, body, headers = f.opener.calls[1]
    assert method == "POST" and json.loads(body)["searchText"] == "android"
    assert headers.get("Content-type") == "application/json" and headers.get("Accept") == "application/json"


def test_workday_whole_site_pages_and_completeness():
    first = [wd_post(f"/job/X/Clerk_R2{n:05d}", f"Clerk {n}", f"R2{n:05d}") for n in range(20)]
    pages = {wd_search(""): {"total": 21, "jobPostings": first},
             wd_search("", 20): {"total": 0, "jobPostings": [wd_post("/job/X/Clerk_R299999", "Clerk last", "R299999")]}}
    found, complete, partial = sources.workday(fetcher(pages), WD_SITE, want=lambda t: False, today=TODAY)
    assert len(found) == 21 and complete and not partial and found[0].company == "acmeco"


# A refused post page keeps the list (2026-12-20: one 429 on a post page lost three companies' whole lists).

FIX = Path(__file__).parent / "fixtures" / "boards"
NW_SITE = "https://northwind.wd3.myworkdayjobs.com/en-US/NorthwindCareers"
NW_API = "https://northwind.wd3.myworkdayjobs.com/wday/cxs/northwind/NorthwindCareers"
NW_BOARD = "northwind.wd3.myworkdayjobs.com/NorthwindCareers"


def nw_pages(second=429, third=None):
    """The whole-site list and the post pages: the first is read, the second answers `second`."""
    listing = (f"{NW_API}/jobs", json.dumps({"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""}, sort_keys=True))
    pages = {listing: (FIX / "workday-jobs.json").read_text(encoding="utf-8"),
             f"{NW_API}/job/Ottawa/Android-Engineer_R300101": (FIX / "workday-detail.json").read_text(encoding="utf-8"),
             f"{NW_API}/job/Toronto/Android-Developer--Payments_R300102": second}
    if third is not None:
        pages[f"{NW_API}/job/Remote/Mobile-Engineer--Android_R300103"] = third
    return pages


def test_workday_refused_post_page_keeps_the_list():
    f = fetcher(nw_pages(second=429))
    found, complete, partial = sources.workday(f, NW_SITE, "Northwind", want=lambda t: True, today=TODAY)
    assert [x.job_id for x in found] == ["R300101", "R300102", "R300103"]
    first, second, third = found
    assert "Kotlin" in first.text and not first.text_missing
    assert second.text == "" and second.text_missing.startswith("refused") and "429" in second.text_missing
    assert third.text_missing.startswith("not asked for")  # no further page of a site that refused
    assert not any("R300103" in c[1] for c in f.opener.calls)
    assert not complete and "2 post page(s) not read" in partial and "429" in partial


def test_workday_failed_post_page_keeps_reading_the_others():
    third = {"jobPostingInfo": {"title": "Mobile Engineer, Android", "jobDescription": "<p>Kotlin.</p>", "canApply": True}}
    found, complete, partial = sources.workday(fetcher(nw_pages(second=503, third=third)), NW_SITE, want=lambda t: True,
                                               today=TODAY)
    assert found[1].text_missing.startswith("could not be read") and found[2].text == "Kotlin."
    assert not complete and partial == "1 post page(s) not read"


def test_workday_refused_later_list_page_keeps_the_first():
    first = [wd_post(f"/job/X/Android_R4{n:05d}", f"Android {n}", f"R4{n:05d}") for n in range(20)]
    pages = {wd_search(""): {"total": 30, "jobPostings": first}, wd_search("", 20): 429}
    found, complete, partial = sources.workday(fetcher(pages), WD_SITE, want=lambda t: True, today=TODAY)
    assert len(found) == 20 and not complete and partial.startswith("the list stopped early")
    assert all(x.text_missing.startswith("not asked for") for x in found)


def test_workday_refused_first_list_page_is_a_refused_board():
    pages = {wd_search(""): 429}
    [result] = sources.read_target(fetcher(pages), Target("Acme Co", workday=WD_SITE))
    assert result.refused and result.found == [] and not result.partial


def test_read_target_keeps_a_partial_workday_board():
    [result] = sources.read_target(fetcher(nw_pages()), Target("Northwind", workday=NW_SITE), want=lambda t: True)
    assert not result.error and len(result.found) == 3 and not result.complete and "not read" in result.partial


def _old_lead(conn, job_id):
    conn.execute("INSERT INTO leads (key, source, board, company, title, url, stage, first_seen, last_seen) VALUES "
                 "(?, 'workday', ?, 'Northwind', 'Android Lead', 'https://x', 'kept', '2030-05-01', '2030-05-01')",
                 (f"workday:{NW_BOARD}:{job_id}", NW_BOARD))
    conn.commit()


def test_run_partial_workday_board_closes_nothing_and_says_so(conn):
    _old_lead(conn, "R100")
    config = discover.Config([Target("Northwind", workday=NW_SITE)], liveness=False)
    result = discover.run(conn, config, fetcher(nw_pages(second=429)), today=TODAY)
    assert conn.execute("SELECT stage FROM leads WHERE key LIKE '%:R100'").fetchone()[0] == "kept"
    assert result.closed == 0 and len(result.boards) == 1 and not result.boards[0].error
    keys = {l.found.key for l in result.leads}
    assert f"workday:{NW_BOARD}:R300102" in keys  # the refused post is still in the list
    flagged = [l for l in result.kept if any(b.startswith("text of the post not read") for b in l.blockers)]
    assert flagged and all(l.found.text_missing for l in flagged)
    page = discover.render(result, TODAY)
    assert "## Boards read in part" in page and "Northwind (workday" in page and "1 of them in part" in page
    assert "## Boards not read" not in page


def test_run_complete_workday_board_still_closes_missing_leads(conn):
    _old_lead(conn, "R100")
    ok = {"jobPostingInfo": {"title": "x", "jobDescription": "<p>Kotlin.</p>", "canApply": True}}
    config = discover.Config([Target("Northwind", workday=NW_SITE)], liveness=False)
    result = discover.run(conn, config, fetcher(nw_pages(second=ok, third=ok)), today=TODAY)
    assert result.closed == 1
    assert conn.execute("SELECT stage FROM leads WHERE key LIKE '%:R100'").fetchone()[0] == "closed"


@pytest.mark.parametrize("total,count", [(2, 1), (2, 2), (None, 0), (3, 0)])
def test_workday_unconfirmed_inventory_never_closes_leads(conn, total, count):
    _old_lead(conn, "R100")
    post = wd_post("/job/X/Clerk_R200", "Clerk", "R200")
    data = {"jobPostings": [post] * count}  # duplicate paths do not count as two openings
    if total is not None:
        data["total"] = total
    config = discover.Config([Target("Northwind", workday=NW_SITE)])
    listing = (f"{NW_API}/jobs", wd_search()[1])
    result = discover.run(conn, config, fetcher({listing: data}), today=TODAY)
    assert not result.closed and result.boards[0].partial and not result.boards[0].complete
    assert len(result.boards[0].found) == min(count, 1)


def test_workday_explicit_empty_list_is_complete():
    assert sources.workday(fetcher({wd_search(): {"total": 0, "jobPostings": []}}), WD_SITE) == ([], True, "")


def test_workday_cap_and_blank_details_are_flagged(monkeypatch):
    monkeypatch.setattr(sources, "WORKDAY_MAX_DETAILS", 2)
    f = fetcher(nw_pages(second={"jobPostingInfo": {}}))
    found, complete, partial = sources.workday(f, NW_SITE)
    assert not complete and "2 post page(s) not read" in partial
    assert found[1].text_missing and "limit" in found[2].text_missing
    assert not any("R300103" in call[1] for call in f.opener.calls)


@pytest.mark.parametrize("legacy", [False, True])
def test_workday_defer_fit_until_text_recovers(conn, legacy):
    config = discover.Config([Target("Northwind", workday=NW_SITE)])
    scored = []

    def fit(post):
        scored.append(post.job_id)
        return "high", "android", "sample", True, ""

    first = discover.run(conn, config, fetcher(nw_pages()), fit_fn=fit, today=TODAY)
    assert scored == ["R300101"] and first.fit_checked == 1
    if legacy:  # A previous version scored a refused detail and left a warning with that score.
        conn.execute("UPDATE leads SET fit='low', variant='ai', fit_reason='stale' WHERE key LIKE '%:R300102'")
    ok = {"jobPostingInfo": {"jobDescription": ANDROID_TEXT}}
    again = discover.run(conn, config, fetcher(nw_pages(second=ok, third=ok)), fit_fn=fit, today=TODAY)
    assert again.fit_reused == 1 and sorted(scored) == ["R300101", "R300102", "R300103"]
    assert all(l.fit == "high" and l.fit_reason == "sample" for l in again.kept)
    interrupted = discover.run(conn, config, fetcher(nw_pages()), fit_fn=fit, today=TODAY)
    assert interrupted.fit_reused == 1 and not interrupted.fit_checked
    assert all(not l.fit for l in interrupted.kept if l.found.text_missing)


def test_workday_host_gets_a_longer_pause():
    waits = []
    f = sources.Fetcher(delay=1.0, opener=opener({}), sleep=waits.append)
    for _ in range(2):
        with pytest.raises(sources.Gone):
            f.get(f"{WD_API}/job/x")
    assert waits and max(waits) > 2.5


def test_recheck_workday_links():
    link = "https://acmeco.wd5.myworkdayjobs.com/AcmeCareers/job/Toronto/Android-Engineer_R100201"
    pages = {f"{WD_API}/job/Toronto/Android-Engineer_R100201": {"jobPostingInfo": {"canApply": True}},
             f"{WD_API}/job/Toronto/Old_R100100": {"jobPostingInfo": {"canApply": False}}}
    item = lambda url: recheck.Listed("list.md", "Acme Co", "Android Engineer", url)
    assert recheck.check(fetcher(pages), item(link), {}, {})[0] == recheck.OPEN
    assert recheck.check(fetcher(pages), item(link.replace("Android-Engineer_R100201", "Old_R100100")), {}, {}) == (
        recheck.CLOSED, "Workday: the post no longer takes applications")
    assert recheck.check(fetcher(pages), item(link.replace("R100201", "R100999")), {}, {})[0] == recheck.CLOSED


# --- liveness -----------------------------------------------------------------------------

def post(source="page", url="https://careers.acme.example/jobs/1", **kw):
    return Found(source, "careers.acme.example", "1", "Acme Co", "Android Engineer", url, ("Toronto, ON",), False,
                 "2030-05-10", ANDROID_TEXT, **kw)


def test_liveness_rules():
    f = fetcher({"https://careers.acme.example/jobs/2": "<html>" + "Android Engineer at Acme. " * 20 + "</html>",
                 "https://careers.acme.example/jobs/3": "<html>This job is no longer available.</html>"})
    assert liveness.check(f, post(closed="Workday: the post no longer takes applications"), TODAY) == (
        False, "Workday: the post no longer takes applications")
    assert liveness.check(f, post(expires="2030-05-19"), TODAY)[0] is False
    assert liveness.check(f, post(source="greenhouse", expires="2030-05-20"), TODAY) == (True, "on its board in this run")
    assert liveness.check(f, post(), TODAY, read_urls=["https://careers.acme.example/jobs/1"])[0] is True
    assert liveness.check(f, post(url="https://careers.acme.example/jobs/2"), TODAY)[0] is True
    assert liveness.check(f, post(url="https://careers.acme.example/jobs/3"), TODAY) == (False, "page says the post is closed")
    assert liveness.check(f, post(url="https://careers.acme.example/jobs/4"), TODAY)[0] is False  # 404
    assert liveness.check(fetcher({"https://careers.acme.example/robots.txt": 503}), post(url="https://careers.acme.example/jobs/2"),
                          TODAY)[0] is None


LISTING = "https://careers.acme.example/jobs"


def ld_page(*posts):
    objs = [{"@type": "JobPosting", "title": t, "url": u, "identifier": {"value": i}, "datePosted": "2030-05-10",
             "validThrough": v, "description": ANDROID_TEXT, "jobLocation": {"address": {"addressLocality": "Toronto",
                                                                                         "addressRegion": "ON", "addressCountry": "CA"}}}
            for i, t, u, v in posts]
    return f'<script type="application/ld+json">{json.dumps({"@graph": objs})}</script>'


def test_run_drops_expired_posts_before_the_list(conn):
    pages = {
        LISTING: ld_page(("11", "Android Engineer", "https://careers.acme.example/jobs/11", "2030-09-01"),
                         ("12", "Android Developer", "https://careers.acme.example/jobs/12", "2030-05-01"),
                         ("13", "Mobile Engineer, Android", "https://careers.acme.example/jobs/13", "")),
        "https://careers.acme.example/jobs/11": "<html>" + "Android Engineer at Acme. " * 20 + "</html>",
        "https://careers.acme.example/jobs/13": 410,
    }
    config = discover.Config([Target("Acme Co", pages=(LISTING,))])
    checked = []
    result = discover.run(conn, config, fetcher(pages), fit_fn=lambda f: checked.append(f.title) or ("high", "android", "ok", True, ""),
                          today=TODAY)
    assert [l.found.job_id for l in result.kept] == ["11"]
    assert result.expired == 2 and checked == ["Android Engineer"]
    rows = dict(conn.execute("SELECT key, stage FROM leads").fetchall())
    assert rows == {"page:careers.acme.example:11": "kept", "page:careers.acme.example:12": "closed",
                    "page:careers.acme.example:13": "closed"}
    reason = conn.execute("SELECT reason FROM leads WHERE key = 'page:careers.acme.example:12'").fetchone()[0]
    assert reason.startswith(liveness.EXPIRED) and "2030-05-01" in reason
    text = discover.render(result, TODAY)
    assert "Liveness: 2 kept postings dropped as closed at their source." in text
    assert f"- {liveness.EXPIRED}: 2" in text
    # Without the liveness check (sources.liveness = false), the past closing date is not looked at.
    config.liveness = False
    assert len(discover.run(conn, config, fetcher(pages), today=TODAY).kept) == 3


def test_run_marks_posts_whose_liveness_cannot_be_checked(conn):
    pages = {LISTING: ld_page(("21", "Android Engineer", "https://careers.acme.example/jobs/21", "")),
             "https://careers.acme.example/jobs/21": 503}
    result = discover.run(conn, discover.Config([Target("Acme Co", pages=(LISTING,))]), fetcher(pages), today=TODAY)
    [lead] = result.kept
    assert result.live_unchecked == 1 and any(b.startswith("still open? not checked") for b in lead.blockers)


def test_run_reads_new_boards_and_respects_exclusions(conn):
    pages = {
        JAZZ: jazz_listing(("AbCd123456", "Android Developer", "Toronto, ON")),
        "https://acmeco.applytojob.com/apply/AbCd123456/Android-Developer": jazz_post("Android Developer"),
        wd_search("android"): {"total": 1, "jobPostings": [wd_post("/job/Toronto/Android-Engineer_R100201", "Android Engineer", "R100201")]},
        f"{WD_API}/job/Toronto/Android-Engineer_R100201": {"jobPostingInfo": {
            "title": "Android Engineer", "jobDescription": ANDROID_TEXT, "location": "Toronto, Canada", "canApply": False}},
    }
    config = discover.Config([Target("Acme Co", jazzhr="acmeco"),
                              Target("Demo Bank", workday=WD_SITE, workday_search=("android",)),
                              Target("Excluded Widgets", workday="https://widgets.wd1.myworkdayjobs.com/Careers")],
                             exclude=discover.filters.Exclusions(companies=("Excluded Widgets",)))
    f = fetcher(pages)
    result = discover.run(conn, config, f, today=TODAY)
    assert [l.found.key for l in result.kept] == ["jazzhr:acmeco:AbCd123456"]
    assert result.expired == 1 and result.excluded_companies == ["Excluded Widgets"]
    assert not any("widgets.wd1" in c[1] for c in f.opener.calls)
    # The Workday read was a search (not complete): a lead missing from it is not closed.
    conn.execute("INSERT INTO leads (key, source, board, company, title, url, stage, first_seen, last_seen) VALUES "
                 "('workday:acmeco.wd5.myworkdayjobs.com/AcmeCareers:R1', 'workday', 'acmeco.wd5.myworkdayjobs.com/AcmeCareers', "
                 "'Demo Bank', 'Android Lead', 'https://x', 'kept', '2030-05-01', '2030-05-01')")
    conn.commit()
    discover.run(conn, config, fetcher(pages), today=TODAY)
    assert conn.execute("SELECT stage FROM leads WHERE key LIKE '%:R1'").fetchone()[0] == "kept"


# --- the discovery file --------------------------------------------------------------------

def test_load_config_new_boards(tmp_path):
    path = tmp_path / "discover.toml"
    path.write_text('''
[[company]]
name = "Acme Co"
jazzhr = "acmeco"
smartrecruiters = "AcmeCo"
workday = "https://acmeco.wd5.myworkdayjobs.com/AcmeCareers"
workday_search = ["android", "ai engineer"]

[sources]
liveness = false
''', encoding="utf-8")
    config = discover.load_config(path)
    t = config.targets[0]
    assert (t.jazzhr, t.smartrecruiters, t.workday_search) == ("acmeco", "AcmeCo", ("android", "ai engineer"))
    assert not config.liveness and t.workday.endswith("AcmeCareers")


@pytest.mark.parametrize("entry,message", [
    ('workday = "https://acmeco.example/careers"', "not a Workday career-site link"),
    ('jazzhr = "https://acmeco.applytojob.com/apply"', "must be a board name"),
    ('smartrecruiters = "jobs.smartrecruiters.com/AcmeCo"', "must be a board name"),
])
def test_load_config_rejects_bad_boards(tmp_path, entry, message):
    path = tmp_path / "discover.toml"
    path.write_text(f'[[company]]\nname = "Acme Co"\n{entry}\n', encoding="utf-8")
    with pytest.raises(discover.DiscoverError, match=message):
        discover.load_config(path)


def test_sample_discovery_file_loads():
    config = discover.load_config(discover.Path(__file__).resolve().parent.parent / "examples" / "discover-sample.toml")
    assert any(t.workday for t in config.targets) and any(t.jazzhr for t in config.targets) and config.liveness
