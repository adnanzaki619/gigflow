"""The form filler: board links, the plan, the guards, and (when Playwright and Chrome are here) a made-up form."""

import json
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from gigflow import db, fill
from gigflow.config import SAMPLE_PROFILE

PROFILE = yaml.safe_load(SAMPLE_PROFILE.read_text(encoding="utf-8"))
NOW = datetime(2026, 1, 15, 10, 5)
FIXTURE = Path(__file__).parent / "fixtures" / "forms" / "board-like.html"
APP_ID = "2026-01-15-example-co-mobile-engineer"


@pytest.mark.parametrize("url,hint,expected", [
    ("https://jobs.ashbyhq.com/example/0f8a1b2c-0000-4000-8000-000000000001", "",
     ("ashby", "https://jobs.ashbyhq.com/example/0f8a1b2c-0000-4000-8000-000000000001/application")),
    ("https://job-boards.greenhouse.io/example/jobs/123", "",
     ("greenhouse", "https://job-boards.greenhouse.io/embed/job_app?for=example&token=123")),
    ("https://job-boards.greenhouse.io/embed/job_app?for=example&token=55", "",
     ("greenhouse", "https://job-boards.greenhouse.io/embed/job_app?for=example&token=55")),
    ("https://www.example.com/careers/roles/77?gh_jid=77", "Greenhouse (example)",
     ("greenhouse", "https://job-boards.greenhouse.io/embed/job_app?for=example&token=77")),
])
def test_form_target(url, hint, expected):
    assert fill.form_target(url, hint) == expected


def test_other_boards_are_refused():
    for url in ("https://careers-x.icims.com/jobs/1/a/job", "https://www.example.com/careers/roles/77?gh_jid=77"):
        with pytest.raises(fill.FillError, match="Greenhouse, Ashby and Workday"):
            fill.form_target(url)


@pytest.mark.parametrize("type_,text,role", [("submit", "", ""), ("button", "Submit application", ""),
                                             ("button", "Apply now", ""), ("", "Send", "")])
def test_the_click_guard_refuses_submit(type_, text, role):
    with pytest.raises(fill.FillError, match="his click"):
        fill.refuse_submit(type_, text, role)


def test_the_click_guard_lets_options_and_yes_no_through():
    fill.refuse_submit("button", "Yes")
    fill.refuse_submit("button", "No")
    fill.refuse_submit("", "Submit a ticket", "option")


def test_plan_from_approved_answers():
    answers = {"approved": True, "fields": [
        {"n": 1, "field": "First Name", "kind": "text", "answer": "Alex", "needs_person": ""},
        {"n": 2, "field": "Resume/CV", "kind": "file", "answer": "C:\\jobs\\x\\Alex-Resume.pdf", "needs_person": ""},
        {"n": 3, "field": "Salary?", "kind": "text", "answer": "", "needs_person": "he decides"},
        {"n": 4, "field": "Why us?", "kind": "long", "answer": "Because.", "needs_person": "", "limit": 300},
    ]}
    plan = fill.plan_from_answers(answers, "C:\\final.pdf")
    assert plan["first name"].value == "Alex" and not plan["first name"].stop
    assert plan["resume cv"].stop.startswith("file picker") and plan["resume cv"].value == "C:\\final.pdf"
    assert plan["salary"].stop == "needs him: he decides" and plan["why us"].limit == 300
    assert fill._match("Why us?*", plan).label == "Why us?"


class FakePage(fill.Page):
    def __init__(self, fields, blockers=()):
        self.fields, self.blockers, self.calls = fields, list(blockers), []

    def scan(self):
        return {"fields": self.fields, "blockers": self.blockers, "submits": ["Submit"]}

    def fill(self, key, value):
        self.calls.append(("fill", key, value))
        next(f for f in self.fields if f["key"] == key)["value"] = value

    def screenshot(self, path):
        pass


def text_field(key, label, required=True, maxlength=0):
    return {"key": key, "label": label, "type": "text", "tag": "input", "required": required, "options": [],
            "value": "", "maxlength": maxlength}


def test_a_sign_in_wall_or_a_visible_captcha_stops_before_anything_is_filled():
    page = FakePage([text_field("k1", "First Name")], blockers=[("password", "a password field")])
    review = fill.fill_form(page, {}, PROFILE, NOW, fill.Review2("x", "", "greenhouse", "", False, ""))
    assert page.calls == [] and review.stops[0]["kind"] == "password"


def test_a_text_over_the_limit_of_the_field_is_left_to_him():
    page = FakePage([text_field("k1", "Why us?", maxlength=10), text_field("k2", "First Name")])
    plan = {"why us": fill.Planned("Why us?", "long", "Because of the product.", "approved")}
    review = fill.fill_form(page, plan, PROFILE, NOW, fill.Review2("x", "", "greenhouse", "", False, ""))
    assert page.calls == [("fill", "k2", "Alex")]
    assert review.fields[0].status == "stopped" and "the field takes 10" in review.fields[0].why
    assert review.fields[1].status == "filled" and review.fields[1].actual == "Alex"


