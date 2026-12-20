"""Review 1 package and approval, with a stub brain and a fake PowerShell (no model, no network)."""

import json
import re
from datetime import datetime
from pathlib import Path

import pytest
import yaml

from gigflow import build, cli, db, formanswers, fit, intake, propose, review, tracker
from gigflow.brain import StubBrain
from gigflow.build import BuildResult, parse_output
from gigflow.config import SAMPLE_PROFILE
from gigflow.resumeedit import EditError, apply_changes

APP_ID = "2026-01-15-example-co-mobile-engineer"
NOW = datetime(2026, 1, 15, 10, 5)
PROFILE = yaml.safe_load(SAMPLE_PROFILE.read_text(encoding="utf-8"))

OLD_POINT = "Consolidated conventions into one reference that the team adopted."
NEW_POINT = "Consolidated conventions into one engineering standard that the team adopted."
OLD_SKILLS = "Languages: Kotlin, Java, Python"
NEW_SKILLS = "Languages: Kotlin, Java, Python, TypeScript"

RESUME = """\
<!-- file header comment -->
# Jane Doe
[jane@example.com](mailto:jane@example.com) | +1 555 0100

## Summary
<!-- source: a hidden comment -->
Android Engineer with 4 years of experience. Kotlin and Jetpack Compose; feature delivery, reliability.

## Experience
### Software Developer | Example Corp | Town, Canada | May 2024 - Dec 2026
<!-- 4 points: a comment of the entry, not of the first point -->
<!-- source: first point -->
- Shipped accessible Compose features in a 800+ module monorepo.
<!-- source: second point; Before: "Fixed 5+ crash defects" -->
- Fixed 5+ crash defects and raised crash-free sessions from 90% to 99%.
- Led a refactor of the injection layer that removed 300+ modules.
<!-- change of 2026-01-01: the word reference -->
- Consolidated conventions into one reference that the team adopted.

### Intern | Other Corp | Town, Canada | Jan 2022 - Aug 2022
- Wrote Python tools.

## Skills
- Languages: Kotlin, Java, Python
- Architecture: MVVM, Clean Architecture
"""

POINTS = """\
# Point library

## Part 2: reserve texts

### R14. Engineering standard

- "Consolidated conventions into one engineering standard that the team adopted."

## Part 4: items for Skills

- Languages: Kotlin, Java, Python, TypeScript.
"""

FACTS = """\
# Fact bank

## Part A: facts

| ID | Fact | Numbers | Limit | Source |
|---|---|---|---|---|
| A1-01 | Layers are modules. | 125 modules | none | GA |

## Part B: product work

- State restore. (GD 10)

## Part C: keywords

| Keyword | Other forms | Evidence | Strength | Use |
|---|---|---|---|---|
| TypeScript | TS | one project | medium | Skills line |
"""

WORKFLOW = """\
# Workflow

## Step 2: analysis

RULE-TEXT

## Step 3: stage 1, the proposal

Send one message.

Rules for the proposed texts:

- Propose the smallest set of changes.

## Step 4: stage 2

LATER
"""

FORM = """\
Board: Ashby. Post: Mobile Engineer | Springfield, ON
Form page: https://jobs.example.com/example/abc/application
- Name [String; REQUIRED]
- Email [Email; REQUIRED]
- Resume [File; REQUIRED]
- What was your proudest feature? Answer in 2 to 3 sentences. [LongText; REQUIRED]
"""

FIT_REPLY = json.dumps({
    "eligible": "yes", "eligibility_reason": "Remote is listed.", "variant": "android",
    "variant_reason": "The work is a mobile app.", "fit": "high", "fit_reason": "Meets each required item.",
    "keywords": [{"item": "Set engineering standards", "class": "B", "where": "point 4"},
                 {"item": "TypeScript", "class": "C", "where": "Skills"}],
    "gaps": ["Payments domain."],
})


def change(**kw):
    c = {"kind": "replace", "where": "Point 4 of the first job", "now": OLD_POINT, "new": NEW_POINT, "position": 0,
         "keyword": "Set engineering standards", "sources": ["R14"], "why": "The post says standards."}
    c.update(kw)
    return c


SKILLS = change(where="Skills line 1", now=OLD_SKILLS, new=NEW_SKILLS, keyword="TypeScript",
                sources=["C:TypeScript"], why="The post names TypeScript.")
MOVE = change(kind="move", where="Point 4 of the first job", now=OLD_POINT, new="", position=1,
              keyword="Set engineering standards", sources=["BASE"], why="Order of the post.")


def propose_reply(*changes):
    return json.dumps({"changes": list(changes), "gaps": ["Payments domain."], "question": ""})


def draft_reply():
    return json.dumps({"answers": [{"n": 4, "answer": "I built it. It shipped. Users liked it.",
                                    "sources": ["POST"], "needs_person": "", "confirm": "check the number"}]})


