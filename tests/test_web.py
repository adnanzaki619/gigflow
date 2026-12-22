"""The dashboard with FastAPI's TestClient: temp folders, a stub for approve, no network, no model, no PowerShell."""

import argparse
import json
import logging
import re
import zlib
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("fastapi")
pytest.importorskip("httpx")

from fastapi.testclient import TestClient  # noqa: E402

from test_review import ps, root  # noqa: E402,F401  (fixtures of the review tests)

from gigflow import cli, db, review, tracker  # noqa: E402
from gigflow.web import auth, data, icons, serve  # noqa: E402
from gigflow.web.app import Dashboard, create_app  # noqa: E402

JOB = "2026-01-15-example-co-mobile-engineer"
OTHER = "2026-01-10-sample-inc-backend-developer"
TOKEN = "t" * 43
APP_COMMENT = re.compile(r"(?m)^\s*<!--\s*APP:")  # a line changed for this job

PNG = (b"\x89PNG\r\n\x1a\n" + b"\x00\x00\x00\rIHDR" + b"\x00" * 13 + b"\x00\x00\x00\x00IEND\xaeB`\x82")


def package(**kw):
    base = {
        "job": JOB, "made_on": "2026-01-15 10:05", "approved": False, "stage": "proposal sent",
        "link": "https://jobs.example.com/example/abc", "company": "Example Co", "title": "Mobile Engineer",
        "location": "Springfield, ON (hybrid)", "eligible": True, "eligibility_reason": "Remote is listed.",
        "fit": "high", "fit_reason": "Meets each required item.", "variant": "android",
        "variant_reason": "The work is a mobile app.",
        "changes": [
            {"n": 1, "kind": "replace", "where": "Summary, last sentence", "now": "Old summary text.",
             "new": "New summary text.", "position": 0, "keyword": "mobile apps", "sources": ["PL1", "C:Compose"],
             "why": "Uses the words of the post.", "flags": ["longer than the old text"], "rejected": []},
            {"n": 2, "kind": "replace", "where": "Point 2", "now": "Old point.", "new": "New point.", "position": 0,
             "keyword": "accessibility", "sources": ["R16"], "why": "", "flags": [], "rejected": []},
            {"n": 3, "kind": "move", "where": "Skills", "now": "Kotlin first", "new": "", "position": 1,
             "keyword": "Kotlin", "sources": ["PL4"], "why": "", "flags": [], "rejected": []},
        ],
        "rejected": [{"kind": "replace", "where": "Point 5", "rejected": ["not in the kit"]}],
        "gaps": ["Terraform", "GraphQL"], "question": "Did you measure start-up time?",
        "answers": [
            {"n": 1, "field": "Full name", "kind": "text", "required": True, "answer": "Jane Doe", "source": "standing",
             "source_ids": ["profile:contact.full_name"], "flags": [], "needs_person": "", "note": ""},
            {"n": 2, "field": "Resume", "kind": "file", "required": True, "answer": "C:\\secret\\path\\resume.pdf",
             "source": "standing", "source_ids": [], "flags": [], "needs_person": "", "note": ""},
            {"n": 3, "field": "Tell us about a feature you built.", "kind": "long", "required": True,
             "answer": "I built it. It shipped.", "source": "draft", "source_ids": ["R16", "WR8"],
             "flags": ["CONFIRM: check the number"], "needs_person": "", "note": ""},
            {"n": 4, "field": "What salary do you expect?", "kind": "text", "required": True, "answer": "",
             "source": "standing", "source_ids": ["profile:salary.required_field"], "flags": [],
             "needs_person": "a salary is required: he decides it for this post", "note": ""},
        ],
        "form_page": "https://jobs.example.com/example/abc/application", "form_todo": "",
        "needs_person": [{"n": 4, "field": "What salary do you expect?", "reason": "a salary is required"}],
        "build": {"ready": True, "pages": "1 (limit 1)", "free_pt": 27.8, "checks_pass": 27, "checks_fail": 0,
                  "first_job_points": 6, "pdf": "x", "picture": "C:/elsewhere/preview/page-0115-1005.png",
                  "problems": [], "changes_that_add_lines": [2], "explanation": ""},
        "preview_pdf": "C:\\elsewhere\\preview\\Jane-Doe-Resume.pdf",
        "steps": ["fit: kept", "propose: kept", "answers: ran (1 model calls)", "preview: READY"],
    }
    base.update(kw)
    return base


def answers_json():
    p = package()
    return {"job": JOB, "approved": False, "form_page": p["form_page"], "todo": "",
            "fields": [dict(a, type=a["kind"], options=[], base="") for a in p["answers"]],
            "needs_person": list(p["needs_person"])}


def wjson(path, doc):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(doc, indent=2), encoding="utf-8")


def add_job(conn, app_id, company, title, stage, fit="", variant="android"):
    with conn:
        conn.execute("INSERT INTO postings (id, company, title, url, location) VALUES (?, ?, ?, ?, ?)",
                     (app_id, company, title, "https://jobs.example.com/x", "Springfield, ON"))
        conn.execute("INSERT INTO applications (id, posting_id, variant, fit, stage) VALUES (?, ?, ?, ?, ?)",
                     (app_id, app_id, variant, fit, stage))


class Recorder:
    """Stands in for review.run_approve: records the call and returns what the real one returns."""

    def __init__(self, ready=True, error=None):
        self.calls = []
        self.ready = ready
        self.error = error

    def __call__(self, conn, root, app_id, *, changes=None, skip=None, jobs_dir=None, runner=None, **kw):
        self.calls.append({"id": app_id, "changes": changes, "skip": skip})
        if self.error:
            raise self.error
        build = SimpleNamespace(ready=self.ready, pages="1 (limit 1)", free_pt=30.5, checks_pass=27, checks_fail=0,
                                problems=[] if self.ready else ["the PDF does not have exactly 1 page"],
                                explanation="" if self.ready else "Point 2 adds a line.")
        return SimpleNamespace(app_id=app_id, approved=changes or [1, 2, 3], skipped=skip or [], build=build,
                               ready=self.ready, messages=["a note"])


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "ws"
    jobs = root / "applications" / "jobs"
    folder = jobs / JOB
    wjson(folder / "review1.json", package())
    wjson(folder / "answers.json", answers_json())
    wjson(folder / "proposal.json", {"variant": "android", "changes": package()["changes"], "approved": False})
    (folder / "preview").mkdir(parents=True)
    (folder / "preview" / "page-0115-1005.png").write_bytes(PNG)
    (folder / "preview" / "Jane-Doe-Resume.pdf").write_bytes(b"%PDF-1.4 preview")
    (jobs / OTHER).mkdir(parents=True)
    (root / "applications" / "tracker.csv").write_bytes(
        ("\r\n".join(['"' + '","'.join(tracker.HEADER) + '"',
                      '"' + '","'.join([JOB, "Example Co", "Mobile Engineer", "", "", "android", "high", "", "",
                                        "proposal sent", "", "", "", "", "", ""]) + '"']) + "\r\n").encode("utf-8"))
    conn = db.connect(tmp_path / "data" / "gigflow.sqlite3")
    add_job(conn, JOB, "Example Co", "Mobile Engineer", "proposal sent", "high")
    add_job(conn, OTHER, "Sample Inc", "Backend Developer", "analysis", "medium", "software")
    conn.close()
    return SimpleNamespace(tmp=tmp_path, root=root, jobs=jobs, folder=folder, db_path=tmp_path / "data" / "gigflow.sqlite3",
                           recorder=Recorder())


def make_client(world, *, token=None, approver=None, hosts=("testserver",), runner=None):
    dash = Dashboard(root=world.root, db_path=world.db_path, token=token, approver=approver or world.recorder,
                     runner=runner)
    app = create_app(dash, allowed_hosts=list(hosts) if hosts else None)
    return TestClient(app, follow_redirects=False), dash


