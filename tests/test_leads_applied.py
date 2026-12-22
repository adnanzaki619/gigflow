"""The ends of the flow on the dashboard: the Leads tab (filters, Not interested and Undo, prepare in the background),
marking a job applied, the follow-up date, outcomes, and the tracker round trip. No network, no model, no PowerShell:
the preparer is a stub, and discover reads a fake board."""

import threading
import time
from datetime import date, timedelta

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from test_discover import GH, TODAY, fetcher, gh_board  # noqa: E402
from test_review import ps, root  # noqa: E402,F401  (fixtures of the review tests)
from test_web import JOB, OTHER, client, make_client, sql, world  # noqa: E402,F401

from gigflow import db, discover, fill, records, tracker  # noqa: E402
from gigflow.sources import Target  # noqa: E402
from gigflow.web import leads, prepare, view  # noqa: E402

D = date.today()
DAY = f"{D:%Y-%m-%d}"


def add_lead(conn, key, company, title, *, fit="", kind="android", posted="", stage="kept", pay="", pay_top=0,
             url="", reason="", dismissed_on="", app_id="", remote_rule="hybrid", location="Springfield, ON"):
    with conn:
        conn.execute(
            """INSERT INTO leads (key, source, board, company, title, url, location, remote_rule, posted, kind, fit,
                 fit_reason, stage, first_seen, last_seen, pay, pay_top, dismissed_on, app_id)
               VALUES (?, ?, 'b', ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '2030-01-01', '2030-01-02', ?, ?, ?, ?)""",
            (key, key.split(":")[0], company, title, url or f"https://jobs.example.com/{key.split(':')[-1]}", location,
             remote_rule, posted, kind, fit, reason or (f"{fit} reason" if fit else ""), stage, pay, pay_top,
             dismissed_on, app_id))
        return conn.execute("SELECT rowid FROM leads WHERE key = ?", (key,)).fetchone()[0]


def lead_world(conn):
    """Open leads of each fit, with and without pay, and leads that must not be listed."""
    ids = {
        "hi_old": add_lead(conn, "greenhouse:b:1", "Alpha", "Android Developer", fit="high", posted="2030-01-01",
                           pay="CAD 100,000-120,000", pay_top=120000),
        "hi_new": add_lead(conn, "greenhouse:b:2", "Bravo", "Android Engineer", fit="high", posted="2030-01-05"),
        "med": add_lead(conn, "ashby:b:3", "Charlie", "AI Tools Engineer", fit="medium", kind="ai (post text)",
                        posted="2030-01-04", pay="USD 150,000-190,000", pay_top=190000),
        "low": add_lead(conn, "lever:b:4", "Delta", "Mobile Developer", fit="low", posted="2030-01-03"),
        "none": add_lead(conn, "greenhouse:b:5", "Echo", "Android Developer", posted="2030-01-06", stage="new"),
        "noteligible": add_lead(conn, "greenhouse:b:6", "Foxtrot", "Android Developer", fit="high", posted="2030-01-07",
                                reason="NOT ELIGIBLE: needs a US work permit."),
    }
    hidden = {
        "dropped": add_lead(conn, "greenhouse:b:7", "Golf", "Sales Lead", stage="dropped"),
        "closed": add_lead(conn, "greenhouse:b:8", "Hotel", "Android Developer", fit="high", stage="closed"),
        "dismissed": add_lead(conn, "greenhouse:b:9", "India", "Android Developer", fit="high", dismissed_on="2030-01-02"),
        "made": add_lead(conn, "greenhouse:b:10", "Juliet", "Android Developer", fit="high", app_id=JOB),
        "in_queue": add_lead(conn, "greenhouse:b:11", "Kilo", "Android Developer", fit="high",
                             url="https://jobs.example.com/x"),  # the URL of a job in the queue (add_job)
    }
    return ids, hidden


# --- the list and its filters ------------------------------------------------------------------------

