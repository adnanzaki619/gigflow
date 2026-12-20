"""Review 1 package of one job (`gigflow prepare`) and its approval (`gigflow approve`).

`prepare` runs the steps that are built (fit, propose, answers; a step whose result is in the
job folder is not repeated unless `redo` is set), builds a PREVIEW of the resume with every
proposed change in a draft folder (`<job>\\preview\\`), and writes `review1.md` and `review1.json`.
The real `resume.md` is not touched. If the build is NOT READY the package says so, with the
reason of the tool and the change that adds lines; nothing is cut automatically.

`approve` applies only the approved changes to the real `resume.md`, builds it for real, moves the
stage to `pdf sent` and writes the final answers (`answers.json`, and `answers.txt` in the record
format of the kit workflow). No browser, no form input, no submit.
"""

from __future__ import annotations

import csv
import hashlib
import io
import json
import re
import sqlite3
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from . import fit, formanswers, keywords, propose
from .brain import Brain
from .build import BuildError, BuildResult, Runner, explain_overflow, line_counts, run_build, run_tool
from .db import add_event
from .fit import JOB_ID, FitError, _read, _tracker_rows, ensure_application
from .resumeedit import EditError, apply_changes
from .tracker import HEADER

REVIEW_STAGE = "proposal sent"  # Review 1 has no stage of its own: this is the closest one (kit workflow step 3)
BUILT_STAGE = "pdf sent"  # after `approve`: the final page is built, he has not looked at it yet
APPROVED_STAGE = "pdf approved"  # only after he looked at the final page on the card (`run_pdf_ok`)
PREVIEW = "preview"
FILE_ANSWER = "(file) the resume PDF"


class ReviewError(FitError):
    pass


@dataclass
class PrepareResult:
    app_id: str
    folder: Path
    review_md: Path
    review_json: Path
    data: dict[str, Any]
    build: BuildResult | None
    steps: list[str] = field(default_factory=list)
    messages: list[str] = field(default_factory=list)


@dataclass
class ApproveResult:
    app_id: str
    approved: list[int]
    skipped: list[int]
    build: BuildResult
    resume: Path
    answers_txt: Path | None = None
    attach: str = ""
    messages: list[str] = field(default_factory=list)

    @property
    def ready(self) -> bool:
        return self.build.ready


# --- small helpers ---------------------------------------------------------------

def _folder(root: Path, app_id: str, jobs_dir: Path | None) -> Path:
    if not JOB_ID.fullmatch(app_id):
        raise ReviewError(f"Not a job id: {app_id}")
    jobs = Path(jobs_dir).resolve() if jobs_dir else root / "applications" / "jobs"
    folder = jobs / app_id
    if not folder.is_dir():
        raise ReviewError(f"Not found: {folder}")
    if folder.resolve().parent != (root / "applications" / "jobs").resolve():
        raise ReviewError("The build tool works on applications\\jobs\\ of the workspace: the job folder must be there.")
    return folder


def _stages(conn: sqlite3.Connection, folder: Path, app_id: str) -> list[str]:
    row = conn.execute("SELECT stage FROM applications WHERE id = ?", (app_id,)).fetchone()
    stages = [row["stage"]] if row else []
    tracker_csv = folder.parent.parent / "tracker.csv"
    return stages + [r[HEADER.index("Stage")] for r in _tracker_rows(tracker_csv)[1:] if r and r[0] == app_id]


def _read_json(path: Path) -> dict[str, Any]:
    try:
        data = json.loads(path.read_text(encoding="utf-8-sig"))
    except (OSError, ValueError) as e:
        raise ReviewError(f"Could not read {path.name}: {e}") from None
    if not isinstance(data, dict):
        raise ReviewError(f"{path.name} is not a JSON object.")
    return data


def _write_json(path: Path, data: dict[str, Any]) -> None:
    path.write_bytes((json.dumps(data, indent=2, ensure_ascii=True) + "\n").encode("utf-8"))


def _header(posting: str, name: str) -> str:
    m = re.search(rf"(?m)^- {re.escape(name)}:[ \t]*(.*?)[ \t\r]*$", posting)
    return m.group(1) if m else ""


def _update_tracker(path: Path, app_id: str, values: dict[str, str]) -> list[str]:
    rows = _tracker_rows(path)
    found = [r for r in rows[1:] if r and r[0] == app_id]
    if not found:
        return [f"No row for this job in {path.name}."]
    for row in found:
        for column, value in values.items():
            row[HEADER.index(column)] = value
    out = io.StringIO()
    csv.writer(out, quoting=csv.QUOTE_ALL, lineterminator="\r\n").writerows(rows)
    try:
        path.write_bytes(out.getvalue().encode("utf-8"))
    except OSError as e:
        return [f"{path.name} not updated (open in another program?): {e}"]
    return []


