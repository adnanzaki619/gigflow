import csv
import io
import json
import sqlite3
import subprocess
import urllib.error
import urllib.request
from datetime import date

import pytest

from job_agent import db, intake, tracker
from job_agent.config import load_settings

DAY = date(2026, 1, 15)
JOB_ID = "11111111-2222-3333-4444-555555555555"
ASHBY_URL = f"https://jobs.ashbyhq.com/example-labs/{JOB_ID}"
GH_URL = "https://boards.greenhouse.io/exampleco/jobs/4242"


class FakeTools:
    """Stands in for powershell: does what the two tools do, with made-up files."""

    def __init__(self, root):
        self.root = root
        self.calls = []
        self.archive_exit = 0

    def add_tracker_row(self, params):
        """What the tool does: a row with the variant, stage analysis and the next action of a ready job."""
        path = self.root / "applications" / "tracker.csv"
        rows = tracker.read_rows(path) if path.is_file() else []
        if any(r["ID"] == params["Id"] for r in rows):
            return
        row = {h: "" for h in tracker.HEADER}
        row.update({"ID": params["Id"], "Company": params.get("Company", ""), "Variant": params["Variant"],
                    "Stage": "analysis", "Next action": "send the proposal to Adnan"})
        rows.append(row)
        out = io.StringIO()
        w = csv.writer(out, quoting=csv.QUOTE_ALL, lineterminator="\r\n")
        w.writerow(tracker.HEADER)
        w.writerows([[r[h] for h in tracker.HEADER] for r in rows])
        path.write_bytes(out.getvalue().encode("utf-8"))

    def __call__(self, cmd, **kwargs):
        script = cmd[cmd.index("-File") + 1]
        rest = cmd[cmd.index("-File") + 2 :]
        params = {k.lstrip("-"): v for k, v in zip(rest[::2], rest[1::2])}
        self.calls.append((script, params))
        folder = self.root / "applications" / "jobs" / params["Id"]
        if script.endswith("new-application.ps1"):
            folder.mkdir(parents=True, exist_ok=True)
            self.add_tracker_row(params)
            posting = folder / "posting.md"
            if not posting.exists():
                posting.write_text(f"# Job post\n\n- URL: {params['Url']}\n\n{intake.PLACEHOLDER}\n", encoding="utf-8")
            return subprocess.CompletedProcess(cmd, 0, "made\n", "")
        if not self.archive_exit:
            (folder / "archive").mkdir(exist_ok=True)
            (folder / "archive" / "post-page-1.html").write_text("<html></html>", encoding="utf-8")
        return subprocess.CompletedProcess(cmd, self.archive_exit, "saved\n", "boom")


@pytest.fixture
def root(tmp_path):
    tools = tmp_path / "tools"
    tools.mkdir()
    for name in ("new-application.ps1", "archive-posting.ps1"):
        (tools / name).write_text("", encoding="utf-8")
    return tmp_path


@pytest.fixture
def tools(root, monkeypatch):
    fake = FakeTools(root)
    monkeypatch.setattr(intake.subprocess, "run", fake)
    return fake


@pytest.fixture
def web(monkeypatch):
    """url -> page text; anything else fails like a network error."""
    pages = {}

    def fake(url):
        if url not in pages:
            raise intake.IntakeError(f"Could not read {url}")
        if isinstance(pages[url], Exception):
            raise pages[url]
        return pages[url]

    monkeypatch.setattr(intake, "fetch_text", fake)
    return pages


def ashby_board(**job):
    base = {"id": JOB_ID, "title": "Mobile Engineer", "location": "Remote", "descriptionPlain": "Build apps."}
    return json.dumps({"jobs": [{**base, **job}]})