@pytest.fixture
def client(world):
    return make_client(world)[0]


def sql(world, query, *args):
    conn = db.connect(world.db_path)
    try:
        return conn.execute(query, args).fetchall()
    finally:
        conn.close()


# --- the queue ----------------------------------------------------------------------------------

def test_home_shows_what_needs_you_first(client):
    r = client.get("/")
    assert r.status_code == 200
    html = r.text
    assert '<div class="big">1</div>' in html and "job needs you" in html and "2 jobs in the queue" in html
    assert html.index("Example Co") < html.index("Sample Inc")  # the package waiting for review comes first
    assert '<span class="tag attention">Review 3 changes · 1 answer needs you</span>' in html
    assert '<span class="tag neutral">Preparing</span>' in html and '<span class="tag ok">High fit</span>' in html
    assert ">Needs you <" in html and ">In progress <" in html and "Archived" not in html
    assert "review 1" not in html.lower() and "proposal sent" not in html and "no package yet" not in html
    assert '<h1 class="visually-hidden">Job queue</h1>' in html and 'href="/job/' + JOB + '"' in html


def queue_world(world):
    """Jobs at every kind of stage: a final PDF to check, a filled form, a skipped one, an applied one."""
    from gigflow import fill
    conn = db.connect(world.db_path)
    for app_id, company, stage in (("2026-01-11-pdf-co-dev", "Pdf Co", "pdf sent"),
                                   ("2026-01-12-form-co-dev", "Form Co", "pdf approved"),
                                   ("2026-01-13-fill-co-dev", "Fill Co", "pdf approved"),
                                   ("2026-01-09-gone-co-dev", "Gone Co", "closed"),
                                   ("2026-01-08-sent-co-dev", "Sent Co", "applied")):
        add_job(conn, app_id, company, "Developer", stage)
        (world.jobs / app_id).mkdir(parents=True, exist_ok=True)
    with conn:
        conn.execute("UPDATE applications SET result = 'skipped by you' WHERE stage = 'closed'")
    conn.close()
    review = fill.Review2("2026-01-12-form-co-dev", "2026-01-12 10:00", "greenhouse", "https://x.example", False, "r.pdf")
    fill.save_review(world.db_path.parent, review)


def test_home_counts_every_job_that_needs_you_and_groups_the_rest(world):
    queue_world(world)
    client, dash = make_client(world)
    html = client.get("/").text
    assert '<div class="big">3</div>' in html  # Review 1, the final PDF, the filled form
    needs = html[html.index('id="h-needs"'):html.index('id="h-progress"')]
    assert "Example Co" in needs and "Pdf Co" in needs and "Form Co" in needs and "Fill Co" not in needs
    assert "Check final PDF" in needs and "Check filled form" in needs
    progress = html[html.index('id="h-progress"'):html.index('id="h-applied"')]
    assert "Sample Inc" in progress and "Fill Co" in progress and "Fill the form on your computer" in progress
    assert html.index('id="h-applied"') < html.index('<details class="group" id="archived">') < html.index("Gone Co")
    assert "Skipped" in html and ">All <b>6</b>" in html and "6 jobs in the queue, 1 archived" in html


def test_home_shows_one_group(world):
    queue_world(world)
    client, _ = make_client(world)
    html = client.get("/", params={"show": "archived"}).text
    assert "Gone Co" in html and "Example Co" not in html and "<details" not in html
    assert 'class="chip on" href="/?show=archived" aria-current="page"' in html
    assert "Example Co" in client.get("/", params={"show": "nonsense"}).text


def test_home_is_empty_without_jobs(world):
    conn = db.connect(world.db_path)
    with conn:
        conn.execute("DELETE FROM applications")
    conn.close()
    html = make_client(world)[0].get("/").text
    assert "No jobs yet" in html and "gigflow discover" in html and "gigflow intake &lt;url&gt;" in html
    assert 'data-copy="gigflow discover"' in html


# --- the card -------------------------------------------------------------------------------------

def test_card_shows_the_whole_package(client):
    html = client.get(f"/job/{JOB}").text
    for text in ["Example Co", "Mobile Engineer", "Springfield, ON (hybrid)", "Meets each required item.", "Remote is listed.",
                 "Old summary text.", "New summary text.", 'title="PL1"', "C:Compose", "Check: longer than the old text",
                 "Adds a line", "Move to position 1", "Dropped by the checks", "Not on your resume: Terraform",
                 "Did you measure start-up time?", "Jane Doe", 'title="profile:contact.full_name"',
                 "Confirm: check the number", "Needs you: a salary is required", "Needs you (4)",
                 'Fits on 1 page</span> <span class="meta">all 27 checks pass',"Before", "After", "How this package was made", "R16", "WR8",
                 "Point library", "Approved resume line", "Your profile: contact", "From your profile",
                 "Written by GigFlow", "Dropped an edit to Point 5: its source could not be found",
                 "Free space at the bottom: 27.8 pt"]:
        assert text in html, text
    assert f'src="/job/{JOB}/f/preview-page"' in html
    assert 'name="change" value="3"' in html and 'id="approve-button"' in html and "Approve 3 changes" in html
    assert 'rel="noopener noreferrer"' in html
    assert "manifest.webmanifest" in html and "apple-touch-icon" in html


def test_card_leaks_no_local_path_and_has_no_external_resource(client):
    html = client.get(f"/job/{JOB}").text
    assert "C:\\" not in html and "C:/" not in html and "secret" not in html
    assert "(final)" not in html and "(the preview above)" in html
    for url in ("http://", "https://"):
        for part in html.split(url)[1:]:
            assert part.startswith(("jobs.example.com")), part[:40]  # only links to the posting and the form page


def test_posting_link_that_is_not_http_is_not_a_link(world):
    wjson(world.folder / "review1.json", package(link="javascript:alert(1)", form_page="javascript:alert(2)"))
    html = make_client(world)[0].get(f"/job/{JOB}").text
    assert "javascript:" not in html


def test_card_shows_keywords_before_edits_and_approval(world):
    rows = [{"item": "REST", "priority": "required", "class": "A", "status": "Already covered"},
            {"item": "<bad>", "priority": "preferred", "class": "D", "status": "Needs confirmation"}]
    wjson(world.folder / "review1.json", package(keywords=rows))
    html = make_client(world)[0].get(f"/job/{JOB}").text
    assert html.index("Keyword coverage") < html.index("Old summary text.") < html.index("Approve 3 changes")
    assert html.index(">Required<") < html.index(">Preferred<")
    assert "Needs confirmation" in html and "&lt;bad&gt;" in html and "<bad>" not in html


def test_legacy_card_shows_unconfirmed_terms_from_notes(world):
    (world.folder / "notes.md").write_text("## Analysis\n| Item | Class | Where |\n| Rust | D | private detail |\n")
    html = make_client(world)[0].get(f"/job/{JOB}").text
    assert "Unspecified" in html and "Rust" in html and "private detail" not in html


def test_card_text_is_escaped(world):
    wjson(world.folder / "review1.json", package(company="<script>x</script>"))
    html = make_client(world)[0].get(f"/job/{JOB}").text
    assert "<script>x" not in html and "&lt;script&gt;" in html


def test_card_of_a_job_without_package(client):
    html = client.get(f"/job/{OTHER}").text
    assert "<h1>Sample Inc</h1>" in html and "Backend Developer" in html and "Springfield, ON" in html  # from the database
    assert "Medium fit" in html and 'href="https://jobs.example.com/x"' in html
    assert "<h2>No package yet</h2>" in html and f'data-copy="gigflow prepare {OTHER}"' in html and "Skip this job" in html
    assert 'id="approve-button"' not in html