def test_leads_list_only_open_ones_sorted_by_fit_then_newest(world):
    conn = db.connect(world.db_path)
    ids, hidden = lead_world(conn)
    rows = leads.list_leads(conn)
    assert [r["company"] for r in rows] == ["Bravo", "Alpha", "Charlie", "Delta", "Echo", "Foxtrot"]
    assert not {r["id"] for r in rows} & set(hidden.values())
    by_company = {r["company"]: r for r in rows}
    assert by_company["Foxtrot"]["fit_label"] == "Not eligible" and by_company["Foxtrot"]["fit_tone"] == "blocked"
    assert by_company["Echo"]["fit_label"] == "Not checked" and by_company["Echo"]["fit_tone"] == "neutral"
    assert by_company["Charlie"]["kind_base"] == "ai" and by_company["Charlie"]["kind_label"] == "AI"
    assert by_company["Alpha"]["where"] == "Springfield, ON · hybrid" and by_company["Alpha"]["posted_label"] == "Jan 1, 2030"
    conn.close()


def test_leads_filters_by_fit_and_kind_and_sorts_by_pay(world):
    conn = db.connect(world.db_path)
    lead_world(conn)
    assert [r["company"] for r in leads.list_leads(conn, fit="high")] == ["Bravo", "Alpha", "Foxtrot"]
    assert [r["company"] for r in leads.list_leads(conn, fit="none")] == ["Echo"]
    assert [r["company"] for r in leads.list_leads(conn, kind="ai")] == ["Charlie"]
    assert [r["company"] for r in leads.list_leads(conn, fit="high", kind="ai")] == []
    assert [r["company"] for r in leads.list_leads(conn, sort="pay")][:3] == ["Charlie", "Alpha", "Bravo"]
    c = leads.counts(conn)
    assert c["total"] == 6 and c["fit"] == {"high": 3, "medium": 1, "low": 1, "none": 1}
    assert c["kinds"] == [("android", "Android", 5), ("ai", "AI", 1)]
    conn.close()


def test_leads_page_shows_rows_filters_and_the_tab(world):
    conn = db.connect(world.db_path)
    ids, _ = lead_world(conn)
    conn.close()
    client, _ = make_client(world)
    html = client.get("/leads").text
    assert '<a href="/leads" aria-current="page">Leads <span class="count">6</span></a>' in html
    assert "CAD 100,000-120,000" in html and "Posted Jan 1, 2030" in html and "high reason" in html
    assert f'href="/leads/{ids["hi_old"]}/prepare"' in html and 'href="https://jobs.example.com/1"' in html
    assert ">High fit <b>3</b>" in html and ">Not checked <b>1</b>" in html and "India" not in html
    html = client.get("/leads?fit=medium&sort=pay&kind=bogus").text
    assert "Charlie" in html and "Alpha" not in html and '<option value="pay" selected>' in html
    assert "Leads" in client.get("/").text and 'aria-current="page">Queue</a>' in client.get("/").text


def test_leads_page_without_leads_says_how_to_find_them(client):
    html = client.get("/leads").text
    assert "No leads" in html and "gigflow discover" in html


# --- Not interested, Undo, and the next discover run ----------------------------------------------------

def test_dismiss_and_undo(world):
    conn = db.connect(world.db_path)
    ids, hidden = lead_world(conn)
    conn.close()
    client, _ = make_client(world)
    r = client.post(f"/leads/{ids['hi_old']}/dismiss", data={"fit": "high", "kind": "", "sort": ""})
    assert r.status_code == 303 and r.headers["location"] == "/leads?fit=high"
    html = client.get("/leads?fit=high").text
    assert "Not interested: Alpha, Android Developer." in html and f'action="/leads/{ids["hi_old"]}/undismiss"' in html
    assert 'id="lead-%d"' % ids["hi_old"] not in html
    assert sql(world, "SELECT dismissed_on FROM leads WHERE rowid = ?", ids["hi_old"])[0][0] == DAY
    client.post(f"/leads/{ids['hi_old']}/dismiss")  # twice: refused, said once
    assert "Not changed: This lead is marked Not interested already." in client.get("/leads").text
    client.post(f"/leads/{ids['hi_old']}/undismiss")
    html = client.get("/leads").text
    assert "Back in the list: Alpha" in html and 'id="lead-%d"' % ids["hi_old"] in html
    client.post(f"/leads/{hidden['closed']}/dismiss")
    assert "Not changed: This lead is not open any more" in client.get("/leads").text
    client.post("/leads/99999/dismiss")
    assert "Not changed: This lead is not in the list any more." in client.get("/leads").text