def parse_analysis_text(notes: str) -> dict[str, Any]:
    """Eligibility, fit and variant with their reasons, from the `## Analysis` section (either format)."""
    m = re.search(r"(?ms)^## Analysis[ \t]*\n.*?(?=^## |\Z)", notes.replace("\r\n", "\n"))
    section = m.group(0) if m else ""

    def line(name: str) -> re.Match | None:
        return re.search(rf"(?mi)^\W*{name}\b[\s.:*]*(.*)$", section)

    out: dict[str, Any] = {"eligible": None, "eligibility_reason": "", "fit": "", "fit_reason": "",
                           "variant": "", "variant_reason": "", "gaps": ""}
    if (e := line("Eligibility")):
        rest = e.group(1).strip()
        out["eligible"] = not re.match(r"(?i)(not eligible|no\b)", rest)
        out["eligibility_reason"] = re.sub(r"(?i)^(not eligible|eligible|yes|no)\W{0,3}\s*", "", rest).strip()
    if (f := line("Fit")):
        rest = f.group(1).strip()
        word = re.match(r"(?i)(high|medium|low)\b\W{0,3}\s*(.*)", rest)
        if word:
            out["fit"], out["fit_reason"] = word.group(1).lower(), word.group(2).strip()
    if (v := line("Variant")):
        w = re.match(r"(?i)`?(android|software|ai)`?\W{0,3}\s*(.*)", v.group(1).strip())
        if w:
            out["variant"], out["variant_reason"] = w.group(1).lower(), w.group(2).strip()
    if (g := line("Gaps")):
        out["gaps"] = g.group(1).strip()
    out["keywords"] = keywords.coverage(keywords.from_notes(section))
    return out


# --- the package -------------------------------------------------------------------

def _answer_rows(answers: dict[str, Any], pdf_path: str) -> list[dict[str, Any]]:
    rows = []
    for f in answers.get("fields", []):
        answer = str(f.get("answer", ""))
        if answer.startswith(FILE_ANSWER):
            answer = pdf_path or "(no PDF: the build is not ready)"
        rows.append({
            "n": f.get("n"), "field": f.get("field", ""), "kind": f.get("kind", ""), "required": bool(f.get("required")),
            "limit": int(f.get("limit") or 0),
            "answer": answer, "source": f.get("source", "none"), "source_ids": f.get("source_ids", []),
            "flags": f.get("flags", []), "needs_person": f.get("needs_person", ""), "note": f.get("note", ""),
        })
    return rows


def build_package(
    app_id: str, folder: Path, root: Path, *, now: datetime, stage: str, analysis: dict[str, Any],
    proposal: dict[str, Any] | None, answers: dict[str, Any] | None, build: BuildResult | None,
    row_fit: str, row_variant: str, steps: list[str],
) -> dict[str, Any]:
    posting = _read(folder / "posting.md")
    pdf = str(root / build.pdf) if build and build.ready and build.pdf else ""
    rows = _answer_rows(answers or {}, pdf)
    changes = [{"n": i, **c} for i, c in enumerate((proposal or {}).get("changes", []), 1)]
    return {
        "job": app_id, "made_on": f"{now:%Y-%m-%d %H:%M}", "approved": False,
        "stage": stage, "stage_note": f"Review 1 is the tracker stage '{REVIEW_STAGE}'",
        "link": _header(posting, "URL"), "company": _header(posting, "Company"), "title": _header(posting, "Title"),
        "location": _header(posting, "Location and remote rule"),
        "eligible": analysis["eligible"], "eligibility_reason": analysis["eligibility_reason"],
        "fit": row_fit or analysis["fit"], "fit_reason": analysis["fit_reason"],
        "variant": (proposal or {}).get("variant") or row_variant or analysis["variant"],
        "variant_reason": analysis["variant_reason"],
        "keywords": analysis.get("keywords") or (proposal or {}).get("keywords", []),
        "changes": changes, "rejected": (proposal or {}).get("rejected", []),
        "gaps": list(dict.fromkeys(g for g in [analysis["gaps"], *(proposal or {}).get("gaps", [])]
                                   if g and g.casefold().rstrip(".") != "none")),
        "question": (proposal or {}).get("question", ""),
        "answers": rows, "form_page": (answers or {}).get("form_page", ""),
        "form_todo": (answers or {}).get("todo", ""),
        "needs_person": list((answers or {}).get("needs_person", []))
        + ([{"n": 0, "field": "(whole form)", "reason": f"the form could not be read: {answers['todo']}"}]
           if answers and answers.get("todo") else []),
        "build": build.to_dict() if build else None,
        "preview_resume": str(folder / PREVIEW / "resume.md") if build else "", "preview_pdf": pdf,
        "steps": steps,
    }