def test_prepare_plan_needs_the_approved_pdf_unless_dry_run(tmp_path):
    folder = tmp_path / APP_ID
    folder.mkdir()
    (folder / "posting.md").write_text("- URL: https://job-boards.greenhouse.io/example/jobs/123\n", encoding="utf-8")
    (folder / "form.json").write_text(json.dumps({"board": "Greenhouse (example)", "form_page": "", "fields": [
        {"n": 1, "label": "First Name", "kind": "text", "required": True},
        {"n": 2, "label": "Why us?", "kind": "long", "required": True}]}), encoding="utf-8")
    conn = db.connect(":memory:")
    conn.execute("INSERT INTO postings (id, company, title) VALUES (?, 'Example Co', 'Engineer')", (APP_ID,))
    conn.execute("INSERT INTO applications (id, posting_id, stage) VALUES (?, ?, 'proposal sent')", (APP_ID, APP_ID))
    with pytest.raises(fill.FillError, match="only after the PDF is approved"):
        fill.prepare_plan(conn, folder, APP_ID, PROFILE, NOW, dry_run=False)
    board, url, pdf, plan = fill.prepare_plan(conn, folder, APP_ID, PROFILE, NOW, dry_run=True)
    assert (board, url) == ("greenhouse", "https://job-boards.greenhouse.io/embed/job_app?for=example&token=123")
    assert plan["first name"].value == "Alex" and plan["first name"].source == "standing"
    assert plan["why us"].value == "" and "drafts are not approved" in plan["why us"].stop
    conn.execute("UPDATE applications SET stage = 'pdf approved'")
    (folder / "answers.json").write_text(json.dumps({"approved": False, "fields": []}), encoding="utf-8")
    with pytest.raises(fill.FillError, match="not approved"):
        fill.prepare_plan(conn, folder, APP_ID, PROFILE, NOW, dry_run=False)


# --- a made-up form in the installed Chrome (skipped where Playwright or Chrome is missing, as in CI) ------------

@pytest.fixture(scope="module")
def chrome_page():
    sync_api = pytest.importorskip("playwright.sync_api", exc_type=ImportError)
    try:
        pw = sync_api.sync_playwright().start()
        browser = pw.chromium.launch(channel="chrome", headless=True)
    except Exception as e:  # noqa: BLE001 - no Chrome here
        pytest.skip(f"Chrome is not available: {e}")
    page = browser.new_page()
    yield page
    browser.close()
    pw.stop()


def test_fill_a_made_up_form_in_chrome_and_never_submit(chrome_page):
    chrome_page.goto(FIXTURE.resolve().as_uri())
    plan = {"why do you want to work here": fill.Planned("Why do you want to work here?", "long", "I like the team.",
                                                         "approved")}
    review = fill.fill_form(fill.PlaywrightPage(chrome_page), plan, PROFILE, NOW,
                            fill.Review2("x", "", "greenhouse", "", False, "C:\\final.pdf"))
    got = {f.label: (f.status, f.actual) for f in review.fields}
    assert got["First Name"] == ("filled", "Alex") and got["Email"] == ("filled", "alex@example.com")
    assert got["Will you now or in the future require sponsorship to work in Canada?"] == ("filled", "No")
    assert got["Country"] == ("filled", "Canada") and got["Are you legally authorized to work in Canada?"] == ("filled", "Yes")
    assert got["Are you open to working on site?"] == ("filled", "Yes")
    assert "Yes" not in got and "No" not in got  # option labels are never questions
    assert got["Do you live in the country you currently reside in, legally authorized to work there?"] == ("filled", "Yes")
    assert got["Why do you want to work here?"] == ("filled", "I like the team.")
    assert got["Resume/CV"][0] == "stopped" and got["Favourite pizza topping"][0] == "stopped"
    kinds = {s["kind"] for s in review.stops}
    assert kinds == {"captcha", "file", "unknown", "consent"} and review.consent == ["I agree to the privacy policy"]
    assert review.submit == "Submit application"
    assert chrome_page.evaluate("document.body.dataset.sent || 'no'") == "no"
    assert chrome_page.evaluate("document.getElementById('consent').checked") is False
    with pytest.raises(fill.FillError, match="his click"):
        page = fill.PlaywrightPage(chrome_page)
        key = chrome_page.evaluate("(() => { const b = document.querySelector('button[type=submit]'); b.dataset.jaKey = 'sub'; return 'sub'; })()")
        page.click(key)
    assert chrome_page.evaluate("document.body.dataset.sent || 'no'") == "no"


def test_run_fill_writes_review2_and_an_event(tmp_path):
    from contextlib import contextmanager

    folder = tmp_path / "jobs" / APP_ID
    folder.mkdir(parents=True)
    (folder / "posting.md").write_text("- URL: https://jobs.ashbyhq.com/example/0f8a1b2c-0000-4000-8000-000000000001\n",
                                       encoding="utf-8")
    (folder / "form.json").write_text(json.dumps({"board": "Ashby", "fields": [
        {"n": 1, "label": "First Name", "kind": "text", "required": True}]}), encoding="utf-8")
    conn = db.connect(":memory:")
    conn.execute("INSERT INTO postings (id, company, title) VALUES (?, 'Example Co', 'Engineer')", (APP_ID,))
    conn.execute("INSERT INTO applications (id, posting_id, stage) VALUES (?, ?, 'withdrawn')", (APP_ID, APP_ID))
    page = FakePage([text_field("k1", "First Name")])
    opened = []

    @contextmanager
    def open_page(data_dir, url, **kw):
        opened.append((url, kw["keep_open"]))
        yield page

    data = tmp_path / "data"
    review, path = fill.run_fill(conn, data, folder, APP_ID, PROFILE, dry_run=True, keep_open=False, now=NOW,
                                 open_page=open_page, log=lambda line: None)
    assert opened == [("https://jobs.ashbyhq.com/example/0f8a1b2c-0000-4000-8000-000000000001/application", False)]
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert path == data / "review2" / APP_ID / "review2.json" and saved["dry_run"] is True
    assert saved["fields"][0]["status"] == "filled" and saved["screenshots"][0].endswith("page-1.png")
    assert conn.execute("SELECT detail FROM events WHERE kind = 'review2'").fetchone()[0].startswith("dry run; 1 filled")