def test_a_dismissed_lead_stays_out_of_the_next_discover_run_and_undo_brings_it_back(conn):
    exp = "3+ years of professional experience."
    pages = {GH: gh_board((1, "Android Engineer", "Toronto", exp), (2, "Android Developer", "Toronto", exp))}
    config = discover.Config([Target("Acme", greenhouse="acme")], liveness=False)
    first = discover.run(conn, config, fetcher(pages), today=TODAY)
    assert len(first.kept) == 2
    lead_id = conn.execute("SELECT rowid FROM leads WHERE key = 'greenhouse:acme:1'").fetchone()[0]
    leads.dismiss(conn, lead_id, today=TODAY)
    again = discover.run(conn, config, fetcher(pages), today=TODAY)
    assert [l.found.job_id for l in again.kept] == ["2"]
    assert "not interested (dashboard), since 2030-05-20" in discover.render(again, TODAY)
    row = conn.execute("SELECT stage, reason, dismissed_on FROM leads WHERE rowid = ?", (lead_id,)).fetchone()
    assert tuple(row) == ("handled", "not interested (dashboard), since 2030-05-20", "2030-05-20")
    leads.undismiss(conn, lead_id)
    assert tuple(conn.execute("SELECT stage, reason, dismissed_on FROM leads WHERE rowid = ?", (lead_id,)).fetchone()) \
        == ("kept", "", "")
    assert len(discover.run(conn, config, fetcher(pages), today=TODAY).kept) == 2


def test_discover_stores_the_pay_of_a_lead(conn):
    text = "3+ years of experience. The base pay is CA$120,000 - CA$140,000 per year."
    pages = {GH: gh_board((1, "Android Engineer", "Toronto, Canada", text))}
    discover.run(conn, discover.Config([Target("Acme", greenhouse="acme")], liveness=False), fetcher(pages), today=TODAY)
    pay, top = conn.execute("SELECT pay, pay_top FROM leads").fetchone()
    assert pay == "CAD 120,000-140,000" and top == 140000


def test_an_old_database_gets_the_new_columns(tmp_path):
    import sqlite3
    path = tmp_path / "old.sqlite3"
    old = sqlite3.connect(path)
    old.executescript(db.SCHEMA.split("-- Postings found by")[0])  # postings, applications, answers, events only
    old.execute("CREATE TABLE leads (key TEXT PRIMARY KEY, source TEXT NOT NULL, board TEXT NOT NULL DEFAULT '', "
                "stage TEXT NOT NULL DEFAULT 'new')")
    old.execute("INSERT INTO leads (key, source) VALUES ('greenhouse:x:1', 'greenhouse')")
    old.commit()
    old.close()
    conn = db.connect(path)
    cols = {r[1] for r in conn.execute("PRAGMA table_info(leads)")}
    assert {"pay", "pay_top", "dismissed_on", "app_id", "fit", "company"} <= cols
    assert tuple(conn.execute("SELECT key, dismissed_on, pay_top FROM leads").fetchone()) == ("greenhouse:x:1", "", 0)
    conn.close()


# --- prepare in the background --------------------------------------------------------------------------

class StubPreparer:
    """Stands in for intake + prepare: no model call. Waits for `go` so a test can see the run going."""

    def __init__(self, error=None, app_id="2026-01-20-alpha-android-developer"):
        self.go = threading.Event()
        self.calls = []
        self.error, self.app_id = error, app_id

    def __call__(self, conn, root, lead, run):
        self.calls.append(lead["id"])
        run.app_id = self.app_id
        run.step = prepare.STEP_PACKAGE
        assert self.go.wait(5)
        if self.error:
            raise self.error