def test_card_of_not_eligible_job_has_no_approve_buttons(world):
    wjson(world.folder / "review1.json", package(eligible=False, eligibility_reason="Needs citizenship."))
    html = make_client(world)[0].get(f"/job/{JOB}").text
    assert "Not eligible." in html and "Needs citizenship." in html and 'id="approve-button"' not in html
    assert "Skip this job" in html


def test_card_not_ready_build_shows_the_problems(world):
    build = package()["build"] | {"ready": False, "problems": ["the PDF does not have exactly 1 page"],
                                  "explanation": "Change 2 adds a line."}
    wjson(world.folder / "review1.json", package(build=build))
    html = make_client(world)[0].get(f"/job/{JOB}").text
    assert "Does not fit yet" in html and "exactly 1 page" in html and "Change 2 adds a line." in html


def test_unknown_and_malformed_ids_are_404(client):
    assert client.get("/job/2099-01-01-nobody-nothing-here").status_code == 404
    assert client.get("/job/..%2F..%2Fsecret").status_code == 404
    assert client.get("/job/A.B").status_code == 404
    assert client.post("/job/..%2Fx/skip").status_code in (404, 405)


def test_files_are_found_by_pattern_in_the_job_folder(client):
    r = client.get(f"/job/{JOB}/f/preview-page")
    assert r.status_code == 200 and r.headers["content-type"] == "image/png" and r.content == PNG
    r = client.get(f"/job/{JOB}/f/preview-pdf")
    assert r.status_code == 200 and r.content.startswith(b"%PDF")
    assert client.get(f"/job/{JOB}/f/final-pdf").status_code == 404  # no final build yet
    assert client.get(f"/job/{JOB}/f/resume.md").status_code == 404
    assert client.get(f"/job/{JOB}/f/..%2Fanswers.json").status_code == 404


def test_security_headers(client):
    r = client.get("/")
    assert "default-src 'self'" in r.headers["content-security-policy"]
    assert r.headers["x-frame-options"] == "DENY" and r.headers["cache-control"] == "no-store"


# --- approve ---------------------------------------------------------------------------------------

def page_version(client, job=JOB):
    html = client.get(f"/job/{job}").text
    return re.search(r'name="version" value="([0-9a-f]+)"', html)[1]


@pytest.mark.parametrize("regenerated", [True, False])
def test_replaced_change_is_never_approved_even_if_count_matches(world, client, regenerated):
    version = page_version(client)
    doc = package()
    doc["changes"][0]["new"] = "Updated text."
    wjson(world.folder / "proposal.json", {"variant": "android", "changes": doc["changes"]})
    if regenerated:
        wjson(world.folder / "review1.json", doc)
    client.post(f"/job/{JOB}/approve", data={"version": version, "offered": 3, "change": 1})
    assert not world.recorder.calls
    assert "Not approved" in client.get(f"/job/{JOB}").text
    if regenerated:
        client.post(f"/job/{JOB}/approve", data={"version": page_version(client), "offered": 3, "change": 1})
        assert world.recorder.calls[0]["changes"] == [1]


def test_answer_edit_invalidates_another_tab(world, client):
    version = page_version(client)
    client.post(f"/job/{JOB}/answer/4", data={"text": "Example"})
    client.post(f"/job/{JOB}/approve", data={"version": version, "offered": 3})
    assert not world.recorder.calls


def test_skip_waits_for_preparation_of_the_same_job(world):
    from gigflow.web import prepare
    client, dash = make_client(world)
    dash.prep = prepare.PrepRun(1, "Sample Inc", "Backend Developer", app_id=OTHER)
    client.post(f"/job/{OTHER}/skip")
    assert "Not skipped" in client.get(f"/job/{OTHER}").text
    assert sql(world, "SELECT stage FROM applications WHERE id=?", OTHER)[0][0] == "analysis"
    client.post(f"/job/{JOB}/skip")
    assert sql(world, "SELECT stage FROM applications WHERE id=?", JOB)[0][0] == "closed"
    dash.prep.state = prepare.DONE
    client.post(f"/job/{OTHER}/skip")
    assert sql(world, "SELECT stage FROM applications WHERE id=?", OTHER)[0][0] == "closed"


def test_failure_opening_worker_database_ends_run_and_allows_retry(world, monkeypatch):
    from gigflow.web import prepare
    _, dash = make_client(world)
    dash.preparer = lambda *args: None
    lead = {"id": 1, "company": "Sample Inc", "title": "Backend Developer"}
    monkeypatch.setattr(prepare.threading.Thread, "start", lambda thread: thread.run())

    def offline():
        raise OSError("unavailable")

    with monkeypatch.context() as patch:
        patch.setattr(dash, "conn", offline)
        result = prepare.start(dash, lead)
    assert result.state == prepare.FAILED and result.finished and "OSError" in result.error
    assert prepare.start(dash, lead).state == prepare.DONE


def test_approve_with_every_change_ticked_calls_the_approve_code_and_reports_once(world):
    client, dash = make_client(world)
    r = client.post(f"/job/{JOB}/approve", data={"version": page_version(client), "offered": "3", "change": ["1", "2", "3"]})
    assert r.status_code == 303 and r.headers["location"] == f"/job/{JOB}"
    assert world.recorder.calls == [{"id": JOB, "changes": [1, 2, 3], "skip": []}]
    html = client.get(f"/job/{JOB}").text
    assert "Approved. The final PDF is built: check the page below" in html and "all 27 checks pass" in html and "a note" in html
    assert "Approved. The final PDF" not in client.get(f"/job/{JOB}").text  # shown once


def test_approve_skips_every_change_that_is_not_ticked(world, client):
    client.post(f"/job/{JOB}/approve", data={"version": page_version(client), "offered": "3", "change": ["3", "1", "3"]})
    assert world.recorder.calls == [{"id": JOB, "changes": [1, 3], "skip": [2]}]


def test_approve_with_nothing_ticked_approves_no_change(world, client):
    client.post(f"/job/{JOB}/approve", data={"version": page_version(client), "offered": "3"})
    assert world.recorder.calls == [{"id": JOB, "changes": None, "skip": [1, 2, 3]}]


def test_approve_never_applies_an_unticked_change_whatever_else_is_posted(world, client):
    # the old buttons sent action=all or action=none: the action is ignored, only the ticks count
    client.post(f"/job/{JOB}/approve", data={"version": page_version(client), "offered": "3", "action": "all"})
    client.post(f"/job/{JOB}/approve", data={"version": page_version(client), "offered": "3", "action": "all", "change": "2"})
    assert world.recorder.calls == [{"id": JOB, "changes": None, "skip": [1, 2, 3]},
                                    {"id": JOB, "changes": [2], "skip": [1, 3]}]


def test_approve_refuses_a_page_older_than_the_package_and_an_unknown_change(world, client):
    client.post(f"/job/{JOB}/approve", data={"offered": "2", "change": ["1", "2"]})
    assert "made again since this page loaded" in client.get(f"/job/{JOB}").text
    client.post(f"/job/{JOB}/approve", data={"change": ["1"]})  # no count: an old page
    client.post(f"/job/{JOB}/approve", data={"version": page_version(client), "offered": "3", "change": ["4"]})
    assert "no change 4" in client.get(f"/job/{JOB}").text
    client.post(f"/job/{JOB}/approve", data={"version": page_version(client), "offered": "3", "change": "abc"})
    assert world.recorder.calls == []


def test_the_bar_names_open_answers_and_asks_before_approving(world, client):
    html = client.get(f"/job/{JOB}").text
    assert '<a class="bar-note" href="#answer-4">1 answer still needs you</a>' in html
    assert 'data-confirm="1 answer still needs you.' in html
    client.post(f"/job/{JOB}/answer/4", data={"text": "CAD 150,000"})
    html = client.get(f"/job/{JOB}").text
    assert "still needs you" not in html and "data-confirm=\"1 answer" not in html