def render_review_md(d: dict[str, Any]) -> str:
    b = d["build"]
    out = [
        f"# Review 1: {d['company']}, {d['title']}", "",
        f"Job `{d['job']}`. Made {d['made_on']}. Stage: {d['stage']} ({d['stage_note']}). Not approved yet.", "",
        f"- Link: {d['link']}",
        f"- Location and remote rule: {d['location'] or 'not stated'}",
        f"- Eligibility: {'NOT ELIGIBLE' if d['eligible'] is False else 'eligible' if d['eligible'] else 'not stated'}. {d['eligibility_reason']}",
        f"- Fit: {d['fit'] or 'not stated'}. {d['fit_reason']}",
        f"- Variant: `{d['variant']}`. {d['variant_reason']}", "",
    ]
    if d["eligible"] is False:
        out += ["The job is NOT ELIGIBLE: no changes and no form answers were made.", ""]
    heading, *rows = keywords.render(d.get("keywords", []))
    out += ["## " + heading, *rows, ""]
    out += ["## Preview of the resume", ""]
    if b is None:
        out += ["No preview was built.", ""]
    elif b["ready"]:
        out += [
            f"READY: pages {b['pages']}; free space {b['free_pt']} pt; {b['checks_pass']} checks pass, {b['checks_fail']} fail; "
            f"{b['first_job_points']} points in the first job.", "",
            f"- Page picture: {b['picture']}", f"- Preview PDF: {d['preview_pdf']}",
            f"- Preview source: {d['preview_resume']}", "",
        ]
    else:
        out += ["NOT READY. The tool says:", "", *(f"- {p}" for p in b["problems"]), ""]
        if b["explanation"]:
            out += [b["explanation"], ""]
        out += ["No change was cut. Decide which text goes out or gets shorter.", ""]
    n = len(d["changes"])
    out += [f"## Changes ({n})", ""]
    if not n:
        out += ["No change is proposed.", ""]
    for c in d["changes"]:
        out += [f"{c['n']}. {c['where']}. Serves: {c['keyword']}."]
        if c["kind"] == "move":
            out += [f"   - Move to position {c['position']}: \"{c['now']}\""]
        else:
            out += [f"   - Now: \"{c['now']}\"", f"   - New: \"{c['new']}\""]
        out += [f"   - Why: {c['why'] or c['keyword']}", f"   - Sources: {', '.join(c['sources'])}"]
        out += [f"   - CHECK: {f}" for f in c["flags"]]
        if b and c["n"] in b["changes_that_add_lines"]:
            out += ["   - ADDS A LINE: this change makes the page too long."]
        out += [""]
    if d["rejected"]:
        out += ["Rejected by the checks (not offered):", ""]
        out += [f"- {c.get('where') or c.get('kind')}: {'; '.join(c.get('rejected', []))}" for c in d["rejected"]] + [""]
    if d["gaps"]:
        out += ["## Gaps", "", *[f"- {g}" for g in d["gaps"]], ""]
    if d["question"]:
        out += [f"Question: {d['question']}", ""]
    out += ["## Form answers", ""]
    if d["form_todo"]:
        out += [f"The form is not read: {d['form_todo']}", ""]
    for r in d["answers"]:
        ids = f"; {', '.join(r['source_ids'])}" if r["source_ids"] else ""
        text = r["answer"] or "(no answer)"
        limit = f", at most {r['limit']} characters ({len(r['answer'])} now)" if r.get("limit") else ""
        out += [f"{r['n']}. {r['field']} [{r['kind']}{', required' if r['required'] else ''}{limit}]", f"   {text}",
                f"   - Source: {r['source']}{ids}"]
        out += [f"   - {f}" for f in r["flags"]]
        if r["needs_person"]:
            out += [f"   - NEEDS YOU: {r['needs_person']}"]
    out += [""]
    out += ["## Needs you", ""]
    out += [f"- {x['field']}: {x['reason']}" for x in d["needs_person"]] or ["Nothing."]
    out += ["", f"Steps of this run: {'; '.join(d['steps']) or 'none'}.", ""]
    return "\n".join(out)


# --- prepare -----------------------------------------------------------------------------