def wait_done(dash):
    for _ in range(200):
        if dash.prep.state != prepare.RUNNING:
            return
        time.sleep(0.02)
    raise AssertionError("the background prepare did not finish")


def test_prepare_asks_first_runs_in_the_background_one_at_a_time(world):
    conn = db.connect(world.db_path)
    ids, _ = lead_world(conn)
    conn.close()
    stub = StubPreparer()
    client, dash = make_client(world)
    dash.preparer = stub
    html = client.get(f"/leads/{ids['hi_old']}/prepare").text
    assert "Prepare Alpha?" in html and "This uses model calls" in html and "(uses model calls)" in html
    assert f'action="/leads/{ids["hi_old"]}/prepare"' in html and stub.calls == []  # nothing runs on a GET
    r = client.post(f"/leads/{ids['hi_old']}/prepare")
    assert r.status_code == 303 and r.headers["location"] == "/leads/prepare"
    html = client.get("/leads/prepare").text
    assert "Preparing Alpha: Android Developer" in html and prepare.STEP_PACKAGE in html
    assert '<meta http-equiv="refresh" content="4">' in html
    # one at a time: a second lead is refused while the first runs, and its page says why
    assert "One at a time" in client.get(f"/leads/{ids['hi_new']}/prepare").text
    client.post(f"/leads/{ids['hi_new']}/prepare")
    assert "Not started: Alpha is still being prepared. One at a time" in client.get("/leads").text
    assert stub.calls == [ids["hi_old"]]
    stub.go.set()
    wait_done(dash)
    html = client.get("/leads").text
    assert "Alpha is in your queue" in html and f'href="/job/{stub.app_id}"' in html
    assert 'id="lead-%d"' % ids["hi_old"] not in html  # it is a job now
    assert tuple(sql(world, "SELECT app_id, stage FROM leads WHERE rowid = ?", ids["hi_old"])[0]) == (stub.app_id, "handled")
    assert "Alpha is in your queue" not in client.get("/leads").text  # the result is shown once
    assert "refresh" not in client.get("/leads/prepare").text
    # the next lead can start now
    stub2 = StubPreparer(app_id="2026-01-20-bravo-android-engineer")
    stub2.go.set()
    dash.preparer = stub2
    client.post(f"/leads/{ids['hi_new']}/prepare")
    wait_done(dash)
    assert stub2.calls == [ids["hi_new"]]


def test_a_failed_prepare_shows_the_error_as_a_callout(world):
    from gigflow.fit import FitError
    conn = db.connect(world.db_path)
    ids, _ = lead_world(conn)
    conn.close()
    stub = StubPreparer(error=FitError("The posting has no text."))
    stub.go.set()
    client, dash = make_client(world)
    dash.preparer = stub
    client.post(f"/leads/{ids['med']}/prepare")
    wait_done(dash)
    html = client.get("/leads").text
    assert '<div class="callout error" role="status">' in html and "Preparing Charlie stopped" in html
    assert "The posting has no text." in html and f"gigflow prepare {stub.app_id}" in html
    stub = StubPreparer(error=KeyError("secret detail"))
    stub.go.set()
    dash.preparer = stub
    client.post(f"/leads/{ids['low']}/prepare")
    wait_done(dash)
    html = client.get("/leads/prepare").text
    assert "it stopped with KeyError." in html and "secret detail" not in html


def test_prepare_without_a_preparer_says_how_by_hand(world):
    conn = db.connect(world.db_path)
    ids, hidden = lead_world(conn)
    conn.close()
    client, _ = make_client(world)
    html = client.get(f"/leads/{ids['hi_old']}/prepare").text
    assert "gigflow prepare --url https://jobs.example.com/1" in html and "method=\"post\"" not in html
    assert client.post(f"/leads/{ids['hi_old']}/prepare").status_code == 404
    assert "not open any more" in client.get(f"/leads/{hidden['dismissed']}/prepare").text