def test_a_required_answer_left_empty_counts_as_open_even_without_a_needs_you_entry(world):
    doc = package()
    doc["answers"][2]["answer"] = ""
    wjson(world.folder / "review1.json", doc)
    html = make_client(world)[0].get(f"/job/{JOB}").text
    assert "2 answers still need you" in html and 'href="#answer-3"' in html


def test_typed_but_unsaved_answers_are_guarded_in_the_page_script(client):
    html = client.get(f"/job/{JOB}").text
    assert 'data-editor="3"' in html
    js = client.get("/static/app.js").text
    assert "beforeunload" in js and "not saved" in js and "defaultValue" in js


def test_approve_refusal_is_shown_and_nothing_else_happens(world):
    client, _ = make_client(world, approver=Recorder(error=review.ReviewError("the job is at the wrong stage")))
    assert client.post(f"/job/{JOB}/approve", data={"version": page_version(client), "offered": "3", "change": ["1", "2", "3"]}).status_code == 303
    assert "Not approved: the job is at the wrong stage" in client.get(f"/job/{JOB}").text


def test_approve_with_a_build_that_is_not_ready(world):
    client, _ = make_client(world, approver=Recorder(ready=False))
    client.post(f"/job/{JOB}/approve", data={"version": page_version(client), "offered": "3", "change": ["1", "2", "3"]})
    html = client.get(f"/job/{JOB}").text
    assert "does not fit" in html and "exactly 1 page" in html and "Point 2 adds a line." in html


def test_an_unexpected_error_names_only_its_class_in_page_and_log(world, caplog):
    client, _ = make_client(world, approver=Recorder(error=RuntimeError("Example Co secret detail")))
    with caplog.at_level(logging.DEBUG):
        client.post(f"/job/{JOB}/approve", data={"version": page_version(client), "offered": "3", "change": ["1", "2", "3"]})
        html = client.get(f"/job/{JOB}").text
    assert "RuntimeError" in html and "secret detail" not in html
    assert "secret detail" not in caplog.text and "Example Co" not in caplog.text


def test_a_running_action_blocks_another(world):
    client, dash = make_client(world)
    assert dash.lock.acquire(blocking=False)
    try:
        client.post(f"/job/{JOB}/approve", data={"version": page_version(client), "offered": "3", "change": ["1", "2", "3"]})
    finally:
        dash.lock.release()
    assert world.recorder.calls == []
    assert "Another action is still running" in client.get(f"/job/{JOB}").text


def test_after_approval_the_card_shows_the_result_and_no_buttons(world):
    wjson(world.folder / "proposal.json", {"variant": "android", "changes": package()["changes"], "approved": True,
                                          "approved_on": "2026-01-15 10:30", "approved_changes": [1, 3],
                                          "skipped_changes": [2]})
    (world.folder / "page-0115-1030.png").write_bytes(PNG)
    (world.folder / "Jane-Doe-Resume.pdf").write_bytes(b"%PDF-1.4 final")
    conn = db.connect(world.db_path)
    with conn:
        conn.execute("UPDATE applications SET stage = 'pdf approved' WHERE id = ?", (JOB,))
    conn.close()
    html = make_client(world)[0].get(f"/job/{JOB}").text
    assert "Fill the form on your computer" in html and "changes 1, 3 applied; 2 skipped" in html
    assert 'id="approve-button"' not in html and "/f/final-pdf" in html and "data-editor" not in html
    assert f'data-copy="gigflow fill {JOB}"' in html and "never clicks Submit" in html
    assert make_client(world)[0].get(f"/job/{JOB}/f/final-pdf").content.endswith(b"final")


# --- skip -------------------------------------------------------------------------------------------

def test_skip_closes_the_job_in_database_and_tracker(world, client):
    assert client.post(f"/job/{JOB}/skip").status_code == 303
    row = sql(world, "SELECT stage, result FROM applications WHERE id = ?", JOB)[0]
    assert (row["stage"], row["result"]) == ("closed", "skipped by you")
    assert sql(world, "SELECT kind, detail FROM events WHERE application_id = ?", JOB)[0][:] == ("skipped", "from stage proposal sent")
    tracker_row = tracker.read_rows(world.root / "applications" / "tracker.csv")[0]
    assert (tracker_row["Stage"], tracker_row["Result"]) == ("closed", "skipped by you")
    html = client.get(f"/job/{JOB}").text
    assert "Skipped. The job is closed" in html and "You skipped this job." in html and 'id="approve-button"' not in html
    assert "Skipped" in client.get("/").text


def test_skip_is_refused_after_the_application_went_out(world, client):
    conn = db.connect(world.db_path)
    with conn:
        conn.execute("UPDATE applications SET stage = 'applied' WHERE id = ?", (JOB,))
    conn.close()
    client.post(f"/job/{JOB}/skip")
    assert sql(world, "SELECT stage FROM applications WHERE id = ?", JOB)[0][0] == "applied"
    assert "cannot be skipped" in client.get(f"/job/{JOB}").text


def test_skip_can_be_undone_from_the_flash_and_restored_later(world, client):
    client.post(f"/job/{JOB}/skip")
    html = client.get(f"/job/{JOB}").text
    assert f'action="/job/{JOB}/restore" class="inline"><button class="btn ghost" type="submit">Undo</button>' in html
    assert "Restore to queue" in html
    assert "Undo</button>" not in client.get(f"/job/{JOB}").text  # the flash is shown once; Restore stays
    assert client.post(f"/job/{JOB}/restore").status_code == 303
    row = sql(world, "SELECT stage, result FROM applications WHERE id = ?", JOB)[0]
    assert (row["stage"], row["result"]) == ("proposal sent", "")
    tracker_row = tracker.read_rows(world.root / "applications" / "tracker.csv")[0]
    assert (tracker_row["Stage"], tracker_row["Result"]) == ("proposal sent", "")
    assert "Restored to the queue: Review changes." in client.get(f"/job/{JOB}").text
    assert [r[0] for r in sql(world, "SELECT kind FROM events WHERE application_id = ? ORDER BY id", JOB)] == \
        ["skipped", "restored"]


def test_restore_keeps_the_next_action_and_refuses_a_job_that_was_not_skipped(world, client):
    from gigflow.intake import NEXT_TEXT
    conn = db.connect(world.db_path)
    with conn:
        conn.execute("UPDATE applications SET stage = 'intake', next_action = ? WHERE id = ?", (NEXT_TEXT, OTHER))
    conn.close()
    client.post(f"/job/{OTHER}/skip")
    client.post(f"/job/{OTHER}/restore")
    assert tuple(sql(world, "SELECT stage, next_action FROM applications WHERE id = ?", OTHER)[0]) == ("intake", NEXT_TEXT)
    client.post(f"/job/{JOB}/restore")
    assert "Only a job that you skipped can be restored" in client.get(f"/job/{JOB}").text
    conn = db.connect(world.db_path)
    with conn:
        conn.execute("UPDATE applications SET stage = 'closed', result = 'not eligible' WHERE id = ?", (JOB,))
    conn.close()
    html = client.get(f"/job/{JOB}").text
    assert "This job is closed: not eligible." in html and "Restore to queue" not in html


# --- edit an answer ---------------------------------------------------------------------------------

def test_edit_answer_changes_both_files_and_clears_the_needs_you(world, client):
    r = client.post(f"/job/{JOB}/answer/4", data={"text": "CAD 150,000\r\nnegotiable"})
    assert r.status_code == 303 and r.headers["location"] == f"/job/{JOB}#answer-4"
    answers = json.loads((world.folder / "answers.json").read_text(encoding="utf-8"))
    package_ = json.loads((world.folder / "review1.json").read_text(encoding="utf-8"))
    for doc, rows in ((answers, answers["fields"]), (package_, package_["answers"])):
        field = next(f for f in rows if f["n"] == 4)
        assert field["answer"] == "CAD 150,000\nnegotiable" and field["needs_person"] == "" and field["edited_by_you"] is True
        assert doc["needs_person"] == []
        assert next(f for f in rows if f["n"] == 3)["answer"] == "I built it. It shipped."  # others untouched
    html = client.get(f"/job/{JOB}").text
    assert "edited by you" in html and "still needs you" not in html and "CAD 150,000" in html
    assert 'href="#answer-4">Write the answer' not in html and "Needs you (3)" in html  # the keyword and gaps stay
    detail = sql(world, "SELECT detail FROM events WHERE kind = 'answer edited'")[0][0]
    assert detail == "field 4"  # the text is not copied into the event log