def _make_draft(root: Path, folder: Path, app_id: str, variant: str, proposal: dict[str, Any], now: datetime):
    base = root / "resumes" / "src" / f"{variant}.md"
    if not base.is_file():
        raise ReviewError(f"Not found: {base}")
    header = (f"<!-- Preview draft for {app_id}. Base: resumes\\src\\{variant}.md, copied on {now:%Y-%m-%d %H:%M}. "
              "Changes are proposals: the real resume.md changes only after approval. -->")
    text = "\r\n".join([header, *_read(base).replace("\r\n", "\n").split("\n")])
    changes = list(enumerate(proposal.get("changes", []), 1))
    try:
        applied = apply_changes(text, changes, stamp=f"{now:%Y-%m-%d %H:%M}", verb="proposed")
    except EditError as e:
        raise ReviewError(str(e)) from None
    return text, applied


def _fresh_preview(folder: Path) -> Path:
    preview = folder / PREVIEW
    preview.mkdir(exist_ok=True)
    for old in list(preview.glob("page-*.png")) + list(preview.glob("*.pdf")) + list(preview.glob("*.docx")) \
            + list(preview.glob("*.txt")):
        old.unlink(missing_ok=True)
    return preview


def run_prepare(
    conn: sqlite3.Connection,
    root: Path,
    app_id: str,
    brain: Brain,
    profile: dict[str, Any],
    *,
    jobs_dir: Path | None = None,
    now: datetime | None = None,
    runner: Runner | None = None,
    redo: bool = False,
    board: str = "",
    use_bank: bool = True,
    form_runner=None,
    retriever=None,
) -> PrepareResult:
    now = now or datetime.now()
    folder = _folder(root, app_id, jobs_dir)
    jobs = folder.parent
    stages = _stages(conn, folder, app_id)
    later = [s for s in stages if s not in propose.OPEN_STAGES and s not in ("intake",)]
    if later:
        raise ReviewError(f"{app_id} is at stage '{later[0]}': the package is not changed.")
    notes, proposal_json, answers_json = folder / "notes.md", folder / "proposal.json", folder / "answers.json"
    steps: list[str] = []
    messages: list[str] = []

    row0 = conn.execute("SELECT stage FROM applications WHERE id = ?", (app_id,)).fetchone()
    fit_open = (row0["stage"] if row0 else "") in ("", "intake")
    ran_fit = False
    if fit_open or redo:  # the stages after Review 1 were refused above
        result = fit.run_fit(conn, root, app_id, brain, jobs_dir=jobs, now=now, retriever=retriever, redo=redo)
        messages += result.messages
        steps.append("fit: ran")
        ran_fit = True
    else:
        steps.append("fit: kept")
        marker = folder / "variant.txt"
        kept = _read(marker).strip() if marker.is_file() else ""
        if kept in ("android", "software", "ai"):
            messages += fit.refresh_resume(root, folder, kept, now)  # a kept folder must not keep a stale resume.md
    analysis = parse_analysis_text(_read(notes))

    proposal = answers = build = None
    if analysis["eligible"] is False:
        steps.append("propose, answers, preview: skipped (not eligible)")
    else:
        if ran_fit or redo or not proposal_json.is_file():
            messages += propose.run_propose(conn, root, app_id, brain, jobs_dir=jobs, now=now,
                                           retriever=retriever).messages
            steps.append("propose: ran")
            ran_propose = True
        else:
            steps.append("propose: kept")
            ran_propose = False
        proposal = _read_json(proposal_json)
        if ran_propose or redo or not answers_json.is_file():
            res = formanswers.run_answers(conn, root, app_id, brain, profile, jobs_dir=jobs, now=now,
                                          use_bank=use_bank, board=board, form_runner=form_runner,
                                          retriever=retriever)
            messages += res.messages
            steps.append(f"answers: ran ({res.model_calls} model calls)")
        else:
            steps.append("answers: kept")
        answers = _read_json(answers_json)
        build = build_preview(root, folder, app_id, proposal, now, runner, messages)
        steps.append("preview: " + ("READY" if build.ready else "NOT READY"))

    with conn:
        row = conn.execute("SELECT stage, variant, fit FROM applications WHERE id = ?", (app_id,)).fetchone()
        stage = row["stage"] if row else (stages[-1] if stages else "")
        add_event(conn, app_id, "review1", "; ".join(steps))
    data = build_package(app_id, folder, root, now=now, stage=stage, analysis=analysis, proposal=proposal,
                         answers=answers, build=build, row_fit=row["fit"] if row else "",
                         row_variant=row["variant"] if row else "", steps=steps)
    review_md, review_json = folder / "review1.md", folder / "review1.json"
    review_md.write_bytes(render_review_md(data).encode("utf-8"))
    _write_json(review_json, data)
    return PrepareResult(app_id, folder, review_md, review_json, data, build, steps, messages)