# --- mark applied ------------------------------------------------------------------------------------------

def to_stage(world, app_id, stage, **cols):
    conn = db.connect(world.db_path)
    with conn:
        conn.execute("UPDATE applications SET stage = ? WHERE id = ?", (stage, app_id))
        for k, v in cols.items():
            conn.execute(f"UPDATE applications SET {k} = ? WHERE id = ?", (v, app_id))
    conn.close()


@pytest.mark.parametrize("review2", [None, "dry run", "agent"])
def test_mark_applied_from_the_fill_the_form_stage(world, review2):
    to_stage(world, JOB, "pdf approved")
    if review2:
        fill.save_review(world.db_path.parent, fill.Review2(JOB, "2026-01-16 10:00", "greenhouse", "https://x.example",
                                                            review2 == "dry run", ""))
    client, _ = make_client(world)
    html = client.get(f"/job/{JOB}").text
    assert f'action="/job/{JOB}/applied"' in html and f'max="{DAY}"' in html
    assert 'data-confirm="Did you click Submit on the form yourself, and did the site confirm it?"' in html
    day = D - timedelta(days=2)
    client.post(f"/job/{JOB}/applied", data={"applied_on": f"{day:%Y-%m-%d}", "note": "  ref  CX-1 "})
    follow = day + timedelta(days=7)
    html = client.get(f"/job/{JOB}").text
    assert f"Recorded as applied. Follow up on {view.short_date(f'{follow:%Y-%m-%d}')}." in html
    row = sql(world, "SELECT stage, applied_on, next_action, notes FROM applications WHERE id = ?", JOB)[0]
    assert tuple(row) == ("applied", f"{day:%Y-%m-%d}", f"follow up on {follow:%Y-%m-%d}", f"Applied {day:%Y-%m-%d}: ref CX-1")
    t = tracker.read_rows(world.root / "applications" / "tracker.csv")[0]
    assert (t["Stage"], t["Applied on"], t["Next action"], t["Notes"]) == tuple(row)
    assert (world.folder / "submitted").is_dir() == (review2 == "agent")  # the Review 2 records only for a real one


@pytest.mark.parametrize("stage", ["intake", "analysis", "proposal sent", "proposal approved", "pdf sent", "applied",
                                   "rejected", "closed"])
def test_mark_applied_is_refused_before_the_form_stage_and_after(world, stage):
    to_stage(world, JOB, stage)
    client, _ = make_client(world)
    assert f'action="/job/{JOB}/applied"' not in client.get(f"/job/{JOB}").text
    client.post(f"/job/{JOB}/applied", data={"applied_on": DAY})
    assert "Not recorded:" in client.get(f"/job/{JOB}").text
    assert sql(world, "SELECT stage FROM applications WHERE id = ?", JOB)[0][0] == stage


def test_mark_applied_refuses_a_future_or_broken_date(world):
    to_stage(world, JOB, "pdf approved")
    client, _ = make_client(world)
    client.post(f"/job/{JOB}/applied", data={"applied_on": f"{D + timedelta(days=1):%Y-%m-%d}"})
    assert "Not recorded: The applied date is in the future." in client.get(f"/job/{JOB}").text
    client.post(f"/job/{JOB}/applied", data={"applied_on": "yesterday"})
    assert "Not recorded: Not a date: the applied date." in client.get(f"/job/{JOB}").text
    assert sql(world, "SELECT stage FROM applications WHERE id = ?", JOB)[0][0] == "pdf approved"


# --- follow-up -------------------------------------------------------------------------------------------

def test_follow_up_due_logic():
    today = date(2030, 5, 20)
    assert records.follow_up_of("follow up on 2030-05-27") == "2030-05-27"
    assert records.follow_up_of("") == "" and records.follow_up_of("paste the posting text") == ""
    assert not records.follow_up_due("follow up on 2030-05-21", today)
    assert records.follow_up_due("follow up on 2030-05-20", today) and records.follow_up_due("follow up on 2030-05-01", today)
    assert not records.follow_up_due("", today)
    assert records.default_follow_up(date(2030, 5, 20)) == date(2030, 5, 27)


