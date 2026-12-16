"""iCIMS and BambooHR: posting and form readers, with made-up pages (no network)."""

import json
from datetime import datetime

import pytest
import yaml

from job_agent import formanswers as fa
from job_agent import formsites, intake
from job_agent.config import SAMPLE_PROFILE

PROFILE = yaml.safe_load(SAMPLE_PROFILE.read_text(encoding="utf-8"))
NOW = datetime(2026, 1, 15, 10, 5)
ICIMS = "https://careers-example.icims.com/jobs/1234/mobile-engineer/job"
BAMBOO = "https://exampleco.bamboohr.com/careers/77"

LD = {
    "@context": "http://schema.org", "@type": "JobPosting", "title": "Mobile Engineer",
    "hiringOrganization": {"@type": "Organization", "name": "Example Co Inc."},
    "jobLocationType": "TELECOMMUTE",
    "jobLocation": [{"address": {"addressLocality": "Springfield", "addressRegion": "ON", "addressCountry": "CA",
                                 "streetAddress": "UNAVAILABLE"}}],
    "description": "<p>About us</p><ul><li>Build Android apps in Kotlin.</li><li>Ship weekly.</li></ul>",
}
FRAME = f'<html><head><script type="application/ld+json">{json.dumps(LD)}</script></head><body>x</body></html>'

DETAIL = {"result": {
    "jobOpening": {"jobOpeningName": "Android Developer ", "location": {"city": "Springfield", "state": "Ontario",
                                                                        "addressCountry": "Canada"},
                   "description": "<p>Build <b>Kotlin</b> apps.</p>", "compensation": "$1 - $2",
                   "departmentLabel": "Software", "employmentStatusLabel": "Full-Time", "locationType": "2"},
    "formFields": {
        "firstName": {"isRequired": True, "label": "First Name"},
        "lastName": {"isRequired": True, "label": "Last Name"},
        "email": {"isRequired": True, "label": "Email"},
        "phone": {"isRequired": True, "label": "Phone"},
        "streetAddress": {"isRequired": True, "label": "Address"},
        "city": {"isRequired": True, "label": "City"},
        "state": {"isRequired": True, "label": "State", "options": [{"id": "1", "text": "AB"}, {"id": "2", "text": "ON"}]},
        "zip": {"isRequired": True, "label": "ZIP"},
        "countryId": {"isRequired": True, "label": "Country",
                      "options": [{"id": "1", "text": "United States"}, {"id": "2", "text": "Canada"}]},
        "linkedinUrl": {"isRequired": False, "label": "LinkedIn URL"},
        "dateAvailable": {"isRequired": False, "label": "Date Available"},
        "desiredPay": {"isRequired": False, "label": "Desired Pay"},
        "websiteUrl": {"isRequired": False, "label": "Website, Blog or Portfolio"},
        "resumeFileId": {"isRequired": True, "label": "Resume"},
        "customQuestions": [{"question": "Why this role?", "type": "textarea", "isRequired": True}],
        "genderId": [], "ethnicityId": [{"id": "1", "text": "x"}],
    },
}}


def fetcher(pages):
    calls = []

    def fetch(url):
        calls.append(url)
        if url not in pages:
            raise intake.PageRefused(url, 405, "Method Not Allowed")
        return url, pages[url]

    fetch.calls = calls
    return fetch


def test_board_of_and_the_frame_address():
    assert formsites.board_of(ICIMS) == "icims" and formsites.board_of(BAMBOO) == "bamboohr"
    assert formsites.board_of("https://jobs.example.com/1") == ""
    assert formsites.icims_frame_url(ICIMS) == ICIMS + "?in_iframe=1"
    assert formsites.icims_frame_url("https://careers-example.icims.com/jobs/1234/mobile-engineer/login") == \
        "https://careers-example.icims.com/jobs/1234/mobile-engineer/job?in_iframe=1"