def test_edit_answer_empty_text_keeps_the_needs_you(world, client):
    client.post(f"/job/{JOB}/answer/4", data={"text": "  "})
    answers = json.loads((world.folder / "answers.json").read_text(encoding="utf-8"))
    assert answers["needs_person"] and next(f for f in answers["fields"] if f["n"] == 4)["needs_person"]


def test_edit_answer_refusals(world, client):
    before = (world.folder / "answers.json").read_bytes()
    client.post(f"/job/{JOB}/answer/2", data={"text": "other.pdf"})
    assert "cannot be edited" in client.get(f"/job/{JOB}").text
    client.post(f"/job/{JOB}/answer/99", data={"text": "x"})
    assert "no form field 99" in client.get(f"/job/{JOB}").text
    client.post(f"/job/{JOB}/answer/1", data={"text": "x" * 20001})
    assert "longer than" in client.get(f"/job/{JOB}").text
    assert (world.folder / "answers.json").read_bytes() == before


def test_edit_answer_keeps_to_the_limit_of_the_field(world, client):
    for name in ("answers.json", "review1.json"):
        doc = json.loads((world.folder / name).read_text(encoding="utf-8"))
        for f in doc["fields" if name == "answers.json" else "answers"]:
            if f["n"] == 3:
                f["limit"] = 20
        (world.folder / name).write_text(json.dumps(doc), encoding="utf-8")
    html = client.get(f"/job/{JOB}").text
    assert 'data-counter="3" aria-live="polite">23 / 20</span>' in html and 'class="counter meta over"' in html
    client.post(f"/job/{JOB}/answer/3", data={"text": "x" * 21})
    assert "at most 20 characters for this field; your text has 21" in client.get(f"/job/{JOB}").text
    client.post(f"/job/{JOB}/answer/3", data={"text": "I built it."})
    answers = json.loads((world.folder / "answers.json").read_text(encoding="utf-8"))
    assert next(f for f in answers["fields"] if f["n"] == 3)["answer"] == "I built it."


def test_edit_answer_only_while_waiting_for_review_1(world, client):
    conn = db.connect(world.db_path)
    with conn:
        conn.execute("UPDATE applications SET stage = 'pdf approved' WHERE id = ?", (JOB,))
    conn.close()
    client.post(f"/job/{JOB}/answer/1", data={"text": "changed"})
    assert "only while the changes wait for your review" in client.get(f"/job/{JOB}").text
    assert json.loads((world.folder / "answers.json").read_text(encoding="utf-8"))["fields"][0]["answer"] == "Jane Doe"


def test_answer_editors_fit_the_answer_and_open_where_input_is_needed(client):
    html = client.get(f"/job/{JOB}").text
    one = html[html.index('id="answer-1"'):html.index('id="answer-2"')]
    assert '<input type="text" name="text" value="Jane Doe"' in one and 'aria-label="Full name"' in one
    assert '<details class="edit"><summary>Edit' in one  # closed: the answer is there
    three = html[html.index('id="answer-3"'):html.index('id="answer-4"')]
    assert "<textarea" in three and "data-grow" in three and 'aria-label="Tell us about a feature you built."' in three
    four = html[html.index('id="answer-4"'):]
    assert '<details class="edit" open>' in four  # required and empty: the editor is open
    assert "From your profile" not in four[:four.index("Needs you:")] and "Your profile: salary" in four
    assert 'rows="7"' not in html


def test_after_review_the_package_folds_away(world):
    (world.folder / "page-0115-1030.png").write_bytes(PNG)
    wjson(world.folder / "proposal.json", {"variant": "android", "changes": package()["changes"], "approved": True,
                                          "approved_on": "2026-01-15 10:30", "approved_changes": [1],
                                          "skipped_changes": [2, 3]})
    conn = db.connect(world.db_path)
    with conn:
        conn.execute("UPDATE applications SET stage = 'pdf sent' WHERE id = ?", (JOB,))
    conn.close()
    html = make_client(world)[0].get(f"/job/{JOB}").text
    assert html.index("Check the final PDF") < html.index('<details class="panel past"><summary>What you reviewed')
    assert html.index("What you reviewed") < html.index("Old summary text.")
    assert "Needs you (" not in html and 'id="approve-button"' not in html


def test_edited_text_is_escaped_in_the_page(world, client):
    client.post(f"/job/{JOB}/answer/1", data={"text": "<b>bold</b> & more"})
    html = client.get(f"/job/{JOB}").text
    assert "<b>bold</b>" not in html and "&lt;b&gt;bold&lt;/b&gt; &amp; more" in html


# --- access -------------------------------------------------------------------------------------------

def test_token_is_asked_for_and_the_address_bar_is_cleaned(world):
    client, _ = make_client(world, token=TOKEN)
    r = client.get("/", headers={"accept": "text/html"})
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert client.get("/").status_code == 401
    assert client.get(f"/job/{JOB}/f/preview-page").status_code == 401
    assert client.post(f"/job/{JOB}/skip").status_code == 401
    assert client.get("/", params={"token": "wrong"}).status_code == 401
    r = client.get("/", params={"token": TOKEN})
    assert r.status_code == 303 and r.headers["location"] == "/" and auth.COOKIE in r.headers["set-cookie"]
    assert "HttpOnly" in r.headers["set-cookie"] and "samesite=lax" in r.headers["set-cookie"].lower()
    assert client.get("/").status_code == 200  # the cookie is kept
    assert client.post(f"/job/{JOB}/skip").status_code == 303


def test_login_form(world):
    client, _ = make_client(world, token=TOKEN)
    assert "Access token" in client.get("/login").text
    bad = client.post("/login", data={"token": "nope"})
    assert bad.status_code == 401 and "not accepted" in bad.text
    good = client.post("/login", data={"token": TOKEN})
    assert good.status_code == 303 and client.get("/").status_code == 200


def test_login_page_is_not_offered_without_a_token(client):
    assert client.get("/login").status_code == 303


def test_manifest_and_icons(world):
    client, _ = make_client(world, token=TOKEN)
    assert client.get("/manifest.webmanifest").status_code == 401
    r = client.get("/manifest.webmanifest", params={"token": TOKEN})
    body = r.json()
    assert r.status_code == 200 and body["display"] == "standalone" and body["start_url"] == f"/?token={TOKEN}"
    assert {i["sizes"] for i in body["icons"]} == {"192x192", "512x512"}
    client.get("/", params={"token": TOKEN})
    assert f"manifest.webmanifest?token={TOKEN}" in client.get("/").text
    icon = client.get("/icon/192.png")  # icons are public: iOS fetches them without the cookie
    fresh = make_client(world, token=TOKEN)[0]
    assert fresh.get("/icon/192.png").status_code == 200 and fresh.get("/apple-touch-icon.png").status_code == 200
    assert icon.headers["content-type"] == "image/png" and fresh.get("/icon/77.png").status_code == 404


def test_manifest_without_token_starts_at_the_root(client):
    assert client.get("/manifest.webmanifest").json()["start_url"] == "/"
    assert "?token=" not in client.get("/").text