def test_a_due_follow_up_needs_you_on_the_queue(world):
    to_stage(world, OTHER, "applied", applied_on=f"{D - timedelta(days=9):%Y-%m-%d}",
             next_action=f"follow up on {D - timedelta(days=2):%Y-%m-%d}")
    client, _ = make_client(world)
    html = client.get("/").text
    assert '<div class="big">2</div>' in html  # the package to review and the follow-up
    needs = html[html.index('id="h-needs"'):]
    label = f"Follow up {view.short_date(f'{D - timedelta(days=2):%Y-%m-%d}')}"
    assert f'<span class="tag attention">{label}</span>' in needs and "Sample Inc" in needs
    to_stage(world, OTHER, "applied", next_action=f"follow up on {D + timedelta(days=5):%Y-%m-%d}")
    html = client.get("/").text
    assert '<div class="big">1</div>' in html
    applied = html[html.index('id="h-applied"'):]
    assert f'<span class="tag neutral">Follow up {view.short_date(f"{D + timedelta(days=5):%Y-%m-%d}")}</span>' in applied


def test_change_and_remove_the_follow_up_date(world):
    to_stage(world, JOB, "applied", applied_on="2026-01-10", next_action="follow up on 2026-01-17")
    client, _ = make_client(world)
    html = client.get(f"/job/{JOB}").text
    assert 'action="/job/%s/follow-up"' % JOB in html and 'value="2026-01-17"' in html
    assert "Follow up</dt><dd><span class=\"tag attention\">" in html  # due
    client.post(f"/job/{JOB}/follow-up", data={"follow_up": "2030-02-01"})
    assert "Follow up on Feb 1" in client.get(f"/job/{JOB}").text
    assert sql(world, "SELECT next_action FROM applications WHERE id = ?", JOB)[0][0] == "follow up on 2030-02-01"
    assert tracker.read_rows(world.root / "applications" / "tracker.csv")[0]["Next action"] == "follow up on 2030-02-01"
    client.post(f"/job/{JOB}/follow-up", data={"follow_up": "2030-02-01", "clear": "1"})
    assert "No follow-up date now." in client.get(f"/job/{JOB}").text
    assert sql(world, "SELECT next_action FROM applications WHERE id = ?", JOB)[0][0] == ""
    client.post(f"/job/{JOB}/follow-up", data={"follow_up": "soon"})
    assert "Not changed: Not a date" in client.get(f"/job/{JOB}").text
    to_stage(world, JOB, "pdf sent")
    client.post(f"/job/{JOB}/follow-up", data={"follow_up": "2030-02-01"})
    assert "Not changed: A follow-up date is set after applying" in client.get(f"/job/{JOB}").text


# --- outcomes ----------------------------------------------------------------------------------------------

