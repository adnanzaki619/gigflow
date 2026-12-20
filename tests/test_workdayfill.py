"""The Workday form filler on recorded, made-up pages (tests/fixtures/forms/workday/): step by step up to the review
page, never Submit, a stop at a sign-in or account wall. A live tenant needs an account: not tested here."""
import json
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from gigflow import db, fill, formscan, workdayfill
from gigflow.config import SAMPLE_PROFILE

PROFILE = yaml.safe_load(SAMPLE_PROFILE.read_text(encoding="utf-8"))
NOW = datetime(2026, 1, 15, 10, 5)
PAGES = Path(__file__).parent / "fixtures" / "forms" / "workday"
STEPS = ["step1-my-information", "step2-my-experience", "step3-application-questions", "step4-voluntary-disclosures",
         "review"]
JOB = "https://northwind.wd3.myworkdayjobs.com/en-US/NorthwindCareers/job/Ottawa/Android-Developer_R300101"
APP_ID = "2026-01-15-northwind-outfitters-android-developer"


def page_text(name, optional_terms=False):
    text = (PAGES / f"{name}.html").read_text(encoding="utf-8")
    if optional_terms:
        text = text.replace('id="terms" required', 'id="terms"').replace("terms and conditions*", "terms and conditions")
    return text


class WorkdayPage(fill.Page):
    """Recorded pages in order; the filler's actions change the scan; next_step moves on like Workday does (not when
    a required field is still empty)."""

    def __init__(self, names, optional_terms=False):
        self.pages = [formscan.scan_html(page_text(n, optional_terms)) for n in names]
        self.at, self.calls = 0, []

    def scan(self):
        return self.pages[self.at]

    def _find(self, key):
        for f in self.scan()["fields"]:
            if f["key"] == key:
                return f, None
            for o in f["options"]:
                if o["key"] == key:
                    return f, o
        raise KeyError(key)

    def fill(self, key, value):
        self.calls.append(("fill", key, value))
        self._find(key)[0]["value"] = value

    def select(self, key, option):
        self.calls.append(("select", key, option))
        self._find(key)[0]["value"] = option

    def check(self, key):
        self.calls.append(("check", key))
        f, o = self._find(key)
        if o is None:
            f["value"] = "checked"
        else:
            f["value"] = o["label"]

    def click(self, key):
        raise AssertionError("no plain click on these pages")

    def combobox_options(self, key, typed):
        return list(self._find(key)[0]["popup"])

    def combobox_choose(self, key, option):
        self.calls.append(("choose", key, option))
        self._find(key)[0]["value"] = option

    def next_step(self, key):
        button = next(b for b in self.scan()["buttons"] if b["key"] == key)
        workdayfill.check_next(button["text"], button["type"])  # the same guard as the real page
        self.calls.append(("next", self.scan()["step"]))
        empty = [f for f in self.scan()["fields"] if f["required"] and not f["value"] and f["type"] != "file"]
        if not empty:
            self.at += 1

    def screenshot(self, path):
        pass


APPROVED = {
    "have you previously worked for northwind outfitters":
        fill.Planned("Have you previously worked for Northwind Outfitters?", "select", "No", "approved"),
    "how did you hear about us": fill.Planned("How Did You Hear About Us?", "select", "Company Website", "approved"),
}


def review(dry_run=False):
    return fill.Review2(APP_ID, "", "workday", workdayfill.apply_url(JOB), dry_run, "C:\\final.pdf")


def test_apply_url_and_form_target():
    assert workdayfill.apply_url(JOB) == JOB + "/apply/applyManually"
    assert workdayfill.apply_url(JOB + "/apply/autofillWithResume") == JOB + "/apply/applyManually"
    assert fill.form_target(JOB) == ("workday", JOB + "/apply/applyManually")
    for bad in ("http://northwind.wd3.myworkdayjobs.com/x/job/y", "https://northwind.wd3.myworkdayjobs.com/NorthwindCareers",
                "https://example.com/job/1"):
        with pytest.raises(fill.FillError):
            workdayfill.apply_url(bad)


@pytest.mark.parametrize("text,type_", [("Submit", "button"), ("Apply", "button"), ("Save and Continue", "submit"),
                                        ("Back", "button"), ("Add", "button")])
