"""Run the suites, make the results table (markdown and JSON), keep the history, apply the thresholds."""

from __future__ import annotations

import json
import subprocess
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

from ..brain import Brain
from ..config import REPO_ROOT
from . import grounding, retrieval, verdict
from .dataset import Dataset

SUITES = ("grounding", "retrieval", "verdict")


@dataclass
class EvalRun:
    dataset: str
    commit: str
    when: str
    suites: dict[str, dict[str, float]] = field(default_factory=dict)
    detail: dict[str, Any] = field(default_factory=dict)
    markdown: str = ""
    failures: list[str] = field(default_factory=list)  # thresholds not met, and suites that could not run

    def to_json(self) -> str:
        return json.dumps({"dataset": self.dataset, "commit": self.commit, "run_date": self.when,
                           "metrics": self.suites, "detail": self.detail, "failures": self.failures},
                          indent=2, ensure_ascii=True) + "\n"


def commit_hash(repo: Path = REPO_ROOT) -> str:
    """Short hash of HEAD, with `+dirty` if the working tree has changes. `unknown` outside git."""
    try:
        head = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=repo, capture_output=True, text=True,
                              check=True).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--untracked-files=no"], cwd=repo,
                               capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return "unknown"
    return head + ("+dirty" if dirty else "")


def pct(x: float | None) -> str:
    return "n/a" if x is None else f"{x * 100:.0f}%"


# --- one table per suite -----------------------------------------------------------------------

def _grounding_md(r: grounding.GroundingResult) -> list[str]:
    m = r.metrics()
    out = ["### Grounding (no model call)", "",
           "| Metric | Value |", "| --- | --- |",
           f"| Packages read | {r.packages} |",
           f"| Items checked (changes and drafted answers) | {int(m['items'])} |",
           f"| Pass rate | {pct(m['pass_rate'])} ({int(m['passed'])}/{int(m['items'])}) |"]
    if r.planted_expected:
        out.append(f"| Planted faults caught | {min(r.planted_caught, r.planted_expected)}/{r.planted_expected} |")
    out.append("")
    if r.failing:
        out += ["Failing items:", ""]
        out += [f"- `{i.package}` {i.ref}: {'; '.join(i.problems)}" for i in r.failing]
        out.append("")
    missed = r.planted_expected - r.planted_caught
    if missed > 0:
        out += [f"Planted faults NOT caught: {missed}", ""]
    return out


def _retrieval_md(r: retrieval.RetrievalResult) -> list[str]:
    jobs = [j for j in r.jobs]
    head = "| Setting | " + " | ".join(f"`{_short(j.job)}`" for j in jobs) + " | All labels | Kit in prompt |"
    out = ["### Retrieval (no model call)", "",
           f"Recall of the kit entries a human used ({sum(j.resolved for j in jobs)} labels in {len(jobs)} jobs; "
           f"the kit has {r.kit_entries} entries, {r.kit_chars:,} characters)."
           + (f" Dense ranker: `{r.embedder}`." if r.embedder else ""), "",
           head, "| --- |" + " ---: |" * (len(jobs) + 2)]
    for setting in r.settings():
        cells = [f"{j.found.get(setting, 0)}/{j.resolved}" for j in jobs]
        share = 1.0 if setting == retrieval.WHOLE else r.share(setting)
        out.append(f"| {setting} | " + " | ".join(cells) + f" | {pct(r.pooled(setting))} | {pct(share)} |")
    out.append("")
    unresolved = [(j.job, u) for j in jobs for u in j.unresolved]
    if unresolved:
        out += ["Labels that match no entry of the kit (left out): "
                + ", ".join(f"`{_short(j)}` {u}" for j, u in unresolved), ""]
    for setting in (retrieval.PROMPT_SETTING, retrieval.PROMPT_DENSE_SETTING):
        missed = [(j.job, j.missed.get(setting, [])) for j in jobs]
        missed = [(j, m) for j, m in missed if m]
        if missed and setting in r.settings():
            out += [f"Not in the prompt ({setting}): "
                    + "; ".join(f"`{_short(j)}`: {', '.join(m)}" for j, m in missed), ""]
    return out