def test_outcome_transitions_are_logged_and_rejected_goes_to_archived(world):
    to_stage(world, JOB, "applied", applied_on="2026-01-10", next_action="follow up on 2026-01-17")
    client, _ = make_client(world)
    html = client.get(f"/job/{JOB}").text
    assert "Record an outcome" in html and 'value="interview">Interview</button>' in html
    assert 'value="applied">' not in html  # it is at Applied already
    client.post(f"/job/{JOB}/outcome", data={"outcome": "interview", "on": "2026-01-20"})
    html = client.get(f"/job/{JOB}").text
    assert "Recorded: interview." in html and "Interview, Jan 20" in html
    row = sql(world, "SELECT stage, result, next_action FROM applications WHERE id = ?", JOB)[0]
    assert tuple(row) == ("interview", "interview on 2026-01-20", "")  # the follow-up that was due is done
    html = client.get("/").text
    assert html.index('id="h-applied"') < html.index(f'href="/job/{JOB}"')  # interview stays in Applied
    client.post(f"/job/{JOB}/outcome", data={"outcome": "rejected", "on": "2026-01-25"})
    row = sql(world, "SELECT stage, result, next_action FROM applications WHERE id = ?", JOB)[0]
    assert tuple(row) == ("rejected", "rejected on 2026-01-25", "")
    html = client.get("/").text
    assert html.index('<details class="group" id="archived">') < html.index("Example Co")
    t = tracker.read_rows(world.root / "applications" / "tracker.csv")[0]
    assert (t["Stage"], t["Result"], t["Next action"]) == ("rejected", "rejected on 2026-01-25", "")
    # back to no answer yet restores the follow-up that the answer ended
    client.post(f"/job/{JOB}/outcome", data={"outcome": "applied"})
    row = sql(world, "SELECT stage, result, next_action FROM applications WHERE id = ?", JOB)[0]
    assert tuple(row) == ("applied", "", "follow up on 2026-01-17")
    events = [tuple(e) for e in sql(world, "SELECT kind, detail FROM events WHERE application_id = ? AND kind = 'outcome' "
                                           "ORDER BY id", JOB)]
    assert events[0] == ("outcome", "applied -> interview on 2026-01-20; next action was: follow up on 2026-01-17")
    assert events[1] == ("outcome", "interview -> rejected on 2026-01-25")
    assert events[2][1].startswith(f"rejected -> applied on {DAY}")
    html = client.get(f"/job/{JOB}").text
    assert "History" in html and "Back to no answer yet" in html and ">Jan 25</span> Rejected" in html


def test_outcome_must_not_predate_application(world):
    to_stage(world, JOB, "applied", applied_on="2026-01-10")
    client, _ = make_client(world)
    assert 'min="2026-01-10"' in client.get(f"/job/{JOB}").text
    client.post(f"/job/{JOB}/outcome", data={"outcome": "interview", "on": "2026-01-09"})
    assert "before the application date" in client.get(f"/job/{JOB}").text
    assert sql(world, "SELECT stage FROM applications WHERE id = ?", JOB)[0][0] == "applied"


def test_explicitly_cleared_follow_up_stays_cleared_after_reopening(world):
    to_stage(world, JOB, "applied", applied_on="2026-01-10", next_action="follow up on 2026-01-17")
    client, _ = make_client(world)
    for expected in ("follow up on 2026-01-17", ""):
        for outcome in ("rejected", "applied"):
            client.post(f"/job/{JOB}/outcome", data={"outcome": outcome, "on": "2026-01-15"})
        row = sql(world, "SELECT stage, next_action FROM applications WHERE id = ?", JOB)[0]
        assert tuple(row) == ("applied", expected)
        if expected:
            client.post(f"/job/{JOB}/follow-up", data={"clear": "1"})


def test_outcome_refusals(world):
    client, _ = make_client(world)
    client.post(f"/job/{JOB}/outcome", data={"outcome": "interview"})  # not applied yet
    assert "Not changed: An outcome is recorded only after the job is marked applied." in client.get(f"/job/{JOB}").text
    to_stage(world, JOB, "offer")
    client.post(f"/job/{JOB}/outcome", data={"outcome": "offer"})
    assert "Not changed: The job is at offer already." in client.get(f"/job/{JOB}").text
    client.post(f"/job/{JOB}/outcome", data={"outcome": "hired"})
    assert "Not changed: Unknown outcome: hired." in client.get(f"/job/{JOB}").text
    client.post(f"/job/{JOB}/outcome", data={"outcome": "withdrawn", "on": f"{D + timedelta(days=3):%Y-%m-%d}"})
    assert "Not changed: The date is in the future." in client.get(f"/job/{JOB}").text


def test_an_interview_keeps_a_follow_up_that_is_still_to_come(world):
    later = f"{D + timedelta(days=4):%Y-%m-%d}"
    to_stage(world, JOB, "applied", applied_on="2026-01-10", next_action=f"follow up on {later}")
    client, _ = make_client(world)
    client.post(f"/job/{JOB}/outcome", data={"outcome": "interview"})
    assert sql(world, "SELECT next_action FROM applications WHERE id = ?", JOB)[0][0] == f"follow up on {later}"