def test_only_the_next_button_is_clicked(text, type_):
    with pytest.raises(fill.FillError):
        workdayfill.check_next(text, type_)
    workdayfill.check_next("Save and Continue", "button")
    workdayfill.check_next("Next")


def test_a_sign_in_or_account_page_stops_before_anything_is_typed():
    page = WorkdayPage(["signin"])
    r = workdayfill.fill_workday(page, APPROVED, PROFILE, NOW, review())
    assert page.calls == [] and r.fields == []
    assert [s["kind"] for s in r.stops] == ["account"] and "never creates an account" in r.stops[0]["why"]
    assert r.steps == [{"step": "Create Account", "filled": 0, "stops": 0, "outcome": "sign-in"}]


def test_steps_are_filled_until_the_consent_box_he_ticks_himself():
    page = WorkdayPage(STEPS)
    r = workdayfill.fill_workday(page, APPROVED, PROFILE, NOW, review())
    assert [(s["step"], s["outcome"]) for s in r.steps] == [
        ("My Information", "next"), ("My Experience", "next"), ("Application Questions", "next"),
        ("Voluntary Disclosures", "stopped")]
    got = {f.label: (f.status, f.actual, f.source) for f in r.fields}
    assert got["How Did You Hear About Us?"] == ("filled", "Company Website", "approved")
    assert got["Have you previously worked for Northwind Outfitters?"] == ("filled", "No", "approved")
    assert got["Given Name(s)"] == ("filled", "Alex", "rules")  # data-automation-id legalNameSection_firstName
    assert got["Family Name"] == ("filled", "Example", "standing")
    assert got["Province or Territory"] == ("filled", "Ontario", "rules")  # automation id addressSection_countryRegion
    assert got["Phone Device Type"] == ("filled", "Mobile", "rules")
    assert got["Phone Number"][:2] == ("filled", "+1 555 010 0199")
    assert got["Resume/CV"][0] == "stopped"  # optional here: noted, the step still moves on
    assert got["LinkedIn"][:2] == ("filled", "https://www.linkedin.com/in/example")
    assert got["Are you legally authorized to work in Canada?"][:2] == ("filled", "Yes")
    assert got["Will you now or in the future require sponsorship to work in Canada?"][:2] == ("filled", "No")
    assert got["Gender"][0] == "stopped"  # 'ask' in the profile: his answer
    assert got["I have read and consent to the terms and conditions"][0] == "stopped"
    assert page.at == 3 and ("next", "Voluntary Disclosures") not in page.calls
    assert r.stops[-1]["kind"] == "step" and "terms and conditions" in r.stops[-1]["why"]
    assert r.paths["approved"] == 2 and r.paths["rules"] >= 2 and sum(r.paths.values()) >= 13


def test_the_filler_stops_on_the_review_page_and_never_submits():
    page = WorkdayPage(STEPS, optional_terms=True)
    r = workdayfill.fill_workday(page, APPROVED, PROFILE, NOW, review())
    assert r.steps[-1] == {"step": "Review", "filled": 0, "stops": 0, "outcome": "review"}
    assert r.stops[-1]["kind"] == "review" and "Submit is your click" in r.stops[-1]["why"]
    assert [c for c in page.calls if c[0] == "next"] == [("next", "My Information"), ("next", "My Experience"),
                                                          ("next", "Application Questions"), ("next", "Voluntary Disclosures")]
    assert page.at == 4  # on the review page, its Submit untouched


@pytest.mark.parametrize("answers", [{}, APPROVED])
def test_workday_dry_run_never_writes_or_advances(answers):
    page = WorkdayPage(STEPS, optional_terms=True)
    with pytest.raises(fill.FillError, match="Workday dry runs"):
        workdayfill.fill_workday(page, answers, PROFILE, NOW, review(dry_run=True))
    assert page.calls == [] and page.at == 0


def test_a_step_that_does_not_move_on_is_reported():
    page = WorkdayPage(STEPS)
    page.next_step = lambda key: page.calls.append(("next", "stuck"))  # Workday keeps the page: an error shown
    r = workdayfill.fill_workday(page, APPROVED, PROFILE, NOW, review())
    assert r.steps[0]["outcome"] == "stopped" and "did not move on" in r.stops[-1]["why"]


