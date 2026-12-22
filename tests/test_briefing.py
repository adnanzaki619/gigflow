"""The daily briefing: its sentences, its numbers against the queue, the two texts, the length limit, new matches."""

from datetime import date
from itertools import product

import pytest

from gigflow import briefing, db
from gigflow.briefing import Facts
from gigflow.web import data, leads

from test_leads_applied import add_lead

TODAY = date(2030, 1, 10)
LISTS = ("overdue", "due", "forms", "pdfs", "packages", "ineligible", "texts", "other", "interviews", "high", "medium")
A, B, C, D, E = "Alpha", "Bravo", "Charlie", "Delta", "Echo"


def job(company="Alpha", title="Android Developer", stage="proposal sent", group="needs", **kw):
    return {"company": company, "title": title, "stage": stage, "group": group, "next_action": "", "needs_text": False,
            "needs_review": stage == "proposal sent", "label": "", **kw}


# --- the sentences ----------------------------------------------------------------------------------

def test_nothing_to_do_is_friendly():
    assert briefing.spoken(Facts()) == \
        "Here is your job search briefing. Nothing needs you right now. Enjoy the rest of your day."
    assert briefing.written(Facts()) == ["Nothing needs you right now."]


def test_most_urgent_first_and_empty_sections_left_out():
    facts = Facts(overdue=[A], pdfs=[B], packages=[C, D], interviews=[E], high=[A, B], medium=[C])
    assert briefing.spoken(facts) == (
        "Here is your job search briefing. Four jobs need you. One follow-up is overdue. "
        "One final PDF is waiting for your check. Two application packages are waiting for your review. "
        "One application is in the interview stage. "
        "The latest job search found three new matches, two high fit and one medium fit. "
        "A good place to start is the overdue follow-up.")


@pytest.mark.parametrize("name, one, two", [
    ("overdue", "One follow-up is overdue.", "Two follow-ups are overdue."),
    ("due", "One follow-up is due today.", "Two follow-ups are due today."),
    ("forms", "One filled form is waiting for your check.", "Two filled forms are waiting for your check."),
    ("pdfs", "One final PDF is waiting for your check.", "Two final PDFs are waiting for your check."),
    ("packages", "One application package is waiting for your review.",
     "Two application packages are waiting for your review."),
    ("ineligible", "One job looks not eligible, so you can skip it.", "Two jobs look not eligible, so you can skip them."),
    ("texts", "One job still needs its posting text.", "Two jobs still need their posting text."),
    ("other", "One other job needs a look.", "Two other jobs need a look."),
    ("interviews", "One application is in the interview stage.", "Two applications are in the interview stage."),
    ("high", "The latest job search found one new high-fit match.", "The latest job search found two new high-fit matches."),
    ("medium", "The latest job search found one new medium-fit match.",
     "The latest job search found two new medium-fit matches."),
])
def test_singular_and_plural(name, one, two):
    assert one in briefing.spoken(Facts(**{name: [A]}))
    assert two in briefing.spoken(Facts(**{name: [A, B]}))
    if name not in ("interviews", "high", "medium"):
        assert "One job needs you." in briefing.spoken(Facts(**{name: [A]}))
        assert "Two jobs need you." in briefing.spoken(Facts(**{name: [A, B]}))


def test_large_counts_are_digits():
    assert "13 jobs need you. 13 final PDFs" in briefing.spoken(Facts(pdfs=[A] * 13))


# --- the two texts ----------------------------------------------------------------------------------

def test_the_screen_names_companies_and_the_audio_does_not():
    facts = Facts(**{name: [f"Company{i}"] for i, name in enumerate(LISTS)})
    screen, sent = " ".join(briefing.written(facts)), briefing.spoken(facts)
    assert all(f"Company{i}" in screen for i in range(len(LISTS))) and "Company" not in sent
    assert "Eight jobs need you." in sent and "Eight jobs" not in screen  # the page shows that number above the panel
    assert "Company0" in briefing.spoken(facts, companies=True)


def test_no_text_holds_a_role():
    jobs = [job(stage=s) for s in ("proposal sent", "pdf sent", "pdf approved", "interview")]
    facts = briefing.from_jobs(jobs, [{"company": "Zulu", "title": "Android Developer", "fit": "high"}], TODAY)
    for text in (" ".join(briefing.written(facts)), briefing.spoken(facts), briefing.spoken(facts, companies=True)):
        assert "Android" not in text and "Developer" not in text


def test_many_names_are_cut_short():
    assert briefing.written(Facts(pdfs=[A, B, C, D, E])) == \
        ["Five final PDFs are waiting for your check: Alpha, Bravo, Charlie and two more."]
    assert "check: Alpha and Bravo." in briefing.spoken(Facts(pdfs=[A, A, B]), companies=True)
    assert "check: Alpha and one more." in briefing.spoken(Facts(pdfs=[A, ""]), companies=True)
    assert "waiting for your check." in briefing.spoken(Facts(pdfs=[""]), companies=True)


