"""The rule table for common form fields (`fieldmap.py`), the HTML scanner, and the count of fields per path,
on recorded form fixtures (made-up companies and people)."""
import re
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from gigflow import db, fieldmap, fill, formanswers as fa, formscan
from gigflow.config import SAMPLE_PROFILE
from gigflow.fieldmap import Attrs

PROFILE = yaml.safe_load(SAMPLE_PROFILE.read_text(encoding="utf-8"))
NOW = datetime(2026, 1, 15, 10, 5)
FORMS = Path(__file__).parent / "fixtures" / "forms"


@pytest.mark.parametrize("attrs,kind,expected", [
    (Attrs(autocomplete="given-name"), "text", ("first_name", "autocomplete")),
    (Attrs(autocomplete="section-apply shipping family-name"), "text", ("last_name", "autocomplete")),
    (Attrs(autocomplete="off", name="email"), "text", ("email", "name")),
    (Attrs(automation="legalNameSection_firstName"), "text", ("first_name", "automation")),
    (Attrs(automation="legalNameSection_lastName"), "text", ("last_name", "automation")),
    (Attrs(automation="legalNameSection_middleName"), "text", None),
    (Attrs(automation="addressSection_city"), "text", ("city", "automation")),
    (Attrs(automation="addressSection_addressLine1"), "text", ("address", "automation")),
    (Attrs(automation="addressSection_postalCode"), "text", ("postal_code", "automation")),
    (Attrs(automation="addressSection_countryRegion"), "select", ("province", "automation")),  # Workday's province
    (Attrs(automation="countryDropdown"), "select", ("country", "automation")),
    (Attrs(label="Country/Region"), "select", ("country", "label")),
    (Attrs(automation="phone-device-type"), "select", ("phone_type", "automation")),
    (Attrs(automation="phone-number"), "text", ("phone", "automation")),
    (Attrs(automation="countryPhoneCode"), "select", None),
    (Attrs(name="job_application[first_name]"), "text", ("first_name", "name")),
    (Attrs(name="question_123456", label="Phone"), "text", ("phone", "label")),  # a numbered id says nothing
    (Attrs(aria="LinkedIn profile URL"), "text", ("linkedin", "aria")),
    (Attrs(label="E-mail address"), "text", ("email", "label")),
    (Attrs(label="Confirm your email"), "text", None),
    (Attrs(label="Home address"), "text", ("address", "label")),
    (Attrs(label="State/Province"), "select", ("province", "label")),
    (Attrs(label="Are you authorized to work in the United States?"), "boolean", ("work_authorization", "label")),
    (Attrs(label="Will you require visa sponsorship?"), "select", ("sponsorship", "label")),
    (Attrs(label="How did you hear about this job?"), "select", ("how_heard", "label")),
    (Attrs(label="Pronouns"), "select", ("pronouns", "label")),
    (Attrs(placeholder="Zip / Postal code"), "text", ("postal_code", "placeholder")),
    (Attrs(label="Preferred first name"), "text", None),
    (Attrs(label="Tell us about a project you are proud of, with a link to your portfolio or GitHub"), "long", None),
    (Attrs(label="Which state or country are you applying from"), "text", None),
    (Attrs(label="Company name"), "text", None),
])
def test_classify(attrs, kind, expected):
    assert fieldmap.classify(attrs, kind) == expected


def field(label, kind="text", required=True, options=()):
    return fa.Field(1, label, "", kind, required, tuple(options))


def test_answers_come_from_the_profile_and_follow_the_options():
    ans = lambda key, f: fieldmap.answer(key, "name", f, PROFILE, NOW)  # noqa: E731
    assert ans("first_name", field("x")).answer == "Alex"
    assert ans("full_name", field("x")).answer == "Alex Example"
    assert ans("website", field("x")).answer == "https://github.com/example"
    assert ans("province", field("x", "select", options=("ON", "QC"))).answer == "ON"
    assert ans("country", field("x", "select", options=("Canada", "United States"))).answer == "Canada"
    assert ans("pronouns", field("x", "select")) is None  # nothing in the profile: no answer, never a guess
    sp = ans("sponsorship", field("Visa status", "select", options=("Yes", "No")))
    assert sp.needs.startswith("sponsorship: recognized by its name")
    assert ans("sponsorship", field("Will you require sponsorship to work in Canada?", "boolean")).answer == "No"
    assert ans("how_heard", field("Source", "select", required=False)).answer == ""