def test_icons_are_valid_pngs():
    for size in icons.SIZES:
        png = icons.render(size)
        assert png.startswith(b"\x89PNG\r\n\x1a\n")
        width, height = int.from_bytes(png[16:20], "big"), int.from_bytes(png[20:24], "big")
        assert (width, height) == (size, size)
        idat = png.index(b"IDAT")
        length = int.from_bytes(png[idat - 4:idat], "big")
        raw = zlib.decompress(png[idat + 4: idat + 4 + length])
        assert len(raw) == size * (size * 3 + 1)
        assert raw[1:4] == bytes(icons.BACKGROUND)  # the corner is the background colour


def test_a_post_from_another_site_is_refused(world, client):
    r = client.post(f"/job/{JOB}/skip", headers={"origin": "http://evil.example"})
    assert r.status_code == 403
    r = client.post(f"/job/{JOB}/skip", headers={"sec-fetch-site": "cross-site"})
    assert r.status_code == 403
    assert sql(world, "SELECT stage FROM applications WHERE id = ?", JOB)[0][0] == "proposal sent"
    assert client.post(f"/job/{JOB}/skip", headers={"origin": "null"}).status_code == 403
    assert client.post(f"/job/{JOB}/skip", headers={"origin": "null", "sec-fetch-site": "cross-site"}).status_code == 403
    assert client.post(f"/job/{JOB}/skip", headers={"origin": "http://testserver"}).status_code == 303


def test_a_browser_form_post_on_the_dashboard_itself_is_allowed(world, client):
    """What a browser sends for the dashboard's own form: Origin of the page, or "null" with Sec-Fetch-Site."""
    assert client.get("/").headers["referrer-policy"] == "same-origin"  # keeps the Origin header on own posts
    r = client.post(f"/job/{JOB}/skip", headers={"origin": "null", "sec-fetch-site": "same-origin"})
    assert r.status_code == 303 and sql(world, "SELECT stage FROM applications WHERE id = ?", JOB)[0][0] == "closed"


def test_a_foreign_host_header_is_refused(world):
    client, _ = make_client(world, hosts=("192.168.1.20", "localhost"))
    assert client.get("/", headers={"host": "evil.example"}).status_code == 400
    assert client.get("/", headers={"host": "192.168.1.20:8765"}).status_code == 200


def test_token_file_is_made_once(tmp_path):
    first = auth.load_or_create_token(tmp_path)
    assert len(first) >= 43 and (tmp_path / auth.TOKEN_FILE).read_text(encoding="utf-8").strip() == first
    assert auth.load_or_create_token(tmp_path) == first
    (tmp_path / auth.TOKEN_FILE).write_text("short", encoding="utf-8")
    assert auth.load_or_create_token(tmp_path) != "short"


def test_bind_address_rules():
    for ok in ("127.0.0.1", "192.168.1.20", "10.0.0.5", "172.16.3.4", "100.101.102.103"):
        auth.check_bind_address(ok)
    for bad in ("0.0.0.0", "8.8.8.8", "example.com", "203.0.113.5"):
        with pytest.raises(auth.AccessError):
            auth.check_bind_address(bad)
    assert auth.is_loopback("127.0.0.1") and not auth.is_loopback("192.168.1.20")
    assert auth.token_matches("a", None) and not auth.token_matches(None, "a") and auth.token_matches("a", "a")


# --- serve ---------------------------------------------------------------------------------------------

@pytest.fixture
def served(world, monkeypatch):
    monkeypatch.setenv("GIGFLOW_DATA", str(world.db_path.parent))
    monkeypatch.setenv("GIGFLOW_SEARCH_ROOT", str(world.root))
    runs = []
    import uvicorn
    monkeypatch.setattr(uvicorn, "run", lambda app, **kw: runs.append({"app": app, **kw}))
    return runs


def test_serve_defaults_to_loopback_without_a_token(served, capsys):
    with pytest.raises(SystemExit) as e:
        cli.main(["serve"])
    assert e.value.code == 0
    assert served[0]["host"] == "127.0.0.1" and served[0]["port"] == 8765 and served[0]["access_log"] is False
    assert "token" not in capsys.readouterr().out


def test_serve_lan_needs_and_prints_a_token(served, world, capsys, monkeypatch):
    monkeypatch.setattr(auth, "lan_address", lambda: "192.168.1.20")
    with pytest.raises(SystemExit) as e:
        cli.main(["serve", "--lan", "--port", "9000"])
    assert e.value.code == 0
    out = capsys.readouterr().out
    token = (world.db_path.parent / auth.TOKEN_FILE).read_text(encoding="utf-8").strip()
    assert served[0]["host"] == "192.168.1.20" and served[0]["port"] == 9000
    assert f"http://192.168.1.20:9000/?token={token}" in out
    client = TestClient(served[0]["app"], base_url="http://192.168.1.20:9000", follow_redirects=False)
    assert client.get("/").status_code == 401  # the app that was started wants the token
    assert client.get("/", params={"token": token}).status_code == 303


def test_serve_refuses_a_public_or_open_address(served, capsys):
    for args in (["--host", "0.0.0.0"], ["--host", "8.8.8.8"], ["--lan", "--host", "192.168.1.2"]):
        with pytest.raises(SystemExit) as e:
            cli.main(["serve", *args])
        assert e.value.code == 1
    assert served == [] and "serve: ERROR" in capsys.readouterr().out


def test_serve_without_a_workspace_is_an_error(monkeypatch, tmp_path, capsys):
    monkeypatch.setenv("GIGFLOW_DATA", str(tmp_path))
    monkeypatch.delenv("GIGFLOW_SEARCH_ROOT", raising=False)
    monkeypatch.setenv("GIGFLOW_CONFIG", str(tmp_path / "none.toml"))
    with pytest.raises(SystemExit) as e:
        cli.main(["serve"])
    assert e.value.code == 1 and "No workspace configured" in capsys.readouterr().out


def test_the_dashboard_module_has_no_browser_or_submit_code():
    source = "".join(p.read_text(encoding="utf-8") for p in Path(serve.__file__).parent.glob("*.py"))
    for word in ("playwright", "selenium", "subprocess", "webbrowser"):
        assert word not in source
    templates = "".join(p.read_text(encoding="utf-8") for p in (Path(serve.__file__).parent / "templates").glob("*.html"))
    # Every form posts to the dashboard itself; the word Submit appears only as his own click on the job site.
    assert all(a.startswith(("/job/", "/login", "/leads", "/briefing/")) for a in re.findall(r'action="([^"]*)"', templates))
    script = (Path(serve.__file__).parent / "static" / "app.js").read_text(encoding="utf-8")
    assert ".submit(" not in script and "fetch(" not in script


# --- with the real approve code ------------------------------------------------------------------------

@pytest.fixture
def real_world(tmp_path, root, ps):
    """A package made by the real `prepare` (stub brain, fake PowerShell) of the review tests."""
    import test_review as t
    from gigflow.brain import StubBrain

    db_path = tmp_path / "data" / "gigflow.sqlite3"
    conn = db.connect(db_path)
    brain = StubBrain(replies=[t.FIT_REPLY, t.propose_reply(t.change(), t.SKILLS), t.draft_reply()])
    review.run_prepare(conn, root, t.APP_ID, brain, t.PROFILE, now=t.NOW, runner=ps, form_runner=lambda r, u, b: (0, t.FORM))
    conn.close()
    return SimpleNamespace(root=root, ps=ps, db_path=db_path, app_id=t.APP_ID, folder=root / "applications" / "jobs" / t.APP_ID)


@pytest.mark.parametrize("pattern", ["page-*.png", "*.pdf"])
def test_pdf_approval_requires_the_same_picture_and_document(real_world, pattern):
    w = real_world
    dash = Dashboard(root=w.root, db_path=w.db_path, runner=w.ps)
    client = TestClient(create_app(dash, allowed_hosts=["testserver"]), follow_redirects=False)
    approve_all(client, w)
    (w.folder / "page-0115-1005.png").write_bytes(b"picture")
    version = page_version(client, w.app_id)
    next(w.folder.glob(pattern)).write_bytes(b"other")
    client.post(f"/job/{w.app_id}/pdf-ok", data={"version": version})
    assert sql_stage(w) == "pdf sent"
    assert "Check the current PDF" in client.get(f"/job/{w.app_id}").text