def test_interview_and_offer_stay_visible_with_their_own_tone(world):
    to_stage(world, JOB, "interview", applied_on="2026-01-10", result="interview on 2026-01-20")
    to_stage(world, OTHER, "offer", applied_on="2026-01-08", result="offer on 2026-01-22")
    client, _ = make_client(world)
    html = client.get("/").text
    applied = html[html.index('id="h-applied"'):]
    assert '<span class="tag ok">Interview</span>' in applied and '<span class="tag ok">Offer</span>' in applied
    assert "archived" not in html


# --- the tracker round trip ----------------------------------------------------------------------------

def test_tracker_round_trip_keeps_applied_follow_up_outcome_and_dismissed_leads(world, tmp_path):
    to_stage(world, JOB, "interview", applied_on="2026-01-10", next_action="follow up on 2026-01-17",
             result="interview on 2026-01-20", notes="Applied 2026-01-10: ref CX-1")
    conn = db.connect(world.db_path)
    ids, _ = lead_world(conn)
    leads.dismiss(conn, ids["low"], today=date(2026, 1, 21))
    out = tmp_path / "export" / "tracker.csv"
    out.parent.mkdir()
    assert tracker.export_csv(conn, out) == 2
    conn.close()
    side = tracker.dismissed_path(out)
    assert side.name == "tracker.dismissed-leads.csv"
    text = side.read_text(encoding="utf-8")
    assert text.splitlines()[0] == '"Key","Company","Title","URL","Dismissed on"'
    assert '"greenhouse:b:9","India"' in text and '"lever:b:4","Delta","Mobile Developer"' in text and "2026-01-21" in text

    fresh = db.connect(tmp_path / "fresh.sqlite3")
    assert tracker.import_csv(fresh, out) == 2
    row = fresh.execute("SELECT stage, applied_on, next_action, result, notes FROM applications WHERE id = ?", (JOB,)).fetchone()
    assert tuple(row) == ("interview", "2026-01-10", "follow up on 2026-01-17", "interview on 2026-01-20",
                          "Applied 2026-01-10: ref CX-1")
    assert {r[0]: r[1] for r in fresh.execute("SELECT key, dismissed_on FROM leads")} == {
        "greenhouse:b:9": "2030-01-02", "lever:b:4": "2026-01-21"}
    assert discover.dismissed(fresh) == {"greenhouse:b:9": "not interested (dashboard), since 2030-01-02",
                                         "lever:b:4": "not interested (dashboard), since 2026-01-21"}
    assert tracker.export_text(fresh) == out.read_bytes().decode("utf-8")  # the same file again
    # an import over a database that has the lead keeps its facts and adds the mark
    conn = db.connect(world.db_path)
    leads.undismiss(conn, ids["low"])
    tracker.import_csv(conn, out)
    assert conn.execute("SELECT fit, dismissed_on FROM leads WHERE rowid = ?", (ids["low"],)).fetchone()[:] \
        == ("low", "2026-01-21")
    # nothing dismissed any more: the file next to the tracker is emptied, not left stale
    with conn:
        conn.execute("UPDATE leads SET dismissed_on = ''")
    tracker.export_csv(conn, out)
    assert side.read_text(encoding="utf-8").strip() == '"Key","Company","Title","URL","Dismissed on"'
    conn.close()


def test_tracker_without_dismissed_leads_writes_no_extra_file(world, tmp_path):
    conn = db.connect(world.db_path)
    out = tmp_path / "t.csv"
    tracker.export_csv(conn, out)
    assert not tracker.dismissed_path(out).exists()
    tracker.dismissed_path(out).write_text('"Key","Company"\r\n"x","y"\r\n', encoding="utf-8")
    with pytest.raises(tracker.TrackerError, match="Unexpected columns"):
        tracker.import_csv(conn, out)
    conn.close()