def test_ashby_intake(conn, root, tools, web):
    web["https://api.ashbyhq.com/posting-api/job-board/example-labs"] = ashby_board()
    result = intake.intake(conn, root, ASHBY_URL, day=DAY)
    assert result.application_id == "2026-01-15-example-labs-mobile-engineer"
    assert result.has_text and result.messages == []
    assert "Build apps." in (result.folder / "posting.md").read_text(encoding="utf-8")
    assert [c[1]["Id"] for c in tools.calls] == [result.application_id] * 2
    assert tools.calls[0][1]["Variant"] == "android"
    row = conn.execute("SELECT a.stage, p.company, p.location FROM applications a JOIN postings p ON p.id = a.posting_id").fetchone()
    assert tuple(row) == ("intake", "Example Labs", "Remote")


def test_greenhouse_text_is_unescaped(conn, root, tools, web):
    web["https://boards-api.greenhouse.io/v1/boards/exampleco/jobs/4242"] = json.dumps(
        {"title": "Backend Dev", "company_name": "Example Co", "location": {"name": "Toronto"},
         "content": "&lt;p&gt;We ship.&lt;/p&gt;&lt;ul&gt;&lt;li&gt;Kotlin &amp;amp; SQL&lt;/li&gt;&lt;/ul&gt;"})
    result = intake.intake(conn, root, GH_URL, variant="software", day=DAY)
    text = (result.folder / "posting.md").read_text(encoding="utf-8")
    assert "We ship." in text and "- Kotlin & SQL" in text and "<p>" not in text


def test_other_site_marks_the_text_step(conn, root, tools, web):
    url = "https://careers.example.com/jobs/7"
    web[url] = "<html><head><title>QA Engineer</title></head></html>"
    result = intake.intake(conn, root, url, company="Example", day=DAY)
    assert not result.has_text
    assert intake.TODO_TEXT in (result.folder / "posting.md").read_text(encoding="utf-8")


def test_unknown_company_stops_before_any_tool(conn, root, tools, web):
    with pytest.raises(intake.IntakeError, match="--company"):
        intake.intake(conn, root, "https://careers.example.com/jobs/7", day=DAY)
    assert tools.calls == []


def test_same_link_twice_and_same_name_other_link(conn, root, tools, web):
    args = {"company": "Example", "title": "Dev", "day": DAY}
    first = intake.intake(conn, root, "https://example.com/a", **args)
    again = intake.intake(conn, root, "https://example.com/a", **args)
    other = intake.intake(conn, root, "https://example.com/b", **args)
    assert first.application_id == again.application_id
    assert other.application_id == first.application_id + "-2"
    assert conn.execute("SELECT COUNT(*) FROM applications").fetchone()[0] == 2


def test_archive_failure_is_a_note(conn, root, tools, web):
    tools.archive_exit = 1
    result = intake.intake(conn, root, "https://example.com/a", company="Example", title="Dev", day=DAY)
    assert any("archive-posting.ps1 failed" in m for m in result.messages)
    assert any("raw page" in m for m in result.messages)


@pytest.mark.parametrize("url", ["file:///c:/secret", "-Url", "example.com/job"])
def test_only_web_links(conn, root, tools, web, url):
    with pytest.raises(intake.IntakeError):
        intake.intake(conn, root, url, company="Example", title="Dev")
    assert tools.calls == []


def test_tool_values_cannot_look_like_parameters(root, monkeypatch):
    seen = []
    monkeypatch.setattr(intake.subprocess, "run", lambda cmd, **kw: seen.append(cmd) or subprocess.CompletedProcess(cmd, 0, "", ""))
    intake.run_tool(root / "x.ps1", Title="-Id bad\nvalue", Location="")
    assert seen[0][-2:] == ["-Title", "Id bad value"]


def test_id_fits_the_tool_limit():
    app_id = intake.make_id(DAY, "Exemple \u00c9clair", "Very " * 40, "-2")
    assert len(app_id) <= 81 and app_id.startswith("2026-01-15-exemple-eclair-very") and app_id.endswith("-2")


def test_old_database_gets_the_intake_stage(tmp_path):
    path = tmp_path / "old.sqlite3"
    old = sqlite3.connect(path)
    old.executescript(db.SCHEMA.replace("'intake', ", ""))
    old.execute("INSERT INTO postings (id, company, title) VALUES ('a', 'c', 't')")
    old.execute("INSERT INTO applications (id, posting_id, stage) VALUES ('a', 'a', 'applied')")
    old.execute("INSERT INTO events (application_id, kind) VALUES ('a', 'imported')")
    old.commit()
    old.close()
    conn = db.connect(path)
    with conn:
        conn.execute("UPDATE applications SET stage = 'intake' WHERE id = 'a'")
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []
    conn.close()