def test_prepare_plan_and_run_fill_for_workday(tmp_path):
    from contextlib import contextmanager

    folder = tmp_path / "jobs" / APP_ID
    folder.mkdir(parents=True)
    (folder / "posting.md").write_text(f"- URL: {JOB}\n", encoding="utf-8")
    conn = db.connect(":memory:")
    conn.execute("INSERT INTO postings (id, company, title) VALUES (?, 'Northwind Outfitters', 'Android Developer')", (APP_ID,))
    conn.execute("INSERT INTO applications (id, posting_id, stage) VALUES (?, ?, 'proposal sent')", (APP_ID, APP_ID))
    with pytest.raises(fill.FillError, match="only after the PDF is approved"):
        fill.prepare_plan(conn, folder, APP_ID, PROFILE, NOW, dry_run=False)
    with pytest.raises(fill.FillError, match="Workday dry runs"):
        fill.run_fill(conn, tmp_path / "data", folder, APP_ID, PROFILE, dry_run=True, now=NOW,
                      open_page=lambda *a, **kw: pytest.fail("must not open a browser"))
    assert not (tmp_path / "data").exists()
    conn.execute("UPDATE applications SET stage = ?", (fill.READY_STAGE,))
    (folder / "answers.json").write_text('{"approved": true}', encoding="utf-8")
    (folder / "final.pdf").touch()
    board, url, _, plan = fill.prepare_plan(conn, folder, APP_ID, PROFILE, NOW, dry_run=False)
    assert (board, url, plan) == ("workday", JOB + "/apply/applyManually", {})
    page = WorkdayPage(["signin"])

    @contextmanager
    def open_page(data_dir, url, **kw):
        yield page

    lines = []
    r, path = fill.run_fill(conn, tmp_path / "data", folder, APP_ID, PROFILE, dry_run=False, keep_open=False, now=NOW,
                            open_page=open_page, log=lines.append)
    saved = json.loads(path.read_text(encoding="utf-8"))
    assert saved["board"] == "workday" and saved["steps"][0]["outcome"] == "sign-in"
    assert saved["screenshots"][0].endswith("page-1.png") and any("never clicks it" in x for x in lines)


# --- the same pages in the installed Chrome (skipped where Playwright or Chrome is missing, as in CI) --------------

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


def test_a_step_in_chrome_fills_listbox_buttons_and_clicks_only_save_and_continue(chrome_page):
    chrome_page.goto((PAGES / "step3-application-questions.html").resolve().as_uri())
    page = fill.PlaywrightPage(chrome_page)
    r = workdayfill.fill_workday(page, {}, PROFILE, NOW, review())
    got = {f.label: (f.status, f.actual) for f in r.fields}
    assert got["Are you legally authorized to work in Canada?"] == ("filled", "Yes")
    assert got["Will you now or in the future require sponsorship to work in Canada?"] == ("filled", "No")
    assert chrome_page.evaluate("document.body.dataset.clicked") == "Save and Continue"
    assert r.steps[0]["outcome"] == "stopped" and "did not move on" in r.stops[-1]["why"]  # a saved page stays put


def test_the_review_page_in_chrome_is_left_for_his_submit(chrome_page):
    chrome_page.goto((PAGES / "review.html").resolve().as_uri())
    r = workdayfill.fill_workday(fill.PlaywrightPage(chrome_page), {}, PROFILE, NOW, review())
    assert r.steps == [{"step": "Review", "filled": 0, "stops": 0, "outcome": "review"}]
    assert chrome_page.evaluate("document.body.dataset.clicked || 'none'") == "none"
    key = chrome_page.evaluate("(() => { const b = document.querySelector('[data-automation-id=pageFooterNextButton]');"
                               " b.dataset.jaKey = 'sub'; return 'sub'; })()")
    with pytest.raises(fill.FillError, match="his click"):
        fill.PlaywrightPage(chrome_page).next_step(key)
    assert chrome_page.evaluate("document.body.dataset.clicked || 'none'") == "none"
