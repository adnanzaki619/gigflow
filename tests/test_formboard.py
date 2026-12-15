"""Finding the Greenhouse or Ashby board behind a company careers link (no network)."""

import subprocess

import pytest

from job_agent import formanswers as fa
from job_agent import formboard, intake

UUID = "11111111-2222-3333-4444-555555555555"
COMPANY_URL = "https://www.example-co.com/careers/job/android-developer_8222704003"


def target(text, url=COMPANY_URL, how="x"):
    return formboard.find_board(text, url, how)


def test_greenhouse_from_an_embedded_form_link():
    page = '<iframe src="https://boards.greenhouse.io/embed/job_app?for=exampleco&amp;token=4242"></iframe>'
    t = target(page)
    assert (t.url, t.board) == ("https://boards.greenhouse.io/exampleco/jobs/4242", "exampleco")


def test_greenhouse_from_a_board_link_and_the_api_link():
    assert target('<a href="https://job-boards.greenhouse.io/exampleco/jobs/77">Apply</a>').board == "exampleco"
    assert target('"https://boards-api.greenhouse.io/v1/boards/exampleco/jobs/77"').url.endswith("/exampleco/jobs/77")


def test_greenhouse_job_id_with_a_board_link_elsewhere_on_the_page():
    page = '<script src="https://boards.greenhouse.io/exampleco"></script> ... ?gh_jid=555'
    t = target(page)
    assert t.board == "exampleco" and t.url == "https://boards.greenhouse.io/exampleco/jobs/555"


def test_greenhouse_job_id_alone_goes_onto_the_company_link():
    t = target("<a href='/careers?gh_jid=555'>")
    assert t.url == COMPANY_URL + "?gh_jid=555" and t.board == "" and "guessed" in t.how


def test_greenhouse_job_id_of_the_structured_data():
    page = '<script type="application/ld+json">{"identifier":{"@type":"PropertyValue","name":"Example Co","value":"8222704003"}}</script>'
    t = target(page)
    assert t.url == COMPANY_URL + "?gh_jid=8222704003" and "guessed" in t.how


def test_ashby_from_a_link_and_from_a_job_id():
    assert target(f'<a href="https://jobs.ashbyhq.com/example-labs/{UUID}">').url == f"https://jobs.ashbyhq.com/example-labs/{UUID}"
    page = f'<script src="https://jobs.ashbyhq.com/api/x"></script><a href="https://jobs.ashbyhq.com/example-labs">x</a> ?ashby_jid={UUID}'
    assert target(page).url == f"https://jobs.ashbyhq.com/example-labs/{UUID}"


@pytest.mark.parametrize("page", ["", "<html>nothing</html>", '"identifier":{"value":"abc"}',
                                  "https://boards.greenhouse.io/embed/job_app?for=x"])
def test_nothing_found(page):
    assert target(page) is None


def test_a_name_from_a_page_cannot_carry_a_command():
    page = "https://boards.greenhouse.io/embed/job_app?for=a%20b%26c&token=1"
    assert target(page) is None


def test_links_that_name_the_board_are_left_to_the_tool(tmp_path):
    for url in ("https://boards.greenhouse.io/exampleco/jobs/4242", f"https://jobs.ashbyhq.com/org/{UUID}",
                "https://www.example-co.com/careers?gh_jid=9"):
        assert formboard.resolve(tmp_path, url, fetch=lambda u: pytest.fail("fetched")) is None


def test_saved_page_is_read_before_any_fetch(tmp_path):
    (tmp_path / "archive").mkdir()
    (tmp_path / "archive" / "post-page-1.html").write_text(
        '{"identifier":{"name":"Example Co","value":"8222704003"}}', encoding="utf-8")
    t = formboard.resolve(tmp_path, COMPANY_URL, fetch=lambda u: pytest.fail("fetched"))
    assert t.url.endswith("gh_jid=8222704003") and t.how.startswith("saved page")


def test_redirect_to_a_board_link(tmp_path):
    t = formboard.resolve(tmp_path, COMPANY_URL, fetch=lambda u: ("https://boards.greenhouse.io/exampleco/jobs/9", "<html/>"))
    assert t.url == "https://boards.greenhouse.io/exampleco/jobs/9" and t.how == "redirect"


def test_page_of_a_live_fetch(tmp_path):
    t = formboard.resolve(tmp_path, COMPANY_URL, fetch=lambda u: (u, f"x https://jobs.ashbyhq.com/org/{UUID}"))
    assert t.url.startswith("https://jobs.ashbyhq.com/org/")


def test_refused_or_failed_fetch_finds_nothing(tmp_path):
    def refused(u):
        raise intake.PageRefused(u, 403)

    assert formboard.resolve(tmp_path, COMPANY_URL, fetch=refused) is None
    assert formboard.resolve(tmp_path, COMPANY_URL, fetch=lambda u: (_ for _ in ()).throw(intake.IntakeError("x"))) is None


def test_the_form_tool_gets_the_resolved_link(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(fa, "fetch_form", lambda root, url, board: calls.append((url, board)) or (0, "form"))
    run = fa.board_runner(tmp_path, find=lambda folder, url: formboard.FormTarget("https://boards.greenhouse.io/b/jobs/1", "b", "x"))
    assert run(tmp_path, COMPANY_URL, "") == (0, "form")
    assert calls == [("https://boards.greenhouse.io/b/jobs/1", "b")]
    assert run(tmp_path, COMPANY_URL, "mine") == (0, "form") and calls[-1][1] == "mine"  # his --board wins


def test_a_wrong_guess_falls_back_to_the_original_link(tmp_path, monkeypatch):
    calls = []

    def fetch_form(root, url, board):
        calls.append(url)
        return (1, "The Greenhouse board name is not known") if "gh_jid" in url else (2, "does not know the job board")

    monkeypatch.setattr(fa, "fetch_form", fetch_form)
    run = fa.board_runner(tmp_path, find=lambda folder, url: formboard.FormTarget(url + "?gh_jid=5", "", "x"))
    assert run(tmp_path, COMPANY_URL, "") == (2, "does not know the job board")
    assert calls == [COMPANY_URL + "?gh_jid=5", COMPANY_URL]


def test_nothing_found_runs_the_tool_once(tmp_path, monkeypatch):
    calls = []
    monkeypatch.setattr(fa, "fetch_form", lambda root, url, board: calls.append(url) or (2, "x"))
    assert fa.board_runner(tmp_path, find=lambda f, u: None)(tmp_path, COMPANY_URL, "") == (2, "x")
    assert calls == [COMPANY_URL]


def test_the_form_step_uses_the_lookup_by_default(tmp_path, monkeypatch):
    """run_answers without a test runner goes through board_runner, with the saved page of the job folder."""
    (tmp_path / "archive").mkdir()
    (tmp_path / "archive" / "post-page-1.html").write_text(
        '"identifier":{"name":"Example Co","value":"8222704003"}', encoding="utf-8")
    seen = []

    def fake_run(cmd, **kw):
        seen.append(cmd)
        return subprocess.CompletedProcess(cmd, 0, "form", "")

    (tmp_path / "tools").mkdir()
    (tmp_path / "tools" / "show-form.ps1").write_text("# tool", encoding="utf-8")
    monkeypatch.setattr(fa.subprocess, "run", fake_run)
    assert fa.board_runner(tmp_path)(tmp_path, COMPANY_URL, "") == (0, "form")
    assert seen[0][-2:] == ["-Url", COMPANY_URL + "?gh_jid=8222704003"]