def test_scan_html_reads_labels_attributes_groups_and_buttons():
    scan = formscan.scan_html((FORMS / "attrs-form.html").read_text(encoding="utf-8"))
    by_label = {f["label"]: f for f in scan["fields"]}
    assert scan["fields"][0]["label"] == "" and scan["fields"][0]["autocomplete"] == "given-name"
    assert by_label["Surname *"]["name"] == "candidate[lastName]" and by_label["Surname *"]["required"]
    assert by_label["LinkedIn profile URL"]["aria"] == "LinkedIn profile URL"
    assert by_label["Province"]["options"][1]["label"] == "Ontario"
    auth = by_label["Are you legally authorized to work in Canada? *"]
    assert auth["tag"] == "group" and [o["label"] for o in auth["options"]] == ["Yes", "No"]
    assert "token" not in {f["name"] for f in scan["fields"]}
    assert scan["submits"] == ["Submit application"] and scan["blockers"] == []


class HtmlPage(fill.Page):
    """A page made from a saved HTML file: the filler's actions change the values of the scan."""

    def __init__(self, html):
        self.data = formscan.scan_html(html)
        self.calls = []

    def scan(self):
        return self.data

    def _field(self, key):
        for f in self.data["fields"]:
            if f["key"] == key:
                return f, None
            for o in f["options"]:
                if o["key"] == key:
                    return f, o
        raise KeyError(key)

    def fill(self, key, value):
        self.calls.append(("fill", key, value))
        self._field(key)[0]["value"] = value

    def select(self, key, option):
        self.calls.append(("select", key, option))
        self._field(key)[0]["value"] = option

    def check(self, key):
        self.calls.append(("check", key))
        f, o = self._field(key)
        if o is not None:
            for x in f["options"]:
                x["checked"] = x is o
            f["value"] = o["label"]
        else:
            f["value"] = "checked"

    def click(self, key):
        raise AssertionError("no button is clicked on this form")

    def screenshot(self, path):
        pass


@pytest.mark.parametrize("label, extra", [
    ("Reference first name", 'autocomplete="given-name"'),
    ("Email address of your reference", 'autocomplete="email"'),
    ("Manager phone number", 'autocomplete="tel"'),
    ("Phone", 'name="previousSupervisorPhone"'),
    ("Contact email", 'name="employerEmail"'),
    ("First name", 'data-automation-id="reference1_firstName"'),
    ("Email address", 'aria-label="Referee email"'),
    ("Email address", 'autocomplete="section-reference email"'),
])
def test_other_person_is_manual_even_if_an_applicant_answer_is_available(label, extra):
    page = HtmlPage(f'<label for="q">{label}</label><input id="q" {extra} required>')
    q = page.scan()["fields"][0]
    assert fieldmap.classify(Attrs.of(q), "text") is None
    st, _ = fill.profile_answer(q, label, "text", True, [], PROFILE, NOW)
    assert st is None or not st.answer
    plan = {fill._key(k): fill.Planned(k, "text", "applicant", "approved") for k in ("Email address", label)}
    result = fill.fill_form(page, plan, PROFILE, NOW, fill.Review2("x", "", "test", "", False, ""))
    assert not page.calls and result.fields[0].status == "stopped"


def test_reference_legend_disambiguates_identically_labelled_fields():
    page = HtmlPage('<label>Email<input autocomplete="email"></label><fieldset><legend>References</legend>'
                    '<label>Email<input autocomplete="email"></label></fieldset>')
    result = fill.fill_form(page, {}, PROFILE, NOW, fill.Review2("x", "", "test", "", False, ""))
    assert [f.status for f in result.fields] == ["filled", "stopped"]
    assert len(page.calls) == 1