def build_preview(root: Path, folder: Path, app_id: str, proposal: dict[str, Any], now: datetime,
                  runner: Runner | None, messages: list[str] | None = None) -> BuildResult:
    """Build the preview with every offered change. A change that makes its line take more lines on the page is
    rejected first (moved to the "rejected" list of proposal.json, not offered): the page has no room for growth."""
    variant = proposal.get("variant", "")
    if variant not in ("android", "software", "ai"):
        raise ReviewError("proposal.json has no variant.")
    base_text, applied = _make_draft(root, folder, app_id, variant, proposal, now)
    preview = _fresh_preview(folder)
    (preview / "resume.md").write_bytes(applied.text.encode("utf-8"))
    (preview / "variant.txt").write_bytes(variant.encode("utf-8"))
    (preview / "base.md").write_bytes(base_text.encode("utf-8"))
    prefix = f"applications\\jobs\\{app_id}\\{PREVIEW}"
    grown = growing_changes(root, prefix, applied.old_lines, applied.new_lines, runner)
    if grown:
        shown = reject_changes(folder / "proposal.json", proposal, grown)
        if messages is not None:
            messages.append("Rejected because they add a line to the page: " + "; ".join(shown) + ".")
        base_text, applied = _make_draft(root, folder, app_id, variant, proposal, now)
        (preview / "resume.md").write_bytes(applied.text.encode("utf-8"))
    rel = f"{app_id}\\{PREVIEW}"
    try:
        build = run_build(root, rel, runner)
        if not build.ready:
            explain_overflow(root, build, base_rel=f"{prefix}\\base.md", draft_rel=f"{prefix}\\resume.md",
                             out_rel=f"{prefix}\\explain", old_lines=applied.old_lines,
                             new_lines=applied.new_lines, runner=runner)
    except BuildError as e:
        build = BuildResult(ready=False, problems=[str(e)])
    return build


def growing_changes(root: Path, prefix: str, old_lines: dict[int, int], new_lines: dict[int, int],
                    runner: Runner | None) -> dict[int, tuple[int, int]]:
    """{change number: (page lines before, after)} for each change whose text takes more lines on the page.

    The line counts come from the build tool (`build-resume.ps1 -Detail`), so they are the lines of the real PDF.
    If the tool gives no detail, nothing is rejected (the full build still checks the page)."""
    try:
        before = line_counts(root, f"{prefix}\\base.md", f"{prefix}\\lines\\base", runner)
        after = line_counts(root, f"{prefix}\\resume.md", f"{prefix}\\lines\\draft", runner)
    except BuildError:
        return {}
    grown = {}
    for number, line in new_lines.items():
        old, new = before.get(old_lines.get(number, -1)), after.get(line)
        if old and new and new[1] > old[1]:
            grown[number] = (old[1], new[1])
    return grown


def reject_changes(path: Path, proposal: dict[str, Any], grown: dict[int, tuple[int, int]]) -> list[str]:
    """Move the changes of `grown` (numbers from 1) from "changes" to "rejected", in the dict and in the file.
    Returns a short text for each."""
    keep, out, shown = [], [], []
    for n, c in enumerate(proposal.get("changes", []), 1):
        if n in grown:
            old, new = grown[n]
            out.append({**c, "rejected": [*c.get("rejected", []),
                                          f"adds a line to the page ({old} to {new} lines): the page has no room"]})
            shown.append(f"{c.get('where') or c.get('kind', '?')} ({old} to {new} lines)")
        else:
            keep.append(c)
    proposal["changes"] = keep
    proposal["rejected"] = [*proposal.get("rejected", []), *out]
    _write_json(path, proposal)
    return shown


# --- approve -----------------------------------------------------------------------------------

def _section_replace(notes: Path, heading: str, section: str) -> None:
    raw = notes.read_bytes().decode("utf-8-sig", errors="replace")
    newline = "\r\n" if "\r\n" in raw else "\n"
    text = raw.replace("\r\n", "\n")
    m = re.search(rf"(?ms)^## {re.escape(heading)}[ \t]*\n.*?(?=^## |\Z)", text)
    if m:
        head, tail = text[: m.start()].rstrip("\n"), text[m.end():]
        text = head + "\n\n" + section + ("\n" + tail if tail else "")
    else:
        text = text.rstrip("\n") + "\n\n" + section
    notes.write_bytes(text.replace("\n", newline).encode("utf-8"))