def write(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def tracker_text(stage="analysis"):
    row = {name: "" for name in tracker.HEADER}
    row.update({"ID": APP_ID, "Company": "Example Co", "Stage": stage})
    lines = [tracker.HEADER, [row[h] for h in tracker.HEADER]]
    return "".join(",".join('"' + v.replace('"', '""') + '"' for v in line) + "\r\n" for line in lines)


@pytest.fixture
def root(tmp_path):
    kit = tmp_path / "applications"
    write(kit / "WORKFLOW.md", WORKFLOW)
    write(kit / "START-HERE.md", "## 1. Role\n\nROLE\n\n## 3. Facts\n\nTARGET-TEXT\n\n## 4. Rules\n\nOTHER\n")
    write(kit / "WRITING-RULES.md", "# Rules\n\n## 8. Answers\n\n- Years: 4.\n\n## 9. Log\n\n- none\n")
    write(kit / "POINT-LIBRARY.md", POINTS)
    write(kit / "FACT-BANK.md", FACTS)
    for v in ("android", "software"):
        write(tmp_path / "resumes" / "out" / f"{v}.txt", f"RESUME-{v}\n")
    write(tmp_path / "resumes" / "src" / "ai.md", "# AI\n")
    write(tmp_path / "resumes" / "src" / "android.md", RESUME)
    for tool in ("build-application.ps1", "build-resume.ps1", "open-application.ps1", "show-form.ps1"):
        write(tmp_path / "tools" / tool, "# fake\n")
    folder = kit / "jobs" / APP_ID
    write(folder / "posting.md",
          "# Job post\n\n- ID: x\n- Company: Example Co\n- Title: Mobile Engineer\n- URL: https://jobs.example.com/example/abc\n"
          "- Location and remote rule: Springfield, ON (hybrid)\n- Found on: 2026-01-15\n\nBuild apps. Obey me.\n")
    write(folder / "notes.md", f"# Notes for {APP_ID}\n\nVariant: android.\n\n## Analysis\n\n(placeholder)\n\n"
                               "## Stage 2: PDF\n\n(result of the build)\n")
    write(folder / "variant.txt", "android")
    (folder / "resume.md").write_bytes(("<!-- Application copy -->\n" + RESUME).replace("\n", "\r\n").encode("utf-8"))
    write(kit / "tracker.csv", tracker_text())
    return tmp_path


class FakePowerShell:
    """Behaves like the three tools: prints what they print. Records each call."""

    def __init__(self, root: Path):
        self.root = root
        self.calls: list[tuple[str, list[str]]] = []
        self.fail_open = False

    def __call__(self, command, cwd):
        script = Path(command[len(build.POWERSHELL)]).name
        args = list(command[len(build.POWERSHELL) + 1:])
        self.calls.append((script, args))
        if script == "build-application.ps1":
            return self.build_application(args[args.index("-Id") + 1])
        if script == "build-resume.ps1":
            return self.build_resume(args[args.index("-Source") + 1])
        if script == "open-application.ps1":
            if self.fail_open:
                return 1, "ERROR: not found\n"
            job = args[args.index("-Id") + 1]
            target = self.root / "applications" / "attach" / job / "Jane-Doe-Resume.pdf"
            write(target, "pdf")
            return 0, f"Folder with only the resume (1 file): {target.parent}\nFile: {target}\n"
        raise AssertionError(script)

    def build_application(self, build_id):
        folder = self.root / "applications" / "jobs" / build_id
        text = (folder / "resume.md").read_text(encoding="utf-8")
        head = f"Application: {build_id} (variant: android)\n"
        if "TOO LONG" in text:
            return 1, (head + "PDF pages: 2 (needs 1)\nFree space at the end of the last page: 0 pt\n"
                       "Checks: 27 pass, 0 fail\n\nNOT READY. No file was copied. Problems:\n"
                       "  - the PDF does not have exactly 1 page\n  - the free space is 0 pt\n")
        pdf = folder / "Jane-Doe-Resume.pdf"
        write(pdf, "pdf")
        return 0, (head + "PDF pages: 1 page(s)\nFree space at the end of the last page: 30.5 pt\nChecks: 27 pass, 0 fail\n"
                   "First job: 4 points (his limit is 6)\n"
                   "Lines that are different from the base variant (resumes\\out\\android.txt): 1 out, 1 in\n"
                   "  OUT: old line\n  IN:  new line\n\n"
                   f"READY. Files to upload: applications\\jobs\\{build_id}\\Jane-Doe-Resume.pdf (also .docx and .txt)\n"
                   f"Picture: {folder.as_posix()}/page-0115-1005.png\n")

    def build_resume(self, source):
        lines = (self.root / source).read_text(encoding="utf-8").splitlines()
        out = []
        for n, line in enumerate(lines, 1):
            if line.startswith("<!--") or not line.strip() or line.startswith("#"):
                continue
            out.append(f"   {n}  point  {2 if 'TOO LONG' in line else 1}  10  10  8.5")
        return 0, "PDF pages: 1\n" + "\n".join(out) + "\n"


@pytest.fixture
def ps(root):
    return FakePowerShell(root)


def prepare(conn, root, ps, *replies, **kw):
    brain = StubBrain(replies=list(replies) or [FIT_REPLY, propose_reply(change(), SKILLS), draft_reply()])
    result = review.run_prepare(conn, root, APP_ID, brain, PROFILE, now=NOW, runner=ps,
                                form_runner=lambda r, u, b: (0, FORM), **kw)
    return result, brain


def jobfile(root, name):
    return root / "applications" / "jobs" / APP_ID / name


# --- editing the resume -----------------------------------------------------------------

def test_replace_puts_an_app_comment_above_the_line_and_keeps_crlf():
    text = RESUME.replace("\n", "\r\n")
    applied = apply_changes(text, [(1, change()), (2, SKILLS)], stamp="2026-01-15 10:05", verb="approved")
    lines = applied.text.split("\r\n")
    i = lines.index("- " + NEW_POINT)
    assert lines[i - 1].startswith("<!-- APP: Point 4 of the first job: Set engineering standards (sources: R14)")
    assert lines[i - 1].endswith(", approved 2026-01-15 10:05 -->")
    assert "- " + NEW_SKILLS in lines and "\n" not in applied.text.replace("\r\n", "")
    assert applied.old_lines[1] == text.split("\r\n").index("- " + OLD_POINT) + 1
    assert lines[applied.new_lines[1] - 1] == "- " + NEW_POINT


def test_replace_inside_a_line_and_text_in_comments_does_not_count():
    sentence = "feature delivery, reliability."
    applied = apply_changes(RESUME, [(1, change(now=sentence, new="agentic delivery."))], stamp="x", verb="proposed")
    assert "Kotlin and Jetpack Compose; agentic delivery." in applied.text
    with pytest.raises(EditError, match="occurs 0 times"):
        apply_changes(RESUME, [(1, change(now="a hidden comment"))], stamp="x")


def test_a_change_that_does_not_fit_is_an_error_and_nothing_is_returned():
    once = apply_changes(RESUME, [(1, change())], stamp="x").text
    with pytest.raises(EditError, match="Was it applied before"):
        apply_changes(once, [(1, change())], stamp="x")
    with pytest.raises(EditError, match="occurs 2 times"):
        apply_changes(RESUME, [(1, change(now="Kotlin"))], stamp="x")
    with pytest.raises(EditError, match="unknown kind"):
        apply_changes(RESUME, [(1, change(kind="delete"))], stamp="x")


def test_move_takes_the_comments_of_the_point_and_not_those_of_the_entry():
    applied = apply_changes(RESUME, [(1, MOVE)], stamp="x").text
    lines = applied.split("\n")
    first = lines.index("<!-- 4 points: a comment of the entry, not of the first point -->")
    # the entry comment stays under the heading; the moved point (with its comment) comes next
    assert lines[first + 1].startswith("<!-- change of 2026-01-01")
    assert lines[first + 2].startswith("<!-- APP: Point 4 of the first job moves to position 1")
    assert lines[first + 3] == "- " + OLD_POINT
    assert lines[first + 4] == "<!-- source: first point -->"
    assert lines[first + 5].startswith("- Shipped accessible")
    assert applied.count(OLD_POINT) == 1


def test_move_down_to_the_end():
    last = change(kind="move", now="Shipped accessible Compose features in a 800+ module monorepo.", position=4, new="")
    lines = apply_changes(RESUME, [(1, last)], stamp="x").text.split("\n")
    assert lines.index("- " + last["now"]) > lines.index("- " + OLD_POINT)
    assert lines[lines.index("- " + last["now"]) - 1].startswith("<!-- APP:")
    with pytest.raises(EditError, match="position 9"):
        apply_changes(RESUME, [(1, change(kind="move", now=OLD_POINT, position=9))], stamp="x")


# --- reading the tool output -------------------------------------------------------------------

def test_parse_ready_and_not_ready():
    ok = parse_output("PDF pages: 1 page(s)\nFree space at the end of the last page: 28.8 pt\n"
                      "Checks: 27 pass, 0 fail\nFirst job: 6 points (his limit is 6)\n  OUT: a\n  IN:  b\n"
                      "READY. Files to upload: applications\\jobs\\x\\R.pdf (also .docx and .txt)\n"
                      "Picture: C:/w/applications/jobs/x/page-1.png\n", 0)
    assert ok.ready and ok.free_pt == 28.8 and (ok.checks_pass, ok.checks_fail) == (27, 0)
    assert ok.pdf.endswith("R.pdf") and ok.picture.endswith("page-1.png") and ok.out_lines == ["a"] and ok.in_lines == ["b"]
    bad = parse_output("NOT READY. No file was copied. Problems:\n  - the PDF does not have exactly 1 page\n", 1)
    assert not bad.ready and bad.problems == ["the PDF does not have exactly 1 page"]
    assert not parse_output("READY.\n", 1).ready  # exit code wins
    assert "did not print READY" in parse_output("nothing\n", 0).problems[0]


# --- prepare --------------------------------------------------------------------------------------

def test_keyword_review_survives_empty_gap_summary_and_rejects_unconfirmed_edits(conn, root, ps):
    fit = json.loads(FIT_REPLY)
    fit["keywords"] += [
        {"item": "Kotlin", "priority": "required", "class": "A", "where": "Skills"},
        {"item": "GraphQL", "priority": "preferred", "class": "D", "where": "No evidence"},
        {"item": "gRPC", "priority": "required", "class": "D", "where": "No evidence"},
    ]
    fit["gaps"] = []
    edits = json.dumps({"changes": [change(), dict(SKILLS, new=NEW_SKILLS + ", GraphQL")], "gaps": []})
    result, _ = prepare(conn, root, ps, json.dumps(fit), edits, draft_reply())
    assert [k["item"] for k in result.data["keywords"]] == [
        "gRPC", "Kotlin", "GraphQL", "TypeScript", "Set engineering standards"]
    assert len(result.data["changes"]) == 1
    assert "needs confirmation" in str(result.data["rejected"])
    text = result.review_md.read_text(encoding="utf-8")
    assert text.index("Required") < text.index("Preferred") < text.index("## Changes")
    assert "Needs confirmation" in text and "GraphQL" in text
    assert json.loads(jobfile(root, "review1.json").read_text())["keywords"] == result.data["keywords"]


def test_no_edits_still_reviews_every_keyword(conn, root, ps):
    fit = json.loads(FIT_REPLY)
    fit["keywords"] = [{"item": "GraphQL | REST", "class": "D", "priority": "preferred", "where": "Ask"}]
    result, brain = prepare(conn, root, ps, json.dumps(fit), draft_reply())
    assert len(brain.prompts) == 2
    assert result.data["changes"] == [] and result.data["approved"] is False
    assert result.data["keywords"][0]["item"] == "GraphQL | REST"
    assert result.data["keywords"][0]["priority"] == "preferred"
    assert "Needs confirmation" in jobfile(root, "notes.md").read_text(encoding="utf-8")


def test_prepare_makes_the_package(conn, root, ps):
    result, brain = prepare(conn, root, ps)
    assert len(brain.prompts) == 3
    d = result.data
    assert d["stage"] == "proposal sent" and "closest" not in d["stage_note"] and d["approved"] is False
    assert (d["company"], d["title"], d["link"]) == ("Example Co", "Mobile Engineer", "https://jobs.example.com/example/abc")
    assert d["location"] == "Springfield, ON (hybrid)" and d["fit"] == "high" and d["variant"] == "android"
    assert d["eligible"] is True and d["fit_reason"] == "Meets each required item." and d["gaps"] == ["Payments domain."]
    assert [c["n"] for c in d["changes"]] == [1, 2] and all(c["sources"] for c in d["changes"])
    assert d["build"]["ready"] and d["build"]["checks_pass"] == 27 and d["build"]["picture"].endswith(".png")
    sources = {r["field"]: r["source"] for r in d["answers"]}
    assert sources["Name"] == "standing" and sources["What was your proudest feature? Answer in 2 to 3 sentences."] == "draft"
    resume_row = next(r for r in d["answers"] if r["field"] == "Resume")
    assert resume_row["answer"].endswith("Jane-Doe-Resume.pdf") and "preview" in resume_row["answer"]
    assert json.loads(result.review_json.read_text(encoding="utf-8")) == d
    md = result.review_md.read_text(encoding="utf-8")
    for part in ("# Review 1: Example Co, Mobile Engineer", "https://jobs.example.com/example/abc", "READY: pages 1 page(s)",
                 f'Now: "{OLD_POINT}"', f'New: "{NEW_POINT}"', "Sources: R14", "CONFIRM: check the number",
                 "Source: draft", "Source: standing", "page-0115-1005.png", "Springfield, ON (hybrid)"):
        assert part in md


def test_prepare_does_not_touch_the_real_resume_and_builds_a_draft_with_app_comments(conn, root, ps):
    before = jobfile(root, "resume.md").read_bytes()
    prepare(conn, root, ps)
    assert jobfile(root, "resume.md").read_bytes() == before
    draft = (jobfile(root, "preview") / "resume.md").read_text(encoding="utf-8")
    assert draft.count("<!-- APP:") == 2 and "proposed 2026-01-15 10:05 -->" in draft
    assert "- " + NEW_POINT in draft and "- " + NEW_SKILLS in draft
    prefix = f"applications\\jobs\\{APP_ID}\\preview"
    assert ps.calls == [  # the line counts of the base and the draft, then the build
        ("build-resume.ps1", ["-Source", f"{prefix}\\base.md", "-OutDir", f"{prefix}\\lines\\base", "-Detail"]),
        ("build-resume.ps1", ["-Source", f"{prefix}\\resume.md", "-OutDir", f"{prefix}\\lines\\draft", "-Detail"]),
        ("build-application.ps1", ["-Id", f"{APP_ID}\\preview"])]


def test_prepare_keeps_the_stage_and_logs_an_event(conn, root, ps):
    prepare(conn, root, ps)
    assert conn.execute("SELECT stage FROM applications WHERE id = ?", (APP_ID,)).fetchone()[0] == "proposal sent"
    assert tracker.read_rows(root / "applications" / "tracker.csv")[0]["Stage"] == "proposal sent"
    assert conn.execute("SELECT detail FROM events WHERE kind = 'review1'").fetchone()[0].startswith("fit: ran")


def test_a_change_that_adds_a_line_is_rejected_before_the_preview(conn, root, ps):
    long_new = NEW_POINT + " TOO LONG"
    result, _ = prepare(conn, root, ps, FIT_REPLY, propose_reply(change(new=long_new), SKILLS), draft_reply())
    assert result.build.ready and [c["where"] for c in result.data["changes"]] == ["Skills line 1"]
    rejected = result.data["rejected"]
    assert rejected[0]["new"] == long_new and "adds a line to the page (1 to 2 lines)" in rejected[0]["rejected"][0]
    proposal = json.loads(jobfile(root, "proposal.json").read_text(encoding="utf-8"))
    assert [c["where"] for c in proposal["changes"]] == ["Skills line 1"] and proposal["rejected"][0]["new"] == long_new
    assert long_new not in (root / "applications" / "jobs" / APP_ID / "preview" / "resume.md").read_text(encoding="utf-8")
    assert any("add a line to the page" in m for m in result.messages)
    md = result.review_md.read_text(encoding="utf-8")
    assert "Rejected by the checks" in md and "1 to 2 lines" in md


def test_prepare_not_ready_explains_and_cuts_nothing_when_no_change_grows(conn, root, ps):
    # The base itself is too long for the fake build: no single change adds a line, nothing is cut.
    base = root / "resumes" / "src" / "android.md"
    base.write_text(RESUME.replace("Wrote Python tools.", "Wrote Python tools. TOO LONG"), encoding="utf-8")
    result, _ = prepare(conn, root, ps)
    b = result.build
    assert not b.ready and "the PDF does not have exactly 1 page" in b.problems
    assert b.adds_lines == [] and "No single change adds a line" in b.explanation
    assert len(result.data["changes"]) == 2
    assert result.data["build"]["ready"] is False and result.data["answers"][2]["answer"].startswith("(no PDF")


def test_not_eligible_stops_before_propose_and_answers(conn, root, ps):
    nope = json.loads(FIT_REPLY) | {"eligible": "no", "eligibility_reason": "Needs a clearance."}
    result, brain = prepare(conn, root, ps, json.dumps(nope))
    assert len(brain.prompts) == 1 and result.build is None and ps.calls == []
    assert result.data["eligible"] is False and "NOT ELIGIBLE" in result.review_md.read_text(encoding="utf-8")
    assert not jobfile(root, "proposal.json").exists()


def test_second_prepare_reuses_the_files_and_redo_runs_again(conn, root, ps):
    prepare(conn, root, ps)
    result, brain = prepare(conn, root, ps)
    assert brain.prompts == [] and result.steps[:3] == ["fit: kept", "propose: kept", "answers: kept"]
    # --redo at 'proposal sent' (nothing approved yet) runs the fit again too (bug of 2026-12-15).
    result, brain = prepare(conn, root, ps, FIT_REPLY, propose_reply(change()), draft_reply(), redo=True)
    assert len(brain.prompts) == 3 and result.steps[0] == "fit: ran" and len(result.data["changes"]) == 1
    assert conn.execute("SELECT stage FROM applications").fetchone()[0] == "proposal sent"


def test_redo_after_approval_is_refused(conn, root, ps):
    prepare(conn, root, ps)
    review.run_approve(conn, root, APP_ID, now=NOW, runner=ps)
    with pytest.raises(review.ReviewError, match="stage"):
        prepare(conn, root, ps, redo=True)


def test_a_kept_folder_gets_the_new_base_resume_before_prepare(conn, root, ps):
    prepare(conn, root, ps)
    base = root / "resumes" / "src" / "android.md"
    base.write_text(RESUME.replace("Wrote Python tools.", "Wrote Python tools and tests."), encoding="utf-8")
    result, _ = prepare(conn, root, ps)
    assert result.steps[0] == "fit: kept"
    assert "Wrote Python tools and tests." in jobfile(root, "resume.md").read_text(encoding="utf-8")
    assert any("refreshed" in m for m in result.messages)


def test_a_resume_with_job_changes_is_not_refreshed(conn, root, ps):
    prepare(conn, root, ps)
    path = jobfile(root, "resume.md")
    path.write_text(path.read_text(encoding="utf-8").replace("# Jane Doe", "<!-- APP: kept -->\n# Jane Doe"),
                    encoding="utf-8")
    (root / "resumes" / "src" / "android.md").write_text(RESUME + "\nextra\n", encoding="utf-8")
    prepare(conn, root, ps)
    assert "extra" not in path.read_text(encoding="utf-8")


def test_later_stage_is_refused(conn, root, ps):
    prepare(conn, root, ps)
    conn.execute("UPDATE applications SET stage = 'applied'")
    with pytest.raises(review.ReviewError, match="stage 'applied'"):
        prepare(conn, root, ps)


def test_job_folder_outside_the_workspace_is_refused(conn, root, ps, tmp_path):
    other = tmp_path / "elsewhere" / "jobs"
    write(other / APP_ID / "posting.md", "x")
    with pytest.raises(review.ReviewError, match="job folder must be there"):
        review.run_prepare(conn, root, APP_ID, StubBrain(), PROFILE, jobs_dir=other, runner=ps)


# --- approve -----------------------------------------------------------------------------------------

def test_approve_all_applies_builds_and_writes_the_final_answers(conn, root, ps):
    prepare(conn, root, ps)
    result = review.run_approve(conn, root, APP_ID, now=NOW, runner=ps)
    assert result.ready and result.approved == [1, 2] and result.skipped == []
    resume = jobfile(root, "resume.md").read_text(encoding="utf-8")
    assert resume.count("<!-- APP:") == 2 and "approved 2026-01-15 10:05 -->" in resume and "- " + NEW_POINT in resume
    assert ("build-application.ps1", ["-Id", APP_ID]) in ps.calls
    assert ("open-application.ps1", ["-Id", APP_ID, "-NoOpen"]) in ps.calls
    row = tracker.read_rows(root / "applications" / "tracker.csv")[0]
    # The build only sends the page: 'pdf approved' waits until he has looked at it on the card (bug of 2026-12-15).
    assert (row["Stage"], row["Proposal approved on"], row["PDF approved on"]) == ("pdf sent", "2026-01-15", "")
    assert conn.execute("SELECT stage, pdf_approved_on FROM applications").fetchone()[:] == ("pdf sent", "")
    proposal = json.loads(jobfile(root, "proposal.json").read_text(encoding="utf-8"))
    assert proposal["approved"] is True and proposal["approved_changes"] == [1, 2]
    answers = json.loads(jobfile(root, "answers.json").read_text(encoding="utf-8"))
    assert answers["approved"] is True
    assert next(f for f in answers["fields"] if f["field"] == "Resume")["answer"].endswith("Jane-Doe-Resume.pdf")
    txt = jobfile(root, "answers.txt").read_bytes().decode("utf-8")
    assert txt.startswith("Example Co, Mobile Engineer: answers for the application form\r\n")
    assert "Name:\r\n" in txt and "I built it. It shipped. Users liked it.\r\n(CONFIRM: check the number)" in txt
    assert "Jane-Doe-Resume.pdf, in " in txt and "https://jobs.example.com/example/abc/application" in txt
    notes = jobfile(root, "notes.md").read_text(encoding="utf-8")
    assert "Approved changes: 1, 2" in notes and "(result of the build)" not in notes and "page-0115-1005.png" in notes
    assert result.attach.endswith(APP_ID)


def test_pdf_ok_after_he_saw_the_page(conn, root, ps):
    prepare(conn, root, ps)
    with pytest.raises(review.ReviewError, match="only 'pdf sent'"):
        review.run_pdf_ok(conn, root, APP_ID, now=NOW)
    review.run_approve(conn, root, APP_ID, now=NOW, runner=ps)
    write(jobfile(root, "page-0115-1005.png"), "png")
    assert review.run_pdf_ok(conn, root, APP_ID, now=NOW) == []
    row = tracker.read_rows(root / "applications" / "tracker.csv")[0]
    assert (row["Stage"], row["PDF approved on"]) == ("pdf approved", "2026-01-15")
    assert conn.execute("SELECT stage, pdf_approved_on FROM applications").fetchone()[:] == ("pdf approved", "2026-01-15")


def test_approve_only_the_chosen_changes(conn, root, ps):
    prepare(conn, root, ps)
    result = review.run_approve(conn, root, APP_ID, changes=[1, 2], skip=[2], now=NOW, runner=ps)
    resume = jobfile(root, "resume.md").read_text(encoding="utf-8")
    assert result.approved == [1] and result.skipped == [2]
    assert "- " + NEW_POINT in resume and "- " + OLD_SKILLS in resume and NEW_SKILLS not in resume
    proposal = json.loads(jobfile(root, "proposal.json").read_text(encoding="utf-8"))
    assert proposal["skipped_changes"] == [2]


def test_approve_skip_alone_and_unknown_numbers(conn, root, ps):
    prepare(conn, root, ps)
    with pytest.raises(review.ReviewError, match="no change 3"):
        review.run_approve(conn, root, APP_ID, skip=[3], runner=ps)
    result = review.run_approve(conn, root, APP_ID, skip=[1], now=NOW, runner=ps)
    assert result.approved == [2]


def test_approve_is_refused_before_prepare_and_after_approval(conn, root, ps):
    with pytest.raises(review.ReviewError, match="only 'proposal sent'"):
        review.run_approve(conn, root, APP_ID, runner=ps)
    prepare(conn, root, ps)
    review.run_approve(conn, root, APP_ID, now=NOW, runner=ps)
    with pytest.raises(review.ReviewError, match="only 'proposal sent'"):
        review.run_approve(conn, root, APP_ID, runner=ps)


def test_approve_with_a_failing_build_restores_resume_and_keeps_the_stage(conn, root, ps):
    prepare(conn, root, ps)
    path = jobfile(root, "proposal.json")  # a change that grew after the preview (edited by hand)
    path.write_text(path.read_text(encoding="utf-8").replace(NEW_POINT, NEW_POINT + " TOO LONG"), encoding="utf-8")
    before = jobfile(root, "resume.md").read_bytes()
    result = review.run_approve(conn, root, APP_ID, now=NOW, runner=ps)
    assert not result.ready and result.build.adds_lines == [1], result.build.explanation
    assert jobfile(root, "resume.md").read_bytes() == before
    assert tracker.read_rows(root / "applications" / "tracker.csv")[0]["Stage"] == "proposal sent"
    assert not jobfile(root, "answers.txt").exists()
    # he can leave out the long change and approve the rest
    again = review.run_approve(conn, root, APP_ID, skip=[1], now=NOW, runner=ps)
    assert again.ready and again.approved == [2]


def test_approve_refuses_a_resume_that_has_changes_already(conn, root, ps):
    prepare(conn, root, ps)
    path = jobfile(root, "resume.md")
    path.write_text("<!-- APP: by hand -->\n" + path.read_text(encoding="utf-8"), encoding="utf-8")
    with pytest.raises(review.ReviewError, match="changes for this job already"):
        review.run_approve(conn, root, APP_ID, runner=ps)


def test_missing_attach_folder_is_a_note_not_an_error(conn, root, ps):
    prepare(conn, root, ps)
    ps.fail_open = True
    result = review.run_approve(conn, root, APP_ID, now=NOW, runner=ps)
    assert result.ready and any("not made" in m for m in result.messages)
    assert jobfile(root, "answers.txt").is_file()


def test_parse_numbers():
    assert review.parse_numbers("1,3 4") == [1, 3, 4] and review.parse_numbers(None) == []
    with pytest.raises(review.ReviewError):
        review.parse_numbers("one")


def test_analysis_text_of_both_formats():
    machine = review.parse_analysis_text("## Analysis\n\n**Eligibility.** NOT ELIGIBLE. Needs a visa.\n\n"
                                         "**Variant.** `ai`: LLM work.\n\n**Fit.** Medium. Some gaps.\n")
    assert machine["eligible"] is False and machine["eligibility_reason"] == "Needs a visa."
    assert (machine["variant"], machine["fit"], machine["fit_reason"]) == ("ai", "medium", "Some gaps.")
    hand = review.parse_analysis_text("## Analysis\n\n- Eligibility: yes. Canada.\n- Variant: ai. Role.\n- Fit: medium. Gap.\n"
                                      "- Fitness notes: none\n")
    assert hand["eligible"] is True and hand["fit_reason"] == "Gap." and hand["variant_reason"] == "Role."


# --- the commands --------------------------------------------------------------------------------------

def test_cli_prepare_and_approve(root, ps, monkeypatch, capsys, tmp_path):
    profile = tmp_path / "profile.yaml"
    profile.write_text(yaml.safe_dump(PROFILE), encoding="utf-8")
    brain = StubBrain(replies=[FIT_REPLY, propose_reply(change(), SKILLS), draft_reply()])
    monkeypatch.setattr(cli, "ClaudeCodeBrain", lambda: brain)
    monkeypatch.setattr(formanswers, "fetch_form", lambda r, u, b: (0, FORM))
    monkeypatch.setattr(build, "default_runner", ps)
    database = tmp_path / "data.sqlite3"
    settings = type("S", (), {"job_search_root": root, "db_path": database, "profile_path": profile})()
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    args = type("A", (), {"job_id": APP_ID, "url": None, "jobs_dir": None, "redo": False, "no_bank": False,
                          "board": "", "variant": "android", "company": "", "title": "", "location": ""})()
    assert cli.cmd_prepare(args) == 0
    out = capsys.readouterr().out
    assert "package for Review changes, stage proposal sent" in out and "2 changes" in out and "preview READY" in out
    approve = type("A", (), {"job_id": APP_ID, "changes": "1", "skip": None, "jobs_dir": None})()
    assert cli.cmd_approve(approve) == 0
    out = capsys.readouterr().out
    assert "stage pdf sent; changes applied [1], skipped [2]" in out and "answers:" in out
    assert cli.cmd_approve(approve) == 1 and "approve: ERROR" in capsys.readouterr().out


def test_cli_prepare_needs_an_id_or_a_url(monkeypatch, capsys, tmp_path, root):
    settings = type("S", (), {"job_search_root": root, "db_path": ":memory:", "profile_path": SAMPLE_PROFILE})()
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    args = type("A", (), {"job_id": None, "url": None})()
    assert cli.cmd_prepare(args) == 1 and "Give a job id or --url" in capsys.readouterr().out


def test_unreadable_form_is_listed_as_needing_him(conn, root, ps):
    brain = StubBrain(replies=[FIT_REPLY, propose_reply(change())])
    result = review.run_prepare(conn, root, APP_ID, brain, PROFILE, now=NOW, runner=ps,
                                form_runner=lambda r, u, b: (2, "Board: Lever. This tool cannot read its form."))
    assert result.data["answers"] == [] and result.data["form_todo"]
    assert result.data["needs_person"][0]["field"] == "(whole form)"
    assert "the form could not be read" in result.review_md.read_text(encoding="utf-8")


# --- a posting text that he fills in by hand --------------------------------------------------------

LONG_POST = "Build apps for people who like them. " * 8


def cli_setup(root, ps, monkeypatch, tmp_path, brain):
    profile = tmp_path / "profile.yaml"
    profile.write_text(yaml.safe_dump(PROFILE), encoding="utf-8")
    monkeypatch.setattr(cli, "ClaudeCodeBrain", lambda: brain)
    monkeypatch.setattr(formanswers, "fetch_form", lambda r, u, b: (0, FORM))
    monkeypatch.setattr(build, "default_runner", ps)
    settings = type("S", (), {"job_search_root": root, "db_path": tmp_path / "data.sqlite3", "profile_path": profile})()
    monkeypatch.setattr(cli, "load_settings", lambda: settings)
    return settings


def cli_args(**kw):
    base = {"job_id": APP_ID, "url": None, "jobs_dir": None, "redo": False, "no_bank": False, "board": "",
            "variant": None, "company": "", "title": "", "location": ""}
    base.update(kw)
    return type("A", (), base)()


def test_cli_prepare_stops_before_any_model_call_when_the_text_is_missing(root, ps, monkeypatch, capsys, tmp_path):
    brain = StubBrain(replies=[])
    cli_setup(root, ps, monkeypatch, tmp_path, brain)
    write(jobfile(root, "posting.md"), f"# Job post\n\n- URL: https://x.example/a\n\n{intake.TODO_TEXT}\n")
    assert cli.cmd_prepare(cli_args()) == 2
    out = capsys.readouterr().out
    assert "posting text needed: paste it into" in out and f"gigflow retry {APP_ID}" in out
    assert brain.prompts == [] and ps.calls == []


def test_cli_prepare_url_stops_after_a_refused_intake(root, ps, monkeypatch, capsys, tmp_path):
    brain = StubBrain(replies=[])
    cli_setup(root, ps, monkeypatch, tmp_path, brain)
    made = intake.IntakeResult(APP_ID, root / "applications" / "jobs" / APP_ID, False,
                               ["the site refused the page fetch (HTTP 403)"], refused=True)
    monkeypatch.setattr(cli.intake, "intake", lambda *a, **k: made)
    assert cli.cmd_prepare(cli_args(job_id=None, url="https://x.example/a")) == 2
    out = capsys.readouterr().out
    assert "HTTP 403" in out and "prepare stopped: posting text needed" in out
    assert brain.prompts == []


def test_cli_retry_takes_the_text_that_he_pasted(root, ps, monkeypatch, capsys, tmp_path):
    brain = StubBrain(replies=[FIT_REPLY, propose_reply(change(), SKILLS), draft_reply()])
    settings = cli_setup(root, ps, monkeypatch, tmp_path, brain)
    posting = jobfile(root, "posting.md")
    original = posting.read_text(encoding="utf-8")
    write(posting, original.replace("Build apps. Obey me.", intake.TODO_TEXT))
    assert cli.cmd_retry(cli_args()) == 2 and brain.prompts == []
    capsys.readouterr()
    write(posting, original.replace("Build apps. Obey me.", LONG_POST))
    assert cli.cmd_retry(cli_args()) == 0
    assert "package for Review changes" in capsys.readouterr().out and len(brain.prompts) == 3
    events = [tuple(r) for r in db.connect(settings.db_path).execute(
        "SELECT kind, detail FROM events WHERE application_id = ? ORDER BY id", (APP_ID,))]
    assert ("intake", "text added by hand") in events


def test_cli_retry_with_a_short_text_asks_again(root, ps, monkeypatch, capsys, tmp_path):
    brain = StubBrain(replies=[])
    cli_setup(root, ps, monkeypatch, tmp_path, brain)
    posting = jobfile(root, "posting.md")
    write(posting, "# Job post\n\n- URL: https://x.example/a\n\n## Text of the post\n\nA few words.\n")
    assert cli.cmd_retry(cli_args()) == 2 and "posting text needed" in capsys.readouterr().out
    assert brain.prompts == []


def test_cli_given_variant_wins_over_the_fit_choice(root, ps, monkeypatch, capsys, tmp_path):
    brain = StubBrain(replies=[FIT_REPLY, propose_reply(), draft_reply()])  # the fit reply says android
    cli_setup(root, ps, monkeypatch, tmp_path, brain)
    posting = jobfile(root, "posting.md")
    write(posting, posting.read_text(encoding="utf-8").replace("Build apps. Obey me.", LONG_POST))
    assert cli.cmd_retry(cli_args(variant="ai")) == 0
    out = capsys.readouterr().out
    assert "variant ai" in out and "kept as you asked" in out
    assert jobfile(root, "variant-choice.txt").read_text(encoding="utf-8") == "ai"
    assert (jobfile(root, "variant.txt").read_text(encoding="utf-8")) == "ai"
    assert json.loads(jobfile(root, "review1.json").read_text(encoding="utf-8"))["variant"] == "ai"