def test_retry_never_reuses_a_value_after_the_field_owner_changes():
    page = HtmlPage('<label for="q">Phone</label><input id="q" autocomplete="tel">')

    def rerender(key, value):
        page.calls.append(key)
        page.data["fields"][0]["section"] = "Supervisor"
        raise RuntimeError("field was replaced")

    page.fill = rerender
    result = fill.fill_form(page, {}, PROFILE, NOW, fill.Review2("x", "", "test", "", False, ""))
    assert len(page.calls) == 1 and result.fields[0].status == "stopped"


def test_linkedin_beats_generic_url_and_answers_require_exact_labels():
    st, _ = fill.profile_answer({"autocomplete": "url"}, "LinkedIn URL", "text", True, [], PROFILE, NOW)
    assert st.answer == "https://www.linkedin.com/in/example"
    plan = {"email address": fill.Planned("Email address", "text", "applicant", "approved")}
    assert fill._match("Email address of your reference", plan) is None
    assert fill._match("Email address for another person", plan) is None


def test_fill_a_recorded_form_by_attributes_and_count_the_paths():
    page = HtmlPage((FORMS / "attrs-form.html").read_text(encoding="utf-8"))
    review = fill.fill_form(page, {}, PROFILE, NOW, fill.Review2("x", "", "greenhouse", "", True, ""))
    got = {f.label: (f.status, f.actual, f.source) for f in review.fields}
    first, phone = review.fields[0], review.fields[3]  # two fields without a label
    assert (first.status, first.actual, first.source) == ("filled", "Alex", "rules")  # autocomplete="given-name"
    assert (phone.status, phone.actual, phone.source) == ("filled", "+1 555 010 0199", "rules")  # placeholder
    assert got["Surname"] == ("filled", "Example", "standing")
    assert got["E-mail address"][:2] == ("filled", "alex@example.com")
    assert got["LinkedIn profile URL"] == ("filled", "https://www.linkedin.com/in/example", "standing")
    assert got["Your site"] == ("filled", "https://github.com/example", "rules")  # name="personalWebsite"
    assert got["Address line 1"] == ("filled", "1 Example Street", "rules")
    assert got["Address line 2"][0] == "left"
    assert got["Town / City"] == ("filled", "Springfield", "rules")  # name="city"
    assert got["Province"][:2] == ("filled", "Ontario")
    assert got["Where you live"] == ("filled", "Canada", "rules")  # autocomplete="country-name"
    assert got["Postal code"][:2] == ("filled", "A1A 1A1")
    assert got["Pronouns"][0] == "left"  # the profile has none: never a guess
    assert got["Are you legally authorized to work in Canada?"][:2] == ("filled", "Yes")
    assert got["Will you now or in the future require sponsorship to work in Canada?"][:2] == ("filled", "No")
    assert got["How did you hear about us?"][0] == "stopped"  # required: he says where he found the post
    assert got["Why Fernhill? Include a link to your portfolio if you have one."][0] == "left"
    assert got["Preferred first name"] == ("filled", "Alex", "standing")
    assert got["Extension"][0] == "left"
    assert review.paths == {"rules": 6, "standing": 9}
    assert review.paths_text().startswith("15 filled (9 by standing answers (label rules), 6 by the rule table")
    assert not any(c[0] == "click" for c in page.calls)


def test_answers_use_the_rule_table_before_the_model():
    form = fa.Form("Example", "", "", (
        field("Forename"), field("Postcode / ZIP"), field("Mobile number"), field("Town"),
        field("Why do you want to join us?", "long"),
    ))
    rows, todo, _ = fa.resolve(form, db.connect(":memory:"), PROFILE, NOW, use_bank=False)
    got = {r.field.label: (r.source, r.answer) for r in rows}
    assert got["Forename"] == ("rules", "Alex") and got["Postcode / ZIP"] == ("rules", "A1A 1A1")
    assert got["Mobile number"][1] == "+1 555 010 0199" and got["Town"][0] in ("standing", "rules")
    assert [f.label for f, _ in todo] == ["Why do you want to join us?"]  # only this one goes to the model
    counts = fa.path_counts(rows)
    assert counts["rules"] >= 2 and counts["standing"] + counts["rules"] == 4
    assert re.search(r"Answered without the model: 4 .*drafted by the model: 0", fa.paths_line(rows))