def render_answers_txt(data: dict[str, Any], answers: dict[str, Any], pdf_name: str, attach: str, now: datetime) -> str:
    out = [
        f"{data.get('company', '')}, {data.get('title', '')}: answers for the application form",
        f"Approved on {now:%Y-%m-%d} with `gigflow approve`. Lines marked CONFIRM or NEEDS YOU are not decided: "
        "check them before you use them.",
        "",
        "Form page:",
        answers.get("form_page") or data.get("link", ""),
        "",
        "Resume (file):",
        f"{pdf_name}, in {attach}" if pdf_name else "(no PDF)",
        "",
    ]
    for f in answers.get("fields", []):
        if str(f.get("answer", "")).startswith(FILE_ANSWER):
            continue
        out.append(f"{f.get('field', '')}:")
        answer = str(f.get("answer", ""))
        out.append(answer if answer else "(no answer)")
        for flag in f.get("flags", []):
            out.append(f"({flag})")
        if f.get("needs_person"):
            out.append(f"(NEEDS YOU: {f['needs_person']})")
        out.append("")
    return "\r\n".join(out).rstrip("\r\n") + "\r\n"


def parse_numbers(raw: str | None) -> list[int]:
    if not raw:
        return []
    try:
        return [int(x) for x in re.split(r"[,\s]+", raw.strip()) if x]
    except ValueError:
        raise ReviewError(f"Not a list of change numbers: {raw!r}") from None


def approval_version(folder: Path, proposal: dict[str, Any]) -> str:
    """Bind the dashboard approval to the package shown and the inputs that will be approved.

    A retry can replace proposal.json before it finishes writing review1.json. A fresh
    page in that interval must not allow a tick to select a different change either.
    """
    try:
        package = _read_json(folder / "review1.json")
        answers = folder / "answers.json"
        fields = _read_json(answers) if answers.is_file() else None
    except ReviewError:
        return ""
    changes = [{"n": i, **c} for i, c in enumerate(proposal.get("changes", []), 1)]
    if (not proposal or package.get("eligible") is False or package.get("changes") != changes
            or package.get("variant") != proposal.get("variant")):
        return ""
    content = json.dumps([package, fields], sort_keys=True, ensure_ascii=True)
    return hashlib.sha256(content.encode("ascii")).hexdigest()