def _verdict_md(r: verdict.VerdictResult) -> list[str]:
    out = ["### Verdict (model calls)", "", f"Brain: {r.brain}, {r.calls} calls.", "",
           "| Mode | Fit | Variant | Eligible | Jobs |", "| --- | ---: | ---: | ---: | ---: |"]
    for mode in r.modes():
        n = sum(1 for row in r.rows if row.mode == mode)
        out.append(f"| {mode} | " + " | ".join(pct(r.accuracy(mode, k)) for k in ("fit", "variant", "eligible"))
                   + f" | {n} |")
    out.append("")
    wrong = [row for row in r.rows if row.error or any(row.correct(k) is False for k in row.want)]
    if wrong:
        out += ["Wrong or failed:", ""]
        for row in wrong:
            out.append(f"- `{_short(row.job)}` ({row.mode}): " + (row.error or verdict.describe(row)))
        out.append("")
    return out


def _short(job: str) -> str:
    return job if len(job) <= 28 else job[:27] + "~"


# --- the run -----------------------------------------------------------------------------------

def run_eval(
    ds: Dataset,
    suites: tuple[str, ...] = ("grounding", "retrieval"),
    *,
    brain: Brain | None = None,
    modes: tuple[str, ...] = ("rag",),
    now: datetime | None = None,
    commit: str | None = None,
    embedder: Any = None,
) -> EvalRun:
    now = now or datetime.now()
    run = EvalRun(ds.name, commit if commit is not None else commit_hash(), f"{now:%Y-%m-%d %H:%M}")
    lines = [f"# job-agent eval: {ds.name}", "",
             f"Run date: {run.when}. Commit: `{run.commit}`. Suites: {', '.join(suites)}.", ""]
    for suite in suites:
        try:
            if suite == "grounding":
                g = grounding.run(ds)
                run.suites[suite] = g.metrics()
                run.detail[suite] = {"failing": [{"package": i.package, "item": i.ref, "problems": list(i.problems)}
                                                 for i in g.failing], "packages": g.packages}
                lines += _grounding_md(g)
            elif suite == "retrieval":
                r = retrieval.run(ds, embedder)
                run.suites[suite] = r.metrics()
                run.detail[suite] = {"embedder": r.embedder, "kit_entries": r.kit_entries, "kit_chars": r.kit_chars, "jobs": [
                    {"job": j.job, "labels": j.resolved, "unresolved": j.unresolved,
                     "found": j.found, "missed": j.missed, "kit_chars_in_prompt": j.chars} for j in r.jobs]}
                lines += _retrieval_md(r)
            elif suite == "verdict":
                if brain is None:
                    raise RuntimeError("the verdict suite needs a brain (--live or --stub)")
                v = verdict.run(ds, brain, modes)
                run.suites[suite] = v.metrics()
                run.detail[suite] = {"brain": v.brain, "rows": [
                    {"job": r.job, "mode": r.mode, "got": r.got, "want": r.want, "error": r.error,
                     "prompt_chars": r.prompt_chars} for r in v.rows]}
                lines += _verdict_md(v)
            else:
                raise RuntimeError(f"unknown suite {suite!r} (use {', '.join(SUITES)})")
        except Exception as e:  # a failed suite must show in the table and in the exit code, not stop the others
            run.failures.append(f"suite {suite} did not run: {e}")
            lines += [f"### {suite.capitalize()}", "", f"NOT RUN: {e}", ""]
    for key, minimum in sorted(ds.thresholds.items()):
        suite, _, metric = key.partition(".")
        if suite not in run.suites:
            continue
        value = run.suites[suite].get(metric)
        if value is None or value + 1e-9 < minimum:
            run.failures.append(f"{key} = {'missing' if value is None else f'{value:.3f}'}, minimum {minimum:.3f}")
    if run.failures:
        lines += ["### Failures", ""] + [f"- {f}" for f in run.failures] + [""]
    run.markdown = "\n".join(lines).rstrip() + "\n"
    return run


def save(run: EvalRun, folder: Path) -> tuple[Path, Path]:
    """Write `<stamp>-<dataset>.json` and `.md` into the history folder, and `latest-<dataset>.*` next to them."""
    folder.mkdir(parents=True, exist_ok=True)
    stamp = datetime.strptime(run.when, "%Y-%m-%d %H:%M").strftime("%Y%m%d-%H%M")
    safe = "".join(ch if ch.isalnum() or ch in "-_" else "-" for ch in run.dataset)
    paths = []
    for ext, text in (("json", run.to_json()), ("md", run.markdown)):
        for name in (f"{stamp}-{safe}.{ext}", f"latest-{safe}.{ext}"):
            (folder / name).write_text(text, encoding="utf-8")
        paths.append(folder / f"{stamp}-{safe}.{ext}")
    return paths[0], paths[1]