def test_names_from_postings_cannot_carry_markup_or_line_breaks():
    text = briefing.spoken(Facts(pdfs=["Al\npha <break time='9s'/> [shouts] " + "x" * 200]), companies=True)
    assert not set("<>[]\n") & set(text) and "x" * 70 not in text


def test_never_longer_than_the_limit():
    """Every mix of sections, with small, middle and absurd counts, with and without long company names."""
    long = [f"{chr(65 + i)}{'y' * 80}" for i in range(4)]
    for picks in product((0, 1), repeat=len(LISTS)):
        facts = Facts(**{name: long for name, on in zip(LISTS, picks) if on})
        assert len(briefing.spoken(facts)) <= briefing.MAX_CHARS
        assert len(briefing.spoken(facts, companies=True)) <= briefing.MAX_CHARS
    text = briefing.spoken(Facts(**{name: [A] * 99999 for name in LISTS}))
    assert len(text) <= briefing.MAX_CHARS and text.endswith("follow-ups.")  # whole sentences, nothing cut off


# --- the facts --------------------------------------------------------------------------------------

def test_each_job_that_needs_him_is_counted_once():
    facts = briefing.from_jobs([
        job(stage="applied", next_action="follow up on 2030-01-09"),
        job(stage="interview", next_action="follow up on 2030-01-10"),  # due today, and in the interview stage
        job(stage="pdf approved"), job(stage="pdf sent"), job(),
        job(stage="analysis", label="Not eligible"), job(stage="intake", needs_text=True),
        job(stage="something new"),
        job(stage="applied", group="applied", next_action="follow up on 2030-02-01"),
        job(stage="interview", group="applied"), job(stage="analysis", group="progress"),
        job(stage="closed", group="archived"),
    ], [{"company": "Zulu", "title": "Dev", "fit": "high"}, {"company": "Yankee", "title": "Dev", "fit": "medium"}], TODAY)
    assert {name: len(getattr(facts, name)) for name in LISTS} == {
        "overdue": 1, "due": 1, "forms": 1, "pdfs": 1, "packages": 1, "ineligible": 1, "texts": 1, "other": 1,
        "interviews": 2, "high": 1, "medium": 1}
    assert facts.needs == 8


def test_the_number_is_the_one_of_the_queue(conn, tmp_path):
    for i, stage in enumerate(db.STAGES):
        for follow in ("", "follow up on 2030-01-02", "follow up on 2030-01-10", "follow up on 2030-03-01"):
            app_id = f"2030-01-0{i % 9 + 1}-co{i}-{follow[-5:] or 'none'}"
            conn.execute("INSERT INTO postings (id, company, title) VALUES (?, ?, 'Dev')", (app_id, f"Co{i}"))
            conn.execute("INSERT INTO applications (id, posting_id, stage, next_action) VALUES (?, ?, ?, ?)",
                         (app_id, app_id, stage, follow))
    groups = {g["key"]: g["jobs"] for g in data.queue_groups(data.list_jobs(conn, tmp_path, today=TODAY))}
    facts = briefing.collect(conn, tmp_path, today=TODAY)
    assert facts.needs == len(groups["needs"]) > 0 and not facts.other
    assert len(facts.interviews) == 4 and len(facts.overdue) == len(facts.due) == 3  # applied, interview, offer


def test_an_interview_has_no_time():
    text = briefing.spoken(briefing.from_jobs([job(stage="interview", group="applied", result="interview on 2030-01-08")], []))
    assert "in the interview stage" in text and "2030" not in text and "upcoming" not in text


def test_new_matches_are_those_first_seen_in_the_latest_discovery(conn):
    def lead(n, first, last, **kw):
        add_lead(conn, f"greenhouse:b:{n}", kw.pop("company", f"Co{n}"), "Android Developer", **kw)
        conn.execute("UPDATE leads SET first_seen = ?, last_seen = ? WHERE key = ?", (first, last, f"greenhouse:b:{n}"))

    assert leads.new_matches(conn) == []
    lead(1, "2030-01-09", "2030-01-09", fit="high")
    lead(2, "2030-01-09", "2030-01-09", fit="medium")
    lead(3, "2030-01-09", "2030-01-09", fit="low")
    lead(4, "2030-01-09", "2030-01-09")
    lead(5, "2030-01-01", "2030-01-09", fit="high")                               # seen before
    lead(6, "2030-01-09", "2030-01-09", fit="high", dismissed_on="2030-01-09")    # Not interested
    lead(7, "2030-01-09", "2030-01-09", fit="high", reason="NOT ELIGIBLE: visa")
    lead(8, "2030-01-09", "2030-01-09", fit="high", stage="closed")
    lead(9, "2030-01-08", "2030-01-08", fit="high")                               # an older run
    add_lead(conn, "list:https://jobs.example.com/old", "Listed", "Dev", fit="high")
    conn.execute("UPDATE leads SET first_seen = '2030-01-10', last_seen = '2030-01-10' WHERE source = 'list'")  # a re-check
    assert [l["company"] for l in leads.new_matches(conn)] == ["Co1", "Co2"]