def run_approve(
    conn: sqlite3.Connection,
    root: Path,
    app_id: str,
    *,
    changes: list[int] | None = None,
    skip: list[int] | None = None,
    jobs_dir: Path | None = None,
    now: datetime | None = None,
    runner: Runner | None = None,
    expected_version: str | None = None,
) -> ApproveResult:
    now = now or datetime.now()
    folder = _folder(root, app_id, jobs_dir)
    stages = _stages(conn, folder, app_id)
    if REVIEW_STAGE not in stages or any(s != REVIEW_STAGE for s in stages):
        raise ReviewError(f"{app_id} is at stage {stages or 'none'}: only '{REVIEW_STAGE}' (after `prepare`) can be approved.")
    proposal_json = folder / "proposal.json"
    if not proposal_json.is_file():
        raise ReviewError("No proposal.json: run `gigflow prepare` first.")
    proposal = _read_json(proposal_json)
    if expected_version is not None and (not expected_version or approval_version(folder, proposal) != expected_version):
        raise ReviewError("The package has changed. Review the current changes and answers first.")
    offered = proposal.get("changes", [])
    numbers = list(range(1, len(offered) + 1))
    for n in [*(changes or []), *(skip or [])]:
        if n not in numbers:
            raise ReviewError(f"There is no change {n}: the proposal has {len(offered)}.")
    chosen = [n for n in (changes if changes else numbers) if n not in (skip or [])]
    chosen = sorted(set(chosen))
    skipped = [n for n in numbers if n not in chosen]

    resume = folder / "resume.md"
    if not resume.is_file():
        raise ReviewError(f"Not found: {resume}")
    messages: list[str] = []
    if proposal.get("variant") in ("android", "software", "ai"):
        messages += fit.refresh_resume(root, folder, proposal["variant"], now)  # never approve onto a stale copy
    original = resume.read_bytes()
    text = original.decode("utf-8-sig", errors="replace")
    if re.search(r"(?m)^\s*<!--\s*APP:", text):
        raise ReviewError("resume.md has changes for this job already (an APP: comment): approve changes none twice.")
    variant = proposal.get("variant", "")
    marker = folder / "variant.txt"
    if marker.is_file() and _read(marker).strip() != variant:
        raise ReviewError(f"variant.txt says '{_read(marker).strip()}', the proposal is for '{variant}': run `prepare --redo`.")
    try:
        applied = apply_changes(text, [(n, offered[n - 1]) for n in chosen], stamp=f"{now:%Y-%m-%d %H:%M}",
                                verb="approved")
    except EditError as e:
        raise ReviewError(str(e)) from None

    resume.write_bytes(applied.text.encode("utf-8"))
    prefix = f"applications\\jobs\\{app_id}"
    try:
        build = run_build(root, app_id, runner)
        if not build.ready:
            preview = folder / PREVIEW
            preview.mkdir(exist_ok=True)
            (preview / "base.md").write_bytes(original)
            explain_overflow(root, build, base_rel=f"{prefix}\\{PREVIEW}\\base.md", draft_rel=f"{prefix}\\resume.md",
                             out_rel=f"{prefix}\\{PREVIEW}\\explain", old_lines=applied.old_lines,
                             new_lines=applied.new_lines, runner=runner)
    except BuildError as e:
        build = BuildResult(ready=False, problems=[str(e)])
    if not build.ready:
        resume.write_bytes(original)  # no text that was never built stays in the job folder
        messages.append("The final build is NOT READY: resume.md is back to its text before this approval.")
        return ApproveResult(app_id, chosen, skipped, build, resume, messages=messages)

    today = f"{now:%Y-%m-%d}"
    # 'pdf approved' waits until he has seen the final page on the card (run_pdf_ok): the build only sends it.
    messages += _update_tracker(folder.parent.parent / "tracker.csv", app_id,
                                {"Stage": BUILT_STAGE, "Proposal approved on": today})
    posting = _read(folder / "posting.md")
    with conn:
        ensure_application(conn, app_id, posting)
        conn.execute(
            "UPDATE applications SET stage = ?, proposal_approved_on = ?, "
            "updated_at = strftime('%Y-%m-%dT%H:%M:%S', 'now') WHERE id = ?",
            (BUILT_STAGE, today, app_id),
        )
        add_event(conn, app_id, "approved", f"changes {chosen or 'none'}, skipped {skipped or 'none'}")

    proposal.update({"approved": True, "approved_on": f"{now:%Y-%m-%d %H:%M}", "approved_changes": chosen,
                     "skipped_changes": skipped})
    _write_json(proposal_json, proposal)

    attach = ""
    pdf_name = Path(build.pdf).name if build.pdf else ""
    try:
        code, out = run_tool(root, "open-application.ps1", ["-Id", app_id, "-NoOpen"], runner)
        m = re.search(r"(?m)^File:\s*(.+?)\s*$", out)
        if code == 0 and m:
            attach = str(Path(m.group(1)).parent)
        else:
            messages.append(f"The folder with only the resume was not made: {out.strip()[-200:]}")
    except BuildError as e:
        messages.append(str(e))

    answers_txt = None
    answers_json = folder / "answers.json"
    if answers_json.is_file():
        answers = _read_json(answers_json)
        for f in answers.get("fields", []):
            if str(f.get("answer", "")).startswith(FILE_ANSWER):
                f["answer"] = str(root / build.pdf) if build.pdf else ""
        answers.update({"approved": True, "approved_on": f"{now:%Y-%m-%d %H:%M}"})
        _write_json(answers_json, answers)
        data = {"company": _header(posting, "Company"), "title": _header(posting, "Title"),
                "link": _header(posting, "URL")}
        answers_txt = folder / "answers.txt"
        answers_txt.write_bytes(render_answers_txt(data, answers, pdf_name, attach or prefix, now).encode("utf-8"))
    else:
        messages.append("No answers.json: no answers.txt was written.")

    shown = ", ".join(str(n) for n in chosen) or "none"
    _section_replace(folder / "notes.md", "Stage 2: PDF", "\n".join([
        "## Stage 2: PDF", "",
        f"{now:%Y-%m-%d %H:%M}, `gigflow approve`. Approved changes: {shown}. Skipped: "
        f"{', '.join(str(n) for n in skipped) or 'none'}.",
        f"Build READY: {build.pages}; free space {build.free_pt} pt; {build.checks_pass} checks pass, "
        f"{build.checks_fail} fail.",
        f"Picture: {build.picture}", "",
    ]))
    return ApproveResult(app_id, chosen, skipped, build, resume, answers_txt, attach, messages)