def test_the_real_package_shows_and_approves(real_world):
    w = real_world
    dash = Dashboard(root=w.root, db_path=w.db_path, runner=w.ps)
    client = TestClient(create_app(dash, allowed_hosts=["testserver"]), follow_redirects=False)
    html = client.get(f"/job/{w.app_id}").text
    assert "Example Co" in html and "Mobile Engineer" in html and 'name="change"' in html
    count = len(json.loads((w.folder / "proposal.json").read_text(encoding="utf-8"))["changes"])
    ticked = [str(n) for n in range(1, count + 1)]
    assert client.post(f"/job/{w.app_id}/approve", data={"version": page_version(client, w.app_id), "offered": str(count), "change": ticked}).status_code == 303
    assert ("build-application.ps1", ["-Id", w.app_id]) in w.ps.calls
    html = client.get(f"/job/{w.app_id}").text
    assert "Approved. The final PDF is built: check the page below" in html
    # The PDF is approved only after he has seen the final page on the card (bug of 2026-12-15).
    assert sql_stage(w) == "pdf sent"
    assert (w.folder / "answers.txt").is_file()
    (w.folder / "page-0115-1005.png").write_bytes(b"png")
    html = client.get(f"/job/{w.app_id}").text
    assert "Check the final PDF" in html and f'action="/job/{w.app_id}/pdf-ok"' in html
    assert client.post(f"/job/{w.app_id}/pdf-ok", data={"version": page_version(client, w.app_id)}).status_code == 303
    assert sql_stage(w) == "pdf approved"
    assert "PDF approved." in client.get(f"/job/{w.app_id}").text
    assert "Fill the form on your computer" in client.get("/").text
    assert client.post(f"/job/{w.app_id}/pdf-ok").status_code == 303  # twice: refused with a message
    assert "Not approved" in client.get(f"/job/{w.app_id}").text


def test_the_real_approve_applies_no_change_when_none_is_ticked(real_world):
    w = real_world
    dash = Dashboard(root=w.root, db_path=w.db_path, runner=w.ps)
    client = TestClient(create_app(dash, allowed_hosts=["testserver"]), follow_redirects=False)
    before = (w.folder / "resume.md").read_text(encoding="utf-8-sig")
    count = len(json.loads((w.folder / "proposal.json").read_text(encoding="utf-8"))["changes"])
    assert count >= 1
    client.post(f"/job/{w.app_id}/approve", data={"version": page_version(client, w.app_id), "offered": str(count)})
    proposal = json.loads((w.folder / "proposal.json").read_text(encoding="utf-8"))
    assert proposal["approved"] is True and proposal["approved_changes"] == []
    assert proposal["skipped_changes"] == list(range(1, count + 1))
    assert not APP_COMMENT.search((w.folder / "resume.md").read_text(encoding="utf-8-sig"))
    assert not APP_COMMENT.search(before)


def test_a_final_pdf_that_is_not_right_goes_back_to_the_review(real_world):
    w = real_world
    dash = Dashboard(root=w.root, db_path=w.db_path, runner=w.ps)
    client = TestClient(create_app(dash, allowed_hosts=["testserver"]), follow_redirects=False)
    base = (w.folder / "resume.md").read_bytes()
    approve_all(client, w)
    assert sql_stage(w) == "pdf sent" and APP_COMMENT.search((w.folder / "resume.md").read_text(encoding="utf-8-sig"))
    (w.folder / "page-0115-1005.png").write_bytes(b"png")
    (w.folder / "Jane-Doe-Resume.pdf").write_bytes(b"%PDF final")
    html = client.get(f"/job/{w.app_id}").text
    assert f'action="/job/{w.app_id}/back-to-review"' in html and "Not right: back to review" in html
    assert client.post(f"/job/{w.app_id}/back-to-review").status_code == 303
    assert sql_stage(w) == "proposal sent"
    assert not APP_COMMENT.search((w.folder / "resume.md").read_text(encoding="utf-8-sig"))
    assert (w.folder / "resume.md").read_bytes().split(b"\r\n", 1)[1] == base.split(b"\r\n", 1)[1]  # the base again
    assert not list(w.folder.glob("*.pdf")) and not list(w.folder.glob("page-*.png"))
    aside = next(w.folder.glob("old-build-*"))
    assert (aside / "Jane-Doe-Resume.pdf").read_bytes() == b"%PDF final"  # set aside, not deleted
    proposal = json.loads((w.folder / "proposal.json").read_text(encoding="utf-8"))
    assert proposal["approved"] is False and "approved_changes" not in proposal
    answers = json.loads((w.folder / "answers.json").read_text(encoding="utf-8"))
    assert answers["approved"] is False
    assert all(f["answer"].startswith(review.FILE_ANSWER) for f in answers["fields"] if f.get("kind") == "file")
    html = client.get(f"/job/{w.app_id}").text
    assert "Back to Review changes." in html and 'id="approve-button"' in html
    count = len(proposal["changes"])
    client.post(f"/job/{w.app_id}/approve", data={"version": page_version(client, w.app_id), "offered": str(count)})  # approve again, now without changes
    assert sql_stage(w) == "pdf sent"
    assert json.loads((w.folder / "proposal.json").read_text(encoding="utf-8"))["approved_changes"] == []
    client.post(f"/job/{w.app_id}/back-to-review")
    client.post(f"/job/{w.app_id}/back-to-review")  # twice: the second is refused, the job is at the review
    assert "Not sent back" in client.get(f"/job/{w.app_id}").text


def sql_stage(w):
    conn = db.connect(w.db_path)
    try:
        return conn.execute("SELECT stage FROM applications WHERE id = ?", (w.app_id,)).fetchone()[0]
    finally:
        conn.close()


# --- a job that waits for its posting text (`gigflow retry`) ---------------------------------------

def test_job_waiting_for_posting_text_shows_the_stage_and_the_retry_command(world):
    from gigflow.intake import NEXT_TEXT
    conn = db.connect(world.db_path)
    with conn:
        conn.execute("UPDATE applications SET stage = 'intake', next_action = ? WHERE id = ?", (NEXT_TEXT, OTHER))
    conn.close()
    client = make_client(world)[0]
    home = client.get("/").text
    assert '<span class="tag attention">Paste the posting text</span>' in home
    assert f"gigflow retry {OTHER}" in home
    assert f"gigflow retry {JOB}" not in home
    card = client.get(f"/job/{OTHER}").text
    assert "Paste the posting text" in card and f"gigflow retry {OTHER}" in card
    assert f"gigflow retry {JOB}" not in client.get(f"/job/{JOB}").text


# --- Review 2 and the records of a sent application (M4) ---------------------------------------------

def review2_for(w, *, dry_run=False):
    from gigflow import fill

    folder = fill.review_dir(w.db_path.parent, w.app_id)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "page-1.png").write_bytes(b"\x89PNG fake")
    pdf = next(w.folder.glob("*.pdf"))
    review = fill.Review2(w.app_id, "2026-01-15 11:00", "greenhouse", "https://job-boards.greenhouse.io/embed/job_app?for=x&token=1",
                          dry_run, str(pdf), submit="Submit application", screenshots=[str(folder / "page-1.png")],
                          consent=["I agree to the privacy policy"])
    review.fields = [fill.FieldResult("First Name", "text", True, "Jane", "Jane", "approved", "filled"),
                     fill.FieldResult("Why us?", "long", True, "Because.", "Becau", "approved", "mismatch", "cut")]
    review.stops = [{"kind": "file", "label": "Resume", "why": str(pdf)},
                    {"kind": "consent", "label": "I agree to the privacy policy", "why": "his click"},
                    {"kind": "captcha", "label": "reCAPTCHA", "why": "he solves it"}]
    fill.save_review(w.db_path.parent, review)


