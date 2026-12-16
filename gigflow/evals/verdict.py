"""Verdict suite (model calls, opt-in): the fit check's eligibility, fit and variant against human labels.

Each labelled job goes through the real prompt of `fit` (`fit.build_prompt`, `fit.ask_report`) in a mode:
`rag` (retrieved entries, the product default) or `whole` (the whole kit files, `--no-rag`). Nothing is written to a
job folder, a tracker or the database: the suite only reads the workspace.

The brain is the Claude Code CLI (`--live`), or, for the public sample set, a stub that answers with the
`stub_reply` of each labelled job (`--stub`), so that the scoring itself runs in CI without a model.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Any

import json

from .. import fit, rag
from ..brain import Brain, BrainError
from .dataset import Dataset, DatasetError, Job
from .retrieval import build_index

MODES = ("rag", "whole")


class StubFitBrain:
    """Answers the fit prompt of a job with the `stub_reply` of the dataset (found by the text of its post)."""

    name = "stub"

    def __init__(self, jobs: tuple[Job, ...]):
        self.jobs = [j for j in jobs if j.stub_reply is not None]
        self.prompts: list[str] = []

    def ask(self, prompt: str, *, system: str | None = None, model: str | None = None) -> str:
        self.prompts.append(prompt)
        for job in self.jobs:
            if job.posting.strip() and job.posting.strip() in prompt:
                return json.dumps(job.stub_reply)
        raise BrainError("the stub has no reply for this prompt")


class CountingBrain:
    def __init__(self, inner: Brain):
        self.inner, self.calls, self.name = inner, 0, getattr(inner, "name", "brain")

    def ask(self, prompt: str, *, system: str | None = None, model: str | None = None) -> str:
        self.calls += 1
        return self.inner.ask(prompt, system=system, model=model)


@dataclass
class Row:
    job: str
    mode: str
    got: dict[str, str] = field(default_factory=dict)  # fit, variant, eligible
    want: dict[str, str] = field(default_factory=dict)
    error: str = ""
    prompt_chars: int = 0

    def correct(self, key: str) -> bool | None:
        """None when the job has no label for this key."""
        if key not in self.want:
            return None
        return self.got.get(key) == self.want[key]


@dataclass
class VerdictResult:
    brain: str = ""
    calls: int = 0
    rows: list[Row] = field(default_factory=list)

    def accuracy(self, mode: str, key: str) -> float | None:
        marks = [r.correct(key) for r in self.rows if r.mode == mode and not r.error]
        marks = [m for m in marks if m is not None]
        errors = sum(1 for r in self.rows if r.mode == mode and r.error and key in r.want)
        total = len(marks) + errors
        return (sum(1 for m in marks if m) / total) if total else None

    def modes(self) -> list[str]:
        return [m for m in MODES if any(r.mode == m for r in self.rows)]

    def metrics(self) -> dict[str, float]:
        out: dict[str, float] = {"calls": float(self.calls)}
        for mode in self.modes():
            for key in ("fit", "variant", "eligible"):
                acc = self.accuracy(mode, key)
                if acc is not None:
                    out[f"{key}_accuracy_{mode}"] = acc
        first = self.modes()[0] if self.modes() else ""
        for key in ("fit", "variant", "eligible"):
            if f"{key}_accuracy_{first}" in out:
                out[f"{key}_accuracy"] = out[f"{key}_accuracy_{first}"]
        return out


def _want(job: Job) -> dict[str, str]:
    want = {}
    if job.fit:
        want["fit"] = job.fit
    if job.variant:
        want["variant"] = job.variant
    if job.eligible is not None:
        want["eligible"] = "yes" if job.eligible else "no"
    return want


def run(ds: Dataset, brain: Brain, modes: tuple[str, ...] = ("rag",)) -> VerdictResult:
    bad = [m for m in modes if m not in MODES]
    if bad:
        raise DatasetError(f"Unknown verdict mode: {', '.join(bad)} (use {', '.join(MODES)})")
    counting = CountingBrain(brain)
    result = VerdictResult(brain=counting.name)
    index = build_index(ds) if "rag" in modes else None
    retriever = rag.Retriever(ds.kit_dir / "unused-index.json", ds.kit_dir, None, _index=index) if index else None
    for job in ds.jobs:
        want = _want(job)
        if not want:
            continue
        for mode in modes:
            row = Row(job.id, mode, want=want)
            try:
                retrieved = (retriever.retrieve([(job.posting, fit.FIT_K)], k_total=fit.FIT_K)
                             if mode == "rag" and retriever else None)
                prompt = fit.build_prompt(ds.root, job.posting, retrieved)
                row.prompt_chars = len(prompt)
                report = fit.ask_report(counting, prompt)
                row.got = {"fit": report.fit, "variant": report.variant, "eligible": "yes" if report.eligible else "no"}
            except (fit.FitError, BrainError) as e:
                row.error = str(e)[:200]
            result.rows.append(row)
    result.calls = counting.calls
    return result


def describe(row: Row) -> str:
    bits: list[Any] = []
    for key in ("fit", "variant", "eligible"):
        if key in row.want:
            bits.append(f"{key} {row.got.get(key, '?')} (label {row.want[key]})")
    return ", ".join(map(str, bits))