def run_pdf_ok(conn: sqlite3.Connection, root: Path, app_id: str, *, jobs_dir: Path | None = None,
               now: datetime | None = None) -> list[str]:
    """He looked at the final page on the Review card and accepts it: stage `pdf approved`. Returns notes.

    Called only from the card, where the button sits under the picture of the final page."""
    now = now or datetime.now()
    folder = _folder(root, app_id, jobs_dir)
    stages = _stages(conn, folder, app_id)
    if not stages or stages[0] != BUILT_STAGE:
        raise ReviewError(f"{app_id} is at stage {stages[0] if stages else 'none'}: only '{BUILT_STAGE}' "
                          "(a built final page) can be approved here.")
    if not any(folder.glob("page-*.png")) or not any(folder.glob("*.pdf")):
        raise ReviewError("The final page picture or PDF is missing: build it again with approve.")
    today = f"{now:%Y-%m-%d}"
    notes = _update_tracker(folder.parent.parent / "tracker.csv", app_id,
                            {"Stage": APPROVED_STAGE, "PDF approved on": today})
    with conn:
        conn.execute("UPDATE applications SET stage = ?, pdf_approved_on = ?, "
                     "updated_at = strftime('%Y-%m-%dT%H:%M:%S', 'now') WHERE id = ?", (APPROVED_STAGE, today, app_id))
        add_event(conn, app_id, "pdf approved", "he looked at the final page on the card")
    return notes


def run_back_to_review(conn: sqlite3.Connection, root: Path, app_id: str, *, jobs_dir: Path | None = None,
                       now: datetime | None = None) -> list[str]:
    """He looked at the final page and it is not right: the job goes back to Review 1 (stage 'proposal sent').

    The reverse of `run_approve`, for a built PDF that he has not approved (stage 'pdf sent'): resume.md becomes a
    fresh copy of the base of its variant again (the approved changes are no longer in it), the final PDF and its
    page picture move to `old-build-<time>\\` in the job folder (nothing is deleted), proposal.json and
    answers.json lose their approval, and the resume file answer becomes the placeholder again. The package and
    its preview stay as they were, so he approves again on the card with the ticks he wants. Returns notes."""
    now = now or datetime.now()
    folder = _folder(root, app_id, jobs_dir)
    stages = _stages(conn, folder, app_id)
    if not stages or stages[0] != BUILT_STAGE:
        raise ReviewError(f"{app_id} is at stage {stages[0] if stages else 'none'}: only '{BUILT_STAGE}' "
                          "(a final PDF not approved yet) can go back to the review.")
    proposal_json = folder / "proposal.json"
    if not proposal_json.is_file():
        raise ReviewError("No proposal.json: there is no review to go back to.")
    proposal = _read_json(proposal_json)
    variant = proposal.get("variant", "")
    if not (root / "resumes" / "src" / f"{variant}.md").is_file():
        raise ReviewError(f"The base resume of '{variant}' is not in resumes\\src: resume.md cannot be reset.")

    built = [p for p in [*folder.glob("page-*.png"), *folder.glob("*.pdf")] if p.is_file()]
    notes: list[str] = []
    if built:
        aside = folder / f"old-build-{now:%Y%m%d-%H%M%S}"
        aside.mkdir(exist_ok=True)
        for p in built:
            p.replace(aside / p.name)
        notes.append(f"The final PDF and its picture moved to {aside.name}\\.")
    fit.write_copy(root, folder, variant, now)
    (folder / "variant.txt").write_bytes(variant.encode("utf-8"))

    for key in ("approved_on", "approved_changes", "skipped_changes"):
        proposal.pop(key, None)
    proposal["approved"] = False
    _write_json(proposal_json, proposal)
    answers_json = folder / "answers.json"
    if answers_json.is_file():
        answers = _read_json(answers_json)
        for f in answers.get("fields", []):
            if f.get("kind") == "file" or f.get("type") == "file":
                f["answer"] = FILE_ANSWER + " of this application"  # the text of formanswers before approval
        answers["approved"] = False
        answers.pop("approved_on", None)
        _write_json(answers_json, answers)

    notes += _update_tracker(folder.parent.parent / "tracker.csv", app_id,
                             {"Stage": REVIEW_STAGE, "Proposal approved on": ""})
    with conn:
        conn.execute("UPDATE applications SET stage = ?, proposal_approved_on = '', "
                     "updated_at = strftime('%Y-%m-%dT%H:%M:%S', 'now') WHERE id = ?", (REVIEW_STAGE, app_id))
        add_event(conn, app_id, "back to review", "he found the final page not right")
    if (folder / "notes.md").is_file():
        _section_replace(folder / "notes.md", "Stage 2: PDF", "\n".join([
            "## Stage 2: PDF", "",
            f"{now:%Y-%m-%d %H:%M}: the final page was not right; back to Review 1 (approve again on the card).", "",
        ]))
    return notes