def approved_job(w):
    dash = Dashboard(root=w.root, db_path=w.db_path, runner=w.ps)
    client = TestClient(create_app(dash, allowed_hosts=["testserver"]), follow_redirects=False)
    approve_all(client, w)
    (w.folder / "page-0115-1005.png").write_bytes(b"png")
    client.post(f"/job/{w.app_id}/pdf-ok", data={"version": page_version(client, w.app_id)})
    return client


def approve_all(client, w):
    count = len(json.loads((w.folder / "proposal.json").read_text(encoding="utf-8"))["changes"])
    return client.post(f"/job/{w.app_id}/approve",
                       data={"version": page_version(client, w.app_id), "offered": str(count), "change": [str(n) for n in range(1, count + 1)]})


def test_review2_card_and_the_submitted_step_write_the_records(real_world):
    w = real_world
    client = approved_job(w)
    assert "gigflow fill " + w.app_id in client.get(f"/job/{w.app_id}").text
    review2_for(w)
    html = client.get(f"/job/{w.app_id}").text
    assert "Check the filled form" in html and "1 filled, 1 differ" in html and "I agree to the privacy policy" in html
    assert "reCAPTCHA" in html and "Submit application" in html and f'src="/job/{w.app_id}/r2/1.png"' in html
    assert client.get(f"/job/{w.app_id}/r2/1.png").status_code == 200
    assert client.get(f"/job/{w.app_id}/r2/2.png").status_code == 404
    assert f'action="/job/{w.app_id}/applied"' in html and "the filled form and the answers are kept with it" in html
    assert 'data-confirm="Did you click Submit on the form yourself, and did the site confirm it?"' in html
    assert client.post(f"/job/{w.app_id}/applied", data={"applied_on": "", "note": ""}).status_code == 303
    html = client.get(f"/job/{w.app_id}").text
    assert "Recorded as applied. Follow up on" in html and sql_stage(w) == "applied"
    conn = db.connect(w.db_path)
    applied_on, next_action = conn.execute("SELECT applied_on, next_action FROM applications").fetchone()
    conn.close()
    from datetime import date, timedelta
    assert applied_on == f"{date.today():%Y-%m-%d}" and next_action == f"follow up on {date.today() + timedelta(days=7):%Y-%m-%d}"
    row = tracker.read_rows(w.root / "applications" / "tracker.csv")[0]
    assert (row["Stage"], row["Applied on"], row["Next action"]) == ("applied", applied_on, next_action)
    kept = {p.name for p in (w.folder / "submitted").iterdir()}
    assert {"Jane-Doe-Resume.pdf", "answers.json", "answers.txt", "review2.json", "page-1.png"} <= kept
    assert "## Stage 3: submitted" in (w.folder / "notes.md").read_text(encoding="utf-8")
    assert client.post(f"/job/{w.app_id}/applied").status_code == 303  # twice: refused
    assert "Not recorded" in client.get(f"/job/{w.app_id}").text


def test_a_dry_run_review2_cannot_be_recorded(real_world):
    w = real_world
    client = approved_job(w)
    review2_for(w, dry_run=True)
    html = client.get(f"/job/{w.app_id}").text
    assert "practice run" in html and f'action="/job/{w.app_id}/submitted"' not in html
    client.post(f"/job/{w.app_id}/submitted")
    assert "Not recorded: This Review 2 is a dry run" in client.get(f"/job/{w.app_id}").text
    assert sql_stage(w) == "pdf approved"


def test_style_colours_come_from_tokens_defined_once_for_both_themes():
    css = (Path(__file__).resolve().parent.parent / "gigflow" / "web" / "static" / "style.css").read_text(encoding="utf-8")
    root, rules = css.split(":root[data-theme=\"light\"]", 1)
    tokens = dict(re.findall(r"--([\w-]+):\s*([^;]+);", root))
    used = set(re.findall(r"var\(--([\w-]+)\)", rules))
    local = set(re.findall(r"--([\w-]+):", rules))  # set by a component for its parts: --tone, --icon
    assert local <= {"tone", "tone-bg", "icon"}, local
    assert used <= set(tokens) | local, used - set(tokens) - local
    for name in ("text-1", "text-2", "text-3", "bg", "raised", "inset", "line", "accent",
                 "ok", "ok-bg", "attention", "attention-bg", "blocked", "blocked-bg", "info", "info-bg"):
        assert tokens[name].startswith("light-dark("), name  # one definition carries both themes
    assert ':root[data-theme="dark"] { color-scheme: dark; }' in css and "color-scheme: light dark" in root
    hard = re.findall(r"#[0-9a-fA-F]{3,6}\b", rules.split("/* --- text roles")[1])
    assert hard == [], hard  # no colour outside the tokens
    assert re.search(r"(?m)^h3, \.eyebrow", rules) and ".pill" not in rules and ".flash" not in rules


# --- error pages ------------------------------------------------------------------------------------

def test_an_unknown_job_gets_an_html_page_with_the_way_back(client):
    r = client.get("/job/2099-01-01-nobody-nothing-here")
    assert r.status_code == 404 and r.headers["content-type"].startswith("text/html")
    assert "This job is not in your queue." in r.text and '<a class="btn primary" href="/">Back to queue</a>' in r.text
    r = client.get("/nothing/here")
    assert r.status_code == 404 and "There is no page at this address." in r.text and "Back to queue" in r.text
    assert "Back to queue" in client.get(f"/job/{JOB}/f/final-pdf").text


def test_a_crash_gets_an_html_page_without_details(world, monkeypatch, caplog):
    client, _ = make_client(world)

    def boom(*a, **k):
        raise RuntimeError("Example Co secret detail")

    monkeypatch.setattr(data, "list_jobs", boom)
    with caplog.at_level(logging.DEBUG):
        r = client.get("/")
    assert r.status_code == 500 and r.headers["content-type"].startswith("text/html")
    assert "Something went wrong" in r.text and "Back to queue" in r.text and "secret" not in r.text
    assert "secret" not in caplog.text and "RuntimeError" in caplog.text


def test_pages_meet_the_phone_and_accessibility_basics(world):
    client, _ = make_client(world, token=TOKEN)
    login = client.get("/login").text
    assert '<label for="token"' in login and 'id="token"' in login
    css = (Path(__file__).resolve().parent.parent / "gigflow" / "web" / "static" / "style.css").read_text(encoding="utf-8")
    for rule in (".chip {", ".btn {", ".text-link {", ".back {", "details > summary {", ".brand {"):
        block = css[css.index(rule):css.index("}", css.index(rule))]
        assert "min-height: 44px" in block, rule
    assert ".job:focus-visible" in css and ".chip:focus-visible" in css



def test_theme_switch_is_applied_before_the_page_is_drawn(client):
    html = client.get("/").text
    head = html[:html.index("</head>")]
    assert '<script src="/static/theme-init.js"></script>' in head  # blocking: no defer, no flash of the wrong theme
    assert head.index('name="theme-color"') < head.index("theme-init.js") < head.index("style.css")
    assert '<meta name="color-scheme" content="light dark">' in head
    assert 'media="(prefers-color-scheme: dark)"' in head and "#1d4ed8" not in head
    assert '<fieldset class="theme" data-theme-switch hidden>' in html  # shown by the script, useless without it
    for value, name in (("system", "System"), ("light", "Light"), ("dark", "Dark")):
        assert f'<input type="radio" name="theme" value="{value}">' in html and f">{name}</span>" in html
    init = client.get("/static/theme-init.js").text
    assert "localStorage" in init and "data-theme" in init and "theme-color" in init
    js = client.get("/static/app.js").text
    assert 'removeItem("theme")' in js and '"storage"' in js and "prefers-color-scheme: dark" in js