def test_icims_posting_from_the_structured_data_of_the_frame():
    fetch = fetcher({ICIMS + "?in_iframe=1": FRAME})
    p = formsites.read_icims(ICIMS, fetch)
    assert (p.company, p.title) == ("Example Co", "Mobile Engineer")
    assert p.location == "Springfield, ON, CA; Remote" and "- Build Android apps in Kotlin." in p.text
    assert p.page == FRAME and fetch.calls == [ICIMS + "?in_iframe=1"]


def test_icims_refusal_is_respected_by_intake(monkeypatch):
    fetch = fetcher({})
    monkeypatch.setattr(intake, "fetch_page", fetch)
    posting, notes = intake.read_posting(ICIMS)
    assert posting.refused and "HTTP 405" in notes[0] and fetch.calls == [ICIMS + "?in_iframe=1"]  # nothing else tried


def test_intake_reads_icims_and_bamboohr(monkeypatch):
    monkeypatch.setattr(intake, "fetch_page", fetcher({ICIMS + "?in_iframe=1": FRAME,
                                                       BAMBOO + "/detail": json.dumps(DETAIL)}))
    posting, _ = intake.read_posting(ICIMS)
    assert posting.title == "Mobile Engineer" and "Ship weekly." in posting.text
    posting, _ = intake.read_posting(BAMBOO)
    assert (posting.company, posting.title, posting.location) == ("Exampleco", "Android Developer",
                                                                  "Springfield, Ontario, Canada")
    assert "Build Kotlin apps." in posting.text and "Compensation: $1 - $2" in posting.text


def test_icims_form_is_a_todo_with_the_board_and_its_limits(tmp_path):
    code, text = formsites.read_form(ICIMS)
    assert code == 2 and "sign-in" in text and "700 characters" in text
    form, messages = fa.load_form(tmp_path, tmp_path, ICIMS, "", NOW, fa.board_runner(tmp_path))
    assert form.board == "iCIMS" and form.todo and not form.fields and "TODO" in messages[0]


def test_bamboohr_form_fields_and_standing_answers(tmp_path):
    fetch = fetcher({BAMBOO + "/detail": json.dumps(DETAIL)})
    code, text = formsites.bamboohr_form(BAMBOO, fetch)
    assert code == 0 and text.startswith("Board: BambooHR. Post: Android Developer | Springfield")
    form = fa.parse_form_text(text)
    kinds = {f.label: (f.kind, f.required, f.options) for f in form.fields}
    assert kinds["Resume"] == ("file", True, ()) and kinds["State"] == ("select", True, ("AB", "ON"))
    assert kinds["Date Available"][0] == "date" and kinds["Why this role?"] == ("long", True, ())
    assert form.fields[-1].kind == "group"  # the voluntary questions
    got = {f.label: fa.standing_answer(f, PROFILE, NOW) for f in form.fields}
    assert got["First Name"].answer == "Alex" and got["Email"].answer == "alex@example.com"
    assert got["Address"].answer == "1 Example Street" and got["City"].answer == "Springfield"
    assert got["ZIP"].answer == "A1A 1A1" and got["State"].answer == "ON" and got["Country"].answer == "Canada"
    assert got["Website, Blog or Portfolio"].answer == "https://github.com/example"
    assert got["Desired Pay"].answer == "" and got["Date Available"].answer == "2026-01-15"
    assert got["Why this role?"] is None  # goes to the model


def test_bamboohr_read_error_is_exit_1():
    code, text = formsites.bamboohr_form(BAMBOO, fetcher({BAMBOO + "/detail": "<html>not json</html>"}))
    assert code == 1 and "not JSON" in text


@pytest.mark.parametrize("page", ["<html></html>", '<script type="application/ld+json">{bad</script>'])
def test_icims_page_without_structured_data_is_an_intake_error(page):
    with pytest.raises(intake.IntakeError, match="no structured posting data"):
        formsites.read_icims(ICIMS, fetcher({ICIMS + "?in_iframe=1": page}))