def test_job_search_root_setting(tmp_path):
    data, root, cfg = tmp_path / "data", tmp_path / "root", tmp_path / "c.toml"
    data.mkdir()
    root.mkdir()
    cfg.write_text(f'data_dir = "{data.as_posix()}"\njob_search_root = "{root.as_posix()}"\n', encoding="utf-8")
    assert load_settings(env={}, config_file=cfg).job_search_root == root.resolve()
    # Temporary data from the environment never picks up the workspace named in the file.
    assert load_settings(env={"JOB_AGENT_DATA": str(data)}, config_file=cfg).job_search_root is None


PAGE = """<html><head><title>Job</title><style>p {color: red}</style></head><body>
<nav><ul><li>Home link</li></ul></nav>
<script>var hidden = "<p>no</p>";</script>
<h1>QA Engineer</h1>
<h2>What you
    will do</h2>
<ul><li><p>Test the <b>mobile</b> app</p></li><li></li><li>Write reports</li></ul>
<p>%s</p>
</body></html>"""
LONG = "We build tools for made-up teams. " * 20


def test_html_to_text_keeps_headings_and_lists():
    text = intake.html_to_text(PAGE % "End.")
    assert "### QA Engineer" in text and "### What you will do" in text
    assert "- Test the mobile app\n" in text and "- Write reports" in text
    assert "Home link" not in text and "hidden" not in text and "color" not in text
    assert "\n-\n" not in text


def test_other_site_takes_the_text_of_the_saved_page(conn, root, tools, web, monkeypatch):
    def archive_with_text(cmd, **kwargs):
        done = tools(cmd, **kwargs)
        for page in root.glob("applications/jobs/*/archive/post-page-1.html"):
            page.write_text(PAGE % LONG, encoding="utf-8")
        return done

    monkeypatch.setattr(intake.subprocess, "run", archive_with_text)
    result = intake.intake(conn, root, "https://careers.example.com/jobs/7", company="Example", title="QA", day=DAY)
    text = (result.folder / "posting.md").read_text(encoding="utf-8")
    assert result.has_text and "- Write reports" in text and intake.TODO_TEXT not in text
    assert any("saved page" in m for m in result.messages)


def test_saved_text_replaces_an_earlier_todo_line(root):
    posting = root / "posting.md"
    posting.write_text(f"# Job post\n\n{intake.TODO_TEXT}\n", encoding="utf-8")
    intake._write_text(posting, "The text.")
    assert "The text." in posting.read_text(encoding="utf-8")
    assert intake.TODO_TEXT not in posting.read_text(encoding="utf-8")


def test_nearly_empty_saved_page_counts_as_no_text(tmp_path):
    (tmp_path / "archive").mkdir()
    (tmp_path / "archive" / "post-page-1.html").write_text("<div id=app></div><p>Loading</p>", encoding="utf-8")
    assert intake.saved_page_text(tmp_path) == ""


# --- a site that refuses the page fetch ----------------------------------------------------------

REFUSED_URL = "https://careers.example.com/jobs/405"


def tracker_row(root, app_id):
    return next(r for r in tracker.read_rows(root / "applications" / "tracker.csv") if r["ID"] == app_id)


def test_refused_page_stops_cleanly_and_asks_for_the_text(conn, root, tools, web):
    web[REFUSED_URL] = intake.PageRefused(REFUSED_URL, 405, "Method Not Allowed")
    result = intake.intake(conn, root, REFUSED_URL, company="Example", title="Dev", day=DAY)
    assert not result.has_text and result.refused
    assert any("HTTP 405" in m for m in result.messages)
    assert any("posting text needed: paste the text of the post into" in m for m in result.messages)
    # Nothing else is tried against the site: only the folder tool ran, not the page archiver.
    assert [c[0].rsplit("\\", 1)[-1].rsplit("/", 1)[-1] for c in tools.calls] == ["new-application.ps1"]
    assert intake.TODO_TEXT in (result.folder / "posting.md").read_text(encoding="utf-8")


def test_refusal_does_not_change_the_request_headers(monkeypatch):
    seen = []

    def fake(request, timeout=0):
        seen.append(dict(request.header_items()))
        raise urllib.error.HTTPError(request.full_url, 403, "Forbidden", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", fake)
    with pytest.raises(intake.PageRefused) as caught:
        intake.fetch_page(REFUSED_URL)
    assert caught.value.status == 403 and "HTTP 403" in str(caught.value)
    assert seen == [{"User-agent": intake.USER_AGENT}]  # asked once, with the plain agent name, never again


def test_network_error_is_not_a_refusal(monkeypatch):
    with pytest.raises(intake.IntakeError) as caught:
        intake.fetch_page(REFUSED_URL)
    assert not isinstance(caught.value, intake.PageRefused)


def test_failed_intake_leaves_no_misleading_row(conn, root, tools, web):
    web[REFUSED_URL] = intake.PageRefused(REFUSED_URL, 403)
    result = intake.intake(conn, root, REFUSED_URL, company="Example", title="Dev", day=DAY)
    row = tracker_row(root, result.application_id)
    assert (row["Variant"], row["Stage"], row["Next action"]) == ("", "intake", "posting text needed")
    app = conn.execute("SELECT variant, stage, next_action FROM applications").fetchone()
    assert tuple(app) == ("", "intake", "posting text needed")
    # The base resume copy is still the default one; that is only the file, not a choice.
    assert tools.calls[0][1]["Variant"] == "android"


def test_intake_with_text_has_no_variant_before_the_fit_check(conn, root, tools, web):
    web["https://api.ashbyhq.com/posting-api/job-board/example-labs"] = ashby_board()
    result = intake.intake(conn, root, ASHBY_URL, day=DAY)
    row = tracker_row(root, result.application_id)
    assert row["Variant"] == "" and row["Next action"] == "send the proposal to Adnan"
    assert conn.execute("SELECT variant FROM applications").fetchone()[0] == ""


def test_a_variant_that_he_gives_is_recorded(conn, root, tools, web):
    web[REFUSED_URL] = intake.PageRefused(REFUSED_URL, 403)
    result = intake.intake(conn, root, REFUSED_URL, variant="ai", company="Example", title="Dev", day=DAY)
    assert tracker_row(root, result.application_id)["Variant"] == "ai"
    assert tools.calls[0][1]["Variant"] == "ai"
    assert intake.variant_choice(result.folder) == "ai"
    with pytest.raises(intake.IntakeError):
        intake.intake(conn, root, REFUSED_URL, variant="web", company="Example", title="Dev")


def test_second_intake_of_the_same_link_keeps_the_row(conn, root, tools, web):
    web[REFUSED_URL] = intake.PageRefused(REFUSED_URL, 403)
    first = intake.intake(conn, root, REFUSED_URL, company="Example", title="Dev", day=DAY)
    tracker.update_row(root / "applications" / "tracker.csv", first.application_id, {"Variant": "software"})
    intake.intake(conn, root, REFUSED_URL, company="Example", title="Dev", day=DAY)
    assert tracker_row(root, first.application_id)["Variant"] == "software"


def test_post_text_missing(tmp_path):
    posting = tmp_path / "posting.md"
    posting.write_text(f"# Job\n\n## Text of the post\n\n{intake.TODO_TEXT}\n", encoding="utf-8")
    assert intake.post_text_missing(posting)
    posting.write_text("# Job\n\n## Text of the post\n\n\n", encoding="utf-8")
    assert intake.post_text_missing(posting)
    posting.write_text("# Job\r\n\r\n## Text of the post\r\n\r\nWe build apps.\r\n", encoding="utf-8")
    assert not intake.post_text_missing(posting) and intake.post_text_missing(posting, 200)
